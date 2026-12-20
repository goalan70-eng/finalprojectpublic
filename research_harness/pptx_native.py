"""Bounded native PPTX evidence. Cached source coordinates are never inferred from order."""

from collections import defaultdict
from decimal import Decimal, InvalidOperation, localcontext
from io import BytesIO
import re

from lxml.etree import XMLSyntaxError
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE

from .office import C, paragraphs

UNITS = (
    (r"천\s*대|thousands? of vehicles", "천 대", "vehicles", 1000),
    (r"%p|%포인트|퍼센트포인트|percentage[ -]points?", "%p", "percentage_points", 1),
    (r"%|퍼센트|percent(?:age)?", "%", "percent", 1),
    (r"대|vehicles?", "대", "vehicles", 1),
)
METRICS = (
    (r"판매\s*비중|sales share", "sales_share"),
    (r"판매량|(?:\bvehicle )?\bsales\b", "sales"),
    (r"생산량|\bproduction\b", "production"),
)


class Unbound(ValueError):
    """A source's native values cannot safely be associated with a business identity."""


def pick(values, reason):
    distinct = {value for value in values if value is not None}
    if len(distinct) > 1:
        raise Unbound(reason)
    return next(iter(distinct), None)


def unit(text):
    for pattern, label, base, scale in UNITS:
        if re.fullmatch(pattern, text.strip(), re.I):
            return label, base, scale
    return None


def metric(text):
    share_pattern, share = METRICS[0]
    remainder = re.sub(share_pattern, "", text, flags=re.I)
    return pick([share if remainder != text else None] +
                [label for pattern, label in METRICS[1:] if re.search(pattern, remainder, re.I)],
                "conflicting_metrics")


def classification(text):
    if re.search(r"실적\s*(?:아님|여부)|미확정|\bunconfirmed\b|\bnot\s+(?:actual|forecast)\b", text, re.I):
        return None
    values = []
    for label, pattern in (("preliminary", r"잠정|\bpreliminary\b"), ("estimate", r"추정|\bestimat(?:e|ed|es)\b")):
        if re.search(pattern, text, re.I):
            values.append(label)
    actual_text = re.sub(r"(?:잠정|추정)\s*실적", "", text)
    if re.search(r"실적|확정|\bactuals?\b", actual_text, re.I):
        values.append("actual")
    if re.search(r"전망|예측|\bforecast\b|\bprojection\b", text, re.I):
        values.append("forecast")
    return pick(values, "conflicting_classification")


def period(text):
    match = re.fullmatch(r"(?:(달력|회계|CY|FY)\s*)?((?:19|20)\d{2})(?:\s*년)?"
                         r"(?:\s*(?:([1-4])\s*분기|Q([1-4])))?", text.strip(), re.I)
    if not match:
        raise Unbound("unbound_period")
    basis, year, ko, en = match.groups()
    quarter = ko or en
    basis = {"달력": "calendar", "CY": "calendar", "회계": "fiscal", "FY": "fiscal"}.get(
        (basis or "").upper())
    return (f"{year}-Q{quarter}" if quarter else year), basis


def field(labels, name):
    return pick((match.group(1).strip() for label in labels
                 if (match := re.fullmatch(r"(?:" + name + r")\s*[:：]\s*(.+)", label, re.I))),
                "conflicting_source_labels")


def entity(text):
    return pick(re.findall(r"(?<!\w)([A-Z][A-Z0-9]*사)(?!\w)", text), "conflicting_entity")


def region(text):
    aliases = {"북미": "북미", "north america": "북미", "전 세계": "전 세계",
               "전세계": "전 세계", "worldwide": "전 세계", "유럽": "유럽", "europe": "유럽"}
    return pick((value for label, value in aliases.items()
                 if re.search(r"(?<!\w)" + label + r"(?!\w)", text, re.I)), "conflicting_region")


def decimal(raw):
    if not raw or len(raw) > 96 or not re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?", raw):
        raise Unbound("invalid_number")
    try:
        number = Decimal(raw)
    except InvalidOperation as error:
        raise Unbound("invalid_number") from error
    if abs(number.adjusted()) > 64:
        raise Unbound("invalid_number")
    return number


def display(raw, ratio):
    number = decimal(raw)
    with localcontext() as ctx:
        ctx.prec = max(28, len(number.as_tuple().digits) + 2)
        return format(number.scaleb(2) if ratio else number, "f")


def index(node, key):
    raw = node.get(key, "") if node is not None else ""
    if len(raw) > 8 or not re.fullmatch(r"\d+", raw):
        raise Unbound("invalid_native_index")
    return int(raw)


def cache(series, tag, forms):
    parent = series.find(C + tag)
    choices = [] if parent is None else [
        elem for elem in parent.iter() if elem.tag.removeprefix(C) in forms
    ]
    if len(choices) != 1:
        raise Unbound("unsupported_cache")
    node = choices[0]
    count = index(node.find(C + "ptCount"), "val")
    if not 0 < count <= 10000:
        raise Unbound("invalid_native_index")
    indexed = {}
    for pt in node.findall(C + "pt"):
        i = index(pt, "idx")
        if i in indexed or i >= count:
            raise Unbound("invalid_native_index")
        indexed[i] = pt.findtext(C + "v")
    return count, indexed, node.findtext(C + "formatCode", "General")


def percent_format(code):
    """Excel % outside quotes/escapes scales a ratio. Inspect each numeric section."""
    clean = re.sub(r'"[^"]*"|\\.|_.|\*.|\[[^\]]*\]', "", code)
    sections = [s for s in clean.split(";")[:3] if re.search(r"[0#?]", s)]
    return pick(("%" in s for s in sections), "mixed_number_format")


def geo_subtitle(chart, shapes):
    """Single-chart report layout: only a labelled, aligned subtitle just above it."""
    labels = []
    for shape in shapes:
        if not shape.has_text_frame or not shape.text:
            continue
        gap = chart.top - shape.top - shape.height
        if abs(shape.left - chart.left) > 900000 or not -150000 <= gap <= 900000:
            continue
        if re.fullmatch(r"달력 기준 [1-4]분기,\s*(?:확정\s+)?(?:판매량|생산량)\s*\([^()]+\)",
                        shape.text.strip()):
            labels.append(shape.text.strip())
    return pick(labels, "conflicting_subtitles")


def units_from(labels):
    hints = [field(labels, r"단위|unit")]
    for label in labels:
        match = re.search(r"\(([^()]+)\)\s*$", label)
        if match and (unit(match[1]) or metric(label[:match.start()])):
            hints.append(match[1])
        if unit(label):
            hints.append(label)
    original = list(dict.fromkeys(value for value in hints if value))
    return pick((unit(value) or ("", "", 0) for value in original), "conflicting_units"), original


def linked_condition(chart, shapes, tables):
    """Recognize a nearby note that explicitly refers to a table and names the chart scope."""
    notes = []
    for shape in shapes:
        if not shape.has_text_frame:
            continue
        gap = shape.top - chart.top - chart.height
        if abs(shape.left - chart.left) > 900000 or not 0 <= gap <= 900000:
            continue
        match = re.fullmatch(r"표\s*(\d+)의\s+(.+?)\s+실적 행을 사용했습니다\.", shape.text.strip())
        if match and tables.count(match[1]) == 1 and match[2] in chart.name:
            notes.append(match[2])
    return pick(notes, "conflicting_source_labels")


def native_shape(shape, part, path, slide):
    return {"slide": slide, "slide_part": part, "shape_id": shape.shape_id,
            "shape_name": shape.name, "shape_path": path}


def shapes_in(shapes, parent=()):
    for ordinal, shape in enumerate(shapes, 1):
        path = (*parent, ordinal)
        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            yield from shapes_in(shape.shapes, path)
        else:
            yield shape, path


def reading(raw, unit_info, dimensions, location, label, ratio=False):
    printed_unit, base_unit, scale = unit_info
    return {"value": display(raw, ratio), "native_value": raw, "unit": printed_unit,
            "base_unit": base_unit, "scale": scale,
            "numeric_encoding": "excel_percentage_ratio" if ratio else "source_unit",
            "source_label": label, "native_locator": location, **dimensions}


def item(kind, source, title, rows, plot=False, gaps=()):
    return {"kind": kind, "title": title, "definition": title,
            "scope": " · ".join(dict.fromkeys(row["region"] for row in rows)),
            "unit": rows[0]["unit"], "rows": rows, "plot": plot,
            "locator": {"kind": "slide", "number": source["slide"], "printed_label": None},
            "native_source": source, "source_part": source.get("chart_part", source["slide_part"]),
            "missing_values": list(gaps)}


def chart_items(pkg, shape, location, subtitle, condition):
    chart = shape.chart
    chart_path = str(chart.part.partname).lstrip("/")
    location = {**location, "chart_part": chart_path, "structure": "chart"}
    root = pkg.xml(chart_path)
    plot_area = root.find(".//" + C + "plotArea")
    plots = [] if plot_area is None else [node for node in plot_area
                                         if node.tag.endswith("Chart")]
    if len(plots) != 1 or plots[0].tag not in {C + "barChart", C + "lineChart"}:
        raise Unbound("unsupported_chart_type")
    plot = plots[0]
    grouping = plot.find(C + "grouping")
    if grouping is not None and grouping.get("val") not in {"standard", "clustered"}:
        raise Unbound("unsupported_chart_grouping")
    title_node = root.find(f".//{C}chart/{C}title")
    title_lines = paragraphs(title_node) if title_node is not None else []
    title = " ".join(title_lines)
    labels = list(title_lines)
    for target, kind in pkg.relationships(chart_path).values():
        if kind == "chartUserShapes":
            labels.extend(paragraphs(pkg.xml(target)))
    rows, gaps, seen = [], [], set()
    axes = plot_area.findall(C + "valAx")
    axis_formats = [style.get("formatCode", "") for axis in axes for style in axis.findall(C + "numFmt")]
    axis_unit_labels = [label for axis in axes for title_node in axis.findall(C + "title")
                        for label in paragraphs(title_node)]
    axis_ratio = pick((percent_format(code) for code in axis_formats), "mixed_axis_format")
    series_nodes = plot.findall(C + "ser")
    if len(chart.series) != len(series_nodes):
        raise Unbound("unsupported_series_mapping")
    native_series = []
    for native in series_nodes:
        name = native.findtext(f"{C}tx//{C}v", "").strip()
        series_idx = index(native.find(C + "idx"), "val")
        order = index(native.find(C + "order"), "val")
        if series_idx in seen:
            raise Unbound("invalid_native_index")
        seen.add(series_idx)
        native_series.append((order, series_idx, name, native))
    if sorted(row[0] for row in native_series) != list(range(len(series_nodes))):
        raise Unbound("invalid_series_order")
    if sorted(str(series.name).strip() for series in chart.series) != sorted(
            row[2] for row in native_series):
        raise Unbound("unsupported_series_mapping")
    for order, series_idx, name, native in sorted(native_series):
        if not name:
            raise Unbound("unbound_series")
        local_labels = [*labels, name]
        if subtitle and metric(subtitle) and metric(subtitle) in {metric(name), metric(title)}:
            local_labels.append(subtitle)
        unit_info, unit_labels = units_from([*local_labels, *axis_unit_labels])
        group_metric = pick((metric(label) for label in local_labels), "conflicting_metrics")
        group_entity = pick((field(local_labels, r"기업|entity"), entity(name), entity(title)),
                            "conflicting_entity")
        group_region = pick((field(local_labels, r"지역|region"), region(name), region(title)),
                            "conflicting_region")
        if not group_metric or not group_entity or not group_region:
            raise Unbound("unbound_business_dimensions")
        explicit_status = field(local_labels, r"분류|classification")
        status = pick((classification(label) for label in (name, explicit_status or "", subtitle or "",
                      title if len(title_lines) == 1 else "") if label), "conflicting_classification")
        qualification = pick((field(local_labels, r"조건|집계 범위|condition|scope"), condition),
                             "conflicting_source_labels")
        scenario = field(local_labels, r"시나리오|scenario")
        count, cats, _ = cache(native, "cat", {"strCache", "strLit"})
        value_count, values, value_format = cache(native, "val", {"numCache", "numLit"})
        if value_count != count or len(cats) != count or any(not value for value in cats.values()):
            raise Unbound("missing_category_index")
        value_ratio = percent_format(value_format)
        if value_ratio is not None and axis_ratio is not None and value_ratio != axis_ratio:
            raise Unbound("conflicting_number_formats")
        ratio = value_ratio is True or axis_ratio is True
        if ratio and unit_info is None:
            unit_info = unit("%")
        if not unit_info or not unit_info[0]:
            raise Unbound("unknown_unit")
        if ratio and unit_info[1] != "percent":
            raise Unbound("conflicting_units")
        periods = set()
        for i, label in sorted(cats.items()):
            normalized, basis = period(label)
            if (normalized, basis) in periods:
                raise Unbound("ambiguous_category")
            periods.add((normalized, basis))
            loc = {**location, "series_index": series_idx, "series_order": order,
                   "category_index": i}
            if values.get(i) in (None, ""):
                gaps.append(loc)
                continue
            dimensions = {"period": label, "reporting_period": normalized, "calendar_basis": basis,
                          "scenario": scenario, "series_label": name, "entity": group_entity,
                          "region": group_region, "metric": group_metric,
                          "classification": status or "unknown", "qualification": qualification,
                          "source_labels": local_labels, "source_unit_labels": unit_labels, "cache_number_format": value_format,
                          "axis_number_formats": axis_formats}
            rows.append(reading(values[i], unit_info, dimensions, loc, label, ratio))
    if not rows:
        raise Unbound("no_cached_values")
    if len({row["unit"] for row in rows}) != 1:
        raise Unbound("conflicting_units")
    keys = [tuple(row[key] for key in ("entity", "region", "metric", "reporting_period",
                                     "calendar_basis", "classification", "qualification", "scenario"))
            for row in rows]
    if len(keys) != len(set(keys)):
        raise Unbound("ambiguous_series_binding")
    axes = [(row["period"], row["series_label"]) for row in rows]
    rectangular = len(axes) == len({period for period, _ in axes}) * len({name for _, name in axes})
    plot_ok = not gaps and rectangular and len(axes) == len(set(axes))
    return item("chart", location, title or rows[0]["series_label"], rows, plot_ok, gaps)


HEADERS = {
    "기업": "entity", "company": "entity", "지역": "region", "region": "region",
    "집계 기간": "period", "기간": "period", "period": "period", "지표": "metric", "metric": "metric",
    "분류": "classification", "status": "classification", "값": "value", "value": "value",
    "단위": "unit", "unit": "unit", "집계 범위": "qualification", "condition": "qualification",
}


def table_items(shape, location):
    source = {**location, "structure": "table"}
    table = shape.table
    if not len(table.rows):
        raise Unbound("empty_table")
    columns = {}
    for i, cell in enumerate(table.rows[0].cells):
        key = HEADERS.get(" ".join(cell.text.lower().split()))
        if cell.is_spanned or cell.is_merge_origin or (key and key in columns):
            raise Unbound("unbound_table_header")
        if key:
            columns[key] = i
    if not {"period", "metric", "value", "unit", "entity", "region"} <= columns.keys():
        raise Unbound("unbound_table_header")
    source["columns"] = {field: index + 1 for field, index in columns.items()}
    groups = defaultdict(list)
    refused = []
    for i, row in enumerate(table.rows, 1):
        if i == 1 or not any(cell.text.strip() for cell in row.cells):
            continue
        loc = {**source, "row": i, "column": columns["value"] + 1}
        try:
            cells = {key: row.cells[col] for key, col in columns.items()}
            if any(cell.is_spanned or cell.is_merge_origin for cell in cells.values()):
                raise Unbound("merged_fact_cells")
            values = {key: cell.text.strip() for key, cell in cells.items()}
            raw_period = values["period"]
            normalized, basis = period(raw_period)
            row_metric = metric(values["metric"])
            row_unit = unit(values["unit"])
            if not row_unit or not row_metric or not values["entity"] or not values["region"]:
                raise Unbound("unbound_table_row")
            row_status = classification(values.get("classification", "")) or "unknown"
            dimensions = {"period": raw_period, "reporting_period": normalized, "calendar_basis": basis,
                          "scenario": None, "entity": values["entity"], "region": values["region"],
                          "metric": row_metric, "classification": row_status,
                          "qualification": values.get("qualification") or None}
            row_data = reading(values["value"], row_unit, dimensions, loc, values["metric"])
            row_data["source_fields"] = {k: v for k, v in values.items() if k != "value"}
            row_data["source_headers"] = [cell.text for cell in table.rows[0].cells]
            row_data["source_row"] = [cell.text for cell in row.cells]
            group = (values["entity"], values["region"], values["metric"],
                     values.get("classification", ""), row_unit, dimensions["qualification"])
            groups[group].append(row_data)
        except Unbound as error:
            refused.append({"reason": str(error), "native_locator": loc})
    items = [item("table", source, " · ".join(x for x in group[:4] if x), rows)
             for group, rows in groups.items()]
    return items, refused


def reconcile(artifacts, refusals):
    """Compare only equal source-asserted dimensions, never infer missing scope."""
    bindings = defaultdict(list)
    for artifact in artifacts:
        for row in artifact["rows"]:
            identity = tuple(row[key] for key in ("entity", "region", "metric", "reporting_period",
                                                   "calendar_basis", "classification", "qualification",
                                                   "scenario", "base_unit", "scale"))
            if row["calendar_basis"] and row["classification"] != "unknown":
                bindings[identity].append(row)
    rejected = set()
    disputed = []
    agreement = []
    for rows in bindings.values():
        kinds = {row["native_locator"]["structure"] for row in rows}
        if kinds != {"chart", "table"}:
            continue
        if len({Decimal(row["value"]) for row in rows}) == 1:
            agreement.extend(row["native_locator"] for row in rows)
            continue
        for row in rows:
            rejected.add(id(row))
            refusals.append({"reason": "chart_table_disagreement", "native_locator": row["native_locator"]})
            disputed.append(row)
    for artifact in artifacts:
        if any(id(row) in rejected for row in artifact["rows"]):
            artifact["rows"] = [row for row in artifact["rows"] if id(row) not in rejected]
            artifact["plot"] = False
    return agreement, disputed


def extract(original, pkg):
    # Reject DTDs before python-pptx walks package relationships. Normalize NULs
    # for ASCII markup detection in UTF-16/32 ZIP parts.
    for entry in pkg.archive.infolist():
        if entry.filename.lower().endswith((".xml", ".rels")):
            if entry.file_size > 16 * 1024 * 1024:
                raise ValueError("Unsupported XML part")
            data = pkg.archive.read(entry).replace(b"\x00", b"").upper()
            if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
                raise ValueError("Unsupported XML part")
    try:
        presentation = Presentation(BytesIO(original))
    except XMLSyntaxError as error:
        raise ValueError("Invalid PPTX XML part") from error
    slides, items, refusals = {}, [], []
    sources = [(slide, list(shapes_in(slide.shapes))) for slide in presentation.slides]
    table_numbers = [match[1] for _, shapes in sources for shape, _ in shapes
                     if shape.has_table and (match := re.match(r"표\s*(\d+)\b", shape.name))]
    for slide_no, (slide, shapes) in enumerate(sources, 1):
        part = str(slide.part.partname).lstrip("/")
        local_items, local_refusals = [], []
        slides[part] = local_items, local_refusals
        chart_count = sum(shape.has_chart for shape, _ in shapes)
        for shape, path in shapes:
            if not (shape.has_chart or shape.has_table):
                continue
            location = native_shape(shape, part, path, slide_no)
            if shape.has_chart:
                location["chart_part"] = str(shape.chart.part.partname).lstrip("/")
                location["structure"] = "chart"
            try:
                if shape.has_chart:
                    scoped = chart_count == 1 and len(path) == 1
                    subtitle = geo_subtitle(shape, slide.shapes) if scoped else None
                    condition = linked_condition(shape, slide.shapes, table_numbers) if scoped else None
                    local_items.append(chart_items(pkg, shape, location, subtitle, condition))
                else:
                    datasets, unbound_rows = table_items(shape, location)
                    local_items.extend(datasets)
                    local_refusals.extend(unbound_rows)
            except Unbound as error:
                local_refusals.append({"reason": str(error), "native_locator": location})
        items.extend(local_items)
        refusals.extend(local_refusals)
    agreement, disputed = reconcile(items, refusals)
    for part, (local_items, local_refusals) in slides.items():
        local_items[:] = [artifact for artifact in local_items if artifact["rows"]]
        local_refusals.extend(failure for failure in refusals if failure not in local_refusals
                              and failure["native_locator"]["slide_part"] == part)
        slides[part] = (local_items, local_refusals,
                        [loc for loc in agreement if loc["slide_part"] == part],
                        [row for row in disputed if row["native_locator"]["slide_part"] == part])
    return slides
