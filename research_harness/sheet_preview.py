"""The 원문 확인 preview of one sheet span: its cell range as an HTML table (design 2026-12-09 §5.6).

Drawn from the span's cell observations, which keep hidden cells, so a hidden row or column shows here (and only
here) with a "숨김" mark. Every cell text and the sheet name are escaped: they come from an untrusted file.
"""

from decimal import Decimal, InvalidOperation
from html import escape

from openpyxl.utils import get_column_letter

HIDDEN = {"hidden_row", "hidden_column", "hidden_sheet"}


def _same_value(raw: str, native) -> bool:
    """True when the shown text only formats the stored value (e.g. "1,300" for 1300), not when it differs."""
    if raw == str(native):
        return True
    try:
        return Decimal(raw.replace(",", "").strip()) == Decimal(str(native))
    except (InvalidOperation, ValueError):
        return False


def _formula_note(cell) -> str | None:
    formula = cell.get("formula")
    if not formula:
        return None
    if "formula_without_cached_value" in (cell.get("limitations") or []):
        return f"수식: {formula} · 저장된 결과 없음"
    return f"수식: {formula} · 저장된 결과: {cell.get('raw', '')}"


def _cell(cell, row, column, cited) -> str:
    address = f"{get_column_letter(column)}{row}"
    attributes = [f'data-address="{address}"', f'data-row="{row}"', f'data-column="{column}"']
    if cell is None:
        return f"<td {' '.join(attributes)}></td>"
    if cell.get("table") is not None:  # a caption (title row) cell belongs to no table
        attributes.append(f'data-table="{int(cell["table"])}"')
    classes = []
    if cited:
        classes.append("cited")
    limitations = set(cell.get("limitations") or [])
    hidden = bool(limitations & HIDDEN)
    if hidden:
        classes.append("hidden")
    note = _formula_note(cell)
    body = []
    if hidden:
        body.append('<span class="hidden-mark">숨김</span> ')
    raw, native = cell.get("raw") or "", cell.get("native_value")
    if note:
        attributes.append(f'title="{escape(note)}"')
        if "formula_without_cached_value" not in limitations:
            body.append(escape(raw))
        body.append(f'<small class="formula">{escape(note)}</small>')
    elif native is not None and not _same_value(raw, native):
        body.append(escape(raw))
        body.append(f'<small class="stored">표시 {escape(raw)} · 저장 값 {escape(str(native))}</small>')
    else:
        body.append(escape(raw))
    if classes:
        attributes.append(f'class="{" ".join(classes)}"')
    if cited:
        attributes += ['id="cited-cell"', 'aria-current="true"']
    return f"<td {' '.join(attributes)}>{''.join(body)}</td>"


def sheet_preview(source: dict, locator: dict, native: dict) -> str:
    sheet = native["sheet"]
    first_row, first_column, last_row, last_column = sheet["range"]
    cells = {(cell["row"], cell["column"]): cell
             for cell in (native.get("source_observations_v1") or {}).get("cells", [])
             if cell.get("sheet", sheet["index"]) == sheet["index"]
             and cell.get("row") is not None and cell.get("column") is not None}
    target = locator.get("cell") or locator.get("observation")
    cited = (target.get("row"), target.get("column")) if target else None
    columns = range(first_column, last_column + 1)
    heads = "".join(f'<th scope="col">{get_column_letter(column)}</th>' for column in columns)
    lines = [f'<h1>원본 시트 {escape(sheet["name"])} · {escape(locator.get("printed_label") or "")}</h1>',
             '<style>td.cited{background:#fff3b0;font-weight:bold} td.hidden{color:#666;background:#eee}'
             ' .hidden-mark{font-size:.8em;border:1px solid #999;padding:0 .2em}'
             ' td small{display:block;font-size:.8em;color:#444} td{min-width:4em;max-width:24em;overflow-wrap:anywhere} th{white-space:nowrap}</style>',
             f'<table data-sheet="{int(sheet["index"])}" border="1"><thead><tr><th></th>{heads}</tr></thead><tbody>']
    for row in range(first_row, last_row + 1):
        lines.append(f'<tr data-row="{row}"><th scope="row">{row}</th>')
        lines.extend(_cell(cells.get((row, column)), row, column, cited == (row, column)) for column in columns)
        lines.append("</tr>")
    lines.append("</tbody></table>")
    return "".join(lines)
