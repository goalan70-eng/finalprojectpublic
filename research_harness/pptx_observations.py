"""Recover native PPTX grid and chart coordinates before business interpretation."""

from collections import Counter
import re
from xml.etree import ElementTree as ET

from . import office_units
from .office import A, C, P, R, paragraphs
from .office_display import display
from .office_tables import Slot, TableContext, header_band, inferred_header, merge_map, table_observations
from .pptx_native import Unbound, cache, decimal, index, percent_format
from .source_observations import Declaration, Observation


def enabled(node, key):
    return node.get(key) in ("1", "true")


def cell_text(cell):
    return "\n".join("".join(
        "\v" if run.tag == A+"br" else run.findtext(A+"t", "")
        for run in para
    ) for para in cell.findall(f"{A}txBody/{A}p"))


def _indent(cell):
    """Outline level and left margin of a cell's first paragraph (direct formatting only)."""
    props = cell.find(f"{A}txBody/{A}p/{A}pPr")
    if props is None:
        return 0
    level, margin = props.get("lvl", "0"), props.get("marL", "0")
    level = int(level) if level.isdigit() and len(level) < 3 else 0
    margin = int(margin) if margin.isdigit() and len(margin) < 10 else 0
    return level * 10_000_000 + margin


def _table_grid(node):
    rows = node.findall(A+"tr")
    width = len(node.findall(f"{A}tblGrid/{A}gridCol"))
    if not width or len(rows) * width > 50000 or any(len(row.findall(A+"tc")) != width for row in rows):
        raise Unbound("invalid_pptx_table_grid")
    grid, covers = {}, {}
    for row, tr in enumerate(rows, 1):
        for col, cell in enumerate(tr.findall(A+"tc"), 1):
            position = (row, col)
            covered = enabled(cell, "hMerge") or enabled(cell, "vMerge")
            owner = covers.get(position, position)
            issues = []
            if covered != (owner != position):
                issues.append("unresolved_merge_owner")
            elif covered:
                if (enabled(cell, "hMerge"), enabled(cell, "vMerge")) != (col != owner[1], row != owner[0]):
                    issues.append("unresolved_merge_owner")
            else:
                height = index(cell, "rowSpan") if "rowSpan" in cell.attrib else 1
                span = index(cell, "gridSpan") if "gridSpan" in cell.attrib else 1
                if not height or not span or row + height - 1 > len(rows) or col + span - 1 > width:
                    raise Unbound("invalid_pptx_table_merge")
                for target_row in range(row, row + height):
                    for target_col in range(col, col + span):
                        target = (target_row, target_col)
                        if target == position:
                            continue
                        if target in covers:
                            raise Unbound("overlapping_pptx_table_merge")
                        covers[target] = position
            if cell.find(f".//{A}fld") is not None:
                issues.append("unresolved_pptx_cell_field")
            grid[position] = Slot(cell_text(cell), owner, limitations=tuple(issues), indent=_indent(cell))
    # An inconsistent merge flag cannot establish header or row ownership.
    if any("unresolved_merge_owner" in slot.limitations for slot in grid.values()):
        raise Unbound("unresolved_merge_owner")
    return grid


def _header_depth(node, grid):
    """(header rows, basis): the native band by type contrast, else the legacy rules."""
    props = node.find(A+"tblPr")
    band, basis = header_band(grid)
    legacy = _legacy_header_depth(node, grid)
    if band > legacy:
        return band, basis
    flagged = props is not None and enabled(props, "firstRow")
    return legacy, ("first_row_flag" if flagged else "field_names") if legacy else "none"


def _legacy_header_depth(node, grid):
    props = node.find(A+"tblPr")
    if props is None or not enabled(props, "firstRow"):
        return inferred_header(grid)
    # A tabular group heading has a horizontal merge at the top and named
    # child headers directly below it. Treat an uncertain band as one row.
    groups = {slot.owner for pos, slot in grid.items()
              if pos[0] == 1 and slot.owner != pos and slot.owner[0] == 1}
    if len(node.findall(A+"tr")) > 2 and groups:
        children = [grid[2, col] for (row, col), slot in grid.items()
                    if row == 1 and slot.owner in groups]
        if all(child.owner[0] == 2 and child.raw.strip() and not child.limitations for child in children):
            if inferred_header({(row - 1, col): slot for (row, col), slot in grid.items() if row > 1}):
                return 2
    return 1


def _categories(series, tag):
    parent = series.find(C+tag)
    multi = None if parent is None else parent.find(f".//{C}multiLvlStrCache")
    if multi is None:
        count, values, number_format = cache(series, tag, {"strCache", "strLit", "numCache", "numLit"})
        return count, {k: (v,) for k, v in values.items() if v and v.strip()}, number_format, []
    count = index(multi.find(C+"ptCount"), "val")
    levels = []
    if not 0 < count <= 10000:
        raise Unbound("invalid_native_index")
    for level in reversed(multi.findall(C+"lvl")):
        labels = {}
        for point in level.findall(C+"pt"):
            key = index(point, "idx")
            if key >= count or key in labels:
                raise Unbound("invalid_native_index")
            labels[key] = point.findtext(C+"v")
        levels.append(labels)
    # Higher levels store the start of each contiguous group. The leaf
    # level still needs an actual label at each point index.
    active = [""] * max(0, len(levels) - 1)
    paths = {}
    for category in range(count):
        changed = False
        for level, labels in enumerate(levels[:-1]):
            if category in labels or changed:
                active[level] = labels.get(category) or ""
                changed = True
        if levels and (leaf := levels[-1].get(category)) and leaf.strip():
            paths[category] = tuple(label for label in (*active, leaf) if label.strip())
    return count, paths, "General", levels


def _text(node):
    if node is None:
        return ""
    return " ".join(" ".join("".join(t.text or "" for t in p.iter(A+"t")).split())
                    for p in node.iter(A+"p")).strip()


def _flag(node, tag):
    """True/False for an explicit c:<tag val=...>, None when the level does not set it."""
    child = None if node is None else node.find(C+tag)
    if child is None:
        return None
    return child.get("val", "1") in ("1", "true")


def _label_levels(plot, series, category):
    """Data-label settings from the most to the least specific OOXML level."""
    levels = []
    series_labels = series.find(C+"dLbls")
    if series_labels is not None:
        for point in series_labels.findall(C+"dLbl"):
            idx = point.find(C+"idx")
            if idx is not None and idx.get("val") == str(category):
                levels.append(("data_label_point", point))
        levels.append(("data_label_series", series_labels))
    plot_labels = plot.find(C+"dLbls")
    if plot_labels is not None:
        levels.append(("data_label_chart", plot_labels))
    return levels


def _display(raw, cache_format, plot, series, category):
    """(display string or None, number format, basis, limitations) for one cached point."""
    levels = _label_levels(plot, series, category)
    if next((flag for _, node in levels if (flag := _flag(node, "delete")) is not None), False):
        visible = False
    else:
        visible = next((flag for _, node in levels if (flag := _flag(node, "showVal")) is not None), False)
    override = next((_text(node.find(f"{C}tx/{C}rich")) for name, node in levels
                     if name == "data_label_point" and node.find(f"{C}tx/{C}rich") is not None), None)
    if visible and override:
        return override, None, "explicit_data_label_text", ["data_label_text_override"]
    code = cache_format or "General"
    if not visible:
        # The slide shows no label for this point: there is no displayed string
        # to reconstruct, so the cached value stays the observation text.
        return None, code, "value_cache_format", ["no_visible_data_label"]
    basis = "data_label_source_format"
    for name, node in levels:
        fmt = node.find(C+"numFmt")
        if fmt is not None:
            if fmt.get("sourceLinked") not in ("1", "true"):
                code = fmt.get("formatCode", "") or "General"
            basis = name
            break
    shown = display(raw, code)
    if shown is None:
        return None, code, basis, ["display_format_unsupported"]
    return shown, code, basis, ["display_reconstructed_from_number_format"]


def _value_axes(chart):
    axes = {}
    for axis in chart:
        if axis.tag.endswith("Ax") and (axis_id := axis.find(C+"axId")) is not None:
            axes[axis_id.get("val")] = axis
    return axes


def _chart_units(chart_part, title, plot, axes, value_axis_count, fmt):
    """Unit declarations a chart's own structure binds to one plot's series."""
    ids = [node.get("val") for node in plot.findall(C+"axId")]
    bound = [axes[i] for i in ids if i in axes and axes[i].tag == C+"valAx"]
    scope, limits = [], []
    if not ids and value_axis_count == 0:
        # Pie and doughnut plots have no axes: only a unit-shaped title applies.
        title_unit = office_units.title_unit(title) if title else None
        if title_unit and office_units.unit_like(title_unit):
            return (Declaration(text=title_unit, scope="location", marker="chart_title_unit", part=chart_part),), scope, []
        return (), scope, []
    if len(bound) != 1:
        return (), scope, ["unresolved_value_axis"]
    axis = bound[0]
    axis_id = axis.find(C+"axId").get("val")
    scope.append(Declaration(text=axis_id, scope="location", marker="value_axis_id", part=chart_part))
    axis_title = _text(axis.find(C+"title"))
    shown_units = axis.find(f"{C}dispUnits/{C}builtInUnit")
    if shown_units is not None and shown_units.get("val"):
        scope.append(Declaration(text=shown_units.get("val"), scope="location", marker="axis_display_units",
                                 part=chart_part))
    title_unit = office_units.title_unit(title) if title else None
    if title_unit and not (office_units.unit_like(title_unit) or
                           office_units.norm(title_unit) == office_units.norm(axis_title)):
        title_unit = None
    if title_unit and value_axis_count != 1 and office_units.norm(title_unit) != office_units.norm(axis_title):
        title_unit = None  # A chart title cannot choose between two value axes.
    implied = None
    try:
        if percent_format(fmt):
            implied = "%"
    except Unbound:
        limits.append("mixed_number_format")
    literal = " ".join(re.findall(r'"([^"]*)"', fmt or "")).strip()
    if literal and office_units.unit_like(literal):
        implied = literal
    if axis_title:
        scope.append(Declaration(text=axis_title, scope="column", marker="value_axis_title", part=chart_part))
    if not office_units.compatible([text for text in (axis_title, title_unit, implied) if text]):
        return (), scope, [*limits, "conflicting_chart_unit_declarations"]
    corroborated = bool(title_unit) and office_units.norm(title_unit) == office_units.norm(axis_title)
    units = []
    if axis_title and (office_units.unit_like(axis_title) or corroborated):
        units.append(Declaration(text=axis_title, scope="column", marker="value_axis_title", part=chart_part))
    if title_unit:
        units.append(Declaration(text=title_unit, scope="location", marker="chart_title_unit", part=chart_part))
    return tuple(units), scope, limits


def _series(tree, chart_part, shape, verified_units):
    chart = tree.find(f".//{C}plotArea")
    if chart is None:
        raise Unbound("missing_chart_plot")
    nodes = [(plot, series) for plot in chart for series in plot.findall(C+"ser")]
    seen = Counter(index(node.find(C+"idx"), "val") for _, node in nodes)
    axes = [style.get("formatCode", "") for axis in chart.findall(C+"valAx") for style in axis.findall(C+"numFmt")]
    title = _text(tree.find(f"{C}chart/{C}title"))
    axis_nodes = _value_axes(chart)
    value_axis_count = len(chart.findall(C+"valAx"))
    cells, metadata, limitations = [], [], []
    for plot_node, series in nodes:
        plot = plot_node.tag.removeprefix(C)
        series_idx = index(series.find(C+"idx"), "val")
        if seen[series_idx] != 1:
            limitations.append("duplicate_chart_series_index")
            continue
        tx = series.find(C+"tx")
        name = ""
        if tx is not None:
            name = tx.findtext(C+"v") or ""
            if not name:
                labels = [pt.findtext(C+"v", "") for pt in tx.findall(f".//{C}strCache/{C}pt")]
                name = labels[0] if len(labels) == 1 else ""
        val_tag, cat_tag = ("yVal", "xVal") if plot in ("scatterChart", "bubbleChart") else ("val", "cat")
        try:
            n_values, values, fmt = cache(series, val_tag, {"numCache", "numLit"})
        except Unbound as error:
            limitations.append(str(error))
            continue
        series_limits = []
        try:
            n_categories, paths, category_format, levels = _categories(series, cat_tag)
        except Unbound as error:
            n_categories, paths, category_format, levels = 0, {}, None, []
            series_limits.append(str(error))
        if n_categories != n_values:
            series_limits.append("chart_cache_count_mismatch")
        try:
            interpretations = {ratio for code in [fmt, *axes] if (ratio := percent_format(code)) is not None}
            if len(interpretations) > 1:
                series_limits.append("conflicting_number_formats")
        except Unbound as error:
            series_limits.append(str(error))
        missing = [i for i in range(n_values) if not values.get(i)]
        unlabelled = [i for i in range(max(n_values, n_categories)) if i not in paths]
        if missing:
            limitations.append("missing_chart_point")
        if unlabelled:
            limitations.append("missing_category_index")
        chart_units, unit_scope, unit_limits = _chart_units(chart_part, title, plot_node, axis_nodes,
                                                            value_axis_count, fmt)
        order_node = series.find(C+"order")
        metadata.append(dict(series=series_idx, label=name, plot=plot, format=fmt,
                             order=order_node.get("val") if order_node is not None else None,
                             category_format=category_format, category_paths=paths, category_levels=levels,
                             value_count=n_values, category_count=n_categories,
                             missing_values=missing, missing_categories=unlabelled, limitations=series_limits,
                             units=[unit.model_dump(mode="json", exclude_none=True) for unit in chart_units],
                             unit_limitations=unit_limits))
        limitations.extend(series_limits)
        limitations.extend(unit_limits)
        for i, raw in sorted(values.items()):
            if not raw or not raw.strip():
                continue
            path = paths.get(i, ())
            issues = list(series_limits)
            if not path:
                issues.append("missing_category_index")
            if not name:
                issues.append("unbound_series")
            try:
                decimal(raw)
            except Unbound as error:
                issues.append(str(error))
            declarations = [Declaration(text=chart_part, scope="location", marker="chart_part"),
                            Declaration(text=fmt or "General", scope="column", marker="cache_number_format")]
            if axes:
                declarations.extend(Declaration(text=code, scope="location", marker="axis_number_format")
                                    for code in dict.fromkeys(axes) if code)
            declarations.extend(unit_scope)
            shown, code, basis, display_limits = _display(raw, fmt, plot_node, series, i)
            if code is not None:
                declarations.append(Declaration(text=code, scope="cell", marker="display_number_format",
                                                part=chart_part))
            declarations.append(Declaration(text=basis, scope="cell", marker="display_format_source",
                                            part=chart_part))
            issues.extend(display_limits)
            issues.extend(unit_limits)
            labels = verified_units.get((shape, series_idx, i), ())
            units = [Declaration(text=label, scope="header") for label in labels if label.strip()]
            verified = {office_units.norm(unit.text) for unit in units}
            units.extend(unit for unit in chart_units if office_units.norm(unit.text) not in verified)
            cells.append(Observation(raw=shown or raw, native_value=raw, shape=shape, series=series_idx,
                                     category=i, row_path=(name,) if name else (), column_path=path,
                                     unit=tuple(units),
                                     scope=tuple(declarations), limitations=tuple(dict.fromkeys(issues)),
                                     state="grounded" if path and name and "invalid_number" not in issues else "candidate"))
    if not nodes:
        limitations.append("missing_chart_series")
    return cells, metadata, limitations


def _placeholder(shape):
    ph = shape.find(f"{P}nvSpPr/{P}nvPr/{P}ph")
    return None if ph is None else ph.get("type", "body")


def slide_table_context(pkg, slide, part, relationships, table_count, chart_count):
    """Slide-wide declarations that structurally reach the tables on one slide.

    A statement that covers everything ("All figures in X") reaches every table.
    Any other slide-level unit statement reaches a table only when it is the
    slide's single table and the slide has no chart. The slide title can only
    corroborate or contradict, never supply a unit on its own unless its
    trailing segment is itself unit-shaped. Charts use their own axes.
    """
    universal, single, notes, titles = [], [], [], []
    sources = []
    for sp in slide.iter(P+"sp"):
        name = sp.find(f"{P}nvSpPr/{P}cNvPr")
        try:
            shape_id = index(name, "id")
        except Unbound:
            continue
        kind = _placeholder(sp)
        lines = [line for line in paragraphs(sp) if line]
        sources.append(("title" if kind in ("title", "ctrTitle") else "slide_text", shape_id, None, lines))
    for target, kind in relationships.values():
        if kind == "notesSlide":
            notes_root = pkg.xml(target)
            lines = [line for sp in notes_root.iter(P+"sp") if _placeholder(sp) == "body"
                     for line in paragraphs(sp) if line]
            sources.append(("speaker_notes", None, target, lines))
    for origin, shape_id, notes_part, lines in sources:
        place = dict(shape=shape_id, part=notes_part or part)
        for line in lines:
            if origin == "title":
                if candidate := office_units.title_unit(line):
                    titles.append(Declaration(text=candidate, scope="location", marker="slide_title_unit", **place))
                continue
            if declared := office_units.explicit_unit(line):
                text, everywhere = declared
                target_list = universal if everywhere else single
                target_list.append(Declaration(text=text, scope="location", marker=f"{origin}_unit", **place))
            elif office_units.note(line):
                notes.append(Declaration(text=line, scope="location", marker=f"{origin}_note", **place))
    owned = list(universal)
    limits = []
    if single and table_count == 1 and chart_count == 0:
        owned.extend(single)
    elif single:
        limits.append("ambiguous_unit_declaration_owner")
    declared = {office_units.norm(unit.text) for unit in owned}
    title_units = [unit for unit in titles
                   if office_units.norm(unit.text) in declared or office_units.unit_like(unit.text)]
    units = []
    if len(declared) > 1 or (declared and any(office_units.norm(t.text) not in declared and
                                              office_units.unit_like(t.text) for t in title_units)):
        limits.append("conflicting_unit_declarations")
    elif owned:
        units = [owned[0], *(t for t in title_units if office_units.norm(t.text) in declared)]
    elif title_units and len({office_units.norm(t.text) for t in title_units}) == 1:
        units = title_units[:1]
        limits.append("unit_from_title_segment")
    marked = tuple(note.model_copy(update={"scope": "cell", "marker": office_units.note(note.text)[0]})
                   for note in notes if office_units.symbol_marker(office_units.note(note.text)[0]))
    shared_notes = tuple(notes) if table_count + chart_count == 1 else ()
    evidence = {"declarations": [d.model_dump(mode="json", exclude_none=True)
                                 for d in (*owned, *titles, *notes)]}
    return TableContext(units=tuple(units), notes=shared_notes, marked_notes=marked,
                        limitations=tuple(limits), evidence=evidence)


def observations(pkg, slide, part, native_rows):
    frames = []
    identities = Counter()
    for shape in slide.iter(P+"cNvPr"):
        try:
            identities[index(shape, "id")] += 1
        except Unbound:
            continue
    for frame in slide.iter(P+"graphicFrame"):
        shape = frame.find(f"{P}nvGraphicFramePr/{P}cNvPr")
        frames.append((frame, shape))
    relationships = pkg.relationships(part)
    preferred_rows, verified_units = {}, {}
    for item in native_rows:
        pos = item["native_locator"]
        if pos["structure"] == "chart":
            verified_units[pos["shape_id"], pos["series_index"], pos["category_index"]] = item.get("source_unit_labels", ())
        else:
            preferred_rows.setdefault(pos["shape_id"], {})[pos["row"], pos["column"]] = item["source_label"]
    cells, tables, charts, limitations = [], [], [], []
    structures = [(graphic.findall(A+"tbl"), graphic.findall(C+"chart")) for frame, _ in frames
                  if (graphic := frame.find(f"{A}graphic/{A}graphicData")) is not None]
    table_count = sum(len(tbls) for tbls, _ in structures)
    chart_count = sum(len(refs) for _, refs in structures)
    slide_context = slide_table_context(pkg, slide, part, relationships, table_count, chart_count)
    for frame, shape in frames:
        graphic = frame.find(f"{A}graphic/{A}graphicData")
        if graphic is None:
            continue
        tables_in_frame = graphic.findall(A+"tbl")
        chart_refs = graphic.findall(C+"chart")
        if not tables_in_frame and not chart_refs:
            continue
        try:
            shape_id = index(shape, "id")
            if not shape_id or identities[shape_id] != 1:
                raise Unbound("invalid_pptx_shape_id")
            if len(tables_in_frame) + len(chart_refs) != 1:
                raise Unbound("ambiguous_graphic_frame")
            if tables_in_frame:
                table, = tables_in_frame
                grid = _table_grid(table)
                headers, basis = _header_depth(table, grid)
                cells.extend(table_observations(grid, headers, {"shape": shape_id},
                                                preferred_rows=preferred_rows.get(shape_id),
                                                context=slide_context, header_basis=basis))
                tables.append(dict(shape=shape_id, header_rows=headers, header_basis=basis,
                                   merged_slots=merge_map(grid), **slide_context.evidence))
            else:
                ref, = chart_refs
                relation = relationships.get(ref.get(R+"id"))
                if not relation or relation[1] != "chart":
                    raise Unbound("unavailable_chart_part")
                chart_part = relation[0]
                chart_cells, series, issues = _series(pkg.xml(chart_part), chart_part, shape_id, verified_units)
                cells.extend(chart_cells)
                charts.append(dict(shape=shape_id, chart_part=chart_part, series=series, limitations=issues))
                limitations.extend(issues)
        except Unbound as error:
            limitations.append(str(error))
        except ET.ParseError:
            limitations.append("invalid_chart_xml")
    return cells, tables, charts, limitations
