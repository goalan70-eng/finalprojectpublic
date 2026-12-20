"""Deterministic readers that bind values to verified metric definitions.

A reader only reports a value when the header/caption/structure required by the
definition is present in the authorized evidence it is given. Values are never
taken from the registry.
"""

from dataclasses import dataclass, field, replace
from decimal import Decimal, InvalidOperation
import re

from ..storage import Evidence

MONTHS = {m: i for i, m in enumerate(("january", "february", "march", "april", "may", "june", "july", "august",
                                         "september", "october", "november", "december"), 1)}


@dataclass(frozen=True)
class Fact:
    metric_id: str
    label: str
    value: Decimal
    raw: str
    unit: str
    scale: str
    period: str | None
    period_class: str | None
    status: str
    entity: str | None
    scenario: str | None
    qualifier: str | None
    column: str | None
    binding: str
    evidence_id: str
    document_id: str
    version: str
    locator: dict
    lines: tuple[int, ...]  # 0-based line indexes in evidence text that carry the value and its header


@dataclass
class Reading:
    status: str
    reason: str | None = field(default=None, kw_only=True)  # bound | unbound | no_match
    facts: list[Fact] = field(default_factory=list)
    lines: set[int] = field(default_factory=set)
    note: str | None = None
    conflicts: list[dict] = field(default_factory=list)


def locator_of(row: Evidence) -> dict:
    return {"kind": row.locator.kind, "number": row.locator.number, "printed_label": row.locator.printed_label}


def norm(text: str) -> str:
    return " ".join(text.split())


def to_decimal(raw: str) -> Decimal:
    cleaned = raw.replace(",", "").replace(" ", "").replace("+", "").replace("±", "").rstrip("%")
    try:
        value = Decimal(cleaned)
    except InvalidOperation as error:
        raise ValueError(raw) from error
    if not value.is_finite():
        raise ValueError(raw)
    return value


def split_space_grouped(tokens: list[str], count: int, multiple_of: Decimal | None = None) -> list[str] | None:
    """Partition '152 000 78 900 ...' into exactly `count` numbers. None when ambiguous.

    `multiple_of` applies a rounding rule stated by the source (e.g. nearest USD 100).
    """
    results = []

    def walk(index, acc):
        if len(results) > 1:
            return
        if index == len(tokens):
            if len(acc) == count:
                results.append(list(acc))
            return
        if len(acc) == count or not re.fullmatch(r"[1-9]\d{0,2}|0", tokens[index]):
            return
        end = index + 1
        while True:
            candidate = " ".join(tokens[index:end])
            if multiple_of is None or int(candidate.replace(" ", "")) % int(multiple_of) == 0:
                walk(end, acc + [candidate])
            if end < len(tokens) and re.fullmatch(r"\d{3}", tokens[end]):
                end += 1
            else:
                break

    walk(0, [])
    return results[0] if len(results) == 1 else None


def period_class(period: str) -> dict | None:
    """Classify Toyota-style 'YYYY.M-M' or 'YYYY.M-YYYY.M' with an April fiscal start."""
    match = re.fullmatch(r"(\d{4})\.(\d{1,2})-(?:(\d{4})\.)?(\d{1,2})", period)
    if not match:
        return None
    start_year, start_month = int(match[1]), int(match[2])
    end_year = int(match[3]) if match[3] else start_year
    end_month = int(match[4])
    months = (end_year - start_year) * 12 + end_month - start_month + 1
    if not (1 <= start_month <= 12 and 1 <= end_month <= 12):
        return None
    fiscal_year = start_year + 1 if start_month >= 4 else start_year  # FY named by the March year
    if start_month == 7 and months == 3:
        kind = "q2_standalone"
    elif start_month != 4 or months not in (3, 6, 9, 12):
        kind = "other"
    else:
        kind = {3: "q1", 6: "h1_cumulative", 9: "9m_cumulative", 12: "fiscal_year"}[months]
    return {"kind": kind, "months": months, "fiscal_year": fiscal_year,
            "start": f"{start_year}-{start_month:02d}", "end": f"{end_year}-{end_month:02d}"}


def _lines(row: Evidence) -> list[str]:
    return row.text.split("\n")


def _block(lines: list[str], start: str, end: str | None) -> tuple[int, int] | None:
    first = next((i for i, line in enumerate(lines) if start in norm(line)), None)
    if first is None:
        # captions may wrap across lines
        joined = [norm(" ".join(lines[i:i + 3])) for i in range(len(lines))]
        first = next((i for i, text in enumerate(joined) if start in text), None)
        if first is None:
            return None
    last = len(lines) - 1
    if end:
        last = next((i for i in range(first + 1, len(lines)) if lines[i].startswith(end)), last)
        # keep the notes paragraph: stop before the next 'Sources:' line or the next caption
        tail = next((i for i in range(last + 1, len(lines)) if lines[i].startswith("Sources:")
                     or lines[i].startswith("Estimated ")), len(lines))
        last = tail - 1
    return first, last


def read_table_rows(metric: dict, row: Evidence, wanted_rows: list[str]) -> Reading:
    spec = metric["reader"]
    verified = metric["verified_locator"]
    if (row.version, row.locator.kind, row.locator.number) != (verified["sha256"], verified["kind"], verified["number"]):
        return Reading("no_match")
    lines = _lines(row)
    block = _block(lines, spec["block_start"], spec["block_end"])
    if block is None:
        return Reading("no_match")
    first, last = block
    body = [norm(line) for line in lines[first:last + 1]]
    header_idx = []
    for header in spec["header_lines"]:
        found = next((first + i for i, text in enumerate(body) if text == header), None)
        if found is None:
            return Reading("no_match", note="header_not_found")
        header_idx.append(found)
    block_text = norm(" ".join(lines[first:last + 1]))
    if any(term not in block_text for term in spec.get("notes_required", [])):
        return Reading("no_match", note="table_notes_not_found")
    scope_phrase = spec.get("scope_phrase")
    notes = block_text.partition("Notes:")[2]
    qualifier = scope_phrase if scope_phrase and scope_phrase in notes else None
    columns = spec["columns"]
    reading = Reading("bound", lines=set(range(first, last + 1)))
    for label in wanted_rows:
        index = next((i for i in range(first, last + 1)
                      if re.match(rf"{re.escape(label)}(\s|$)", lines[i])), None)
        if index is None:
            return Reading("no_match", note=f"row_not_found:{label}")
        tokens = lines[index][len(label):].split()
        multiple = Decimal(spec["multiple_of"]) if spec.get("multiple_of") else None
        values = (split_space_grouped(tokens, len(columns), multiple)
                  if spec["number_format"] == "space_grouped" else tokens)
        if values is None or len(values) != len(columns):
            return Reading("unbound", note=f"ambiguous_number_grouping:{label}")
        for column, raw in zip(columns, values, strict=True):
            reading.facts.append(Fact(
                metric["metric_id"], label, to_decimal(raw), raw, metric["unit"], metric["scale"],
                column["period"], "calendar_year_point", metric["status_by_period"].get(column["period"], "unknown"),
                column["geography"], None, qualifier, f'{column["geography"]} {column["period"]}', "table_header",
                row.evidence_id, row.document_id, row.version, locator_of(row),
                tuple(sorted({first, index, *header_idx}))))
    return reading


NUMBER = r"[+\-±]?\d{1,3}(?:,\d{3})*(?:\.\d+)?%?"


def read_period_table(metric: dict, row: Evidence) -> Reading:
    spec = metric["reader"]
    text = row.text
    if any(term not in text for term in spec["page_terms"]) or any(term in text for term in spec.get("page_exclude", [])):
        return Reading("no_match")
    lines = _lines(row)
    header = next(((i, m) for i, line in enumerate(lines)
                   if (m := re.fullmatch(spec["header_regex"], norm(line)))), None)
    target = next((i for i, line in enumerate(lines) if re.match(rf"{re.escape(spec['row'])}\s+{NUMBER}", line)), None)
    if header is None or target is None:
        return Reading("no_match", note="header_or_row_not_found")
    values = lines[target][len(spec["row"]):].split()
    if len(values) != len(spec["columns"]) or any(not re.fullmatch(NUMBER, v) or v.endswith("%") for v in values):
        return Reading("unbound", note="column_count_mismatch")
    classes = {name: period_class(header[1][name]) for name in spec["columns"] if name != "change"}
    if any(value is None for value in classes.values()) or len({value["kind"] for value in classes.values()}) != 1:
        return Reading("no_match", note="period_header_mismatch")
    if classes["current"]["kind"] == "q2_standalone" and (
            not spec.get("standalone_caption") or spec["standalone_caption"] not in text):
        return Reading("no_match", note="standalone_caption_not_found")
    # Keep the title and unit alongside the values in the cited excerpt.
    context_lines = {i for i, line in enumerate(lines[:header[0] + 1])
                     if any(term in line for term in spec["page_terms"])}
    reading = Reading("bound", lines={*context_lines, header[0], target})
    for name, raw in zip(spec["columns"], values, strict=True):
        if name == "change":
            continue
        period = header[1][name]
        cls = classes[name]
        reading.facts.append(Fact(
            metric["metric_id"], spec["row"], to_decimal(raw), raw, metric["unit"], metric["scale"], period,
            cls["kind"] if cls else None, "actual", metric["entity"], None, None, name, "table_header",
            row.evidence_id, row.document_id, row.version, locator_of(row), tuple(sorted(reading.lines))))
    return reading


def read_forecast_table(metric: dict, row: Evidence) -> Reading:
    spec = metric["reader"]
    if any(term not in row.text for term in spec["page_terms"]):
        return Reading("no_match")
    lines = _lines(row)
    target = next((i for i, line in enumerate(lines)
                   if re.match(rf"{re.escape(spec['row'])}\s+{NUMBER}", line)), None)
    if target is None:
        return Reading("no_match", note="row_not_found")
    values = re.findall(NUMBER, lines[target][len(spec["row"]):])
    if len(values) != len(spec["columns"]):
        return Reading("unbound", note="column_count_mismatch")
    header_lines = {i for i, line in enumerate(lines) if any(t in line for t in ("Previous Forecast", "2026.4-2027.3", "thousands of vehicles", "billions of yen"))}
    reading = Reading("bound", lines=header_lines | {target})
    for column, raw in zip(spec["columns"], values, strict=True):
        if column["status"] == "derived_in_source":
            continue
        cls = period_class(column["period"]) if column["period"] else None
        reading.facts.append(Fact(
            metric["metric_id"], spec["row"], to_decimal(raw), raw, metric["unit"], metric["scale"], column["period"],
            cls["kind"] if cls else None, column["status"], metric["entity"], None, None, column["name"],
            "table_header", row.evidence_id, row.document_id, row.version, locator_of(row),
            tuple(sorted(header_lines | {target}))))
    return reading


def read_year_table(metric: dict, row: Evidence, wanted_rows: list[str]) -> Reading:
    spec = metric["reader"]
    lines = _lines(row)
    block = _block(lines, spec["block_start"], None)
    if block is None:
        return Reading("no_match")
    first = block[0]
    header = next(((i, m) for i in range(first, min(first + 4, len(lines)))
                   if (m := re.search(spec["header_regex"], lines[i].strip()))), None)
    if header is None:
        return Reading("no_match", note="year_header_not_found")
    years = header[1]["years"].split()
    reading = Reading("bound", lines={first, header[0]})
    body = norm(row.text)
    body_year = re.search(spec["body_regex"], body)
    for label in wanted_rows:
        index = next((i for i in range(header[0] + 1, len(lines)) if lines[i].startswith(label + " ")), None)
        if index is None:
            return Reading("no_match", note=f"row_not_found:{label}")
        numbers = re.findall(r"(?<![\w.])\d+(?![\w.])", lines[index])
        if len(numbers) < len(years):
            return Reading("unbound", note=f"column_count_mismatch:{label}")
        reading.lines.add(index)
        for year, raw in zip(years, numbers[-len(years):], strict=True):
            reading.facts.append(Fact(
                metric["metric_id"], label, to_decimal(raw), raw, metric["unit"], metric["scale"], year,
                "calendar_year_point", "observed", metric["entity"], None, None, year, "table_header",
                row.evidence_id, row.document_id, row.version, locator_of(row), (header[0], index)))
        body_label = spec["rows"][label]["body_label"]
        stated = re.search(spec["body_value_regex"].replace("{label}", re.escape(body_label)), body)
        if stated and body_year:
            year = "20" + body_year["yy"]
            table = next((f for f in reading.facts if f.label == label and f.period == year), None)
            body_line = next((i for i, line in enumerate(lines) if f"{body_label}(" in line), None)
            if table and body_line is not None:
                reading.lines.add(body_line)
                if Decimal(stated["value"]) != table.value:
                    reading.conflicts.append({
                        "metric_id": metric["metric_id"], "label": label, "period": year, "unit": metric["unit"],
                        "values": [{"where": "body_text", "raw": stated["value"] + "개사", "value": stated["value"],
                                    "locator": dict(locator_of(row), lines=[body_line])},
                                   {"where": "table", "raw": table.raw, "value": str(table.value),
                                    "locator": dict(table.locator, lines=list(table.lines))}],
                        "evidence_id": row.evidence_id, "locator": locator_of(row)})
    return reading


def read_text_statement(metric: dict, row: Evidence) -> Reading:
    body = norm(row.text)
    for pattern in metric["reader"]["patterns"]:
        match = re.search(pattern["regex"], body)
        if not match:
            continue
        sentence = match.group(0)
        lines = _lines(row)
        hit = {i for i, line in enumerate(lines) if norm(line) and norm(line) in sentence or match["value"] + "%" in line}
        fact = Fact(metric["metric_id"], metric["label_ko"], Decimal(match["value"]), match["value"],
                    metric["unit"], metric["scale"], match["period"], "calendar_year_point", "projection",
                    metric["geography"][0], "STEPS", pattern["qualifier"], None, "text_statement",
                    row.evidence_id, row.document_id, row.version, locator_of(row), tuple(sorted(hit)))
        return Reading("bound", [fact], hit)
    return Reading("no_match")


def read_native_chart(metric: dict, row: Evidence) -> Reading:
    items = (row.native or {}).get("items") or []
    chart = next((item for item in items if item.get("kind") == "chart"
                  and all(term in item.get("title", "") for term in metric["reader"]["title_terms"])), None)
    if chart is None:
        return Reading("no_match")
    if chart.get("unit") != metric["reader"]["unit"]:
        return Reading("unbound", note="chart_unit_unverified")
    lines = _lines(row)
    prefix = metric["reader"].get("scope_note_prefix")
    notes = list(dict.fromkeys(norm(line) for line in lines if prefix and line.startswith(prefix)))
    qualifier = notes[0] if len(notes) == 1 else None
    verified = metric["verified_locator"]
    reviewed_chart = (row.version == verified.get("sha256") and row.locator.kind == verified.get("kind")
                      and row.locator.number == verified.get("number") and chart.get("source_part") == verified.get("part"))
    reading = Reading("bound", lines={i for i, line in enumerate(lines)
                                      if line.startswith(("Note", chart["title"])) or "Inflation Reduction Act" in line})
    for item in chart["rows"]:
        hit = tuple(i for i, line in enumerate(lines)
                    if line == f'{item["period"]} {item["scenario"]} {item["value"]} %')
        year = int(item["period"]) if item["period"].isdigit() else None
        status = "unknown"
        if reviewed_chart and year is not None:
            # The history/projection boundary is specific to this reviewed chart.
            for period, classification in metric["status_by_period"].items():
                if (period.startswith("<=") and year <= int(period[2:])
                        or period.startswith(">=") and year >= int(period[2:])
                        or period == str(year)):
                    status = classification
                    break
        reading.facts.append(Fact(
            metric["metric_id"], item["scenario"], Decimal(item["value"]), str(item["value"]), "%", "1",
            item["period"], "calendar_year_point", status, "United States", item["scenario"], qualifier,
            chart.get("source_part"), "native_chart_index", row.evidence_id, row.document_id, row.version,
            locator_of(row), hit))
    return reading


def read_pdf_chart_text(metric: dict, row: Evidence, code: str, criterion: str) -> Reading:
    """Locate a PDF bar-chart page by its code; report values but never claim a binding.

    The text layer keeps value labels and category labels as separate lines. Their
    order is not a verified geometric association, so the reading is 'unbound'.
    """
    spec = metric["reader"]
    if any(term.replace("{code}", code) not in row.text for term in spec["page_terms"]):
        return Reading("no_match")
    lines = _lines(row)
    values = next(((i, re.findall(r"\b[0-4]\.\d\d\b", line)) for i, line in enumerate(lines)
                   if len(re.findall(r"\b[0-4]\.\d\d\b", line)) == len(spec["criteria"])), None)
    if values is None:
        return Reading("no_match", note="value_labels_not_found")
    return Reading("unbound", lines={values[0]}, note=(
        f"pdf_chart_binding_unverified: {criterion} 범주와 값 라벨의 연결이 텍스트 층에서 좌표로 검증되지 않음"))


def chart_binding(row: Evidence) -> dict:
    """Report whether a record carries a structurally bound chart (category ↔ value).

    PDF pages never qualify: a neighbouring table with the same numbers is not proof
    that the chart relationship survived extraction.
    """
    charts = [item for item in (row.native or {}).get("items") or [] if item.get("kind") == "chart"]
    if not charts:
        return {"status": "unavailable", "reason": "no_native_chart_structure",
                "locator": locator_of(row), "evidence_id": row.evidence_id}
    return {"status": "bound", "method": "native_chart_category_value_index",
            "charts": [{"title": c["title"], "unit": c["unit"], "source_part": c.get("source_part"),
                        "rows": len(c["rows"])} for c in charts],
            "locator": locator_of(row), "evidence_id": row.evidence_id}


VINTAGE_PATTERNS = (
    ("revised", r"Revised version,\s+(?P<month>[A-Z][a-z]+)\s+(?P<year>\d{4})"),
    ("release_quarter", r"(?P<fy>FY\d{4})\s+(?P<ordinal>First|Second|Third|Fourth)\s+Quarter Financial Results"),
    ("dated", r"(?P<month>January|February|March|April|May|June|July|August|September|October|November|December)\s+(?P<day>\d{1,2}),\s+(?P<year>\d{4})"),
)


def read_vintage(row: Evidence) -> dict | None:
    body = norm(row.text)
    found = {}
    for kind, pattern in VINTAGE_PATTERNS:
        match = re.search(pattern, body)
        if match:
            found[kind] = match
    if not found:
        return None
    result = {"evidence_id": row.evidence_id, "document_id": row.document_id, "version": row.version,
              "locator": locator_of(row), "statements": []}
    if "release_quarter" in found:
        m = found["release_quarter"]
        result["release"] = f'{m["fy"]} {m["ordinal"]} Quarter'
        result["release_order"] = ("First", "Second", "Third", "Fourth").index(m["ordinal"]) + 1
        result["statements"].append(m.group(0))
    if "dated" in found:
        m = found["dated"]
        result["date"] = f'{m["year"]}-{MONTHS[m["month"].lower()]:02d}-{int(m["day"]):02d}'
        result["statements"].append(m.group(0))
    if "revised" in found:
        m = found["revised"]
        result["revised"] = f'{m["year"]}-{MONTHS[m["month"].lower()]:02d}'
        result["statements"].append(m.group(0))
    lines = _lines(row)
    result["lines"] = sorted(i for i, line in enumerate(lines) if any(s in norm(line) or norm(line) in s
                                                                       for s in result["statements"] if norm(line)))
    return result


def with_lines(fact: Fact, lines) -> Fact:
    return replace(fact, lines=tuple(sorted(lines)))
