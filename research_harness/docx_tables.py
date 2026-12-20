"""Conservative native table adapter. DOCX section text and evidence IDs stay unchanged."""

from dataclasses import replace
from decimal import Decimal
from html import escape
import re
from xml.etree import ElementTree as ET

from pydantic import Field

from .domain.readers import norm, to_decimal
from .native_numbers import NumericalValue
from .office_tables import Slot, TableContext, header_band, inferred_header, merge_map, table_observations
from .source_observations import Declaration

PARSER = "python-docx/1.2.0;uniform-ledger-v1"
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
HEADERS = {
    "entity": ("기업", "회사", "업체", "사업자", "기관", "기업명", "사업자명"),
    "region": ("지역", "권역", "시장", "대상 지역"),
    "period": ("집계 기간", "기간", "보고 기간", "대상 기간", "기준 기간", "분기"),
    "basis": ("기간 기준", "달력/회계", "연도 기준"),
    "metric": ("지표", "측정 항목", "항목", "측정 지표"),
    "classification": ("분류", "자료 구분", "실적 구분", "자료 상태", "확정 상태"),
    "value": ("값", "수치", "측정값", "집계값", "관측값"),
    "unit": ("단위", "측정 단위"),
    "qualification": ("집계 범위", "적용 조건", "측정 기준", "집계 조건", "집계 기준"),
    "scenario": ("시나리오", "전망안"),
    "row_label": ("행", "행 ID", "기록 ID", "기록"),
}
HEADER_KEYS = {label: key for key, labels in HEADERS.items() for label in labels}
REQUIRED = {"entity", "region", "period", "metric", "classification", "value", "unit"}
STATUS = {
    "실적": "actual", "확정": "actual", "확정 실적": "actual", "실제 실적": "actual", "actual": "actual",
    "전망": "forecast", "전망치": "forecast", "예측": "forecast", "예상": "forecast", "forecast": "forecast",
    "잠정": "preliminary", "잠정치": "preliminary", "추정": "estimate", "추정치": "estimate",
}
QUARTER = re.compile(r"(?<!\d)(?:(?P<leading>달력|회계)\s*(?:기준\s*)?)?"
                     r"(?P<year>(?:19|20)\d{2})\s*(?P<trailing>달력|회계)?\s*"
                     r"(?:연도|년)?\s*(?P<quarter>[1-4])\s*분기")
NUMBER = re.compile(r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?")
SCALES = {"천": "1000", "만": "10000", "백만": "1000000", "억": "100000000"}


class CellFact(NumericalValue):
    value: Decimal = Field(max_digits=24, decimal_places=12)
    column_header: str
    row_label: str | None
    table: int = Field(ge=1)
    row: int = Field(ge=2)
    column: int = Field(ge=1)


def period_basis(text):
    kinds = {"달력": "calendar_quarter", "회계": "fiscal_quarter"}
    word = re.match(r"^(달력|회계)(?:연도|년|\s+기준)?$", norm(text))
    return kinds[word[1]] if word else None


def quarter_period(match):
    return f"{match['year']}-Q{match['quarter']}"


def _physical_rows(node):
    """Prove the grid is uniform before python-docx expands row cell proxies."""
    grid = node.find(W+"tblGrid")
    width = len(grid.findall(W+"gridCol")) if grid is not None else 0
    rows = node.findall(W+"tr")
    if not width or len(rows) < 2:
        return False
    unsupported = ("gridSpan", "hMerge", "vMerge", "gridBefore", "gridAfter", "fldSimple", "fldChar",
                   "ins", "del", "moveTo", "moveFrom", "vanish", "webHidden", "sdt", "footnoteReference")
    if any(next(node.iter(W+tag), None) is not None for tag in unsupported):
        return False
    return all(len(cells := row.findall(W+"tc")) == width and
               all(cell.find(W+"tbl") is None for cell in cells) for row in rows)


def _grid_number(parent, tag, default, *, minimum=0):
    node = parent.find(tag)
    if node is None:
        return default
    raw = node.get(W+"val", "")
    if not re.fullmatch(r"\d{1,5}", raw) or int(raw) < minimum:
        raise ValueError("invalid_word_grid")
    return int(raw)


def _indent(cell):
    """Left indentation of a cell's first paragraph in twips (direct formatting only)."""
    ind = cell.find(f"{W}p/{W}pPr/{W}ind")
    if ind is None:
        return 0
    raw = ind.get(W+"left", ind.get(W+"start", "0"))
    return int(raw) if re.fullmatch(r"-?\d{1,6}", raw) else 0


def _word_grid(node, footnotes, word_content):
    width = len(node.findall(f"{W}tblGrid/{W}gridCol"))
    rows = node.findall(W+"tr")
    if not width or len(rows) * width > 50000:
        raise ValueError("unavailable_word_grid")
    grid, previous = {}, {}
    headers = 0
    uncertain = ("tbl", "fldSimple", "fldChar", "ins", "del", "moveTo", "moveFrom",
                 "vanish", "webHidden", "sdt", "drawing", "object")
    for row, tr in enumerate(rows, 1):
        header = tr.find(f"{W}trPr/{W}tblHeader")
        if row == headers + 1 and header is not None and header.get(W+"val") not in ("0", "false", "off"):
            headers += 1
        col = _grid_number(tr, f"{W}trPr/{W}gridBefore", 0) + 1
        trailing = _grid_number(tr, f"{W}trPr/{W}gridAfter", 0)
        vertical = {}
        horizontal_owner = None
        for cell in tr.findall(W+"tc"):
            span = _grid_number(cell, f"{W}tcPr/{W}gridSpan", 1, minimum=1)
            if col + span - 1 > width:
                raise ValueError("invalid_word_grid")
            position = (row, col)
            owner = position
            limits = []
            if any(next(cell.iter(W+tag), None) is not None for tag in uncertain):
                limits.append("unresolved_word_cell_content")
            h_merge = cell.find(f"{W}tcPr/{W}hMerge")
            v_merge = cell.find(f"{W}tcPr/{W}vMerge")
            if h_merge is not None and h_merge.get(W+"val") == "restart":
                horizontal_owner = owner
            elif h_merge is not None and h_merge.get(W+"val", "continue") == "continue" and horizontal_owner:
                owner = horizontal_owner
            else:
                horizontal_owner = None
                if h_merge is not None:
                    limits.append("unresolved_merge_owner")
            if v_merge is not None:
                merge = v_merge.get(W+"val", "continue")
                if merge == "continue" and (prior := previous.get(col)) and prior[1] == span and h_merge is None:
                    owner = prior[0]
                elif merge != "restart" or h_merge is not None:
                    limits.append("unresolved_merge_owner")
                if "unresolved_merge_owner" not in limits:
                    vertical[col] = (owner, span)
            raw_parts, notes = [], {}
            for paragraph in cell.findall(W+"p"):
                raw, refs = word_content(paragraph)
                raw_parts.append(raw)
                for marker, _ in refs:
                    if footnotes.get(marker, "").strip():
                        notes[marker] = Declaration(text=footnotes[marker], scope="cell", marker=marker)
                    else:
                        limits.append("unresolved_footnote")
            raw = "\n".join(raw_parts)
            grid[position] = Slot(raw, owner, tuple(notes.values()), tuple(dict.fromkeys(limits)),
                                  _indent(cell))
            for covered in range(col + 1, col + span):
                grid[row, covered] = Slot("", owner)
            col += span
        if col - 1 + trailing != width:
            raise ValueError("invalid_word_grid")
        previous = vertical
    return grid, headers


def observe_table(node, table, verified, footnotes, word_content, context=None):
    context = context or TableContext()
    try:
        grid, explicit = _word_grid(node, footnotes, word_content)
    except ValueError as error:
        return (), {"table": table, "limitations": [str(error)]}
    headers, basis = header_band(grid, explicit)
    if not headers:
        headers = 1 if verified else inferred_header(grid)
        basis = "verified_ledger" if verified else ("field_names" if headers else "none")
    preferred_rows = {(fact["row"], fact["column"]): fact["row_label"]
                      for fact in verified["facts"]} if verified else {}
    caption = node.find(f"{W}tblPr/{W}tblCaption")
    notes = context.notes
    if caption is not None and (text := caption.get(W+"val", "")).strip():
        notes = (Declaration(text=text, scope="table"), *notes)
    context = replace(context, notes=notes)
    observations = table_observations(grid, headers, {"table": table}, preferred_rows=preferred_rows,
                                      context=context, header_basis=basis)
    return observations, {"table": table, "header_rows": headers, "header_basis": basis,
                          "merged_slots": merge_map(grid), **context.evidence}


def ledger_columns(headers):
    """Header text list -> {role: column index} when it is a uniform ledger header, else None."""
    keys = [(HEADER_KEYS.get(norm(header)), index) for index, header in enumerate(headers)]
    recognized = [(key, index) for key, index in keys if key]
    column_by_key = dict(recognized)
    if len(recognized) != len(column_by_key) or REQUIRED - column_by_key.keys():
        return None
    return column_by_key


def ledger_record(cells, by_column, headers, table, row, *, value=None, model=CellFact, max_places=12, extra=None):
    """One ledger row -> CellFact. `value` (exact stored number) replaces parsing the value cell text.

    The keyword defaults are the DOCX rule. The sheet path passes its own fact model, decimal-place limit and
    sheet fields (`extra`, which win over the fields built here).
    """
    fields = {key: norm(cells[index]) for key, index in by_column.items()}
    if any(not fields[key] for key in REQUIRED) or (value is None and not NUMBER.fullmatch(fields["value"])):
        return None
    when = QUARTER.fullmatch(fields["period"])
    if not when:
        return None
    basis_texts = [value for value in (when["leading"], when["trailing"], fields.get("basis")) if value]
    bases = {period_basis(value) for value in basis_texts}
    if len(bases) != 1 or None in bases:
        return None
    raw_unit = fields["unit"]
    multiplier, _, base = raw_unit.partition(" ")
    unit, scale = (base, SCALES[multiplier]) if base and multiplier in SCALES else (raw_unit, "1")
    column = by_column["value"]
    if value is None:
        value = to_decimal(fields["value"])
    if abs(value) >= Decimal("1e12") or value.as_tuple().exponent < -max_places:
        return None
    return model(**dict(entity=fields["entity"], region=fields["region"], label=fields["metric"],
                        period=quarter_period(when), period_basis=bases.pop(), value=value, unit=unit, scale=scale,
                        raw=cells[column], raw_unit=cells[by_column["unit"]],
                        status=STATUS.get(fields["classification"].casefold(), "unknown"),
                        qualification=fields.get("qualification") or None, scenario=fields.get("scenario") or None,
                        table=table, row=row, column=column+1, column_header=headers[column],
                        row_label=fields.get("row_label") or None) | (extra or {}))


def _row_record(cells, by_column, headers, table, row):
    return ledger_record(cells, by_column, headers, table, row)


def extract_table(node, table):
    if not _physical_rows(node):
        return None
    try:
        from docx import __version__
        from docx.oxml import parse_xml
        from docx.table import Table
    except ImportError:
        return None  # Existing deployments still have the text and citation path.
    if __version__ != "1.2.0":
        return None
    # Reuse the bounded, validated document.xml subtree. No second OPC archive
    # open, relationship fetch or library inference from repeated merged values.
    clean = Table(parse_xml(ET.tostring(node, encoding="utf-8")), None)
    headers, *rows = ([cell.text for cell in row.cells] for row in clean.rows)
    column_by_key = ledger_columns(headers)
    if column_by_key is None:
        return None
    normalized_headers = [norm(cell) for cell in headers]
    facts = []
    for row, cells in enumerate(rows, 2):
        normalized = [norm(cell) for cell in cells]
        if normalized == normalized_headers:
            continue
        if REQUIRED <= {HEADER_KEYS.get(cell) for cell in normalized}:
            return None  # A reordered header cannot qualify subsequent rows under the first grid.
        if fact := _row_record(cells, column_by_key, headers, table, row):
            facts.append(fact.model_dump(mode="json"))
    return {"parser": PARSER, "table": table, "headers": headers, "rows": rows,
            "facts": facts}


def cells_at(native, cell):
    for table in native.get("structured_tables", []):
        if table["table"] == cell["table"]:
            return next((fact for fact in table["facts"]
                         if (fact["row"], fact["column"]) == (cell["row"], cell["column"])), None)
    return None


def preview_table(table, cell=None):
    headings = "".join(f'<th scope="col">{escape(label)}</th>' for label in table["headers"])
    lines = [f'<table data-table="{table["table"]}" border="1"><caption>원본 표 {table["table"]}</caption>'
             f'<thead><tr data-row="1">{headings}</tr></thead><tbody>']
    for r, cells in enumerate(table["rows"], 2):
        lines.append(f'<tr data-row="{r}">')
        for c, raw in enumerate(cells, 1):
            selected = cell and (table["table"], r, c) == (cell["table"], cell["row"], cell["column"])
            attr = ' id="cited-cell" style="background:#fff3b0;font-weight:bold"' if selected else ""
            lines.append(f'<td data-column="{c}"{attr}>{escape(raw)}</td>')
        lines.append("</tr>")
    return "".join(lines) + "</tbody></table>"
