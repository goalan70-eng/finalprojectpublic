"""Bind explicit numerical requests to stored, already authorized native cells."""

from dataclasses import dataclass, replace
from decimal import Decimal, localcontext
import re

from ..docx_tables import period_basis
from ..pdf_tables import _unit
from ..pdf_matrix import MATRIX_PARSERS, SECTIONED_FISCAL_GRID
from ..pdf_projection_panels import PARSER as PROJECTION_PANELS
from ..reporting_periods import fiscal_calendar_close, query_periods, unresolved_partial_periods
from . import calc, companies, contracts, displayed_value, metric_terms, numeric_bindings, registry
from ..measurements import is_generic_dollar
from . import country_names
from .country_names import region_hits
from .structured_facts import SHEET_PARSERS, Fact, reconcile_source_cells, stored_facts
from .structured_calculation import (
    CLASS_LABELS, _calculation_line, _operand, _period_label, calculate, comparison_dataset, summary_line,
)

CLASSES = dict(contracts.CLASS_TERMS, actual=contracts.CLASS_TERMS["actual"] + r"|실적|확정(?=\s*[^.])",
               forecast=contracts.CLASS_TERMS["forecast"] + r"|예상치?",
               preliminary=contracts.CLASS_TERMS["preliminary"] + r"|잠정")
CLASS_WORD = re.compile("|".join(f"(?P<{key}>{value})" for key, value in
                                 sorted(CLASSES.items(), key=lambda pair: pair[0] == "actual")), re.I)
_EXCLUDE = r"(?:제외|빼(?:고|면|\s*(?:줘|주세요))|포함하지\s*않)"
EXCLUSION = re.compile(rf"^\s*(?:은|는|을|를)?\s*{_EXCLUDE}")
_REGION_EXCLUSION = re.compile(rf"^\s*(?:(?:수치|값|자료|데이터)\s*)?(?:은|는|을|를)?\s*{_EXCLUDE}")
_SCOPE_INQUIRY = re.compile(r"(?:이|그|해당)\s*표(?:가|의|에서|에)?\s+(?P<scope>[^.?!]+?)\s*"
                            r"포함\s*(?:여부|하(?:는지|나요)|되는지)(?:도|를|는)?"
                            r"(?:\s*(?:알려|밝혀|확인해)\s*(?:줘|주세요))?[.!?\s]*$")
POSSESSIVE = r"의|에서|으로|은|는|이|가|을|를|만|과|와|도|에"
_CHANNEL_PHRASE = r"(?:소매|도매|플릿|차량|고객|딜러)\s*인도"
RATE_TERMS = ("증가율", "감소율", "변화율", "몇 퍼센트", "비율로")
_UNIT_CHANGE = re.compile(r"(?<![\w%₩€])(?P<unit>[\w%₩€]+(?:\s+[\w%₩€]+){0,2})\s*$", re.I)
_CONVERT = re.compile(r"\s*(?:단위\s*)?으?로\s*(?:환산|변환)")
ABSOLUTE_TERMS = ("증가 대수", "감소 대수", "몇 대", "증가량", "감소량", "변화량", "차이", "격차",
                  "얼마나 늘", "얼마나 줄", "얼마나 증가", "얼마나 감소")
CALC_NOTES = {"unsupported_numeric_range": "지원하는 수치 범위를 벗어나 계산을 보류했습니다.",
              "unit_or_scale_mismatch": "피연산자의 단위 또는 배율이 달라 계산을 보류했습니다.",
              "period_basis_mismatch": "달력과 회계의 기간 기준이 달라 계산을 보류했습니다.",
              "unverified_fiscal_calendar": "원본에서 두 회계기간의 마감 기준을 확인하지 못해 계산을 보류했습니다.",
              "incompatible_fiscal_calendar": "두 원본의 회계연도 마감일이 달라 계산을 보류했습니다.",
              "qualification_mismatch": "집계 기준이 달라 같은 지표로 계산할 수 없습니다.",
              "basis_mismatch": "비교할 수 있는 두 개의 명시적 피연산자가 필요합니다.",
              "missing_denominator": "요청한 분모를 두 피연산자에서 특정하지 못했습니다.",
              "zero_denominator": "분모가 0이어서 비율을 계산할 수 없습니다.",
              "negative_decrease_denominator": "기준값이 음수여서 양의 감소율을 확정하지 않았습니다.",
              "percentage_points_require_percent": "두 값 모두 백분율인 경우에만 퍼센트포인트 차이를 계산합니다.",
              "relative_change_of_percentage_points": "퍼센트포인트 값의 상대 증감률 계산을 보류했습니다.",
              "same_source_cell": "두 피연산자가 같은 원본 셀을 가리켜 계산을 보류했습니다.",
              "observed_value_did_not_decrease": "원문에서 값이 낮아지지 않아 감소 크기를 확정하지 않았습니다."}


@dataclass(frozen=True)
class Target:
    entity: str | None
    region: str | None
    label: str
    period: str
    basis: str | None
    included: frozenset[str]
    excluded: frozenset[str]
    qualification: str | None
    scenario: str | None
    unit: str | None
    documents: frozenset[str] | None = None
    scope_required: frozenset[str] = frozenset()
    scope_excluded: frozenset[str] = frozenset()
    source_observation: bool = False
    scale: str | None = None
    fiscal_year_end: str | None = None
    exact_conditions: bool = False


@dataclass(frozen=True)
class Operation:
    kind: str
    targets: tuple[Target, ...] = ()
    reason: str | None = None
    denominator: str | None = "before"
    decrease: bool = False
    normalize: bool = False
    scope_inquiry: str | None = None
    requested_unit: str | None = None
    displayed_cell: tuple[str, str, int, str | None, str | None, int | None, str | None] | None = None
    issue: str | None = None


_QUESTION_UNIT = numeric_bindings.question_unit(_unit)


def _conversion_request(text):
    if not re.search(r"환산|변환|\bconvert\b", text, re.I):
        if numeric_bindings.requested_rate(text, _QUESTION_UNIT):
            return None  # a rate asked of a calculation is the calculation's result, not a conversion
        return numeric_bindings.requested_unit(text, _QUESTION_UNIT)
    match = _CONVERT.search(text)
    if match:
        before = text[:match.start()].rstrip()
    else:
        english = re.search(r"\bconvert\b.*\b(?:into|to)\s+([^.!?]+)", text, re.I)
        before = english[1].strip() if english else ""
    tail = _UNIT_CHANGE.search(before)
    words = tail["unit"].split() if tail else []
    for start in range(len(words)):
        label = " ".join(words[start:])
        if _unit(label):
            return label
    return words[-1] if words else ""


def _convert_value(cell, label):
    target = _QUESTION_UNIT(label)
    if target is None and is_generic_dollar(label):
        return None, "요청한 '달러'는 어느 나라 달러인지 정해지지 않아 환산하지 않았습니다. 미 달러(USD) 등으로 지정해 주세요."
    if target is None:
        return None, f"요청한 단위 '{label}'을 확인하지 못해 원문 단위로만 제공합니다."
    base, scale = target
    if base != cell.unit:
        if base == "%" and cell.unit != "%p":
            return None, "원문 절대값을 백분율로 계산하려면 같은 범위의 분모가 필요합니다."
        if base in ("USD", "JPY", "EUR", "KRW") and cell.unit in ("USD", "JPY", "EUR", "KRW"):
            return None, "다른 통화로 환산하려면 기준일과 확인된 환율이 필요합니다."
        return None, "원문과 요청 단위의 종류가 달라 직접 환산할 수 없습니다."
    with localcontext() as context:
        context.prec = 320
        value = format(cell.canonical_value / Decimal(scale), "f")
    if "." in value:
        value = value.rstrip("0").rstrip(".")
    return {"value": value, "unit": base, "scale": scale}, None


def mentions(question, value):
    return bool(re.search(rf"(?<!\w){re.escape(value)}(?=$|[^\w]|(?:{POSSESSIVE})(?!\w))", question, re.I))


def _vocabulary(question, facts, field):
    labels = {getattr(fact.cell, field) for fact in facts}
    hits = {label for label in labels if label is not None and mentions(question, label)}
    if field == "entity":
        # A row named after a place is named by that place in either language ("세계" for "World"; 2026-12-08).
        hits |= country_names.place_labels(re.sub(_CHANNEL_PHRASE, " ", question), labels, POSSESSIVE,
                                           excluded=_REGION_EXCLUSION)
    if field == "region":
        # A recognized channel phrase is one business term, even if its last
        # word is also a country name.
        region_text = re.sub(_CHANNEL_PHRASE, " ", question)
        hits = {label for label in hits if any(
            not _REGION_EXCLUSION.match(region_text[m.end():])
            for m in re.finditer(rf"(?<!\w){re.escape(label)}(?=$|[^\w]|(?:{POSSESSIVE})(?!\w))",
                                 region_text, re.I))}
        hits = region_hits(region_text, labels, hits, POSSESSIVE, excluded=_REGION_EXCLUSION)
    return {label for label in hits if not any(label != other and mentions(other, label) for other in hits)}


def _conditions(text):
    positive, excluded = set(), set()
    for match in CLASS_WORD.finditer(text):
        after = text[match.end():]
        negative = EXCLUSION.match(after)
        (excluded if negative else positive).add(match.lastgroup)
    return frozenset(positive), frozenset(excluded)


_SCOPE_TERMS = {
    "retail": r"\bretail\b|소매", "wholesale": r"\bwholesale\b|도매", "fleet": r"\bfleet\b|플릿",
    "registration": r"\bregistrations?\b|등록량|(?:차량|자동차|소매|도매)\s*등록",
    "delivery": r"\bdeliver(?:y|ies)\b|(?:소매|도매|딜러|고객|차량)\s*인도|인도량",
    "cumulative": r"\b(?:cumulative|year.to.date|ytd)\b|누적",
    "standalone": r"\b(?:standalone quarter|quarter.only)\b|분기\s*단독",
}
_SCOPE_CHANNELS = frozenset({"retail", "wholesale", "fleet"})
_SCOPE_MEASURES = frozenset({"registration", "delivery"})


def scope_terms(text, *, source=False):
    def terms(clause):
        return {name for name, expression in _SCOPE_TERMS.items() if re.search(expression,clause,re.I)}

    included, excluded = set(), set()
    separators = r"[.;,!?\n/()]" if source else r"[.;,!?\n/]"
    for clause in re.split(separators, text or ""):
        parts = re.split(r"\bexclud(?:e|es|ing)\b", clause, maxsplit=1, flags=re.I)
        if len(parts) == 2:
            included.update(terms(parts[0]))
            blocked = terms(parts[1])
            excluded.update(blocked & _SCOPE_CHANNELS or blocked)
        elif re.search(r"\bexcluded\b|제외|포함하지\s*않", clause,re.I):
            blocked = terms(clause)
            excluded_terms = blocked & _SCOPE_CHANNELS or blocked
            # A trailing exclusion across several terms does not establish
            # which terms it excludes. Leave that source clause unverified.
            if not source or len(excluded_terms) <= 1:
                excluded.update(excluded_terms)
        else:
            included.update(terms(clause))
    # An exclusion of wholesale deliveries need not exclude retail deliveries.
    return frozenset(included-excluded), frozenset(excluded-included if source else excluded)


def _requested_periods(text, matrix):
    # One grammar reads every period form; quarters keep a basis written before or after the year.
    return query_periods(text, annual=matrix)


_SOURCE_QUESTION_TOKENS = (
    "원문", "보고서", "표", "공시", "표시", "수치", "값", "회계", "연간", "연도", "두",
    "차이", "증가율", "감소율", "변화율", "비교", "각각", "어떻게", "얼마", "무엇", "몇",
    "알려줘", "알려", "주세요", "보여", "정리해", "계산해", "해 줘", "줘", "세요",
    "나요", "인가요", "인가", "이야", "이다", "인지", "야", "만", "은", "는", "을", "를",
    "과", "와", "의", "에서", "에", "및", "이", "가", "로", "단위", "환산", "변환",
    # A change between two named periods of the same row ("FY2025 대비 FY2026 … 증가율", "몇 퍼센트 늘었나요").
    "대비", "전년", "퍼센트", "얼마나", "늘었나요", "줄었나요", "늘었", "줄었", "증가했나요", "감소했나요", "증가했", "감소했",
    # Presentation words: a graph is drawn (or said not drawn) from the same values.
    "그래프", "차트", "도표", "시각화",
)
_SOURCE_QUESTION_REMAINDER = re.compile(
    r"(?:[\s.,!?·\-–]|"+"|".join(map(re.escape,sorted(_SOURCE_QUESTION_TOKENS,key=len,reverse=True)))+r")*")


def _holding(facts, documents, metric, published):
    """The one document that holds the asked row when the asked company's name reaches several documents.

    A company's name narrows to every visible document it publishes or that carries its name in the label; the
    value can come from one of them only. That one counts as the named source only when the table lists it as
    published by the asked company, so a label that merely carries the name never names an unnamed value
    (2026-12-08: "혼다 FY2026 영업이익" reached three documents and was refused although one report holds it).
    """
    if not documents or len(documents) == 1:
        return documents
    holding = frozenset(fact.evidence.document_id for fact in facts if fact.cell.label == metric) & documents
    return holding if len(holding) == 1 and holding <= published else documents


def _source_lookup(text, facts, documents, periods, metric, requested_unit):
    """Recognize a named report's values without guessing a missing entity or region."""
    if not documents or len(documents)!=1 or not any(
            fact.cell.entity is None and fact.cell.region is None and fact.evidence.document_id in documents and
            getattr(fact.cell,"extraction_configuration","").startswith(SECTIONED_FISCAL_GRID)
            for fact in facts):
        return False
    for start, end in sorted({(span.start(), span.end()) for span, _ in periods}, reverse=True):
        text=text[:start]+" "+text[end:]
    listed = _listed_metric_words(text, facts)  # the other metrics of a listed request ("매출과 영업이익")
    for label in sorted((*metric_terms.synonyms(metric),*listed,requested_unit or ""),key=len,reverse=True):
        if label:
            text=re.sub(rf"(?<!\w){re.escape(label)}(?=$|[^\w]|(?:{POSSESSIVE})(?!\w))"," ",text,flags=re.I)
    text=CLASS_WORD.sub(" ",text)
    return bool(_SOURCE_QUESTION_REMAINDER.fullmatch(text))


def _denominator(question, targets, explicit):
    if explicit is not None:
        matching = [role for role, target in zip(("before", "after"), targets, strict=True)
                    if target.period == explicit.key and (not explicit.kind or target.basis == explicit.kind)]
        return matching[0] if len(matching) == 1 else None
    if "분모" not in question:
        return "before"
    if registry.any_term(question, ("전년", "이전 값", "기준값", "기준 값", "실적을 분모")):
        return "before"
    if registry.any_term(question, ("이후 값", "비교값", "비교 값", "전망을 분모")):
        return "after"
    return None


def _names(values):
    return ", ".join(sorted("미표기" if value is None else str(value) for value in values))


def _clarify(reason):
    return (Operation("clarification", reason=reason),)


def _named_countries(question):
    text = re.sub(_CHANNEL_PHRASE, " ", question)
    return [m[0] for m in country_names._matcher(POSSESSIVE).finditer(text)
            if not _REGION_EXCLUSION.match(text[m.end():])]


def _dimensions(facts, metric, periods, entities, regions, documents, labels, question=""):
    """Ask only for an entity or region that varies among the candidate facts, naming its candidates."""
    pool = [fact for fact in facts if fact.cell.label == metric]
    keys = {period.key for _, period in periods}
    pool = [fact for fact in pool if fact.cell.period in keys] or pool
    chosen = {}
    for field, hits, name in (("entity", entities, "기업"), ("region", regions, "지역")):
        if len(hits) > 1:
            return _clarify(f"질문에 {name}이 여럿({_names(hits)}) 있습니다. {name}을 하나만 지정해 주세요.")
        if hits:
            pool = [fact for fact in pool if getattr(fact.cell, field) in hits] or pool
            chosen[field] = set(hits)
            continue
        values = {getattr(fact.cell, field) for fact in pool}
        # A place already taken as the entity of the value is not asked for again as a region (2026-12-08:
        # "World Real GDP growth" was refused for the region "World").
        if field == "region" and (named := [name for name in _named_countries(question) if not any(
                country_names.same_place(name, entity) for entity in chosen.get("entity", ()))]):
            return _clarify(f"질문의 지역({', '.join(dict.fromkeys(named))})을 이 지표의 지역 값과 맞추지 못했습니다"
                            f"(후보: {_names(values)}). 지역을 하나만 지정해 주세요.")
        if len(values) > 1:
            return _clarify(f"이 지표는 {name}별 값이 따로 있습니다(후보: {_names(values)}). {name}을 지정해 주세요.")
        chosen[field] = values - {None}
    if not chosen["entity"] and not chosen["region"] and documents is None:
        if reference := contracts.context_reference(question):
            # The question points at a table from the conversation; another visible source is no candidate.
            return _clarify(f"질문의 '{reference}'가 가리키는 원본이 이 요청에 지정되지 않았습니다. "
                            "원본 제목이나 기업을 지정해 주세요.")
        sources = {labels.get(fact.evidence.document_id, fact.evidence.document_id) for fact in pool}
        return _clarify(f"질문에 기업이나 원본이 지정되지 않았습니다. 이 지표가 있는 원본: {_names(sources)}. "
                        "기업 또는 원본을 지정해 주세요.")
    return chosen["entity"], chosen["region"]


_CALCULATION_REQUEST = (*contracts.COMPARE_TERMS, "나란히", *RATE_TERMS, *ABSOLUTE_TERMS, "%p", "퍼센트포인트", "분모")
_LIST_JOINER = re.compile(r"\s*(?:과|와|및|,|그리고|and)\s*", re.I)


def _listed_metric_words(text, facts):
    """Metric words written as one list ("매출과 영업이익"), in order; empty when the words are not one list."""
    names = {*metric_terms.question_words(), *(fact.cell.label for fact in facts if fact.cell.label)}
    spans = []
    for name in sorted(names, key=len, reverse=True):
        for match in re.finditer(rf"(?<!\w){re.escape(name)}(?=$|[^\w]|(?:{POSSESSIVE})(?!\w))", text, re.I):
            if all(match.end() <= start or end <= match.start() for start, end, _ in spans):
                spans.append((match.start(), match.end(), name))
    spans.sort()
    run, best = spans[:1], []
    for previous, current in zip(spans, spans[1:]):
        run = run + [current] if _LIST_JOINER.fullmatch(text[previous[1]:current[0]]) else [current]
        best = run if len(run) > len(best) else best
    return [name for _, _, name in best] if len(best) >= 2 else []


def _listed_operations(question, facts, documents, labels, issue, subjects, words, published=frozenset()):
    """One lookup per listed metric word: ask back for a word with several rows, hold one with none."""
    operations = []
    for word in words:
        rows = sorted({fact.cell.label for fact in facts if word.casefold() in
                       {name.casefold() for name in metric_terms.synonyms(fact.cell.label)}})
        if len(rows) > 1:
            operations.append(Operation("clarification", reason=(
                f"질문의 '{word}'는 여러 지표({_names(rows)})에 해당합니다. 지표를 하나만 지정해 주세요.")))
        elif not rows:
            operations.append(Operation("missing_metric", reason=(
                f"질문의 '{word}' 값은 이용 가능한 표에서 찾지 못했습니다. 다른 지표의 값으로 대신하지 않았습니다.")))
        else:
            operations.extend(_plan_clause(question, facts, documents, labels, issue, subjects, only_metric=rows[0],
                                           published=published)
                              or (Operation("unsupported", reason=f"'{word}' 요청을 정형 연산으로 확인하지 못했습니다."),))
    return tuple(operations)


def _plan_clause(question, facts, documents, labels=None, issue=None, subjects=frozenset(), only_metric=None,
                 published=frozenset()):
    scope_inquiry = None
    if inquiry := _SCOPE_INQUIRY.search(question):
        if scope_terms(inquiry["scope"])[0]:
            scope_inquiry = inquiry["scope"].strip()
            question = question[:inquiry.start()]
    comparison_text, marker, reference_text = question.partition("분모는")
    # Tables whose columns are whole years: the fiscal grids and the forecast panels (the latter added 2026-12-08;
    # a year was otherwise read only while some fiscal grid happened to be among the candidates).
    matrix = any(fact.parser in MATRIX_PARSERS or fact.parser == PROJECTION_PANELS for fact in facts)
    references = _requested_periods(reference_text,matrix) if marker else []
    explicit_reference = references[0][1] if len(references)==1 else None
    periods = _requested_periods(comparison_text,matrix)
    if (not periods and not unresolved_partial_periods(comparison_text)) or registry.any_term(
            question, ("이유", "원인", "왜", "무슨 의미")):
        return None
    entities = _vocabulary(question, facts, "entity") | subjects
    regions = _vocabulary(question, facts, "region")
    metrics = _vocabulary(question, facts, "label")
    qualifications = _vocabulary(question, facts, "qualification")
    needed, forbidden = scope_terms(comparison_text)
    if not metrics:
        # A table name inside the wording of another metric ("GDP 성장률" in "명목 GDP 성장률") names no row.
        named = metric_terms.without_other_metrics(question)
        metrics = {fact.cell.label for fact in facts if
                   any(mentions(named, name) for name in metric_terms.question_aliases(fact.cell.label))}
    if not metrics and len(qualifications) == 1:
        metrics = {fact.cell.label for fact in facts if fact.cell.qualification in qualifications}
    if not metrics and needed & _SCOPE_MEASURES:
        # A channel-specific measure can identify a metric only within the
        # requested entity, region and periods, with explicit source scope.
        period_keys = {period.key for _, period in periods}
        for fact in facts:
            cell = fact.cell
            if cell.entity in entities and cell.region in regions and cell.period in period_keys:
                supported, excluded = scope_terms(cell.qualification)
                if needed <= supported and forbidden <= excluded:
                    metrics.add(cell.label)
    if not metrics:
        return None  # Leave questions for other formats and established domain readers.
    if issue:
        return _clarify(issue)
    if numbers := numeric_bindings.bare_reference_numbers(question):
        return _clarify(f"질문의 기준 수치({', '.join(numbers)})에 단위가 없어 비교하지 않았습니다. 단위를 알려 주세요.")
    if unread := unresolved_partial_periods(comparison_text):
        return _clarify(f"질문의 기간 표현({', '.join(dict.fromkeys(unread))})을 연도와 함께 해석하지 못했습니다. "
                        "연간 값으로 넓히지 않았습니다. 연도와 기간을 함께 지정해 주세요.")
    if only_metric is not None:
        metrics = {only_metric}
    elif (words := _listed_metric_words(metric_terms.without_other_metrics(comparison_text), facts)) and not registry.any_term(
            question, _CALCULATION_REQUEST) and not numeric_bindings.requested_rate(question, _QUESTION_UNIT):
        return _listed_operations(question, facts, documents, labels, issue, subjects, words, published)
    if len(metrics) != 1:
        return _clarify(f"질문이 여러 지표({_names(metrics)})에 해당합니다. 지표를 하나만 지정해 주세요.")
    requested_unit = _conversion_request(question)
    source_observation = not (entities or regions) and _source_lookup(
        comparison_text, facts, _holding(facts, documents, next(iter(metrics)), published), periods,
        next(iter(metrics)), requested_unit)
    if not source_observation:
        resolved = _dimensions(facts, next(iter(metrics)), periods, entities, regions, documents, labels or {},
                               question)
        if isinstance(resolved, tuple) and resolved and isinstance(resolved[0], Operation):
            return resolved
        entities, regions = resolved
    incl, excl = _conditions(question)
    if incl & excl or "말고" in question or "아직 정하지 않았" in question:
        return (Operation("clarification", reason="자료 분류 또는 기간 기준을 확인해 주세요."),)
    scenarios = _vocabulary(question, facts, "scenario")
    units = _vocabulary(question, facts, "unit") if requested_unit is None else set()
    if (any(len(hits) > 1 for hits in (qualifications, scenarios, units))
            or not scenarios and mentions(question, "시나리오")
            or requested_unit is None and not units and re.search(r"단위[가는은]?\s*[:=]", question)):
        return (Operation("clarification", reason="비교할 집계 기준, 단위 또는 시나리오를 확인해 주세요."),)
    defaults = {period_basis(value).removesuffix("_quarter") for value in
                re.findall(r"(달력|회계)\s*(?:연도|기준)",question)}
    entity, region, metric = next(iter(entities),None), next(iter(regions),None), next(iter(metrics))
    targets = []
    for i, (span, when) in enumerate(periods):
        bases = {when.basis} if when.basis else defaults
        if len(bases) > 1 or "conflicting" in bases:
            return (Operation("clarification", reason="달력과 회계 중 어느 기간 기준인지 지정해 주세요."),)
        classes = incl
        if len(periods) == 2 and len(incl) > 1:
            end = periods[i+1][0].start() if i == 0 else len(comparison_text)
            classes, _ = _conditions(comparison_text[span.end():end])
            if len(classes) != 1:
                return (Operation("clarification", reason="각 분기에 적용할 실적·전망 조건을 알려 주세요."),)
        resolved = replace(when,basis=next(iter(bases),None))
        targets.append(Target(entity, region, metric, resolved.key,
                              resolved.kind, classes, excl, next(iter(qualifications), None),
                              next(iter(scenarios), None), next(iter(units), None), documents, needed, forbidden,
                              source_observation))
    if len(targets) == 1 and incl == {"actual", "forecast"}:
        targets = [replace(targets[0], included=frozenset({status})) for status in ("actual", "forecast")]
    compare = registry.any_term(question, (*contracts.COMPARE_TERMS, "나란히"))
    points = requested_unit is None and registry.any_term(question, ("%p", "퍼센트포인트", "퍼센트 포인트"))
    requested = []
    if compare:
        requested.append("compare")
    if points:
        requested.append("percentage_points")
    elif registry.any_term(question, ABSOLUTE_TERMS):
        requested.append("absolute_change")
    if registry.any_term(question, RATE_TERMS) or numeric_bindings.requested_rate(question, _QUESTION_UNIT):
        requested.append("relative_change")
    if requested_unit is not None:
        if len(targets) != 1 or requested:
            return (Operation("clarification", reason="환산할 한 원문 수치와 단위를 지정해 주세요.",
                              requested_unit=requested_unit),)
        return (Operation("lookup", tuple(targets), scope_inquiry=scope_inquiry, requested_unit=requested_unit),)
    if not requested and (len(targets) == 1 and len(incl) <= 1):
        return (Operation("lookup", tuple(targets), scope_inquiry=scope_inquiry),)
    if (len(targets) != 2 or targets[0] == targets[1]
            or any(len(target.included) > 1 for target in targets) or not requested):
        return (Operation("clarification", reason="비교할 두 시점 또는 자료 분류와 계산 항목을 알려 주세요."),)
    normalize = registry.any_term(question, ("대수로 맞춰", "단위를 맞춰"))
    denominator = _denominator(question, targets, explicit_reference)
    decrease_terms = {"absolute_change": ("감소량", "감소 대수"), "relative_change": ("감소율",)}
    return tuple(Operation(kind, tuple(targets), denominator=denominator,
                           decrease=registry.any_term(question, decrease_terms.get(kind, ())),
                           normalize=normalize) for kind in requested)


def plan(question, facts, labels, resolver=None, source=None):
    # An independent, fully specified clause may be supplied on a separate line.
    operations = []
    for clause in filter(str.strip, question.splitlines()):
        # A whole title, or a title fragment with its number ("… Vol. 152"), names the source; so does the one
        # report chosen in the report selector (``source``, see selected_source).
        documents = frozenset(contracts.referenced_documents(clause, labels)) or (
            frozenset({source}) if source is not None else frozenset())
        for document in sorted(documents, key=lambda key: -len(labels[key] or "")):
            clause = re.sub(re.escape(labels[document] or ""), " ", clause, flags=re.I) if labels[document] else clause
        issue = None
        subjects = published = frozenset()
        if resolver is not None:
            # A named source (a title or a company's document) decides the candidate documents; the company the
            # question asks about narrows to its own documents only without one, and is otherwise the entity.
            resolution = resolver.resolve(clause).known_as({fact.cell.entity for fact in facts})
            issue = resolution.issue
            if resolution.companies:
                if not issue:  # an unresolved name is asked back below; it never narrows the candidates
                    documents, subjects = resolution.narrowing(documents)
                    published = frozenset(doc for doc, company in resolver.publishers.items()
                                          if company in resolution.targets)
                clause = companies.strip(clause, resolution)
        in_documents = tuple(fact for fact in facts if not documents or fact.evidence.document_id in documents)
        # Entities the question lists by their table name stay beside the resolved companies ("A와 B").
        required = subjects | {name.casefold() for name in _vocabulary(clause, in_documents, "entity")}
        within_documents = tuple(fact for fact in in_documents
                                 if not subjects or (fact.cell.entity or "").casefold() in required)
        entities = frozenset(fact.cell.entity for fact in within_documents) if subjects else frozenset()
        planned = _plan_clause(clause, within_documents, documents or None, labels, issue, entities,
                               published=published)
        if planned is None and subjects and _plan_clause(clause, in_documents, documents or None, labels, issue):
            absent = [span.text for span in resolution.spans if span.role == "target" and span.company and not any(
                (fact.cell.entity or "").casefold() in span.names for fact in within_documents)]
            planned = (Operation("clarification", reason=(
                f"질문한 기업 {', '.join(repr(name) for name in absent)}의 값을 이용 가능한 표에서 찾지 못했습니다. "
                "다른 기업의 값으로 대신 답하지 않습니다.")),) if absent else None
        operations.extend(planned or (Operation("unsupported", reason="이 요청에서 지원하는 정형 연산을 확인하지 못했습니다."),))
    return tuple(operations) if any(op.kind != "unsupported" for op in operations) else None


def _candidates(target, facts):
    return [fact for fact in facts if
            (fact.cell.entity, fact.cell.region, fact.cell.label, fact.cell.period) ==
            (target.entity, target.region, target.label, target.period) and
            (target.documents is None or fact.evidence.document_id in target.documents) and
            (target.basis is None or fact.cell.period_basis == target.basis) and
            (target.qualification is None or fact.cell.qualification == target.qualification) and
            (target.unit is None or fact.cell.unit == target.unit) and
            (target.scale is None or fact.cell.scale == target.scale) and
            (target.fiscal_year_end is None or fiscal_calendar_close(fact.cell.fiscal_year_end) == target.fiscal_year_end) and
            (target.scenario is None or fact.cell.scenario == target.scenario or
             not target.exact_conditions and fact.cell.status != "forecast")]


def select(target, facts, conflicted=()):
    candidates = _candidates(target, facts)
    if conflicted and any(fact.source_cell_id in conflicted for fact in candidates):
        return [], "conflict", "같은 원본 셀의 기간 또는 수치 해석이 상충해 원문 수치를 확정하지 않았습니다."
    if target.scope_required or target.scope_excluded:
        matching = []
        for fact in candidates:
            included, excluded = scope_terms(fact.cell.qualification, source=target.exact_conditions)
            if target.scope_required <= included and target.scope_excluded <= excluded:
                matching.append(fact)
        if not matching:
            return [], "insufficient_evidence", "요청한 집계 기준을 뒷받침하는 원본 수치를 확인하지 못했습니다."
        candidates = matching
    if target.period.endswith(("-Q1", "-Q2", "-Q3", "-Q4")) and "cumulative" not in target.scope_required:
        candidates = [fact for fact in candidates
                      if "cumulative" not in scope_terms(fact.cell.qualification, source=target.exact_conditions)[0]]
    if len({fact.cell.period_basis for fact in candidates}) > 1:
        return [], "missing_condition", "달력과 회계 기간이 모두 있습니다. 기간 기준을 지정해 주세요."
    allow_unclassified = (target.source_observation and not (target.included or target.excluded)
                          and (target.scenario is None or target.exact_conditions))
    eligible = [fact for fact in candidates if (fact.cell.status in CLASS_LABELS or allow_unclassified)
                and
                (not target.included or fact.cell.status in target.included) and fact.cell.status not in target.excluded]
    if not eligible:
        return [], "insufficient_evidence", "요청한 조건에 해당하는 원본 수치를 확인하지 못했습니다."
    signatures = {(f.cell.status, f.cell.unit, f.cell.qualification, f.cell.scenario, f.cell.fiscal_year_end, f.cell.canonical_value)
                  for f in eligible}
    if len(signatures) != 1:
        return eligible, "conflict", "같은 조건에서 서로 다른 원본 값 또는 집계 기준이 확인됐습니다. 한 값으로 확정하지 않았습니다."
    if not eligible[0].cell.qualification and len({fact.structure for fact in eligible}) > 1:
        return eligible, "missing_condition", "서로 다른 원본 구조의 집계 기준이 확인되지 않아 한 값으로 묶지 않았습니다."
    return eligible, None, None


def prepare(question, allowed, labels, recheck, *, selected=None):
    facts, conflicted = reconcile_source_cells(stored_facts(allowed))
    resolver = companies.Resolver({row.document_id for row in allowed}, labels,
                                  bodies=lambda: [row.text for row in allowed])
    return prepare_facts(question, allowed, facts, labels, recheck, resolver, conflicted, selected=selected)


def selected_source(question, selected, allowed, labels, resolver):
    """The one report chosen in the report selector, as the question's source (2026-12-08).

    Only when the request reaches that report alone and the question itself names no company and no title. A
    company the question names is never replaced by the selected report's publisher.
    """
    if selected is None or len(selected) != 1 or {row.document_id for row in allowed} != set(selected):
        return None
    resolution = resolver.resolve(question)
    if (resolution.companies or resolution.issue or resolver.unseen(question)
            or contracts.referenced_documents(question, labels)):
        return None
    return next(iter(selected))


def prepare_facts(question, allowed, facts, labels, recheck, resolver, conflicted=frozenset(), *, selected=None):
    """Route a question over already reconciled, authorized facts and the visible rows they came from."""
    from . import observed_values

    if (packet := _per_company(question, allowed, facts, conflicted, labels, recheck, resolver)) is not None:
        return packet
    source = selected_source(question, selected, allowed, labels, resolver)
    operations = plan(question, facts, labels, resolver, source=source)
    if operations is None:
        if registry.match(question, resolver.resolve(question).spans):
            return None  # a verified metric reader answers this question
        return observed_values.prepare(question, allowed, labels, recheck, resolver, source=source)
    if defers_to_registry(question, operations, resolver):
        return None
    known = publishers(question, resolver)
    if source in resolver.publishers:
        known = known | {source: resolver.publishers[source]}  # the selected report's registered publisher
    return assemble(operations, facts, conflicted, labels, recheck, publishers=known)


_COMPARE_WORDS = re.compile(r"(?:을|를)?\s*(?:비교|대조)(?:해\s*(?:줘|주세요|보면)|하면|하여|하고|해)?|나란히|"
                            r"\b(?:compare|versus|vs\.?)\b", re.I)
_CURRENCIES = frozenset({"JPY", "USD", "KRW", "EUR", "CNY", "GBP"})


def _per_company(question, allowed, facts, conflicted, labels, recheck, resolver):
    """The same metric and period for each of several named companies, each from its own documents.

    Values are listed per company with their own sources. A comparison is calculated only between values of
    the same unit, scale, period and fiscal year end; otherwise the difference is named and nothing computed.
    """
    from . import observed_values

    if "\n" in question.strip():
        return None
    resolution = resolver.resolve(question)
    targets = resolution.targets
    if (len(targets) < 2 or resolution.issue or resolution.sources
            or contracts.referenced_documents(question, labels) or registry.match(question, resolution.spans)):
        return None
    owned = {company: frozenset(observed_values.company_documents(company, resolver)) for company in targets}
    if not all(owned.values()):
        return None
    text = companies.strip(question, resolution)
    compare = registry.any_term(text, (*contracts.COMPARE_TERMS, "나란히"))
    clause = _COMPARE_WORDS.sub(" ", text)
    if (len(query_periods(clause, annual=True)) != 1 or unresolved_partial_periods(clause)
            or registry.any_term(clause, (*RATE_TERMS, *ABSOLUTE_TERMS, "%p"))):
        return None
    pubs = {doc: company for company, documents in owned.items() for doc in documents}
    operations, others = [], []
    for company in targets:
        mine = tuple(fact for fact in facts if fact.evidence.document_id in owned[company])
        planned = _plan_clause(clause, mine, owned[company], labels) if mine else None
        if planned and all(op.kind == "lookup" for op in planned):
            operations.extend(planned)
        else:
            others.append((company, planned))
    if not operations and not any(observed_values.metric_words(
            clause, [row for row in allowed if row.document_id in owned[company]]) for company, _ in others):
        return None  # no company's table names the metric: other routes decide
    if holds := contracts.question_holds(question):
        return observed_values.held_question(holds)  # the same holds as every other value route
    packet = (assemble(tuple(operations), facts, conflicted, labels, recheck, publishers=pubs, name_holds=True)
              if operations
              else observed_values._packet())
    for company, planned in others:
        rows = [row for row in allowed if row.document_id in owned[company]]
        cells = list(observed_values._cells(rows))
        words = observed_values._metric_words(clause, cells)
        reasons = [op.reason for op in planned or () if op.reason]
        if words and not reasons:
            for word, heads in observed_values._ordered(clause, words):
                op = f"op{len(packet['operations']) + 1}"
                observed_values.answer_into(packet, op, company, clause, word, heads, cells, labels, recheck, resolver)
        else:
            note = "; ".join(reasons) or "이용 가능한 이 기업 자료의 표에서 질문한 지표 행을 찾지 못했습니다"
            observed_values.hold(packet, f"op{len(packet['operations']) + 1}",
                                 f"{company}: {note}. 다른 기업의 값으로 대신하지 않았습니다.")
    if compare:
        _compare_companies(packet)
    withheld = any(op["status"] != "ok" for op in packet["operations"]) or packet["calculation_refusals"]
    packet["status"] = ("answered" if packet["facts"] and not withheld else "partial" if packet["facts"]
                        else "insufficient")
    if compare:
        packet.update(question_contract="structured_comparison",
                      contract_description=contracts.CONTRACTS["structured_comparison"])
    return packet


def _compare_companies(packet):
    by_entity = {}
    for fact in packet["facts"]:
        by_entity.setdefault(fact["entity"], fact)
    if len(by_entity) != 2 or len(packet["facts"]) != 2:
        return
    first, second = by_entity.values()
    reasons = []
    if first["unit"] != second["unit"]:
        kind = "통화" if {first["unit"], second["unit"]} <= _CURRENCIES else "단위"
        reasons.append(f"{kind}가 다릅니다({first['unit']}, {second['unit']}). 환율이나 환산 기준 없이 계산하지 않았습니다")
    elif first["scale"] != second["scale"]:
        reasons.append(f"표시 단위가 다릅니다({first['raw_unit']}, {second['raw_unit']})")
    if (first["period"], first["period_class"]) != (second["period"], second["period_class"]):
        reasons.append(f"기간 정의가 다릅니다({first['period']} {first['period_class']}, "
                       f"{second['period']} {second['period_class']})")
    elif first.get("fiscal_year_end") != second.get("fiscal_year_end") or (
            first["period_class"].startswith("fiscal") and not first.get("fiscal_year_end")):
        reasons.append(f"회계연도 마감일이 다르거나 확인되지 않았습니다({first.get('fiscal_year_end') or '미확인'}, "
                       f"{second.get('fiscal_year_end') or '미확인'})")
    if (first.get("qualifier") or None) != (second.get("qualifier") or None):
        reasons.append("집계 기준 표기가 다릅니다")
    if reasons:
        note = "값은 기업별로 나란히 보였습니다. " + "; ".join(reasons) + "."
        packet["calculation_refusals"].append({"id": "cmp1", "reason": "not_comparable", "note": note})
        packet["limitations"].append({"operation_id": "cmp1", "status": "calculation_refused", "note": note})
        return
    difference = Decimal(second["value"]) - Decimal(first["value"])
    comparison = "higher" if difference < 0 else "lower" if difference > 0 else "equal"
    formula = f"{second['value']} − {first['value']} = {format(difference, 'f')} {first['raw_unit']}"
    packet["calculations"].append({
        "id": "cmp1", "kind": "compare", "orientation": "signed",
        "operand_fact_ids": [first["fact_id"], second["fact_id"]],
        "source_markers": [first["marker"], second["marker"]], "comparison": comparison,
        "before": {"fact_id": first["fact_id"], "value": first["value"], "period": first["period"],
                   "status": first["status"], "locator": first["locator"]},
        "after": {"fact_id": second["fact_id"], "value": second["value"], "period": second["period"],
                  "status": second["status"], "locator": second["locator"]},
        "unit": first["unit"], "scale": first["scale"], "display_unit": first["raw_unit"],
        "absolute": {"value": format(difference, "f"), "unit": first["raw_unit"], "scale": first["scale"]},
        "formula": formula})
    word = {"higher": "큽니다", "lower": "작습니다", "equal": "같습니다"}[comparison]
    packet["summary"].append(f"{first['entity']}의 값이 {second['entity']}보다 {word} — 계산식 {formula} "
                             f"[{first['marker']}, {second['marker']}]")


def publishers(question, resolver):
    """Visible documents of the companies this question resolves, each listed as published by that company only."""
    companies_named = set(resolver.resolve(question).companies)
    return {doc: company for doc, company in resolver.publishers.items() if company in companies_named}


def _with_publisher(fact, publishers):
    """A table that names no entity, in a document its company published, is that company's (named for display)."""
    company = (publishers or {}).get(fact.evidence.document_id)
    if fact.cell.entity is not None or company is None:
        return fact, None
    return replace(fact, cell=fact.cell.model_copy(update={"entity": company})), "document_publisher"


def defers_to_registry(question, operations, resolver):
    """Only asking back while a verified metric reader matches the question: that reader goes instead.

    The reader applies the same company, time and unit holds, so the question is not left with a structured
    request for a subject or dimension that the reader does not need.
    """
    return all(op.kind in ("clarification", "unsupported") for op in operations) and bool(
        registry.match(question, resolver.resolve(question).spans))


def assemble(operations, facts, conflicted, labels, recheck, *, displayed=None, publishers=None, name_holds=False):
    """Execute validated operation plans from either the text or structured boundary."""
    explicit = displayed is not None
    contract = "numeric_change" if any(op.kind in ("absolute_change", "relative_change", "percentage_points")
                                       for op in operations) else (
        "structured_comparison" if any(op.kind == "compare" for op in operations) else "numeric_lookup")
    packet = dict(question_contract=contract, contract_description=contracts.CONTRACTS[contract],
                  status="insufficient", slots=[], facts=[], calculations=[], calculation_refusals=[],
                  conflicts=[], vintages=[], limitations=[], sources=[], retrieval_log=[], targeted_queries=[],
                  explanations=[], summary=[], operations=[])
    markers, confirmed = {}, {}
    bindings = {}
    if explicit:
        packet["observations"] = []

    entity_sources = {}

    def public(fact, marker, slot_id):
        row = fact.public(marker, slot_id)
        if source := entity_sources.get(fact.id):
            row["entity_source"] = source
        return row

    def reference(fact, slot_id):
        if fact.id in markers:
            return public(fact, markers[fact.id], slot_id)
        marker = f"S{len(markers)+1}"
        markers[fact.id] = marker
        row = public(fact, marker, slot_id)
        packet["sources"].append({key: row[key] for key in
                                  ("fact_id", "source_cell_id", "evidence_id", "document_id", "version", "locator", "marker",
                                   "raw", "raw_unit", "source_unit_labels", "canonical_value", "binding")}
                                 | {"label": labels.get(row["document_id"], row["document_id"]),
                                    "excerpt": summary_line(fact, marker), "found_by": fact.binding})
        return row

    def bind(target, slot_id):
        if target in bindings:
            return bindings[target]
        matches, reason, issue = select(target, facts, conflicted)
        recheck(fact.evidence for fact in matches)
        named = [_with_publisher(fact, publishers) for fact in matches]
        entity_sources.update((fact.id, source) for fact, source in named if source)
        matches = [fact for fact, _ in named]
        matches.sort(key=lambda item: (item.cell.scale != "1", item.id))
        refs = [reference(fact, slot_id) for fact in matches]
        if issue:
            status = reason if explicit else ("conflict" if matches else "missing_or_ambiguous")
            if (len(operations) > 1 or name_holds) and not explicit:
                # Several requested values: say which one is held, and which periods the same row does have.
                owner = (publishers or {}).get(next(iter(target.documents or ()), None)) if target.documents else None
                issue = " · ".join(x for x in (owner, target.label, target.period) if x) + f": {issue}"
                row_periods = {fact.cell.period for fact in facts if fact.cell.label == target.label
                               and (target.documents is None or fact.evidence.document_id in target.documents)}
                others = sorted(row_periods - {target.period})
                # Said only when it is true: the row does not carry the asked period at all (2026-12-08).
                if not matches and others and target.period not in row_periods:
                    issue += f" 같은 행에는 다른 기간({', '.join(others)}) 값만 있어 대신 답하지 않았습니다."
            packet["limitations"].append({"slot_id": slot_id, "status": status,
                                         "note": issue})
            if matches:
                packet["conflicts"].append({"values": refs, "note": issue})
        packet["slots"].append({"slot_id": slot_id, "kind": "metric", "status": "satisfied" if not issue else "missing",
                                "found_by": matches[0].binding if matches else None, "markers": [row["marker"] for row in refs]})
        bound = None if issue else matches[0]
        bindings[target] = bound, refs
        return bound, refs

    def confirm(fact, refs):
        if fact is not None and fact.id not in confirmed:
            confirmed[fact.id] = refs[0] | {"support_markers": [row["marker"] for row in refs]}
            packet["summary"].append(summary_line(fact, refs[0]["marker"]))

    completed = 0
    for index, operation in enumerate(operations, 1):
        key = f"op{index}"
        selected = [bind(target, f"{key}:{i}") for i, target in enumerate(operation.targets, 1)]
        bound = [fact for fact, _ in selected]
        observed = {"id": key, "kind": operation.kind, "status": "withheld",
                    "fact_ids": [fact.id for fact in bound if fact is not None]}
        if operation.requested_unit is not None:
            observed["requested_unit"] = operation.requested_unit
        else:
            for fact, refs in selected:
                confirm(fact, refs)
        if operation.reason:
            status = (operation.issue or "missing_condition") if explicit else operation.kind
            packet["limitations"].append({"operation_id": key, "status": status, "note": operation.reason})
        elif operation.displayed_cell is not None:
            match, issue = displayed(*operation.displayed_cell)
            if issue:
                status, note = issue
                packet["limitations"].append({"operation_id": key, "status": status, "note": note})
            else:
                row, cell = match
                recheck((row,))
                identity = cell["source_cell_id"]
                if identity not in markers:
                    markers[identity] = f"S{len(markers)+1}"
                    source, observation, line = displayed_value.present(row, cell, labels, markers[identity])
                    packet["sources"].append(source)
                    packet["observations"].append(observation)
                    packet["summary"].append(line)
                    packet["limitations"].append({"operation_id": key, "status": "displayed_only",
                                                  "note": displayed_value.display_notice(cell)})
                observed.update(status="ok", source_markers=[markers[identity]])
                completed += 1
        elif all(bound):
            if operation.scope_inquiry:
                fact, = bound
                wanted, _ = scope_terms(operation.scope_inquiry)
                included, excluded = scope_terms(fact.cell.qualification)
                if wanted <= included:
                    conclusion = "포함합니다"
                elif wanted & excluded and len(wanted & _SCOPE_CHANNELS) <= 1 and len(wanted & _SCOPE_MEASURES) <= 1:
                    conclusion = "제외합니다"
                else:
                    packet["limitations"].append({"operation_id": key, "status":"scope_unverified",
                                                  "note":"이 원본에서 요청한 항목의 포함 여부를 확인하지 못했습니다."})
                    packet["operations"].append(observed)
                    continue
                packet["summary"].append(f"원문 표는 문의한 항목을 {conclusion}. [{markers[fact.id]}]")
            if operation.requested_unit is not None:
                fact, = bound
                result, issue = _convert_value(fact.cell, operation.requested_unit)
                if issue:
                    packet["limitations"].append({"operation_id": key, "status":"conversion_unsupported", "note":issue})
                    packet["operations"].append(observed)
                    continue
                confirm(*selected[0])
                label = operation.requested_unit
                separator = "" if label in ("대","%","%p") else " "
                packet["summary"].append(f"{label} 단위 환산값 {result['value']}{separator}{label} [{markers[fact.id]}]")
                if explicit:
                    observed["conversion"] = result
                else:
                    confirmed[fact.id]["conversion"] = result
            elif operation.kind != "lookup":
                left, right = bound
                try:
                    result = calculate(operation, left, right, [markers[left.id], markers[right.id]])
                except calc.NotComparable as error:
                    note = CALC_NOTES.get(error.reason, "비교 조건이 서로 달라 계산을 보류했습니다.")
                    packet["calculation_refusals"].append({"id": key, "reason": error.reason, "note": note})
                    packet["limitations"].append({"operation_id": key, "status": "calculation_refused", "note": note})
                    packet["operations"].append(observed)
                    continue
                packet["calculations"].append({"id": key, **result})
                if line := _calculation_line(result):
                    packet["summary"].append(line)
            completed += 1
            observed["status"] = "ok"
        packet["operations"].append(observed)
    packet["facts"] = list(confirmed.values())
    packet["status"] = "answered" if completed == len(operations) else "partial" if completed or confirmed else "insufficient"
    if dataset := comparison_dataset(packet):
        packet["comparison"] = dataset
    return packet
