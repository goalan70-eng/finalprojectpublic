"""Compute report answers from bound observations. No model-authored verdict is rendered."""

from collections import defaultdict
from dataclasses import dataclass, replace
import re

from . import (
    annual_comparison,
    claim_bindings,
    claim_causes,
    clarifications,
    comparison_evidence,
    english_reasons,
    essential_checks,
    guest_figures,
    reported_changes,
)
from .domain.registration_statistics import reported as reported_registrations
from .fact_evidence import (
    _quoted,
    bases,
    check_excerpt,
    check_precedence,
    classify_unverified,
    compact,
    delivered_text,
    has_scenario_claim,
    ItemFailure,
    names_subject,
    Observation,
    possessive,
    quoted_english_series,
    reported_scenario,
    resolve,
    resolve_item,
    try_uncertain_excerpt,
    UncertainExcerpt,
    Unverified,
)
from .fact_rendering import (
    _change,
    _compare,
    _compare_periods,
    _field_label,
    _lookup,
    _QUALIFIED,
    _reported_summary,
    _statements,
    _YEAR,
)
from .reading_text import MAX_SUMMARY


_RANK = re.compile(r"상위|하위|순위|[1-9]\d?\s*위(?!치)|가장\s*(?:많|높|낮|큰|적|작|길|긴|짧)|최다|최저")
_CHANGE = re.compile(r"증감|증가|감소|늘었|줄었|변화|전년|전월|(?:직전|전)\s*분기")
_COMPARE = re.compile(r"비교|차이|차액|격차|더\s*(?:많|적|높|낮|크|작|길|짧)")
_COUNT = re.compile(r"([가-힣]{2,})\s+수(?=를|가|는|의|와|로|[^\w]|$)")
_PAIR = re.compile(r"(?:^|\s)([\w-]+)(?:와|과)\s+([\w-]+)의\s+")
_ATTRIBUTE = re.compile(r"([가-힣]{2,}(?:\s+[가-힣]{1,})?)(?:은|는|이|가)(?=[\s?]|$)")


_EDITION_REF = re.compile(
    r"(?<!\d)(?:19|20)\d{2}\s*년\s*0?(?:[1-9]|1[0-2])\s*월"
    r"(?:\s*(?:과|와|및)\s*0?(?:[1-9]|1[0-2])\s*월)?\s*(?:발표|발간|발행)?\s*(?:보고서|리포트)")
_ANNUAL_ASK = re.compile(r"연간|온해|연도별|전체\s*실적|full[- ]?year|\bFY\s*\d{2,4}\b", re.I)


def _question_scope(question):
    """Strip edition-month report names (e.g. '2026년 2월과 11월 보고서') from measurement period checks."""
    return _EDITION_REF.sub(" 보고서", question)


def _operation(question, request, review, rows):
    # The model may propose an operation, but cannot override explicit comparison intent.
    if _RANK.search(question):
        return "rank"
    if claim_causes.asks_cause(question):
        return "cause"
    if "성장률" in question and annual_comparison.metrics(question) and len({r.document for r in rows}) == 1:
        return "change"
    if re.search(r"요약|정리", question):
        return "summarize"
    if (request.operation == "lookup" and any(r.bounded for r in rows)
            and not re.search(r"차이|격차|비교|계산|전년|전월|대비|합계|평균", question)):
        return "lookup"
    if (request.operation == "lookup" and rows and all(r.from_table for r in rows)
            and any(re.search(r"\b(?:YoY|QoQ)\b", r.metric, re.I) for r in rows)):
        return "lookup"
    if _CHANGE.search(question) and len({r.document for r in rows}) == 1:
        return "change"
    if review or _COMPARE.search(question):
        return "compare"
    return request.operation


def _presentation_topic(question, entity, quotes):
    """Distinguish a named presentation from the subject of its quoted example."""
    if not entity.endswith(" 발표"):
        return False
    presenter = re.escape(entity.removesuffix(" 발표"))
    topic = re.search(r"\(([^()\n]{3,100})\)", question)
    return bool(topic and quotes and all(
        re.search(rf"(?<!\w){presenter}(?!\w)", q.get("label", ""), re.I)
        and compact(topic[1]) == compact(q["text"].splitlines()[0])
        for q in quotes))


def _method_in_edition(question, row, quotes):
    """An edition can identify the report describing a method, never the date of a result."""
    title, marker, task = question.partition("에서 ")
    return bool(marker and len(quotes) == 1 and len(title.split()) >= 3
                and compact(quotes[0].get("label", "")).endswith(compact(title))
                and len(_YEAR.findall(title)) == 1 and not _YEAR.search(task + row.sentence)
                and not any(row.period) and row.quantity and row.quantity[0] == "회"
                and re.search(r"기법|방법|방식|알고리즘|모형", task)
                and re.search(r"기법|방법|방식|알고리즘|모형", row.sentence))


def _check_request(shelf, question, op, rows, quotes):
    original_name = ""
    scoped = _question_scope(question)
    q_periods = essential_checks.extract_periods(scoped, strip_editions=True)
    years = set(_YEAR.findall(scoped)) | set(q_periods.years)
    periods = set(claim_bindings.period_labels(scoped)) | set(q_periods.quarters)
    asks_annual = bool(_ANNUAL_ASK.search(scoped))
    metrics = annual_comparison.metrics(question)
    requested_bases = bases(question)
    if metrics and requested_bases and {r.basis for r in rows} != requested_bases:
        raise Unverified("선택한 연결·별도 기준과 금액이 함께 있는 원문을 인용하세요.")
    # Rule 4: strictly block consolidated/separate mismatch or mixing even outside narrow financial metrics
    if len(requested_bases) == 1:
        for row in rows:
            if conflict := essential_checks.check_basis_conflict(requested_bases, row.basis or bases(row.sentence)):
                raise Unverified(conflict)
    if op in ("compare", "rank", "change") and len(rows) >= 2:
        row_bases = {r.basis for r in rows if r.basis}
        if len(row_bases) > 1:
            raise Unverified("연결 기준과 별도 기준을 혼용해 비교·계산할 수 없습니다.")
    if op in ("rank", "compare", "change") and len(metrics) > 1:
        observed = {m for r in rows if r.quantity for m in annual_comparison.metrics(r.metric)}
        if not metrics <= observed:
            raise Unverified("질문에서 요청한 각 지표의 계산 근거를 모두 인용하세요.")
    if "(보충:" in question and (metrics or years) and op in ("lookup", "change", "compare", "rank"):
        if any(not (r.quantity or r.bounded) for r in rows) and metrics:
            raise Unverified("선택한 지표의 원문 숫자와 단위를 각각 제출하세요.")
    counts = {name for name in _COUNT.findall(question) if not name.endswith(("할", "을"))}
    people = clarifications.person_measures(question)
    if op in ("rank", "compare") and (pair := _PAIR.search(question)):
        names = {compact(r.subject) for r in rows}
        if not {compact(term) for term in pair.groups()} <= names:
            raise Unverified("질문에서 비교를 요청한 두 대상의 이름과 값을 직접 확인하세요.")
    if op in ("lookup", "cause", "status", "change", "summarize"):
        # An explicit entity in a possessive question must occur in the selected evidence.
        # A title is not evidence for a claim about its publisher.
        entity = possessive(question)
        if entity and not _presentation_topic(question, entity[1], quotes):
            if not all(names_subject(r, entity[1]) for r in rows):
                original_name = quoted_english_series(shelf, entity[1], rows) if op == "change" and people else ""
                if not original_name:
                    if (op == "summarize" and len(shelf.pages) == 1 and not years and not metrics
                            and entity[1].endswith(("조사", "통계", "보고서"))
                            and re.search(r"표본|표집|조사\s*방식", question)
                            and all(not r.subject and not r.quantity for r in rows)
                            and any(r.bounded and re.search(r"\bsampl(?:e|ing)\b", r.sentence, re.I) for r in rows)):
                        check_excerpt(shelf, quotes, rows)
                        text = _statements(rows)
                        if len(text) <= MAX_SUMMARY - 150:
                            raise ExcerptOnly(text, ["표본 추출 방법은 확인했지만 질문하신 조사와 같은 범위인지는 확인하지 못했습니다."])
                    raise Unverified("질문에 명시한 대상이 직접 등장하는 원문 문장을 선택하세요.")
            attribute = _ATTRIBUTE.match(entity.string, entity.end())
            if attribute and not any(r.quantity or r.bounded for r in rows):
                key = compact(attribute[1])
                # The right-hand side of an explicit definition supplies its
                # components even when the noun "구성 항목" is not printed.
                definition = (key in {"구성", "구성요소", "구성항목", "항목"}
                              and all(compact(r.sentence.lstrip("*•∙·▪ ")).startswith(compact(entity[1])+"=")
                                      and "+" in r.sentence for r in rows))
                if not definition and not all(key in compact(r.sentence) for r in rows):
                    raise Unverified("질문에서 요청한 항목이 포함된 원문을 인용하세요.")
    # The same source sentence can supply both a method name and a repetition count.
    # Establish the edition exception only through the verified count on that sentence.
    methods = {r.sentence for r in rows if _method_in_edition(question, r, quotes)} if (
        years and op == "lookup" and not periods) else set()
    for row in rows:
        year, period = row.period
        # Rule 2: strictly block company/region/entity mismatch on every observation
        if not (original_name and compact(row.subject) == compact(original_name)):
            if err_entity := essential_checks.check_entity_mismatch(question, row.subject, row.sentence):
                raise Unverified(err_entity)
        if metrics and not row.quantity and annual_comparison.amounts(row.sentence):
            raise Unverified("재무 수치는 값과 단위를 나누어 제출하고 해당 연도와 지표를 확인하세요.")
        if op != "change" and (row.quantity or row.bounded or guest_figures.mentions(row.sentence)):
            wrong_year = years and year not in years and not (
                row.sentence in methods and (not row.quantity or row.quantity[0] == "회") and not row.bounded)
            wrong_period = periods and period not in periods and not (asks_annual and period == "")
            if wrong_year or wrong_period:
                raise Unverified("질문한 기간에 해당하는 원문 값을 인용하세요.")
            # Rule 3: also strictly block half-year (상반기/H1 vs 하반기/H2) mismatch
            if q_periods.halves:
                row_halves = essential_checks.extract_periods(row.sentence).halves
                if row_halves and not (row_halves & q_periods.halves):
                    raise Unverified("질문한 기간(상반기·하반기)에 해당하는 원문 값을 인용하세요.")
        if metrics and row.quantity and not annual_comparison.metrics(row.metric) & metrics:
            base_metric = re.sub(r"\s*(?:YoY|QoQ)$", "", row.metric, flags=re.I).strip()
            if not (row.from_table and base_metric and not annual_comparison.metrics(base_metric)
                    and compact(base_metric) in compact(question)):
                raise Unverified("질문한 재무 지표와 같은 항목을 인용하세요.")
        matched = set()
        if people and row.quantity and row.quantity[0] == "명":
            matched = clarifications.person_measures(row.metric)
            if not matched or not matched <= people:
                raise Unverified("인원 단위가 같아도 질문에서 요청한 집단의 수치만 인용하세요.")
        if counts and op in ("lookup", "compare", "rank", "change") and row.quantity:
            if not counts & matched and not any(compact(row.metric).endswith((key, key+"수")) for key in counts):
                raise Unverified("질문에서 요청한 지표의 수치를 인용하세요.")
    if op == "change" and (not years <= {r.period[0] for r in rows}
                           or not periods <= {r.period[1] for r in rows}):
        raise Unverified("비교할 두 시점이 모두 드러나는 문장을 인용하세요.")
    # If the excerpt contains several measures, do not switch to an easier one.
    asked = compact(question)
    for row in rows:
        if not row.quantity or row.from_table:
            continue
        fields = {compact(f.metric) for f in claim_bindings.quote_facts([{"text": row.sentence}]) if f.metric}
        requested = {field for field in fields if field in asked}
        if requested and not any(compact(row.metric).endswith(f) for f in requested):
            raise Unverified("한 문장에 여러 수치가 있습니다. 질문의 지표와 연결된 값을 사용하세요.")
    return original_name


class Incomplete(Unverified):
    """Only a verified excerpt and server-derived labels may be retained on an incomplete lookup."""
    def __init__(self, summary, missing):
        self.summary = summary
        self.missing = ", ".join(missing)
        super().__init__("빠진 항목의 근거를 추가로 확인하세요. " + self.missing)


class ExcerptOnly(Incomplete):
    """A source passage with a known limit. The reader must not infer the missing qualifier."""


def _dated_measures(question, metrics):
    """Bind each month or quarter to its year, and each measure to the date it follows."""
    def sections(text, pattern):
        markers = list(pattern.finditer(text))
        if not markers:
            yield "", text
        for i, marker in enumerate(markers):
            end = markers[i+1].start() if i+1 < len(markers) else len(text)
            yield marker[0], text[marker.end():end]

    blocks = defaultdict(set)
    query = claim_bindings._PUBLICATION.sub(" ", _question_scope(question))
    asks_annual = bool(_ANNUAL_ASK.search(query))
    for year, body in sections(query, _YEAR):
        for label, detail in sections(body, claim_bindings._PERIOD):
            part = claim_bindings.period_labels(label)[0] if label else ""
            blocks[year, part].update(clarifications.measures(detail))
    # In "2023 and 2024 Q1" the one stated quarter applies to both years.
    parts = {part for _, part in blocks if part}
    if parts and not asks_annual:
        for year, part in list(blocks):
            if not part:
                labels = blocks.pop((year, part))
                for shared in sorted(parts):
                    blocks[year, shared].update(labels)
    if len(metrics) <= 1:
        return dict.fromkeys(blocks, ("",))
    # A trailing list can apply to every date. A separate list after each date
    # binds only to that particular date.
    if all(blocks.values()) and set(metrics) == set().union(*blocks.values()):
        return {date: [m for m in metrics if m in labels] for date, labels in blocks.items()}
    return dict.fromkeys(blocks, metrics)


def _missing_fields(question, rows):
    """Coverage is checked against the question, not the number of submitted citations."""
    scoped = _question_scope(question)
    years = set(_YEAR.findall(scoped))
    periods = set(claim_bindings.period_labels(scoped))
    metrics = clarifications.measures(scoped)
    missing = []
    measured = [r for r in rows if r.quantity or r.bounded]
    if len(years) > 1 or len(periods) > 1:
        required = _dated_measures(question, metrics)
        present = set()
        for row in measured:
            date = row.period[0] if years else "", row.period[1] if periods else ""
            labels = set(clarifications.measures(row.metric)) if len(metrics) > 1 else {""}
            if not labels or not labels <= set(required.get(date, ())):
                raise Unverified("각 기간에 요청한 지표와 해당 기간의 값을 짝지어 인용하세요.")
            present.update((date, label) for label in labels)
        missing.extend(_field_label(*date, m) for date, names in required.items() for m in names
                       if (date, m) not in present)
    elif len(metrics) > 1:
        present = {m for r in measured for m in clarifications.measures(r.metric)}
        missing.extend(m for m in metrics if m not in present)
    if re.search(r"범위|구간", question) and re.search(r"상한|최대", question):
        limits = [bool(re.match(r"up to|최대", r.literal, re.I)) for r in rows if r.bounded]
        if False not in limits:
            missing.append("범위")
        if True not in limits:
            missing.append("상한")
    return missing


def _excerpt_limit(shelf, question, request, quotes):
    """Offer only a complete original passage if a qualifier cannot be established.

    This is not a general fallback after a failed calculation, a bad field, or
    a conflict. Each branch proves the text it displays without using model prose.
    """
    if (request.operation not in ("summarize", "cause", "lookup") or len(quotes) != 1
            or annual_comparison.metrics(question) or claim_bindings.period_labels(question)
            or re.search(r"비교|계산|실적|정정|최신|전년|순위|상위|하위|가정|승인|증감|격차|차액|제외한", question)):
        return
    quote, = quotes
    leader = comparison_evidence.asks_leader_share(question)
    if not leader and (len(request.operands) < 2 or any(o.unit for o in request.operands)):
        return
    check_excerpt(shelf, quotes, request.operands)
    lines = _quoted(shelf, quote)
    text = " ".join(lines)
    if not text or len(text) > MAX_SUMMARY - 150 or re.search(
            r"정정|철회|폐기|무효|전망|추정치|가정|\b(?:withdrawn|revised|corrected|forecast|provisional)\b", text, re.I):
        return
    if leader:
        if len(request.operands) != 1 or _YEAR.search(question) or re.search(r"증가|감소|몇\s*대|최저", question):
            return
        item, = request.operands
        # The name, superlative, share and denominator must form one clause.
        # Do not infer a winner from the other documents in the library.
        if not item.subject or not item.metric or item.unit != "%" or not re.fullmatch(
                r"(?:(?:approximately|about|roughly)\s+)?\d{1,3}(?:\.\d+)?%?", item.value, re.I):
            return
        name, metric = map(re.escape, (item.subject, item.metric))
        value = re.escape(item.value.removesuffix("%"))
        proof = re.compile(rf"^{name} (?:is|was) the (?:leading|largest|top) [\w -]{{1,75}} "
                           rf"and (?:accounted|accounts) for {value}% of {metric}(?=[.;,]|$)", re.I)
        if (sum(bool(proof.search(s)) for s in lines) == 1
                and (not item.period or re.fullmatch(r"\d{4}", item.period)
                     and re.search(rf"\b(?:In|During) {item.period}\b", text))):
            statement = next(s for s in lines if proof.search(s))
            raise ExcerptOnly(statement, ["원문에 순위와 비중이 있습니다. 질문하신 범위와 같은 기준인지는 확인하지 못했습니다."])
        return
    if len(lines) != 1 or guest_figures.mentions(text) or re.search(r"\d", text):
        return
    years = {o.period.removesuffix("년") for o in request.operands}
    if len(years) != 1 or not re.fullmatch(r"(?:19|20)\d{2}", next(iter(years))):
        return
    year, = years
    body = delivered_text(shelf, quote)
    if year not in body or not set(_YEAR.findall(question)) <= years:
        return
    owner = possessive(question)
    if owner and owner[1] not in text and not (
            claim_causes.asks_cause(question) and re.fullmatch(r"[가-힣 ]+", owner[1])
            and all(re.fullmatch(r"[A-Z][A-Za-z -]+", o.subject) for o in request.operands)):
        return
    for o in request.operands:
        if (not o.subject or not o.metric or len(compact(o.value)) < 3
                or not all(compact(s) in compact(text) for s in (o.subject, o.metric, o.value))):
            return
    if claim_causes.asks_cause(question):
        link = re.search(r"\b(?:affected by|caused by|due to|resulted from|because of)\b", text, re.I)
        if (link and not re.search(r"\b(?:not|never|may|might|could)\b", text, re.I)
                and all(o.subject in text[:link.start()] and o.metric in text[:link.start()]
                        and o.value in text[link.end():] for o in request.operands)):
            raise ExcerptOnly(text, ["원문에서 원인을 설명한 부분입니다. 대상의 영문 표기와 적용 연도는 확인하지 못했습니다."])
    elif (set(_YEAR.findall(question)) == years and set(re.findall(r"(?<!\d)(?:19|20)\d{2}(?!\d)", body)) == years
          and len({o.subject for o in request.operands}) == len(request.operands)
          and all(o.value == o.metric and len(o.metric.split()) >= 2
                  and all(re.sub(r"(?<=..)(?:에서|은|는|이|가)$", "", token) in question
                          for token in o.metric.split()) for o in request.operands)):
        raise ExcerptOnly(text, ["관련 문장을 찾았지만 이 문장만으로는 기준 연도를 확인하지 못했습니다."])


def compose(shelf, question, request, quotes, review, status):
    if not quotes or max(o.source for o in request.operands) >= len(quotes):
        raise Unverified("사용한 원문이 모두 인용 목록에 포함돼야 합니다.")
    if not review and status == "answer":
        if (claim_causes.asks_cause(question) and request.operation in ("lookup", "cause")
                and len(request.operands) == len(quotes) == 1):
            quote = quotes[0]
            reason = english_reasons.verified_sentence(
                question, delivered_text(shelf, quote), quote["text"], request.operands[0])
            if reason and len(reason) <= MAX_SUMMARY:
                check_excerpt(shelf, quotes, request.operands)
                return reason, False
    reports = ()
    if not review:
        report = (reported_scenario(shelf, question, request, quotes)
                  or reported_registrations(shelf, question, request, quotes)
                  or reported_changes.change_row(shelf, question, request, quotes))
        reports = (report,) if report else reported_changes.reported(shelf, question, request, quotes)
    if reports:
        rows = tuple(r for report in reports for r in report.rows)
        if reports[0].kind in ("change_row", "change_statement"):
            for name in _COUNT.findall(question):
                if not any(compact(r.metric).endswith((name, name+"수")) for r in rows):
                    raise Unverified("요청한 항목별 수치와 증감을 모두 확인하세요.")
    else:
        try:
            rows = resolve(shelf, request, quotes, question)
        except Unverified:
            if not review and status == "answer":
                _excerpt_limit(shelf, question, request, quotes)
            raise
        if not review and len(shelf.pages) > 1 and comparison_evidence.asks_leader_share(question):
            _excerpt_limit(shelf, question, request, quotes)
            raise Unverified("순위와 비중을 함께 명시한 근거를 인용하거나 문서별 비교를 요청하세요.")
    op = "reported" if reports else _operation(question, request, review, rows)
    original_name = _check_request(shelf, question, op, rows, quotes)
    if reports:
        for report in reports:
            check_precedence(shelf, question, report.rows, report)
    else:
        check_precedence(shelf, question, rows)
    if reports:
        if status != "answer" or _missing_fields(question, rows):
            raise Unverified("질문의 각 항목과 기준에 해당하는 원문을 모두 인용하세요.")
        summary = "\n".join(_reported_summary(r) for r in reports)
    elif op in ("rank", "compare"):
        if status != "answer" or (review and {r.document for r in rows} != set(review.documents)):
            raise Unverified("비교할 모든 대상의 값을 확인하세요.")
        if (op == "compare" and len({r.document for r in rows}) >= 2 and all(not r.quantity for r in rows)
                and not re.search(r"차액|격차|얼마|몇\s|더\s*(많|적|높|낮)", question)
                and not any(guest_figures.mentions(r.sentence) for r in rows)):
            summary = _statements(rows, shelf)
            op = "summarize"
        elif (op == "compare" and len({r.document for r in rows}) >= 2 and not _PAIR.search(question)
              and not re.search(r"차이|차액|격차|얼마|몇\s|더\s*(?:많|적|높|낮|크|작|길|짧)|같은\s*단위|순위", question)
              and re.search(r"전망|예상|현황|동향|추세|어떻게\s*달라", question)
              and all(r.metric for r in rows)
              and any(not r.quantity or _QUALIFIED.search(r.sentence) for r in rows)):
            summary = _statements(rows, shelf)
            op = "summarize"
        else:
            try:
                summary = _compare(question, rows, op == "rank")
            except Unverified:
                if op == "compare" and len({r.period for r in rows}) == 2:
                    summary = _compare_periods(question, rows)
                else:
                    raise
    elif op == "change" and "성장률" in question and len(annual_comparison.metrics(question)) > 1:
        groups = defaultdict(list)
        for row in rows:
            labels = annual_comparison.metrics(row.metric)
            if len(labels) != 1:
                raise Unverified("성장률을 계산할 지표별로 두 시점의 값을 제출하세요.")
            groups[next(iter(labels))].append(row)
        if (set(groups) != annual_comparison.metrics(question)
                or len({(r.document, r.subject, r.basis) for r in rows}) != 1
                or len({r.period for r in rows}) != 2):
            raise Unverified("선택한 지표의 기준과 두 시점이 모두 일치해야 합니다.")
        summary = "\n".join(f"{name} · {_change(question, values)}" for name, values in groups.items())
    elif op == "change":
        summary = _change(question, rows)
        if original_name:
            summary = f"질문하신 곳이 원문에 나온 ‘{original_name}’이라면 {summary}"
    else:
        summary = _lookup(question, rows, op)
    if not summary or len(summary) > MAX_SUMMARY:
        raise Unverified("답변에 필요한 핵심 문장을 더 짧게 골라 주세요.")
    if op in ("lookup", "summarize", "status", "cause") and (missing := _missing_fields(question, rows)):
        # Rule 1: missing subset of items MUST allow a partial answer rather than blocking everything.
        excerpt = _statements(rows, shelf if len({r.document for r in rows}) > 1 else None)
        suffix = f"\n확인하지 못한 항목은 {', '.join(missing)}입니다."
        excerpt = essential_checks.trim_partial_summary(excerpt, suffix, MAX_SUMMARY)
        raise Incomplete(excerpt, missing)
    return summary, op in ("compare", "rank", "change")


@dataclass(frozen=True)
class PreservedState:
    """Server-verified items carried across repair turns (never unverified model claims)."""
    rows: tuple[Observation, ...] = ()
    row_quotes: tuple[dict, ...] = ()
    uncertain: tuple[UncertainExcerpt, ...] = ()
    uncertain_quotes: tuple[dict, ...] = ()

    @property
    def count(self):
        return len(self.rows) + len(self.uncertain)


@dataclass(frozen=True)
class IndependentResult:
    status: str  # "answer" | "partial" | "hold"
    summary: str
    calculated: bool
    kept_quotes: tuple[dict, ...]
    preserved: PreservedState | None
    repair_note: str = ""
    repair_kind: str = "figures"
    hold_kind: str = "figures"
    hold_detail: str = ""
    failed_count: int = 0
    error_signature: tuple = ()


def _obs_key(row):
    return (row.document, compact(row.subject), compact(row.metric), row.period, compact(row.literal))


def _verified_quote_key(quote: dict | None) -> tuple | None:
    """Identify a verified quote by document/version/evidence/source and its verified span or normalized text.

    Never treats `context_start` alone as the quote start (it is the start of the preceding context sentence);
    derives `(quote_start, quote_end)` from `context_start + len(before)` and `len(focus)` when available.
    Preserves all numbers, signs, and units. Returns None for unverified quotes.
    """
    if not isinstance(quote, dict) or quote.get("match") not in ("exact", "spacing"):
        return None
    doc = quote.get("document_id")
    ver = quote.get("version")
    eid = quote.get("evidence_id")
    if not doc or not ver or not eid:
        return None
    source = quote.get("source")
    ctx = quote.get("context")
    ctx_start = quote.get("context_start")
    if (
        isinstance(ctx, dict)
        and isinstance(ctx_start, int)
        and isinstance(ctx.get("before"), str)
        and isinstance(ctx.get("focus"), str)
        and ctx["focus"]
    ):
        q_start = ctx_start + len(ctx["before"])
        q_end = q_start + len(ctx["focus"])
        return (doc, ver, eid, source, "span", q_start, q_end)
    text = quote.get("text")
    if not isinstance(text, str) or not text.strip():
        return None
    return (doc, ver, eid, source, "text", " ".join(text.split()))


def _canonicalize_verified_quotes(request, checked_quotes):
    """Collapse duplicate verified quotes sharing the exact same `_verified_quote_key`, remapping operand sources.

    Unverified quotes (`_verified_quote_key` is None) are never merged with each other.
    """
    if not checked_quotes or len(checked_quotes) < 2:
        return request, checked_quotes
    seen_verified: dict[tuple, int] = {}
    canon_quotes = []
    remap: dict[int, int] = {}
    collapsed = False
    for idx, q in enumerate(checked_quotes):
        vkey = _verified_quote_key(q)
        if vkey is not None and vkey in seen_verified:
            remap[idx] = seen_verified[vkey]
            collapsed = True
        else:
            new_idx = len(canon_quotes)
            if vkey is not None:
                seen_verified[vkey] = new_idx
            canon_quotes.append(q)
            remap[idx] = new_idx
    if not collapsed:
        return request, checked_quotes
    canon_operands = tuple(
        replace(op, source=remap[op.source]) if op.source in remap else op
        for op in request.operands
    )
    return replace(request, operands=canon_operands), canon_quotes


def _dedup_quotes(quotes):
    seen, out = set(), []
    for q in quotes:
        vkey = _verified_quote_key(q)
        k = ("v", vkey) if vkey is not None else ("u", q.get("ref", ""), " ".join(q.get("text", "").split()))
        if k not in seen:
            seen.add(k)
            out.append(q)
    return tuple(out)


def revalidate_preserved(shelf, question, preserved):
    """Re-verify preserved rows and uncertain excerpts against current shelf access and precedence."""
    if preserved is None:
        return [], [], [], []
    rows, row_quotes = [], []
    for row, quote in zip(preserved.rows, preserved.row_quotes):
        eid = quote.get("evidence_id")
        if not eid or eid not in shelf.read:
            continue
        try:
            check_precedence(shelf, question, [row])
        except Unverified:
            continue
        rows.append(row)
        row_quotes.append(quote)
    uncertain, unc_quotes = [], []
    for item, quote in zip(preserved.uncertain, preserved.uncertain_quotes):
        eid = quote.get("evidence_id")
        if not eid or eid not in shelf.read:
            continue
        try:
            check_excerpt(shelf, [quote], [])
        except Unverified:
            continue
        uncertain.append(item)
        unc_quotes.append(quote)
    return rows, row_quotes, uncertain, unc_quotes


# Compatibility with existing verification scripts.
_valid_preserved = revalidate_preserved


def _is_atomic_request(question, request, review, checked_quotes=()):
    if review is not None or _RANK.search(question) or _COMPARE.search(question):
        return True
    if claim_causes.asks_cause(question):
        return True
    if request.operation in ("compare", "rank", "change", "status"):
        return True
    if "승인" in question and "미승인" in question:
        return True
    if _CHANGE.search(question) and not re.search(r"요약|정리", question):
        reported_table_change = (
            request.operation == "lookup"
            and any(re.search(r"YoY|QoQ|증감률|전년\s*(?:동기\s*)?대비|변화", o.metric, re.I) for o in request.operands)
        )
        if not reported_table_change:
            return True
    # Conditional scenario claims ("...가정하면 ... 23%에서 28%로...") are atomic and validated by reported_scenario.
    if has_scenario_claim(checked_quotes):
        return True
    # Paired unitless 'A와 B는 각각 metric x, y' bindings must be checked together by _paired_lookup.
    if (len(request.operands) == 2
            and all(not o.unit and re.fullmatch(r"\d+(?:\.\d+)?", o.value) for o in request.operands)
            and any("각각" in q.get("text", "") for q in checked_quotes)):
        return True
    return False


def _format_uncertain_block(uncertain):
    lines = ["[원문 발췌 · 확인 한계]"]
    for u in uncertain:
        lines.append(f"- {u.sentence} ({u.limit})")
    return "\n".join(lines)


def _build_targeted_repair(verified_rows, uncertain, failed, missing):
    parts = []
    verified_names = list(dict.fromkeys(
        filter(None, [r.metric or r.subject for r in verified_rows] + [u.label for u in uncertain])
    ))
    if verified_names:
        parts.append(f"검증된 항목({', '.join(verified_names[:6])})은 보존했습니다. 아래 미확인 항목만 원문에서 다시 확인해 제출하세요.")
    else:
        parts.append("아래 항목의 원문 근거를 다시 확인해 제출하세요.")
    for f in failed[:5]:
        tag = f"항목 {f.index + 1}({f.label})" if f.label else f"항목 {f.index + 1}"
        parts.append(f"- {tag}: {f.repair}")
    if missing:
        parts.append(f"- 빠진 항목: {', '.join(missing)}")
    return "\n".join(parts)


def _operand_failures(shelf, question, request, checked_quotes):
    failures = []
    for item in request.operands:
        quote = checked_quotes[item.source] if item.source < len(checked_quotes) else None
        _, failure = resolve_item(shelf, item, quote, request.operation, question)
        if failure:
            failures.append(failure)
    return failures


def _compose_independent(shelf, question, request, checked_quotes, review, status, atomic):
    try:
        summary, calculated = compose(shelf, question, request, checked_quotes, review, status)
        try:
            rows = tuple(resolve(shelf, request, checked_quotes, question))
            row_quotes = tuple(checked_quotes[o.source] for o in request.operands) if len(rows) == len(request.operands) else ()
        except Unverified:
            rows, row_quotes = (), ()
        state = PreservedState(rows=rows, row_quotes=row_quotes) if rows else None
        return IndependentResult(
            status=status, summary=summary, calculated=calculated,
            kept_quotes=_dedup_quotes(checked_quotes), preserved=state,
        )
    except Incomplete as part:
        if isinstance(part, ExcerptOnly):
            summary = f"{part.missing}\n\n{part.summary}"
            return IndependentResult(
                status="partial", summary=summary, calculated=False,
                kept_quotes=_dedup_quotes(checked_quotes), preserved=None,
            )
        try:
            rows = tuple(resolve(shelf, request, checked_quotes, question))
            row_quotes = tuple(checked_quotes[o.source] for o in request.operands)
        except Unverified:
            rows, row_quotes = (), ()
        state = PreservedState(rows=rows, row_quotes=row_quotes) if rows else None
        summary = f"{part.summary}\n확인하지 못한 항목은 {part.missing}입니다."
        return IndependentResult(
            status="partial", summary=summary, calculated=False,
            kept_quotes=_dedup_quotes(checked_quotes), preserved=state,
            repair_note=str(part) if status == "answer" else "",
            repair_kind="coverage",
            failed_count=len(part.missing.split(",")) if part.missing else 1,
            error_signature=("coverage", part.missing),
        )
    except Unverified as err:
        if atomic:
            code, detail = classify_unverified(err)
            # Inspect individual items when helpful to narrow unit/period/subject/mismatch causes.
            item_fails = _operand_failures(shelf, question, request, checked_quotes)
            if item_fails and code == "figures":
                code, detail = item_fails[0].code, item_fails[0].detail
            return IndependentResult(
                status="hold", summary="", calculated=False, kept_quotes=(), preserved=None,
                repair_note=str(err), repair_kind=code,
                hold_kind=code, hold_detail=detail,
                failed_count=max(1, len(item_fails)),
                error_signature=(code, detail),
            )
    return None


def _hold_atomic(shelf, question, request, checked_quotes):
    # Atomic operation with invalid/mismatched quotes: pinpoint exact failed items without partial math.
    item_fails = _operand_failures(shelf, question, request, checked_quotes)
    if not item_fails:
        item_fails.append(ItemFailure(0, "mismatch", "인용문 일부가 저장된 원문과 일치하지 않았습니다.",
                                      "원문 문장 또는 표 한 행을 연속 그대로 다시 인용하세요."))
    code, detail = item_fails[0].code, item_fails[0].detail
    repair = _build_targeted_repair((), (), item_fails, ())
    return IndependentResult(
        status="hold", summary="", calculated=False, kept_quotes=(), preserved=None,
        repair_note=repair, repair_kind=code, hold_kind=code, hold_detail=detail,
        failed_count=len(item_fails),
        error_signature=tuple((f.code, f.index) for f in item_fails),
    )


def _verify_individual_items(shelf, question, request, checked_quotes, p_rows, p_unc):
    # Non-atomic per-item independent verification (lookup / summarize / status).
    scoped = _question_scope(question)
    years = set(_YEAR.findall(scoped))
    periods = set(claim_bindings.period_labels(scoped))
    metrics_asked = clarifications.measures(scoped)
    required_pairs = _dated_measures(question, metrics_asked) if (len(years) > 1 or len(periods) > 1) else None
    op_single = "summarize" if re.search(r"요약|정리", question) else request.operation
    if op_single not in ("lookup", "summarize", "status"):
        op_single = "lookup"

    new_rows, new_excerpts = [], []
    failed = []
    seen_obs = {_obs_key(r) for r in p_rows}
    seen_unc = {(u.document, u.sentence) for u in p_unc}

    for idx, item in enumerate(request.operands):
        q_entry = checked_quotes[item.source] if item.source < len(checked_quotes) else None
        obs, fail = resolve_item(shelf, item, q_entry, op_single, question)
        if obs is not None:
            try:
                _check_request(shelf, question, op_single, [obs], [q_entry])
                check_precedence(shelf, question, [obs])
                if required_pairs is not None and (obs.quantity or obs.bounded):
                    date = obs.period[0] if years else "", obs.period[1] if periods else ""
                    labels = set(clarifications.measures(obs.metric)) if len(metrics_asked) > 1 else {""}
                    if not labels or not labels <= set(required_pairs.get(date, ())):
                        raise Unverified("각 기간에 요청한 지표와 해당 기간의 값을 짝지어 인용하세요.")
            except Unverified as err:
                unc = try_uncertain_excerpt(shelf, item, q_entry, question, op_single, years=years, periods=periods)
                if unc is not None and (unc.document, unc.sentence) not in seen_unc:
                    seen_unc.add((unc.document, unc.sentence))
                    new_excerpts.append((unc, q_entry, item.source))
                else:
                    code, detail = classify_unverified(err)
                    failed.append(ItemFailure(idx, code, detail, str(err), item.metric or item.subject or ""))
                continue
            key = _obs_key(obs)
            if key not in seen_obs:
                seen_obs.add(key)
                new_rows.append((obs, q_entry, item.source))
        else:
            unc = None
            if fail and fail.code in ("period", "figures"):
                unc = try_uncertain_excerpt(shelf, item, q_entry, question, op_single, years=years, periods=periods)
            if unc is not None and (unc.document, unc.sentence) not in seen_unc:
                seen_unc.add((unc.document, unc.sentence))
                new_excerpts.append((unc, q_entry, item.source))
            else:
                failed.append(ItemFailure(idx, fail.code, fail.detail, fail.repair, fail.label))
    return new_rows, new_excerpts, failed, op_single


def _merge_untainted_findings(request, checked_quotes, failed, new_rows, new_excerpts, preserved):
    # Quote-level integrity: if an operand bound to a verified quote fails verification in this submission
    # (e.g., wrong direction, endpoint, period, subject, or fabricated component on the same evidence),
    # exclude all items backed by that same verified quote key regardless of duplicate citation indices,
    # while never grouping unverified quotes under a shared None key.
    tainted_verified: set[tuple] = set()
    tainted_unverified_sources: set[int] = set()
    for f in failed:
        if 0 <= f.index < len(request.operands):
            src = request.operands[f.index].source
            q_entry = checked_quotes[src] if src < len(checked_quotes) else None
            vkey = _verified_quote_key(q_entry)
            if vkey is not None:
                tainted_verified.add(vkey)
            else:
                tainted_unverified_sources.add(src)

    def is_tainted(quote, source=None):
        key = _verified_quote_key(quote)
        if key is not None:
            return key in tainted_verified
        return source is not None and source in tainted_unverified_sources

    old_rows, old_row_quotes, old_excerpts, old_excerpt_quotes = preserved
    rows = [(row, quote) for row, quote in zip(old_rows, old_row_quotes) if not is_tainted(quote)]
    rows.extend((row, quote) for row, quote, source in new_rows if not is_tainted(quote, source))
    excerpts = [(item, quote) for item, quote in zip(old_excerpts, old_excerpt_quotes) if not is_tainted(quote)]
    excerpts.extend((item, quote) for item, quote, source in new_excerpts if not is_tainted(quote, source))
    return rows, excerpts


def evaluate_independent(shelf, question, request, checked_quotes, review, status, *, preserved=None):
    """Verify every item independently, preserve valid findings across repairs, and synthesize safely."""
    request, checked_quotes = _canonicalize_verified_quotes(request, checked_quotes)
    preserved = revalidate_preserved(shelf, question, preserved)
    p_rows, _, p_unc, _ = preserved
    all_quotes_valid = bool(checked_quotes) and all(
        q.get("match") in ("exact", "spacing") and len("".join(q.get("text", "").split())) >= 6
        for q in checked_quotes
    )
    atomic = _is_atomic_request(question, request, review, checked_quotes)

    if all_quotes_valid and not p_rows and not p_unc:
        result = _compose_independent(shelf, question, request, checked_quotes, review, status, atomic)
        if result is not None:
            return result
    elif atomic:
        return _hold_atomic(shelf, question, request, checked_quotes)

    rows, excerpts, failed, op_single = _verify_individual_items(
        shelf, question, request, checked_quotes, p_rows, p_unc,
    )
    rows, excerpts = _merge_untainted_findings(request, checked_quotes, failed, rows, excerpts, preserved)
    return _synthesize_verified_result(shelf, question, op_single, status, rows, excerpts, failed)


def _synthesize_verified_result(shelf, question, op_single, status, rows, excerpts, failed):
    merged_rows, merged_rquotes = [], []
    for row, quote in rows:
        try:
            check_precedence(shelf, question, [row])
        except Unverified as err:
            code, detail = classify_unverified(err)
            failed.append(ItemFailure(0, code, detail, str(err), row.metric or row.subject or ""))
            continue
        merged_rows.append(row)
        merged_rquotes.append(quote)
    merged_unc = [item for item, _ in excerpts]
    merged_uquotes = [quote for _, quote in excerpts]

    if not merged_rows and not merged_unc:
        first_fail = failed[0] if failed else ItemFailure(
            0, "figures", "원문에서 답변의 근거를 확인하지 못했습니다.",
            "원문 문장을 그대로 인용하고 항목·기간·단위를 다시 확인하세요.")
        return IndependentResult(
            status="hold", summary="", calculated=False, kept_quotes=(), preserved=None,
            repair_note=_build_targeted_repair((), (), failed, ()),
            repair_kind=first_fail.code,
            hold_kind=first_fail.code,
            hold_detail=first_fail.detail,
            failed_count=max(1, len(failed)),
            error_signature=tuple((f.code, f.index) for f in failed),
        )

    # Check remaining missing requested fields against merged verified rows.
    try:
        missing = _missing_fields(question, merged_rows) if merged_rows else []
    except Unverified:
        missing = []

    # Filter out failed items whose metric was already satisfied by merged verified rows.
    verified_metrics = {compact(r.metric) for r in merged_rows if r.metric}
    unresolved_fails = [f for f in failed if not (f.label and compact(f.label) in verified_metrics)]

    # Synthesize final text from verified items + uncertain excerpts + explicit limits.
    blocks = []
    if merged_rows:
        if all(r.from_table and r.quantity for r in merged_rows):
            blocks.append(_lookup(question, merged_rows, op_single))
        else:
            multi = len({r.document for r in merged_rows}) > 1
            blocks.append(_statements(merged_rows, shelf if multi else None))
    if merged_unc:
        blocks.append(_format_uncertain_block(merged_unc))

    complete = (not unresolved_fails and not missing and not merged_unc and status == "answer")
    if not complete:
        if missing:
            blocks.append(f"확인하지 못한 항목은 {', '.join(missing)}입니다.")
        elif unresolved_fails:
            notes = list(dict.fromkeys(f.detail for f in unresolved_fails))
            blocks.append("일부 항목은 원문에서 확정하지 못했습니다: " + " / ".join(notes[:3]))

    summary = "\n\n".join(blocks)
    if len(summary) > MAX_SUMMARY:
        summary = summary[:MAX_SUMMARY - 20].rstrip() + "\n…(일부 생략)"

    kept_quotes = _dedup_quotes([*merged_rquotes, *merged_uquotes])
    new_state = PreservedState(
        rows=tuple(merged_rows),
        row_quotes=tuple(merged_rquotes),
        uncertain=tuple(merged_unc),
        uncertain_quotes=tuple(merged_uquotes),
    )

    if complete:
        return IndependentResult(
            status="answer", summary=summary, calculated=False,
            kept_quotes=kept_quotes, preserved=new_state,
        )

    needs_repair = bool(unresolved_fails or missing) and status == "answer"
    repair_note = _build_targeted_repair(merged_rows, merged_unc, unresolved_fails, missing) if needs_repair else ""
    repair_kind = unresolved_fails[0].code if unresolved_fails else "coverage"
    err_sig = (tuple((f.code, f.label) for f in unresolved_fails), tuple(missing))
    return IndependentResult(
        status="partial", summary=summary, calculated=False,
        kept_quotes=kept_quotes, preserved=new_state,
        repair_note=repair_note, repair_kind=repair_kind,
        failed_count=len(unresolved_fails) + len(missing),
        error_signature=err_sig,
    )
