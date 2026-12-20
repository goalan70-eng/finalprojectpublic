"""Text-aligned tables without ruling lines, kept as display-only physical grids.

A block qualifies only when one header line and at least two body lines have
the same number of phrases, each body value aligns with exactly one header
column, the rows are evenly spaced and no other glyph lies inside the block.
Such grids never feed business ledgers; they only preserve the visible
physical address of each value.
"""

from .pdf_glyphs import display_number
from .pdf_matrix import number

CONFIGURATION = "text-aligned/display-only"
_PHRASE_GAP = .6      # word space inside one phrase, relative to font size
_ALIGN = 2.0          # points of tolerance for left/right/centre alignment
_PITCH_TOLERANCE = .15


def _numeric(text):
    return number(text) is not None or display_number(text) is not None


def _phrases(page):
    words = page.extract_words(x_tolerance=1.5, y_tolerance=2, keep_blank_chars=False, extra_attrs=["size"])
    words.sort(key=lambda w: (round(w["top"], 1), w["x0"]))
    lines = []
    for word in words:
        if lines and abs(lines[-1][0]["top"] - word["top"]) <= 1.0:
            lines[-1].append(word)
        else:
            lines.append([word])
    result = []
    for line in lines:
        line.sort(key=lambda w: w["x0"])
        phrases = [[line[0]]]
        for word in line[1:]:
            last = phrases[-1][-1]
            if word["x0"] - last["x1"] <= _PHRASE_GAP * max(word["size"], last["size"]) and \
                    abs(word["size"] - last["size"]) < .5:
                phrases[-1].append(word)
            else:
                phrases.append([word])
        result.append([dict(text=" ".join(w["text"] for w in p), x0=min(w["x0"] for w in p),
                            x1=max(w["x1"] for w in p), top=min(w["top"] for w in p),
                            bottom=max(w["bottom"] for w in p)) for p in phrases])
    return result


def _aligned(value, head):
    return (abs(value["x0"] - head["x0"]) <= _ALIGN or abs(value["x1"] - head["x1"]) <= _ALIGN
            or abs((value["x0"] + value["x1"]) - (head["x0"] + head["x1"])) <= 2 * _ALIGN)


def _header(line):
    if len(line) < 3 or _numeric(line[0]["text"]):
        return False
    return all(not _numeric(p["text"]) or p["text"].isdigit() and len(p["text"]) == 4 for p in line[1:])


def _body(line, header):
    if len(line) != len(header) or _numeric(line[0]["text"]):
        return False
    return all(_numeric(p["text"]) for p in line[1:])


def _overlaps(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def find(page, occupied):
    """Return cell grids (lists of rows of boxes) for qualifying borderless blocks."""
    lines = _phrases(page)
    grids, index = [], 0
    while index < len(lines):
        header = lines[index]
        box = (min(p["x0"] for p in header), min(p["top"] for p in header),
               max(p["x1"] for p in header), max(p["bottom"] for p in header))
        if not _header(header) or any(_overlaps(box, other) for other in occupied):
            index += 1
            continue
        body = []
        for line in lines[index + 1:]:
            if not _body(line, header):
                break
            body.append(line)
        grid = _grid(page, lines, header, body, occupied) if len(body) >= 2 else None
        if grid:
            grids.append(grid)
            occupied = [*occupied, _bbox(grid)]
            index += 1 + len(body)
        else:
            index += 1
    return grids


def _bbox(grid):
    return grid[0][0][0], grid[0][0][1], grid[-1][-1][2], grid[-1][-1][3]


def _grid(page, lines, header, body, occupied):
    rows = [header, *body]
    tops = [min(p["top"] for p in row) for row in rows]
    pitches = [b - a for a, b in zip(tops, tops[1:])]
    if min(pitches) <= 0 or max(pitches) - min(pitches) > _PITCH_TOLERANCE * min(pitches):
        return None
    columns = len(header)
    for c in range(1, columns):
        if not all(_aligned(row[c], header[c]) for row in body):
            return None
    spans = [(min(row[c]["x0"] for row in rows), max(row[c]["x1"] for row in rows)) for c in range(columns)]
    if any(left[1] >= right[0] for left, right in zip(spans, spans[1:])):
        return None
    bounds = [(left[1] + right[0]) / 2 for left, right in zip(spans, spans[1:])]
    if any(not all(bounds[c - 1] <= row[c]["x0"] and (c == columns - 1 or row[c]["x1"] <= bounds[c])
                   for row in body) for c in range(1, columns)):
        return None
    heights = [max(p["bottom"] for p in row) - min(p["top"] for p in row) for row in rows]
    half = (min(pitches) - max(heights)) / 2
    if half <= 0:
        return None
    left, right = spans[0][0] - _ALIGN, spans[-1][1] + _ALIGN
    top, bottom = tops[0] - half, max(p["bottom"] for p in body[-1]) + half
    # A shaded header band, when present, states the table's own extent.
    band = [rect for rect in page.rects if rect["top"] <= tops[0] <= rect["bottom"]
            and rect["x0"] <= left and rect["x1"] >= right and rect["bottom"] - rect["top"] < 2.5 * min(pitches)]
    if len(band) == 1:
        left, right, top = band[0]["x0"], band[0]["x1"], band[0]["top"]
    region = (left, top, right, bottom)
    if any(_overlaps(region, other) for other in occupied):
        return None
    # Ruling lines inside the block mean a ruled table, handled elsewhere.
    sides = [] if len(band) != 1 else [band[0]]
    for edge in page.edges:
        box = (edge["x0"] - .1, edge["top"] - .1, edge["x1"] + .1, edge["bottom"] + .1)
        if not _overlaps(region, box) or any(_on_rect(edge, rect) for rect in sides):
            continue
        return None
    centres = [phrase for line in lines for phrase in line
               if region[0] <= (phrase["x0"] + phrase["x1"]) / 2 < region[2]
               and region[1] <= (phrase["top"] + phrase["bottom"]) / 2 < region[3]]
    if len(centres) != sum(len(row) for row in rows):
        return None
    xs = [left, *bounds, right]
    ys = [top]
    for row, following in zip(rows, rows[1:]):
        ys.append((max(p["bottom"] for p in row) + min(p["top"] for p in following)) / 2)
    ys.append(bottom)
    if not all(a < b for a, b in zip(xs, xs[1:])) or not all(a < b for a, b in zip(ys, ys[1:])):
        return None
    return [[(xs[c], ys[r], xs[c + 1], ys[r + 1]) for c in range(columns)] for r in range(len(rows))]


def _on_rect(edge, rect, tolerance=.6):
    """True when an edge is one side of the header band rectangle."""
    horizontal = abs(edge["top"] - edge["bottom"]) < tolerance
    if horizontal:
        return (min(abs(edge["top"] - rect["top"]), abs(edge["top"] - rect["bottom"])) < tolerance
                and edge["x0"] >= rect["x0"] - tolerance and edge["x1"] <= rect["x1"] + tolerance)
    return (min(abs(edge["x0"] - rect["x0"]), abs(edge["x0"] - rect["x1"])) < tolerance
            and edge["top"] >= rect["top"] - tolerance and edge["bottom"] <= rect["bottom"] + tolerance)
