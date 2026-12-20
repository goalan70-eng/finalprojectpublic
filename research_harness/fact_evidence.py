"""Resolve proposed fields against the delivered, cited sentence before using any of its values."""

from dataclasses import dataclass, replace
import re

from . import annual_comparison
from .fact_passages import (
    _numeric,
    _paired_lookup,
    _quoted_count,
    _slide_row,
    _textual,
    has_scenario_claim as has_scenario_claim,
    heading_year,
    reported_scenario as reported_scenario,
    scenario_targets as scenario_targets,
)
from .fact_sources import (
    _EXAMPLE as _EXAMPLE,
    _REVOKED as _REVOKED,
    _fits as _fits,
    _label,
    _measure as _measure,
    _period,
    _quoted,
    _same_series as _same_series,
    _sentences,
    _YEAR,
    bases as bases,
    check_excerpt,
    check_precedence as check_precedence,
    compact as compact,
    delivered_text,
    names_another_subject,
    names_subject,
    Observation as Observation,
    possessive,
    quoted_english_series as quoted_english_series,
    Reported as Reported,
    Unverified,
)
from .fact_tables import (
    _ROW_HEAD as _ROW_HEAD,
    _TABLE_UNIT,
    _norm_table_unit,
    _parse_table_header as _parse_table_header,
    _table_numeric,
)


def resolve(shelf, request, quotes, question=""):
    evidence = [_quoted(shelf, q, question) for q in quotes]
    items = request.operands
    if request.operation == "lookup":
        for i, lines in enumerate(evidence):
            if row := _slide_row(shelf, quotes[i], lines):
                evidence[i] = [row]
        items = _paired_lookup(items, evidence)
    result = []
    for item in items:
        doc = quotes[item.source]["document_id"]
        lines = evidence[item.source]
        if item.unit and (request.operation != "lookup" or re.search(r"\d", item.value)):
            found = {v for line in lines for v in _numeric(item, line, doc)}
            if not found:
                body = delivered_text(shelf, quotes[item.source])
                found = set(_table_numeric(item, lines, doc, body))
            if not found and request.operation == "summarize":
                found = {v for line in lines for v in _quoted_count(item, line, doc)}
        else:
            body = delivered_text(shelf, quotes[item.source]) if item.period else ""
            found = {v for line in lines for v in _textual(item, line, doc, heading_year(body, line))}
        if len(found) != 1:
            raise Unverified("각 값의 대상, 항목, 기간, 단위가 같은 인용문에서 확인되는지 점검하세요. "
                             "한 인용에 여러 문장이 있으면 해당 문장만 따로 인용하세요.")
        observation = found.pop()
        if observation in result:
            raise Unverified("같은 인용에서 같은 값을 중복해 사용하지 마세요.")
        result.append(observation)
    return result


@dataclass(frozen=True)
class ItemFailure:
    """Constant user-safe diagnosis of one failed operand (never repeats rejected model text)."""
    index: int
    code: str
    detail: str
    repair: str
    label: str = ""


@dataclass(frozen=True)
class UncertainExcerpt:
    """Verified verbatim passage whose local sentence lacks one requested qualifier (never calculated)."""
    document: str
    quote_index: int
    sentence: str
    limit: str
    label: str = ""


def classify_unverified(message):
    """Map an Unverified validation message to a specific constant (code, user-facing detail)."""
    text = str(message)
    if "정정" in text or "철회" in text or "폐기" in text or "무효" in text or "예시" in text or "최신" in text:
        return "revision", "정정·폐기·무효·철회 표시가 있거나 더 최근 기록이 있어 확정 수치를 확인하지 못했습니다."
    if "방향" in text or "반대" in text:
        return "direction", "증가·감소 방향이 원문 수치와 일치하지 않아 차단했습니다."
    if "대상, 항목, 기간, 단위" in text:
        return "figures", "원문에서 대상·항목·기간·단위가 함께 확인되는 수치를 확정하지 못했습니다."
    if "연결" in text or "별도" in text or "회계 기준" in text:
        return "basis", "요청한 회계 기준(연결·별도)과 일치하지 않거나 기준이 혼용되어 차단했습니다."
    if "기간" in text or "시점" in text or "연도" in text or "연속된 두 시점" in text:
        return "period", "질문한 기간(연도·분기·월)에 해당하는 원문 수치를 확인하지 못했습니다."
    if "단위" in text:
        return "unit", "수치의 단위가 원문 표·문장의 단위 표기와 일치하지 않습니다."
    if "대상" in text and ("지표" not in text or "직접 등장" in text or "두 대상" in text or "승인 여부" in text):
        return "subject", "질문에 명시한 대상이 원문 문장에서 직접 확인되지 않았습니다."
    if "지표" in text or "항목" in text or "집단" in text:
        return "metric", "질문한 항목·지표와 일치하는 원문 근거를 확인하지 못했습니다."
    if "비교" in text or "순위" in text or "가정" in text or "증감" in text:
        return "calculation", "비교·계산 대상의 기준·단위·시점 또는 실적/전망 구분이 일치하지 않아 보류했습니다."
    if "인용문" in text or "한 문장이나 표의 한 행" in text:
        return "mismatch", "인용문이 원문의 완전한 문장이나 표의 행과 일치하지 않았습니다."
    return "figures", "원문에서 대상·항목·기간·단위가 모두 확인되는 수치를 확정하지 못했습니다."


def _diagnose_item_failure(item, lines, doc, body):
    """Identify the specific dimension (unit / period / subject / metric / table) that blocked one item."""
    if item.unit and re.search(r"\d", item.value):
        # Probe whether relaxing period alone yields a match to pinpoint a period mismatch.
        if (any(True for line in lines for _ in _numeric(replace(item, period=""), line, doc))
                or any(True for _ in _table_numeric(replace(item, period=""), lines, doc, body))):
            return ("period",
                    "질문한 기간(연도·분기·월)에 해당하는 원문 수치를 확인하지 못했습니다.",
                    "기간(연도·분기·월)이 원문 문장 또는 표 열 제목과 일치하는지 확인해 다시 제출하세요.")
        # Check declared table unit mismatch specifically.
        declared = []
        for src in (lines, list(_sentences(body)) if body else ()):
            for line in src:
                for m in _TABLE_UNIT.finditer(line):
                    _, norm = _norm_table_unit(m[1])
                    if norm:
                        declared.append(norm)
            if declared:
                break
        if declared:
            _, item_norm = _norm_table_unit(item.unit)
            if not item_norm or all((item_norm.unit, item_norm.scale) != (n.unit, n.scale) for n in declared):
                return ("unit",
                        "제출된 단위가 원문 표에 명시된 단위와 일치하지 않습니다.",
                        "표 상단의 단위 표기(예: 십억원, 억원, %) 그대로 unit을 맞춰 다시 제출하세요.")
        if item.subject and all(_label(item.subject, line) is None for line in lines):
            return ("subject",
                    "질문에 명시한 대상이 인용한 원문 문장에서 직접 확인되지 않았습니다.",
                    "대상명이 원문 문장에 직접 없으면 subject를 비워 두고, 다른 대상 문장을 인용하지 마세요.")
    return ("figures",
            "원문에서 대상·항목·기간·단위가 함께 확인되는 값을 확정하지 못했습니다.",
            "해당 항목의 원문 문장 또는 표의 행을 그대로 인용하고 항목명·기간·단위를 원문과 대조해 다시 제출하세요.")


def resolve_item(shelf, item, quote, operation, question=""):
    """Independently verify one (operand, checked_quote) pair. Returns (Observation, None) or (None, ItemFailure)."""
    label = item.metric or item.subject or f"항목 {item.source + 1}"
    if quote is None or quote.get("match") == "not_read":
        return None, ItemFailure(
            item.source, "source",
            "원문 본문을 열람하지 않은 페이지가 출처에 포함되었습니다.",
            "해당 쪽을 read_pages로 읽은 뒤 인용하세요.", label)
    if quote.get("match") not in ("exact", "spacing") or len("".join(quote.get("text", "").split())) < 6:
        return None, ItemFailure(
            item.source, "mismatch",
            "인용문 일부가 저장된 원문과 일치하지 않았습니다.",
            "줄을 건너뛰거나 수정하지 말고 원문 문장 또는 표 한 행을 연속 그대로 인용하세요.", label)
    try:
        lines = _quoted(shelf, quote, question)
    except Unverified as err:
        code, detail = classify_unverified(err)
        return None, ItemFailure(item.source, code, detail, str(err), label)
    if operation == "lookup":
        if row := _slide_row(shelf, quote, lines):
            lines = [row]
    doc = quote["document_id"]
    body = delivered_text(shelf, quote)
    if item.unit and (operation != "lookup" or re.search(r"\d", item.value)):
        found = {v for line in lines for v in _numeric(item, line, doc)}
        if not found:
            found = set(_table_numeric(item, lines, doc, body))
        if not found and operation == "summarize":
            found = {v for line in lines for v in _quoted_count(item, line, doc)}
    else:
        found = {v for line in lines for v in _textual(item, line, doc, heading_year(body, line) if item.period else "")}
    if len(found) == 1:
        return found.pop(), None
    code, detail, repair = _diagnose_item_failure(item, lines, doc, body)
    return None, ItemFailure(item.source, code, detail, repair, label)


def try_uncertain_excerpt(shelf, item, quote, question, operation, *, years=(), periods=()):
    """Preserve a verified verbatim passage with an explicit limitation ONLY when safe.

    Never fires for arithmetic/comparison/ranking/change/status/cause, wrong entity,
    wrong/conflicting year or period, financial-amount period bypass, or any revoked/example document.
    """
    if (operation not in ("lookup", "summarize")
            or not quote or quote.get("match") not in ("exact", "spacing")
            or re.search(r"비교|계산|차이|차액|격차|순위|상위|하위|더\s*(?:많|적|높|낮)|전년|전월|증감|승인|정정|최신", question)):
        return None
    try:
        lines = _quoted(shelf, quote, question)
        check_excerpt(shelf, [quote], [item])
    except Unverified:
        return None
    if not lines:
        return None
    doc = quote["document_id"]
    body = delivered_text(shelf, quote)
    # Reject if the submitted operand itself declares a conflicting year or period.
    item_year, item_part = _period(item.period)
    if (years and item_year and item_year not in years) or (periods and item_part and item_part not in periods):
        return None
    # Require the value itself to be genuinely bound in this sentence when period is relaxed.
    relaxed = replace(item, period="")
    if item.unit and re.search(r"\d", item.value):
        bound = {v for line in lines for v in _numeric(relaxed, line, doc)}
        if not bound:
            bound = set(_table_numeric(relaxed, lines, doc, body))
    else:
        bound = {v for line in lines for v in _textual(relaxed, line, doc, "")}
    if len(bound) != 1:
        return None
    obs = bound.pop()
    if annual_comparison.metrics(question) and annual_comparison.amounts(obs.sentence):
        return None
    # Reject any conflicting year or quarter/month in the sentence.
    obs_year, obs_part = obs.period
    sent_years = set(_YEAR.findall(annual_comparison.without_filing_dates(obs.sentence)))
    if years and ((obs_year and obs_year not in years) or (sent_years and not sent_years & set(years))):
        return None
    if periods and obs_part and obs_part not in periods:
        return None
    # Reject wrong subject if question specifies a possessive entity.
    owner = possessive(question)
    if owner and not names_subject(obs, owner[1]) and names_another_subject(owner[1], obs.sentence):
        return None
    # Only emit as uncertain when the sentence merely omits the requested year, and that year
    # actually appears in this authorized document (e.g. on the same page or cover/section).
    if years and not obs_year and not sent_years:
        doc_has_year = any(any(y in p.text for y in years) for p in shelf.pages.get(doc, {}).values())
        if doc_has_year:
            return UncertainExcerpt(
                document=doc,
                quote_index=item.source,
                sentence=obs.sentence,
                limit="해당 원문 문장에는 기준 연도가 직접 표기되어 있지 않아 원문 발췌와 한계로 표시합니다.",
                label=obs.metric or item.metric or "",
            )
    return None
