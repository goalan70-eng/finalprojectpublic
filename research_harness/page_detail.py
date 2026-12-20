"""Low-text page detection shared by registration and authorized reading."""

import re


LIGHT_LETTERS = 400       # a PDF page with fewer stored letters than this (page number aside) may hold its content as a picture
FINE_TILE = 20            # tile size (pixels) used to separate drawn content from natural photos


def page_letters(text: str) -> int:
    """Letters of a page's stored text, spaces and a closing page number aside."""
    rows = [line.strip() for line in text.splitlines() if line.strip()]
    if rows and re.fullmatch(r"\d{1,4}", rows[-1]):
        rows = rows[:-1]
    return len(re.sub(r"\s", "", "".join(rows)))


def fine_detail(png: bytes) -> float:
    """Share of crisp graphic/table ink pixels on a page sketch, ignoring photographic/gradient tiles.

    In each 20x20 tile, fine edges (|gray - BoxBlur(1)| > 20) count only when the tile looks like
    drawn content (table rules, chart lines, small print) rather than a natural photo:
      - flat background share (diff <= 5) >= 0.45, OR two quantized gray levels cover >= 0.85; AND
      - few quantized 8x8x8 RGB colors (top-2 >= 0.65 and top-3 >= 0.82).
    Measured on retr236 catalog (2026-12-07): 19/19 cover/photo/divider/QR negatives <= 0.051,
    13/13 measurable round 16 & 18 dev slide positives >= 0.052.
    """
    from io import BytesIO
    from PIL import Image, ImageChops, ImageFilter
    image = Image.open(BytesIO(png))
    rgb = image.convert("RGB")
    gray = image.convert("L")
    width, height = gray.size
    if width <= 0 or height <= 0:
        return 0.0
    diff = ImageChops.difference(gray, gray.filter(ImageFilter.BoxBlur(1)))
    q_rgb = rgb.point(lambda value: value >> 5)
    q_gray = gray.point(lambda value: value >> 4)
    ink = 0
    for y0 in range(0, height, FINE_TILE):
        y1 = min(y0 + FINE_TILE, height)
        for x0 in range(0, width, FINE_TILE):
            x1 = min(x0 + FINE_TILE, width)
            box = (x0, y0, x1, y1)
            dh = diff.crop(box).histogram()
            edges = sum(dh[21:])
            if not edges:
                continue
            area = (x1 - x0) * (y1 - y0)
            if sum(dh[:6]) / area < 0.45:
                gh = q_gray.crop(box).histogram()
                gh.sort(reverse=True)
                if (gh[0] + gh[1]) / area < 0.85:
                    continue
            colors = q_rgb.crop(box).getcolors(maxcolors=512)
            if not colors:
                continue
            counts = sorted((count for count, _ in colors), reverse=True)
            if sum(counts[:2]) / area >= 0.65 and sum(counts[:3]) / area >= 0.82:
                ink += edges
    return ink / (width * height)
