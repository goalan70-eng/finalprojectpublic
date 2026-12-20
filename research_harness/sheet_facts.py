"""Uniform-ledger numeric facts read from sheet tables, in real sheet coordinates."""

from decimal import Decimal, InvalidOperation

from openpyxl.utils import get_column_letter
from pydantic import Field

from .docx_tables import HEADER_KEYS, REQUIRED, CellFact, ledger_columns, ledger_record
from .domain.readers import norm
from .sheet_reading import percent_scaled
from .sheet_spans import SheetTable

LEDGER_PARSER = "openpyxl;uniform-ledger-v1"
CSV_LEDGER_PARSER = "csv;uniform-ledger-v1"


# Sheet numbers keep up to 15 significant digits (sheet_reading rounds stored doubles as Excel does), so a
# value under 1 needs more than DOCX's 12 decimal places: =B3/350 is 0.285714285714286.
SHEET_MAX_PLACES = 20
# A stored number outside |value| < 1e12 or with more than SHEET_MAX_PLACES decimals: no fact, this refusal.
PRECISION_REFUSAL = "unsupported_decimal_precision"


def precision_supported(value: Decimal) -> bool:
    return abs(value) < Decimal("1e12") and value.as_tuple().exponent >= -SHEET_MAX_PLACES


class SheetCellFact(CellFact):
    value: Decimal = Field(max_digits=12 + SHEET_MAX_PLACES, decimal_places=SHEET_MAX_PLACES)
    sheet: int = Field(ge=1)
    address: str  # "B6"
    formula: str | None = None


def stored_value(cell):
    """The exact stored number of a value cell, or None when it must not become a fact."""
    if cell is None or cell.native is None or cell.error or cell.hidden:
        return None
    try:
        number = Decimal(cell.native)
    except InvalidOperation:
        return None
    if not number.is_finite():
        return None
    if percent_scaled(cell.number_format):
        return number * 100
    return number


def _fact(table, by_column, headers, cells, row):
    """(fact or None, refusal or None) for one ledger row."""
    grid, first = table.sheet, table.first_column
    used = {key: cells[index] for key, index in by_column.items()}
    if any(cell is None or cell.error or cell.hidden for cell in used.values()):
        return None, None
    value_cell = used["value"]
    value = stored_value(value_cell)
    if value is None:
        return None, None
    if percent_scaled(value_cell.number_format) and norm(used["unit"].display) != "%":
        return None, None  # A percent-formatted value under another unit is a conflict, not a fact.
    column = first + by_column["value"]
    if not precision_supported(value):
        return None, {"table": table.number, "row": row, "column": column, "reason": PRECISION_REFUSAL}
    texts = [cell.display if cell else "" for cell in cells]
    sheet_fields = {"row": row, "column": column, "sheet": grid.index,
                    "address": f"{get_column_letter(column)}{row}", "formula": value_cell.formula}
    fact = ledger_record(texts, by_column, headers, table.number, row, value=value, model=SheetCellFact,
                         max_places=SHEET_MAX_PLACES, extra=sheet_fields)
    return fact, None


def ledger_tables(table: SheetTable, parser: str) -> dict | None:
    if table.header_rows != 1:
        return None
    grid, header_row = table.sheet, table.first_row
    columns = range(table.first_column, table.last_column + 1)
    if any("hidden_row" in grid.cells[header_row, c].hidden for c in columns if (header_row, c) in grid.cells):
        return None  # A hidden header row must not name columns in answers or citations (review M1).
    headers = [grid.cells[header_row, c].display if (header_row, c) in grid.cells else "" for c in columns]
    by_column = ledger_columns(headers)
    if by_column is None:
        return None
    normalized_headers = [norm(text) for text in headers]
    rows, facts, refusals = [], [], []
    for row in range(header_row + 1, table.last_row + 1):
        cells = [grid.cells.get((row, c)) for c in columns]
        texts = [cell.display if cell else "" for cell in cells]
        rows.append(texts)
        normalized = [norm(text) for text in texts]
        if normalized == normalized_headers:
            continue
        if REQUIRED <= {HEADER_KEYS.get(text) for text in normalized}:
            return None  # A reordered header cannot qualify later rows under the first header.
        fact, refusal = _fact(table, by_column, headers, cells, row)
        if fact:
            facts.append(fact.model_dump(mode="json"))
        if refusal:
            refusals.append(refusal)
    # "refusals" is taken out by sheet_extraction and stored with the span's other refusals.
    return {"parser": parser, "table": table.number, "sheet": grid.index, "headers": headers,
            "rows": rows, "facts": facts, "refusals": refusals}


def cell_at(native: dict, position: dict) -> dict | None:
    """The stored fact at a cited sheet cell (table, row, column), shaped as the answer's cell locator."""
    for table in native.get("structured_tables", []):
        if table.get("table") != position["table"]:
            continue
        for fact in table.get("facts", []):
            if (fact["row"], fact["column"]) == (position["row"], position["column"]):
                return position | {"sheet": fact["sheet"], "address": fact["address"],
                                   "header": fact["column_header"], "row_label": fact["row_label"]}
    return None
