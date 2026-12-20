"""Turn sheet grids into retrieval spans and sheet-coordinate cell observations."""

from dataclasses import dataclass

from openpyxl.utils import get_column_letter

from .contracts import ExtractedSpan, Locator
from .office_tables import Slot, TableContext, header_band, inferred_header, numeric, table_observations
from .sheet_reading import SheetGrid, Workbook
from .source_observation_ingestion import REVISIONS
from .source_observations import CACHE_KEY, Declaration, Observation, ObservationBatch

SHEET_ROWS_PER_SPAN = 200
NO_CACHED_VALUE = "formula_without_cached_value"


@dataclass(frozen=True)
class SheetTable:
    sheet: SheetGrid
    number: int  # order of the table within its sheet, from 1
    first_row: int
    last_row: int
    first_column: int
    last_column: int
    header_rows: int
    caption: str | None  # the single-cell line directly above the table
    header_basis: str = "none"
    caption_cell: tuple[int, int] | None = None


def _merge_cover(grid):
    """Sheet position -> merge owner, for every position a merge range covers."""
    cover = {}
    for min_row, min_col, max_row, max_col in grid.merges:
        if (min_row, min_col) not in grid.cells:
            continue
        for row in range(min_row, max_row + 1):
            for col in range(min_col, max_col + 1):
                cover[row, col] = (min_row, min_col)
    return cover


def _limits(cell):
    limits = list(cell.hidden) + list(cell.limitations)
    if cell.formula and cell.native is None:
        limits.append(NO_CACHED_VALUE)
    return tuple(dict.fromkeys(limits))


def _local_grid(table, cover):
    """Slots in table-local 1-based coordinates, as office_tables expects."""
    grid, r0, c0 = table.sheet, table.first_row - 1, table.first_column - 1
    slots = {}
    for row in range(table.first_row, table.last_row + 1):
        for col in range(table.first_column, table.last_column + 1):
            owner = cover.get((row, col), (row, col))
            if (row, col) not in grid.cells and (row, col) not in cover:
                continue
            if owner[0] < table.first_row or owner[1] < table.first_column:
                owner = (row, col)  # A merge reaching in from outside the table owns nothing here.
            local = (owner[0] - r0, owner[1] - c0)
            cell = grid.cells.get((row, col))
            if cell is None or owner != (row, col):
                slots[row - r0, col - c0] = Slot("", local)
            else:
                slots[row - r0, col - c0] = Slot(cell.display, local, limitations=_limits(cell))
    return slots


def _row_index(grid):
    """Row -> cells in column order, built once per sheet."""
    rows = {}
    for position in sorted(grid.cells):
        rows.setdefault(position[0], []).append(grid.cells[position])
    return rows


def _blocks(grid, cover):
    """Runs of consecutive rows holding a cell or covered by a merge."""
    rows = sorted({row for row, _ in grid.cells} | {row for row, _ in cover})
    blocks = []
    for row in rows:
        if blocks and row == blocks[-1][-1] + 1:
            blocks[-1].append(row)
        else:
            blocks.append([row])
    return blocks


def sheet_tables(grid: SheetGrid, by_row=None) -> list[SheetTable]:
    cover = _merge_cover(grid)
    by_row = _row_index(grid) if by_row is None else by_row
    covered = {}
    for r, c in cover:
        covered.setdefault(r, []).append(c)
    tables = []
    for rows in _blocks(grid, cover):
        first, last = rows[0], rows[-1]
        caption = caption_cell = None
        leading = by_row.get(first, [])
        # A lone number is a value of a one-column list, not a caption.
        if len(leading) == 1 and len(rows) >= 3 and not numeric(leading[0].display):
            caption_cell = (leading[0].row, leading[0].column)
            caption = leading[0].display
            first += 1
        columns = [c for r in range(first, last + 1)
                   for c in (*(cell.column for cell in by_row.get(r, ())), *covered.get(r, ()))]
        table = SheetTable(grid, len(tables) + 1, first, last, min(columns), max(columns), 0, caption,
                           caption_cell=caption_cell)
        local = _local_grid(table, cover)
        headers, basis = header_band(local)
        if not headers:
            headers = inferred_header(local)
            basis = "field_names" if headers else "none"
        tables.append(SheetTable(grid, table.number, first, last, table.first_column, table.last_column,
                                 headers, caption, basis, caption_cell))
    return tables


def _observations(table):
    """Observations of one table (caption included) in sheet coordinates."""
    grid, r0, c0 = table.sheet, table.first_row - 1, table.first_column - 1
    notes = (Declaration(text=table.caption, scope="table"),) if table.caption else ()
    local = _local_grid(table, _merge_cover(grid))
    found = table_observations(local, table.header_rows, {"sheet": grid.index, "table": table.number},
                               context=TableContext(notes=notes), header_basis=table.header_basis)
    result = []
    if table.caption_cell:
        cell = grid.cells[table.caption_cell]
        limits = _limits(cell)
        result.append(Observation(raw=cell.display, state="candidate" if limits else "grounded",
                                  sheet=grid.index, row=cell.row, column=cell.column, formula=cell.formula,
                                  native_value=cell.native, limitations=limits))
    for item in found:
        row, col = item.row + r0, item.column + c0
        cell = grid.cells[row, col]
        owner = (item.merged_owner[0] + r0, item.merged_owner[1] + c0) if item.merged_owner else None
        result.append(item.model_copy(update=dict(row=row, column=col, merged_owner=owner,
                                                  formula=cell.formula, native_value=cell.native)))
    return result


def _visible_line(grid, by_row, row):
    if grid.hidden:
        return ""
    return " | ".join(cell.display for cell in by_row.get(row, ()) if not cell.hidden)


def _pieces(table):
    """(table, first sheet row, last sheet row, part) chunks of at most SHEET_ROWS_PER_SPAN data rows."""
    start = table.first_row + table.header_rows
    if start > table.last_row:
        return [(table, table.first_row, table.last_row, 1)]
    pieces = []
    for part, chunk in enumerate(range(start, table.last_row + 1, SHEET_ROWS_PER_SPAN), 1):
        end = min(chunk + SHEET_ROWS_PER_SPAN - 1, table.last_row)
        pieces.append((table, chunk, end, part))
    return pieces


def _groups(tables):
    """Pack whole small tables together; a table split into chunks takes one span per chunk."""
    groups = []
    for table in tables:
        pieces = _pieces(table)
        size = table.last_row - (table.caption_cell or (table.first_row,))[0] + 1
        if len(pieces) == 1 and groups and groups[-1][1] and groups[-1][2] + size <= SHEET_ROWS_PER_SPAN:
            groups[-1][0].append(pieces[0])
            groups[-1][2] += size
            continue
        for piece in pieces:
            groups.append([[piece], len(pieces) == 1, size])
    return [pieces for pieces, _, _ in groups]


def _span_parts(pieces, observed, by_row):
    lines, tables, rows, cells = [], [], [], []
    columns = []
    for table, first, last, part in pieces:
        grid = table.sheet
        if lines:
            lines.append("")  # A blank line keeps packed tables apart.
        head_first = (table.caption_cell or (table.first_row,))[0]
        header_last = table.first_row + table.header_rows - 1
        if table.caption and not grid.cells[table.caption_cell].hidden and not grid.hidden:
            lines.append(table.caption)
        for row in [*range(table.first_row, header_last + 1), *range(max(first, header_last + 1), last + 1)]:
            if line := _visible_line(grid, by_row, row):
                lines.append(line)
        owned = range(head_first if part == 1 else first, last + 1)
        rows.extend((owned.start, owned.stop - 1))
        columns.extend((table.first_column, table.last_column))
        cells.extend(item for row in owned for item in observed[table.number].get(row, ()))
        entry = dict(number=table.number, header_rows=table.header_rows, header_basis=table.header_basis,
                     first_row=table.first_row, last_row=table.last_row, first_column=table.first_column,
                     last_column=table.last_column, rows=[owned.start, owned.stop - 1])
        if table.caption is not None:
            entry["caption"] = table.caption
        tables.append(entry)
    return lines, tables, [min(rows), min(columns), max(rows), max(columns)], cells


def sheet_spans(book: Workbook, parser: str) -> list[ExtractedSpan]:
    built, skipped = [], set()
    for grid in book.sheets:
        by_row = _row_index(grid)
        tables = sheet_tables(grid, by_row)
        observed = {}
        for table in tables:
            observed[table.number] = {}
            for item in _observations(table):
                observed[table.number].setdefault(item.row, []).append(item)
        for pieces in _groups(tables):
            lines, entries, extent, cells = _span_parts(pieces, observed, by_row)
            text = "\n".join(lines)
            if not text.strip():
                # Not emitted; recorded on every emitted span so hidden content never vanishes silently.
                skipped.add("hidden_sheet_skipped" if grid.hidden else "hidden_rows_skipped")
                continue
            r1, c1, r2, c2 = extent
            label = f"{grid.name}!{get_column_letter(c1)}{r1}:{get_column_letter(c2)}{r2}"
            sheet = {"index": grid.index, "name": grid.name, "range": extent, "tables": entries}
            built.append((label, text, sheet, tuple(cells)))
    limitations = tuple(dict.fromkeys((*book.limitations, *sorted(skipped))))
    spans = []
    for number, (label, text, sheet, cells) in enumerate(built, 1):
        batch = ObservationBatch(parser=parser, cells=cells, limitations=limitations)
        native = {"sheet": sheet, "structured_tables": [], **batch.native_payload(), CACHE_KEY: REVISIONS["xlsx"]}
        spans.append(ExtractedSpan(Locator("sheet", number, label), text, native))
    return spans
