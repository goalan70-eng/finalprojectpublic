"""Essential, high-signal verification rules shared across text and visual reading.

Policy (6 core rules only):
1. Missing subset of items   -> allow partial answers (preserve verified items).
2. Company/region/entity     -> strictly block mismatches.
3. Year/quarter/half-year    -> strictly block mismatches; a missing subset of explicitly
   requested years is a completeness gap (``period_incomplete``) that earns one supplement
   turn and then downgrades to partial naming the missing years, never a silent answer.
   Values bound to requested years must occur in the cited quotes (directly or after unit
   normalization) else ``unverified_value`` removes just those clauses as partial.
4. Consolidated vs separate  -> strictly block basis mixing or mismatches.
5. Increase/decrease sign    -> strictly block direction contradictions.
6. Amended/withdrawn/invalid -> strictly verify and block revoked/invalid sources.
"""

from __future__ import annotations

import re
from typing import Iterable

from . import rate_evidence
from .value_checks import (
    CLAUSE_SPLIT_RE,
    extract_metrics as extract_metrics,
    remove_unverified_clauses as remove_unverified_clauses,
    unverified_values,
    value_tokens,
    without_calendar_days,
    year_binding_clauses as year_binding_clauses,
    year_value_bindings as year_value_bindings,
)
from .verification_numbers import (
    check_direction_contradictions as check_direction_contradictions,
    direction_flags as direction_flags,
    number_integrity_flags as number_integrity_flags,
    table_column_arithmetic_flags as table_column_arithmetic_flags,
)
from .verification_scope import (
    _ANNUAL_GRAIN_RE,
    _CANON_KO_LABEL,
    _COMPANY_CANONS,
    _COMPILED_ENTITIES as _COMPILED_ENTITIES,
    _entities_compatible,
    _ENTITY_GROUPS as _ENTITY_GROUPS,
    _POWERTRAIN_CANONS,
    _QOQ_HINT_RE,
    _REGION_CANONS,
    _strip_cancelled_clauses,
    _strip_report_publisher_prefix,
    _SUBANNUAL_GRAIN_RE,
    _YOY_HINT_RE,
    canonical_entity as canonical_entity,
    check_basis_conflict as check_basis_conflict,
    check_entity_mismatch as check_entity_mismatch,
    check_period_mismatch as check_period_mismatch,
    compact as compact,
    ConversationSlots,
    extract_accounting_basis,
    extract_known_entities,
    extract_periods,
    extract_question_slots as extract_question_slots,
    format_inherited_context as format_inherited_context,
    PeriodSet as PeriodSet,
    release_dates,
    resolve_conversation_slots as resolve_conversation_slots,
    single_accounting_basis as single_accounting_basis,
    strip_edition_dates as strip_edition_dates,
)


def trim_partial_summary(body: str, suffix: str, max_len: int) -> str:
    """Trim a verified partial body safely so missing-item answers are never discarded."""
    reserve = len(suffix) + 16
    budget = max(80, max_len - reserve)
    if len(body) <= budget:
        return body
    return body[:budget].rstrip() + "…(일부 생략)"


_REGIONAL_BREAKDOWN_RE = re.compile(
    r"\b(?:by\s+region|regional\s+(?:results?|operating|breakdown|performance)|geographic\s+segment|"
    r"operating\s+income\s+by\s+region|segment\s+information)\b|"
    r"지역별|부문별|권역별",
    re.I,
)
_RANKING_CLAIM_RE = re.compile(
    r"(?:더\s*(?:높습니다|높다|높음|높은|낮습니다|낮다|큽니다|크다|많습니다|많다|성장했습니다|성장했다))|"
    r"(?:앞섭니다|앞선다|우위입니다|우위에|1위입니다|1위이다|가장\s*(?:높습니다|높다|큽니다|크다))",
    re.I,
)
_RANKING_DECLINE_RE = re.compile(
    r"(?:비교|순위|판단|단정|결론|계산)[^\n.!?]{0,24}(?:보류|어렵|불가|할 수 없|하지 않|매기지 않|삼가|제외)|"
    r"직접\s*비교[^\n.!?]{0,16}(?:어렵|불가|할 수 없|보류)",
    re.I,
)


def _locate_quote_span(page: str, needle: str) -> tuple[int, int] | None:
    """Find the span of `needle` inside `page`, tolerating whitespace differences."""
    if not page or not needle:
        return None
    pos = page.find(needle)
    if pos >= 0:
        return pos, pos + len(needle)
    stripped = " ".join(needle.split())
    if not stripped:
        return None
    parts = [re.escape(tok) for tok in stripped.split(" ")]
    m = re.search(r"\s+".join(parts), page)
    if m:
        return m.start(), m.end()
    return None


def _quote_surrounding_context(page: str, needle: str) -> tuple[str, str, int]:
    """Return `(before_ctx, after_ctx, occurrences)` around `needle` on `page`."""
    if not page or not needle:
        return "", "", 0
    occ = page.count(needle)
    span = _locate_quote_span(page, needle)
    if span is None:
        return "", "", occ
    start, end = span
    before = page[max(0, start - 260):start]
    after = page[end:min(len(page), end + 120)]
    return before, after, max(1, occ)


def _is_bare_numeric_quote(text: str) -> bool:
    """True when a quote carries only numbers/brackets/punctuation with < 2 alphabetic/Hangul chars."""
    letters = re.findall(r"[가-힣A-Za-z]", text or "")
    return len(letters) < 2


def region_source_flags(shelf, slots, summary, valid, *, explicit_only=False):
    """Check the region of numeric answers even when the reply omits the country's name."""
    if not slots or len(slots.regions) != 1 or not valid or not re.search(r"\d", summary):
        return []
    target = next(iter(slots.regions))
    for quote in valid:
        row = shelf.row(quote["ref"])
        if row is None:
            return []
        regions = extract_known_entities(quote["text"]) & _REGION_CANONS
        if explicit_only and regions:
            # Another place mentioned in a list or comparison is not proof of a
            # scope change. Use only the excerpt already delivered to the reader.
            context = shelf.delivered.get(row.evidence_id, "")
            regions |= extract_known_entities(context) & _REGION_CANONS
        if not regions:
            if explicit_only and not _is_bare_numeric_quote(quote["text"]):
                return []
            # A statistical table may state its geographic scope only on the cover.
            cover = shelf.pages[row.document_id].get(1)
            if cover is None or cover.version != row.version:
                return []
            shelf.recheck((cover,))
            shelf.depends[cover.evidence_id] = cover
            context = shelf.delivered.get(row.evidence_id, "")
            regions = extract_known_entities(context) & _REGION_CANONS
            if not regions:
                regions = extract_known_entities(cover.text) & _REGION_CANONS
        if not regions or (explicit_only and len(regions) != 1) or any(
                _entities_compatible(target, region) for region in regions):
            return []
    return [dict(kind="subject", ref=valid[0]["ref"],
                 detail="인용한 수치의 지역이 질문에서 지정한 지역과 다릅니다.",
                 note="요청한 지역의 수치를 확인할 수 있는 원문을 인용하세요. 없으면 답변을 보류하세요.")]


def entity_flags(
    question: str,
    summary: str,
    quotes: list[dict],
    page_text=None,
    slots: ConversationSlots | None = None,
) -> list[dict]:
    """Free-text path guard: block entity substitution AND regional numbers used as company-wide totals (F1)."""
    if not quotes or not summary:
        return []
    eff_q = slots.effective_question if slots is not None else question
    q_entities = extract_known_entities(_strip_report_publisher_prefix(eff_q))
    if slots is not None:
        q_entities = q_entities | set(slots.companies) | set(slots.regions)
    requested_regions = (
        set(slots.regions)
        if slots is not None
        else (q_entities & _REGION_CANONS)
    )
    requested_companies = (
        set(slots.companies)
        if slots is not None
        else (q_entities & _COMPANY_CANONS)
    )

    # A region in a quote does not contradict a company. A different company
    # still matters when a short numeric answer omits the company's name.
    quote_entities = extract_known_entities(" ".join(q.get("text", "") for q in quotes))
    for requested, category in ((requested_companies, _COMPANY_CANONS),
                                (requested_regions, _REGION_CANONS),
                                (q_entities & _POWERTRAIN_CANONS, _POWERTRAIN_CANONS)):
        mentioned = quote_entities & category
        if len(requested) != 1 or not mentioned:
            continue
        target = next(iter(requested))
        if any(_entities_compatible(target, other) for other in mentioned):
            continue
        if re.search(r"\d", summary) or target in extract_known_entities(summary):
            return [{
                "kind": "subject",
                "ref": quotes[0].get("ref", "").strip(),
                "detail": "질문한 기업·지역·대상과 인용한 원문의 대상이 일치하지 않습니다.",
                "note": "질문에서 요청한 기업·지역·대상이 직접 확인되는 원문을 인용하세요. 다른 대상의 수치로 대체할 수 없습니다.",
            }]

    # Guard B (F1): Regional / geographic breakdown value masquerading as company-wide metric!
    # Applies to single-company, multi-company comparison, AND table/follow-up turns whenever
    # the user asked for company-wide data (no specific region requested).
    if page_text is not None and not requested_regions:
        summary_regions = extract_known_entities(summary) & _REGION_CANONS
        for q in quotes:
            ref = (q.get("ref") or "").strip()
            qtext = (q.get("text") or "").strip()
            if not ref or not qtext:
                continue
            page = page_text(ref) or ""
            if not page:
                continue
            before, after, occ = _quote_surrounding_context(page, qtext)
            top_header = "\n".join(line.strip() for line in page.splitlines()[:4] if line.strip())[:240]
            local_ctx = f"{before}\n{qtext}\n{after}"
            ctx_regions = extract_known_entities(local_ctx) & _REGION_CANONS
            is_regional_page = bool(_REGIONAL_BREAKDOWN_RE.search(f"{top_header}\n{before}"))
            if not (is_regional_page and (ctx_regions or _is_bare_numeric_quote(qtext))):
                # Even without explicit 'by Region' header, a bare numeric quote immediately preceded
                # by a region label (e.g. "Japan\n... [14.5%] [10.6%]") is a regional figure.
                near_before = before[-120:] if before else ""
                near_regions = extract_known_entities(near_before) & _REGION_CANONS
                if not (_is_bare_numeric_quote(qtext) and near_regions):
                    continue
                ctx_regions = near_regions
            # Allow only if the summary explicitly scopes the number to that region (e.g., "일본 지역 10.6%")
            if ctx_regions and (ctx_regions & summary_regions):
                continue
            # Verify that at least one number from this regional quote actually leaked into summary
            q_nums = [m.group(0) for m in re.finditer(r"\d+(?:,\d{3})*(?:\.\d+)?", qtext) if len(m.group(0)) >= 2]
            if q_nums and not any(re.search(rf"(?<![\d.,]){re.escape(n)}(?![\d.])", summary) for n in q_nums):
                continue
            reg_labels = ", ".join(_CANON_KO_LABEL.get(r, r) for r in sorted(ctx_regions)) if ctx_regions else "지역별 부문"
            return [{
                "kind": "subject",
                "ref": ref,
                "detail": f"인용한 {ref}의 수치는 '{reg_labels}' 지역·부문 수치이며 전사(연결 전체) 수치가 아닙니다.",
                "note": (
                    f"{ref}의 인용문은 '{reg_labels}' 지역별 부문 자료입니다. "
                    "지역 부문 수치를 전사(회사 전체) 수치로 쓰지 말고, 전사 손익표에서 직접 확인하거나 확인 불가로 보류하세요."
                ),
            }]
        # Also block a bare numeric quote that appears ambiguously multiple times on a page
        # when a company-wide figure is asserted without row/column header text.
        if requested_companies:
            for q in quotes:
                ref = (q.get("ref") or "").strip()
                qtext = (q.get("text") or "").strip()
                if not ref or not _is_bare_numeric_quote(qtext):
                    continue
                page = page_text(ref) or ""
                if page and page.count(qtext) > 1:
                    return [{
                        "kind": "quote",
                        "ref": ref,
                        "detail": f"인용문('{qtext}')이 {ref}에 여러 번 나타나 행·열 머리글 없이는 대상을 확정할 수 없습니다.",
                        "note": "숫자만 단독으로 인용하지 말고, 지표명과 기간·대상 머리글이 함께 드러나는 원문 줄을 인용하세요.",
                    }]
    return []


def comparison_scope_flags(
    question: str,
    summary: str,
    quotes: list[dict],
    page_text=None,
    slots: ConversationSlots | None = None,
) -> list[dict]:
    """Block direct ranking/superiority conclusions across incompatible period grains (annual vs half/quarter)."""
    if not summary or not quotes:
        return []
    if not _RANKING_CLAIM_RE.search(summary):
        return []
    if _RANKING_DECLINE_RE.search(summary):
        return []
    # Check whether summary mixes annual (연간/회계연도/FY) and sub-annual (반기/6개월/2분기/1H) periods
    has_annual = bool(_ANNUAL_GRAIN_RE.search(summary))
    has_subannual = bool(_SUBANNUAL_GRAIN_RE.search(summary))
    if has_annual and has_subannual:
        ref = quotes[0].get("ref", "").strip()
        return [{
            "kind": "period",
            "ref": ref,
            "detail": "연간(회계연도) 수치와 반기·6개월·분기 수치는 기간 범위가 달라 직접 순위를 매길 수 없습니다.",
            "note": (
                "비교 대상의 회계기간 기준이 다릅니다(연간 vs 반기/6개월). "
                "각 기업의 수치와 기간 기준을 나란히 제시하되, 어느 쪽이 더 높거나 크다는 직접 순위·우열 결론은 보류하세요."
            ),
        }]
    return []


# ---- Multi-period completeness ---------------------------------------------
# Explicit multi-year requests (comparison, "같이 보여줘" follow-ups, per-year listings)
# must bind EVERY requested year to a value in the summary.  A derived-change question
# ("2025년 전년 대비 증가율") only demands the headline value, and a single fiscal year
# written as a range ("2024.4-2025.3") is one period, not two.
_BOTH_PERIOD_CUES_RE = re.compile(
    r"비교|각각|연도별|두\s*(?:연도|해|기간)|양쪽|모두\s*(?:알려|보여|확인)"
    r"|같이\s*(?:보여|알려|확인)|함께\s*(?:보여|알려|확인)",
    re.I,
)
_DERIVED_CHANGE_RE = re.compile(
    r"증가율|감소율|증감률|증가폭|감소폭|증가했|감소했|늘었|줄었"
    r"|얼마나\s*(?:증가|감소|늘|줄|차이)|전년\s*대비|차이가\s*(?:얼마|몇)",
    re.I,
)
_FISCAL_RANGE_RE = re.compile(r"(?:19|20)\d{2}\.\d{1,2}\s*[-~–]\s*(?:19|20)\d{2}\.\d{1,2}")


def _period_completeness_applies(eff_q: str, years) -> bool:
    """True when the question demands a value for every requested year (not one derived change)."""
    if len(years) < 2:
        return False
    q = eff_q or ""
    if _BOTH_PERIOD_CUES_RE.search(q):
        return True
    if _DERIVED_CHANGE_RE.search(q) or _FISCAL_RANGE_RE.search(q):
        return False
    return True


def _clause_value_numbers(clause: str) -> list[str]:
    return [token for _, _, token, _ in value_tokens(without_calendar_days(clause))]


def answered_years(summary: str, requested: set[str]) -> set[str]:
    """Requested years bound to at least one value in the summary.

    Binding is clause-local (a year merely mentioned as missing does not count) with two
    table shapes handled positionally: a header row of years followed by a value row, and
    a lone year heading directly above a value line.
    """
    bound: set[str] = set()
    if not summary or not requested:
        return bound
    for clause in CLAUSE_SPLIT_RE.split(summary):
        yrs = requested & extract_periods(clause, strip_editions=True).years
        if not yrs:
            continue
        nums = _clause_value_numbers(clause)
        if len(yrs) == 1 and nums:
            bound |= yrs
        elif len(yrs) >= 2 and len(nums) >= len(yrs):
            bound |= yrs
    lines = [ln.strip() for ln in summary.splitlines()
             if ln.strip() and not set(ln.strip()) <= set("|-: ")]
    for i, line in enumerate(lines):
        header: list[str] = []
        for cell in line.split("|"):
            cell_years = requested & extract_periods(cell, strip_editions=True).years
            if cell_years:
                header.append(sorted(cell_years)[0])
        header = list(dict.fromkeys(header))
        if len(header) < 2:
            continue
        for row in lines[i + 1:i + 3]:
            nums: list[str] = []
            for cell in row.split("|"):
                nums.extend(_clause_value_numbers(cell))
            if len(nums) >= len(header):
                bound.update(header)
                break
    for i in range(len(lines) - 1):
        yrs = requested & extract_periods(lines[i], strip_editions=True).years
        if (len(yrs) == 1 and not _clause_value_numbers(lines[i])
                and not (requested & extract_periods(lines[i + 1], strip_editions=True).years)
                and _clause_value_numbers(lines[i + 1])):
            bound |= yrs
    return bound


_ASK_DATE = re.compile(r"연월|몇\s*년도?(?:인|이|입|도|의|\s*조사|\?|$)|어느\s*(?:해|연도)|언제")


def period_mismatch_flags(
    question: str,
    summary: str,
    quotes: list[dict],
    page_text=None,
    slots: ConversationSlots | None = None,
) -> list[dict]:
    """Free-text path guard: block explicit year/quarter mismatch between question and summary.

    Multi-year completeness: when every requested year must be answered, a summary that
    binds only a subset yields a ``period_incomplete`` flag (one supplement turn, then a
    partial preserving the verified years) instead of passing on any single match.
    """
    if not summary or not quotes:
        return []
    q_per = slots.periods if (slots is not None and not slots.periods.empty) else extract_periods(question, strip_editions=True)
    s_per = extract_periods(summary, strip_editions=True)
    if s_per.empty:
        return []
    if q_per.empty:
        # A dated publication can describe a much earlier event. Require the
        # stated event year in the evidence, even if it equals the release year.
        if s_per.years and _ASK_DATE.search(question) and release_dates(question):
            cited = set().union(*(extract_periods(q.get("text", "")).years for q in quotes))
            if not s_per.years <= cited:
                return [dict(kind="period", ref=quotes[0].get("ref", ""),
                             note="발표일과 별도로, 답변한 사건의 연도가 적힌 원문을 인용하세요.")]
        return []
    # Only block when summary explicitly states ONLY non-matching year(s) or non-matching quarter(s)
    # and the question is NOT a YoY/QoQ comparison referencing a prior period.
    eff_q = slots.effective_question if slots is not None else question
    if _period_completeness_applies(eff_q, q_per.years):
        answered = answered_years(summary, set(q_per.years))
        missing = sorted(set(q_per.years) - answered)
        if missing and answered:
            all_years = ", ".join(f"{y}년" for y in sorted(q_per.years))
            missing_years = ", ".join(f"{y}년" for y in missing)
            return [{
                "kind": "period_incomplete",
                "ref": quotes[0].get("ref", "").strip(),
                "missing": missing,
                "requested": sorted(q_per.years),
                "detail": f"요청한 연도({all_years}) 중 {missing_years} 수치가 답변에 없습니다.",
                "note": (
                    f"요청한 {all_years} 중 {missing_years} 수치가 확인되지 않았습니다. "
                    f"누락된 {missing_years} 수치를 원문에서 확인해 연도별로 제시하세요. "
                    "확인할 수 없으면 확인된 연도만 partial로 제출하고 누락된 기간을 명시하세요."
                ),
            }]
    if q_per.years and s_per.years and not _YOY_HINT_RE.search(eff_q):
        if not (s_per.years & q_per.years):
            return [{
                "kind": "period",
                "ref": quotes[0].get("ref", "").strip(),
                "detail": f"질문한 연도({', '.join(sorted(q_per.years))})와 답변 연도({', '.join(sorted(s_per.years))})가 일치하지 않습니다.",
                "note": "질문한 연도에 해당하는 원문 수치를 확인해 인용하세요. 다른 연도의 수치로 답할 수 없습니다.",
            }]
    # An explicit base quarter can be followed by its predecessor. A resolved
    # relative question already has the target quarter, not the base.
    explicit_base = _QOQ_HINT_RE.search(eff_q) and extract_periods(question).quarters
    if q_per.quarters and s_per.quarters and not explicit_base:
        if not (s_per.quarters & q_per.quarters):
            return [{
                "kind": "period",
                "ref": quotes[0].get("ref", "").strip(),
                "detail": f"질문한 분기({', '.join(sorted(q_per.quarters))})와 답변 분기({', '.join(sorted(s_per.quarters))})가 일치하지 않습니다.",
                "note": "질문한 분기에 해당하는 원문 수치를 확인해 인용하세요. 다른 분기의 수치로 답할 수 없습니다.",
            }]
    return []


_MEASURED_MONTH = re.compile(r"(?<!\d)((?:19|20)\d{2})\s*년\s*(0?[1-9]|1[0-2])\s*월")
_OUTLOOK = re.compile(r"전망|예상|예측|목표|예정|계획|추정|가정|예보|forecast|outlook|projected|expected", re.I)


def assisted_scope_flags(question, output, shelf, slots):
    """Limit Luna corrections to explicit contradictions and incomplete year listings."""
    summary, quotes = output["summary"], output["quotes"]
    if output["status"] != "answer" or not quotes or not any(u for *_, u in value_tokens(summary)):
        return []
    if re.search(r"확인(?:되지|할 수 없)|자료가 없|미확인|불명|제시되지|근거가 없", summary):
        return []
    if (slots and len(slots.regions) == 1 and slots.regions <= extract_known_entities(question)
            and not (extract_known_entities(summary) & _REGION_CANONS) - slots.regions):
        conflict = region_source_flags(shelf, slots, summary, quotes, explicit_only=True)
        if conflict:
            return conflict

    # A publication date is an upper bound for observations, never a substitute for their year.
    releases = release_dates(question)
    if len(releases) == 1 and not _OUTLOOK.search(" ".join([question, summary, *(q["text"] for q in quotes)])):
        observed = [(int(y), int(m)) for y, m in _MEASURED_MONTH.findall(strip_edition_dates(summary))]
        if len(observed) == 1 and observed[0] > releases[0]:
            detail = "답변에 적힌 실적 시점이 질문에서 지정한 발행 시점보다 늦습니다."
            return [dict(kind="period", ref=quotes[0]["ref"], detail=detail,
                         note=detail + " 발표일과 관측 기간을 구분하고, 확인되지 않은 연도는 단정하지 마세요.")]

    years = slots.periods.years if slots else extract_periods(question, strip_editions=True).years
    if len(years) == 1:
        # Only compare years actually stated by the user, never inferred follow-up dates.
        explicit = extract_periods(question, strip_editions=True).years
        answered = extract_periods(summary, strip_editions=True).years
        if (explicit == years and len(answered) == 1 and answered.isdisjoint(years)
                and not _YOY_HINT_RE.search(question + " " + summary) and not _ASK_DATE.search(question)
                and not re.search(r"년\s*(?:보다|대신|이후|이전|부터)", summary)):
            return period_mismatch_flags(question, summary, quotes)
        return []
    # Do not infer a demand for two raw values from a range, a filing date or a single delta.
    if len(years) < 2 or _FISCAL_RANGE_RE.search(question):
        return []
    if not (_BOTH_PERIOD_CUES_RE.search(question) or re.search(r"각\s*연도", question)):
        return []
    if not re.search(r"각각|연도별|각\s*연도", question) and (
            _DERIVED_CHANGE_RE.search(question) or re.search(r"합계|차액|차이|격차|평균|총합", question)):
        return []
    return [f for f in period_mismatch_flags(question, summary, quotes, slots=slots)
            if f["kind"] == "period_incomplete"]


def source_value_flags(
    question: str,
    summary: str,
    quotes: list[dict],
    slots: ConversationSlots | None = None,
    *, direct: bool = True, issue: str = "",
) -> list[dict]:
    """Check quoted values, including direct lookups that omit the year."""
    if not summary or not quotes:
        return []
    periods = slots.periods if slots and not slots.periods.empty else extract_periods(question, strip_editions=True)
    effective = slots.effective_question if slots else question
    texts = [q.get("text") or "" for q in quotes]
    unverified = unverified_values(
        without_calendar_days(summary, context="\n".join([question, issue, *texts])),
        [without_calendar_days(text) for text in texts], set(periods.years),
        direct=direct, derived_change=bool(_DERIVED_CHANGE_RE.search(effective or "") or _YOY_HINT_RE.search(effective or "")),
    )
    if (direct and len(unverified) == 1 and unverified[0]["unit"] in ("%", "%p")
            and rate_evidence.supported_difference(summary, texts, unverified[0])):
        return []
    if not unverified:
        return []
    labels = ", ".join(
        (u["year"] + "년 " if u["year"] else "") + u["value"] + u["unit"] for u in unverified)
    return [{
        "kind": "unverified_value",
        "ref": quotes[0].get("ref", "").strip(),
        "unverified": unverified,
        "detail": f"인용한 원문에서 확인되지 않는 핵심 수치({labels})가 답변에 있습니다.",
        "note": (
            f"핵심 수치({labels})가 인용한 원문에 없습니다. 원문 수치를 그대로 쓰거나 해당 수치를 빼고 다시 제출하세요. "
            "확인된 항목만 partial로 남길 수 있습니다."
        ),
    }]


def basis_flags(
    question: str,
    summary: str,
    quotes: list[dict],
    page_text=None,
    slots: ConversationSlots | None = None,
) -> list[dict]:
    """Free-text path guard: block consolidated/separate basis mismatch or silent mixing."""
    if not quotes or not summary:
        return []
    q_bases = extract_accounting_basis(_strip_cancelled_clauses(question))
    if not q_bases and slots is not None and slots.basis:
        q_bases = {slots.basis}
    quote_bases_per_quote = []
    for q in quotes:
        qb = extract_accounting_basis(q.get("text", ""))
        if not qb and page_text is not None:
            qb = extract_accounting_basis(page_text(q.get("ref", "")) or "")
        quote_bases_per_quote.append(qb)

    all_quote_bases = set().union(*quote_bases_per_quote) if quote_bases_per_quote else set()
    # Case 1: Question asks exclusively for one basis (e.g. 연결) but quotes only have the opposite (별도)
    if len(q_bases) == 1 and len(all_quote_bases) == 1 and q_bases != all_quote_bases:
        wanted = next(iter(q_bases))
        got = next(iter(all_quote_bases))
        return [{
            "kind": "basis",
            "ref": quotes[0].get("ref", "").strip(),
            "detail": f"요청한 {wanted} 기준 대신 {got} 기준 자료가 인용되었습니다.",
            "note": f"질문은 {wanted} 기준을 요청했습니다. {got} 기준 수치를 대신 사용하지 말고 {wanted} 기준 원문을 인용하거나 보류하세요.",
        }]
    # Case 2: Comparison/calculation mixes one '연결'-only quote and one '별도'-only quote
    single_bases = {next(iter(b)) for b in quote_bases_per_quote if len(b) == 1}
    if len(single_bases) == 2 and not (len(q_bases) == 2):
        if re.search(r"비교|차이|차액|격차|증가|감소|증감|합계|평균|높|낮|많|적", summary):
            return [{
                "kind": "basis",
                "ref": quotes[0].get("ref", "").strip(),
                "detail": "연결 기준 자료와 별도 기준 자료를 혼용해 비교·계산할 수 없습니다.",
                "note": "연결 기준과 별도 기준 수치를 섞어 비교하거나 계산하지 말고, 같은 기준의 원문만 인용하거나 보류하세요.",
            }]
    return []


# ---- Rule 6: Amended / Withdrawn / Invalid source strict verification -------

_INVALID_SOURCE_RE = re.compile(
    r"\b(?:withdrawn\s+(?:report|document|table|figure|data|edition|release|notice|version)|"
    r"(?:report|document|table|figure|data|edition|release|version)\s+(?:is|was|has\s+been)\s+(?:withdrawn|retracted|superseded|invalidated|void)|"
    r"(?:document|report|article|paper|table|figure|data)\s+(?:is|was|has\s+been)\s+retracted|"
    r"superseded\s+by|must\s+not\s+be\s+used|do\s+not\s+use)\b|"
    r"(?:본|이|해당|위|이전|기존)\s*(?:자료|보고서|문서|표|그림|수치|공시|내용|발표)[^\n.!?]{0,24}?(?:폐기|철회|무효)|"
    r"(?:자료|보고서|문서|표|그림|수치|공시)(?:가|는|은|를|을)?\s*(?:폐기|철회|무효)|"
    r"(?:폐기|철회|무효)(?:된|됨|되었|됐|처리)\s*(?:자료|보고서|문서|표|공시|수치)?|"
    r"사용\s*금지|적용할 수 없",
    re.I,
)
# Case-SENSITIVE all-caps stamp matcher so prose like "58 models were withdrawn" never false-positives.
_INVALID_STAMP_RE = re.compile(r"(?<![A-Za-z])(?:WITHDRAWN|RETRACTED|VOID|INVALIDATED)(?![A-Za-z])")
# A restriction on one formula or a mention of an earlier edition does not revoke this report.
_DOCUMENT_WITHDRAWAL = re.compile(
    r"(?im)^\s*[\[(]?(?:withdrawn|retracted|void|invalidated|철회|폐기|무효)[\])]?[.!]?\s*$"
    r"|\bthis\s+(?:report|document|release|edition|paper)\s+(?:is|was|has been)\s+"
    r"(?:withdrawn|retracted|superseded|invalidated|void)\b"
    r"|(?:본|이)\s*(?:자료|보고서|문서|공시|발표)(?:가|는|은|를|을)?\s*(?:폐기|철회|무효)"
    r"(?:되었|되며|됨|됐|합니다|입니다|임|화되었|[.!]|$)"
)
_REVISION_NOTICE_RE = re.compile(
    r"\b(?:erratum|corrigendum|correction\s+notice|corrected\s+(?:table|figure|report|version|values?)|"
    r"revised\s+(?:edition|table|figure|report|version))\b|"
    r"정정\s*(?:공시|보고서|자료|내역|표|수치|전|후|사항|안내|됨|되었|됐)|수치\s*정정|수정판|개정판",
    re.I,
)
_HISTORICAL_ASK_RE = re.compile(r"정정\s*(?:하기\s*)?전|최초\s*공시|폐기\s*(?:사유|이유|여부)|철회\s*(?:사유|이유|여부)", re.I)

LUNA_READING_RULE = """
대상·기간·기준을 맞춰 비교하고 발행일과 실적 기간, 전체와 세부 항목을 구분하세요.
표나 그래프의 값은 항목과 기간을 맞춰 읽고, 순위는 지표마다 따로 비교하세요. 구분하기 어려운 값은 단정하지 마세요.
요청한 근거 형식(본문·표 등)을 지키고 quotes에는 읽은 쪽의 연속된 원문을 번역이나 생략 없이 그대로 옮기세요.
계산할 때는 두 값과 단위가 보이는 문장 또는 표의 행·열 제목까지 인용하고, 변화는 이전 값 → 이후 값과 증감 폭(%와 %p 구분)을 함께 쓰세요.
한국어로 답하세요. 수치나 전망이 엇갈리면 양쪽 근거를 각각 인용하세요. 언급이 없으면 입장을 추측하지 마세요. 일부만 확인되면 partial, 요청한 범위에 근거가 없으면 hold로 이유를 쓰세요."""

ESSENTIAL_READING_RULE = """
[필수 검증 규칙] 아래 핵심 원칙에 맞춰 간결하고 정확하게 한국어로 답하세요.
1. 일부 항목이 자료에 없거나 확인되지 않아도, 확인된 항목은 status="partial"로 답하고 확인하지 못한 항목과 확인한 범위를 명확히 적으세요.
2. 기업·지역·대상·범위 일치: 질문한 기업·지역·국가·전사 범위의 원문 수치만 사용하세요. 전사(회사 전체) 질문에 지역별(예: 일본 부문)·사업부 수치를 대체하지 말고, 숫자만 단독 인용하지 말고 지표·대상·기간 머리글이 포함된 줄을 인용하세요.
3. 연도·분기·반기 일치 및 비교 기준 준수: 질문한 연도·분기·반기의 수치만 사용하세요. 비교 대상의 회계기간 범위가 다르면(예: 연간 vs 반기·6개월) 각 기업의 수치와 기간 기준만 나란히 제시하고 직접 순위·우열 판단은 보류하세요.
4. 연결·별도 기준 혼용 금지: 연결 기준과 별도 기준을 섞거나 요청과 다른 기준으로 대체하지 마세요.
5. 증가·감소 방향 및 부호 보존: 원문의 음수 부호(-/△)를 절대 누락하지 말고, 증감 방향과 연도-수치 대응을 원문 그대로 유지하세요.
6. 정정·폐기·무효 자료 및 실적/전망 구분: 폐기·철회·무효 표시가 있는 자료는 근거로 쓰지 말고, 시점이 다른 개정판이 함께 있으면 발행 시점과 수치를 구분해 밝히세요. 확정 실적을 물었는데 보고서에 전망(Forecast/Outlook)이나 중간 실적만 있으면 목차·요약·관련 재무표에서 실적·전망·정정 여부를 확인한 뒤 무의미하게 반복 탐색하지 말고 확인한 범위와 함께 한계를 명시하세요.
[인용 규칙] summary는 한국어로 작성하고, quotes의 ref에는 읽은 쪽(D001:p5), text에는 그 쪽 본문에서 수정·번역 없이 그대로 복사한 원문 구절(영문 보고서면 영문 그대로)을 넣으세요. 자료에 근거가 전혀 없으면 status="hold"로 솔직히 없다고 답하고 수치를 지어내지 마세요."""


def classify_source_validity(texts: Iterable[str], *, question: str = "") -> tuple[list[str], list[str]]:
    """Inspect source texts for invalid/withdrawn/void markers and amendment/erratum notices.

    Returns `(invalid_hits, revision_hits)`.
    """
    if _HISTORICAL_ASK_RE.search(question or ""):
        return [], []
    invalid_hits: list[str] = []
    revision_hits: list[str] = []
    for raw in texts:
        if not raw:
            continue
        if m := _INVALID_SOURCE_RE.search(raw):
            invalid_hits.append(m.group(0))
        elif m := _INVALID_STAMP_RE.search(raw):
            invalid_hits.append(m.group(0))
        if m := _REVISION_NOTICE_RE.search(raw):
            revision_hits.append(m.group(0))
    return list(dict.fromkeys(invalid_hits)), list(dict.fromkeys(revision_hits))


def invalid_source_flags(
    question: str,
    summary: str,
    quotes: list[dict],
    page_text=None,
    shelf=None,
    *,
    allow_structured_revision: bool = False,
    explicit_withdrawal_only: bool = False,
) -> list[dict]:
    """Free-text path guard: strictly verify and block revoked/withdrawn/invalid sources."""
    if not quotes or not summary:
        return []
    if _HISTORICAL_ASK_RE.search(question or ""):
        return []
    checked_texts = []
    for q in quotes:
        checked_texts.append(q.get("text", ""))
        if page_text is not None:
            checked_texts.append(page_text(q.get("ref", "")) or "")
    # Also scan authorized pages of the cited document(s) when shelf is provided
    if shelf is not None:
        cited_docs = set()
        for q in quotes:
            row = shelf.row(q.get("ref", "")) if hasattr(shelf, "row") else None
            if row is not None:
                cited_docs.add(row.document_id)
        for doc_id in cited_docs:
            for page in (getattr(shelf, "pages", {}).get(doc_id) or {}).values():
                checked_texts.append(getattr(page, "text", "") or "")
    if explicit_withdrawal_only:
        invalid_hits = [m[0].strip() for text in checked_texts if (m := _DOCUMENT_WITHDRAWAL.search(text))]
        revision_hits = []
    else:
        invalid_hits, revision_hits = classify_source_validity(checked_texts, question=question)
    ref = quotes[0].get("ref", "").strip()
    if invalid_hits:
        return [{
            "kind": "revision",
            "ref": ref,
            "detail": f"폐기·철회·무효 표시({', '.join(invalid_hits[:3])})가 있는 자료는 근거로 사용할 수 없습니다.",
            "note": "인용한 자료에 폐기·철회·무효 표시가 있습니다. 유효한 최신 자료를 확인하거나 보류하세요.",
        }]
    if not allow_structured_revision and revision_hits and not re.search(r"정정|수정|개정|revised|corrected", summary, re.I):
        return [{
            "kind": "revision",
            "ref": ref,
            "detail": f"정정·개정 안내({', '.join(revision_hits[:3])})가 있어 정정 전·후 수치를 구분해 검증해야 합니다.",
            "note": "자료에 정정·개정 기록이 있습니다. 정정 후 유효 수치를 직접 확인·인용하고 정정 여부를 명시하세요.",
        }]
    return []
