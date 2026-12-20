"""Read XLSX and CSV bytes into sheet grids (no recalculation, blanks omitted)."""

import csv
import datetime
import io
import re
import zipfile
import zlib
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Context, Decimal
from xml.parsers import expat

import openpyxl
from openpyxl.cell.read_only import ReadOnlyCell
from openpyxl.drawing.spreadsheet_drawing import SpreadsheetDrawing
from openpyxl.packaging.manifest import Manifest
from openpyxl.packaging.relationship import get_dependents, get_rels_path
from openpyxl.reader.excel import _find_workbook_part
from openpyxl.reader.workbook import WorkbookParser
from openpyxl.utils.exceptions import InvalidFileException
from openpyxl.worksheet.cell_range import CellRange
from openpyxl.worksheet._reader import WorkSheetParser
from openpyxl.xml.constants import ARC_CONTENT_TYPES, ARC_CORE, ARC_CUSTOM, ARC_STYLE, SHARED_STRINGS
from openpyxl.xml.functions import fromstring

from research_harness.contracts import Failure

MAX_CELLS = 500_000
CSV_SHEET_NAME = "CSV"
MAX_COLUMNS = 200
# Archive guard, checked before openpyxl parses anything (an XLSX is a zip of XML parts). All refuse with
# too_large_workbook. The parts openpyxl's read-only load will parse are found the way openpyxl finds them
# (manifest, workbook part, its rels), whatever their names, and stream-parsed with a real XML parser, so absolute
# refs ($A$1) and character references (&#65;) are read exactly as openpyxl reads them. The same scan records what
# read-only mode does not give: hidden rows and columns, and merges.
MAX_UNCOMPRESSED_BYTES = 200 << 20  # declared bytes of all members; zipfile never inflates a member past its size
MAX_COMPRESSION_RATIO = 200  # per member over _RATIO_FLOOR; ordinary sheet XML stays far below this
_RATIO_FLOOR = 1 << 20
_CHUNK = 1 << 20
# Every <c> (blank styled cells too) is streamed by openpyxl and kept by _read_sheet; every merged position is a
# set entry; every hidden <row> is a set entry. Measured peak working set at these budgets (read-only loads):
# 500k numeric cells about 340 MB, 500k formula cells about 490 MB, the worst admitted mix about 375 MB.
MAX_CELL_ELEMENTS = MAX_CELLS
MAX_ROW_ELEMENTS = MAX_CELLS
MAX_MERGED_CELLS = 100_000  # legitimate merges are titles and header bands; a 4 KB file can declare any area
MAX_CELL_OBJECTS = MAX_CELLS * 3 // 2  # <c> + <row> + merged positions together
MAX_SHEET_ELEMENTS = 4 * MAX_CELLS  # every element of every sheet part (c, v, f, row, col, hyperlink, ...)
MAX_SHARED_STRINGS = MAX_CELLS  # <si> entries; a workbook cannot use more strings than it has cells
# shared strings: MAX_SHARED_STRINGS entries and MAX_SHEET_ELEMENTS elements.
# styles.xml: Excel itself stops at 64,000 cell formats. 990k <xf> took 47 s and 1.9 GB; 128k take about 285 MB.
MAX_CELL_FORMATS = 128_000  # <xf> in cellXfs and cellStyleXfs together
MAX_STYLE_ELEMENTS = 250_000
MAX_PART_ELEMENTS = 100_000  # each small part openpyxl parses: manifest, workbook, a rels part, docProps
MAX_SHEET_OTHER_ELEMENTS = 250_000  # sheet elements that are not cell content: cols, hyperlinks, formatting, ...
MAX_LINKED_ELEMENTS = 500_000  # chartsheet drawings and charts, the only rel-linked parts read-only mode reads
MAX_CELL_TEXT = 32_767  # Excel's own limit of characters in a cell; a longer cell is refused, not truncated
# Excel keeps 15 significant digits; a stored double's 16th and 17th digits are binary noise (=0.1+0.2).
_EXCEL_DIGITS = Context(prec=15, rounding=ROUND_HALF_EVEN)
UNSUPPORTED_DISPLAY = "display_format_unsupported"

_GROUPED = re.compile(r"^#,##0(\.0+)?$")
_PLAIN = re.compile(r"^0(\.0+)?$")
_PERCENT = re.compile(r"^0(\.0+)?%$")
_PLAIN_NUMBER = re.compile(r"^-?(0|[1-9]\d*)(\.\d+)?$")
_GROUPED_NUMBER = re.compile(r"^-?[1-9]\d{0,2}(,\d{3})+(\.\d+)?$")


@dataclass(frozen=True)
class SheetCell:
    row: int
    column: int
    display: str
    native: str | None
    formula: str | None
    number_format: str
    hidden: tuple[str, ...]
    error: bool
    merged_owner: tuple[int, int] | None
    limitations: tuple[str, ...] = ()


@dataclass(frozen=True)
class SheetGrid:
    index: int
    name: str
    cells: dict[tuple[int, int], SheetCell]
    hidden: bool
    merges: tuple[tuple[int, int, int, int], ...] = ()


@dataclass(frozen=True)
class Workbook:
    sheets: tuple[SheetGrid, ...]
    limitations: tuple[str, ...]


# What openpyxl, zipfile and the guard raise on a damaged or hostile package; all become office_parse_failed.
# SyntaxError, ExpatError: XML parse errors (DTD and entity refusals are ValueErrors). IndexError: a style index the
# stylesheet lacks. OSError: no workbook part. EOFError, RuntimeError (an encrypted member) and its subclass
# NotImplementedError (unknown compression method): zipfile on a damaged member.
_PARSE_ERRORS = (InvalidFileException, KeyError, zipfile.BadZipFile, zipfile.LargeZipFile, ValueError, zlib.error,
                 SyntaxError, expat.ExpatError, TypeError, AttributeError, IndexError, OSError, EOFError,
                 RuntimeError)


def _too_large() -> Failure:
    return Failure("extraction", "too_large_workbook")


def _decimal_text(value: Decimal) -> str:
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def _number_decimal(value) -> Decimal:
    if isinstance(value, int):
        return Decimal(value)
    return _EXCEL_DIGITS.create_decimal(Decimal(value))  # the exact double, rounded to 15 significant digits


def _quantize(value: Decimal, pattern: str) -> Decimal:
    digits = len(pattern.split(".")[1].rstrip("%")) if "." in pattern else 0
    return value.quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)


def percent_scaled(number_format: str) -> bool:
    """True when the format shows a value x100 by an unquoted, unescaped `%` outside `[...]` sections."""
    index, quoted, bracket = 0, False, False
    while index < len(number_format):
        char = number_format[index]
        if quoted:
            quoted = char != '"'
        elif bracket:
            bracket = char != "]"
        elif char == '"':
            quoted = True
        elif char == "[":
            bracket = True
        elif char in ("\\", "_", "*"):
            index += 1  # the next character is literal (escaped, padding or fill)
        elif char == "%":
            return True
        index += 1
    return False


def _format_number(value, number_format: str) -> tuple[str, bool]:
    """Return (display, supported)."""
    number = _number_decimal(value)
    if number_format == "General":
        return _decimal_text(number), True
    if _PERCENT.match(number_format) and percent_scaled(number_format):
        scaled = _quantize(number * 100, number_format)
        return f"{scaled:f}%", True
    if _GROUPED.match(number_format):
        return f"{_quantize(number, number_format):,f}", True
    if _PLAIN.match(number_format):
        return f"{_quantize(number, number_format):f}", True
    return _decimal_text(number), False


def _format_date(value) -> str:
    if isinstance(value, datetime.datetime):
        if value.time() == datetime.time(0):
            return value.date().isoformat()
        return value.strftime("%Y-%m-%d %H:%M")
    if isinstance(value, datetime.date):
        return value.isoformat()
    return value.strftime("%H:%M")


def _formula_text(cell) -> str | None:
    if cell.data_type != "f":
        return None
    value = cell.value
    if hasattr(value, "text") and hasattr(value, "ref"):  # ArrayFormula
        value = value.text
    if isinstance(value, str) and value.startswith("="):
        return value
    return None


# Element names that make up cell content inside <sheetData>; anything else in a sheet part counts as "other".
_CELL_CONTENT = frozenset({
    "sheetData", "row", "c", "v", "f", "is", "r", "t", "rPh", "rPr", "phoneticPr", "b", "i", "strike", "condense",
    "extend", "outline", "shadow", "u", "vertAlign", "sz", "color", "rFont", "family", "charset", "scheme",
})
_TEXT_TAGS = frozenset({"v", "t", "f"})  # whose text openpyxl reads into a cell value


def _true(value: str | None) -> bool:
    """openpyxl's Bool descriptor: 'false', 'f' and '0' are false, any other non-empty string is true."""
    return bool(value) and value not in ("false", "f", "0")


def _refuse_declarations(*_args):
    raise ValueError("DTD or entity declaration in a workbook part")  # -> office_parse_failed


def _scan(archive: zipfile.ZipFile, name: str, on_start, on_text=None, lenient: bool = False) -> None:
    """Stream one part through expat in 1 MiB chunks, calling on_start(tag, attributes) per element.

    No tree is built, so memory stays flat. As in defusedxml, any DTD, entity declaration or external reference is
    refused. Attribute values and text arrive with character references (&#65;) decoded, as openpyxl's parser sees
    them. Namespace prefixes are not resolved (that alone doubles the cost); budgets match the local name under any
    prefix, which can only over-count. defusedxml's own iterparse runs the pure-Python ElementTree: about 20 s for
    500k cells. `lenient` stops quietly at the first XML error (a part that may be an image).
    """
    parser = expat.ParserCreate()
    parser.StartDoctypeDeclHandler = _refuse_declarations
    parser.EntityDeclHandler = _refuse_declarations
    parser.UnparsedEntityDeclHandler = _refuse_declarations
    parser.ExternalEntityRefHandler = _refuse_declarations
    parser.StartElementHandler = on_start
    if on_text is not None:
        parser.buffer_text = True
        parser.buffer_size = 1 << 16
        parser.CharacterDataHandler = on_text
    try:
        with archive.open(name) as stream:
            while chunk := stream.read(_CHUNK):
                parser.Parse(chunk, False)
        parser.Parse(b"", True)
    except expat.ExpatError:
        if not lenient:
            raise


@dataclass
class _SheetLayout:
    """What openpyxl's read-only mode does not give: hidden rows and columns, and merges."""

    hidden_rows: set
    hidden_columns: set
    merges: list


class _SheetTotals:
    """Budgets over every sheet part together, in the order openpyxl will parse them."""

    def __init__(self):
        self.elements = self.other = self.cells = self.rows = self.merged = 0


class _SheetScan:
    """One sheet part: spends the shared budgets and records the layout.

    Layout is taken only from elements with the root element's prefix (the main namespace in practice), so a
    `row` or `mergeCell` from an extension namespace does not hide or merge anything.
    """

    def __init__(self, totals: _SheetTotals):
        self.totals = totals
        self.layout = _SheetLayout(set(), set(), [])
        self.prefix = None
        self.row = 0
        self.last = ""
        self.chars = 0

    def start(self, tag, attributes):
        totals = self.totals
        totals.elements += 1
        if totals.elements > MAX_SHEET_ELEMENTS:
            raise _too_large()
        prefix, _colon, name = tag.rpartition(":")
        if self.prefix is None:
            self.prefix = prefix
        self.last = name
        if name not in _CELL_CONTENT:
            totals.other += 1
            if totals.other > MAX_SHEET_OTHER_ELEMENTS:
                raise _too_large()
        main = prefix == self.prefix
        if name == "c":
            self.chars = 0
            totals.cells += 1
            if totals.cells > MAX_CELL_ELEMENTS:
                raise _too_large()
        elif name == "row":
            totals.rows += 1
            if totals.rows > MAX_ROW_ELEMENTS:
                raise _too_large()
            if main:
                self._row(attributes)
        elif name == "mergeCell":
            # openpyxl's own range type: $A$1 and decoded &#65; refs read the same; a reversed or open range raises
            first_column, first_row, last_column, last_row = CellRange(attributes.get("ref")).bounds
            totals.merged += (last_row - first_row + 1) * (last_column - first_column + 1)
            if totals.merged > MAX_MERGED_CELLS:
                raise _too_large()
            if main:
                self.layout.merges.append((first_row, first_column, last_row, last_column))
        elif name == "col":
            if main and _true(attributes.get("hidden")) and attributes.get("min") and attributes.get("max"):
                first, last = int(attributes["min"]), int(attributes["max"])
                self.layout.hidden_columns.update(range(first, min(last, MAX_COLUMNS) + 1))
            return
        else:
            return
        if totals.cells + totals.rows + totals.merged > MAX_CELL_OBJECTS:
            raise _too_large()

    def _row(self, attributes):
        number = attributes.get("r")
        if number is None:
            self.row += 1
        else:
            try:
                self.row = int(number)
            except ValueError:
                value = float(number)  # openpyxl accepts "5.0"
                if not value.is_integer():
                    raise
                self.row = int(value)
        if _true(attributes.get("hidden")):
            self.layout.hidden_rows.add(self.row)

    def text(self, data):
        if self.last in _TEXT_TAGS:  # all the text of one cell: value, formula, every rich-text run
            self.chars += len(data)
            if self.chars > MAX_CELL_TEXT:
                raise _too_large()


class _StringScan:
    def __init__(self):
        self.elements = self.strings = self.chars = 0
        self.last = ""

    def start(self, tag, _attributes):
        self.elements += 1  # rich text has several elements per string
        if self.elements > MAX_SHEET_ELEMENTS:
            raise _too_large()
        self.last = tag.rpartition(":")[2]
        if self.last == "si":
            self.chars = 0
            self.strings += 1
            if self.strings > MAX_SHARED_STRINGS:
                raise _too_large()

    def text(self, data):
        if self.last == "t":
            self.chars += len(data)
            if self.chars > MAX_CELL_TEXT:
                raise _too_large()


class _Counts:
    """Elements against one limit (read when counting, so tests can patch it), optionally one tag against another."""

    def __init__(self, limit_name: str, tag: str | None = None, tag_limit_name: str | None = None):
        self.limit_name, self.tag, self.tag_limit_name = limit_name, tag, tag_limit_name
        self.elements = self.tagged = 0

    def start(self, tag, _attributes):
        self.elements += 1
        if self.elements > globals()[self.limit_name]:
            raise _too_large()
        if self.tag is not None and tag.rpartition(":")[2] == self.tag:
            self.tagged += 1
            if self.tagged > globals()[self.tag_limit_name]:
                raise _too_large()


def _scan_rels(archive: zipfile.ZipFile, names: set, part: str):
    rels_part = get_rels_path(part)
    if rels_part not in names:
        return []
    _scan(archive, rels_part, _Counts("MAX_PART_ELEMENTS").start)
    return get_dependents(archive, rels_part)


def _guard_archive(archive: zipfile.ZipFile) -> dict[str, _SheetLayout]:
    """Refuse a workbook that would blow up in openpyxl's read-only load, before it parses anything.

    Returns the layout of each worksheet part, keyed by the part path openpyxl's read-only worksheet streams.
    """
    members = archive.infolist()
    if any(item.flag_bits & 0x1 for item in members):  # an encrypted member: never part of a readable XLSX
        raise Failure("extraction", "office_parse_failed")
    if sum(item.file_size for item in members) > MAX_UNCOMPRESSED_BYTES:
        raise _too_large()
    for item in members:
        if item.file_size > _RATIO_FLOOR and item.file_size > MAX_COMPRESSION_RATIO * max(item.compress_size, 1):
            raise _too_large()
    names = set(archive.namelist())
    # The same discovery as openpyxl's ExcelReader: manifest -> workbook part -> its rels -> each sheet's target,
    # whatever the part names. Each part is counted before openpyxl's helpers parse it whole.
    _scan(archive, ARC_CONTENT_TYPES, _Counts("MAX_PART_ELEMENTS").start)
    package = Manifest.from_tree(fromstring(archive.read(ARC_CONTENT_TYPES)))
    workbook_part = _find_workbook_part(package).PartName[1:]
    _scan(archive, workbook_part, _Counts("MAX_PART_ELEMENTS").start)
    _scan_rels(archive, names, workbook_part)
    parser = WorkbookParser(archive, workbook_part, keep_links=False)
    parser.parse()
    totals = _SheetTotals()
    layouts = {}
    chartsheets = []
    for _sheet, rel in parser.find_sheets():
        if rel.target not in names:  # openpyxl skips a missing target; a part listed twice is parsed twice
            continue
        scan = _SheetScan(totals)
        _scan(archive, rel.target, scan.start, scan.text)
        if "chartsheet" in rel.Type:  # openpyxl's own test (ExcelReader.read_worksheets)
            chartsheets.append(rel.target)
        else:
            layouts[rel.target] = scan.layout
    strings = package.find(SHARED_STRINGS)
    if strings is not None and strings.PartName[1:] in names:
        scan = _StringScan()
        _scan(archive, strings.PartName[1:], scan.start, scan.text)
    if ARC_STYLE in names:
        _scan(archive, ARC_STYLE, _Counts("MAX_STYLE_ELEMENTS", "xf", "MAX_CELL_FORMATS").start)
    for part in (ARC_CORE, ARC_CUSTOM):
        if part in names:
            _scan(archive, part, _Counts("MAX_PART_ELEMENTS").start)
    # The one place read-only mode still follows rels: ExcelReader.read_chartsheet reads each chartsheet's typed
    # drawings, and reader.drawings.find_images reads every chart the drawing names by rel id, whatever its type.
    linked = _Counts("MAX_LINKED_ELEMENTS")
    for chartsheet in chartsheets:
        for drawing in _scan_rels(archive, names, chartsheet).find(SpreadsheetDrawing._rel_type):
            if drawing.target not in names:
                continue
            _scan(archive, drawing.target, linked.start)
            for target in _scan_rels(archive, names, drawing.target):
                if target.TargetMode != "External" and target.target in names:
                    _scan(archive, target.target, linked.start, lenient=True)  # images are not XML
                    _scan_rels(archive, names, target.target)
    return layouts


def _cells(sheet, data_only: bool):
    """Stored <c> elements of a read-only sheet, as openpyxl's row parser yields them.

    Not ReadOnlyWorksheet.iter_rows, which pads every missing row and column up to the declared dimension.
    """
    book = sheet.parent
    try:
        with sheet._get_source() as source:
            parser = WorkSheetParser(source, sheet._shared_strings, data_only=data_only, epoch=book.epoch,
                                     date_formats=book._date_formats, timedelta_formats=book._timedelta_formats)
            for _row, cells in parser.parse():
                yield from cells
    except _PARSE_ERRORS:
        raise Failure("extraction", "office_parse_failed") from None


def _number_format(cell) -> str:
    try:
        return cell.number_format or "General"
    except IndexError:  # a style index the stylesheet lacks
        raise Failure("extraction", "office_parse_failed") from None


def _read_sheet(index, formula_sheet, value_sheet, layout: _SheetLayout, total, limitations) -> SheetGrid:
    sheet_hidden = formula_sheet.sheet_state == "hidden"
    merges = tuple(sorted(item for item in layout.merges if item[2] > item[0] or item[3] > item[1]))
    owners = {(item[0], item[1]): (item[0], item[1]) for item in merges}
    # openpyxl's normal mode replaced every other position of a merge with an empty MergedCell; keep that.
    covered = {(row, column) for first_row, first_column, last_row, last_column in merges
               for row in range(first_row, last_row + 1) for column in range(first_column, last_column + 1)}
    covered.difference_update(owners)
    max_column = max((item[3] for item in merges), default=0)
    stored = {}
    for item in _cells(formula_sheet, data_only=False):
        coordinate = (item["row"], item["column"])
        max_column = max(max_column, item["column"])  # blank styled cells count, as openpyxl's max_column did
        if max_column > MAX_COLUMNS:
            raise _too_large()
        if coordinate not in covered:
            stored[coordinate] = ReadOnlyCell(formula_sheet, **item)
    formula_cells = {coordinate for coordinate, cell in stored.items() if cell.data_type == "f"}
    cached_values = {}
    if formula_cells:
        for item in _cells(value_sheet, data_only=True):
            coordinate = (item["row"], item["column"])
            if coordinate in formula_cells:
                cached_values[coordinate] = (item["value"], item["data_type"])
    cells = {}
    for coordinate, cell in sorted(stored.items()):
        raw = cell.value
        if raw is None or raw == "":
            continue
        total[0] += 1
        if total[0] > MAX_CELLS:
            raise _too_large()
        formula = _formula_text(cell)
        cached_value, cached_type = cached_values.get(coordinate, (None, None))
        cached = cached_value if formula else raw
        error = False
        cell_limits = ()
        number_format = _number_format(cell)
        if formula and cached is None:
            display, native = formula, None
        elif isinstance(cached, bool):
            display = native = "TRUE" if cached else "FALSE"
        elif isinstance(cached, (int, float)):
            display, supported = _format_number(cached, number_format)
            native = _decimal_text(_number_decimal(cached))
            if not supported:
                display = native
                cell_limits = (UNSUPPORTED_DISPLAY,)
                if UNSUPPORTED_DISPLAY not in limitations:
                    limitations.append(UNSUPPORTED_DISPLAY)
        elif isinstance(cached, (datetime.datetime, datetime.date, datetime.time)):
            display = native = _format_date(cached)
        else:
            display = native = str(cached)
            error = cached_type == "e"
        hidden = []
        if cell.row in layout.hidden_rows:
            hidden.append("hidden_row")
        if cell.column in layout.hidden_columns:
            hidden.append("hidden_column")
        if sheet_hidden:
            hidden.append("hidden_sheet")
        cells[coordinate] = SheetCell(
            cell.row, cell.column, display, native, formula, number_format,
            tuple(hidden), error, owners.get(coordinate), cell_limits,
        )
    return SheetGrid(index, formula_sheet.title, cells, sheet_hidden, merges)


def read_xlsx(original: bytes) -> Workbook:
    """Both workbooks load read-only: openpyxl then streams <c> elements and never binds hyperlinks, comments,
    tables, pivot tables, drawings or charts of a worksheet (ExcelReader.read_worksheets returns early for
    read-only), so none of their ranges or parts is expanded or read."""
    try:
        with zipfile.ZipFile(io.BytesIO(original)) as archive:
            if "xl/workbook.xml" not in archive.namelist():
                raise Failure("extraction", "office_parse_failed")
            layouts = _guard_archive(archive)
        options = {"read_only": True, "keep_links": False, "keep_vba": False}
        formulas = openpyxl.load_workbook(io.BytesIO(original), data_only=False, **options)
        values = openpyxl.load_workbook(io.BytesIO(original), data_only=True, **options)
    except Failure:
        raise
    except _PARSE_ERRORS:
        raise Failure("extraction", "office_parse_failed") from None
    try:
        # paired by position: read-only mode does not de-duplicate titles
        if len(values.worksheets) != len(formulas.worksheets):
            raise Failure("extraction", "office_parse_failed")
        limitations: list[str] = []
        total = [0]
        grids = []
        for index, (formula_sheet, value_sheet) in enumerate(zip(formulas.worksheets, values.worksheets), start=1):
            if formula_sheet.sheet_state == "veryHidden":
                if "very_hidden_sheet_skipped" not in limitations:
                    limitations.append("very_hidden_sheet_skipped")
                continue
            layout = layouts.get(formula_sheet._worksheet_path)
            if layout is None:
                raise Failure("extraction", "office_parse_failed")
            grids.append(_read_sheet(index, formula_sheet, value_sheet, layout, total, limitations))
        return Workbook(tuple(grids), tuple(limitations))
    finally:
        formulas.close()
        values.close()


def _decode_csv(original: bytes) -> str:
    if b"\x00" in original:
        raise Failure("extraction", "unreadable_text_encoding")
    for encoding in ("utf-8-sig", "cp949"):
        try:
            return original.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise Failure("extraction", "unreadable_text_encoding")


def _csv_native(text: str) -> str:
    if _PLAIN_NUMBER.match(text):
        return text
    if _GROUPED_NUMBER.match(text):
        return text.replace(",", "")
    return text


def read_csv(original: bytes) -> Workbook:
    text = _decode_csv(original)
    try:
        delimiter = csv.Sniffer().sniff(text[:8192], delimiters=",\t;").delimiter
    except csv.Error:
        delimiter = ","
    cells = {}
    try:
        for row_number, row in enumerate(csv.reader(io.StringIO(text, newline=""), delimiter=delimiter), start=1):
            if len(row) > MAX_COLUMNS:
                raise _too_large()
            for column, value in enumerate(row, start=1):
                if value == "":
                    continue
                if len(cells) >= MAX_CELLS:
                    raise _too_large()
                cells[(row_number, column)] = SheetCell(
                    row_number, column, value, _csv_native(value), None, "General", (), False, None,
                )
    except csv.Error:
        raise Failure("extraction", "unreadable_text_encoding") from None
    # A fixed sheet name: the filename is private and must not change citation labels or IDs (ruling 2026-12-09).
    return Workbook((SheetGrid(1, CSV_SHEET_NAME, cells, False),), ())
