"""One displayed-page raster with a PDFium-backed coordinate transform."""

from dataclasses import asdict, dataclass
import math

import pypdfium2

from research_harness.pdf_tables import PDF_RENDER_LOCK


def extent(points):
    xs, ys = zip(*points)
    return min(xs), min(ys), max(xs), max(ys)


def corners(box):
    x0, y0, x1, y1 = box
    return ((x0,y0), (x1,y0), (x0,y1), (x1,y1))


def clamp(box):
    if len(box) != 4 or not all(math.isfinite(v) for v in box):
        raise ValueError("Four finite bounds are required")
    x0, y0, x1, y1 = (max(0, min(1, v)) for v in box)
    if x0 >= x1 or y0 >= y1:
        raise ValueError("Region is empty")
    return x0, y0, x1, y1


@dataclass(frozen=True)
class Frame:
    width: int
    height: int
    rotation: int
    visible_pdf: tuple
    origin: tuple
    x_vector: tuple
    y_vector: tuple

    def point_to_pdf(self, x, y):
        ox, oy = self.origin
        ax, ay = self.x_vector
        bx, by = self.y_vector
        return ox + ax*x + bx*y, oy + ay*x + by*y

    def point_to_normalized(self, x, y):
        ox, oy = self.origin
        ax, ay = self.x_vector
        bx, by = self.y_vector
        det = ax*by - ay*bx
        u, v = x-ox, y-oy
        return (u*by - bx*v)/det, (ax*v - u*ay)/det

    def normalized_to_pdf(self, box):
        return extent(self.point_to_pdf(*point) for point in corners(box))

    def pdf_to_normalized(self, box):
        return extent(self.point_to_normalized(*point) for point in corners(box))

    def to_bitmap_box(self, box):
        return tuple(round(v*(self.width,self.height)[i%2])
                     for i,v in enumerate(self.pdf_to_normalized(box)))

    def serialize(self):
        return asdict(self)


def frame_from_render(page, bitmap):
    map_position = bitmap.get_posconv(page)
    origin = map_position.to_page(0, 0)
    right = map_position.to_page(bitmap.width, 0)
    bottom = map_position.to_page(0, bitmap.height)
    deltas = lambda target: tuple(a-b for a,b in zip(target,origin,strict=True))
    return Frame(bitmap.width, bitmap.height, page.get_rotation(), page.get_bbox(), origin,
                 deltas(right), deltas(bottom))


def text_rectangles(page, frame):
    textpage = page.get_textpage()
    try:
        found = []
        for index in range(textpage.count_rects()):
            left, bottom, right, top = textpage.get_rect(index)
            value = " ".join(textpage.get_text_bounded(left,bottom,right,top).split())
            if not value:
                continue
            try:
                box = clamp(frame.pdf_to_normalized((left,bottom,right,top)))
            except ValueError:
                continue
            found.append({"bbox":box, "text":value[:280]})
        return found
    finally:
        textpage.close()


def render_page(original, number, edge=1200, with_text=False):
    if type(number) is not int or number < 1 or edge < 32:
        raise ValueError("Invalid physical page or resolution")
    with PDF_RENDER_LOCK, pypdfium2.PdfDocument(original) as document:
        page = document[number-1]
        try:
            bitmap = page.render(scale=edge/max(page.get_size()))
            try:
                frame = frame_from_render(page, bitmap)
                image = bitmap.to_pil().convert("RGB")
                lines = text_rectangles(page, frame) if with_text else []
                return image, frame, lines
            finally:
                bitmap.close()
        finally:
            page.close()


def crop_normalized(image, box):
    x0,y0,x1,y1 = clamp(box)
    w,h = image.size
    return image.crop((math.floor(x0*w), math.floor(y0*h),
                       math.ceil(x1*w), math.ceil(y1*h)))
