"""Wide-table (matrix) numeric facts read from sheet tables, in real sheet coordinates.

Axes are read with the PDF matrix rules (`pdf_matrix`) from header-row strings
only: a fact needs a resolved period, a declared unit and a metric named by a
row header or the caption above the table. The sheet name is never a source.
"""

import re

from openpyxl.utils import get_column_letter

from . import pdf_matrix
from .office_units import explicit_unit
from .pdf_tables import _unit
from .reporting_periods import basis_name
from .sheet_facts import PRECISION_REFUSAL, SheetCellFact, precision_supported, stored_value
from .sheet_reading import percent_scaled
from .sheet_spans import SheetTable, _merge_cover

MATRIX_PARSER = "xlsx-research-matrix-v1"
CSV_MATRIX_PARSER = "csv-research-matrix-v1"
_CAPTION_UNIT = re.compile(r"\s*[(\[]\s*(?:units?|단위)\s*[:：][^()\[\]]*[)\]]\s*$", re.I)


def _label(grid, cover, row, column, header, table):
    """Visible text of a position; a merge spreads only along its own first row (headers)
    or down its own first column (row labels), never from outside the table."""
    cell = grid.cells.get((row, column))
    if cell is None:
        owner = cover.get((row, column))
        if (owner is None or owner[0] < table.first_row or owner[1] < table.first_column
                or (owner[0] != row if header else owner[1] != column)):
            return ""
        cell = grid.cells[owner]
    return "" if cell.hidden else cell.display


def _hidden(table):
    """Hidden rows and columns of the table area."""
    grid, rows, columns = table.sheet, set(), set()
    for row in range(table.first_row, table.last_row + 1):
        for column in range(table.first_column, table.last_column + 1):
            cell = grid.cells.get((row, column))
            if cell is not None:
                if "hidden_row" in cell.hidden:
                    rows.add(row)
                if "hidden_column" in cell.hidden:
                    columns.add(column)
    return rows, columns


def _axis(texts, header_rows):
    axis = pdf_matrix.matrix_axes(texts, _unit)
    if header_rows >= 2 and (axis is None or axis.headers < header_rows):
        axis = pdf_matrix.hierarchical_axes(texts, header_rows, _unit) or axis
    return axis


def _caption(table):
    if table.caption_cell and table.sheet.cells[table.caption_cell].hidden:
        return ""
    return table.caption or ""


def _period_and_metric(axis, label, values, table_metric):
    """(original period, head classification, metric, metric agrees) for one value column."""
    if axis.mode == "period_rows":
        original_period, head_class = pdf_matrix.period_label(values.get("period", ""))
        metric, agrees = pdf_matrix.merge_values(label, table_metric)
        return original_period, head_class, metric, agrees
    # period_columns; a table_period axis has no period source in a sheet table.
    _, original_period, head_class = label if label else (None, "", None)
    original_metric = values.get("metric") or table_metric
    metric, agrees = pdf_matrix.merge_values(
        pdf_matrix.metric_label(original_metric) if original_metric else None, table_metric)
    return original_period, head_class, metric, agrees


def _units(axis, column, top_header, values, caption_unit, cell):
    if axis.unit_headers is not None:
        declared = [raw for _, raw in axis.unit_headers[column]]
    else:
        declared = [unit for unit in [pdf_matrix.without_unit(top_header, _unit)[1]] if unit]
    declared += [text for text in (values.get("unit"), caption_unit) if text]
    if percent_scaled(cell.number_format):
        declared.append("%")
    return declared


def matrix_tables(table: SheetTable, parser: str) -> tuple[dict | None, list[dict]]:
    grid = table.sheet
    if grid.hidden or table.header_rows < 1:
        return None, []
    hidden_rows, hidden_columns = _hidden(table)
    header_positions = list(range(table.first_row, table.first_row + table.header_rows))
    if hidden_rows & set(header_positions):
        return None, []
    columns = [c for c in range(table.first_column, table.last_column + 1) if c not in hidden_columns]
    positions = header_positions + [r for r in range(header_positions[-1] + 1, table.last_row + 1)
                                    if r not in hidden_rows]
    cover = _merge_cover(grid)
    texts = [[_label(grid, cover, row, c, index < table.header_rows, table) for c in columns]
             for index, row in enumerate(positions)]
    axis = _axis(texts, table.header_rows)
    if axis is None:
        return None, []
    top = texts[0]
    headers = [" / ".join(dict.fromkeys(texts[level][i] for level in range(axis.headers) if texts[level][i]))
               for i in range(len(columns))]
    caption = _caption(table)
    table_metric = pdf_matrix.caption_metric(_CAPTION_UNIT.sub("", caption))
    caption_unit = (explicit_unit(caption) or (None,))[0]
    places = {"entity", "region"} & axis.roles.keys()
    header_basis = (pdf_matrix.period_basis_from_header(top[axis.roles["period"]])
                    if "period" in axis.roles else None)
    facts, refusals = [], []
    for index in range(axis.headers, len(positions)):
        row, labels = positions[index], texts[index]
        values = {role: labels[c] for role, c in axis.roles.items()}
        entity, region = values.get("entity") or None, values.get("region") or None
        basis, consistent_basis = pdf_matrix.merge_values(axis.basis, header_basis, basis_name(values.get("basis")))
        explicit_class = (pdf_matrix.CLASSES.get(values["classification"].casefold(), "unknown")
                          if values.get("classification") else None)
        for c, label in axis.labels.items():
            column = columns[c]
            cell = grid.cells.get((row, column))
            value = stored_value(cell)
            if value is None:
                continue  # blank, text, error or uncached formula: a cell record only
            if not precision_supported(value):
                refusals.append({"table": table.number, "row": row, "column": column, "reason": PRECISION_REFUSAL})
                continue
            original_period, head_class, metric, consistent_metric = _period_and_metric(
                axis, label, values, table_metric)
            period_text, cumulative = pdf_matrix.period_context(original_period)
            when = pdf_matrix.read_period(period_text, basis) if period_text else None
            second_class = pdf_matrix.CLASSES[texts[1][c].casefold()] if axis.status_row else None
            status, consistent_class = pdf_matrix.merge_values(explicit_class, head_class, second_class)
            declared = _units(axis, c, top[c], values, caption_unit, cell)
            units = {_unit(text) for text in declared}
            unit = next(iter(units)) if len(units) == 1 else None
            reason = (
                "period_unresolved" if not when or not when.kind or not consistent_basis
                or (cumulative and not (when.quarter or when.half or when.months)) else
                "unit_not_declared" if not declared else
                "unit_or_scope_conflict" if not unit or not pdf_matrix.compatible_measure(metric, unit[0]) else
                "ambiguous_cell_context" if not ((entity or region or not places) and metric
                                                 and consistent_metric and consistent_class) else None
            )
            if reason:
                refusals.append({"table": table.number, "row": row, "column": column, "reason": reason})
                continue
            qualification = " / ".join(x for x in (values.get("qualification"), cumulative) if x) or None
            facts.append(SheetCellFact(
                entity=entity, region=region, period=when.key, period_basis=when.kind, label=metric,
                status=status or "unknown", unit=unit[0], scale=unit[1], qualification=qualification,
                scenario=values.get("scenario") or None, value=value, raw=cell.display, raw_unit=declared[0],
                column_header=headers[c], table=table.number, row=row, column=column, sheet=grid.index,
                row_label=values.get("metric") or entity or region or values.get("period") or None,
                address=f"{get_column_letter(column)}{row}", formula=cell.formula,
            ).model_dump(mode="json"))
    if not facts:
        return None, refusals
    rows = [[grid.cells[row, c].display if (row, c) in grid.cells else "" for c in columns]
            for row in positions[axis.headers:]]
    return {"parser": parser, "table": table.number, "sheet": grid.index, "headers": headers,
            "rows": rows, "facts": facts}, refusals
