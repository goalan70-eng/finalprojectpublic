"""Page-local PDF ledgers whose geometry and business fields can be verified."""

import math

from . import pdf_matrix
from . import pdf_borderless
from . import pdf_projection_panels
from .pdf_glyphs import Partition
from .reporting_periods import parse_period
from .pdf_table_grid import (
    Grid, PDF_RENDER_LOCK, PDF_TABLE_PARSER, PDFCellFact, potential_ledger, potential_matrix,
    potential_physical, VERIFIED_PDF_PARSERS, _ANNOTATED_YEAR, _bounded_table, _chars_in, _clean, _contains,
    _DEFAULT_UNIT_LABELS, _group_text, _HISTORICAL_TABLE_PARSER, _MARKED_VALUE, _MARKER_LABEL, _MAX_CELLS,
    _MAX_CHARS, _MAX_EDGES, _MAX_TABLES, _native_text, _recover_single_column, _REGIONAL_NOTE, _REGIONAL_ROWS,
    _REVISION_NOTE, _REVISION_VALUE, _roles, _ROW_NOTE, _ROW_NOTE_MARKER, _SCOPE_LABELS, _sectioned_fiscal_grid,
    _uniform_grid, _unit, _UNIT_LABELS, _VisiblePage,
)
from .pdf_table_notes import (
    _line_box, _local_note, _note_boundaries, _owned_notes, _page_footnotes, _scoped_notes,
)
from .pdf_table_values import _facts, _matrix_facts


def _grouped_grid(table, header_rows, rows):
    """Use a physical spanning top cell only when its boundaries match child columns."""
    body = header_rows[1:]
    if not _uniform_grid(body) or not any(box is None for box in header_rows[0]):
        return None
    top = [box for box in header_rows[0] if box]
    children = body[0]
    assigned, values = [], []
    texts = {box:rows[0][c] for c,box in enumerate(header_rows[0]) if box}
    for child in children:
        parents = [box for box in top if box[0]<=child[0]<child[2]<=box[2] and box[3]==child[1]]
        if len(parents)!=1:
            return None
        parent = parents[0]
        assigned.append(parent)
        values.append(texts[parent])
    if any(parent[0]!=min(child[0] for child,owner in zip(children,assigned,strict=True) if owner==parent)
           or parent[2]!=max(child[2] for child,owner in zip(children,assigned,strict=True) if owner==parent)
           for parent in set(assigned)):
        return None
    return Grid(table.bbox,[assigned,*body],[values,*rows[1:]],"lines/spanning-header")


def _header_level(boxes, texts, children):
    originals = {box: text for box, text in zip(boxes, texts, strict=True) if box}
    assigned = []
    for x0, top, x1, _ in children:
        owners = [box for box in originals if box[0]<=x0<x1<=box[2] and box[3]==top]
        if len(owners) != 1:
            return None
        assigned.append(owners[0])
    for box in originals:
        selected = [c for c, owner in zip(children, assigned, strict=True) if owner == box]
        if not selected or (selected[0][0], selected[-1][2]) != (box[0], box[2]):
            return None
    return assigned, [originals[owner] for owner in assigned]


def _hierarchical_grid(table, cells, rows):
    for depth in range(3, min(6, len(rows))):
        if not _uniform_grid(cells[depth-1:]):
            continue
        mapped_cells, mapped_rows = cells[depth-1:], rows[depth-1:]
        for boxes, labels in reversed(list(zip(cells[:depth-1], rows[:depth-1], strict=True))):
            if not (mapped := _header_level(boxes, labels, mapped_cells[0])):
                break
            mapped_cells.insert(0, mapped[0])
            mapped_rows.insert(0, mapped[1])
        else:
            if axis := pdf_matrix.hierarchical_axes(mapped_rows, depth, _unit):
                return Grid(table.bbox,mapped_cells,mapped_rows,"lines/hierarchical-header"), axis
    return None


def _candidate_columns(cells, rows):
    """Retain period columns from a rejected native grid for local diagnostics."""
    return {column: label for column, text in enumerate(rows[0])
            if cells[0][column] and (label := pdf_matrix.period_label(text)[0]) and parse_period(label)}


def _regional_grid(table, cells, rows, chars):
    """Use the ruled value rows to identify a region in a spanning label cell."""
    header = cells[0]
    if len(header) < 4 or pdf_matrix.ROLES.get(rows[0][0].casefold()) != "region":
        return None
    columns = [c for c, box in enumerate(header) if box]
    axis = pdf_matrix.matrix_axes([[row[c] for c in columns] for row in rows], _unit)
    if not axis or axis.headers != 1 or axis.roles != {"region": 0} or not any(box is None for box in header):
        return None
    labels = {columns[c]: value for c, value in axis.labels.items()}
    if any(not box and c > min(labels) for c, box in enumerate(header)):
        return None
    resolved_cells, resolved_rows = [header], [rows[0]]
    for boxes, row in zip(cells[1:], rows[1:], strict=True):
        values = [boxes[c] for c in labels]
        if any(box is None for box in values):
            return None
        top, bottom = values[0][1::2]
        if not all(box == (header[c][0], top, header[c][2], bottom) for c, box in zip(labels, values, strict=True)):
            return None
        # Nested regions have no standalone label in the main column. Keep
        # their old display-only path until parent/child scope is established.
        primary = boxes[0]
        if not primary or (not row[0] and primary[2] < header[0][2]):
            resolved_cells.append(boxes)
            resolved_rows.append(["", *row[1:]])
            continue
        band = (header[0][0], top, header[0][2], bottom)
        if not _contains(primary, band):
            return None
        resolved_cells.append([band, *boxes[1:]])
        resolved_rows.append([_group_text(_chars_in(chars, band)), *row[1:]])
    return (Grid(table.bbox, resolved_cells, resolved_rows, _REGIONAL_ROWS),
            pdf_matrix.Axis(axis.mode, axis.roles, labels, axis.headers, basis=axis.basis))


def _matrix_display_cells(grid, axis, seen, facts):
    """Preserve a visible numerical cell when its business context was withheld."""
    row_columns = [c for role, c in axis.roles.items() if role in {"entity", "region", "metric", "period"}]
    if len(row_columns) != 1 or axis.headers != 1:
        return []
    row_axis, = row_columns
    result = []
    published = {(fact["row"], fact["column"]) for fact in facts}
    for r, row in enumerate(grid.rows[axis.headers:], axis.headers):
        row_box = grid.cells[r][row_axis]
        if not seen.verify(row_box, row[row_axis]):
            continue
        for c in axis.labels:
            if (r + 1, c + 1) in published:
                continue
            header = grid.rows[0][c]
            header_box = grid.cells[0][c]
            raw, box = row[c], grid.cells[r][c]
            marked = _MARKED_VALUE.fullmatch(raw)
            if (not pdf_matrix.number(marked[1] if marked else raw) or not seen.verify(header_box, header)
                    or not (glyph := seen.verify(box, raw))):
                continue
            result.append(_display_cell(r, c, raw, box, glyph, header, header_box, row[row_axis], row_box))
    return result


def _regional_changes(grid, notes, seen, page):
    """A directly printed growth rate is a separate observation, not a derived operand."""
    if notes is None:
        return []
    column_choices = [c for c, label in enumerate(grid.rows[0])
                      if pdf_matrix.reported_change(label) and seen.verify(grid.cells[0][c], label)]
    caption_units = [item for item in notes if item["label"] == "caption"
                     and _unit(item["text"].partition("\n")[2]) not in (None, ("%", "1"))]
    cells = []
    for r, row in enumerate(grid.rows[1:], 1):
        region, row_box = row[0], grid.cells[r][0]
        if not region or not seen.verify(row_box, region):
            continue
        for c in column_choices:
            raw, box = row[c], grid.cells[r][c]
            parsed = pdf_matrix.number(raw)
            header_box = grid.cells[0][c]
            if (not parsed or parsed[1] != "%" or not box or box[0::2] != header_box[0::2]
                    or box[1::2] != row_box[1::2] or not (glyph := seen.verify(box, raw))):
                continue
            cell = _display_cell(r, c, raw, box, glyph, grid.rows[0][c], header_box, region, row_box)
            region_notes = [item for item in notes if item["label"] == "regional scope"
                            and _REGIONAL_NOTE.fullmatch(item["text"])[1] == region]
            unit = dict(label="unit", text="%", raw=raw, bbox=box, page=page, placement="value",
                        scope={"kind": "cell"}, relationship="inline_reported_change",
                        verification="DIRECTLY_DECLARED")
            if caption_units:
                unit.update(verification="EXPLICIT_EXCEPTION", replaces=[
                    {key: item[key] for key in ("page", "bbox", "raw")} for item in caption_units
                ])
            cell["notes"] = [unit, *region_notes]
            cells.append(cell)
    return cells


def _recover_reported_cells(grid, lines, seen):
    """Keep visible raw values when units, classifications or scope are unresolved."""
    header, boxes = grid.rows[0], grid.cells[0]
    if header[0].replace(" ", "") == "(%,%p)":
        return _revision_observations(grid, lines, seen)
    if not (header[0].startswith("(") and header[0].endswith(")") and (basis_unit := _unit(header[0][1:-1]))
            and seen.verify(boxes[0],header[0])):
        return []
    periods = []
    for c in range(1, len(header)):
        box, label = boxes[c], header[c]
        if not box or not label:
            continue
        if not parse_period(label):
            if c+1 >= len(header) or not boxes[c+1]:
                continue
            other = boxes[c+1]
            if other[0] != box[2] or other[1::2] != box[1::2]:
                continue
            whole = (box[0],box[1],other[2],box[3])
            label = _group_text(_chars_in(seen.chars, whole))
            if not parse_period(label) or not any(ch["x0"] < box[2] < ch["x1"]
                                                  for ch in _chars_in(seen.chars, whole)):
                continue
            box = whole
        if seen.verify(box, label):
            periods.append((c, label, box))
    if len(periods) < 2 or len({label for _, label, _ in periods}) != len(periods):
        return []
    unit = dict(label="unit", text=header[0][1:-1], bbox=boxes[0], placement="header", raw=header[0],
                scope={"kind": "table"})
    trailing = [line for line in lines if 0 <= line["top"]-grid.bbox[3] <= 18
                and grid.bbox[0] <= line["x0"] < line["x1"] <= boxes[0][2]]
    rows, parent = [], None
    for r, native in enumerate(grid.cells[1:], 1):
        if not native[0]:
            continue
        start, top, end, bottom = native[0]
        header_right = boxes[0][2]
        has_child = end < header_right
        row_label = grid.rows[r][1] if has_child else grid.rows[r][0]
        label_box = native[1] if has_child else native[0]
        if not seen.verify(label_box, row_label) or pdf_matrix.number(row_label) is not None:
            parent = None
            continue
        if has_child and (not parent or start != boxes[0][0] or not label_box or label_box[2] != header_right
                          or label_box[1::2] != (top,bottom)):
            continue
        if not has_child:
            parent = dict(text=row_label,bbox=label_box) if end == header_right else None
        path = [parent,dict(text=row_label,bbox=label_box)] if has_child else [dict(text=row_label,bbox=label_box)]
        notes = [unit]
        marker = _ROW_NOTE_MARKER.search(row_label)
        if marker and len(trailing) == 1:
            line, = trailing
            if ((note := _ROW_NOTE.fullmatch(_clean(line["text"]))) and note[1] == marker[1]
                    and seen.verify(_line_box(line),line["text"])):
                notes.append(dict(label="row footnote", text=line["text"], bbox=_line_box(line),
                                  placement="below", scope={"kind": "row"}))
        for c, label, header_box in periods:
            pieces = [b for b in native if b and b[1::2]==(top,bottom)
                      and header_box[0] <= b[0] < b[2] <= header_box[2]]
            if not pieces or pieces[0][0] != header_box[0] or pieces[-1][2] != header_box[2]:
                continue
            if any(a[2] != b[0] for a,b in zip(pieces,pieces[1:])):
                continue
            fact_box = (header_box[0],top,header_box[2],bottom)
            raw = _group_text(_chars_in(seen.chars,fact_box))
            number = pdf_matrix.number(raw)
            if number is not None and (number[1] is None or _unit(number[1]) == basis_unit) and (glyph := seen.verify(fact_box,raw)):
                cell = _display_cell(r,c,raw,fact_box,glyph,label,header_box,
                                     " / ".join(item["text"] for item in path),label_box)
                cell.update(row_path=path, notes=notes)
                rows.append(cell)
    return rows


def _display_cell(r,c,raw,box,glyph,header,header_box,row_label,label_box):
    return dict(row=r+1,column=c+1,raw=raw,bbox=box,glyph_bbox=glyph,header=header,header_bbox=header_box,
                row_labels=[dict(text=row_label,bbox=label_box)],reason="unverified_business_binding")


def _revision_observations(grid, lines, seen):
    """Use a native header's edges and separate visible row bands. Keep the
    level and its parenthetical revision together in the quoted source text."""
    header, boxes = grid.rows[0], grid.cells[0]
    years = [_ANNOTATED_YEAR.fullmatch(label) for label in header[1:]]
    if (len(boxes) < 3 or not all(boxes) or not all(years)
            or len({year[1] for year in years}) != len(years)
            or not all(seen.verify(box,label) for box,label in zip(boxes,header,strict=True))):
        return []
    note = [line for line in lines if 0 <= line["top"] - grid.bbox[3] <= 12
            and _REVISION_NOTE.fullmatch(_clean(line["text"]))
            and grid.bbox[0] <= line["x0"] < line["x1"] <= grid.bbox[2]]
    if len(note) != 1 or not seen.verify(_line_box(note[0]), note[0]["text"]):
        return []
    mark = _REVISION_NOTE.fullmatch(_clean(note[0]["text"]))[1]
    if {year[2] for year in years if year[2]} != ({mark} if mark else set()):
        return []
    body = [line for line in lines if boxes[0][3] <= line["top"] < line["bottom"] <= grid.bbox[3]
            and grid.bbox[0] - .05 <= line["x0"] < line["x1"] <= grid.bbox[2]]
    if (not 2 <= len(body) <= 40 or any(a["bottom"] >= b["top"] for a,b in zip(body,body[1:]))):
        return []
    observations = []
    for r,line in enumerate(body,1):
        band = [(box[0],line["top"],box[2],line["bottom"]) for box in boxes]
        values = [_group_text(_chars_in(seen.chars, box)) for box in band]
        if not values[0] or not seen.verify(band[0], values[0]):
            return []
        label = values[0]
        if label[0] == "\uf000":
            label = label[1:].lstrip()
        for c,raw in enumerate(values[1:],1):
            plain = pdf_matrix.number(raw)
            revision = _REVISION_VALUE.fullmatch(raw)
            if (plain is None and (not revision or years[c-1][2] != mark)) or not (glyph := seen.verify(band[c],raw)):
                return []
            cell = _display_cell(r,c,raw,band[c],glyph,header[c],boxes[c],label,band[0])
            if revision:
                cell["reason"] = "forecast_period_basis_unverified"
                cell["notes"] = [dict(label="forecast revision",text=note[0]["text"],bbox=_line_box(note[0]),placement="below")]
            observations.append(cell)
    return observations


def _unbound_cells(grid, columns, seen):
    result = []
    basis = pdf_matrix.period_basis_from_header(grid.rows[0][0])
    row_axis = pdf_matrix.ROLES.get(grid.rows[0][0].casefold())
    for r in range(1, len(grid.rows)):
        for c, period in columns.items():
            raw, box = grid.rows[r][c], grid.cells[r][c]
            header, header_box = grid.rows[0][c], grid.cells[0][c]
            if (not box or not pdf_matrix.number(raw)
                    or (box[0], box[2]) != (header_box[0], header_box[2])
                    or not seen.verify(header_box, header)
                    or not (glyph := seen.verify(box, raw))):
                continue
            # Merged labels can cover multiple numerical bands. Keep the
            # visible coordinate, and associate only labels in the same band.
            row_labels = [dict(text=text,bbox=boundary) for text,boundary in zip(grid.rows[r],grid.cells[r],strict=True)
                          if text and boundary and boundary[2] <= box[0]
                          and (boundary[1],boundary[3]) == (box[1],box[3])
                          and not pdf_matrix.number(text) and seen.verify(boundary,text)]
            if not row_labels and row_axis == "region":
                # A hierarchical label cell can span a parent and separately
                # labeled child. Read only this value's exact band as a candidate.
                axis_box = grid.cells[0][0]
                parent = grid.cells[r][0]
                if parent and parent[0]==axis_box[0] and parent[2]==axis_box[2] and parent[3]>box[3]:
                    band = (parent[0],box[1],parent[2],box[3])
                    text = _group_text(_chars_in(seen.chars,band))
                    if text and seen.verify(band,text):
                        row_labels = [dict(text=text,bbox=band,placement="native row band")]
            period_text, status = pdf_matrix.period_label(header)
            when = pdf_matrix.read_period(pdf_matrix.period_context(period_text)[0], basis)
            single_label = row_labels[0]["text"] if len(row_labels) == 1 else None
            result.append(dict(row=r+1,column=c+1,raw=raw,bbox=box,glyph_bbox=glyph,
                               header=header,header_bbox=header_box,period_label=period,
                               row_labels=row_labels,
                               region=single_label if row_axis == "region" else None,
                               metric=pdf_matrix.explicit_measure(single_label) if single_label else None,
                               period_basis=when.kind if when else None,
                               classification=status,reason="unverified_matrix_structure"))
    return result


def _physical_table(table, index, boxes, original, seen):
    cells = []
    for r, (boundaries, values) in enumerate(zip(boxes, original, strict=True), 1):
        for c, (box, raw) in enumerate(zip(boundaries, values, strict=True), 1):
            if box is None:
                continue
            cell = dict(row=r, column=c, bbox=box)
            hazards = seen.partition.hazards_in(box) if seen.partition is not None else []
            if not raw or not raw.strip():
                cell["state"] = "empty"
            elif hazards:
                # Retain the original reading, but never as a verified display value.
                cell.update(state="ambiguous", raw=raw, reason="numeric_glyph_ambiguous")
            elif glyph := seen.verify(box, raw):
                cell.update(state="visible", raw=raw, glyph_bbox=glyph)
            else:
                cell["state"] = "unverified"
            if seen.partition is not None and raw and raw.strip() and (
                    reading := seen.partition.reading(box, _clean(raw))):
                cell["glyphs"] = reading
            cells.append(cell)
    return dict(table=index, bbox=table.bbox, rows=len(boxes), columns=len(boxes[0]), cells=cells)


def _physical_tables(candidates, seen, notes_by_box, obstacles):
    tables = []
    for index, table, boxes, raw in candidates:
        structure = _physical_table(table, index, boxes, raw, seen)
        overlaps = any(
            position != index and max(table.bbox[0], other.bbox[0]) < min(table.bbox[2], other.bbox[2])
            and max(table.bbox[1], other.bbox[1]) < min(table.bbox[3], other.bbox[3])
            for position, other in enumerate(obstacles, 1)
        )
        notes = notes_by_box.get(table.bbox, [])
        structure["notes"] = notes or []
        if overlaps or notes is None:
            structure["reason"] = "overlapping_physical_tables" if overlaps else "unresolved_table_declarations"
        tables.append(structure)
    return tables


def _projection_facts(physical, classified, lines, seen, number, chars):
    """Keep the physical panel address distinct from its verified semantics."""
    # Facts found here still pass _separate_annotations, which drops any value
    # cell that holds a marker or a glyph hazard.
    original = seen.with_markers(chars)
    for index, left, _, _ in physical:
        if left.bbox in classified:
            continue
        peers = [right for _, right, _, _ in physical
                 if right.bbox[1::2] == left.bbox[1::2] and 0 <= right.bbox[0] - left.bbox[2] < 30]
        if len(peers) != 1:
            continue
        right, = peers
        boundary = max(table.bbox[3] for _, table, _, _ in physical
                       if left.bbox[0] <= table.bbox[0] < right.bbox[2])
        rows = pdf_projection_panels.verified_levels(
            left, right, boundary, lines, lambda box: _group_text(_chars_in(chars, box)), original.verify,
        )
        facts = []
        for row in rows:
            declarations = row.pop("declarations")
            qualification = row.pop("scope")
            notes = [
                dict(label=role, text=original, raw=original, bbox=box, placement="table",
                     page=number, scope={"kind":"table"}, relationship="verified_projection_panel",
                     verification="STRUCTURALLY_INHERITED")
                for role, (_, original, box, _) in declarations
            ]
            facts.append(PDFCellFact(
                **row, table=index, region=None, period_basis="calendar_year", unit="%", scale="1",
                status="forecast", scenario=None, raw_unit="%", source_label=row["row_label"],
                source_period=row["column_header"], source_classification="f",
                qualification=qualification, notes=notes,
                extraction_configuration="lines/separate-projection-panels",
            ).model_dump(mode="json"))
        if facts:
            yield dict(table=index, bbox=left.bbox, parser=pdf_projection_panels.PARSER,
                       configuration="lines/separate-projection-panels", facts=facts, unverified_cells=[])


def _page_table_candidates(page, candidate_tables):
    if candidate_tables is not None:
        from pdfplumber.table import Table
        candidate_tables = [Table(page, table.cells) for table in candidate_tables]
    candidates = page.find_tables() if candidate_tables is None else candidate_tables
    display_only = set()
    if candidate_tables is None:
        from pdfplumber.table import Table
        for cells in pdf_borderless.find(page, [table.bbox for table in candidates]):
            table = Table(page, [box for row in cells for box in row])
            display_only.add(table.bbox)
            candidates.append(table)
    candidates = sorted(
        candidates, key=lambda table: (table.bbox[1], table.bbox[0], table.bbox[3], table.bbox[2]),
    )
    return candidates, display_only


def _table_text_lines(page, partition):
    lines = sorted(page.extract_text_lines(return_chars=True), key=lambda line: line["top"])
    for line in lines:
        leading = [label for marker in partition.markers if marker.position == "leading"
                   and _contains((line["x0"]-.5, line["top"]-.5, line["x1"]+.5, line["bottom"]+.5), marker.owner_bbox)
                   and marker.owner_bbox[0] - line["x0"] < 1 for label in marker.labels]
        if leading:
            line["leading_markers"] = leading
    return lines


def _table_notes(page, partition, lines, grids, physical, obstacles, seen, context, number):
    # Include grids with unknown business roles as ownership obstacles and
    # declaration targets. A raw table is never added to the verified ledger.
    raw_grids = [
        Grid(table.bbox, cells, [[_clean(v) for v in row] for row in original], "lines/physical")
        for _, table, cells, original in physical if cells[0][0] and cells[-1][0]
        and all(grid.bbox != table.bbox for grid in grids)
    ]
    owner_grids = grids + raw_grids
    boundaries = [_note_boundaries(grid, page.horizontal_edges) for grid in owner_grids]
    notes = _owned_notes(lines, owner_grids, boundaries, obstacles, seen)
    for marker, note in _page_footnotes(lines, page.horizontal_edges, page.width, partition, seen).values():
        holders = [i for i, grid in enumerate(owner_grids)
                   if _contains(grid.bbox, marker.owner_bbox) and notes[i] is not None]
        if len(holders) == 1 and not any(item["label"] == note["label"] for item in notes[holders[0]]):
            notes[holders[0]].append(note)
    # One key with two different explanations links neither of them.
    conflicts = {}
    for i, owned in enumerate(notes):
        if owned is None:
            continue
        keys = [item["label"] for item in owned if item["label"].startswith(_MARKER_LABEL)]
        repeated = {key for key in keys if keys.count(key) > 1}
        if repeated:
            notes[i] = [item for item in owned if item["label"] not in repeated]
            conflicts[owner_grids[i].bbox] = sorted(key.removeprefix(_MARKER_LABEL) for key in repeated)
    inherited = _scoped_notes(context, lines, owner_grids, boundaries, obstacles, seen, number)
    notes_by_box = {
        grid.bbox: None if local is None or scoped is None else [
            *[_local_note(item, number) for item in local], *scoped,
        ] for grid, local, scoped in zip(owner_grids, notes, inherited, strict=True)
    }
    return notes_by_box, inherited, conflicts


def _boxes_overlap(first, second):
    return (
        max(first[0], second[0]) < min(first[2], second[2])
        and max(first[1], second[1]) < min(first[3], second[3])
    )


def _publish_classified_tables(
    entries, ledger_count, physical, inherited, notes_by_box, seen, number, refused,
):
    published, unbound_tables = [], []
    physical_ids = {table.bbox: index for index, table, _, _ in physical}
    grids = [grid for grid, _ in entries]
    for i, (grid, layout) in enumerate(entries):
        table_id = physical_ids[grid.bbox]
        if any(i != j and _boxes_overlap(grid.bbox, other.bbox) for j, other in enumerate(grids)):
            refused.append(dict(table=table_id, reason="overlapping_ledger_grids"))
            continue
        legacy = i < ledger_count
        scoped = inherited[i]
        bound_notes = notes_by_box[grid.bbox]
        if legacy:
            if scoped and any(item["label"] not in _SCOPE_LABELS | _UNIT_LABELS | _DEFAULT_UNIT_LABELS
                              | {"fiscal year end"} for item in scoped):
                bound_notes = None
            facts, rejections = _facts(grid, layout, table_id, bound_notes, seen)
            unverified = []
        else:
            facts, rejections, unverified = _matrix_facts(grid, layout, table_id, bound_notes, seen)
        if scoped is None:
            refused.append(dict(table=table_id, reason="unresolved_named_table_context"))
        if not legacy and (scoped is None or scoped or layout.mode == "table_period"):
            cells = _matrix_display_cells(grid, layout, seen, facts)
            if cells:
                unbound_tables.append(dict(bbox=grid.bbox, cells=cells))
        if grid.configuration == _REGIONAL_ROWS and (cells := _regional_changes(grid, bound_notes, seen, number)):
            unbound_tables.append(dict(bbox=grid.bbox, cells=cells))
        refused.extend(rejections)
        published.append(dict(
            table=table_id, bbox=grid.bbox, parser=PDF_TABLE_PARSER if legacy else pdf_matrix.PARSER,
            configuration=grid.configuration, facts=facts, unverified_cells=unverified,
        ))
    return published, unbound_tables


def extract_ledgers(page, get_rendered, number, *, candidate_tables=None, context=None):
    if (page.rotation or page.width<=0 or page.height<=0 or page.bbox!=(0,0,page.width,page.height)
            or len(page.chars)>_MAX_CHARS or candidate_tables is None and len(page.edges)>_MAX_EDGES):
        return {"pdf_refusals":[{"reason":"unsupported_page_geometry_or_complexity"}]}
    # Table text is read from body glyphs. Separated annotation markers keep
    # their own records, and the page itself is unchanged.
    partition = Partition(page)
    page = partition.page
    candidates, display_only = _page_table_candidates(page, candidate_tables)
    if len(candidates)>_MAX_TABLES:
        return {"pdf_refusals":[{"reason":"too_many_tables"}]}
    ledgers, matrices, unbound, refused, reported, physical = [], [], [], [], [], []
    for index, candidate in enumerate(candidates, 1):
        table = _bounded_table(page, candidate)
        if table is None:
            refused.append(dict(table=index, reason="table_geometry_out_of_bounds"))
            continue
        cells = [row.cells for row in table.rows]
        if len(cells)<2 or sum(map(len,cells))>_MAX_CELLS:
            continue
        uniform = _uniform_grid(cells)
        original = table.extract(x_tolerance=2)
        rows = [[_clean(v) for v in line] for line in original]
        physical_cells, physical_rows = cells, original
        grid = Grid(table.bbox,cells,rows,"lines") if uniform else _grouped_grid(table,cells,rows)
        if uniform and len(rows[0])==1:
            grid = _recover_single_column(page,grid)
            if grid:
                physical_cells = grid.cells
                physical_rows = [[_native_text(_chars_in(page.chars, box)) for box in row] for row in grid.cells]
        physical.append((index, table, physical_cells, physical_rows))
        if table.bbox in display_only:
            continue  # text alignment preserves addresses only, never business roles
        if grid and uniform and (fields := _roles(grid.rows[0])):
            ledgers.append((grid,fields))
        elif grid and (axis := pdf_matrix.matrix_axes(grid.rows,_unit)):
            matrices.append((grid,axis))
        elif section := _sectioned_fiscal_grid(
            table,cells,rows,pdf_matrix.matrix_axes(rows,_unit) or pdf_matrix.fiscal_columns(rows[0])
        ):
            matrices.append(section)
        elif hierarchy := _hierarchical_grid(table,cells,rows):
            matrices.append(hierarchy)
        elif regional := _regional_grid(table,cells,rows,page.chars):
            matrices.append(regional)
            if columns := _candidate_columns(cells,rows):
                unbound.append((Grid(table.bbox,cells,rows,"lines"),columns))
        else:
            if rows[0][0].startswith("("):
                reported.append(Grid(table.bbox,cells,rows,"lines"))
            elif columns := _candidate_columns(cells,rows):
                unbound.append((Grid(table.bbox,cells,rows,"lines"),columns))
    entries = ledgers + matrices
    grids = [grid for grid,_ in entries]
    if not physical:
        return {"pdf_refusals":refused + [{"reason":"no_verified_ledger_grid"}]}
    rendered = get_rendered()[number-1]
    try:
        if not all(math.isclose(a,b,abs_tol=.01) for a,b in zip(rendered.get_size(),(page.width,page.height))):
            return {"pdf_refusals":[{"reason":"renderer_coordinate_mismatch"}]}
        seen = _VisiblePage(page,rendered,partition)
    finally:
        rendered.close()
    lines = _table_text_lines(page, partition)
    obstacles = [table.bbox for table in candidates]
    notes_by_box, inherited, conflicts = _table_notes(
        page, partition, lines, grids, physical, obstacles, seen, context, number,
    )
    published, unbound_tables = _publish_classified_tables(
        entries, len(ledgers), physical, inherited, notes_by_box, seen, number, refused,
    )
    if pdf_projection_panels.has_revision_panel(lines):
        # The panel parser proves its caption and member-note superscripts by
        # glyph size itself, so it reads the original lines with their markers.
        original = sorted(partition.parent.extract_text_lines(return_chars=True), key=lambda line: line["top"])
        published.extend(_projection_facts(physical, {grid.bbox for grid in grids}, original, seen, number,
                                           partition.parent.chars))
    if not published:
        refused.append({"reason":"no_verified_ledger_grid"})
    unbound_tables.extend(dict(bbox=grid.bbox,cells=cells)
                          for grid,columns in unbound if (cells := _unbound_cells(grid,columns,seen)))
    for grid in reported:
        cells = _recover_reported_cells(grid,lines,seen)
        if not cells:
            cells = _unbound_cells(grid,_candidate_columns(grid.cells,grid.rows),seen)
        if cells:
            unbound_tables.append(dict(bbox=grid.bbox,cells=cells))
    _separate_annotations(published, unbound_tables, refused, partition)
    native = {"pdf_tables": published, "pdf_refusals": refused,
              "pdf_physical_tables": _physical_tables(physical, seen, notes_by_box, candidates)}
    for structure in native["pdf_physical_tables"]:
        if conflict := conflicts.get(tuple(structure["bbox"])):
            structure["note_conflicts"] = conflict
        if tuple(structure["bbox"]) in display_only:
            structure["configuration"] = pdf_borderless.CONFIGURATION
    if unbound_tables:
        native["pdf_unbound_tables"] = unbound_tables
    return native


def _separate_annotations(published, unbound_tables, refused, partition):
    """Record glyph readings and keep annotated values out of verified facts."""
    for table in published:
        kept = []
        for fact in table["facts"]:
            if partition.markers_in(fact["bbox"]) or partition.hazards_in(fact["bbox"]):
                refused.append(dict(table=fact["table"], row=fact["row"], column=fact["column"],
                                    reason="footnote_scope_unverified"))
                continue
            kept.append(fact)
        table["facts"] = kept
        for cell in table.get("unverified_cells", ()):
            if reading := partition.reading(cell["bbox"], cell["raw"]):
                cell["glyphs"] = reading
    for table in unbound_tables:
        for cell in table["cells"]:
            if reading := partition.reading(cell["bbox"], cell["raw"]):
                cell["glyphs"] = reading


def cell_rows(native):
    for table in native.get("pdf_tables",()):
        if table["parser"] in VERIFIED_PDF_PARSERS:
            yield from table["facts"]


def verified_cell_rows(native):
    for table in native.get("pdf_tables",()):
        if table["parser"] in VERIFIED_PDF_PARSERS:
            for row in table["facts"]:
                yield table["parser"], row


def pdf_cell_locator(fact):
    return {"table":fact.table,"row":fact.row,"column":fact.column,"header":fact.column_header,
            "row_label":fact.row_label,"bbox":list(fact.bbox),"glyph_bbox":list(fact.glyph_bbox),
            "coordinate_space":"pdf_points_top_left","extraction_configuration":fact.extraction_configuration,
            "declarations":[n for n in fact.notes if "placement" in n]}


def pdf_cell_at(native, coordinates):
    for table in native.get("pdf_tables", ()):
        if table["parser"] not in VERIFIED_PDF_PARSERS | {_HISTORICAL_TABLE_PARSER}:
            continue
        for row in table["facts"]:
            if all(row[k] == value for k, value in coordinates.items()):
                locator = pdf_cell_locator(PDFCellFact.model_validate(row))
                if table["parser"] == _HISTORICAL_TABLE_PARSER:
                    locator["historical_binding"] = True
                return locator
    return None
