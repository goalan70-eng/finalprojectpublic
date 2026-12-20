"""Claim-level checks for a generated narrative against the delivered evidence packet.

The checks are deliberately narrow and deterministic:
- every factual paragraph must cite at least one delivered source marker;
- legacy number-presence checks diagnose number, rounding and unit-class issues;
- publication eligibility additionally requires resolved structured numeric bindings
  and citation support for those bindings;
- a known in-source conflict may not be reduced to one of its values;
- Latin proper names/acronyms must occur in the cited sources or the question.
- explicit policy actions require a supported direction in the cited excerpt.
General semantic support of non-numeric statements remains outside these checks.
"""

from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal, ROUND_HALF_UP
import re

from .numeric_bindings import BindingIndex, COMPARISON, read_unit, table_unit
from .policy_direction import policy_checks

MARKER = re.compile(r"\[\s*(S\d+(?:\s*[,，]\s*S\d+)*)\s*\]|[(（]\s*출처(?:\s*ID)?\s*[:：]\s*(S\d+(?:\s*[,，]\s*S\d+)*)\s*[)）]")
LOOSE_MARKER = re.compile(r"\bS\d+\b")
SCALE_WORDS = (("조", Decimal("1e12")), ("억", Decimal("1e8")), ("만", Decimal("1e4")), ("천", Decimal("1e3")),
               ("trillion", Decimal("1e12")), ("billion", Decimal("1e9")), ("million", Decimal("1e6")),
               ("thousand", Decimal("1e3")))
UNIT_CLASSES = (
    ("point", ("%p", "%P", "%포인트", "퍼센트포인트", "포인트")),
    ("percent", ("%", "퍼센트", "percent")),
    ("count", ("개사", "개 기업", "곳", "개", "대", "천 대", "vehicles")),
    ("currency", ("엔", "달러", "USD", "yen", "원")),
    ("score", ("점",)),
)
APPROX = ("약", "about", "around", "approximately", "가량", "정도", "내외", "~", "대략")
NUM = re.compile(r"(?<![\w.])([+\-−]?)(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)")
_DECLARED_UNIT = re.compile(
    r"(?<![\w-])[^\W\d_][\w-]*[ \t]*(?P<declaration>\((?P<unit>[^()\r\n]+)\))"
    r"[ \t]*(?:은|는|이|가|:)?[ \t]*\Z"
)
_DECLARED_AMOUNT_END = re.compile(r"(?:$|[.,!?;。)\]]|(?:입니다|이다|이었다|였다|이고|였고|이며)(?!\w))")
# Korean particles attach directly to names ("BloombergNEF도"), so only Latin/digit neighbours delimit a name.
LATIN = re.compile(r"(?<![A-Za-z0-9-])([A-Z][A-Za-z]*[A-Z0-9][A-Za-z0-9]*|[A-Z][a-z]{2,}(?:\s+[A-Z][a-z]{2,})*)(?![A-Za-z0-9-])")
PIPE_ROW = re.compile(r"(?m)^[ \t]*\|[^\r\n]*\|[ \t\r]*$")
PIPE_CELL = re.compile(r"(?<=\|)[^|]*(?=\|)")
TABLE_DIVIDER = re.compile(r":?-{3,}:?")


@dataclass
class Support:
    value: Decimal          # canonical value (scale applied)
    places: int
    unit_class: str | None
    source_ids: frozenset
    origin: str             # fact | calc | text


@dataclass
class Report:
    published: str | None
    paragraphs: list[dict] = field(default_factory=list)
    errors: list[dict] = field(default_factory=list)
    dropped: list[int] = field(default_factory=list)
    numeric_status: str = "not_applicable"
    citation_coverage: str = "none"
    publication_eligible: bool = False

    @property
    def ok(self) -> bool:
        return self.published is not None


def unit_class(text: str) -> str | None:
    for name, words in UNIT_CLASSES:
        if any(text.startswith(w) for w in words):
            return name
    return None


def fact_unit_class(unit: str) -> str | None:
    return {"%": "percent", "%p": "point", "개사": "count", "USD": "currency", "billions of yen": "currency",
            "thousands of vehicles": "count", "score (1–4 scale)": "score"}.get(unit)


def scale_of(unit: str, scale: str) -> Decimal:
    return Decimal(scale)


def decimal_places(raw: str) -> int:
    return len(raw.split(".", 1)[1]) if "." in raw else 0


def supports_from_packet(packet: dict) -> dict[str, list[Support]]:
    """Index supporting numbers per source marker."""
    out: dict[str, list[Support]] = {s["marker"]: [] for s in packet["sources"]}
    for fact in packet["facts"]:
        cls = fact_unit_class(fact["unit"])
        value = Decimal(fact["value"])
        for scaled in {value, value * Decimal(fact["scale"])}:
            out[fact["marker"]].append(Support(scaled, decimal_places(fact["value"]), cls, frozenset([fact["marker"]]), "fact"))
    for calc in packet["calculations"]:
        markers = frozenset(calc["source_markers"])
        parts = [("absolute", calc["absolute"]["unit"], Decimal(calc["absolute"].get("scale", "1")))]
        if "relative" in calc:
            parts.append(("relative", "%", Decimal(1)))
        for key, unit, scale in parts:
            value = abs(Decimal(calc[key]["value"]))
            cls = fact_unit_class(unit) or ("point" if unit == "%p" else None)
            for scaled in {value, value * scale}:
                for marker in markers:
                    out[marker].append(Support(scaled, decimal_places(calc[key]["value"]), cls, markers, "calc"))
    for source in packet["sources"]:
        bound = {s.value for s in out[source["marker"]]}
        for match in NUM.finditer(source["excerpt"]):
            raw = match[2]
            value = Decimal(raw.replace(",", ""))
            if value in bound:
                continue  # a bound fact already defines this number's unit class
            tail = source["excerpt"][match.end():match.end() + 3].lstrip()
            out[source["marker"]].append(Support(value, decimal_places(raw), "percent" if tail.startswith("%") else None,
                                                 frozenset([source["marker"]]), "text"))
    return out


def paragraphs(text: str) -> list[str]:
    return [p.strip() for p in re.split(r"\n\s*\n", text.strip()) if p.strip()]


def cited(paragraph: str) -> tuple[list[str], str]:
    found = []
    for match in MARKER.finditer(paragraph):
        group = match[1] or match[2]
        found += [m.strip() for m in re.split(r"[,，]", group)]
    stripped = MARKER.sub(" ", paragraph)
    return found, stripped


def _read_declared_unit(text: str, start: int, tail: str) -> tuple[str | None, int | None]:
    if _DECLARED_AMOUNT_END.match(tail) and (match := _DECLARED_UNIT.search(text, 0, start)):
        label = match["unit"].strip()
        unit, length = read_unit(label)
        if unit and length == len(label):
            return unit, match.start("declaration")
    return None, None


def claims(text: str, *, cell_spans: set[tuple[int, int]] | None = None) -> list[dict]:
    """Scan prose by default, or retain the spans identified as table values."""
    out = []
    for match in NUM.finditer(text):
        raw = match[2]
        start, end = match.start(), match.end()
        after = text[end:end + 32]
        before = text[max(0, start - 12):start]
        value = Decimal(raw.replace(",", ""))
        rest = after.lstrip()
        explicit_unit, _ = read_unit(rest)
        declared_unit, declaration_start = None, None
        if cell_spans is None and explicit_unit is None:
            declared_unit, declaration_start = _read_declared_unit(text, start, rest)
            explicit_unit = declared_unit
        if cell_spans is None or match.span() not in cell_spans:
            # Prose exemptions do not apply to a number in a value cell.
            if re.match(r"\s*년", after) and re.fullmatch(r"(19|20)\d\d", raw):
                continue
            if (re.fullmatch(r"(19|20)\d\d", raw) and not explicit_unit
                    and not re.match(r"\s*(%|개|대|억|조|만|천|달러|엔|USD)", after)):
                continue
            if re.match(r"\s*(월|일|분기|차|단계|번째|위|개국|개월|장|쪽|페이지|슬라이드|시나리오|가지)", after) and value <= 60 and "." not in raw:
                continue
            if (not declared_unit and re.match(r"\s*[.)]\s", after) and value <= 20
                    and (start == 0 or text[start - 1] in "\n ")):
                continue
            if re.search(r"(FY|Q|H|S|Vol\.?\s?|No\.?\s?|행정명령\s?|Executive Order\s?|EO\s?)$", before):
                continue
            if (re.fullmatch(r"\d", raw) and not explicit_unit
                    and not re.match(r"\s*(%|개사|개|대|억|조|만|천|달러|엔|점)", after)):
                continue
        scale = Decimal(1)
        scale_word = None
        for word, mult in SCALE_WORDS:
            if rest.startswith(word):
                scale, scale_word = mult, word
                rest = rest[len(word):].lstrip()
                break
        cls = unit_class(rest) or (unit_class(after.lstrip()) if scale_word is None else None)
        if scale_word is None and re.match(r"\s*%\s*p", after):
            cls = "point"
        unit, unit_length = read_unit(rest)
        unit_end = end + len(after) - len(rest) + unit_length if unit else end
        approx = any(w in text[max(0, start - 8):start] or w in after[:6] for w in APPROX)
        claim = {"raw": match[0], "value": value, "scaled": value * scale, "places": decimal_places(raw),
                 "unit_class": cls, "unit": unit, "unit_end": unit_end, "approx": approx, "span": [start, end]}
        if declared_unit:
            claim.update(unit=declared_unit, unit_class=fact_unit_class(declared_unit),
                         unit_declaration_start=declaration_start)
        out.append(claim)
    return out


def table_claims(body, heading, bindings, markers):
    """Read one pipe-table block without borrowing context from other paragraphs."""
    lines = list(PIPE_ROW.finditer(body))
    if len(lines) < 2:
        return None
    rows = [list(PIPE_CELL.finditer(body, line.start(), line.end())) for line in lines]
    header = [cell[0].strip() for cell in rows[0]]
    entity_columns = [i for i, title in enumerate(header) if title in {"국가", "지역"}]
    entity_column = entity_columns[0] if len(entity_columns) == 1 else None
    metric = bindings.table_metric(heading)
    columns = [bindings.table_column(title, heading, metric) for title in header]
    identities = Counter(column.identity for column in columns if column)
    valid = (len(rows) >= 3
             and [line.strip() for line in body.strip().splitlines()] == [row[0].strip() for row in lines]
             and r"\|" not in body
             and len(rows[1]) == len(header) and all(TABLE_DIVIDER.fullmatch(cell[0].strip()) for cell in rows[1]))
    cell_spans, contexts = set(), {}
    for row in rows[2:]:
        label = row[entity_column][0].strip() if entity_column is not None and len(row) == len(header) else ""
        for i, cell in enumerate(row):
            if i == entity_column:
                continue
            spans = list(NUM.finditer(body, cell.start(), cell.end()))
            cell_spans.update(m.span() for m in spans)
            if not (valid and label and len(row) == len(header) and columns[i] and len(spans) == 1):
                continue
            column = columns[i]
            number, = spans
            suffix = body[number.end():cell.end()].strip()
            if column.decrease_magnitude:
                suffix = suffix.removesuffix(" 감소")
            if (identities[column.identity] == 1 and not body[cell.start():number.start()].strip()
                    and (not suffix or table_unit(suffix) == column.unit)):
                contexts[number.span()] = (label, column)

    numbers = claims(body, cell_spans=cell_spans)
    decisions = []
    for claim in numbers:
        if context := contexts.get(tuple(claim["span"])):
            decisions.append(bindings.check_table_cell(claim, *context, markers))
        else:
            decisions.append({"raw": claim["raw"], "code": "numeric_binding_unverified",
                              "reason": "incomplete_claim_binding"})
    return numbers, decisions


def matches(claim: dict, support: Support) -> bool:
    """Equal, or equal after rounding the original to the claim's stated places (ROUND_HALF_UP).

    An integer claim only matches a fractional original when the claim is marked approximate.
    """
    target, places = abs(claim["value"]), claim["places"]
    factors = {Decimal(1)}
    if claim["value"] and claim["scaled"] != claim["value"]:
        factors = {claim["scaled"] / claim["value"]}
    for factor in factors:
        original = support.value / factor
        if original == target:
            return True
        if places == 0 and not claim["approx"]:
            continue
        if original.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP) == target:
            return True
    return False


def compatible(claim_cls: str | None, support_cls: str | None) -> bool:
    if claim_cls is None or support_cls is None:
        return True
    return claim_cls == support_cls


def verify(text: str | None, packet: dict, question: str) -> Report:
    if not text or not text.strip():
        return Report(None, errors=[{"code": "empty_narrative"}])
    markers = {s["marker"] for s in packet["sources"]}
    supports = supports_from_packet(packet)
    bindings = BindingIndex(packet)
    sources = {s["marker"]: s for s in packet["sources"]}
    report = Report(None)
    kept = []
    fatal = False
    blocks = paragraphs(text)
    for index, paragraph in enumerate(blocks):
        ids, body = cited(paragraph)
        cited_markers = frozenset(ids)
        table = table_claims(body, blocks[index - 1] if index else "", bindings, cited_markers)
        if table is None:
            numbers = claims(body)
            numeric = list(bindings.check(body, numbers, cited_markers))
        else:
            numbers, numeric = table
        entry = {"index": index, "markers": ids, "claims": [], "status": "ok", "numeric_bindings": numeric,
                 "citation_status": "covered" if ids else "missing" if numbers else "none"}
        report.paragraphs.append(entry)
        unknown = [m for m in ids if m not in markers]
        loose = [m for m in LOOSE_MARKER.findall(body)]
        cited_sources = [sources[m] for m in ids if m in sources]
        policies = list(policy_checks(body, cited_sources))
        if policies:
            entry["policy_checks"] = policies
            for check in policies:
                if check["code"] != "policy_direction_verified":
                    report.errors.append({"paragraph": index, **check})
                    entry["status"] = check["code"]
                    fatal = True
        if unknown or loose:
            entry["status"] = "invalid_citation"
            entry["citation_status"] = "invalid"
            report.errors.append({"paragraph": index, "code": "invalid_citation", "markers": unknown + loose})
            fatal = True
            continue
        if not ids:
            if numbers:
                entry["status"] = "uncited_numeric_claim"
                report.errors.append({"paragraph": index, "code": "uncited_numeric_claim",
                                      "numbers": [c["raw"] for c in numbers]})
                fatal = True
            if policies:
                if not numbers:
                    entry["status"] = "uncited_policy_claim"
                entry["citation_status"] = "missing"
                report.errors.append({"paragraph": index, "code": "uncited_policy_claim"})
                fatal = True
            elif not numbers:
                entry["status"] = "dropped_uncited"
                report.dropped.append(index)
            continue
        if any(row.get("citation_support") is False for row in numeric):
            entry["citation_status"] = "wrong_source"
            report.errors.append({"paragraph": index, "code": "citation_binding_mismatch"})
            fatal = True
        pool = [s for m in ids for s in supports.get(m, [])]
        for claim_index, claim in enumerate(numbers):
            if table is not None:
                result = numeric[claim_index]
                if result.get("sign_convention") and result["code"] == "binding_verified" and result["citation_support"]:
                    entry["claims"].append({"raw": claim["raw"], "unit_class": claim["unit_class"],
                                            "verdict": "supported", "origin": ["calc"]})
                    continue
            hits = [s for s in pool if matches(claim, s)]
            good = [s for s in hits if compatible(claim["unit_class"], s.unit_class)]
            verdict = "supported" if good else ("unit_mismatch" if hits else "unsupported_number")
            entry["claims"].append({"raw": claim["raw"], "unit_class": claim["unit_class"], "verdict": verdict,
                                    "origin": sorted({s.origin for s in good})})
            if verdict != "supported":
                report.errors.append({"paragraph": index, "code": verdict, "number": claim["raw"],
                                      "unit_class": claim["unit_class"]})
                fatal = True
        names = {m[1] for m in LATIN.finditer(body)}
        haystack = " ".join(source["excerpt"] for source in cited_sources) + " " + question
        missing = sorted(n for n in names if n not in haystack)
        if missing:
            entry["status"] = "unsupported_name"
            report.errors.append({"paragraph": index, "code": "unsupported_name", "names": missing})
            report.dropped.append(index)
            continue
        if entry["status"] == "ok":
            kept.append(paragraph)
    for conflict in packet.get("conflicts", []):
        values = [v["value"] for v in conflict["values"]]
        mentioned = [v for v in values if re.search(rf"(?<![\d.]){re.escape(v)}(?![\d.])", text)]
        if mentioned and len(mentioned) < len(values):
            report.errors.append({"code": "conflict_value_hidden", "label": conflict["label"], "values": values})
            fatal = True
    binding_codes = set()
    for entry, paragraph in zip(report.paragraphs, blocks):
        for row in entry["numeric_bindings"]:
            binding_codes.add(row["code"])
            if row["code"] != "binding_verified":
                report.errors.append({"paragraph": entry["index"], **row})
        if COMPARISON.search(paragraph):
            report.errors.append({"paragraph": entry["index"], "code": "comparison_assertion_unverified"})
            fatal = True
    if binding_codes & {"binding_value_mismatch", "binding_unit_mismatch"}:
        report.numeric_status = "incorrect"
    elif "numeric_binding_unverified" in binding_codes:
        report.numeric_status = "unverified"
    elif binding_codes:
        report.numeric_status = "verified"
    citation_statuses = {entry["citation_status"] for entry in report.paragraphs}
    if citation_statuses & {"missing", "invalid", "wrong_source"}:
        report.citation_coverage = "incomplete"
    elif "covered" in citation_statuses:
        report.citation_coverage = "complete"
    report.publication_eligible = (not fatal and bool(kept)
                                   and report.numeric_status in {"verified", "not_applicable"})
    if report.publication_eligible:
        report.published = "\n\n".join(kept)
    elif not kept and not fatal:
        report.errors.append({"code": "no_cited_paragraph"})
    return report
