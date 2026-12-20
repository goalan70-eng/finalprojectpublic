"""PDF grid geometry, cell boundaries and shared ledger field definitions."""

from dataclasses import dataclass
import math
import re
from threading import Lock

from .docx_tables import CellFact, HEADER_KEYS, QUARTER, SCALES, STATUS, period_basis
from . import pdf_matrix
from . import pdf_projection_panels
from .measurements import parse_unit
from .reporting_periods import basis_name, fiscal_calendar_close, parse_period


PDF_TABLE_PARSER = "pdf-ledger-lines-v3"
_HISTORICAL_TABLE_PARSER = "pdf-ledger-lines-v2"
VERIFIED_PDF_PARSERS = pdf_matrix.MATRIX_PARSERS | {PDF_TABLE_PARSER, pdf_projection_panels.PARSER}
PDF_RENDER_LOCK = Lock()
_MAX_CHARS = 20000
_MAX_EDGES = 1500
_MAX_CELLS = 3000
_MAX_TABLES = 32
# Maximum error from rounding a page edge to one decimal place in PDF points.
_PAGE_EDGE_ROUNDING = .05
_HEADERS = HEADER_KEYS | {
    "row id": "row_label", "company": "entity", "entity": "entity", "region": "region",
    "calendar period": "calendar", "fiscal period": "fiscal", "period": "period",
    "metric": "metric", "status": "classification", "value": "value",
    "actual value": "actual_value", "forecast value": "forecast_value", "unit": "unit",
    "scope": "qualification", "scenario": "scenario",
}
_UNITS = {"vehicles": ("대", "1"), "vehicle": ("대", "1"), "vehicle count": ("대", "1"),
          "대수": ("대", "1"), "차량 대수": ("대", "1"), "thousand vehicles": ("대", "1000"),
          "thousands of vehicles": ("대", "1000"),
          "million vehicles": ("대", "1000000"), "million units": ("units", "1000000"),
          "units": ("units", "1"), "thousand units": ("units", "1000"),
          "usd": ("USD", "1"), "%": ("%", "1"), "%p": ("%p", "1"),
          "percentage points": ("%p", "1"),
          "tonnes": ("tonnes", "1"), "톤": ("톤", "1"), "대": ("대", "1"), "건": ("건", "1"),
          "천대": ("대", "1000"), "만대": ("대", "10000"), "yen": ("JPY", "1"), "jpy": ("JPY", "1"),
          "million yen": ("JPY", "1000000"), "100 million yen": ("JPY", "100000000"),
          "billion yen": ("JPY", "1000000000"), "billions of yen": ("JPY", "1000000000"),
          "thousand usd": ("USD", "1000"), "million usd": ("USD", "1000000"),
          "usd million": ("USD", "1000000"), "billion usd": ("USD", "1000000000"),
          "jpy billion": ("JPY", "1000000000"), "십억 엔": ("JPY", "1000000000"),
          "percent": ("%", "1"), "퍼센트": ("%", "1"), "퍼센트포인트": ("%p", "1"),
          "퍼센트 포인트": ("%p", "1"),
          "eur": ("EUR", "1"), "€m": ("EUR", "1000000"), "€bn": ("EUR", "1000000000"),
          "십억원": ("KRW", "1000000000"), "십억 원": ("KRW", "1000000000")}
_METRICS = {"vehicle sales": "판매량", "vehicle production": "생산량"}
_STATUS = STATUS | {"estimate":"estimate","preliminary":"preliminary"}
_REQUIRED = {"entity", "region", "metric"}
_ENGLISH_QUARTER = re.compile(r"(?:(calendar|fiscal) +)?((?:19|20)\d{2}) +Q([1-4])", re.I)
_SCOPE_LABELS = {"scope", "aggregation", "집계 기준", "집계 범위"}
_UNIT_LABELS = {"unit", "units", "단위"}
_DEFAULT_UNIT_LABELS = {"default unit", "unit default", "기본 단위"}
_SOURCE_LABELS = {"source", "sources", "출처"}
_CONTEXT_LABELS = {"entity", "region", "metric", "basis", "status", "year", "scenario", "caption", "number locale",
                   "fiscal year end", "period"}
_NOTE_LABELS = _SCOPE_LABELS | _UNIT_LABELS | _DEFAULT_UNIT_LABELS | _SOURCE_LABELS | {
    "note", "notes", "condition", "footnote", "주석", "조건", "각주",
} | (_CONTEXT_LABELS - {"caption"})
_NOTE = re.compile(r"^(" + "|".join(sorted(_NOTE_LABELS)) + r")\s*:\s*(.+)$", re.I)
_MARKED_NOTE = re.compile(r"^(\*{1,3}|[†‡])\s+(.+)$")
_MARKED_VALUE = re.compile(r"^(.+?)\s*(\*{1,3}|[†‡])$")
_MARKER_LABEL = "footnote marker "
_MARKED_SCOPE = re.compile(r"(?:includes|excludes) (?:retail registrations|wholesale deliveries|fleet deliveries)\.?", re.I)
_ANNOTATED = re.compile(r"^(.+?)\s*\(([^()]+)\)$")
_CAPTION = re.compile(r"^(?:table\s+(?:[a-z]?\d+[a-z]?|[ivxlcdm]+)\b|표\s*\d+\b)", re.I)
_TABLE_TAG = re.compile(r"\btable\s+([a-z]?\d+[a-z]?|[ivxlcdm]+)\b", re.I)
_NUMBERED_CAPTION = re.compile(r"^table\s+([a-z]?\d+[a-z]?|[ivxlcdm]+)\s*[.:–—]\s*\S", re.I)
_SCOPED_UNIT = re.compile(r"^(?:reporting\s+)?unit\s+for\s+(?:all rows|this table|table\s+\w+)\s*:\s*(.+)$", re.I)
_UNIT_SENTENCE = re.compile(r"^all values in this table (?:are in|use) (.+)$", re.I)
_COVERAGE = re.compile(r"^table\s+\w+\s+(?:coverage|scope|aggregation)\s*:\s*(.+)$", re.I)
_NUMBERED_SCOPE = re.compile(
    r"^table\s+\w+\s*:\s*((?:retail|wholesale|fleet)\."
    r"\s+(?:includes|excludes)\s+(?:retail|wholesale|fleet)\s+(?:registrations|deliveries|consignments)\.?)$",
    re.I,
)
_PERIOD_BASIS = re.compile(r"^period basis\s*:\s*(calendar|fiscal)(?: year)?$", re.I)
_BLOCK_FIELDS = {"entity", "region", "basis", "fiscal year end"} | _UNIT_LABELS | _DEFAULT_UNIT_LABELS
_SCOPE_SENTENCE = re.compile(r"^(?:retail|wholesale|fleet)\b.+?\bonly\b.*$", re.I)
_VALUE_ROLES = {"value", "actual_value", "forecast_value"}
_REGIONAL_ROWS = "lines/regional-row-bands"
_REGIONAL_NOTE = re.compile(r"^(?:\*\s*)?주[):]\s*(.+?)\s+지역\s+통계에는\s+\S.+$")
_ANNOTATED_YEAR = re.compile(r"((?:19|20)\d{2})(?:[ef]\))?(?:(\d{1,2})\))?", re.I)
_REVISION_NOTE = re.compile(r"(?:주\s*:\s*(?:(\d{1,2})\)\s*)?\(\s*\)(?:내는|는)\s+.+\s+전망\s+대비\s+변화"
                            r"|note\s*:\s*\(\s*\)\s+shows? change from (?:the )?previous forecast)[.]?", re.I)
_REVISION_VALUE = re.compile(r"([+-]?\d+(?:\.\d+)?)\s*\(\s*(?:[+−-]\d+(?:\.\d+)?|[―—-])\s*\)")
_ROW_NOTE_MARKER = re.compile(r"(?<!\d)(\d{1,2})\)$")
_ROW_NOTE = re.compile(r"^(\d{1,2})[.)]?\s*([^\d\s].+)$")
# A numbered or lettered note line. It binds only to a table carrying the same
# separated marker, never by proximity alone.
_KEYED_NOTE = re.compile(r"^(\d{1,2}|[a-z])[.)]\s+(\S.+)$")
_PAGE_FOOTNOTE = re.compile(r"^(\d{1,3}|[a-z]|\*{1,3}|[†‡§¶])[.)]?\s+(\S.+)$")


class PDFCellFact(CellFact):
    bbox: tuple[float, float, float, float]
    glyph_bbox: tuple[float, float, float, float]
    source_label: str
    source_period: str
    source_classification: str
    extraction_configuration: str
    support: dict
    notes: list[dict]


@dataclass(frozen=True)
class Grid:
    bbox: tuple
    cells: list
    rows: list
    configuration: str


def _clean(text):
    return " ".join((text or "").split())


def _header(header):
    header = _clean(header)
    if annotation := _ANNOTATED.fullmatch(header):
        label, display = annotation.groups()
        role = _HEADERS.get(label.casefold())
        if role in _VALUE_ROLES | {"unit"} and _unit(display):
            return role, display
    return _HEADERS.get(header.casefold()), None


def _roles(headers):
    known = [_header(header)[0] for header in headers]
    if None in known or len(known) != len(set(known)):
        return {}
    fields = dict(zip(known, range(len(known))))
    values = {"value", "classification"} <= fields.keys()
    separate = {"actual_value", "forecast_value"} <= fields.keys()
    if (not _REQUIRED <= fields.keys() or len(fields.keys() & {"calendar", "fiscal", "period"}) != 1
            or values == separate or (separate and "value" in fields)):
        return {}
    return fields


def potential_ledger(text):
    """Cheap screen before evaluating line intersections or opening the renderer."""
    text = text.casefold()
    return all(any(role == required and label in text for label, role in _HEADERS.items())
               for required in _REQUIRED)


def potential_matrix(text):
    """Bound the extra line search to pages with a visible year and table clues."""
    return bool(re.search(r"(?<!\d)(?:19|20)\d{2}(?!\d)", text) and
                re.search(r"\b(?:metric|unit|period|year|region|entity|sales|income|revenue)\b"
                          r"|단위|생산량|판매량|실적|손익계산서|\(\s*%,\s*%p\s*\)",
                          text, re.I))


def potential_physical(text):
    return bool(re.search(r"\d", text) and text.count("\n") >= 1)


def _inside(box, x, y):
    return box[0] <= x < box[2] and box[1] <= y < box[3]


def _contains(outer, inner):
    return outer[0] <= inner[0] < inner[2] <= outer[2] and outer[1] <= inner[1] < inner[3] <= outer[3]


def _chars_in(chars, box):
    return [c for c in chars if _inside(box, (c["x0"]+c["x1"])/2, (c["top"]+c["bottom"])/2)]


def _native_text(chars):
    from pdfplumber.utils import extract_text
    return extract_text(chars, x_tolerance=2, y_tolerance=3) if chars else ""


def _group_text(chars):
    return _clean(_native_text(chars))


def _uniform_grid(cells):
    if not cells or not cells[0] or len(cells)<2 or sum(map(len,cells))>_MAX_CELLS:
        return False
    width=len(cells[0])
    if any(len(line)!=width or any(not cell for cell in line) for line in cells):
        return False
    for line in cells:
        top,bottom = line[0][1],line[0][3]
        if any((cell[0],cell[2])!=(ref[0],ref[2]) or (cell[1],cell[3])!=(top,bottom)
               or cell[0]>=cell[2] or top>=bottom for cell,ref in zip(line,cells[0],strict=True)):
            return False
        if any(left[2]!=right[0] for left,right in zip(line,line[1:])):
            return False
    return all(upper[0][3]==lower[0][1] for upper,lower in zip(cells,cells[1:]))


def _bounded_table(page, table):
    """Clip quantized edge coordinates only, preserving all internal boundaries."""
    from pdfplumber.table import Table

    x0, top, x1, bottom = page.bbox
    cells = []
    original = [box for row in table.rows for box in row.cells if box]
    for box in original:
        left, upper, right, lower = box
        bounded = (max(x0, left), max(top, upper), min(x1, right), min(bottom, lower))
        if (not all(math.isfinite(value) for value in box)
                or any(abs(a-b) > _PAGE_EDGE_ROUNDING for a, b in zip(bounded, box, strict=True))
                or not (bounded[0] < bounded[2] and bounded[1] < bounded[3])):
            return None
        cells.append(bounded)
    return table if cells == original else Table(page, cells)


def _fiscal_end(notes, header=None):
    raw = [item["text"] for item in notes if item["label"] == "fiscal year end"]
    if header and header.casefold().startswith("fiscal year ended "):
        raw.append(header)
    matches = {fiscal_calendar_close(value) for value in raw}
    return next(iter(matches)) if len(matches) == 1 else None


def _sectioned_fiscal_grid(table, cells, rows, axis):
    """Keep irregular section bands out of the numerical grid, with indices intact."""
    header = cells[0]
    if not (axis and axis.basis=="fiscal" and axis.headers==1
            and axis.roles=={"metric":0} and all(header)):
        return None
    left, last, right, _ = table.bbox
    for row_index,(boxes,row) in enumerate(zip(cells,rows,strict=True)):
        present = [box for box in boxes if box]
        if not present or (row_index and not row[0]):
            return None
        top,bottom = present[0][1],present[0][3]
        if top!=last or bottom<=top or any((box[1],box[3])!=(top,bottom) for box in present):
            return None
        if any(row[1:]) and (len(boxes)!=len(header) or any(
                not box or (box[0],box[2])!=(expected[0],expected[2])
                for box,expected in zip(boxes,header,strict=True))):
            return None
        if present[0][0]!=left or present[-1][2]!=right:
            return None
        last = bottom
    return (Grid(table.bbox,cells,rows,pdf_matrix.SECTIONED_FISCAL_GRID),axis)


def _recover_single_column(page, grid):
    bands = [line[0] for line in grid.cells]
    if len(bands) < 2 or any(len(line) != 1 for line in grid.cells) or not all(bands):
        return None
    words = page.crop(bands[0]).extract_words(x_tolerance=2,y_tolerance=2)
    if not words or max(w["top"] for w in words)-min(w["top"] for w in words)>3:
        return None
    groups = []
    for word in sorted(words,key=lambda w:w["x0"]):
        if groups and word["x0"]-groups[-1][-1]["x1"]<=8:
            groups[-1].append(word)
        else:
            groups.append([word])
    headers = [" ".join(w["text"] for w in group) for group in groups]
    fields = _roles(headers)
    if not fields:
        return None
    xs = [grid.bbox[0]]
    for i in range(1,len(groups)):
        start, stop = groups[i][0]["x0"], groups[i-1][-1]["x1"]
        xs.append((start+stop)/2 if fields.get("value")==i else start-3)
    xs.append(grid.bbox[2])
    if not all(a<b for a,b in zip(xs,xs[1:])):
        return None
    cells = [[(a,band[1],b,band[3]) for a,b in zip(xs,xs[1:])] for band in bands]
    rows = [[_group_text(_chars_in(page.chars,c)) for c in row] for row in cells]
    return Grid(grid.bbox,cells,rows,"lines/single-column-header-bands") if rows[0]==headers else None


class _VisiblePage:
    def __init__(self, page, rendered, partition=None):
        from pypdfium2 import raw
        self.chars = page.chars
        self.partition = partition
        self.bounds = (0,0,page.width,page.height)
        self.scale = min(2,1600/max(page.width,page.height))
        self.hidden = []
        self.verified = {}
        for obj in rendered.get_objects(filter=[raw.FPDF_PAGEOBJ_TEXT]):
            if raw.FPDFTextObj_GetTextRenderMode(obj) in (3,7):
                left,bottom,right,top = obj.get_bounds()
                self.hidden.append((left,page.height-top,right,page.height-bottom))
        bitmap = rendered.render(scale=self.scale)
        try:
            self.raster = bitmap.to_pil().convert("L")
        finally:
            bitmap.close()

    def verify(self, box, expected):
        if not box or not expected or not _contains(self.bounds,box):
            return None
        key = (tuple(box), _clean(expected))
        if key not in self.verified:
            self.verified[key] = self._verify(*key)
        return self.verified[key]

    def _verify(self, box, expected):
        glyphs = []
        chars = _chars_in(self.chars,box)
        annotations = []
        if self.partition is not None:
            # A value whose digits cannot be separated from an annotation is never verified.
            if self.partition.hazards_in(box):
                return None
            annotations = self.partition.marker_chars_in(box)
        for ch in [*chars, *annotations]:
            if ch["text"].isspace():
                continue
            x,y,r,b = position = (ch["x0"],ch["top"],ch["x1"],ch["bottom"])
            relaxed_cell = (box[0]-.5,box[1]-.5,box[2]+.5,box[3]+.5)
            if (not ch["upright"] or not _contains(self.bounds,position) or not _contains(relaxed_cell,position)
                    or any(_inside(hidden,(x+r)/2,(y+b)/2) for hidden in self.hidden)):
                return None
            left,top,right,bottom = (round(p*self.scale) for p in position)
            if left>=right or top>=bottom:
                return None
            low,high = self.raster.crop((left,top,right,bottom)).getextrema()
            if high-low<26:
                return None
            if ch in chars:
                glyphs.append((x,y,r,b))
        if not glyphs or _group_text(chars)!=expected:
            return None
        return (min(g[0] for g in glyphs),min(g[1] for g in glyphs),
                max(g[2] for g in glyphs),max(g[3] for g in glyphs))

    def with_markers(self, chars):
        """Verify against the original glyphs, markers included, on the same raster."""
        view = object.__new__(_VisiblePage)
        view.__dict__.update(self.__dict__, chars=chars, partition=None, verified={})
        return view


def _quarter(text, field, supplied_basis):
    explicit = None
    if match := QUARTER.fullmatch(text):
        year, number = match["year"], match["quarter"]
        stated = {period_basis(v) for v in (match["leading"],match["trailing"]) if v}
        if len(stated)>1:
            return None
        explicit = next(iter(stated),None)
    elif match := _ENGLISH_QUARTER.fullmatch(text):
        prefix, year, number = match.groups()
        explicit = prefix.casefold()+"_quarter" if prefix else None
    else:
        generic = parse_period(text)
        if generic is None or generic.quarter is None:
            return None
        year, number, explicit = generic.year, generic.quarter, generic.kind
    implied = field+"_quarter" if field in ("calendar","fiscal") else None
    external = None
    if supplied_basis:
        basis = basis_name(supplied_basis)
        external = period_basis(supplied_basis) or (basis+"_quarter" if basis else None)
        if not external:
            return None
    bases = {b for b in (explicit,implied,external) if b}
    return (f"{year}-Q{number}",bases.pop()) if len(bases)==1 else None


def _unit(text):
    if item := _UNITS.get(text.casefold()):
        return item
    scale,_,base = text.partition(" ")
    item = _UNITS.get(base.casefold())
    if item and scale in SCALES and item[1] == "1":
        return item[0], SCALES[scale]
    normalized = parse_unit(text)
    return (normalized.unit, str(normalized.scale)) if normalized else None


def _column_unit(header, box):
    _, unit = _header(header)
    return [{"label": "unit", "text": unit, "bbox": box, "placement": "header",
             "raw": header}] if unit else []
