"""Bridge already-proven native payloads to the common observation contract."""

from unicodedata import category

from .contracts import Locator
from .native_numbers import pptx_rows
from .pdf_glyphs import display_number
from .pdf_matrix import number, without_unit
from .pdf_tables import VERIFIED_PDF_PARSERS, _MARKED_VALUE, _MARKER_LABEL, _REGIONAL_NOTE, _unit
from .source_observations import CACHE_KEY, Declaration, NATIVE_KEY, Observation, ObservationBatch


# Change one format's value when its adapter changes. Canonical text/span IDs
# retain their separate versioning so additive observations can be refreshed.
# common-pdf/5: annotation markers are separated from numeric glyphs (D10-B).
# common-pdf/6: a physical-table value under an unread upper header is withheld,
# and a year header's raised estimate/forecast suffix stays body text (D11).
# common-docx/4, common-pptx/4: Office headers, units and chart displays (D10-A).
# common-docx/5: DOCX native OOXML chart readings and embedded visual parts.
# common-sheet/1: XLSX/CSV sheet cells with sheet coordinates and formulas.
REVISIONS = {"pdf": "common-pdf/6", "docx": "common-docx/5", "pptx": "common-pptx/4"}
REVISIONS["xlsx"] = "common-sheet/1"
REVISIONS["csv"] = "common-sheet/1"
_PDF_DERIVED = ("pdf_labelled_bars", "pdf_tables", "pdf_unbound_tables", "pdf_physical_tables", NATIVE_KEY, CACHE_KEY)
# XLSX and CSV share one revision; both are read as kind "sheet" under the "xlsx" key
# (their refusals are stored as "xlsx_refusals" by sheet_extraction).
_BY_KIND = {"page": "pdf", "section": "docx", "slide": "pptx", "sheet": "xlsx"}


def _texts(path):
    strings = (value.get("text") if isinstance(value, dict) else value for value in path)
    return tuple(value for value in strings if isinstance(value, str) and value.strip())


def _pdf_notes(notes):
    groups = {"unit": [], "period": [], "footnotes": [], "scope": []}
    for note in notes:
        label = note.get("label", "")
        # A keyed note keeps its marker separately from its wording.
        original = (note.get("text") if label.startswith(_MARKER_LABEL) else None) or note.get("raw") or note.get("text")
        placement = note.get("placement")
        if not original or not placement:
            continue
        field = ("unit" if "unit" in label or label in {"단위", "기본 단위"} else
                 "period" if label == "period" else "footnotes"
                 if "footnote" in label or label.startswith("marker")
                 or label in {"note", "notes", "주석", "각주", "forecast revision"} else "scope")
        kind = note.get("scope", {}).get("kind")
        scope = (note["applies_to"] if note.get("applies_to") else
                 "cell" if placement == "value" or kind == "marked_cell" else
                 "row" if placement in {"row", "row group"} or kind in {"row", "region_row"} else
                 "column" if placement == "header" and kind != "table" else "table")
        locator = Locator("page", note["page"]) if type(note.get("page")) is int else None
        groups[field].append(Declaration(text=original, scope=scope, bbox=note.get("bbox"),
                                         locator=locator, marker=label or None))
    return groups


def _labels(cell):
    reading = cell.get("glyphs") or {}
    labels = [label for marker in reading.get("markers", ()) for label in marker["labels"]]
    if (mark := _MARKED_VALUE.fullmatch(cell.get("raw") or "")):
        labels.append(mark[2])
    return set(labels)


def _context(physical):
    """Table notes and marker positions of one physical table."""
    if physical is None:
        return None
    cells = {(cell["row"], cell["column"]): cell for cell in physical["cells"]}
    return dict(notes=physical.get("notes") or [], cells=cells, reason=physical.get("reason"),
                conflicts=set(physical.get("note_conflicts", ())))


def _note_limitations(context, cell, notes):
    """Name why a separated marker has no linked explanation."""
    labels = _labels(cell)
    if not labels:
        return ()
    bound = {note.get("label", "").removeprefix(_MARKER_LABEL) for note in notes
             if note.get("label", "").startswith(_MARKER_LABEL)}
    missing = labels - bound
    if not missing:
        return ()
    if context is not None and missing & context["conflicts"]:
        return ("footnote_note_ambiguous",)
    return ("footnote_note_unresolved",)


def _bound_notes(context, row, column, own=()):
    """Notes owned by the table, with keyed notes only where a marker establishes them."""
    if context is None:
        return list(own)
    cells = context["cells"]
    here = cells.get((row, column), {})
    first = min((c for r, c in cells if r == row), default=None)
    row_labels = _labels(cells.get((row, first), {})) if first is not None and first != column else set()
    column_labels = set().union(*(_labels(cell) for (r, c), cell in cells.items() if c == column and r < row
                                  and number(cell.get("raw") or "") is None and display_number(cell.get("raw") or "") is None)) \
        if cells else set()
    cell_labels = _labels(here)
    seen = {(item.get("label"), tuple(item.get("bbox") or ())) for item in own}
    result = list(own)
    for note in context["notes"]:
        key = (note.get("label"), tuple(note.get("bbox") or ()))
        kind = note.get("scope", {}).get("kind")
        if kind == "marked_cell":
            marker = note["scope"]["marker"]
            applies = ("cell" if marker in cell_labels else "row" if marker in row_labels
                       else "column" if marker in column_labels else None)
            if applies is None:
                continue
            note = dict(note, applies_to=applies)
        elif kind == "region_row":
            continue  # bound per row by the established adapter path
        if key not in seen:
            seen.add(key)
            result.append(note)
    return result


def _pdf_cell(cell, table, row_path, column_path, context=None):
    notes = _bound_notes(context, cell["row"], cell["column"], cell.get("notes", ()))
    limitations = ((cell["reason"],) if cell.get("reason") else ()) + _note_limitations(context, cell, notes)
    return Observation(raw=cell["raw"], state="grounded", table=table, row=cell["row"], column=cell["column"],
                       bbox=cell["bbox"], glyph_bbox=cell["glyph_bbox"], row_path=row_path, column_path=column_path,
                       limitations=limitations, glyphs=cell.get("glyphs"),
                       **_pdf_notes(notes))


def _pdf_ledger_observations(native, physical_ids, physical_tables=None):
    physical_tables = physical_tables or {}
    unbound = native.get("pdf_unbound_tables", ())
    ledgers = [table for table in native.get("pdf_tables", ()) if table["parser"] in VERIFIED_PDF_PARSERS]
    identities = sorted({tuple(table["bbox"]) for table in (*unbound, *ledgers) if table.get("bbox")},
                        key=lambda box: (box[1], box[0], box[3], box[2]))
    table_ids = {box: index for index, box in enumerate(identities, 1)}
    table_ids.update(physical_ids)
    for index, table in enumerate(unbound, 1):
        number = table_ids.get(tuple(table.get("bbox", ())), index)
        context = _context(physical_tables.get(tuple(table.get("bbox", ()))))
        for cell in table["cells"]:
            labels = _texts(cell["row_labels"])
            if not cell.get("glyph_bbox"):
                continue
            # Multiple plausible row owners remain discoverable by coordinates.
            # Do not create a named match by selecting one label arbitrarily.
            row_path = _texts(cell.get("row_path", ())) or (labels if len(labels) == 1 else ())
            yield _pdf_cell(cell, number, row_path,
                            (cell["header"],) if cell.get("header") else (), context)
    for table in ledgers:
        number = table_ids.get(tuple(table.get("bbox", ()))) or table.get("table")
        context = _context(physical_tables.get(tuple(table.get("bbox", ()))))
        for cell in table["facts"]:
            if cell.get("glyph_bbox"):
                yield _pdf_cell(cell, number or cell["table"], _texts([cell.get("row_label")]),
                                _texts(cell.get("support", {}).get("column_path") or [cell.get("column_header")]))
        for cell in table.get("unverified_cells", ()):
            if cell.get("glyph_bbox") and number:
                labels = cell["row_labels"]
                row = next((labels[key] for key in ("metric", "entity", "region", "period") if labels.get(key)), None)
                yield _pdf_cell(cell, number, _texts([row]), _texts(cell["header_path"]), context)


def _numeric(raw):
    mark = _MARKED_VALUE.fullmatch(raw)
    text = mark[1] if mark else raw
    if (value := number(text)) is not None:
        return value
    # Display-only grounding also accepts visible point and currency signs.
    if reading := display_number(text):
        return reading["text"], reading["unit"] or reading["currency"]
    return None


def _physical_pdf_observations(table):
    context = _context(table)
    visible = [cell for cell in table["cells"] if cell["state"] == "visible"]
    by_row = {}
    for cell in visible:
        by_row.setdefault(cell["row"], []).append(cell)
    # Require a visible left label and a numeric body before deriving any
    # header ownership for a table of unknown business type.
    body = [r for r, cells in by_row.items() if r > 1 and cells[0]["column"] == 1
            and _numeric(cells[0]["raw"]) is None and any(_numeric(cell["raw"]) for cell in cells[1:])]
    first_body = min(body, default=1)
    headers = [cell for cell in visible if cell["row"] < first_body]
    # Header cells with text that could not be read as visible (a glyph hazard
    # or a failed glyph check). Whatever the cause, a value below one of them
    # would be shown without that level of its column path.
    unread = [cell for cell in table["cells"] if cell["row"] < first_body
              and cell["state"] in ("ambiguous", "unverified")]
    for cell in visible:
        r, c = cell["row"], cell["column"]
        left, _, right, _ = cell["bbox"]
        path = [header for header in headers if header["bbox"][0] <= left < right <= header["bbox"][2]]
        has_leaf = any(header["row"] == first_body - 1 and
                       (header["bbox"][0], header["bbox"][2]) == (left, right) for header in path)
        incomplete = any(header["bbox"][0] < right and left < header["bbox"][2] for header in unread)
        row = by_row[r][0]
        row_path = (row["raw"],) if r in body and c > 1 else ()
        number_value = _numeric(cell["raw"])
        grounded = bool(c > 1 and row_path and number_value and has_leaf and not incomplete
                        and table.get("reason") != "overlapping_physical_tables")
        notes = []
        if grounded:
            notes = [note for note in table["notes"] if note.get("scope", {}).get("kind") == "region_row"
                     and _REGIONAL_NOTE.fullmatch(note["text"])[1] == row["raw"]]
            notes = _bound_notes(context, r, c, notes)
            notes.extend(
                dict(label="unit", raw=header["raw"], bbox=header["bbox"], placement="header")
                for header in path if without_unit(header["raw"], _unit)[1] or _unit(header["raw"])
            )
            if number_value[1]:
                notes.append(dict(label="unit", raw=number_value[1], bbox=cell["bbox"], placement="value"))
        limitations = ["physical_structure_only"] if not grounded else ["unverified_business_binding"]
        if incomplete and c > 1 and row_path:
            limitations.append("header_path_incomplete")
        if grounded:
            limitations.extend(_note_limitations(context, cell, notes))
        if table.get("configuration"):
            limitations.append(table["configuration"])
        if table.get("reason"):
            limitations.append(table["reason"])
        yield Observation(raw=cell["raw"], state="grounded" if grounded else "candidate",
                          table=table["table"], row=r, column=c, bbox=cell["bbox"],
                          glyph_bbox=cell["glyph_bbox"], row_path=row_path,
                          column_path=_texts(header["raw"] for header in path) if grounded else (),
                          limitations=tuple(limitations), glyphs=cell.get("glyphs"),
                          **_pdf_notes(notes))
    for cell in table["cells"]:
        if cell["state"] == "ambiguous":
            # The reading is retained for review, with the specific reason, and
            # never becomes a displayed value, business fact or operand.
            reading = cell.get("glyphs") or {}
            yield Observation(raw=cell["raw"], state="candidate", table=table["table"], row=cell["row"],
                              column=cell["column"], bbox=cell["bbox"], glyphs=reading or None,
                              limitations=tuple(dict.fromkeys(
                                  ["numeric_glyph_ambiguous", reading.get("reason") or "numeric_glyph_ambiguous"])))


def _pdf(native):
    physical = native.get("pdf_physical_tables", ())
    physical_ids = {tuple(table["bbox"]): table["table"] for table in physical}
    by_box = {tuple(table["bbox"]): table for table in physical}
    originals = tuple(_pdf_ledger_observations(native, physical_ids, by_box))
    yield from originals
    already_bound = {item.bbox for item in originals}
    for table in physical:
        for item in _physical_pdf_observations(table):
            if item.bbox not in already_bound:
                yield item


def _docx(native):
    for table in native.get("structured_tables", ()):
        facts = {(cell["row"], cell["column"]): cell for cell in table["facts"]}
        for row, values in enumerate(table["rows"], 2):
            for column, value in enumerate(values, 1):
                if not value.strip():
                    continue
                fact = facts.get((row, column))
                raw_unit = fact.get("raw_unit") if fact else None
                unit = (Declaration(text=raw_unit, scope="row"),) if raw_unit else ()
                yield Observation(raw=value, state="grounded", table=table["table"], row=row, column=column,
                                  column_path=_texts([table["headers"][column - 1]]),
                                  row_path=_texts([fact.get("row_label")]) if fact else (), unit=unit)


def _pptx(native):
    for cell in pptx_rows(native):
        position = cell["native_locator"]
        shape = position["shape_id"]
        unit = tuple(Declaration(text=label, scope="header")
                     for label in _texts(cell.get("source_unit_labels", ())))
        if position["structure"] == "chart":
            yield Observation(raw=cell["native_value"], native_value=cell["native_value"], state="grounded",
                              shape=shape, series=position["series_index"], category=position["category_index"],
                              row_path=_texts([cell.get("series_label")]), column_path=_texts([cell.get("period")]),
                              unit=unit)
        else:
            column = position["column"]
            raw = cell["source_row"][column - 1]
            yield Observation(raw=raw, state="grounded", shape=shape, row=position["row"], column=column,
                              column_path=_texts([cell["source_headers"][column - 1]]),
                              row_path=_texts([cell.get("source_label")]),
                              unit=(Declaration(text=cell["source_fields"]["unit"], scope="row"),))


_READERS = {"pdf": _pdf, "docx": _docx, "pptx": _pptx,
            # Sheet spans always store their observation batch; there is nothing older to rebuild from.
            "xlsx": lambda native: ()}


STALE_REASON = "observation_revision_stale"
# Readings an adapter derives from the original. Office facts, section text and
# citation addresses live outside these keys and are not withdrawn.
_OFFICE_DERIVED = (NATIVE_KEY, CACHE_KEY, "office_table_sources", "office_chart_sources", "office_image_parts")


def _derived(fmt):
    return _PDF_DERIVED if fmt == "pdf" else _OFFICE_DERIVED


def is_stale(native, kind):
    """True when the stored readings were withdrawn as an earlier adapter revision."""
    fmt = _BY_KIND.get(kind)
    return bool(fmt and native and any(
        isinstance(item, dict) and item.get("reason") == STALE_REASON
        for item in native.get(f"{fmt}_refusals", ())))


def current_native(kind, native):
    """Withdraw table and chart readings stored by an earlier adapter revision (DEC-1).

    Applies to every format. Page, section and slide text, the original file and
    citation addresses are kept. Withdrawn readings are never shown or computed
    on; an automatic refresh from the stored original replaces them.
    """
    fmt = _BY_KIND.get(kind)
    if fmt is None or not native or native.get(CACHE_KEY) == REVISIONS[fmt]:
        return native
    derived = _derived(fmt)
    if not any(key in native for key in derived):
        return native
    kept = {key: value for key, value in native.items() if key not in derived}
    # PDF refusals were produced by the withdrawn reading; Office refusals
    # describe native artifacts that remain, so they are kept alongside.
    earlier = [] if fmt == "pdf" else list(kept.get(f"{fmt}_refusals", ()))
    return kept | {f"{fmt}_refusals": [*earlier, {"reason": STALE_REASON}]}


def batch_for(native, kind):
    fmt = _BY_KIND[kind]
    if is_stale(native, kind):
        # Never rebuild readings from the remaining keys of a withdrawn payload.
        return ObservationBatch(parser=REVISIONS[fmt], cells=(), limitations=(STALE_REASON,))
    if NATIVE_KEY in native:
        return ObservationBatch.model_validate(native[NATIVE_KEY])
    limitations = tuple(dict.fromkeys(item["reason"] for item in native.get(f"{fmt}_refusals", ())))
    return ObservationBatch(parser=REVISIONS[fmt], cells=tuple(_READERS[fmt](native)), limitations=limitations)


def observation_payload(native, kind):
    fmt = _BY_KIND[kind]
    batch = batch_for(native, kind)
    return batch.native_payload() | {CACHE_KEY: REVISIONS[fmt]}


def row_label(observation):
    raw = " / ".join(observation.row_path)
    bullet, _, name = raw.partition(" ")
    if ("unverified_business_binding" in observation.limitations
            and len(bullet) == 1 and category(bullet) == "Co" and name.strip()):
        return name.strip(), raw
    return raw, None
