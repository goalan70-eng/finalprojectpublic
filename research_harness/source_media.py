"""Local source rendering and version-keyed measurements used by either harness."""

from hashlib import sha256
from importlib.metadata import version as installed_version
from io import BytesIO
from threading import Lock

from . import workspace_memory
from .office_render import OFFICE_RENDER_VERSION, slide_count, slide_sketch
from .page_detail import LIGHT_LETTERS, fine_detail, page_letters
from .pdf_tables import PDF_RENDER_LOCK
from .storage import Catalog


PICTURE_SIDE = 1500  # pixels on the longer side of a page picture, the size used in the trial that measured it
HYBRID_PICTURE_SIDE = 1100  # crisp side-by-side PNG resolution when extracted text is also sent (46% fewer pixels)


THUMBNAIL_SIDE = 360  # pixels on the longer side of the page thumbnail shown next to an AI reading quote
SKETCH_SIDE = 400     # pixels of the page sketch that tells a picture page from a cover (fine_detail)
# Derived from a stored original alone, so kept by its digest: the fine detail of a page sketch ((version, page) ->
# float or None) and a PDF's page count (version -> int). Kept in the catalog (`page_measures`, drawn at registration
# or when first needed) and in memory. Used only for documents on a request's shelf.
PICTURE_VERDICTS: dict = {}
PAGE_COUNTS: dict = {}
MEASURE_LOCK = Lock()
MAX_KEPT = 100_000
SKETCH_METHOD = f"sketch-fine-detail-v2/side-{SKETCH_SIDE}/rgb-text-painted/pdfium-{installed_version('pypdfium2')}"
PAGE_COUNT_METHOD = f"page-count-v1/pdfium-{installed_version('pypdfium2')}"   # kept as page number 0
PPTX_SKETCH_METHOD = f"pptx-sketch-v1/side-{SKETCH_SIDE}/{OFFICE_RENDER_VERSION}"
PPTX_COUNT_METHOD = f"pptx-count-v1/{OFFICE_RENDER_VERSION}"
DOCX_SKETCH_METHOD = f"docx-sketch-v1/side-{SKETCH_SIDE}/{OFFICE_RENDER_VERSION}"


class KeptMeasures:
    """`reading.Shelf.verdicts` backed by the catalog: (version, page) -> fine detail of the page sketch. A version's
    kept values are loaded when one of its pages is first asked for; a new value is kept in memory and the catalog."""

    def __init__(self, catalog: Catalog, memory: dict, method_for=None):
        self.catalog, self.memory = catalog, memory
        self.method_for = method_for or (lambda _version: SKETCH_METHOD)

    def _load(self, version: str) -> None:
        marker = (version, 0)
        with MEASURE_LOCK:
            if marker in self.memory:
                return
        rows = self.catalog.measures(version, self.method_for(version))
        with MEASURE_LOCK:
            if marker not in self.memory:
                if len(self.memory) >= MAX_KEPT:
                    self.memory.clear()
                self.memory[marker] = True
                self.memory.update(((version, number), value) for number, value in rows.items())

    def get(self, key, default=None):
        with MEASURE_LOCK:
            if key in self.memory:
                return self.memory[key]
        self._load(key[0])
        with MEASURE_LOCK:
            return self.memory.get(key, default)

    def __contains__(self, key) -> bool:
        with MEASURE_LOCK:
            if key in self.memory:
                return True
        self._load(key[0])
        with MEASURE_LOCK:
            return key in self.memory

    def __getitem__(self, key):
        with MEASURE_LOCK:
            return self.memory[key]

    def __setitem__(self, key, value) -> None:
        with MEASURE_LOCK:
            if len(self.memory) >= MAX_KEPT:
                self.memory.clear()
            self.memory[key] = value
        self.catalog.keep_measures(key[0], self.method_for(key[0]), {key[1]: value})


def viewer_extent(catalog: Catalog, document_id, kind, version, original) -> int | None:
    """Physical positions a reader can currently open, independent of searchable text."""
    if kind == "page":
        progress = catalog.pdf_progress(document_id)
        if progress is not None:
            return progress["processed_pages"]
        return kept_page_count(catalog, version, original)
    if kind == "slide":
        return kept_slide_count(catalog, version, original)
    return None


def kept_page_count(catalog: Catalog, version: str, original) -> int | None:
    """A stored PDF's page count from memory, the catalog, or drawn from `original()` (None: not readable now)."""
    counts = workspace_memory.store("page_counts", PAGE_COUNTS, dict)
    with MEASURE_LOCK:
        if version in counts:
            return counts[version]
    count = catalog.measures(version, PAGE_COUNT_METHOD).get(0)
    if count is None:
        data = original()
        if data is None or (count := page_count(data)) is None:
            return None
        catalog.keep_measures(version, PAGE_COUNT_METHOD, {0: count})
    return _kept(counts, version, lambda: int(count))


def measure_pictures(catalog: Catalog, version: str, original: bytes, events) -> dict:
    """Draw and keep, for one stored PDF, its page count and the sketch detail of every page the picture rule may ask
    about: pages with fewer than `LIGHT_LETTERS` stored letters and pages that kept no text (about 50 ms a
    page). Runs at registration and from `measure_stored_pictures`; a query draws only what is still missing."""
    with events.stage("picture_measures") as meta:
        count = page_count(original)
        stored = {row["number"]: row["text"] for row in catalog.db.execute(
            "SELECT e.number,e.text FROM evidence e JOIN documents d USING(document_id) "
            "WHERE d.version=? AND e.kind='page'", (version,))}
        kept = catalog.measures(version, SKETCH_METHOD)
        pages = [number for number in range(1, (count or 0) + 1) if number not in kept
                 and page_letters(stored.get(number, "")) < LIGHT_LETTERS]
        values = {}
        for number in pages:
            sketch = page_sketch(original, number)
            values[number] = None if sketch is None else fine_detail(sketch)
        # 2026-12-08: `kept` is False when the catalog was busy and nothing was stored (the values are drawn again at
        # question time); `measure_stored_pictures` then lists the version as failed instead of measured.
        kept = (count is not None and catalog.keep_measures(version, SKETCH_METHOD, values)
                and catalog.keep_measures(version, PAGE_COUNT_METHOD, {0: count}))
        meta.update(version=version, pages=count, measured=len(values), kept=kept)
    return {"pages": count, "measured": len(values), "kept": kept}


def kept_slide_count(catalog: Catalog, version: str, original) -> int | None:
    """A stored PPTX's slide count from memory, the catalog, or counted from `original()`."""
    counts = workspace_memory.store("page_counts", PAGE_COUNTS, dict)
    with MEASURE_LOCK:
        if version in counts:
            return counts[version]
    count = catalog.measures(version, PPTX_COUNT_METHOD).get(0)
    if count is None:
        data = original()
        if data is None or (count := slide_count(data)) is None:
            return None
        catalog.keep_measures(version, PPTX_COUNT_METHOD, {0: count})
    return _kept(counts, version, lambda: int(count))


def measure_pptx_pictures(catalog: Catalog, version: str, original: bytes, events) -> dict:
    """Measure low-text slides of a stored PPTX package so picture slides are indexed ahead of queries."""
    with events.stage("picture_measures") as meta:
        count = slide_count(original)
        stored = {row["number"]: row["text"] for row in catalog.db.execute(
            "SELECT e.number,e.text FROM evidence e JOIN documents d USING(document_id) "
            "WHERE d.version=? AND e.kind='slide'", (version,))}
        kept = catalog.measures(version, PPTX_SKETCH_METHOD)
        slides = [number for number in range(1, (count or 0) + 1) if number not in kept
                  and page_letters(stored.get(number, "")) < LIGHT_LETTERS]
        values = {}
        for number in slides:
            sketch = slide_sketch(original, number, SKETCH_SIDE)
            values[number] = None if sketch is None else fine_detail(sketch)
        kept = (count is not None and catalog.keep_measures(version, PPTX_SKETCH_METHOD, values)
                and catalog.keep_measures(version, PPTX_COUNT_METHOD, {0: count}))
        meta.update(version=version, pages=count, measured=len(values), kept=kept)
    return {"pages": count, "measured": len(values), "kept": kept}


def measure_stored_pictures(catalog: Catalog, events) -> dict:
    """Backfill `page_measures` for stored PDFs and PPTX decks registered before it existed (CLI `measure-pictures`)."""
    report = {"checked": 0, "measured": 0, "failed": []}
    versions = [row["version"] for row in catalog.db.execute(
        "SELECT DISTINCT version FROM documents WHERE format='pdf' ORDER BY version")]
    for version in versions:
        count_map = catalog.measures(version, PAGE_COUNT_METHOD)
        if count_map:
            stored = {r["number"]: r["text"] for r in catalog.db.execute(
                "SELECT e.number,e.text FROM evidence e JOIN documents d USING(document_id) "
                "WHERE d.version=? AND e.kind='page'", (version,))}
            kept = catalog.measures(version, SKETCH_METHOD)
            if all(number in kept or page_letters(stored.get(number, "")) >= LIGHT_LETTERS
                   for number in range(1, int(count_map[0]) + 1)):
                continue
        report["checked"] += 1
        row = catalog.db.execute("SELECT original FROM documents WHERE version=? LIMIT 1", (version,)).fetchone()
        if row is None or sha256(row["original"]).hexdigest() != version:
            report["failed"].append(version)
            continue
        if not measure_pictures(catalog, version, row["original"], events)["kept"]:
            report["failed"].append(version)
        else:
            report["measured"] += 1
    pptx_versions = [row["version"] for row in catalog.db.execute(
        "SELECT DISTINCT version FROM documents WHERE format='pptx' ORDER BY version")]
    for version in pptx_versions:
        count_map = catalog.measures(version, PPTX_COUNT_METHOD)
        if count_map:
            stored = {r["number"]: r["text"] for r in catalog.db.execute(
                "SELECT e.number,e.text FROM evidence e JOIN documents d USING(document_id) "
                "WHERE d.version=? AND e.kind='slide'", (version,))}
            kept = catalog.measures(version, PPTX_SKETCH_METHOD)
            if all(number in kept or page_letters(stored.get(number, "")) >= LIGHT_LETTERS
                   for number in range(1, int(count_map[0]) + 1)):
                continue
        report["checked"] += 1
        row = catalog.db.execute("SELECT original FROM documents WHERE version=? LIMIT 1", (version,)).fetchone()
        if row is None or sha256(row["original"]).hexdigest() != version:
            report["failed"].append(version)
            continue
        if not measure_pptx_pictures(catalog, version, row["original"], events)["kept"]:
            report["failed"].append(version)
        else:
            report["measured"] += 1
    return report


def page_picture(original: bytes, number: int, side: int = PICTURE_SIDE) -> bytes | None:
    """PNG of one page of a stored PDF (`side` pixels on the longer side), or None when the original cannot be drawn."""
    try:
        import pypdfium2
        with PDF_RENDER_LOCK, pypdfium2.PdfDocument(original) as pdf:
            page = pdf[number - 1]
            bitmap = page.render(scale=side / max(page.get_size()))
            try:
                data = BytesIO()
                bitmap.to_pil().save(data, format="PNG")
            finally:
                bitmap.close()
                page.close()
        return data.getvalue()
    except Exception:  # an original that cannot be drawn: the stored text is all there is
        return None


def page_sketch(original: bytes, number: int, side: int = SKETCH_SIDE) -> bytes | None:
    """RGB PNG of one page with the boxes of its own text painted white: what is left is drawn content (pictures of
    tables and charts, rules, logos). None when the original cannot be drawn."""
    try:
        import pypdfium2
        from PIL import ImageDraw
        with PDF_RENDER_LOCK, pypdfium2.PdfDocument(original) as pdf:
            page = pdf[number - 1]
            width, height = page.get_size()
            scale = side / max(width, height)
            bitmap = page.render(scale=scale)
            text = page.get_textpage()
            try:
                image = bitmap.to_pil().convert("RGB")
                draw = ImageDraw.Draw(image)
                for index in range(text.count_rects()):
                    left, bottom, right, top = text.get_rect(index)
                    draw.rectangle((left * scale - 1, (height - top) * scale - 1,
                                    right * scale + 1, (height - bottom) * scale + 1), fill=(255, 255, 255))
            finally:
                text.close()
                bitmap.close()
                page.close()
        data = BytesIO()
        image.save(data, format="PNG")
        return data.getvalue()
    except Exception:  # an original that cannot be drawn: the page is not marked
        return None


def page_count(original: bytes) -> int | None:
    try:
        import pypdfium2
        with PDF_RENDER_LOCK, pypdfium2.PdfDocument(original) as pdf:
            return len(pdf)
    except Exception:
        return None


def _kept(store: dict, key, make):
    with MEASURE_LOCK:
        if key not in store:
            if len(store) >= MAX_KEPT:
                store.clear()
            store[key] = make()
        return store[key]
