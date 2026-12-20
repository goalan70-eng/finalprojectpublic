"""XLSX/CSV extraction for registration: sheet spans with their ledger or wide-table facts.

Reads the workbook (sheet_reading), builds spans and cell observations (sheet_spans), and puts each table's
uniform-ledger facts (sheet_facts) or, failing that, its wide-table facts (sheet_matrix) into the
`structured_tables` of the span that holds the fact's row. A table split across spans has its facts and rows
divided the same way, so every fact lives in exactly one span. Hidden rows never reach a stored table's rows and
hidden cells' text is blanked there; the span text already leaves them out.
"""

from .contracts import ExtractedSpan, Failure
from .sheet_facts import CSV_LEDGER_PARSER, LEDGER_PARSER, ledger_tables
from .sheet_matrix import CSV_MATRIX_PARSER, MATRIX_PARSER, matrix_tables
from .sheet_reading import read_csv, read_xlsx
from .sheet_spans import sheet_spans, sheet_tables
from .source_observation_ingestion import REVISIONS

SHEET_FORMATS = ("xlsx", "csv")
_PARSERS = {"xlsx": (LEDGER_PARSER, MATRIX_PARSER), "csv": (CSV_LEDGER_PARSER, CSV_MATRIX_PARSER)}
# One key for both formats: source_observation_ingestion reads the refusals of kind "sheet" under "xlsx".
REFUSALS = "xlsx_refusals"


def _hidden_rows(table):
    grid = table.sheet
    return {row for (row, column), cell in grid.cells.items()
            if "hidden_row" in cell.hidden and table.first_row <= row <= table.last_row
            and table.first_column <= column <= table.last_column}


def _hidden_columns(table):
    grid = table.sheet
    return {column for (row, column), cell in grid.cells.items()
            if "hidden_column" in cell.hidden and table.first_row <= row <= table.last_row
            and table.first_column <= column <= table.last_column}


def _visible_ledger(found, table):
    """A ledger dict without hidden rows, hidden cells' text blanked, and the sheet row of every kept row."""
    hidden_rows = _hidden_rows(table)
    blank = [column - table.first_column for column in _hidden_columns(table)]

    def shown(texts):
        return [("" if index in blank else text) for index, text in enumerate(texts)]

    numbered = zip(range(table.first_row + 1, table.last_row + 1), found["rows"], strict=True)
    kept = [(row, shown(texts)) for row, texts in numbered if row not in hidden_rows]
    return found | {"headers": shown(found["headers"]), "rows": [texts for _, texts in kept],
                    "sheet_rows": [row for row, _ in kept]}


def _matrix_rows(found, table):
    """The sheet rows of a matrix dict's rows: the last visible rows of the table, in order."""
    hidden_rows = _hidden_rows(table)
    visible = [row for row in range(table.first_row, table.last_row + 1) if row not in hidden_rows]
    return found | {"sheet_rows": visible[len(visible) - len(found["rows"]):] if found["rows"] else []}


def _within(rows, row):
    return rows[0] <= row <= rows[1]


def extract_sheet(original: bytes, fmt: str) -> list[ExtractedSpan]:
    if fmt not in SHEET_FORMATS:
        raise Failure("ingestion", "unsupported_format")
    book = read_xlsx(original) if fmt == "xlsx" else read_csv(original)
    spans = sheet_spans(book, REVISIONS[fmt])
    if not spans:
        raise Failure("extraction", "no_text_layer")
    ledger_parser, matrix_parser = _PARSERS[fmt]
    places = {}
    for span in spans:
        sheet = span.native["sheet"]
        for entry in sheet["tables"]:
            places.setdefault((sheet["index"], entry["number"]), []).append((span, entry["rows"]))
    for grid in book.sheets:
        for table in sheet_tables(grid):
            owners = places.get((grid.index, table.number))
            if not owners:
                continue  # Nothing of this table is shown (hidden): no span to carry it.
            found = ledger_tables(table, ledger_parser)
            refusals = []
            if found is not None:
                refusals = found.pop("refusals")
                found = _visible_ledger(found, table)
            else:
                found, refusals = matrix_tables(table, matrix_parser)
                if found is not None:
                    found = _matrix_rows(found, table)
            for span, rows in owners:
                native = span.native
                if found is not None:
                    pairs = [(texts, row) for texts, row in zip(found["rows"], found["sheet_rows"], strict=True)
                             if _within(rows, row)]
                    facts = [fact for fact in found["facts"] if _within(rows, fact["row"])]
                    if pairs or facts or len(owners) == 1:
                        native["structured_tables"].append(
                            found | {"rows": [texts for texts, _ in pairs], "sheet_rows": [row for _, row in pairs],
                                     "facts": facts})
                mine = [item for item in refusals if _within(rows, item["row"])]
                if mine:
                    native.setdefault(REFUSALS, []).extend(mine)
    return spans
