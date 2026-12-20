"""Bind observed values to source evidence and scope."""

from dataclasses import dataclass
from decimal import Decimal, localcontext
import re

from ..contracts import stable_id
from ..pdf_matrix import number
from ..pdf_tables import _unit
from ..reporting_periods import PeriodSpan, query_periods, unresolved_partial_periods
from . import calc, companies, contracts, displayed_value, metric_terms, readers

BINDING = "source_observation_cell"
ALLOWED_LIMITATIONS = frozenset({"unverified_business_binding"})
LIMITATION_NOTES = {
    "header_path_incomplete": "열 머리글 일부를 읽지 못했습니다",
    "physical_structure_only": "행·열 구조만 확인된 칸입니다",
    "footnote_note_unresolved": "칸에 붙은 각주 표시를 풀지 못했습니다",
    "table_geometry_out_of_bounds": "표 경계가 쪽 밖으로 벗어났습니다",
    "unit_or_scope_conflict": "단위 또는 범위 표기가 서로 맞지 않는 칸입니다",
    "unverified_matrix_structure": "표의 행·열 구조가 확인되지 않았습니다",
    "overlapping_physical_tables": "표가 서로 겹칩니다",
}
_CUMULATIVE = re.compile(r"누적|누계|\bYTD\b|year.to.date|cumulative", re.I)
_EXPLANATORY = re.compile(r"이유|원인|왜|배경|설명|전략|의미")
_FOOTNOTE_MARK = re.compile(r"\s*(?:\d{1,2}\)|\*+)$")
_ANSWER_LIMITATION = ("표의 행 이름·열 머리글·표 단위와 발행 기업으로 값을 정했습니다. 원문 열 머리글 {headers}에 "
                      "달력·회계 기준과 연결·별도 등 집계 범위는 표기되지 않아 확인하지 않았습니다.")


def _norm(text):
    return _FOOTNOTE_MARK.sub("", " ".join((text or "").split()))


def _mentions(question, name):
    return bool(re.search(rf"(?<![\w]){re.escape(name)}(?=$|[^\w]|(?:의|에서|으로|은|는|이|가|을|를|만|과|와|도|에)"
                          rf"(?!\w))", question, re.I))


def _packet():
    return dict(question_contract="numeric_lookup", contract_description=contracts.CONTRACTS["numeric_lookup"],
                status="insufficient", slots=[], facts=[], calculations=[], calculation_refusals=[], conflicts=[],
                vintages=[], limitations=[], sources=[], retrieval_log=[], targeted_queries=[], explanations=[],
                summary=[], operations=[])


def _cells(rows):
    for row in rows:
        for cell in displayed_value.observations(row.document_id, row.version, row.locator, row.native or {}):
            if cell.get("row_path"):
                yield row, cell


# One word meaning reported results beside the period ("FY2026 results"); forecast, plan, target, outlook
# or guidance words, or two words, leave the header unread (lead decision 2026-12-06).
_RESULTS_WORD = re.compile(r"(?<![^\s])(results?|actuals?|실적)(?![^\s])", re.I)


def _pure_period(text):
    found = query_periods(text, annual=True)
    if len(found) != 1 or found[0][0][0].strip() != text:
        return None
    return found[0][1]


def _header_reading(cell):
    """(period, results word or None) when the only column header is one period, alone or with one results word."""
    path = [" ".join(part.split()) for part in cell.get("column_path", ())]
    if len(path) != 1:
        return None, None
    if period := _pure_period(path[0]):
        return period, None
    words = _RESULTS_WORD.findall(path[0])
    if len(words) != 1:
        return None, None
    period = _pure_period(" ".join(_RESULTS_WORD.sub(" ", path[0]).split()))
    return (period, words[0]) if period else (None, None)


def _header_period(cell):
    return _header_reading(cell)[0]


def _metric_words(text, cells):
    """{question word: {(document, row head)}} for row heads the question names, directly or by the term table."""
    words = {}
    for row, cell in cells:
        head = _norm(cell["row_path"][0])
        for name in metric_terms.synonyms(head):
            if _mentions(text, name):
                words.setdefault(name.casefold(), set()).add((row.document_id, head))
    # A word inside a longer matched word ("매출" in "매출액") is not a separate request.
    return {word: heads for word, heads in words.items()
            if not any(word != other and word in other for other in words)}


def _listed_without_row(text, words):
    """Metric words of the term table written in one list with a matched word ("영업이익과 영업이익률") that no
    visible row of the company has. Such a word is asked for, so the answer cannot be complete without it; a
    metric word written elsewhere in the question ("판매 실적에서 영업이익은") is not counted."""
    spans = []
    for name in sorted({*metric_terms.question_words(), *words}, key=len, reverse=True):
        for match in re.finditer(rf"(?<![\w]){re.escape(name)}(?=$|[^\w]|(?:의|에서|으로|은|는|이|가|을|를|만|과|와|도|에)"
                                 rf"(?!\w))", text, re.I):
            if all(match.end() <= start or end <= match.start() for start, end, _ in spans):
                spans.append((match.start(), match.end(), match.group(0)))
    spans.sort()
    runs, run = [], spans[:1]
    for previous, current in zip(spans, spans[1:]):
        if re.fullmatch(_JOINED, text[previous[1]:current[0]], re.I):
            run.append(current)
        else:
            runs.append(run)
            run = [current]
    runs.append(run)
    missing = [written for run in runs if any(written.casefold() in words for _, _, written in run)
               for _, _, written in run if written.casefold() not in words]
    return list(dict.fromkeys(missing))


def _segment_cells(text, cells):
    """Cells whose every named row level is in the question, deepest first."""
    named = [(row, cell) for row, cell in cells
             if all(_mentions(text, _norm(level)) for level in cell["row_path"][1:])]
    depth = max((len(cell["row_path"]) for _, cell in named), default=0)
    return [(row, cell) for row, cell in named if len(cell["row_path"]) == depth]


def _unit_of(cell):
    texts = list(dict.fromkeys(declaration["text"].strip().strip("()（）").strip()
                               for declaration in cell.get("unit", ())))
    if len(texts) != 1:
        return None
    parsed = _unit(texts[0])
    return (texts[0], *parsed) if parsed else None


def _other_company(row, company, resolver):
    for other, (names, _) in resolver.companies.items():
        if other != company and any(companies.names_in(companies._pattern(name), row.text) for name in names):
            return other
    for other, names in resolver._mentions:
        if other != company and any(companies.names_in(companies._pattern(name), row.text) for name in names):
            return other
    return None


def _period_text(span):
    return " ".join(span[0].split())


def _check(cell, row, company, resolver):
    """None when the reading may be answered, otherwise every reason it is held (joined)."""
    reasons = []
    extra = [code for code in cell.get("limitations", ()) if code not in ALLOWED_LIMITATIONS]
    if extra:
        reasons.append("원문 읽기 한계: " + ", ".join(LIMITATION_NOTES.get(code, code) for code in extra))
    if any(cell.get(key) for key in ("scope", "footnotes", "exceptions", "period")):
        reasons.append("칸에 붙은 각주·범위 표시를 값의 조건으로 확인하지 못했습니다")
    marked = [" ".join(level.split()) for level in cell["row_path"] if _FOOTNOTE_MARK.search(" ".join(level.split()))]
    if marked:
        reasons.append(f"행 이름 {', '.join(repr(name) for name in marked)}에 각주 표시가 있어 값의 집계 범위를 "
                       "확인하지 못했습니다")
    if _unit_of(cell) is None:
        reasons.append("표의 단위를 하나로 확인하지 못했습니다")
    reading = number(cell["raw"])
    if reading is None or reading[1] is not None:
        reasons.append(f"값 '{cell['raw']}'을 단위 없는 수치로 읽지 못했습니다")
    if other := _other_company(row, company, resolver):
        reasons.append(f"같은 쪽에 다른 기업({other}) 이름이 있어 값의 기업을 확정하지 못했습니다")
    return "; ".join(reasons) or None


def _where(row, labels):
    return f"{labels.get(row.document_id, row.document_id)} {row.locator.number}쪽"


def _period_class(period):
    shape = "quarter" if period.quarter else "half" if period.half else "year" if not period.months else "months"
    return f"{period.basis}_{shape}" if period.basis else f"unstated_{shape}"


def prepare(question, allowed, labels, recheck, resolver, source=None):
    """A numeric_lookup packet for a company's source-labelled cell(s), a hold with its reason, or None.

    ``source`` is the one report chosen in the report selector when the question names no company or title
    (structured_query.selected_source): its registered publisher is then the company (2026-12-08).
    """
    if _EXPLANATORY.search(question):
        return None
    resolution = resolver.resolve(question)
    targets = resolution.targets
    if not targets and source is not None and source in resolver.publishers:
        targets = (resolver.publishers[source],)
    if resolution.issue or resolution.sources or len(targets) != 1:
        return None
    company, = targets
    documents = company_documents(company, resolver)
    if not documents:
        return None
    text = _year_with_its_quarter(companies.strip(question, resolution))
    for document in contracts.referenced_documents(text, labels):
        if document not in documents:
            return None  # a title of another document decides the source; leave it to that route
    cells = list(_cells(row for row in allowed if row.document_id in documents))
    words = _metric_words(text, cells)
    if not words or len(words) > 1 and not listed(text, words):
        return None  # no row of this company named, or several metrics not listed together: other routes decide
    if holds := contracts.question_holds(question):
        return held_question(holds)
    if not query_periods(text, annual=True) and not unresolved_partial_periods(text) and not _plain_request(text, words, cells):
        return None  # no period and more asked than a value: the other routes decide
    # A plain value question without a period goes on and is held with that said ("질문에 기간이 없습니다 …",
    # 2026-12-08); before, it returned nothing and only pages were listed.
    packet = _packet()
    answered = sum(answer_into(packet, f"op{index}", company, text, word, heads, cells, labels, recheck, resolver)
                   for index, (word, heads) in enumerate(_ordered(text, words), 1))
    for index, word in enumerate(_listed_without_row(text, words), len(words) + 1):
        _hold(packet, f"op{index}:1", f"질문의 '{word}' 값은 {company}의 원문 표에서 찾지 못했습니다. "
                                      "다른 지표의 값으로 대신하지 않았습니다.", [], labels, recheck)
    complete = all(op["status"] == "ok" for op in packet["operations"])
    packet["status"] = ("answered" if answered == len(words) and complete else "partial" if packet["facts"]
                        else "insufficient")
    if answered and _calculation_requested(text) and not packet["calculations"]:
        # This route reads one period per metric; a change or rate it was asked for is not computed, so the
        # question is not reported as answered.
        packet["status"] = "partial"
        packet["limitations"].append({"status": "calculation_not_performed", "note": _CALCULATION_NOTE})
    return packet


_LONE_QUARTER = re.compile(r"(?<![\w~～–·,-])([1-4])\s*분기")
_WHOLE_YEAR = re.compile(r"연간|한\s*해|annual|full.year", re.I)


def _year_with_its_quarter(text):
    """"3분기 매출액 2026년 기준으로": one plain year and one plain quarter written apart are that year's quarter,
    written together here so every later step reads one period (2026-12-08; it was held as two periods).

    Anything more is left as written and held as before: another period, a range or pair of quarters, a fiscal or
    calendar word on the year, a cumulative or whole-year word, a calculation between periods.
    """
    periods, unread = query_periods(text, annual=True), unresolved_partial_periods(text)
    if (len(periods) != 1 or len(unread) != 1 or not _LONE_QUARTER.fullmatch(unread[0])
            or _CUMULATIVE.search(text) or _WHOLE_YEAR.search(text) or _calculation_requested(text)):
        return text
    span, period = periods[0]
    found = [match for match in _LONE_QUARTER.finditer(text) if not span.start() <= match.start() < span.end()]
    if period.quarter or period.half or period.months or period.basis or len(found) != 1:
        return text
    pieces = sorted([(span.start(), span.end(), f"{period.year}년 {found[0][1]}분기 "), (*found[0].span(), " ")])
    (a, b, first), (c, d, second) = pieces
    written = text[:a] + first + text[b:c] + second + text[d:]
    read = query_periods(written, annual=True)
    if (len(read) != 1 or unresolved_partial_periods(written)
            or (read[0][1].year, read[0][1].quarter, read[0][1].basis) != (period.year, found[0][1], None)):
        return text
    return written


_CALCULATION_NOTE = ("질문한 계산(증감·비율, 기준 수치와의 비교)은 하지 않았습니다. 이 경로는 기간 하나의 원문 값만 "
                     "읽어 값만 보였습니다. 증감을 원하면 비교할 두 기간을 각각 적어 주세요(예: 2025년 3분기와 2026년 3분기).")
_CALCULATION_WORDS = ("대비", "보다", "늘었", "줄었", "늘고", "줄고", "증가했", "감소했", "증감", "변화", "넘었", "넘어",
                      "넘나", "넘는", "넘을", "초과", "웃돌", "밑돌", "상회", "하회", "미만", "이상인", "이하인", "달성", "도달")
_SUBDIVISION = re.compile(r"부문|사업부|세그먼트|segment|division|지역|권역|사업별|제품별|품목별", re.I)


def held_question(holds):
    """A packet holding the question for what it leaves undecided (the shared value-question holds)."""
    packet = _packet()
    for index, reason in enumerate(dict.fromkeys(holds), 1):
        packet["limitations"].append({"slot_id": f"op{index}:1", "status": "clarification", "note": reason})
        packet["slots"].append({"slot_id": f"op{index}:1", "kind": "metric", "status": "needs_clarification",
                                "found_by": None, "markers": []})
        packet["operations"].append({"id": f"op{index}", "kind": "clarification", "status": "withheld",
                                     "fact_ids": []})
    return packet


def _conversion(text):
    from .structured_query import _conversion_request  # structured_query imports this module lazily
    return _conversion_request(text)


def _convert(fact, label):
    """(conversion, None) for a unit of the same kind, else (None, reason). The original value is kept."""
    from .structured_query import _QUESTION_UNIT
    target = _QUESTION_UNIT(label)
    if target is None:
        return None, f"요청한 단위 '{label}'을 확인하지 못해 원문 단위로만 제공합니다."
    base, scale = target
    if base != fact["unit"]:
        if base in _CURRENCY_UNITS and fact["unit"] in _CURRENCY_UNITS:
            return None, "다른 통화로 환산하려면 기준일과 확인된 환율이 필요합니다. 원문 통화로만 제공합니다."
        return None, "원문과 요청 단위의 종류가 달라 직접 환산할 수 없습니다. 원문 단위로만 제공합니다."
    with localcontext() as context:
        context.prec = 320
        value = format(Decimal(fact["canonical_value"]) / Decimal(scale), "f")
    if "." in value:
        value = value.rstrip("0").rstrip(".")
    formula = f"{fact['value']} × {fact['scale']} ÷ {scale} = {value}"
    return {"value": value, "unit": base, "scale": scale, "formula": formula}, None


_CURRENCY_UNITS = frozenset({"USD", "JPY", "EUR", "KRW", "CNY", "GBP"})
_BARE_SCALES = frozenset({"조", "억", "십억", "백억", "천억", "백만", "천만", "만", "천"})


def _calculation_requested(text):
    from .structured_query import _CALCULATION_REQUEST  # structured_query imports this module lazily
    folded = text.casefold()
    return any(term.casefold() in folded for term in (*_CALCULATION_REQUEST, *_CALCULATION_WORDS))


def company_documents(company, resolver):
    return {doc for doc, publisher in resolver.publishers.items() if publisher == company}


def metric_words(text, rows):
    """Question words naming row heads of these visible rows: {word: {(document, head)}}."""
    return _metric_words(text, list(_cells(rows)))


def _ordered(text, words):
    return sorted(words.items(), key=lambda item: text.casefold().find(item[0]))


_JOINED = r"\s*(?:과|와|및|,|그리고|and)\s*"


def listed(text, words):
    """True when the metric words are written as one list ("매출과 영업이익", "A, B 및 C")."""
    ordered = [word for word, _ in _ordered(text, words)]
    folded = text.casefold()
    return all(re.search(re.escape(a) + _JOINED + re.escape(b), folded)
               for a, b in zip(ordered, ordered[1:]))


# Words that ask, join, present or name the whole company: they do not say which value is meant.
_PLAIN_WORDS = (
    "원문", "보고서", "자료", "표", "공시", "표시", "수치", "숫자", "금액", "값", "실적", "경영실적", "발표", "기준", "연결",
    "회계", "연간", "연도", "분기", "동기", "같은", "전년", "전분기", "전체", "전사", "회사", "기업", "총", "두", "각각",
    "차이", "증가율", "감소율", "변화율", "비교", "어떻게", "얼마나", "얼마", "무엇", "뭐", "몇", "어느", "정도", "좀", "한번",
    "알려줘", "알려", "주세요", "보여", "찾아", "정리해", "계산해", "말해", "해 줘", "줘", "세요", "나요", "인가요", "인가",
    "입니까", "였는지", "인지", "이야", "이다", "였", "야", "만", "은", "는", "을", "를", "과", "와", "의", "에서", "에", "및",
    "이", "가", "로", "으로", "도", "고", "어", "요", "보다", "단위", "환산", "변환", "대비", "퍼센트", "그래프", "차트",
    "도표", "시각화", "조", "억", "십억", "백만", "천", "원", "엔", "달러", "유로", "위안", "미", "대", "했", "됐", "되었",
    "해줘", "해주세요", "해", "하면", "줄래", "주실",
)
_PLAIN_ENGLISH = ("what", "was", "is", "are", "the", "of", "in", "for", "at", "to", "how", "much", "many", "tell", "me",
                  "show", "please", "and", "vs", "total", "consolidated", "results", "result", "reported", "company",
                  "quarter", "fiscal", "year", "value", "figure", "amount", "unit", "convert", "into", "million",
                  "billion", "trillion", "won", "yen", "krw", "jpy", "usd", "eur", "dollars", "dollar")
_TRAILING_PARTICLE = re.compile("(?:에서|으로|은|는|이|가|을|를|의|에|로|과|와|도|만)$")
_ASKED_NUMBER = re.compile(r"(?<![\w.])\d[\d,.]*\s*(?:%p|%|[조억만천]|십억|백만)?")


def _plain_word():
    from .structured_query import _CALCULATION_REQUEST  # structured_query imports this module lazily
    korean = sorted({*_PLAIN_WORDS, *_CALCULATION_REQUEST, *_CALCULATION_WORDS}, key=len, reverse=True)
    return re.compile("(?:" + "|".join(map(re.escape, korean)) + r"|[^\w]|_|(?<![A-Za-z])(?:"
                      + "|".join(_PLAIN_ENGLISH) + r")(?![A-Za-z]))*", re.I)


def _narrowing_words(text, cells, metric, periods, unread):
    """Question words that none of the metric names, periods, named row levels and asking words account for.

    Each such word narrows the value to something (a product, a subsidiary, a region, a reporting basis) that no row
    of the company's table names, so the company-wide cell would answer another question than the one asked.
    """
    rest = text
    for start, end in sorted(((span.start(), span.end()) for span, _ in periods), reverse=True):
        rest = rest[:start] + " " * (end - start) + rest[end:]
    # Metric words of the term table name a metric, not a part of the company: another listed metric
    # ("영업이익과 영업이익률") is held on its own slot, and one written elsewhere ("판매 실적에서") asks for nothing.
    known = [*unread, *_metric_words(text, cells), *metric_terms.question_words(),
             *(_norm(level) for _, cell in metric for level in cell["row_path"][1:])]
    if target := _conversion(text):
        known.append(target)
    for name in sorted(filter(None, known), key=len, reverse=True):
        rest = re.sub(re.escape(name), lambda found: " " * len(found[0]), rest, flags=re.I)
    rest = _ASKED_NUMBER.sub(" ", rest)
    plain = _plain_word()
    left = []
    for token in rest.split():
        token = token.strip(".,!?·:;()[]'\"‘’“”~-–")
        if token and not plain.fullmatch(token):
            bare = _TRAILING_PARTICLE.sub("", token)   # for the note only: "미국의" is shown as "미국"
            left.append(bare if len(token) > 2 and len(bare) > 1 else token)
    return list(dict.fromkeys(left))


def _plain_request(text, words, cells):
    """True when nothing but the metric names and asking words is left of a question that states no period."""
    for heads in words.values():
        rows = [(row, cell) for row, cell in cells if (row.document_id, _norm(cell["row_path"][0])) in heads]
        if _narrowing_words(text, cells, _segment_cells(text, rows), [], []):
            return False
    return True


# A four-digit year written alone ("2026 매출액"): not read as a period without 년, a basis or a quarter.
_BARE_YEAR = re.compile(r"(?<![\w.,'’])(?:19|20)\d\d(?![\w.,%])")


def answer_into(packet, op, company, text, word, heads, cells, labels, recheck, resolver):
    """Append one company's value of one metric word to the packet, or its hold. True when answered."""
    slot = f"{op}:1"
    by_document = {}
    for document, head in heads:
        by_document.setdefault(document, set()).add(head)
    if any(len(found) > 1 for found in by_document.values()):
        choices = sorted({head for found in by_document.values() for head in found})
        return _hold(packet, slot, f"질문의 '{word}'는 같은 원본의 여러 행({', '.join(choices)})에 해당합니다. "
                                   "행 이름을 하나만 지정해 주세요.", [], labels, recheck)
    target = _conversion(text)
    if target == "":
        return _hold(packet, slot, f"질문이 '{word}' 값의 단위 환산을 요청했지만 바꿀 단위가 적혀 있지 않습니다. "
                                   "원하는 단위(예: 조 원, 십억원, million yen)를 알려 주세요.", [], labels, recheck)
    rows_of_metric = [(row, cell) for row, cell in cells if (row.document_id, _norm(cell["row_path"][0])) in heads]
    metric = _segment_cells(text, rows_of_metric)
    if metric and all(len(cell["row_path"]) == 1 for _, cell in metric) and _SUBDIVISION.search(text):
        choices = sorted({_norm(cell["row_path"][1]) for _, cell in rows_of_metric if len(cell["row_path"]) > 1})
        reason = (f"하위 구분 행 이름을 하나 지정해 주세요. 고를 수 있는 '{word}' 하위 행: {', '.join(choices)}"
                  if choices else f"{company} 자료의 '{word}' 행에는 하위 구분 행이 없습니다")
        return _hold(packet, slot, f"질문이 하위 구분(부문·사업부·지역 등)을 묻지만 이름을 대지 않았습니다. {reason}. "
                                   "전체 값으로 대신하지 않았습니다.", metric, labels, recheck)
    headers = list(dict.fromkeys(" / ".join(" ".join(part.split()) for part in cell["column_path"])
                                 for _, cell in metric if cell.get("column_path")))
    shown = ", ".join(headers) or "없음"
    rows_named = ", ".join(f"'{head}'" for head in sorted({head for _, head in heads}))
    if _ASKED_FORECAST.search(text):
        # Columns marked as forecast, plan, target or guidance are not read as values on this route, and an
        # unmarked or results column is not that value (lead decision 2026-12-06, D1).
        # The note must not deny the columns it lists ("2026f"): it says what this route does (2026-12-08).
        return _hold(packet, slot, f"질문이 '{word}'의 전망·예상·계획·목표·가이던스 값을 묻습니다. 표의 행 이름과 열 "
                                   f"머리글만으로는 전망·계획 열의 값을 확정하지 않습니다({company} 자료 {rows_named} 행의 "
                                   f"열: {shown}). 실적 값으로 대신하지 않았습니다.", metric, labels, recheck)
    periods, unread = _periods(text)
    if narrowing := _narrowing_words(text, cells, metric, periods, unread):
        named = ", ".join(f"'{item}'" for item in narrowing)
        return _hold(packet, slot, f"질문의 {named}에 해당하는 행이나 구분을 {company} 자료의 {rows_named} 행에서 찾지 못했습니다"
                                   f"(읽힌 열: {shown}). 회사 전체 값으로 대신하지 않았습니다. 전체 값을 원하면 그 말을 "
                                   "빼고 물어 주세요.", metric, labels, recheck)
    pair = len(periods) == 2 and not unread and _calculation_requested(text)
    if not pair and (len(periods) != 1 or unread):
        asked = ", ".join(dict.fromkeys([*(_period_text(span) for span, _ in periods), *unread]))
        bare = ", ".join(f"'{year}'" for year in dict.fromkeys(_BARE_YEAR.findall(text)))
        reason = (f"질문의 기간({asked})은 읽었지만 연도와 함께 하나의 기간으로 정하지 못했습니다. "
                  if unread else f"질문의 기간({asked})이 둘 이상입니다. " if periods
                  else f"질문의 {bare}은(는) 연도 표시(년)나 분기가 없어 기간으로 읽지 않았습니다. " if bare
                  else "질문에 기간이 없습니다. ")
        return _hold(packet, slot, f"{reason}{company} 자료의 {rows_named} 행에서 읽힌 열: {shown}. "
                                   "연도와 기간을 하나로 지정해 주세요.", metric, labels, recheck)
    if pair:
        periods = sorted(periods, key=lambda item: _chronology(item[1]))
        if blocker := _pair_blocker(periods):
            return _hold(packet, slot, f"두 기간({', '.join(_period_text(span) for span, _ in periods)})의 '{word}' "
                                       f"비교를 하지 않았습니다 — {blocker}.", metric, labels, recheck)
    chosen = []
    for span, wanted in periods:
        selected = _select(text, span, wanted, metric, company, word, rows_named, shown, labels, resolver)
        if isinstance(selected, Hold):
            note = selected.note
            if pair:
                note = (f"두 기간 비교를 하지 않았습니다. 두 칸이 각각 답 조건을 모두 통과해야 계산합니다 — "
                        f"{_period_text(span)}: {note}")
            return _hold(packet, slot, note, selected.context, labels, recheck, conflict=selected.conflict)
        chosen.append((wanted, *selected))
    if pair:
        return _compare_into(packet, op, slot, company, word, chosen, target, metric, labels, recheck)
    (wanted, group, held), = chosen
    recheck(row for row, _ in group)
    refs = [_reference(packet, row, cell, company, wanted, labels, slot) for row, cell in group]
    first = _emit(packet, refs, held, labels)
    status = "ok"
    if target in _BARE_SCALES and first["unit"] == "KRW":
        target += "원"  # "조 단위로" asked of a won value is 조원 (2026-12-08); of any other unit it is not guessed
    if target:
        conversion, issue = _convert(first, target)
        if issue:
            status = "partial"
            packet["limitations"].append({"operation_id": op, "status": "conversion_unsupported", "note": issue})
        else:
            first["conversion"] = conversion
            separator = "" if target in ("대", "%", "%p") else " "
            packet["summary"].append(f"{target} 단위 환산값 {conversion['value']}{separator}{target} [{first['marker']}] "
                                     f"— 계산식 {conversion['formula']}")
    packet["slots"].append({"slot_id": slot, "kind": "metric", "status": "satisfied", "found_by": BINDING,
                            "markers": [ref["marker"] for ref in refs]})
    operation = {"id": op, "kind": "lookup", "status": status, "fact_ids": [first["fact_id"]]}
    if "conversion" in first:
        operation["conversion"] = first["conversion"]  # where the screen reads a conversion (structured form)
    packet["operations"].append(operation)
    return True


@dataclass(frozen=True)
class Hold:
    note: str
    context: list
    conflict: bool = False


def _select(text, span, wanted, metric, company, word, rows_named, shown, labels, resolver):
    """(readings that may be answered, readings held with their reason) for one asked period, or a Hold."""
    cumulative = bool(_CUMULATIVE.search(text))
    matched, mismatched = [], []
    for row, cell in metric:
        period = _header_period(cell)
        if period is None or period.key != wanted.key:
            continue
        if period.basis != wanted.basis:
            mismatched.append(f"원문 열 '{' / '.join(cell['column_path'])}'에는 "
                              f"{'회계' if 'fiscal' in (period.basis, wanted.basis) else '달력'} 기준 표기가 "
                              f"{'없' if period.basis is None else '있'}어 질문의 기간과 같은 기간으로 보지 않았습니다")
        elif cumulative:
            mismatched.append(f"원문 열 '{' / '.join(cell['column_path'])}'에는 누적 여부가 표기되지 않아 "
                              "누적 값으로 답하지 않았습니다")
        else:
            matched.append((row, cell))
    asked = _period_text(span)
    if not matched:
        # Columns that carry the asked year but were not read as that period: name each with what blocks it.
        near = {}
        for row, cell in metric:
            header = " / ".join(" ".join(part.split()) for part in cell.get("column_path", ()))
            if _header_period(cell) is not None or not re.search(rf"(?<!\d){wanted.year}(?!\d)", header):
                continue
            blocks = []
            if reason := _check(cell, row, company, resolver):
                blocks.append(reason)
            if re.fullmatch(rf"{wanted.year}\s*(?:[A-Za-z]{{1,2}}\)?|\*+|\([A-Za-z]{{1,2}}\))", header):
                blocks.append("질문 연도와 함께 기간 외 표기가 붙어 있어 같은 기간으로 보지 않았습니다")
            else:
                blocks.append(f"열 머리글이 질문 기간({asked})과 같은 기간 표현으로 읽히지 않았습니다")
            near.setdefault(header, list(dict.fromkeys(blocks)))
        if mismatched:
            reason = "; ".join(dict.fromkeys(mismatched))
        elif near:
            reason = (f"{company} 자료의 {rows_named} 행에 질문 연도가 적힌 열은 있지만 값으로 쓰지 않았습니다 — "
                      + "; ".join(f"열 '{header}': {', '.join(blocks)}" for header, blocks in near.items()))
        else:
            reason = (f"{company} 자료의 {rows_named} 행에서 머리글이 질문 기간({asked}) 하나로만 읽히는 열이 "
                      f"없습니다(읽힌 열: {shown})")
        return Hold(f"{reason}. 다른 기간의 값으로 대신하지 않았습니다.", metric)
    held, good = [], []
    for row, cell in matched:
        reason = _check(cell, row, company, resolver)
        (held.append((row, cell, reason)) if reason else good.append((row, cell)))
    if not good:
        reasons = "; ".join(dict.fromkeys(f"{_where(row, labels)}: {reason}" for row, _, reason in held))
        return Hold(f"{company} {asked} '{word}' 값을 확정하지 않았습니다 — {reasons}.", metric)
    readings = {}
    for row, cell in good:
        readings.setdefault((number(cell["raw"])[0], _unit_of(cell)[1:]), []).append((row, cell))
    if len(readings) > 1:
        values = "; ".join(f"{_where(row, labels)} {cell['raw']}" for group in readings.values() for row, cell in group)
        return Hold(f"{company} {asked} '{word}' 값이 원본마다 다릅니다({values}). 한 값으로 확정하지 않았습니다.", [],
                    conflict=True)
    group, = readings.values()
    return group, held


def _emit(packet, refs, held, labels):
    """Add one confirmed value (its first reading, with the others as support) and its notes; return the fact."""
    first = dict(refs[0], support_markers=[ref["marker"] for ref in refs])
    packet["facts"].append(first)
    packet["summary"].append(f"{first['entity']} · {first['label']} · 원문 열 '{first['column']}' (원문 표시값) — "
                             f"{first['raw']} {first['raw_unit']} [{first['marker']}]")
    note = _ANSWER_LIMITATION.format(headers=f"'{first['column']}'")
    if not any(item.get("note") == note for item in packet["limitations"]):
        packet["limitations"].append({"status": "source_label_binding", "note": note})
    if word := first.get("column_status_word"):
        packet["limitations"].append({"status": "results_header", "note": (
            f"원문 열 머리글 '{first['column']}'의 '{word}'를 실적 표시로 읽어 그 기간의 실적 열로 보았습니다.")})
    if held:
        packet["limitations"].append({"status": "excluded_reading", "note": "; ".join(
            dict.fromkeys(f"{_where(row, labels)}: {reason}" for row, _, reason in held))})
    return first


# Question words asking for a forecast, plan, target or guidance rather than reported results (D1).
_ASKED_FORECAST = re.compile(r"전망|예상|예측|계획|목표|가이던스|(?<![A-Za-z])(?:guidance|forecasts?|outlooks?|"
                             r"projections?|plans?|targets?|estimates?)(?![A-Za-z])", re.I)
# A quarter or half written right after a dated one ("2026년 2분기와 3분기") takes that period's year and basis.
_FOLLOWING_PART = re.compile(r"\s*(?:과|와|및|,|하고|그리고|~|-|–)\s*(?P<part>[1-4]\s*분기|[상하]\s*반기)")
_PART_OF_KIND = {"분기": re.compile(r"[1-4]\s*분기"), "반기": re.compile(r"[상하]\s*반기")}


def _periods(text):
    """The asked periods and the partial markers left unread, after the one inheritance above."""
    periods = query_periods(text, annual=True)
    unread = unresolved_partial_periods(text)
    if len(periods) != 1 or len(unread) != 1:
        return periods, unread
    span, period = periods[0]
    follow = _FOLLOWING_PART.match(text, span.end())
    if not follow or " ".join(follow["part"].split()) != unread[0]:
        return periods, unread
    part = follow["part"]
    same_kind = _PART_OF_KIND[part[-2:]]
    if len(same_kind.findall(span[0])) != 1:
        return periods, unread
    written = same_kind.sub(lambda _: part, span[0])
    inherited = query_periods(written, annual=True)
    if (len(inherited) != 1 or unresolved_partial_periods(written)
            or inherited[0][1].basis != period.basis or inherited[0][1].year != period.year):
        return periods, unread
    return [periods[0], (PeriodSpan(follow.start("part"), follow.end("part"), written), inherited[0][1])], []


def _chronology(period):
    return (period.year, period.quarter or 0, period.half or 0, period.key)


def _pair_blocker(periods):
    """Why two asked periods are not compared as one change, or None."""
    (_, first), (_, second) = periods
    if first.key == second.key:
        return "두 기간이 같습니다"
    if first.basis != second.basis:
        return "두 기간의 기준(회계·달력)이 다릅니다"
    if _period_class(first) != _period_class(second):
        return "두 기간의 길이(연·반기·분기)가 다릅니다"
    return None


def _compare_into(packet, op, slot, company, word, chosen, target, metric, labels, recheck):
    """The change between two periods of one row of one table in one unit, with both original values."""
    (early, early_group, early_held), (late, late_group, late_held) = chosen
    pairs = [(a, b) for a in early_group for b in late_group
             if a[0].evidence_id == b[0].evidence_id and a[1].get("table") == b[1].get("table")
             and a[1].get("row") == b[1].get("row") and _unit_of(a[1])[1:] == _unit_of(b[1])[1:]]
    if not pairs:
        where = "; ".join(f"{_where(row, labels)} 행 '{' / '.join(cell['row_path'])}' 열 '{' / '.join(cell['column_path'])}' "
                          f"{cell['raw']} {_unit_of(cell)[0]}" for group in (early_group, late_group) for row, cell in group[:1])
        return _hold(packet, slot, f"두 기간의 '{word}' 값이 같은 원본 표의 같은 행·같은 단위에 있지 않아 비교하지 "
                                   f"않았습니다({where}).", metric, labels, recheck)
    (early_row, early_cell), (late_row, late_cell) = pairs[0]
    recheck((early_row, late_row))
    before = _emit(packet, [_reference(packet, early_row, early_cell, company, early, labels, slot)], early_held, labels)
    after = _emit(packet, [_reference(packet, late_row, late_cell, company, late, labels, slot)], late_held, labels)
    status = "ok"
    if target:
        status = "partial"
        packet["limitations"].append({"operation_id": op, "status": "conversion_unsupported",
                                      "note": "두 기간 비교에서는 단위 환산을 하지 않았습니다. 원문 단위로만 제공합니다."})
    common = {"orientation": "signed", "operand_fact_ids": [before["fact_id"], after["fact_id"]],
              "source_markers": [before["marker"], after["marker"]],
              "before": {key: before[key] for key in ("fact_id", "value", "period", "status", "locator")},
              "after": {key: after[key] for key in ("fact_id", "value", "period", "status", "locator")},
              "unit": after["unit"], "scale": after["scale"], "display_unit": after["raw_unit"]}
    delta = Decimal(after["value"]) - Decimal(before["value"])
    results = [{"id": f"{op}:change", "kind": "absolute_change", **common,
                "absolute": {"value": format(delta, "f"), "unit": after["raw_unit"], "scale": after["scale"]},
                "formula": f"{after['value']} − {before['value']} = {format(delta, 'f')} {after['raw_unit']}"}]
    denominator = Decimal(before["value"])
    if denominator > 0:
        rate = calc.percent_change(delta, denominator, 2)
        results.append({"id": f"{op}:rate", "kind": "relative_change", **common,
                        "relative": {"value": format(rate, "f"), "unit": "%", "denominator_fact_id": before["fact_id"],
                                     "denominator": format(denominator, "f"), "numerator": format(delta, "f"),
                                     "rounding": "ROUND_HALF_UP:2"},
                        "formula": f"({after['value']} − {before['value']}) ÷ {format(denominator, 'f')} × 100 = "
                                   f"{format(rate, 'f')}%"})
    else:
        status = "partial"
        note = f"기준 기간 값({before['raw']})이 0 이하라 증감률을 계산하지 않았습니다. 차이만 제공합니다."
        packet["calculation_refusals"].append({"id": f"{op}:rate", "reason": "non_positive_denominator", "note": note})
        packet["limitations"].append({"operation_id": op, "status": "calculation_refused", "note": note})
    from .structured_query import _calculation_line  # structured_query imports this module lazily
    for result in results:
        packet["calculations"].append(result)
        packet["summary"].append(_calculation_line(result))
    packet["question_contract"] = "numeric_change"
    packet["contract_description"] = contracts.CONTRACTS["numeric_change"]
    packet["slots"].append({"slot_id": slot, "kind": "metric", "status": "satisfied", "found_by": BINDING,
                            "markers": [before["marker"], after["marker"]]})
    packet["operations"].append({"id": op, "kind": "change", "status": status,
                                 "fact_ids": [before["fact_id"], after["fact_id"]]})
    return True


def _reference(packet, row, cell, company, period, labels, slot):
    unit_text, base, scale = _unit_of(cell)
    value = number(cell["raw"])[0]
    marker = f"S{len(packet['sources']) + 1}"
    parser = cell.get("parser", "")
    label = " / ".join(_norm(level) for level in cell["row_path"])
    header = " / ".join(cell["column_path"])
    locator = readers.locator_of(row) | {"observation": cell}
    fact = dict(fact_id=stable_id("fact", row.evidence_id, row.version, parser, cell["source_cell_id"]),
                source_cell_id=cell["source_cell_id"], entity=company, entity_source="document_publisher",
                region=None, metric_id=label, label=label, status="unknown", period=period.key,
                period_class=_period_class(period), fiscal_year_end=None, value=format(value, "f"), raw=cell["raw"],
                canonical_value=format(value * Decimal(scale), "f"), unit=base, scale=scale, raw_unit=unit_text,
                display_unit=unit_text, source_unit_labels=[declaration["text"] for declaration in cell.get("unit", ())],
                scenario=None, qualifier=None, evidence_id=row.evidence_id, document_id=row.document_id,
                version=row.version, locator=locator, binding=BINDING, source_parser=parser, column=header,
                source_period=header, source_label=label, series_label=None, numeric_encoding="source_unit",
                marker=marker, slot_id=slot, lines=[])
    if word := _header_reading(cell)[1]:
        fact["column_status_word"] = word  # the value comes from a column marked as results
    packet["sources"].append({key: fact[key] for key in
                              ("fact_id", "source_cell_id", "evidence_id", "document_id", "version", "locator", "marker",
                               "raw", "raw_unit", "source_unit_labels", "canonical_value", "binding")}
                             | {"label": labels.get(row.document_id, row.document_id),
                                "excerpt": f"{company} · {label} · {header} — {cell['raw']} {unit_text} [{marker}]",
                                "found_by": BINDING})
    return fact


def hold(packet, op, note):
    """A hold for an operation with no candidate rows at all (named for the caller's merged answers)."""
    return _hold(packet, f"{op}:1", note, [], {}, lambda rows: None)


def _hold(packet, slot, note, metric, labels, recheck, *, conflict=False):
    """A specific reason, with the company's page that holds the row as a place to check (no value)."""
    op = slot.split(":")[0]
    packet["limitations"].append({"slot_id": slot, "status": "conflict" if conflict else "missing_or_ambiguous",
                                  "note": note})
    packet["slots"].append({"slot_id": slot, "kind": "metric", "status": "missing", "found_by": None, "markers": []})
    packet["operations"].append({"id": op, "kind": "lookup", "status": "withheld", "fact_ids": []})
    if metric:
        row = metric[0][0]
        if not any(source["evidence_id"] == row.evidence_id for source in packet["sources"]):
            recheck((row,))
            marker = f"S{len(packet['sources']) + 1}"
            packet["sources"].append(dict(marker=marker, evidence_id=row.evidence_id, document_id=row.document_id,
                                          version=row.version, locator=readers.locator_of(row),
                                          label=labels.get(row.document_id, row.document_id), excerpt="",
                                          found_by="observation_context", context_only=True))
            packet["limitations"].append({"status": "source_context",
                                          "note": f"질문한 지표 행이 있는 원문 위치 [{marker}]를 확인할 수 있습니다."})
    return False
