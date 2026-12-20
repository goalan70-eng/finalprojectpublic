"""Separate numeric bodies from typographic annotation markers on a PDF page.

The reading uses only the glyph geometry exposed by pdfminer.six through
pdfplumber: font size, baseline from the text matrix, bounding boxes and
horizontal distance. A glyph group becomes a marker only when it is both
materially smaller and raised (or lowered) relative to the body it follows.
Anything else that could change a number is reported as a hazard so callers
retain the raw observation and withhold numeric use.
"""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import re

# Ratios are relative to the body glyph size. They are typographic constants,
# not values tuned to particular documents.
MARKER_SIZE_RATIO = .85     # an annotation is at most 85% of the body size
RAISE_RATIO = .18           # its baseline moves at least 18% of the body size
DISPLACED_RATIO = .35       # a full-size glyph moved this far is not on the line
SAME_BASELINE = .10         # glyphs of one run share a baseline within 10%
JOIN_GAP_RATIO = .35        # a word space; wider gaps separate tokens
MAX_MARKER_GAP_RATIO = 1.5  # a trailing marker may sit up to 1.5 em away
NEARBY_RATIO = 4.0          # small raised glyphs this close still need review
_BAND = 24.0                # vertical index bucket in points (search optimisation only)

_ITEM = r"(?:\d{1,2}|[A-Za-z]|\*{1,3}|[†‡§¶#])"
MARKER_TEXT = re.compile(rf"{_ITEM}(?:\s*[,，]\s*{_ITEM})*")
_EXPONENT_BASE = re.compile(r"(?:\d(?:[.,]\d+)?\s*[×xX·⋅*]\s*)10$")
_EXPONENT = re.compile(r"[+\-−]?\d{1,3}")
_POWER_BASE = re.compile(r"\(?[+\-−]?10\)?")
_SUPERSCRIPT = str.maketrans("0123456789+-−", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁻")
_DIGIT = re.compile(r"\d")
# A raised estimate/forecast suffix printed after a year header ("2026e)",
# "2027f)", "2026e)1)"). It stays body text so the year keeps its qualifier;
# it is never detached as a marker, which would read the forecast year as an
# actual year. A page that keys notes by "e)" or "f)" (a note line or
# definition that starts with the mark) keeps the hazard; the same mark raised
# after another header word ("H2e)") is a reference, not a key.
_YEAR = re.compile(r"(?:19|20)\d{2}")
_YEAR_SUFFIX = re.compile(r"[ef]\)(?:\d{1,2}\))?")
_SUFFIX_KEY = re.compile(r"(?:^|[^A-Za-z0-9])[ef]\)")

GLYPH_READING_REVISION = "pdf-glyph-reading/1"


@dataclass(frozen=True)
class Run:
    chars: tuple
    size: float
    base: float  # baseline in PDF user space; larger is higher on the page
    x0: float
    x1: float
    top: float
    bottom: float

    @property
    def text(self):
        return "".join(c["text"] for c in self.chars)

    @property
    def bbox(self):
        return (self.x0, self.top, self.x1, self.bottom)


@dataclass(frozen=True)
class Marker:
    text: str
    labels: tuple
    kind: str            # superscript, subscript
    position: str        # trailing or leading
    bbox: tuple
    owner_bbox: tuple    # the body run that carries the marker
    gap: float           # distance from the body in body-size units
    size_ratio: float
    rise_ratio: float

    def record(self):
        return dict(text=self.text, labels=list(self.labels), kind=self.kind, position=self.position,
                    bbox=list(self.bbox), owner_bbox=list(self.owner_bbox), gap=round(self.gap, 3),
                    size_ratio=round(self.size_ratio, 3), rise_ratio=round(self.rise_ratio, 3))


@dataclass(frozen=True)
class Hazard:
    reason: str
    bbox: tuple
    text: str
    anchor: tuple  # the body run whose value is affected


def _upright(char):
    matrix = char.get("matrix")
    return bool(char.get("upright")) and matrix is not None and abs(matrix[1]) < 1e-6 and abs(matrix[2]) < 1e-6


def _baseline(char):
    return char["matrix"][5]


def _union(boxes):
    boxes = list(boxes)
    return (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))


def _center(box):
    return (box[0] + box[2]) / 2, (box[1] + box[3]) / 2


def inside(box, point):
    return box[0] <= point[0] < box[2] and box[1] <= point[1] < box[3]


def _runs(chars):
    """Group glyphs that share an exact size, a baseline and word spacing."""
    groups = {}
    for char in chars:
        groups.setdefault(round(char["size"], 2), []).append(char)
    runs = []
    for size, members in groups.items():
        members.sort(key=_baseline)
        lines, current = [], [members[0]]
        for char in members[1:]:
            if abs(_baseline(char) - _baseline(current[-1])) <= SAME_BASELINE * size:
                current.append(char)
            else:
                lines.append(current)
                current = [char]
        lines.append(current)
        for line in lines:
            line.sort(key=lambda c: c["x0"])
            piece = [line[0]]
            for char in line[1:]:
                if char["x0"] - piece[-1]["x1"] <= JOIN_GAP_RATIO * size:
                    piece.append(char)
                else:
                    runs.append(piece)
                    piece = [char]
            runs.append(piece)
    return [Run(tuple(p), p[0]["size"], sum(map(_baseline, p)) / len(p), min(c["x0"] for c in p),
                max(c["x1"] for c in p), min(c["top"] for c in p), max(c["bottom"] for c in p)) for p in runs]


def _bands_near(bands, run):
    return {id(o): o for band in range(int(run.top // _BAND), int(run.bottom // _BAND) + 1)
            for o in bands.get(band, ())}.values()


def _overlap(a, b):
    return a.top < b.bottom and b.top < a.bottom


def _labels(text):
    return tuple(part.strip() for part in re.split(r"[,，]", text) if part.strip())


class Partition:
    """Page glyphs split into body text, markers, exponents and hazards."""

    def __init__(self, page):
        self.parent = page
        chars = [c for c in page.chars if not c["text"].isspace()]
        upright = [c for c in chars if _upright(c) and c.get("size", 0) > 0]
        runs = _runs(upright) if upright else []
        self.markers, self.hazards, self.exponents = [], [], []
        removed, replaced = set(), {}
        bands = {}
        for run in runs:
            for band in range(int(run.top // _BAND), int(run.bottom // _BAND) + 1):
                bands.setdefault(band, []).append(run)
        self._suffix_keyed = any(
            _SUFFIX_KEY.search(run.text) and not self._raised_suffix(run, self._left(run, _bands_near(bands, run)))
            for run in runs)
        for run in runs:
            nearby = _bands_near(bands, run)
            outcome = self._embedded(run, nearby)
            if outcome is None:
                left = self._left(run, nearby)
                right = self._right(run, nearby)
                outcome = self._classify(run, left, right)
            if outcome is None:
                continue
            kind, detail = outcome
            if kind == "marker":
                self.markers.append(detail)
                removed.update(id(c) for c in run.chars)
            elif kind == "exponent":
                self.exponents.append(detail)
                for char in run.chars:
                    replaced[id(char)] = dict(char, text=char["text"].translate(_SUPERSCRIPT))
            else:
                self.hazards.append(detail)
        body = []
        for char in page.chars:
            if id(char) in removed:
                continue
            body.append(replaced.get(id(char), char))
        self.removed = removed
        self.page = _GlyphPage(page, body)
        self._marker_chars = [c for c in page.chars if id(c) in removed]

    @staticmethod
    def _raised_suffix(run, body):
        """A small raised e)/f) group directly after a body run (a reference, not a key)."""
        if body is None or not _YEAR_SUFFIX.fullmatch(run.text):
            return False
        em = body.size
        return (run.size / em <= MARKER_SIZE_RATIO and (run.base - body.base) / em >= RAISE_RATIO
                and run.x0 - body.x1 <= JOIN_GAP_RATIO * em)

    @staticmethod
    def _left(run, runs):
        best = None
        # Kerning and font metrics can overlap a following small glyph slightly.
        slack = max(.5, .5 * run.size)
        for other in runs:
            if other is run or other.x1 > run.x0 + slack or not _overlap(run, other):
                continue
            if other.x0 >= run.x0:
                continue
            if best is None or other.x1 > best.x1:
                best = other
        return best

    @staticmethod
    def _right(run, runs):
        best = None
        slack = max(.5, .5 * run.size)
        for other in runs:
            if other is run or other.x0 < run.x1 - slack or other.x0 <= run.x0 or not _overlap(run, other):
                continue
            if best is None or other.x0 < best.x0:
                best = other
        return best

    @staticmethod
    def _embedded(run, runs):
        """A smaller glyph drawn within the span of a numeric body breaks the number."""
        for other in runs:
            if (other is run or not _overlap(run, other) or run.size > MARKER_SIZE_RATIO * other.size
                    or not (other.x0 < run.x0 and run.x1 < other.x1) or not _DIGIT.search(other.text)):
                continue
            inner = [c for c in other.chars if run.x0 - .5 * other.size < c["x0"] < run.x1 + .5 * other.size]
            if any(_DIGIT.search(c["text"]) for c in inner):
                return "hazard", Hazard("raised_glyph_inside_number" if run.base > other.base
                                        else "small_glyph_inside_number", _union([run.bbox, other.bbox]),
                                        other.text + run.text, other.bbox)
        return None

    def _classify(self, run, left, right):
        text = run.text
        compact = len(text) <= 7
        for body, position in ((left, "trailing"), (right, "leading")):
            if body is None or not compact:
                continue
            gap = (run.x0 - body.x1) if position == "trailing" else (body.x0 - run.x1)
            em = body.size
            ratio = run.size / em
            rise = (run.base - body.base) / em
            if gap > NEARBY_RATIO * em:
                continue
            if ratio <= MARKER_SIZE_RATIO and abs(rise) >= RAISE_RATIO:
                after = right if position == "trailing" else left
                continuing = (after is not None and after.size / em > MARKER_SIZE_RATIO
                              and abs(after.base - body.base) <= SAME_BASELINE * em
                              and abs((after.x0 - run.x1) if position == "trailing" else (run.x0 - after.x1))
                              <= JOIN_GAP_RATIO * em)
                box = _union([run.bbox, body.bbox] + ([after.bbox] if continuing else []))
                if continuing:
                    if position == "trailing" and (_DIGIT.search(body.text[-1:]) or _DIGIT.search(after.text[:1])):
                        return "hazard", Hazard("raised_glyph_inside_number", box, body.text + text + after.text, body.bbox)
                    continue
                if position == "trailing" and rise > 0 and _EXPONENT_BASE.search(body.text) and _EXPONENT.fullmatch(text):
                    return "exponent", Hazard("exponent", box, body.text + text, body.bbox)
                if position == "trailing" and rise > 0 and _POWER_BASE.fullmatch(body.text) and _EXPONENT.fullmatch(text):
                    # "10" with a raised digit may be a power or a note; nothing decides it.
                    return "hazard", Hazard("exponent_or_marker", box, body.text + text, body.bbox)
                if gap > MAX_MARKER_GAP_RATIO * em:
                    if position == "trailing" and _DIGIT.search(body.text):
                        return "hazard", Hazard("annotation_distance_unverified", box, body.text + " " + text, body.bbox)
                    continue
                if position == "leading" and left is not None and (run.x0 - left.x1) <= JOIN_GAP_RATIO * left.size:
                    continue  # already evaluated as a trailing glyph of the left body
                if not MARKER_TEXT.fullmatch(text):
                    if (position == "trailing" and not self._suffix_keyed and _YEAR.fullmatch(body.text)
                            and self._raised_suffix(run, body)
                            and (right is None or right.x0 - run.x1 > JOIN_GAP_RATIO * em)):
                        continue  # "2026e)" stays one header text; see _YEAR_SUFFIX
                    if _DIGIT.search(body.text):
                        return "hazard", Hazard("unrecognized_annotation", box, body.text + text, body.bbox)
                    continue
                if position == "trailing" and rise < 0 and _DIGIT.search(text) and _DIGIT.search(body.text[-1:]) \
                        and gap <= JOIN_GAP_RATIO * em:
                    return "hazard", Hazard("lowered_digit_after_number", box, body.text + text, body.bbox)
                return "marker", Marker(text, _labels(text), "superscript" if rise > 0 else "subscript", position,
                                        run.bbox, body.bbox, gap / em, ratio, rise)
            if position != "trailing" or gap > JOIN_GAP_RATIO * em:
                continue
            if not (_DIGIT.search(body.text[-1:]) and (_DIGIT.search(text[:1]) or MARKER_TEXT.fullmatch(text))):
                continue
            if ratio <= MARKER_SIZE_RATIO:
                return "hazard", Hazard("reduced_size_digit_on_baseline", _union([run.bbox, body.bbox]),
                                        body.text + text, body.bbox)
            if ratio < 1 / MARKER_SIZE_RATIO and abs(rise) >= DISPLACED_RATIO:
                return "hazard", Hazard("displaced_digit", _union([run.bbox, body.bbox]), body.text + text, body.bbox)
        return None

    # Queries used by table reconstruction.
    def markers_in(self, box):
        return [m for m in self.markers if inside(box, _center(m.owner_bbox))]

    def hazards_in(self, box):
        return [h for h in self.hazards if inside(box, _center(h.anchor))]

    def exponents_in(self, box):
        return [e for e in self.exponents if inside(box, _center(e.anchor))]

    def marker_chars_in(self, box):
        return [c for c in self._marker_chars if inside(box, ((c["x0"] + c["x1"]) / 2, (c["top"] + c["bottom"]) / 2))]

    def source_text(self, box):
        """The original glyph sequence, read as the page stored it."""
        from pdfplumber.utils import extract_text
        chars = [c for c in self.parent.chars if inside(box, ((c["x0"] + c["x1"]) / 2, (c["top"] + c["bottom"]) / 2))]
        return " ".join(extract_text(chars, x_tolerance=2, y_tolerance=3).split()) if chars else ""

    def reading(self, box, visible):
        """Separate representations for one cell. None when nothing was separated."""
        markers = self.markers_in(box)
        hazards = self.hazards_in(box)
        exponents = self.exponents_in(box)
        if not (markers or hazards or exponents):
            return None
        source = self.source_text(box)
        numeric = display_number(visible) if visible else None
        result = dict(revision=GLYPH_READING_REVISION, source_text=source, visible_text=visible,
                      markers=[m.record() for m in markers])
        if hazards:
            result.update(status="ambiguous", reason=hazards[0].reason, numeric_text=None,
                          hazards=[dict(reason=h.reason, bbox=list(h.bbox)) for h in hazards])
        elif exponents:
            result.update(status="display_only", reason="scientific_notation_display_only",
                          numeric_text=numeric["text"] if numeric else None)
        else:
            result.update(status="separated" if numeric else "annotated_text",
                          numeric_text=numeric["text"] if numeric else None)
            if not numeric:
                result["reason"] = "not_numeric"
        return result


class _GlyphPage:
    """A page view whose characters are the separated body glyphs."""

    def __new__(cls, parent, chars):
        from pdfplumber.page import FilteredPage

        class GlyphPage(FilteredPage):
            @property
            def objects(self):
                if not hasattr(self, "_objects"):
                    objects = dict(self.parent_page.objects)
                    objects["char"] = chars
                    self._objects = objects
                return self._objects

        return GlyphPage(parent, lambda obj: True)


_CURRENCY = "$€£¥₩"
_DISPLAY_NUMBER = re.compile(
    r"(?P<sign>[+\-−])?(?P<currency>[" + _CURRENCY + r"])?\s?"
    r"(?P<digits>\d{1,3}(?:,\d{3})+|\d+)(?P<fraction>\.\d+)?"
    r"(?:\s*(?P<unit>%p|%|pp|p\.p\.))?"
)


def display_number(text):
    """Read one visible number without inferring missing digits.

    Returns the plain decimal text, the visible unit suffix and the currency
    symbol, or None when the text is not exactly one supported number.
    """
    clean = " ".join((text or "").split())
    negative = False
    if clean.startswith("(") and clean.endswith(")"):
        clean, negative = clean[1:-1].strip(), True
    match = _DISPLAY_NUMBER.fullmatch(clean)
    if not match or (negative and match["sign"]):
        return None
    try:
        value = Decimal(match["digits"].replace(",", "") + (match["fraction"] or ""))
    except InvalidOperation:
        return None
    if abs(value) >= Decimal("1e15"):
        return None
    if negative or match["sign"] in ("-", "−"):
        value = -value
    return dict(text=str(value), unit=match["unit"], currency=match["currency"], parenthetical=negative)
