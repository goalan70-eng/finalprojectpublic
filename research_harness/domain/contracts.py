"""Evidence contracts: which evidence slots a question requires (AND) and which alternatives count (OR).

Plans are derived from the question text and the verified metric registry only.
"""

from dataclasses import dataclass, field
import re

from ..reporting_periods import deictic_terms, query_periods, unresolved_partial_periods
from . import companies, regional_sales, registry
from ..measurements import is_generic_dollar
from .numeric_bindings import bare_reference_numbers, question_unit, requested_unit as bare_unit_request

CONTRACTS = {
    "numeric_lookup": "지표·값·단위·기간·원문 위치. 요청한 모든 셀이 필수(AND)",
    "numeric_change": "기준·비교 두 피연산자(AND)와 동일 정의·단위·기간 기준. 계산은 코드로 수행",
    "structured_comparison": "비교 대상별 근거(AND), 같은 사실의 대체 위치(OR), 출처별 발행 시점(AND). 값을 통합하지 않음",
    "explanatory_synthesis": "질문이 지정한 원본과 고유 식별어별 근거(AND), 동일 내용의 대체 위치(OR). 서술 주장마다 인용",
}
CALC_TERMS = ("감소액", "감소율", "증가량", "증가율", "감소폭", "증가폭", "변화량", "변화율", "차이", "격차",
              "몇 개 증가", "몇 개 감소", "얼마나 증가", "얼마나 감소", "change", "difference", "increase", "decrease")
COMPARE_TERMS = ("비교", "대조", "compare", "versus", " vs")
FORMAT_WORDS = {"PDF", "PPTX", "DOCX", "XLSX", "CSV"}
RELEASE_TERMS = {1: ("1분기 발표", "Q1", "first quarter", "1분기"), 2: ("2분기 발표", "Q2", "second quarter", "2분기")}
PERIOD_TERMS = {"q1": ("1분기", "first quarter", "Q1"), "h1_cumulative": ("상반기", "first half", "H1", "4~9월"),
                "q2_standalone": ("2분기 단독", "7~9월", "7–9월", "standalone Q2", "Q2 standalone")}
SUBTRACTION_TERMS = ("빼", "뺀", "차감", "감산", "subtract", "minus")
RELEASE_DATE_TERMS = ("발표일", "발표 날짜", "발표 시점", "언제 발표", "release date", "publication date")
FACT_CLASSES = {
    "actual": frozenset(("actual", "history", "historical")),
    "forecast": frozenset(("forecast", "projection")),
    "estimate": frozenset(("estimate",)),
    "preliminary": frozenset(("preliminary",)),
}
CLASS_TERMS = {
    "actual": r"실제\s*실적|실제값|확정\s*실적|과거\s*실적|\b(?:historical actuals?|actuals?)\b",
    "forecast": r"전망치?|예측치|\b(?:forecasts?|projections?|projected)\b",
    "estimate": r"추정치|\bestimates\b",
    "preliminary": r"잠정치|잠정\s*실적|\bpreliminary\b",
}


@dataclass
class Slot:
    slot_id: str
    kind: str                      # metric | vintage | anchor | source
    description: str
    metric_id: str | None = None
    want: dict = field(default_factory=dict)
    alternatives: list[str] = field(default_factory=list)
    requirement: str = "AND"
    status: str = "missing"        # satisfied | missing | condition_excluded | conflict | unbound | period_mismatch
    facts: list = field(default_factory=list)
    evidence_ids: list[str] = field(default_factory=list)
    found_by: str | None = None
    note: str | None = None
    conflicts: list = field(default_factory=list)
    vintage: dict | None = None
    quote: str | None = None


@dataclass
class Plan:
    contract: str
    metric_ids: list[str]
    slots: list[Slot]
    calcs: list[dict]
    named_documents: list[str]
    anchors: list[str]
    notes: list[str] = field(default_factory=list)
    holds: list[str] = field(default_factory=list)   # undecided parts of a value question, for any route


def _rows(question: str, spec: dict) -> list[str]:
    rows = [label for label, row in spec["rows"].items() if registry.any_term(question, row["question_terms"])]
    return rows or list(spec.get("default_rows", spec["rows"].keys()))


def _calc_rows(question: str, spec: dict, rows: list[str]) -> list[str]:
    chosen = []
    for term in CALC_TERMS:
        for match in re.finditer(re.escape(term), question):
            window = question[max(0, match.start() - 25):match.start()]
            chosen += [label for label in rows if registry.any_term(window, spec["rows"][label]["question_terms"])]
    return sorted(set(chosen), key=rows.index) or [r for r in spec.get("default_rows", rows) if r in rows]


# Quarter and half words for a quarterly reader. "N분기" alone is that three-month quarter; a cumulative word
# next to it ("2분기 누적") makes it the year-to-date period. "N분기 발표/결산/자료" names a release, not a period.
_QUARTER_WORD = re.compile(
    r"(?<![0-9A-Za-z.])(?:(?P<k>[1-4])\s*분기|Q(?P<q>[1-4])|(?P<n>[1-4])Q(?:['’]?\d{2})?|"
    r"(?P<e>first|second|third|fourth)\s+quarter)(?![A-Za-z0-9])(?!\s*(?:발표|결산|자료|보고서|실적\s*발표))", re.I)
_HALF_WORD = re.compile(r"(?P<h>상반기|하반기|\bH[12]\b|\b(?:first|second)\s+half\b)", re.I)
_CUMULATIVE_WORD = re.compile(r"^\s*(?:까지\s*)?(?:누적|누계)|^\s*(?:YTD|year.to.date|cumulative)\b", re.I)
_ORDINAL = {"first": "1", "second": "2", "third": "3", "fourth": "4"}
QUARTERLY_CLASSES = {("Q", "1", False): "q1", ("Q", "1", True): "q1", ("Q", "2", False): "q2_standalone",
                     ("Q", "2", True): "h1_cumulative", ("H", "1", True): "h1_cumulative"}
QUARTERLY_AVAILABLE = "1분기, 상반기(2분기 누적), 2분기 단독"


def quarter_requests(question: str) -> list[tuple[str, str, str, bool]]:
    """(written text, "Q" or "H", number, cumulative) for each quarter or half word of the question."""
    found = []
    for match in _QUARTER_WORD.finditer(question):
        number = match["k"] or match["q"] or match["n"] or _ORDINAL[match["e"].casefold()]
        cumulative = bool(_CUMULATIVE_WORD.match(question[match.end():]))
        found.append((match[0], "Q", number, cumulative))
    for match in _HALF_WORD.finditer(question):
        word = match["h"].casefold()
        number = "1" if word in ("상반기", "h1") or word.startswith("first") else "2"
        found.append((match[0], "H", number, True))
    return found


def _calendar_quarter_without_fy(question: str) -> bool:
    return bool(re.search(r"20\d\d년\s*[1-4]분기", question)) and not re.search(r"FY|회계연도|fiscal", question, re.I)


def anchors(question: str, metric_ids: list[str]) -> list[str]:
    source_words = {t.casefold() for m in metric_ids for t in registry.metrics()[m].get("source_terms", [])}
    tokens = re.findall(r"(?<![\w-])(?:[A-Z]{2,}\d*|[A-Z]+\d{2,}|\d{4,6})(?![\w-])", question)
    out = []
    for token in tokens:
        if (token in FORMAT_WORDS or token.casefold() in source_words or re.fullmatch(r"(19|20)\d\d", token)
                or token in out):
            continue
        out.append(token)
    return out


def named_documents(question: str, labels: dict[str, str]) -> list[str]:
    # Short upload stems can also be letters in words ("C" in "cell") or
    # an English article. Require a complete name but allow Korean particles.
    folded = question.casefold()
    def mentions(label):
        title = label.casefold()
        if not title or title not in folded:
            return False
        if title.isascii() and title.isalnum():
            target, text = (label, question) if len(title) == 1 else (title, folded)
            return bool(re.search(r"(?<!\w)" + re.escape(target)
                                  + r"(?=$|[^\w]|(?:에서|에는|으로|의|은|는|이|가|을|를|과|와|에|만|도)(?!\w))", text))
        return True

    return [doc for doc, label in labels.items() if label and mentions(label)]


def referenced_documents(question: str, labels: dict[str, str]) -> set[str]:
    """Documents named by their whole title, or by three consecutive title words including a number."""
    from ..retrieval import tokens

    named = named_documents(question, labels)
    if named:
        return set(named)
    title_query = re.sub(r"(?<=\d)(?:에서|만|의|를|은|는|과|와)(?!\w)", "", question)
    query = " " + " ".join(tokens(title_query)) + " "
    documents = set()
    for document, label in labels.items():
        words = tokens(label)
        fragments = (words[index:index + 3] for index in range(len(words) - 2))
        if any(any(char.isdecimal() for char in " ".join(fragment))
               and f" {' '.join(fragment)} " in query for fragment in fragments):
            documents.add(document)
    return documents


# A table or document known only from the conversation ("같은 손익표", "앞의 표", "해당 보고서").
_CONTEXT_REFERENCE = re.compile(
    r"(?<![가-힣])(?:같은|앞의|앞서\s*본|위의|이전|해당|동일한|그)\s*"
    r"(?:손익표|재무제표|표|자료|보고서|원본|문서|그래프|차트|슬라이드|페이지)"
    r"(?=$|[^가-힣]|(?:에서|의|을|를|에|은|는|이|가|로|와|과|도|만)(?![가-힣]))")


def context_reference(question: str) -> str | None:
    match = _CONTEXT_REFERENCE.search(question or "")
    return " ".join(match[0].split()) if match else None


# A question that asks for a value or a calculation, rather than an explanation.
_NUMERIC_INTENT = re.compile(r"얼마|몇|수치|규모|금액|대수|비율|비중|점유율|%|퍼센트|증가율|감소율|증감|차이|성장률|추이|"
                             r"매출|영업이익|순이익|판매량|생산량|판매액|수출액|판매\s*대수|\bhow\s+(?:much|many)\b", re.I)


def identifier_pattern(token: str) -> re.Pattern:
    return re.compile(rf"(?<![\w-]){re.escape(token)}(?![\w-])")


def source_identifier(text: str, token: str) -> str | None:
    """Keep a verbatim named instrument, with no adjacent unbound numbers."""
    if not token.isdecimal():
        return None
    pattern = rf"(?<![\w-])(?:Executive Order|행정명령)[ \t]+{re.escape(token)}(?![\w-]|[.,:/]\d)"
    match = re.search(pattern, text, re.IGNORECASE)
    return match[0] if match else None


def requires_policy_context(question: str) -> bool:
    return bool(re.search(r"정책\s*(?:가정|전제)|\bpolicy assumptions?\b", question, re.IGNORECASE))


def _apply_business_conditions(question: str, slots: list[Slot]) -> None:
    """Recognize explicit class words and year labels, without inferring class from year."""
    text = re.sub(r"「[^」]*」|『[^』]*』", " ", question)
    only, excluded, present, by_year = set(), set(), set(), {}
    for name, term in CLASS_TERMS.items():
        pattern = rf"(?:{term})"
        if not re.search(pattern, text, re.I):
            continue
        present.add(name)
        if re.search(rf"{pattern}\s*만(?!족)|\bonly\s+{pattern}|{pattern}\s+only\b", text, re.I):
            only.add(name)
        if re.search(rf"{pattern}\s*(?:은|는|을|를)?\s*제외|\b(?:exclude|without)\s+{pattern}", text, re.I):
            excluded.add(name)
        for year in re.findall(rf"(?<![\w-])(20\d\d)(?:년\s*|\s+){pattern}", text, re.I):
            by_year.setdefault(year, set()).add(name)
    present -= excluded
    for slot in slots:
        if slot.kind != "metric":
            continue
        labeled = by_year.get(slot.want.get("period"))
        if only:
            wanted = only - excluded if len(only) == 1 else set()
        elif excluded and len(present) == 1:
            wanted = present
        elif labeled:
            wanted = labeled - excluded if len(labeled) == 1 else set()
        elif by_year or excluded:
            wanted = set(FACT_CLASSES) - excluded if excluded else None
        elif len(present) == 1:
            wanted = present
        elif len(present) > 1:
            wanted = set()  # Multiple classes without a supported mapping.
        else:
            wanted = None
        if wanted is not None:
            slot.want["fact_classes"] = sorted(wanted)


PERIOD_CLASS_NOTE = ("질문에 기간이 지정되지 않았습니다. 이 지표는 1분기, 상반기 누적, 2분기 단독 값이 따로 있어 "
                     "하나를 임의로 고르지 않았습니다. 기간을 지정해 주세요.")
RELEASE_NOTE = ("질문에 어느 발표 시점의 전망인지가 없습니다. 최신 발표를 임의로 고르지 않았습니다. "
                "발표 시점(예: 1분기 발표, 2분기 발표)을 지정해 주세요.")


# Readers whose verified values are annual: a part-year request is never answered with them.
ANNUAL_KINDS = frozenset({"regional_sales_statement", "table_rows", "regional_share", "sidecar", "native_chart",
                          "text_statement", "year_table"})


def _untitled(question: str) -> str:
    return re.sub(r"「[^」]*」|『[^』]*』", " ", question)


def _fiscal_year(question: str):
    """A fiscal year written as FY2027, 2027 회계연도 or 회계연도 2027, as (text, year)."""
    if match := re.search(r"FY\s?(20\d\d)", question):
        return match[0], match[1]
    years = {period.year for _, period in query_periods(_untitled(question), annual=True) if period.basis == "fiscal"}
    return ("", years.pop()) if len(years) == 1 else None


def part_year_hold(question: str) -> str | None:
    text = _untitled(question)
    parts = [span[0] for span, period in query_periods(text, annual=True)
             if period.quarter or period.half or period.months]
    parts += unresolved_partial_periods(text)
    if parts:
        return (f"이 지표는 연간 값만 확인돼 있습니다. 질문의 기간({', '.join(dict.fromkeys(parts))})은 연간이 아니어서 "
                "연간 값으로 넓히지 않았습니다.")
    return None


def requested_unit(question: str) -> str | None:
    from ..pdf_tables import _unit

    return bare_unit_request(question, question_unit(_unit), how_many=False)


def question_holds(question: str) -> list[str]:
    """What a value question leaves undecided, in any route: time base, a reference unit, the period basis."""
    holds = []
    if reason := interpretation_hold(question):
        holds.append(reason)
    if any(period.basis == "conflicting" for _, period in query_periods(_untitled(question))):
        holds.append("질문에 달력 기준과 회계 기준이 함께 적혀 있어 기간을 하나로 정할 수 없습니다. 기준을 하나만 지정해 주세요.")
    if (unit := requested_unit(question)) and is_generic_dollar(unit):
        holds.append(f"질문이 요청한 '{unit}'는 어느 나라 달러인지 정해지지 않았습니다. 미 달러(USD) 등으로 지정해 주세요.")
    return holds


def numeric_intent(question: str) -> bool:
    """A value or calculation question, including one that names the unit of its answer."""
    return bool(_NUMERIC_INTENT.search(question or "") or requested_unit(question or ""))


def interpretation_hold(question: str) -> str | None:
    """A reason to ask before any lookup: a relative time word or a reference number without its unit."""
    words = deictic_terms(question)
    explicit = registry.requested_years(question) or re.search(r"(?<![A-Za-z])(?:FY|CY)\s?(?:19|20)\d\d", question, re.I)
    if words and not explicit:
        return (f"질문의 상대 시점 표현({', '.join(words)})은 기준일이 있어야 기간을 정할 수 있습니다. "
                "기준일 또는 연도·분기를 지정해 주세요.")
    if numbers := bare_reference_numbers(question):
        return f"질문의 기준 수치({', '.join(numbers)})에 단위가 없어 비교하지 않았습니다. 단위를 알려 주세요."
    return None


def eligible_status(slot: Slot, status: str) -> bool:
    wanted = slot.want.get("fact_classes")
    return wanted is None or any(status in FACT_CLASSES[name] for name in wanted)


def note_exclusion(slot: Slot) -> None:
    slot.status = "condition_excluded"
    slot.note = "찾은 값의 원문 분류가 요청 조건과 맞지 않거나 확인되지 않아 제외했습니다."


def _source_subject_notes(resolution, matched):
    """Drop company metrics read from the company's own report when the question names another source."""
    if not resolution.sources:
        return matched, []
    subjects = [span for span in resolution.spans if span.company and span.role == "target"
                and span.company not in resolution.sources]
    cited = ", ".join(dict.fromkeys(span.text for span in resolution.spans if span.role == "source"))
    kept, notes = [], []
    for metric in matched:
        via = [span for span in subjects if any(term.casefold() in span.names
                                                for group in metric["question_terms"] for term in group)]
        if not via:
            kept.append(metric)
            continue
        names = ", ".join(dict.fromkeys(f"'{span.text}'" for span in via))
        notes.append(f"질문이 출처로 지정한 {cited}의 자료에서 {names}의 값을 찾습니다. "
                     f"{names}가 직접 발행한 자료의 등록 지표 값으로 대신하지 않았습니다.")
    return kept, list(dict.fromkeys(notes))


def plan(question: str, labels: dict[str, str] | None = None, *, bodies=None) -> Plan:
    labels = labels or {}
    resolution = companies.resolve(question, labels.keys(), labels, bodies=bodies)
    matched, source_notes = _source_subject_notes(resolution, registry.match(question, resolution.spans))
    years = registry.requested_years(question)
    wants_calc = registry.any_term(question, CALC_TERMS)
    slots: list[Slot] = []
    calcs: list[dict] = []
    notes: list[str] = []
    releases = sorted(r for r, terms in RELEASE_TERMS.items()
                      if any(t in question for t in terms if "발표" in t) or registry.any_term(question, terms[1:3]))
    asks_release_date = registry.any_term(question, RELEASE_DATE_TERMS) or bool(
        re.search(r"\bwhen\b.+\b(?:released|published)\b", question, re.I))
    if asks_release_date and registry.any_term(question, ("최초 발표", "첫 발표", "first release")):
        releases = sorted({*releases, 1})
    if resolution.issue:
        notes.append(resolution.issue)
    notes.extend(source_notes)
    if (unit := requested_unit(question)) and not is_generic_dollar(unit) and (matched or numeric_intent(question)):
        notes.append(f"질문이 요청한 단위({unit})로의 변환은 이 답변 경로에서 적용하지 않았습니다. 원문 단위로 제공합니다.")
    holds = question_holds(question) if numeric_intent(question) or matched else []
    if not matched and not resolution.issue and (reference := context_reference(question)) and not (
            named_documents(question, labels) or resolution.companies) and numeric_intent(question):
        holds.append(f"질문의 '{reference}'가 가리키는 원본이 이 요청에 지정되지 않았습니다. "
                     "검색으로 찾은 위치만 제공합니다. 원본 제목이나 기업을 지정해 주세요.")
    hold = (resolution.issue or interpretation_hold(question)) if matched else None
    for metric in matched:
        spec, mid = metric["reader"], metric["metric_id"]
        kind = spec["type"]
        metric_hold = hold or (part_year_hold(question) if kind in ANNUAL_KINDS else None)
        if metric_hold:
            slots.append(Slot(f"{mid}:clarify", "metric", metric["label_ko"], mid,
                              status="needs_clarification", note=metric_hold))
            continue
        if kind == "regional_sales_statement":
            region, year = regional_sales.explicit(question)
            label = metric["label_ko"]
            slots.append(Slot(f"{mid}:{region}:{year}", "metric", f"{label} · {region} · {year}년", mid,
                              {"entity": region, "period": year}))
        elif kind == "table_rows":
            rows = _rows(question, spec)
            geos = registry.requested_geographies(question, metric)
            periods = years or sorted({c["period"] for c in spec["columns"]})
            for row in rows:
                for geo in geos:
                    for year in periods:
                        slots.append(Slot(f"{mid}:{row}:{geo}:{year}", "metric", f"{row} · {geo} · {year}", mid,
                                          {"label": row, "entity": geo, "period": year}))
            if wants_calc and len(periods) >= 2:
                for row in _calc_rows(question, spec, rows):
                    for geo in geos:
                        calcs.append({"kind": "change", "metric_id": mid, "label": row, "entity": geo,
                                      "before": periods[0], "after": periods[-1]})
        elif kind == "regional_share":
            for region in registry.requested_geographies(re.sub(r"「[^」]*」", "", question), metric):
                for year in years:
                    slots.append(Slot(f"{mid}:{region}:{year}", "metric", f"{region} · {year}", mid,
                                      {"entity": region, "period": year}))
            if registry.any_term(question, ("이유", "원인", "why")):
                slots.append(Slot(f"{mid}:reason", "metric", "역전 원인 원문", mid, {"reason": True, "years": years, "regions": [s.want["entity"] for s in slots if s.metric_id == mid]}))
        elif kind == "sidecar":
            formats = list(dict.fromkeys(k for ext,k in (("PDF","page"),("PPTX","slide"),("DOCX","section"),
                                                         ("XLSX","sheet"),("CSV","sheet"))
                                         if registry.has(question, ext)))
            for fmt in formats:
                for year in years:
                    slots.append(Slot(f"{mid}:{fmt}:{year}", "metric", f"{fmt} · {year}", mid,
                                      {"format": fmt, "period": year}))
            if wants_calc and len(years) >= 2 and formats:
                calcs.append(dict(kind="consensus", metric_id=mid, before=years[0], after=years[-1]))
        elif kind == "native_chart":
            if "격차" in question and "%p" in question.lower():
                match = re.search(r"(20[0-9]{2})년\s*기준\s+(.+?)\s*간\s*격차", question)
                names = metric["scenario"].split(" / ")
                pair = [s for s in names if match and registry.has(match[2], s)]
                if match and len(pair) == 2 and match[1] in years:
                    pair.sort(key=lambda name: match[2].casefold().index(name.casefold()))
                    calcs.append(dict(kind="scenario_gap", metric_id=mid, year=match[1], pair=pair))
                else:
                    calcs.append(dict(kind="scenario_gap", metric_id=mid, year=None, pair=[]))
            for year in years or []:
                slots.append(Slot(f"{mid}:{year}", "metric", f"{metric['label_ko']} · {year} · 전 시나리오", mid,
                                  {"period": year}))
            if not years:
                notes.append(f"{mid}: 요청 연도가 없어 차트 값을 선택하지 않음")
        elif kind == "text_statement":
            for year in years or ["2030"]:
                slots.append(Slot(f"{mid}:{year}", "metric", f"{metric['label_ko']} · {year}", mid,
                                  {"period": year}, alternatives=["본문 서술의 동일 사실 위치(OR)"]))
        elif kind == "period_table":
            wanted = [k for k, terms in PERIOD_TERMS.items() if registry.any_term(question, terms)]
            requested = quarter_requests(question)
            unheld = [text for text, *key in requested if tuple(key) not in QUARTERLY_CLASSES]
            wanted += [QUARTERLY_CLASSES[tuple(key)] for _, *key in requested if tuple(key) in QUARTERLY_CLASSES]
            if any(key == ("Q", "2", True) for _, *key in requested):
                wanted = [k for k in wanted if k != "q2_standalone"]
            wanted = list(dict.fromkeys(wanted))
            fy = _fiscal_year(question)
            if _calendar_quarter_without_fy(question):
                slots.append(Slot(f"{mid}:calendar", "metric", "달력 분기 요청", mid, {"calendar": True},
                                  status="period_mismatch",
                                  note="질문은 달력 기준 분기이나 원문은 4월 시작 회계연도(FY) 기간만 제공. 같은 기간으로 보지 않음"))
                continue
            subtract = registry.any_term(question, SUBTRACTION_TERMS)
            standalone = ("q2_standalone" in wanted
                          or (subtract and {"q1", "h1_cumulative"} <= set(wanted)))
            if standalone:
                wanted = ["q2_standalone", "q1", "h1_cumulative"]
                calcs.append({"kind": "standalone_quarter", "metric_id": mid,
                              "requested": "derived" if subtract else "reported"})
            if unheld:
                slots.append(Slot(f"{mid}:period", "metric", f"{metric['label_ko']} · 원문에 없는 기간", mid,
                                  status="needs_clarification", note=(
                                      f"질문의 기간({', '.join(dict.fromkeys(unheld))})은 읽었지만, 이 지표의 원문 표에서 "
                                      f"확인하는 기간은 {QUARTERLY_AVAILABLE}입니다. 질문한 기간의 값은 확인하지 못했고, "
                                      "다른 기간 값으로 대신하지 않았습니다.")))
                continue
            if not wanted:
                slots.append(Slot(f"{mid}:period", "metric", f"{metric['label_ko']} · 기간 미지정", mid,
                                  status="needs_clarification", note=PERIOD_CLASS_NOTE))
                continue
            for cls in wanted:
                slots.append(Slot(f"{mid}:{cls}", "metric", f"{metric['label_ko']} · {cls}", mid,
                                  {"column": "current", "period_class": cls,
                                   "fiscal_year": int(fy[1]) if fy else None},
                                  requirement="OPTIONAL" if standalone else "AND"))
        elif kind == "forecast_table":
            fy = _fiscal_year(question)
            if re.search(r"20\d\d년\s*(연간|전체)", question) and not fy:
                slots.append(Slot(f"{mid}:calendar", "metric", "달력연도 연간 요청", mid, {"calendar": True},
                                  status="period_mismatch",
                                  note="원문 전망은 회계연도(2026.4–2027.3) 기준. 달력연도 값으로 바꾸지 않음"))
                continue
            if not releases:
                slots.append(Slot(f"{mid}:release", "metric", f"{metric['label_ko']} · 발표 시점 미지정", mid,
                                  status="needs_clarification", note=RELEASE_NOTE))
                continue
            for release in releases:
                alt = ["해당 발표 자료의 New Forecast 열"]
                if release == 1 and spec.get("reviewed_previous_forecast") and (not fy or fy[1] == "2027"):
                    alt.append("검토된 FY2027 2분기 자료 p.12 Previous Forecast 열(OR, 수치만)")
                slots.append(Slot(f"{mid}:release{release}", "metric",
                                  f"{metric['label_ko']} · {release} 차 발표 신규 전망", mid,
                                  {"release": release, "fiscal_year": int(fy[1]) if fy else None},
                                  alternatives=alt))
                date_id = f"toyota_forecast_release_date:{release}"
                if asks_release_date and not any(slot.slot_id == date_id for slot in slots):
                    slots.append(Slot(date_id, "vintage", f"도요타 {release}분기 전망 발표일",
                                      want={"release": release, "fiscal_year": int(fy[1]) if fy else None}))
            if len(releases) >= 2:
                calcs.append({"kind": "revision", "metric_id": mid, "before_release": releases[0],
                              "after_release": releases[-1]})
        elif kind == "year_table":
            rows = [label for label, row in spec["rows"].items() if registry.any_term(question, row["question_terms"])]
            for row in rows:
                for year in years:
                    slots.append(Slot(f"{mid}:{row}:{year}", "metric", f"{row} · {year}", mid,
                                      {"label": row, "period": year}))
                if wants_calc and len(years) >= 2:
                    calcs.append({"kind": "change", "metric_id": mid, "label": row, "entity": metric["entity"],
                                  "before": years[0], "after": years[-1]})
        elif kind == "pdf_chart_text":
            code = re.search(spec["code_regex"], question)
            criterion = next((name for name, terms in spec["criterion_terms"].items()
                              if registry.any_term(question, terms)), None)
            if code and criterion:
                slots.append(Slot(f"{mid}:{code[0]}:{criterion}", "metric", f"{code[0]} · {criterion}", mid,
                                  {"code": code[0], "criterion": criterion}))
    metric_ids = [m["metric_id"] for m in matched]
    found_sources = {registry.metrics()[m].get("source_terms", ("",))[0] for m in metric_ids
                     if registry.metrics()[m].get("source_terms")}
    if not metric_ids:
        contract = "explanatory_synthesis"
    elif len(found_sources) >= 2 or len(releases) >= 2 or (registry.any_term(question, COMPARE_TERMS) and len(metric_ids) >= 2):
        contract = "structured_comparison"
    elif calcs:
        contract = "numeric_change"
    else:
        contract = "numeric_lookup"
    anchor_tokens = anchors(question, metric_ids) if contract in ("structured_comparison", "explanatory_synthesis") else []
    for token in anchor_tokens:
        slots.append(Slot(f"anchor:{token}", "anchor", f"질문 고유 식별어 '{token}'를 포함한 근거",
                          want={"token": token}, alternatives=["해당 식별어를 포함한 임의의 승인 근거(OR)"]))
    docs = named_documents(question, labels)
    for doc in docs:
        slots.append(Slot(f"source:{doc}", "source", f"질문이 지정한 원본 '{labels[doc]}'의 근거", want={"document_id": doc}))
    if contract == "structured_comparison":
        notes.append("vintage_slots_added_after_sources_are_known")
    _apply_business_conditions(question, slots)
    return Plan(contract, metric_ids, slots, calcs, docs, anchor_tokens, notes, holds)
