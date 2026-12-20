"""Quote a physically grounded original cell without endorsing business meaning."""

import re

from ..contracts import Locator
from ..source_observation_ingestion import batch_for, row_label as observation_row_label
from . import readers


_REQUEST = re.compile(
    r'(?P<title>.+?)\s+(?P<page>[1-9][0-9]{0,5})쪽\s+'
    r'["“](?P<row>[^"“”\n]+)["”]\s*행\s+["“](?P<column>[^"“”\n]+)["”]\s*열의\s+'
    r'원문\s*표시값(?:을)?\s*(?:알려\s*(?:줘|주세요)|보여\s*(?:줘|주세요))?[.!?\s]*',
    re.IGNORECASE,
)
_INTENT = re.compile(r"원문\s*표시값(?:을)?\s*(?:알려\s*(?:줘|주세요)|보여\s*(?:줘|주세요))?[.!?\s]*$")
# Require explicit physical coordinates even when the user omits quotes.
# Match the whole request so a comparison or a qualifier is never dropped.
_TABLE_REQUEST = re.compile(
    r'(?:(?P<title>[^\n]{1,200}?)\s+)?(?P<page>[1-9][0-9]{0,5})\s*(?:쪽|페이지)(?:의)?\s*'
    r'(?:표(?:에서|의)?\s+)?(?P<row>[^\n]{1,160}?)\s*행(?:의)?\s+'
    r'(?P<column>[^\n]{1,160}?)\s*열(?:의|에)?\s+'
    r'(?:원문\s*표시값|표시된\s*값|적힌\s*값)(?:을|이|은)?\s*'
    r'(?:알려\s*(?:줘|주세요)|보여\s*(?:줘|주세요)|뭐야|얼마(?:야|인가요))?[.!?\s]*'
)
_INSTRUCTIONS = '보고서 제목과 물리 쪽, 따옴표로 묶은 행·열 이름을 적어 주세요.'
DISPLAYED_ONLY_NOTE = "원문 표기입니다. 단위, 집계 조건과 계산 적격성은 확인하지 않았습니다."


def display_notice(cell):
    if "forecast_period_basis_unverified" in cell.get("limitations", ()):
        return ("전망의 원문 표시값과 괄호 안 수정폭입니다. 달력·회계 기간 기준을 확인하지 못해 "
                "업무 수치나 계산 피연산자로 확정하지 않았습니다.")
    return DISPLAYED_ONLY_NOTE


def _text(value):
    return " ".join(value.split()).casefold()


def observations(document, version, locator, native):
    batch = batch_for(native, locator.kind)
    for item in batch.cells:
        identity = item.display_id(document, version, locator)
        if identity is None:
            continue
        label, original_label = observation_row_label(item)
        # Older original-value screens read the flat notes list. Keep its
        # original wording while exposing the typed declarations alongside it.
        notes = [{"label": "unit", "text": note.text} for note in item.unit]
        notes.extend({"label": note.marker or "condition", "text": note.text}
                     for note in (*item.scope, *item.footnotes, *item.exceptions))
        yield {
            **item.model_dump(mode="json", exclude_none=True, exclude_defaults=True),
            "source_cell_id": identity, "row_label": label, "header": " / ".join(item.column_path),
            "parser": batch.parser, "displayed_only": True,
            **({"notes": notes} if notes else {}),
            **({"raw_row_label": original_label} if original_label is not None else {}),
            **({"coordinate_space": "pdf_points_top_left"} if locator.kind == "page" else {}),
        }


def _consistent_reading(cells):
    return len({" ".join(cell["raw"].split()) for cell in cells}) == 1


def resolve(source, native, identity):
    locator = Locator(source["kind"], source["number"], source["printed_label"])
    cells = [cell for cell in observations(source["document_id"], source["version"], locator, native)
             if cell["source_cell_id"] == identity]
    if _consistent_reading(cells):
        return cells[0]
    return None


def _physical_cells(allowed, documents, number, kind):
    cells_by_id = {}
    for row in allowed:
        if row.document_id not in documents or (row.locator.kind, row.locator.number) != (kind, number):
            continue
        for cell in observations(row.document_id, row.version, row.locator, row.native or {}):
            cells_by_id.setdefault(cell["source_cell_id"], []).append((row, cell))
    return cells_by_id


def discover(allowed, document, number, kind):
    cells = _physical_cells(allowed, {document}, number, kind)
    for readings in cells.values():
        if _consistent_reading(cell for _, cell in readings):
            yield readings[0]


def locate(allowed, documents, number, row_label=None, column_header=None, *, kind="page",
           table=None, source_cell_id=None):
    spans = [row for row in allowed if row.document_id in documents
             and (row.locator.kind, row.locator.number) == (kind, number)]
    cells_by_id = _physical_cells(spans, documents, number, kind)
    wanted = (_text(row_label), _text(column_header)) if row_label and column_header else None
    matching_ids = [
        key for key, readings in cells_by_id.items()
        if (source_cell_id is None or key == source_cell_id) and any(
            (table is None or cell.get("table") == table)
            and (wanted is None or (_text(cell["row_label"]), _text(cell["header"])) == wanted)
            for _, cell in readings)
    ]
    if len(matching_ids) > 1:
        return None, ("conflict", "같은 이름의 셀이 여러 곳에 있습니다. 표를 구별해 주세요.")
    if not matching_ids:
        if spans and not any(batch_for(row.native or {}, kind).cells for row in spans):
            return None, ("insufficient_evidence", "지정한 위치에서 조회할 수 있는 원문 표 또는 차트 구조를 확보하지 못했습니다.")
        return None, ("insufficient_evidence", "지정한 위치에서 행·열과 표시값을 함께 확인하지 못했습니다.")
    matches = cells_by_id[matching_ids[0]]
    if not _consistent_reading(cell for _, cell in matches):
        return None, ("conflict", "같은 원본 셀의 표시값 기록이 서로 다릅니다.")
    # Select the same first representation that resolve will use for this evidence ID.
    return matches[0], None


def present(row, cell, labels, marker):
    locator = readers.locator_of(row) | {"observation": cell}
    source = dict(marker=marker, evidence_id=row.evidence_id, document_id=row.document_id,
                  version=row.version, locator=locator, label=labels.get(row.document_id, row.document_id),
                  source_cell_id=cell["source_cell_id"],
                  found_by="original_display", context_only=True, excerpt="")
    observation = {key: source[key] for key in ("marker", "source_cell_id", "evidence_id", "document_id", "version", "locator")}
    label = " / ".join(value for value in (cell["row_label"], cell["header"]) if value)
    prefix = f"원문 표시값 · {label}" if label else "원문 표시값"
    return source, observation, f'{prefix}: {cell["raw"]} [{marker}]'


def _unquote(value):
    value = value.strip()
    return value[1:-1] if (value[:1], value[-1:]) in {('"', '"'), ("“", "”"), ("'", "'")} else value


def prepare(question, allowed, labels, recheck):
    match = _TABLE_REQUEST.fullmatch(question.strip())
    if match is None and not _INTENT.search(question):
        return None
    packet = dict(question_contract="displayed_value", status="insufficient",
                  contract_description="원문 표에 표시된 값과 물리 위치를 확인합니다.",
                  slots=[], facts=[], calculations=[], calculation_refusals=[], conflicts=[],
                  vintages=[], limitations=[], sources=[], retrieval_log=[], targeted_queries=[],
                  explanations=[], summary=[], observations=[])
    if match is None:
        match = _REQUEST.fullmatch(question.strip())
    if match is None:
        packet["limitations"].append({"status": "clarification_needed", "note": _INSTRUCTIONS})
        return packet
    title = _text(match["title"] or "")
    docs = {row.document_id for row in allowed if row.locator.kind == "page"}
    if title and title != "pdf":
        # Browser uploads default to the file stem, while API clients can
        # retain the suffix. A collision still needs explicit document scope.
        stem = title.removesuffix(".pdf")
        names = {stem, stem + ".pdf"} if stem else {title}
        docs = {doc for doc in docs if doc in labels and _text(labels[doc]) in names}
    if len(docs) > 1:
        packet["limitations"].append({"status": "clarification_needed", "note": "표를 확인할 PDF 한 건을 선택해 주세요."})
        return packet
    found, issue = locate(allowed, docs, int(match["page"]), _unquote(match["row"]), _unquote(match["column"]))
    if issue:
        status, note = issue
        packet["limitations"].append({
            "status": "clarification_needed" if status == "conflict" else "missing",
            "note": note,
        })
        return packet
    row, cell = found
    recheck((row,))
    source, observation, line = present(row, cell, labels, "S1")
    packet.update(status="answered", sources=[source], summary=[line], observations=[observation])
    packet["limitations"].append({"status": "displayed_only", "note": display_notice(cell)})
    return packet
