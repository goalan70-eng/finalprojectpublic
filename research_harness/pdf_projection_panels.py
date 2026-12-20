"""Bind forecast levels in native tables whose percent and revision panels are separate."""
import re

from .pdf_matrix import number


PARSER = "pdf-projection-panels-v1"
_YEAR = re.compile(r"((?:19|20)\d{2})([ef])?", re.I)
_TITLE = re.compile(r"Table\s+\d+(?:\.\d+)*\s+(.+?)\s+(\d{1,2})", re.I)
_NUMBERED_CAPTION = re.compile(r"^Table\s+\d+(?:\.\d+)*\b", re.I)
_LEVEL_UNIT = re.compile(r"\(Percent change from previous year(?: unless indicated otherwise)?\)", re.I)
_SUFFIXES = re.compile(r"Note:\s*e\s*=\s*estimate;\s*f\s*=\s*forecast\.", re.I)
_CALENDAR = re.compile(r"\bAggregates(?P<conditional> that include these countries)? are "
                       r"(?:calculated|reported|compiled) [^.]*\bcalendar[- ]year basis\.", re.I)
_MEMBER_FOOTNOTE = re.compile(r"^(\d{1,2})\.\s*[^.]*\bfiscal year\b", re.I)
_SCOPE = re.compile(r"^(\d{1,2})\.\s*(Headline aggregate growth rates.+\.)$", re.I)
_REVISION = re.compile(r"Percentage[- ]point differences", re.I)
_UNIT_DECLARATION = re.compile(r"^(?:unit|units)\s*:\s*(.+)$", re.I)


def has_revision_panel(lines):
    return any(_REVISION.search(line["text"]) for line in lines)


def _box(chars):
    return (min(c["x0"] for c in chars), min(c["top"] for c in chars),
            max(c["x1"] for c in chars), max(c["bottom"] for c in chars))


def _spacing(chars):
    ordered = sorted(chars, key=lambda c: c["x0"])
    pieces, right = [], ordered[0]["x0"]
    for char in ordered:
        if char["x0"] - right > 1.4:
            pieces.append(" ")
        pieces.append(char["text"])
        right = max(right, char["x1"])
    return " ".join("".join(pieces).split())


def _visible_panel_line(line, left, right, read, verify):
    chars = [c for c in line["chars"] if left <= c["x0"] < c["x1"] <= right
             and c["text"].strip()]
    if not chars:
        return None
    bounds = _box(chars)
    text = _spacing(chars)
    raw = read(bounds)
    if "".join(text.split()) != "".join(raw.split()) or not verify(bounds, raw):
        return None
    return text, raw, bounds, chars


def _line_owned_below(lines, left, bottom, marker, read, verify):
    # Footnotes belonging to a different numbered table cannot supply either
    # the forecast symbol, the calendar basis or the aggregate method.
    anchors = {}
    for line in lines:
        if line["top"] < bottom or not left - .5 <= line["x0"] <= left + 4:
            continue
        body = " ".join(line["text"].split())
        if _NUMBERED_CAPTION.match(body):
            break
        if (unit := _UNIT_DECLARATION.fullmatch(body)) and unit[1].casefold().rstrip(".") not in {"%", "percent"}:
            return None
        for key, pattern in (("classification", _SUFFIXES),
                             ("aggregate scope", _SCOPE), ("basis", _CALENDAR)):
            match = pattern.search(body)
            if not match:
                continue
            if key == "aggregate scope" and match[1] != marker:
                continue
            proof = _visible_panel_line(line, left - .5, float("inf"), read, verify)
            if not proof or key in anchors:
                return None
            anchors[key] = proof, match
        if re.search(r"Aggregates [^.]*\bfiscal(?: year)? basis", body, re.I):
            return None
    if len(anchors) == 3:
        return anchors
    return None


def _calendar_proof(labels, start, note):
    proof, match = note
    if not match["conditional"]:
        return proof[2]
    member_note = _MEMBER_FOOTNOTE.match(proof[0])
    if not member_note:
        return None
    parent_x = labels[start][2][0]
    for child in labels[start+1:]:
        if child is None or child[2][0] <= parent_x + .5:
            return None
        chars = sorted(child[3], key=lambda char: char["x0"])
        marker = re.search(r"(?<!\d)(\d{1,2})$", child[0])
        if (marker and marker[1] == member_note[1] and len(chars) > len(marker[1])
                # A native superscript, not a region name ending in a digit.
                and max(c["size"] for c in chars[-len(marker[1]):]) < .85 * max(c["size"] for c in chars)):
            return child[2]
    return None


def verified_levels(left_panel, right_panel, boundary, lines, read, verify):
    """Return only forecast levels for visually parented headline aggregates."""
    left, top, right, bottom = left_panel.bbox
    other_left, other_top, other_right, other_bottom = right_panel.bbox
    if not (top == other_top and bottom == other_bottom and 0 <= other_left - right < 30):
        return []
    headers = left_panel.rows[0].cells
    rhs = right_panel.rows[0].cells
    labels = left_panel.extract()[0]
    comparison_labels = right_panel.extract()[0]
    years = [_YEAR.fullmatch(label or "") for label in labels]
    projected = {label for label in labels if label and label.casefold().endswith("f")}
    if (not all((*headers, *rhs, *years)) or len(years) < 3
            or len({m[1] for m in years}) != len(years)
            or not comparison_labels or not set(comparison_labels) <= projected
            or len(set(comparison_labels)) != len(comparison_labels)):
        return []
    if not all(verify(box, label) for box, label in zip(headers, labels, strict=True)):
        return []
    above = [l for l in lines if 0 <= top - l["bottom"] <= 32]
    captions, units, revision = [], [], []
    for line in above:
        if lead := _visible_panel_line(line, 0, right, read, verify):
            if caption := _TITLE.fullmatch(lead[0]):
                captions.append((lead, caption))
            if _LEVEL_UNIT.fullmatch(lead[0]):
                units.append(lead)
        if trailing := _visible_panel_line(line, other_left-.5, other_right+.5, read, verify):
            if _REVISION.fullmatch(trailing[0]):
                revision.append(trailing)
    if len(captions) != 1 or len(units) != 1 or len(revision) != 1:
        return []
    (caption_line, caption), = captions
    unit_line, = units
    left_edge = caption_line[2][0]
    if abs(unit_line[2][0] - left_edge) > 2 or caption_line[2][3] > unit_line[2][1]:
        return []
    for line in above:
        if caption_line[2][3] > line["top"]:
            continue
        item = _visible_panel_line(line, left_edge-.5, right, read, verify)
        if item and (unit := _UNIT_DECLARATION.fullmatch(item[0])) and unit[1].casefold().rstrip(".") not in {"%", "percent"}:
            return []
    if any(caption_line[2][3] < l["top"] < boundary and _NUMBERED_CAPTION.match(l["text"])
           for l in lines):
        return []
    # Keep the original metric name. The explicitly stated measurement is
    # year-over-year percent change even when the caption has no word "growth".
    caption_metric = caption[1].strip()
    metric = caption_metric if caption_metric.casefold().endswith((" growth", " growth rate")) else caption_metric+" growth"
    notes = _line_owned_below(lines, left_edge, boundary, caption[2], read, verify)
    if not notes:
        return []
    facts = []
    rows = left_panel.rows[1:]
    labels_by_row = []
    for row in rows:
        boxes = [box for box in row.cells if box]
        if not boxes:
            labels_by_row.append(None)
            continue
        low, high = boxes[0][1], boxes[0][3]
        if any(box[1::2] != (low, high) for box in boxes):
            labels_by_row.append(None)
            continue
        matches = [item for line in lines if low <= line["top"] and line["bottom"] <= high
                   and (item := _visible_panel_line(line, left_edge - .5, left - .5, read, verify))]
        labels_by_row.append(matches[0] if len(matches)==1 else None)
    for row_number, (row, label, child) in enumerate(zip(
            rows, labels_by_row, labels_by_row[1:] + [None], strict=True), 2):
        if not label or not child or child[2][0] - label[2][0] <= 2:
            continue
        if not all("bold" in c["fontname"].casefold() for c in label[3]) or re.search(r"\d|[:*†‡]", label[0]):
            continue
        if len(row.cells) != len(headers) or not (calendar := _calendar_proof(labels_by_row, row_number-2, notes["basis"])):
            continue
        for column, (cell, header, token) in enumerate(zip(row.cells, headers, years, strict=True),1):
            if (token[0] not in projected or not cell or cell[0::2] != header[0::2]):
                continue
            raw = read(cell)
            parsed = number(raw)
            if not parsed or parsed[1] not in (None, "%") or not (glyph := verify(cell, raw)):
                continue
            facts.append(dict(entity=label[0], period=token[1], label=metric, value=parsed[0], raw=raw,
                              row=row_number, column=column, bbox=cell, glyph_bbox=glyph, row_label=label[1],
                              column_header=token[0], support={"caption":caption_line[2],"entity":label[2],
                              "column_header":header,"first_child":child[2],"unit":unit_line[2],
                              "basis":notes["basis"][0][2],"basis_scope_witness":calendar,
                              "classification":notes["classification"][0][2]},
                              scope=notes["aggregate scope"][1][2],
                              declarations=[("caption",caption_line),("unit",unit_line),
                                            *((key,item) for key,(item,_) in notes.items())]))
    return facts
