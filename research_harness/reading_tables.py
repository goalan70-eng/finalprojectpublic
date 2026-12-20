"""Bounded layout hints and exact, request-local row references for Luna."""
import re

from .reading_text import MIN_QUOTE, flat

_PERIOD = re.compile(r"(?:19|20)\d{2}|(?:FY|Q|H)\s*\d|\d[QH]|\d\s*(?:분기|반기)", re.I)
_CELL = r"\(?[+−–△▲▼-]?(?:\d[\d,]*(?:\.\d+)?|\.\d+)(?:%p?|[pre])?\)?"
_PAIR = re.compile(rf"(?<!\S){_CELL}[ \t]+{_CELL}(?!\S)")
_TOTAL = re.compile(r"(?:합계|총계|소계|(?:grand\s+)?total)[ \t]+", re.I)
_NUMBER_LINE = re.compile(rf"{_CELL}(?:[ \t]+{_CELL})*")
_VALUE = re.compile(_CELL)
_LABELED_VALUE = re.compile(rf"([^\W\d_][^\d:：|]{{1,60}}?)\s*(?:[:：|]\s*|[ \t]+)({_CELL})")
_MAX_HINT = 420
_LEADER = re.compile(r"(?<!\S)\.(?:[ \t]*\.(?!\d)){2,}")


def _row_key(line):
    """Only a standalone run of dots between a label and the first value is decoration."""
    leader = _LEADER.search(line)
    if leader:
        label, cells = line[:leader.start()], line[leader.end():]
        if re.search(r"\w", label) and re.match(r"[ \t]+[+−–△▲(-]?\s*(?:\d|\.\d)", cells):
            return flat(label), flat(cells)
    return flat(line)


def original_dotted_rows(page, quote):
    """Recover one unique, contiguous block. Never join cells, skip rows or manufacture a quote."""
    if quote.count(".") < 3:
        return None
    wanted = [_row_key(line) for line in quote.strip().splitlines()]
    if not any(isinstance(key, tuple) for key in wanted):
        return None
    lines = page.splitlines()
    keys = [_row_key(line) for line in lines]
    found = None
    for start, key in enumerate(keys):
        if key != wanted[0] or keys[start:start + len(wanted)] != wanted:
            continue
        if found is not None:
            return None
        found = "\n".join(lines[start:start + len(wanted)]).strip()
    return found


def _columns(table, visible):
    """Only expose complete single- or two-level headers with unambiguous horizontal spans."""
    count = table.get("columns")
    if not isinstance(count, int) or not 3 <= count <= 16:
        return ()
    headings = {}
    for cell in table.get("cells", ()):
        row, col = cell.get("row"), cell.get("column")
        if row not in (1, 2) or col == 1:
            continue
        if not isinstance(col, int) or not 2 <= col <= count or (row, col) in headings:
            return ()
        headings[row, col] = cell

    def header(row, col):
        cell = headings.get((row, col), {})
        raw = flat(cell.get("raw") or "")
        if cell.get("state") != "visible" or not raw or len(raw) > 36 or raw not in visible or "|" in raw:
            return ""
        return raw

    labels = []
    right = None
    for col in range(2, count + 1):
        if (1, col) not in headings:
            continue
        top = header(1, col)
        if not top:
            return ()
        left, _, end, _ = headings[1, col]["bbox"]
        if left >= end or (right is not None and abs(left - right) > .25):
            return ()
        right = end
        stop = next((i for i in range(col + 1, count + 1) if (1, i) in headings), count + 1)
        if stop == col + 1:
            labels.append(top)
            continue
        # A parent spanning several columns must be tiled by distinct adjacent children.
        children = []
        for i in range(col, stop):
            child = header(2, i)
            if not child or child in children:
                return ()
            x, _, edge, _ = headings[2, i]["bbox"]
            if x >= edge or abs(x - left) > .25:
                return ()
            left = edge
            children.append(child)
        if abs(left - end) > .25:
            return ()
        labels.extend(f"{top} / {child}" for child in children)
    if len(labels) != count - 1 or len(set(labels)) != len(labels):
        return ()
    if sum(bool(_PERIOD.search(label)) for label in labels) < 2:
        # A complete first row of named columns (e.g. months, regions,
        # scenarios) can be useful too. Do not promote numbers or row data
        # to headers just because they have distinct bounding boxes.
        if (not all(re.search(r"[가-힣a-zA-Z]", label) and not re.fullmatch(_CELL, label) for label in labels)
                or " ".join(labels) not in visible):
            return ()
    return labels


def column_guide(native, text):
    """Layout metadata is optional. Never use it to add text beyond the opened excerpt."""
    if not isinstance(native, dict):
        return ""
    grids = native.get("pdf_physical_tables")
    if not isinstance(grids, (tuple, list)) or len(grids) != 1:
        return ""
    try:
        labels = _columns(grids[0], flat(text))
    except (AttributeError, KeyError, TypeError, ValueError):
        return ""
    return " | ".join(labels)


def _fragmented(lines):
    """Adjacent number-only lines with an isolated value can be chart labels in height order."""
    previous = 0
    for line in lines:
        count = len(line.split()) if _NUMBER_LINE.fullmatch(line.strip()) else 0
        if previous and count and (previous == 1 or count == 1):
            return True
        previous = count
    return False


def fragmented_series(text):
    """Several uneven rows of numeric labels, including an isolated cell."""
    lines = text.splitlines()
    return _fragmented(lines) and sum(bool(_PAIR.search(line)) for line in lines) >= 2


def single_value(text):
    return bool(_VALUE.fullmatch(text.strip()))


def total_row(text):
    """A total and its cells, with no header in the citation."""
    line = text.strip()
    label = _TOTAL.match(line)
    return bool(label and "\n" not in line and _PAIR.match(line, label.end()))


def mentions_label(text, label):
    return bool(re.search(r"(?<!\w)" + re.escape(label) + r"(?:에서|으로|[의과와이가은는을를도만])?(?!\w)", text, re.I))


def labeled_value(shelf, quote, question):
    """Only restore a literal two-field line. Never select a column by the answer's value."""
    value = quote["text"].strip()
    row = shelf.row(quote["ref"])
    if not row or row.evidence_id not in shelf.read or not single_value(value):
        return quote
    page = shelf.delivered.get(row.evidence_id, "")
    if page != row.text or page.count(value) != 1:
        return quote
    line = next(line.strip() for line in page.splitlines() if value in line)
    match = _LABELED_VALUE.fullmatch(line)
    if match and match[2] == value and mentions_label(question, match[1].strip()):
        return dict(quote, text=line)
    return quote


def annotate(shelf, ref, shown, budget):
    """Decorate a full delivered table, without making the labels or the guide citable."""
    row = shelf.row(ref)
    if not row or row.evidence_id not in shelf.read or budget < 10:
        return shown
    body = shelf.delivered.get(row.evidence_id, "")
    header = f"[{ref}] {shelf.title(shelf.tag_of[row.document_id])}\n"
    if not body or body != row.text or not shown.startswith(header + body) or "@R" in body:
        return shown
    lines = body.splitlines(keepends=True)
    rows = {i for i, line in enumerate(lines)
            if len(line) <= 320 and _PAIR.search(line) and len("".join(line.split())) >= MIN_QUOTE}
    if len(rows) < 2:
        return shown
    remaining = min(budget, _MAX_HINT)
    guide = column_guide(row.native, body)
    if not guide and _fragmented(lines):
        return shown
    note = f"\n{shelf.mark} {ref} 값 열 순서(상위 / 하위, 인용 제외) {guide}" if guide else ""
    if len(note) > remaining:
        note = ""
    remaining -= len(note)
    parts = []
    for i, block in enumerate(lines):
        token = f"@R{len(shelf.quote_rows) + 1}"
        if i in rows and len(token) + 1 <= remaining:
            shelf.quote_rows[ref, token] = block.strip()
            remaining -= len(token) + 1
            parts.append(token + " ")
        parts.append(block)
    return header + "".join(parts) + shown[len(header) + len(body):] + note


def expand(shelf, quote):
    """Accept only an entire issued address on its original page. Normal quote checks still follow."""
    token = quote["text"].strip()
    text = shelf.quote_rows.get((quote["ref"], token))
    if text is None:
        return quote
    row = shelf.row(quote["ref"])
    if row is None or row.evidence_id not in shelf.read or text not in shelf.delivered.get(row.evidence_id, ""):
        return quote
    return dict(quote, text=text)
