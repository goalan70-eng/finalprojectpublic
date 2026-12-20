"""Final checks shared by planned and direct readers over already authorized text."""
import re

from . import annual_comparison, claim_bindings, claim_causes, comparison_evidence, fact_answers, guest_figures
from .fact_evidence import Unverified
from .measurements import normalize_quantity


def _table_conflict(shelf, question, summary, valid):
    """Reuse the report lookup's native cell/period/status rules for direct factual claims."""
    rows = {q["evidence_id"]: shelf.read[q["evidence_id"]] for q in valid if q["evidence_id"] in shelf.read}
    if not any(row.native for row in rows.values()) or not re.search(r"\d", summary):
        return False
    from .domain import structured_query

    facts, conflicts = structured_query.reconcile_source_cells(structured_query.stored_facts(rows.values()))
    if not facts:
        return False
    labels = {row.document_id: shelf.labels.get(row.document_id, "") for row in rows.values()}
    operations = structured_query.plan(question, facts, labels)
    if not operations or len(operations) != 1 or operations[0].kind != "lookup":
        return False
    claims = guest_figures.quantities(summary)
    for target in operations[0].targets:
        selected, problem, _ = structured_query.select(target, facts, conflicts)
        if problem:
            return True
        # The exact row still has to be quoted. A different value in a nearby
        # column, or another row on the same page, cannot prove the result.
        if not any(_cell_cited(fact, valid) for fact in selected):
            return True
        cell = selected[0].cell
        expected = normalize_quantity(cell.raw.replace(",", ""), row_unit=cell.raw_unit)
        if expected:
            if claims and (expected.unit, expected.amount) not in claims:
                return True
            if not claims and not _has_value(summary, cell.raw):
                return True
    return False


def _has_value(text, raw):
    value = raw.replace(",", "").strip()
    return bool(re.search(rf"(?<![\d.+\-]){re.escape(value)}(?!\d|\.\d)", text.replace(",", "")))


def _cell_cited(fact, valid):
    return any(q["evidence_id"] == fact.evidence.evidence_id and _has_value(q["text"], fact.cell.raw)
               for q in valid)


def validate(shelf, question, output, valid, review=None, *, checked=None, preserved=None):
    """Only this submission's checked operands may produce a calculated answer."""
    if output.get("program_summary") or output["status"] not in ("answer", "partial"):
        return []
    request = output.get("facts")
    if request and checked is None and (not valid or len(valid) != len(output["quotes"])):
        return [dict(kind="quote", ref="", detail="인용문 일부가 저장된 원문과 일치하지 않았습니다.",
                     note="순번을 바꾸지 말고 각 값의 원문 전체 문장을 인용하세요.")]
    claims = output.get("claims", ())
    if claims:
        # Do not renumber after quote filtering. References are local to one submission.
        used = {i for claim in claims for i in claim.sources}
        if len(valid) != len(output["quotes"]) or used != set(range(len(valid))):
            return [dict(kind="quote", ref="", note="각 문장에 해당하는 원문 인용 순번을 연결하고 쓰지 않은 인용은 빼세요.")]
    if review:
        flags = review.flags(shelf, output, valid)
        if flags or output.get("program_summary"):
            return flags
    if not valid and not (request and preserved is not None and preserved.count > 0):
        if request and checked is not None:
            res = fact_answers.evaluate_independent(
                shelf, question, request, checked, review, output["status"], preserved=preserved)
            kind = res.hold_kind if res.hold_kind in (
                "unit", "period", "source", "quote", "coverage", "revision", "calculation",
                "mismatch", "figures", "meaning", "subject", "basis", "direction",
            ) else "figures"
            return [dict(kind=kind, ref="", detail=res.hold_detail, note=res.repair_note or res.hold_detail)]
        return []
    if calculation := output.get("verified_calculation"):
        output["quotes"].extend(calculation.citations(valid))
        output["summary"] = calculation.render(output["summary"])
        output["calculated"] = True
        if request:
            output["program_summary"] = True
        return []
    if request:
        quote_list = checked if checked is not None else valid
        res = fact_answers.evaluate_independent(
            shelf, question, request, quote_list, review, output["status"], preserved=preserved)
        if res.status in ("answer", "partial") and res.kept_quotes:
            kept_list = list(res.kept_quotes)
            if _table_conflict(shelf, question, res.summary, kept_list):
                return [dict(kind="figures", ref="",
                             detail="표에서 질문한 기간·항목의 원본 셀과 단위가 일치하지 않습니다.",
                             note="표에서 질문한 기간·항목의 원본 셀과 단위를 확인하세요.")]
            output["quotes"] = [dict(ref=q["ref"], text=q["text"]) for q in kept_list]
            output.update(status=res.status, summary=res.summary, calculated=res.calculated, program_summary=True)
            if res.preserved is not None:
                output["verified_state"] = res.preserved
            output["verification_progress"] = (
                res.preserved.count if res.preserved else 0, res.failed_count, res.error_signature
            )
            if res.repair_note:
                output["coverage_repair"] = res.repair_note
                output["coverage_repair_kind"] = res.repair_kind
            return []
        kind = res.hold_kind if res.hold_kind in (
            "unit", "period", "source", "quote", "coverage", "revision", "calculation",
            "mismatch", "figures", "meaning", "subject", "basis", "direction",
        ) else "figures"
        output["verification_progress"] = (0, res.failed_count, res.error_signature)
        return [dict(kind=kind, ref="", detail=res.hold_detail, note=res.repair_note or res.hold_detail)]
    for claim in claims:
        evidence = [valid[i] for i in claim.sources]
        if claim_bindings.wrong_source(claim.text, evidence, valid):
            return [dict(kind="quote", ref="", note="각 수치의 대상과 인용 순번을 확인하세요. 값이 같아도 대상이 다를 수 있습니다.")]
        if claim.kind == "comparison" and len({q["document_id"] for q in evidence}) < 2 and review:
            return [dict(kind="coverage", ref="", note="비교 문장에는 비교한 모든 문서의 인용 순번을 함께 넣으세요.")]
        flags = text_flags(question, claim.text, evidence, kind=claim.kind)
        if flags:
            return flags
    if _table_conflict(shelf, question, output["summary"], valid):
        return [dict(kind="figures", ref="", detail="질문에 해당하는 표의 값을 확인하지 못했습니다.",
                     note="요청한 기간·항목과 실적 구분에 맞는 표의 값과 해당 행을 확인한 뒤 인용하세요.")]
    return text_flags(question, output["summary"], valid, inline_only=not shelf.planned)


def text_flags(question, summary, valid, *, inline_only=False, kind=None):
    summary = claim_bindings.checked_prose(question, summary, valid)
    gaps = claim_bindings.check_values(question, summary, valid, whole=kind is None) if summary is not None else None
    if gaps is None or claim_bindings.unsupported_prose(question, summary, valid, kind):
        return [dict(kind="figures", ref="", note=(
            "답변의 대상별 수치나 비교 방향을 확인하세요. 같은 기간과 지표의 값만 비교하고 "
            "각 대상의 이름과 수치를 함께 인용하세요. 확인할 수 없으면 비교를 보류하세요."))]
    flags = guest_figures.claim_flags(question, summary, valid, inline_only=inline_only, verified_gaps=gaps, kind=kind)
    if not flags and claim_causes.unsupported(question, summary, valid, declared=kind == "cause"):
        flags.append(dict(kind="meaning", ref="", detail="인용한 원문에서 해당 원인과 결과의 관계를 확인하지 못했습니다.",
                          note="해당 원인과 결과가 연결된 원문을 함께 인용하고, 원인이 명시되지 않았다면 보류하세요."))
    return flags


def check_cards(shelf, cards, summary):
    """Keep useful links even if the explanation must be replaced. Do not consult unseen page text."""
    def unsupported(text, excerpts):
        # Virtual page references are formatted by the UI. Do not treat them as data.
        claim = re.sub(r"\bD\d{3,}(?::p\d+)?", "", text)
        if text_flags("", claim, excerpts):
            return True
        years = set(re.findall(r"(?<!\d)(?:19|20)\d{2}(?=\s*년)", claim))
        return not years <= set(re.findall(r"(?<!\d)(?:19|20)\d{2}(?!\d)", " ".join(q["text"] for q in excerpts)))

    all_excerpts = []
    for card in cards:
        excerpts = []
        for page in card["pages"]:
            key = page["evidence_id"]
            body = shelf.delivered.get(key)
            texts = (body,) if body else shelf.previews.get(key, ())
            excerpts.extend(dict(document_id=card["document_id"], text=text) for text in texts)
        all_excerpts.extend(excerpts)
        if not card["reason"] or unsupported(card["reason"], excerpts):
            card["reason"] = "관련 내용을 원문에서 확인할 수 있습니다."
    if unsupported(summary, all_excerpts):
        return f"관련 보고서 {len(cards)}개를 찾았습니다."
    return summary


def direct(shelf, question, output, checked):
    """Direct readers have no selection plan. Never read extra pages or expand their scope."""
    from .reading_text import MIN_QUOTE
    if output["status"] not in ("answer", "partial") or shelf.looked:
        return []
    valid = [q for q in checked if q["match"] in ("exact", "spacing")
             and len("".join(q["text"].split())) >= MIN_QUOTE and q["evidence_id"] in shelf.read]
    review = None
    if annual_comparison.requests_math(question):
        docs = tuple(doc for doc in shelf.tag_of if annual_comparison.named_company(question, shelf, doc))
        if len(docs) == 2 and len(comparison_evidence.named_targets(shelf, question, docs)) == 2:
            primary = {}
            for q in valid:
                primary.setdefault(q["document_id"], q["locator"]["number"])
            if set(primary) != set(docs):
                return [dict(kind="coverage", ref="", note="질문에 나온 두 대상의 원문을 직접 읽고 인용하세요.")]
            review = comparison_evidence.Review(docs)
            review.inspect(shelf, question, primary)
    return validate(shelf, question, output, valid, review)
