"""Locate visual material for local viewing. No OCR, model input or inferred measurements."""
from collections import defaultdict
from dataclasses import dataclass
from itertools import islice
from math import isfinite
import re
from statistics import median

from .visual_read_preview import validate_bbox


@dataclass(frozen=True)
class Location:
    group: str
    bbox: tuple[float, ...] | None = None
    index: int = 0  # Word figures are anchored in a section, not on a fixed page.
    display_number: int | None = None  # Physical page without a stored text span.


def _area(box):
    return (box[2] - box[0]) * (box[3] - box[1])


def _same_region(a, b):
    width = min(a[2], b[2]) - max(a[0], b[0])
    height = min(a[3], b[3]) - max(a[1], b[1])
    return width > 0 and height > 0 and width * height >= .8 * min(_area(a), _area(b))


def _display_box(bounds, frame, rotation):
    """PDF points are bottom-up. The viewer uses the rotated, cropped image, top-down."""
    x, y, r, t = bounds
    left, bottom, right, top = frame
    a, b = (x - left) / (right - left), (top - t) / (top - bottom)
    c, d = (r - left) / (right - left), (top - y) / (top - bottom)
    for _ in range(rotation // 90):
        a, b, c, d = 1 - d, a, 1 - b, c
    return a, b, c, d


def _candidate(group, box, *, padding=True):
    if len(box) != 4 or not all(isfinite(x) for x in box):
        return None
    x, y, r, b = (min(1., max(0., x)) for x in box)
    width, height = r - x, b - y
    # Skip logos, lines, background fills and page-sized scans. A scan still has a page link.
    if min(width, height) < .065 or not .018 <= width * height < .88:
        return None
    if padding:
        x, y, r, b = max(0, x-.014), max(0, y-.035), min(1, r+.014), min(1, b+.015)
    return Location(group, validate_bbox((x, y, r, b)))


def _ruled_regions(lines):
    """Horizontal rules with matching endpoints often survive a fragmented table extraction."""
    columns = defaultdict(list)
    for x, y, r, b in lines:
        columns[round(x, 2), round(r, 2)].append((y + b) / 2)
    for (x, r), ys in columns.items():
        group = []
        for y in sorted(ys):
            if group and y - group[-1] < .005:
                continue  # multiple strokes on one border
            if group and y - group[-1] > .2:
                yield from _row_block(x, r, group)
                group = []
            group.append(y)
        yield from _row_block(x, r, group)


def _row_block(x, r, ys):
    if len(ys) < 3 or ys[-1] - ys[0] < .08:
        return
    # Leave context for a header without a top border and a note below the last rule.
    step = median(b - a for a, b in zip(ys, ys[1:]))
    yield _candidate("table", (x, ys[0] - min(ys[1] - ys[0], step, .12), r, ys[-1] + .03))


def _plots(paths, lines):
    """Use a shared axis as an anchor. A coloured rectangle by itself may just be a heading."""
    for x, y, r, _ in lines[:128]:
        # A small line chart often consists of two axes and one path, with no enclosing box.
        starts = [top for left, top, right, bottom in paths
                  if abs(left - x) < .01 and right - left < .01
                  and abs(bottom - y) < .01 and y - top > .04]
        if starts:
            yield _candidate("chart", (x - .025, min(starts) - .02, r + .015, y + .025))
        bars = [p for p in paths if x <= p[0] < p[2] <= r and abs(y - p[3]) < .01
                and .01 <= p[2] - p[0] <= (r - x) / 3 and p[3] - p[1] > .05]
        if len(bars) < 2 or max(p[0] for p in bars) <= min(p[2] for p in bars):
            continue
        top = min(p[1] for p in bars)
        # Include an aligned panel title, if present, without spanning the neighbouring panel.
        titles = [p for p in paths if p[0] <= x and p[2] >= r and p[2] - p[0] <= 2 * (r - x)
                  and .02 <= p[3] - p[1] <= .12 and 0 <= top - p[3] <= .3]
        if titles:
            x, top, r, _ = max(titles, key=lambda p: p[3])
        notes = [p for p in paths if abs(x - p[0]) < .01 and abs(r - p[2]) < .01
                 and 0 <= p[1] - y <= .15 and .02 <= p[3] - p[1] <= .2]
        bottom = min(notes, key=lambda p: p[1])[3] if notes else y + .04
        yield _candidate("chart", (x, top, r, bottom))

    # Horizontal bars share a vertical baseline. Require distinct lengths to avoid a table grid.
    axes = (p for p in paths if p[2] - p[0] < .01 and p[3] - p[1] >= .08)
    for x, y, _, bottom in islice(axes, 128):
        bars = [p for p in paths if abs(p[0] - x) < .01 and y <= p[1] < p[3] <= bottom
                and .01 <= p[3] - p[1] <= (bottom - y) / 3 and p[2] - x > .02]
        if len({round(p[2], 2) for p in bars}) >= 2 and max(p[1] for p in bars) > min(p[3] for p in bars):
            yield _candidate("chart", (x - .06, y - .01, max(p[2] for p in bars) + .04, bottom + .02))


def _pdf_locations(original, row):
    import pypdfium2 as pdfium
    from .pdf_tables import PDF_RENDER_LOCK

    number, native = row.locator.number, row.native or {}
    with PDF_RENDER_LOCK, pdfium.PdfDocument(original) as doc:
        page = doc[number - 1]
        try:
            frame = page.get_bbox()
            width, height = page.get_size()
            rotation = page.get_rotation()
            if min(width, height, frame[2]-frame[0], frame[3]-frame[1]) <= 0:
                return []
            found = []
            # Table bounds from the native extractor are already in top-down display points.
            for key in ("pdf_physical_tables", "pdf_tables", "pdf_unbound_tables"):
                for table in native.get(key, ())[:64]:
                    if table.get("bbox") and not rotation and frame[:2] == (0, 0):
                        x, y, r, b = table["bbox"]
                        found.append(_candidate("table", (x/width, y/height, r/width, b/height)))
            # Only inspect the top level. Nested form coordinates are relative to the form.
            kinds = {pdfium.raw.FPDF_PAGEOBJ_IMAGE, pdfium.raw.FPDF_PAGEOBJ_FORM, pdfium.raw.FPDF_PAGEOBJ_PATH}
            paths = []
            for obj in islice(page.get_objects(filter=kinds, max_depth=1), 12000):
                raw = _display_box(obj.get_bounds(), frame, rotation)
                x, y, r, b = raw
                if obj.type == pdfium.raw.FPDF_PAGEOBJ_PATH:
                    if len(paths) < 2048 and all(map(isfinite, raw)):
                        paths.append(raw)
                    if _area(raw) < .04:
                        continue
                # Full-width title/footer bands and page wrapper forms obscure local figures.
                if (r - x > .8 and (b <= .25 or y >= .8)) or (
                        obj.type == pdfium.raw.FPDF_PAGEOBJ_FORM and _area(raw) > .6):
                    continue
                if location := _candidate("visual", raw):
                    found.append(location)
                    if len(found) >= 256:
                        break
            lines = [p for p in paths if p[2] - p[0] >= .15 and p[3] - p[1] <= .006]
            found.extend(_ruled_regions(lines))
            found.extend(_plots(paths, lines))
            return [f for f in found if f]
        finally:
            page.close()


def indexed_locations(regions):
    locations = []
    for region in regions:
        if region.subtype == "page" or not (region.verified_boundary or region.full_page_highlight):
            continue
        place = _candidate(region.group, region.display_bbox or region.bbox, padding=False)
        if place:
            locations.append(place)
    return locations


def locate(original, row, index=None, *, table=False, question=""):
    """Prefer existing layout metadata. Only inspect the few pages chosen by authorized search."""
    kind, number = row.locator.kind, row.locator.number
    if kind == "section":
        native = row.native or {}
        return [Location(group, index=i) for group, key in (("chart", "office_chart_sources"),
                                                           ("image", "office_image_parts"))
                for i, _ in enumerate(native.get(key) or (), 1)][:3]
    if kind == "page":
        page = index.pages(row.version).get(number) if index else None
        items = indexed_locations(page.regions if page else ()) or _pdf_locations(original, row)
    elif kind == "slide":
        from .office_render import slide_picture
        boxes = []
        if not slide_picture(original, number, side=640, locations=boxes):
            return []
        items = [loc for group, box in boxes if (loc := _candidate(group, box, padding=False))]
    else:
        return []

    plots = [p for p in items if p.group == "chart"] if kind == "page" and not table else []

    def rank(item):
        # Prefer a region containing real axes to a larger box that may only hold text.
        plot = any(_same_region(item.bbox, p.bbox) for p in plots)
        return (item.group == "table") != table, not plot, -_area(item.bbox)

    distinct = []
    for place in sorted(items, key=rank):
        if not any(_same_region(place.bbox, other.bbox) for other in distinct):
            distinct.append(place)
        if len(distinct) >= 12:
            break
    # Reading order is only a presentation preference. Never discard an alternative based on it.
    right = bool(re.search(r"오른쪽|우측|\bright\b", question, re.I))
    lower = bool(re.search(r"아래|하단|\b(?:bottom|lower)\b", question, re.I))
    pool = distinct if right or lower else distinct[:3]
    return sorted(pool, key=lambda p: ((p.group == "table") != table,
                                        -p.bbox[0] if right else 0,
                                        -p.bbox[1] if lower else round(p.bbox[1], 2), p.bbox[0]))[:3]
