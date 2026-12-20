"""Column reading order of a PDF page, derived from the stored original for quote candidates only.

Contract revision 7 (2026-12-06). The page text stored at registration, which search, values and
citations use, is never changed. When a page has text columns (side-by-side blocks of rows separated by
an empty vertical gutter), this reading lists each column's rows before the next column's, so that a
sentence or bullet that wraps inside one column is not interleaved with its neighbour. Rows whose gaps
look like columns that could not be separated are reported as uncertain, so that no quote is taken
from them: no quote is better than a quote mixing two columns.

A second reading (2026-12-09, `offset_rows`): columns whose rows are set at different heights (journal pages: the
right column's rows half a line below the left column's) have no row with words on both sides of the gutter.
This reading first takes rows that lie side by side, overlapping in height and a gutter apart, as one row. It is
used only to check a quote of an AI answer against the page (`reading.Shelf.columns`); quote candidates keep the
first reading, which this one would change on 3 in 10 pages of the registered slide reports.

The reading is keyed by the stored version (the original's SHA-256), page number and READER_ID, and is
built on demand from the original of an evidence row the caller has already authorized. Given the catalog
(`Readings(kept=...)`, 2026-12-09), a reading is also kept there (`storage.PAGE_READINGS`) and read back after a
restart instead of reading the original again.
"""

from collections import OrderedDict
from dataclasses import dataclass
from importlib.metadata import version
from io import BytesIO
import sqlite3
from threading import Lock

from . import workspace_memory
from typing import Callable

READER_ID = f"pdf-columns-v1/pdfplumber-{version('pdfplumber')}"
OFFSET_READER_ID = f"pdf-columns-offset-v1/pdfplumber-{version('pdfplumber')}"
# Same word and row tolerances as the base reading of the registration text layer (pdfplumber `extract_text`
# defaults). The spaces that registration adds to that reading (`extraction.respaced`) are not added here: quotes are
# compared with white space removed.
X_TOLERANCE = 3.0
Y_TOLERANCE = 3.0
# A gap between two words of one row at least this wide (and at least one word height) may be a gutter.
MIN_GUTTER = 10.0
# A gutter separates columns only if this many rows have text on both of its sides.
MIN_PAIRED_ROWS = 3
# A vertical break wider than this many heights of the taller row ends a column block (a full-width line below
# a block may stop short of the right column).
MAX_ROW_BREAK = 2.5
# Inside columns, rows this short are side labels or stray glyphs, not text of either column.
MAX_LABEL_CHARS = 2
# A word that short at either end of a row, set off by this many gutters, is a side label.
SIDE_LABEL_GAP = 2.0
# A word at most this share of a row's height, set within that row's height, is part of the row.
SMALL_PRINT = 0.8
CACHE_SIZE = 512


@dataclass(frozen=True)
class PageReading:
    lines: tuple[str, ...] | None        # column reading order; None when the page has no separable columns
    suspect: frozenset[str]              # compact text of rows with column-like gaps that were not separated
    reader: str = READER_ID


def compact(text: str) -> str:
    return "".join(text.split())


def _inside(word: dict, row: list[dict]) -> bool:
    """Small print set within a row's height (an inline abbreviation or note mark) belongs to that row."""
    top, bottom = min(w["top"] for w in row), max(w["bottom"] for w in row)
    small = word["bottom"] - word["top"] <= SMALL_PRINT * max(w["bottom"] - w["top"] for w in row)
    return small and word["top"] >= top - 1.0 and word["bottom"] <= bottom + 1.0


def _rows(words: list[dict]) -> list[list[dict]]:
    rows: list[list[dict]] = []
    for word in sorted(words, key=lambda w: (w["top"], w["x0"])):
        if rows and (abs(word["top"] - rows[-1][0]["top"]) <= Y_TOLERANCE or _inside(word, rows[-1])):
            rows[-1].append(word)
        else:
            rows.append([word])
    return [sorted(r, key=lambda w: w["x0"]) for r in rows]


def _side_by_side(rows: list[list[dict]], gutter: float) -> list[list[dict]]:
    """Rows joined with the row before them when the two overlap in height and lie a gutter apart sideways.

    Two lines of one column are never a gutter apart sideways, so only neighbours across a gutter are joined.
    """
    joined: list[list[dict]] = []
    for row in rows:
        if joined:
            before = joined[-1]
            overlap = min(w["top"] for w in row) < max(w["bottom"] for w in before) - 1.0
            apart = (min(w["x0"] for w in row) - max(w["x1"] for w in before) >= gutter
                     or min(w["x0"] for w in before) - max(w["x1"] for w in row) >= gutter)
            if overlap and apart:
                joined[-1] = sorted(before + row, key=lambda w: w["x0"])
                continue
        joined.append(row)
    return joined


def _text(words) -> str:
    return " ".join(w["text"] for w in words)


def _line(words: list[dict], gutter: float) -> str:
    """A derived line without side labels: a few glyphs at either end, set off by twice a gutter.

    Short words inside a row are kept however widely they are spaced (justified text).
    """
    words = list(words)
    side = SIDE_LABEL_GAP * gutter
    if len(words) > 1 and len(compact(words[0]["text"])) <= MAX_LABEL_CHARS and words[1]["x0"] - words[0]["x1"] >= side:
        words = words[1:]
    if len(words) > 1 and len(compact(words[-1]["text"])) <= MAX_LABEL_CHARS and words[-1]["x0"] - words[-2]["x1"] >= side:
        words = words[:-1]
    return _text(words)


def _gaps(words: list[dict], gutter: float) -> list[tuple[float, float]]:
    gaps, right = [], words[0]["x1"]
    for word in words[1:]:
        if word["x0"] - right >= gutter:
            gaps.append((right, word["x0"]))
        right = max(right, word["x1"])
    return gaps


def _crosses(words: list[dict], gap: tuple[float, float], width: float) -> tuple[float, float] | None:
    """The widest part of `gap` this row leaves free, or None when it is narrower than `width`."""
    free, cursor = [], gap[0]
    for word in sorted((w for w in words if w["x0"] < gap[1] and w["x1"] > gap[0]), key=lambda w: w["x0"]):
        if word["x0"] > cursor:
            free.append((cursor, word["x0"]))
        cursor = max(cursor, word["x1"])
    if cursor < gap[1]:
        free.append((cursor, gap[1]))
    best = max(free, key=lambda part: part[1] - part[0], default=None)
    return best if best is not None and best[1] - best[0] >= width else None


def _near(upper: list[dict], lower: list[dict]) -> bool:
    tall = max(w["bottom"] - w["top"] for w in upper + lower)
    return lower[0]["top"] - upper[0]["top"] <= MAX_ROW_BREAK * tall


def read_words(words: list[dict], *, offset_rows: bool = False) -> PageReading:
    """Separate columns of one page's words (pdfplumber word boxes: x0, x1, top, bottom, text).

    `offset_rows`: also columns whose rows are set at different heights (the second reading)."""
    reader = OFFSET_READER_ID if offset_rows else READER_ID
    words = [w for w in words if w["text"].strip()]
    if not words:
        return PageReading(None, frozenset(), reader)
    heights = sorted(w["bottom"] - w["top"] for w in words)
    gutter = max(MIN_GUTTER, heights[len(heights) // 2])
    rows = _side_by_side(_rows(words), gutter) if offset_rows else _rows(words)
    units: list[tuple[str, object]] = []     # ("row", words) or ("block", (rows, gutters))
    suspect: set[str] = set()

    def close(block_rows, gutters):
        kept = [g for g in gutters if sum(1 for r in block_rows
                                          if any(w["x1"] <= g[0] for w in r) and any(w["x0"] >= g[1] for w in r))
                >= MIN_PAIRED_ROWS]
        if kept:
            units.append(("block", (block_rows, sorted(kept))))
            return
        for r in block_rows:
            units.append(("row", r))
            if _gaps(r, gutter):
                # Both forms: the stored page text has the whole row, a derived line may lack side labels.
                suspect.update({compact(_text(r)), compact(_line(r, gutter))})

    block, gutters = [], []
    for r in rows:
        if block:
            narrowed = [_crosses(r, g, gutter) for g in gutters]
            if _near(block[-1], r) and all(n is not None for n in narrowed):
                block.append(r)
                gutters = narrowed
                continue
            close(block, gutters)
            block, gutters = [], []
        gaps = _gaps(r, gutter)
        if gaps:
            block, gutters = [r], gaps
            # Rows just above with text on one side only belong to the same columns.
            while units and units[-1][0] == "row" and _near(units[-1][1], block[0]):
                narrowed = [_crosses(units[-1][1], g, gutter) for g in gutters]
                if any(n is None for n in narrowed):
                    break
                block.insert(0, units.pop()[1])
                gutters = narrowed
        else:
            units.append(("row", r))
    if block:
        close(block, gutters)

    if not any(kind == "block" for kind, _ in units):
        return PageReading(None, frozenset(suspect), reader)
    lines: list[str] = []
    for kind, unit in units:
        if kind == "row":
            lines.append(_line(unit, gutter))
            continue
        block_rows, kept = unit
        # No word of a block row lies across a kept gutter, so each word is in exactly one column.
        lows = [float("-inf"), *(g[1] for g in kept)]
        highs = [*(g[0] for g in kept), float("inf")]
        for low, high in zip(lows, highs):
            pieces = [[w for w in r if w["x0"] >= low and w["x1"] <= high] for r in block_rows]
            pieces = [(piece, _line(piece, gutter)) for piece in pieces if piece]
            edges = [piece[0]["x0"] for piece, text in pieces if len(compact(text)) > MAX_LABEL_CHARS]
            for piece, text in pieces:
                # A few glyphs off the column's left edge are a side label; at the edge they are wrapped text.
                if len(compact(text)) > MAX_LABEL_CHARS or any(abs(piece[0]["x0"] - x) <= X_TOLERANCE for x in edges):
                    lines.append(text)
    return PageReading(tuple(lines), frozenset(suspect), reader)


def original_order(row, original):
    """PDF text in content-stream order for a final literal check, never a new model input."""
    from .capacity import pdf_text_batch
    from .contracts import Failure
    from .domain.adjudication import visible_page_text
    from .pdf_tables import PDF_RENDER_LOCK
    from .validation import check_original

    if not original:
        return ""
    number = row.locator.number
    try:
        check_original(original, row.version)
        with PDF_RENDER_LOCK:
            page, = pdf_text_batch(original, number, number)
        return visible_page_text(row.version, number, page.text)
    except (Failure, ImportError, ValueError, OSError, RuntimeError):
        return ""


def read_page(original: bytes, number: int, *, offset_rows: bool = False) -> PageReading | None:
    """The reading of page `number` (1-based) of a PDF original, or None when it cannot be read."""
    import pdfplumber

    try:
        with pdfplumber.open(BytesIO(original), pages=[number]) as document:
            page = document.pages[0]
            words = page.extract_words(x_tolerance=X_TOLERANCE, y_tolerance=Y_TOLERANCE)
    except Exception:
        # The reading is optional: without it quote candidates use the stored page text as before.
        return None
    return read_words(words, offset_rows=offset_rows)


_CACHE: "OrderedDict[tuple[str, int, str], PageReading | None]" = OrderedDict()
_CACHE_LOCK = Lock()


class Readings:
    """Readings of authorized PDF evidence rows; `load(document_id, version)` returns the stored original."""

    def __init__(self, load: Callable[[str, str], bytes | None], *, offset_rows: bool = False, kept=None):
        self.load, self.offset_rows, self.kept = load, offset_rows, kept
        self.originals: dict[tuple[str, str], bytes | None] = {}

    def _kept(self, key) -> tuple[bool, dict | None]:
        if self.kept is None:
            return False, None
        try:
            return self.kept.page_reading(*key)
        except sqlite3.Error:
            return False, None   # the catalog cannot be read here: the original is read as before

    def __call__(self, row) -> PageReading | None:
        if row.locator.kind != "page":
            return None
        key = (row.version, row.locator.number, OFFSET_READER_ID if self.offset_rows else READER_ID)
        cache = workspace_memory.store("pdf_readings", _CACHE, OrderedDict)
        with _CACHE_LOCK:
            if key in cache:
                cache.move_to_end(key)
                return cache[key]
        found, body = self._kept(key)
        if found:
            reading = None if body is None else PageReading(
                None if body["lines"] is None else tuple(body["lines"]), frozenset(body["suspect"]), key[2])
        else:
            identity = (row.document_id, row.version)
            if identity not in self.originals:
                self.originals[identity] = self.load(*identity)
            original = self.originals[identity]
            if not original or not original.startswith(b"%PDF"):
                return None
            reading = read_page(original, row.locator.number, offset_rows=self.offset_rows)
            if self.kept is not None:
                try:
                    self.kept.keep_page_reading(*key, None if reading is None else {
                        "lines": None if reading.lines is None else list(reading.lines),
                        "suspect": sorted(reading.suspect)})
                except sqlite3.Error:
                    pass   # kept in memory only; read again after a restart
        with _CACHE_LOCK:
            cache[key] = reading
            while len(cache) > CACHE_SIZE:
                cache.popitem(last=False)
        return reading
