"""Assign captions, footnotes and scope declarations to their owning PDF tables."""

import math
import re

from . import pdf_matrix
from .pdf_context import table_title
from .pdf_table_grid import (
    _ANNOTATED, _BLOCK_FIELDS, _CAPTION, _clean, _contains, _COVERAGE, _KEYED_NOTE, _MARKED_NOTE, _MARKED_VALUE,
    _MARKER_LABEL, _NOTE, _NUMBERED_CAPTION, _NUMBERED_SCOPE, _PAGE_FOOTNOTE, _PERIOD_BASIS, _REGIONAL_NOTE,
    _REGIONAL_ROWS, _SCOPE_SENTENCE, _SCOPED_UNIT, _TABLE_TAG, _unit, _UNIT_SENTENCE,
)


def _note_boundaries(grid, horizontal_edges):
    left, _, right, bottom = grid.bbox
    last_top = grid.cells[-1][0][1]
    pitch = bottom - last_top
    # A full-width next rule can establish proximity for notes even when the
    # trailing cells lack vertical borders and cannot be published.
    trailing = [edge["top"] for edge in horizontal_edges
                if math.isclose(edge["top"] - bottom, pitch, abs_tol=1)
                and edge["top"] > bottom
                and math.isclose(edge["x0"], left, abs_tol=1)
                and math.isclose(edge["x1"], right, abs_tol=1)]
    return (bottom, *trailing)


def _same_lane(left, right):
    return max(left[0], right[0]) < min(left[2], right[2])


def _line_box(line):
    return tuple(line[key] for key in ("x0", "top", "x1", "bottom"))


def _heading(line, reference):
    if _CAPTION.match(line["text"]):
        return True
    chars = line["chars"]
    return (bool(chars) and max(c["size"] for c in chars) > max(c["size"] for c in reference["chars"]) * 1.15
            and all("bold" in c.get("fontname", "").casefold() for c in chars if c["text"].strip()))


def _table_declaration(line):
    raw = _clean(line["text"])
    if _REGIONAL_NOTE.fullmatch(raw):
        return "regional scope", raw, raw
    if raw.startswith("* 출처:"):
        return "regional source", raw.removeprefix("* 출처:").strip(), raw
    if note := _MARKED_NOTE.fullmatch(raw):
        return _MARKER_LABEL + note[1], note[2], raw
    if leading := line.get("leading_markers"):
        # A separated superscript at the start of the line keys the note.
        if len(leading) == 1 and raw:
            return _MARKER_LABEL + leading[0], raw, raw
        return None
    if note := _KEYED_NOTE.fullmatch(raw):
        return _MARKER_LABEL + note[1], note[2], raw
    if note := _NOTE.fullmatch(raw):
        return note[1].casefold(), note[2], raw
    if note := (_SCOPED_UNIT.fullmatch(raw) or _UNIT_SENTENCE.fullmatch(raw)):
        content = note[1].rstrip(".").strip()
        if qualification := _ANNOTATED.fullmatch(content):
            unit = _unit(qualification[1])
            scale = re.fullmatch(r"([\d,]+) vehicles per reported unit", qualification[2], re.I)
            if unit and scale and unit == ("대", scale[1].replace(",", "")):
                content = qualification[1]
        return "unit", content, raw
    if note := (_COVERAGE.fullmatch(raw) or _NUMBERED_SCOPE.fullmatch(raw)):
        return "scope", note[1], raw
    if note := _PERIOD_BASIS.fullmatch(raw):
        return "basis", note[1], raw
    if _SCOPE_SENTENCE.fullmatch(raw):
        return "scope", raw, raw
    if _CAPTION.match(raw) and (caption := _ANNOTATED.fullmatch(raw)) and _unit(caption[2]):
        return "unit", caption[2], raw
    if caption := re.fullmatch(r"(.+?)\s*\(\s*(?:unit|단위)\s*:\s*([^()]+)\)(?:\s*[|❙])?", raw, re.I):
        # Caption units are explicit even when the table has no number.
        return "caption", caption[1]+"\n"+caption[2], raw
    return None


def _between(line_box, grid, first, last, other_tables):
    return any(first <= other[1] < other[3] <= last and _same_lane(line_box, other)
               and _same_lane(grid.bbox, other) for other in other_tables)


def _plausible_owner(box, line, grid, rules, obstacles, lines):
    if not _same_lane(grid.bbox, box):
        return None
    top = grid.bbox[1]
    pitch = grid.cells[0][0][3] - top
    if 0 <= top - box[3] <= 3 * pitch:
        if _between(box, grid, box[3], top, obstacles):
            return None
        intervening = [other for other in lines if box[3] <= other["top"] < other["bottom"] <= top
                       and _same_lane(grid.bbox, _line_box(other))]
        if any(_heading(other, line) for other in intervening):
            return None
        # A short continuous block accepts ordinary explanatory lines. A broken block
        # is plausible enough to withhold, but does not establish ownership.
        ends = [box[3], *(other["bottom"] for other in intervening)]
        starts = [*(other["top"] for other in intervening), top]
        joined = all(start - end <= 1.5 * pitch for end, start in zip(ends, starts, strict=True))
        return "above" if joined else "uncertain"
    if any(0 <= box[1] - edge <= 28 for edge in rules):
        if not _between(box, grid, grid.bbox[3], box[1], obstacles):
            return "below"
    return None


def _owned_notes(lines, grids, boundaries, other_tables, seen):
    notes = [[] for _ in grids]
    ambiguous = set()
    for line in lines:
        if not (parsed := _table_declaration(line)):
            continue
        label, text, raw = parsed
        box = _line_box(line)
        if any(_contains(bounds, box) for bounds in other_tables):
            continue
        reference = _TABLE_TAG.search(raw) if any(pattern.fullmatch(raw) for pattern in (
            _SCOPED_UNIT, _COVERAGE, _NUMBERED_SCOPE,
        )) else None
        owners = []
        for i,grid in enumerate(grids):
            if label in {"regional scope", "regional source"} and grid.configuration != _REGIONAL_ROWS:
                continue
            if label.startswith(_MARKER_LABEL) and not any(
                    (mark := _MARKED_VALUE.fullmatch(value)) and _MARKER_LABEL + mark[2] == label
                    and pdf_matrix.number(mark[1]) is not None for row in grid.rows for value in row) and not (
                    seen.partition is not None and any(
                        label.removeprefix(_MARKER_LABEL) in marker.labels
                        for marker in seen.partition.markers_in(grid.bbox))):
                continue
            scope_lines = lines
            caption = None
            if reference:
                captions = [candidate for candidate in lines
                            if candidate is not line and not _table_declaration(candidate)
                            and (name := _NUMBERED_CAPTION.match(candidate["text"]))
                            and name[1].casefold() == reference[1].casefold()
                            and _plausible_owner(_line_box(candidate),candidate,grid,boundaries[i],other_tables,lines)=="above"]
                if len(captions)!=1 or not seen.verify(_line_box(captions[0]),captions[0]["text"]):
                    continue
                caption = captions[0]
                scope_lines = [candidate for candidate in lines if candidate is not captions[0]]
            placement = _plausible_owner(box,line,grid,boundaries[i],other_tables,scope_lines)
            if label == "regional source" and placement != "below":
                continue
            if placement not in ("above", "below") and caption:
                # A numbered declaration can precede its caption by a short
                # reporting block. The unique matching caption must itself
                # touch this grid's local scope. Other headings and grids
                # still stop association.
                last = caption["top"]
                pitch = grid.cells[0][0][3] - grid.bbox[1]
                named = _NUMBERED_CAPTION.match(caption["text"])
                intervening = [other for other in lines if box[3] <= other["top"] < other["bottom"] <= last
                               and _same_lane(grid.bbox,_line_box(other))]
                if (named and named[1].casefold() == reference[1].casefold()
                        and 0 <= last - box[3] <= 4*pitch
                        and _same_lane(grid.bbox,box)
                        and not _between(box,grid,box[3],last,other_tables)
                        and not any(_heading(other,line) for other in intervening)
                        and sum(bool((ref := _NUMBERED_CAPTION.match(other["text"]))
                                     and ref[1].casefold() == reference[1].casefold()
                                     and _same_lane(grid.bbox,_line_box(other))) for other in lines) == 1):
                    placement = "above"
            if placement:
                owners.append((i,placement))
        if reference and not owners:
            ambiguous.update(i for i,grid in enumerate(grids)
                             if _plausible_owner(box,line,grid,boundaries[i],other_tables,lines))
        if not owners:
            continue
        index, placement = owners[0]
        left, _, right, _ = grids[index].bbox
        # Rounded line intersections and glyph bounds use different PDF point precision.
        if (len(owners) != 1 or placement == "uncertain" or not left-.25 <= box[0] < box[2] <= right+.25
                or not seen.verify(box, raw)):
            ambiguous.update(i for i, _ in owners)
        else:
            notes[index].append({"label": label, "text": text, "bbox": box, "placement": placement, "raw": raw})
    for i, grid in enumerate(grids):
        if i in ambiguous:
            continue
        for item in _caption_block(lines, grid, other_tables, seen):
            if not any(old["bbox"] == item["bbox"] for old in notes[i]):
                notes[i].append(item)
    return [None if i in ambiguous else value for i, value in enumerate(notes)]


def _page_footnotes(lines, edges, width, partition, seen):
    """Footnotes below a short separator rule, keyed to a unique page marker.

    Word processors print the note text at the bottom of the page under a
    short rule. A note is linked only when its key matches exactly one
    separated marker on the same page and no other line uses that key.
    """
    rules = [edge for edge in edges if edge["x1"] - edge["x0"] < .4 * width
             and edge["x1"] - edge["x0"] > 18 and not any(
                 other is not edge and abs(other["top"] - edge["top"]) < 1.5
                 and (other["x0"] >= edge["x1"] - 1 or other["x1"] <= edge["x0"] + 1)
                 for other in edges)]
    if not rules:
        return {}
    separator = max(rules, key=lambda edge: edge["top"])
    zone = [line for line in lines if line["top"] > separator["top"]
            and line["x0"] >= separator["x0"] - 2 and line["top"] - separator["top"] < 220]
    keyed = {}
    for line in zone:
        if line.get("leading_markers") and len(line["leading_markers"]) == 1:
            key, text = line["leading_markers"][0], _clean(line["text"])
        elif note := _PAGE_FOOTNOTE.fullmatch(_clean(line["text"])):
            key, text = note[1], note[2]
        else:
            continue
        keyed.setdefault(key, []).append((line, text))
    owners = {}
    for marker in partition.markers:
        for label in marker.labels:
            owners.setdefault(label, []).append(marker)
    found = {}
    for key, notes in keyed.items():
        if len(notes) != 1 or len(owners.get(key, ())) != 1:
            continue
        line, text = notes[0]
        if not seen.verify(_line_box(line), line["text"]):
            continue
        found[key] = (owners[key][0], dict(label=_MARKER_LABEL + key, text=text, raw=_clean(line["text"]),
                                           bbox=_line_box(line), placement="page_footnote"))
    return found


def _caption_block(lines, grid, obstacles, seen):
    """Bind a contiguous declaration block above a directly attached bold caption."""
    left, top, right, _ = grid.bbox
    if any(box[3] <= top and _same_lane(box, grid.bbox) for box in obstacles):
        return []
    pitch = grid.cells[0][0][3] - top
    above = [line for line in lines if line["bottom"] <= top and _same_lane(_line_box(line), grid.bbox)]
    if not above:
        return []
    caption = above.pop()
    chars = [char for char in caption["chars"] if char["text"].strip()]
    if (top - caption["bottom"] > pitch or not chars or _table_declaration(caption)
            or not (_NUMBERED_CAPTION.match(caption["text"])
                    or all("bold" in char.get("fontname", "").casefold() for char in chars))
            or not left-.25 <= caption["x0"] < caption["x1"] <= right+.25
            or not seen.verify(_line_box(caption), caption["text"])):
        return []
    records = []
    start = caption["top"]
    for line in reversed(above):
        parsed = _table_declaration(line)
        if start - line["bottom"] > pitch or not parsed or parsed[0] not in _BLOCK_FIELDS:
            break
        label, value, raw = parsed
        if (not left-.25 <= line["x0"] < line["x1"] <= right+.25
                or not seen.verify(_line_box(line), raw)):
            return []
        records.append(dict(label=label, text=value, raw=raw, bbox=_line_box(line), placement="above"))
        start = line["top"]
    # A labeled entity/region pair distinguishes report metadata from prose.
    return records if {"entity", "region"} <= {item["label"] for item in records} else []


def _scoped_notes(context, lines, grids, rules, obstacles, seen, number):
    """Attach a declaration only through a visible and uniquely owned table title."""
    attached = [[] for _ in grids]
    if context is None:
        return attached
    title_counts, declarations = context
    for line in lines:
        title = table_title(line["text"])
        if not title or title not in declarations:
            continue
        box = _line_box(line)
        owners = [(i, placement) for i, grid in enumerate(grids)
                  if (placement := _plausible_owner(box, line, grid, rules[i], obstacles, lines))
                  in ("above", "uncertain")]
        if not owners:
            continue
        proof = seen.verify(box, line["text"])
        related = declarations[title]
        first, placement = owners[0]
        left, _, right, _ = grids[first].bbox
        valid = (len(owners) == 1 and placement == "above" and title_counts[title] == 1 and proof
                 and left - .25 <= box[0] < box[2] <= right + .25
                 and not any(_contains(bounds, box) for bounds in obstacles)
                 and all(item["verification"] == "STRUCTURALLY_INHERITED" for item in related))
        for i, _ in owners:
            if not valid:
                attached[i] = None
            elif attached[i] is not None:
                anchor = dict(page=number, bbox=box, glyph_bbox=proof, raw=line["text"])
                attached[i].extend(dict(item, target=anchor) for item in related)
    return attached


def _local_note(item, page):
    label = item["label"]
    scope = {"kind": "table"}
    edge = "verified_table_geometry"
    if label == "regional scope":
        scope = {"kind": "region_row", "region": _REGIONAL_NOTE.fullmatch(item["text"])[1]}
        edge = "exact_region_designation"
    elif label.startswith(_MARKER_LABEL):
        scope = {"kind": "marked_cell", "marker": label.removeprefix(_MARKER_LABEL)}
        edge = "explicit_source_marker"
    return dict(item, page=page, scope=scope, relationship=edge, verification="STRUCTURALLY_INHERITED")
