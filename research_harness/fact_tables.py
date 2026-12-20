"""Bind figures to labeled cells in cited financial tables."""

from decimal import Decimal
import re

from . import annual_comparison
from .fact_sources import (
    _EXAMPLE,
    _fits,
    _key,
    _label,
    _REVOKED,
    _sentences,
    _YEAR,
    bases,
    compact,
    Observation,
)
from .measurements import normalize_quantity
from .reading_text import fold


_TABLE_UNIT = re.compile(r"[\[(]\s*(?:단위|unit)\s*[:：]\s*([^\]\)]+?)\s*[\])]", re.I)
_TABLE_UNIT_ALIAS = {
    "krwbn": "십억원", "krwbil": "십억원", "krwbillion": "십억원",
    "krwtn": "조원", "krwtril": "조원", "krwtrillion": "조원",
    "krwmn": "백만원", "krwm": "백만원", "krwmil": "백만원", "krwmillion": "백만원",
    "usdbn": "USD billion", "usdbil": "USD billion",
    "usdmn": "USD million", "usdm": "USD million", "usdmil": "USD million",
}
_TABLE_CELL = re.compile(r"(?<![A-Za-z가-힣0-9.])(?:[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?|-)(?![A-Za-z가-힣0-9.])")
_ROW_HEAD = re.compile(r"^(?:구\s*분|항\s*목|category)\b", re.I)
_COL_QUARTER = re.compile(r"^(?:['’‘`]?(\d{2})|((?:19|20)\d{2}))[.\s년]*([1-4])\s*(?:분기|Q)末?$", re.I)
_COL_EN_QUARTER = re.compile(r"^([1-4])Q['’‘`]?(\d{2}|(?:19|20)\d{2})$", re.I)
_COL_YEAR = re.compile(r"^(?:(?:FY\s*)?['’‘`]?(\d{2})|(?:FY\s*)?((?:19|20)\d{2}))\s*(?:년\s*(?:연간|말|末)|연간)?$", re.I)
_COL_CHANGE = re.compile(r"^(?:QoQ|YoY|MoM|%|증감(?:률)?|비중)$", re.I)


def _expand_year(two_or_four):
    return f"20{two_or_four}" if len(two_or_four) == 2 else two_or_four


def _table_col_period(token):
    token = token.strip()
    if _COL_CHANGE.fullmatch(token):
        return ("change", token.upper())
    if m := _COL_QUARTER.fullmatch(token):
        return _expand_year(m[1] or m[2]), f"Q{m[3]}"
    if m := _COL_EN_QUARTER.fullmatch(token):
        return _expand_year(m[2]), f"Q{m[1]}"
    if m := _COL_YEAR.fullmatch(token):
        return _expand_year(m[1] or m[2]), ""
    return None


def _norm_table_unit(raw):
    cleaned = " ".join(fold(raw).split())
    mapped = _TABLE_UNIT_ALIAS.get(compact(cleaned), cleaned)
    return mapped, normalize_quantity("1", row_unit=mapped)


def _parse_table_header(line):
    # Never align across side-by-side interleaved tables ("구 분 ... 구 분 ...").
    if len(re.findall(r"(?:구\s*분|category)\b", line, re.I)) > 1:
        return "interleaved"
    body = _ROW_HEAD.sub("", line, count=1).strip()
    tokens = body.split()
    if len(tokens) < 2:
        return None
    parsed = [_table_col_period(tok) for tok in tokens]
    if all(p is not None for p in parsed) and sum(p[0] != "change" for p in parsed) >= 2:
        return parsed
    return None


def comparison_rows(text, period, requested):
    """Locate requested rows for manual comparison only. Require one header and one unit."""
    from .cross_check_text import metrics

    lines = [line.strip() for line in text.splitlines() if line.strip()]
    headers = [(i, h) for i, line in enumerate(lines) if (h := _parse_table_header(line))]
    if len(headers) != 1:
        return
    index, columns = headers[0]
    if (columns == "interleaved" or columns.count(period) != 1 or len(set(columns)) != len(columns)
            or not index or not (unit := _TABLE_UNIT.fullmatch(lines[index - 1]))):
        return
    mapped, quantity = _norm_table_unit(unit[1])
    if not quantity or len(_TABLE_UNIT.findall(text)) != 1 or len(bases(text)) > 1:
        return
    context = compact(" ".join(lines[:index - 1])), frozenset(bases(text)), quantity.unit, quantity.scale
    candidates = {}
    for line in lines[index + 1:]:
        fields = line.split()
        if len(fields) <= len(columns):
            continue
        label = " ".join(fields[:-len(columns)])
        matches = requested & metrics(label)
        if len(matches) != 1:
            continue
        metric, = matches
        if compact(label) != compact(metric):
            continue
        values = fields[-len(columns):]
        if not all(_TABLE_CELL.fullmatch(v.lstrip("△▲")) for v in values):
            continue
        raw = values[columns.index(period)]
        # The full-cell check above only accepts commas in groups of three, as in _table_numeric.
        number = normalize_quantity(re.sub(r"^[△▲]", "-", raw).replace(",", ""), row_unit=mapped)
        if number and number.unit == quantity.unit:
            candidates.setdefault(metric, []).append((number.amount, line))
    for metric, cells in candidates.items():
        if len(cells) == 1:
            yield metric, context, *cells[0]


def _table_row_metric(wanted, row_label, parent_metrics=frozenset()):
    """Match a full table row label (handling Korean PDF character spacing, footnote stars, and parent financial metrics)."""
    clean_row = re.sub(r"[*†‡]+$", "", row_label).strip()
    if not clean_row:
        return None
    base_row = re.sub(r"\s*\([^()]*\)\s*$", "", clean_row).strip()
    display = "".join(base_row.split()) if re.search(r"[가-힣]", base_row) else base_row
    target = compact(wanted)
    if target in (compact(clean_row), compact(base_row)):
        return display
    # Allow explicit YoY/QoQ/change suffixes on the same row label.
    no_change = re.sub(
        r"(?:\s*(?:전년\s*(?:동기\s*)?대비|전분기\s*대비|YoY|QoQ|증감률|증감|변화율))+$",
        "", wanted, flags=re.I
    ).strip()
    if no_change and compact(no_change) in (compact(clean_row), compact(base_row)):
        return display
    # For a breakdown row (e.g. '전지' under '매 출 액'), allow the parent row's verified financial metric only.
    row_fin = annual_comparison.metrics(display)
    wanted_fin = annual_comparison.metrics(no_change or wanted)
    if not row_fin and wanted_fin and wanted_fin <= parent_metrics:
        no_fin = re.sub(
            r"(?:\s*(?:매출액|매출|영업이익|당기순이익|순이익|자산|부채|자본|사업부))+$",
            "", no_change or wanted, flags=re.I
        ).strip()
        if no_fin and compact(no_fin) in (compact(clean_row), compact(base_row)):
            fin_label = next(iter(wanted_fin))
            return f"{display} {fin_label}"
    return None


def _table_context_from_page(lines, body):
    """Locate the immediately governing single-table header, unit, and preceding rows above a unique cited row."""
    if not body:
        return None, None, [], ""
    page_lines = list(_sentences(body))
    cited_keys = [_key(line) for line in lines]
    matches = [i for i in range(len(page_lines) - len(cited_keys) + 1)
               if [_key(page_lines[i + k]) for k in range(len(cited_keys))] == cited_keys]
    if len(matches) != 1:
        return None, None, [], ""
    start = matches[0]
    header_idx, columns = None, None
    for i in range(start - 1, -1, -1):
        line = page_lines[i]
        if _REVOKED.search(line) or _EXAMPLE.search(line) or _TABLE_UNIT.search(line):
            return None, None, [], ""
        parsed = _parse_table_header(line)
        if parsed == "interleaved":
            return None, None, [], ""
        if parsed:
            header_idx, columns = i, parsed
            break
    if header_idx is None:
        return None, None, [], ""
    declared = []
    header_bases = set()
    for line in page_lines[max(0, header_idx - 6):header_idx + 1]:
        header_bases.update(bases(line))
    for line in page_lines[max(0, header_idx - 4):header_idx]:
        for match in _TABLE_UNIT.finditer(line):
            mapped, norm = _norm_table_unit(match[1])
            if norm:
                declared.append((match[1].strip(), mapped, norm))
    if len({(n.unit, n.scale) for _, _, n in declared}) != 1:
        return None, None, [], ""
    table_basis = next(iter(header_bases)) if len(header_bases) == 1 else ""
    return columns, declared[0], page_lines[header_idx + 1:start], table_basis


def _row_fin_metrics(line):
    cells = list(_TABLE_CELL.finditer(line))
    if not cells:
        return frozenset()
    row_label = line[:cells[0].start()].strip(" *•∙·▪")
    clean = re.sub(r"[*†‡]+$", "", row_label).strip()
    display = "".join(clean.split()) if re.search(r"[가-힣]", clean) else clean
    return frozenset(annual_comparison.metrics(display))


def _table_fits(proposed, observed, *, is_change=False):
    """Match a proposed period against a table column period, including short header labels ('18년연간, '19.2Q) and YoY spans."""
    if _fits(proposed, observed):
        return True
    if not proposed:
        return True
    cleaned = proposed.strip()
    if parsed := _table_col_period(cleaned):
        if parsed[0] != "change":
            return parsed == observed
    # Allow compact tokens inside a short phrase like "'18년연간 YoY" or "‘18년末".
    for token in cleaned.split():
        if parsed := _table_col_period(token):
            if parsed[0] != "change" and parsed == observed:
                return True
    if is_change:
        years = _YEAR.findall(cleaned)
        if len(years) == 2 and years[1] == observed[0] and int(years[1]) - int(years[0]) == 1:
            return True
    return False


def _numeric_table_context(lines, body):
    declared = []
    for line in lines:
        for match in _TABLE_UNIT.finditer(line):
            mapped, norm = _norm_table_unit(match[1])
            if norm:
                declared.append((match[1].strip(), mapped, norm))
    header_idx, columns = None, None
    for i, line in enumerate(lines):
        parsed = _parse_table_header(line)
        if parsed == "interleaved":
            return
        if parsed:
            header_idx, columns = i, parsed
            break
    preceding_rows = []
    page_table_basis = ""
    if columns and len({(n.unit, n.scale) for _, _, n in declared}) == 1:
        unit_info = declared[0]
        data_lines = lines[header_idx + 1:]
        if body:
            page_lines = list(_sentences(body))
            first_key = _key(lines[0])
            idx_hits = [i for i, pl in enumerate(page_lines) if _key(pl) == first_key]
            if len(idx_hits) == 1:
                hdr_b = set()
                for pl in page_lines[max(0, idx_hits[0] - 5):idx_hits[0] + 1]:
                    hdr_b.update(bases(pl))
                if len(hdr_b) == 1:
                    page_table_basis = next(iter(hdr_b))
    else:
        columns, unit_info, preceding_rows, page_table_basis = _table_context_from_page(lines, body)
        if not columns or not unit_info:
            return None
        data_lines = lines
    return columns, unit_info, data_lines, preceding_rows, page_table_basis


def _table_change_periods(columns):
    """Map each QoQ or YoY column to the period it compares against."""
    change_period = {}
    recent_levels = []
    for idx, col in enumerate(columns):
        if col[0] == "change":
            if recent_levels:
                if col[1] == "YOY":
                    same_kind = [c for c in recent_levels[:-1] if c[1] == recent_levels[-1][1]]
                    change_period[idx] = same_kind[-1] if same_kind else (
                        recent_levels[-2] if len(recent_levels) >= 2 else recent_levels[-1])
                else:
                    change_period[idx] = recent_levels[-2] if len(recent_levels) >= 2 else recent_levels[-1]
        else:
            recent_levels.append(col)
    return change_period


def _table_numeric(item, lines, doc, body=""):
    """Bind a cell in a cited financial table with an explicit unit header and aligned period columns."""
    if not lines or not item.unit or not item.metric or not re.search(r"\d", item.value):
        return
    context = _numeric_table_context(lines, body)
    if context is None:
        return
    columns, unit_info, data_lines, preceding_rows, page_table_basis = context
    display_unit, mapped_unit, table_norm = unit_info
    is_percent = compact(item.unit) == "%"
    if not is_percent:
        _, item_norm = _norm_table_unit(item.unit)
        if not item_norm or (item_norm.unit, item_norm.scale) != (table_norm.unit, table_norm.scale):
            return
    level_columns = [c for c in columns if c[0] != "change"]
    change_period = _table_change_periods(columns)
    block = "\n".join(lines)
    if item.subject:
        name = _label(item.subject, block)
        if name is None:
            return
    else:
        name = ""
    block_bases = bases(block)
    basis = next(iter(block_bases)) if len(block_bases) == 1 else page_table_basis
    wanted_val = compact(item.value).replace(",", "").rstrip("%")
    change_hint = f"{item.metric} {item.period}"
    parent_metrics = frozenset()
    for prev in preceding_rows:
        if found_fin := _row_fin_metrics(prev):
            parent_metrics = found_fin
    for line in data_lines:
        if _TABLE_UNIT.search(line) or _ROW_HEAD.match(line):
            continue
        cells = list(_TABLE_CELL.finditer(line))
        if not cells:
            continue
        row_label = line[:cells[0].start()].strip(" *•∙·▪")
        if not row_label:
            continue
        if found_fin := _row_fin_metrics(line):
            parent_metrics = found_fin
        clean_metric = _table_row_metric(item.metric, row_label, parent_metrics)
        if clean_metric is None:
            continue
        values = [m[0] for m in cells]
        if len(values) == len(columns):
            indexed = list(enumerate(zip(columns, values, strict=True)))
        elif not is_percent and all("%" not in v for v in values) and len(values) == len(level_columns):
            indexed = [(None, pair) for pair in zip(level_columns, values, strict=True)]
        else:
            continue
        for col_idx, (col, cell) in indexed:
            if cell == "-":
                continue
            if col[0] == "change":
                kind = col[1]
                has_pct = "%" in cell
                if is_percent != has_pct:
                    continue
                if kind == "YOY" and not re.search(r"YoY|전년|증감|변화", change_hint, re.I):
                    continue
                if kind == "QOQ" and not re.search(r"QoQ|전분기|직전\s*분기", change_hint, re.I):
                    continue
                if kind not in ("YOY", "QOQ"):
                    continue
                cell_clean = compact(cell).replace(",", "").rstrip("%")
                if cell_clean.lstrip("+") != wanted_val.lstrip("+") or (cell_clean.startswith("-") != wanted_val.startswith("-")):
                    continue
                col_period = change_period.get(col_idx, ("", ""))
                if not _table_fits(item.period, col_period, is_change=True):
                    continue
                if is_percent:
                    qty = ("%", Decimal(cell.rstrip("%").replace(",", "")))
                    lit = cell
                else:
                    norm = normalize_quantity(cell.replace(",", ""), row_unit=mapped_unit)
                    if not norm:
                        continue
                    qty = (norm.unit, norm.amount)
                    lit = f"{cell}{display_unit}"
                label_kind = {"YOY": "YoY", "QOQ": "QoQ"}.get(kind, kind)
                metric_out = f"{clean_metric} {label_kind}"
                yield Observation(doc, block, name, metric_out, col_period, lit, qty,
                                  basis=basis, prefix=row_label, from_table=True)
                continue
            if is_percent or "%" in cell:
                continue
            if compact(cell).replace(",", "") != wanted_val:
                continue
            if not _table_fits(item.period, col):
                continue
            norm = normalize_quantity(cell.replace(",", ""), row_unit=mapped_unit)
            if not norm:
                continue
            yield Observation(doc, block, name, clean_metric, col, f"{cell}{display_unit}",
                              (norm.unit, norm.amount), basis=basis, prefix=row_label, from_table=True)
