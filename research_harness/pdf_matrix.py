"""Interpret explicitly labeled axes of a native PDF grid."""

from dataclasses import dataclass
from decimal import Decimal
import re

from .docx_tables import HEADER_KEYS, NUMBER, STATUS
from .measurements import parse_number
from .reporting_periods import basis_name, fiscal_calendar_close, parse_period

PARSER = "pdf-research-matrix-v3"
MATRIX_PARSERS = frozenset({PARSER, "pdf-research-matrix-v1", "pdf-research-matrix-v2"})
SECTIONED_FISCAL_GRID = "lines/fiscal-row-groups"
ROLES = {label.casefold(): role for label, role in HEADER_KEYS.items()} | {
    "entity":"entity", "company":"entity", "country":"region", "country/region":"region",
    "region":"region", "metric":"metric", "period":"period", "year":"period",
    "calendar period":"period", "fiscal period":"period", "calendar year":"period", "fiscal year":"period",
    "calendar quarter":"period", "fiscal quarter":"period", "status":"classification",
    "classification":"classification", "unit":"unit", "scope":"qualification", "scenario":"scenario",
    "basis":"basis", "period basis":"basis",
}
METRICS = {
    "sales":"판매량", "vehicle sales":"판매량", "vehicle production":"생산량", "production":"생산량",
    "operating income":"Operating income", "operating profit":"Operating profit",
    "operating margin":"Operating margin", "sales revenue":"Sales revenue",
    "revenue":"Revenue", "sales share":"판매 비중",
}
MEASURE_UNITS = {
    "판매량":{"대","units"}, "생산량":{"대","units"}, "판매 비중":{"%"},
    "Operating margin":{"%"}, "영업이익률":{"%"},
    **{label:{"USD","JPY","EUR","KRW"} for label in
       ("Revenue","Sales revenue","Operating income","Operating profit","매출액","영업이익")},
}
CLASSES = STATUS | {"historical actual":"actual", "actuals":"actual", "result":"actual", "results":"actual",
                    "forecasts":"forecast", "preliminary":"preliminary", "estimate":"estimate",
                    "estimated":"estimate", "unknown":"unknown", "미분류":"unknown",
                    "잠정치":"preliminary", "추정치":"estimate"}
_STATUS_SUFFIX = re.compile(r"\s+(actual|forecast|results?|forecasts|preliminary|estimate|실적|전망|잠정)$", re.I)
_STATUS_PREFIX = re.compile(r"^(actual|forecast|preliminary|estimate|실적|전망|잠정)\s+", re.I)
_METRIC = re.compile(r"^metric\s*:\s*(.+)$", re.I)
_UNIT_IN_HEADER = re.compile(r"^(.+?)\s*\(([^()]+)\)$")
_AMOUNT_UNIT = re.compile(r"\s*(%p|%)$", re.I)
_CUMULATIVE = re.compile(r"\s+(YTD|year.to.date|cumulative|누적)$", re.I)
STANDALONE = re.compile(r"\b(?:standalone|quarter.only)\b|분기\s*단독", re.I)
_FISCAL_YEAR_END = re.compile(r"^fiscal year ended [A-Za-z]+ (?:[1-9]|[12][0-9]|3[01])$", re.I)
_FISCAL_COLUMN = re.compile(r"^FYE\s+([A-Za-z]{3,9})\.?\s+([1-9]|[12][0-9]|3[01])[, ]+((?:19|20)\d{2})$", re.I)
_ENGLISH_MONTHS = "January February March April May June July August September October November December".split()
_REPORTED_CHANGE = re.compile(r"^(?:(?:19|20)\d{2}\s+)?(?:YoY|year.over.year)\s+"
                              r"(?:change|growth|growth rate|증감률|성장률)(?:\s*\(%\))?$", re.I)


@dataclass(frozen=True)
class Axis:
    mode: str
    roles: dict
    labels: dict
    headers: int
    status_row: bool = False
    basis: str | None = None
    unit_headers: dict | None = None
    fiscal_year_end: str | None = None


def reported_change(text):
    return _REPORTED_CHANGE.fullmatch(text) is not None


def metric_label(text):
    return METRICS.get(text.casefold(), text)


def compatible_measure(metric, unit):
    return metric not in MEASURE_UNITS or unit in MEASURE_UNITS[metric]


def period_label(text):
    for probe in (_STATUS_SUFFIX, _STATUS_PREFIX):
        if match := probe.search(text):
            return (text[:match.start()] if probe is _STATUS_SUFFIX else text[match.end():]), CLASSES[match[1].casefold()]
    return text, None


def period_context(text):
    """Retain cumulative qualifiers separately from a bound quarter endpoint."""
    if match := _CUMULATIVE.search(text):
        return text[:match.start()], match[1]
    return text, None


def explicit_measure(text):
    name = text.removeprefix("Metric: ").strip()
    if name.casefold() in METRICS or _METRIC.fullmatch(text):
        return metric_label(name)
    if name in ("판매량", "생산량", "판매 비중", "매출액", "영업이익", "영업이익률"):
        return name
    return None


def without_unit(text, unit_parser):
    if (pair := _UNIT_IN_HEADER.fullmatch(text)) and unit_parser(pair[2]):
        return pair[1].strip(), pair[2]
    return text, None


def number(text, locale=None):
    """Accept only one visible number, with an optional percent or pp marker."""
    unit = None
    clean = text.strip().replace("−", "-")
    if clean.startswith("(") and clean.endswith(")"):
        clean = clean[1:-1].strip()
        negative = True
    else:
        negative = False
    if match := _AMOUNT_UNIT.search(clean):
        unit = match[1].lower()
        clean = clean[:match.start()]
    if negative and clean.startswith(("-", "+")):
        return None
    if locale:
        parsed = parse_number(clean, locale)
        if parsed is None:
            return None
        value = parsed[0]
    elif NUMBER.fullmatch(clean):
        value = Decimal(clean.replace(",", ""))
    else:
        return None
    if abs(value) >= Decimal("1e12") or value.as_tuple().exponent < -12:
        return None
    return (-value if negative else value), unit


def matrix_axes(rows, unit_parser):
    """Select dimensions from headers; a data row never supplies missing headers."""
    headers = rows[0]
    roles = {}
    for column, raw in enumerate(headers):
        text, _ = without_unit(raw, unit_parser)
        if role := ROLES.get(text.casefold()):
            if role in roles:
                return None
            roles[role] = column
    basis = None
    if not roles and _FISCAL_YEAR_END.fullmatch(headers[0]):
        roles["metric"] = 0
        basis = "fiscal"
    if not roles.keys() & {"entity", "region", "metric", "period"}:
        return None
    values = [i for i in range(len(headers)) if i not in roles.values() and not reported_change(headers[i])]
    if not values:
        return None
    if (len(values) == 1 and "period" not in roles
            and without_unit(headers[values[0]], unit_parser)[0].casefold() in {"value", "값"}):
        return Axis("table_period", roles, {values[0]: None}, 1)
    if "period" in roles:
        labels = {c: explicit_measure(without_unit(headers[c], unit_parser)[0]) for c in values}
        return Axis("period_rows", roles, labels, 1) if all(labels.values()) else None
    def period_head(raw):
        text, _ = without_unit(raw, unit_parser)
        label, status = period_label(text)
        return parse_period(period_context(label)[0]), label, status
    found = [(c, period_head(headers[c])) for c in values]
    subordinate = len(rows)>2 and all(not rows[1][i] for i in roles.values())
    if subordinate and all(when and not (when.quarter or when.half or when.months or status)
                           for _,(when,_,status) in found):
        labels = {}
        for c,(_,label,_) in found:
            subdivision, status = period_label(rows[1][c])
            if re.fullmatch(r"Q[1-4]|H[12]|상반기|하반기",subdivision,re.I):
                labels[c] = (None,label+" "+subdivision,status)
        if len(labels)==len(values):
            return Axis("period_columns",roles,labels,2,basis=basis)
    if not all(when or re.fullmatch(r"[1-4]Q\d{2}", label, re.I) for _, (when, label, _) in found):
        return None
    second_level = subordinate and all(rows[1][i].casefold() in CLASSES for i in values)
    return Axis("period_columns", roles, dict(found), 2 if second_level else 1, second_level, basis)


def fiscal_columns(header):
    """Bind an unlabeled metric axis only when every period names its fiscal close."""
    if header[0] or len(header) < 3:
        return None
    labels, closures = {}, set()
    for column, original in enumerate(header[1:], 1):
        match = _FISCAL_COLUMN.fullmatch(original)
        if not match:
            return None
        month = next((m for m in _ENGLISH_MONTHS if match[1].casefold() in {m.casefold(),m[:3].casefold()}), None)
        close = fiscal_calendar_close(f"{month} {match[2]}") if month else None
        if not close:
            return None
        closures.add(close)
        labels[column] = (None,match[3],None)
    if len(closures) != 1 or len({label[1] for label in labels.values()}) != len(labels):
        return None
    return Axis("period_columns",{"metric":0},labels,1,basis="fiscal",fiscal_year_end=closures.pop())


def hierarchical_axes(rows, depth, unit_parser):
    """Resolve only typed labels along each independently proven column path."""
    roles, labels, units = {}, {}, {}
    for column, path in enumerate(zip(*rows[:depth], strict=True)):
        role = ROLES.get(path[0].casefold())
        if role and not any(path[1:]):
            if role in roles or role == "period":
                return None
            roles[role] = column
            continue
        periods, subdivisions, statuses, declarations = [], [], [], []
        for level, original in enumerate(path):
            if not original:
                continue
            label, unit = without_unit(original, unit_parser)
            if unit:
                declarations.append((level, unit))
            elif unit_parser(label):
                declarations.append((level, label))
                continue
            if label.casefold() in CLASSES:
                statuses.append(CLASSES[label.casefold()])
                continue
            label, classification = period_label(label)
            if classification:
                statuses.append(classification)
            period_text, _ = period_context(label)
            if re.fullmatch(r"Q[1-4]|H[12]|상반기|하반기", period_text, re.I):
                subdivisions.append(label)
            elif parse_period(period_text):
                periods.append(label)
            else:
                return None
        if len(periods) != 1 or len(subdivisions) > 1 or len(set(statuses)) > 1:
            return None
        text = " ".join(periods + subdivisions)
        if subdivisions and period_context(periods[0])[1]:
            return None
        if not parse_period(period_context(text)[0]):
            return None
        labels[column] = (None, text, statuses[0] if statuses else None)
        units[column] = declarations
    if not roles.keys() & {"entity", "region", "metric"} or not labels:
        return None
    return Axis("period_columns", roles, labels, depth, unit_headers=units)


def read_period(raw, basis, year=None):
    return parse_period(raw, basis, reference_year=year)


def merge_values(*items):
    values = {x for x in items if x}
    return next(iter(values), None), len(values) <= 1


def caption_metric(text):
    """A typed metric or a caption ending in a supported measure names the axis."""
    if not text:
        return None
    if explicit := explicit_measure(text.strip()):
        return explicit
    known = ("완성차 생산량", "완성차 판매량", *METRICS.keys())
    for label in sorted(known, key=len, reverse=True):
        if re.search(rf"(?<!\w){re.escape(label)}$", text.strip(), re.I):
            return metric_label(label)
    return None


def period_basis_from_header(text):
    lower = text.casefold().strip()
    if _FISCAL_YEAR_END.fullmatch(lower):
        return "fiscal"
    for value in ("calendar", "fiscal"):
        if lower in (f"{value} period", f"{value} year", f"{value} quarter"):
            return value
    return basis_name(text)
