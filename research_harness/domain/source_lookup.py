"""Conservative guest lookups for otherwise unresolved questions.

Only return a source quotation or a physically addressed value. A rank, model
score, or an isolated number is never sufficient to bind a question to a value.
"""
from decimal import Decimal
import re

from . import calc, displayed_value, readers

_LOOKUP = re.compile(
    r"얼마|며칠|몇\s*[가-힣]|어느\s*부서|언제|무엇|번호|알려|증가율|증감률|비교|how (?:many|much|long)|what (?:is|was)", re.I)
_COMPARE = re.compile(r"비교|증가율|증감률|증감액|증가량|감소율|차이")
_PERIOD = re.compile(r"(?<!\d)(?:\d{4}년|(?:1[0-2]|[1-9])월|[1-4]분기)")
_TOKEN = re.compile(r"[a-z]+|\d+(?:[.,]\d+)?(?:년|월|분기)?|[가-힣]+")
_ENDING = re.compile(r"(?<=[가-힣])(?:에서는|에는|에서|으로|까지|부터|합니까|인가요|입니까|의|은|는|이|가|을|를|과|와|에|로)$")
_SKIP = set(("어느 얼마 몇 며칠 무엇 언제 얼마인가요 얼마야 알려줘 주세요 알려주세요 있나요 "
             "인가요 몇인가요 되나요 알려 보여줘 대해 사용한 이용한 숫자 하나요 과 와 의 에 는 은 을 를 무엇인가요 "
             "비교 비교하고 비교해 비교해줘 비교해주세요 줘 증가율 증감률 차이 증가량 증감액 어느정도 보고서 원문 "
             "how many much long did does the of with is was a an for in to").split())
# Normalize concepts in the question, not source sentences or output values.
_VARIANTS = {
    "수소": ("hydrogen",), "연료전지": ("fuel cell", "fuel cells"), "백금": ("platinum",),
    "촉매": ("catalyst", "catalysts"), "수명": ("lifetime", "service life", "lifespan"),
    "세라믹": ("ceramic",), "베어링": ("bearing", "bearings"), "권장": ("recommended",),
    "보관": ("storage",), "온도": ("temperature",), "압력": ("pressure",),
    "배터리": ("battery", "batteries"), "용량": ("capacity",), "출력": ("power",),
    "매출": ("매출액", "revenue"), "매출액": ("매출", "revenue"), "last": ("lifetime", "lasted"),
}
_UNITS = (
    (r"며칠|몇\s*일|how many days", r"일|days?"),
    (r"몇\s*시간|how many hours", r"시간|hours?"),
    (r"몇\s*도|온도|temperature", r"℃|°\s*C|도|degrees? Celsius"),
    (r"몇\s*대", r"대"), (r"몇\s*톤", r"톤|tonnes?"),
    (r"몇\s*개", r"개"), (r"몇\s*명", r"명"), (r"몇\s*킬로그램", r"kg|킬로그램"),
)
_NUMBER = r"(?<![\w.,+\-])\d+(?:,\d{3})*(?:\.\d+)?"
_NO_QUOTE = re.compile(r"아니|않았|추정|예상|이상|이하|초과|미만|취소|정정|\b(?:not|never|estimated|forecast)\b", re.I)
_BLOCK = re.compile(r"왜|이유|원인|설명|전망|(?:전년|지난|이번|작년|올해)|평균|합계|환산|계산|제외|제외한|기여도")


def _terms(q):
    q = re.sub(r"(?:얼마|무엇|며칠|몇\s*(?:시간|킬로그램|도|일|명|개|대|톤))(?:인가요|입니까|야|이야)?", " ", q)
    q = re.sub(r"\bhow many (?:hours|days)\b", " ", q.lower())
    terms = []
    for word in _TOKEN.findall(q):
        term = _ENDING.sub("", word)
        if word not in _SKIP and term not in _SKIP:
            terms.append(term)
    return terms


def _mentions(term, text):
    forms = [term, *_VARIANTS.get(term, ())]
    # English questions use a base verb after "did", whereas the source
    # often describes a completed measurement in the regular past tense.
    if re.fullmatch("[a-z]{4,}", term):
        forms.append(term + ("d" if term.endswith("e") else "ed"))
    return any(re.search(r"(?<!\w)" + re.escape(value) + r"(?:에서|에는|입니다|이다|으로|[의은는이가을를과와에로])?(?!\w)", text, re.I)
               for value in forms)


def _matches(terms, text):
    return all(_mentions(t, text) for t in terms)


def _packet(contract, description):
    return dict(question_contract=contract, contract_description=description, status="answered",
                slots=[], facts=[], calculations=[], calculation_refusals=[], conflicts=[],
                vintages=[], limitations=[], sources=[], retrieval_log=[], targeted_queries=[],
                explanations=[], summary=[], observations=[])


def _section_heading(row, locator):
    if row.locator.kind == "section" and (row.native or {}).get("heading"):
        locator["heading"] = row.native["heading"]


def _quote(row, text, labels, recheck, *, chart=False):
    recheck((row,))
    reply = _packet("source_quote", "원문에 적힌 내용과 위치를 함께 표시합니다.")
    reply["sources"].append(dict(marker="S1", evidence_id=row.evidence_id, document_id=row.document_id,
                                 version=row.version, label=labels.get(row.document_id, row.document_id),
                                 locator=readers.locator_of(row), found_by="source_quote", excerpt=text))
    _section_heading(row, reply["sources"][0]["locator"])
    reply["summary"].append(f"{text} [S1]")
    if chart:
        reply["contract_description"] = "그래프의 막대 위에 인쇄된 값과 아래의 기간을 맞춰 읽었습니다."
    return reply


def _sentences(row, terms, unit, department):
    if not (unit or department):
        return
    # Join a wrapped unit only. Do not turn adjacent table lines into sentences.
    text = re.sub(r"(?<=\d)\s*\n\s*(?=(?:hours?|days?|degrees?|시간|일)\b)", " ", row.text, flags=re.I)
    text = re.sub(r"(?i)(?<=degrees)\s*\n\s*(?=Celsius\b)", " ", text)
    for line in re.split(r"[\r\n]+|(?<=[.!?])\s+", text):
        line = line.strip()
        if (not 8 <= len(line) <= 240 or "|" in line or _NO_QUOTE.search(line)
                or not _matches(terms, line)):
            continue
        if department:
            if re.search(r"부서(?:는|가)\s*[가-힣A-Za-z]+(?:팀|실|부|과)(?:이다|입니다)[.。]?$", line):
                yield line
        elif len(re.findall(r"\d+(?:[.,]\d+)*", line)) == 1 and re.search(
                _NUMBER + r"\s*(?:" + unit + r")(?:이다|입니다|였다|이었다)?(?!\w)", line, re.I):
            yield line


def _matches_axis(terms, axis):
    return any(_mentions(t, axis) for t in terms)


def _cells(row, terms, periods, unit):
    native = row.native or {}
    if not (native.get("pdf_physical_tables") or (native.get("source_observations_v1") or {}).get("cells")):
        return
    # Check both dimensions of a physical cell. A word elsewhere on the page
    # cannot stand in for a missing period, row name or metric.
    context = " ".join(row.text.splitlines()[:2])
    cells = list(displayed_value.observations(row.document_id, row.version, row.locator, native))
    headers = {}
    for cell in cells:
        if cell.get("table") and cell.get("row") == 1 and not cell.get("row_label"):
            headers.setdefault(cell["table"], []).append(cell["raw"])
    for cell in cells:
        left, top = cell["row_label"], cell["header"]
        if not left or not top or cell.get("state") != "grounded":
            continue
        if (cell.get("footnotes") or cell.get("exceptions") or
                set(cell.get("limitations", ())) - {"header_band_from_type_contrast",
                                                     "unverified_business_binding", "no_visible_data_label"}):
            continue
        if not _matches_axis(terms, left) or not _matches_axis(terms, top):
            continue
        # Code/ID questions name the requested column. Product nouns in a
        # neighboring quantity header provide context, never the identifier.
        identifiers = set(terms) & {"번호", "코드", "품번", "모델명"}
        if identifiers and not _matches(identifiers, top):
            continue
        axes = left + " " + top
        if unit and not re.search(r"(?:^|[ (（])(?:" + unit + r")(?:[ )）]|$)", axes, re.I):
            continue
        if periods and not any(period in (left, top) for period in periods):
            continue
        header = " ".join(headers.get(cell.get("table"), [])) if identifiers else ""
        if not _matches([t for t in terms if t not in periods], " ".join((context, axes, header))):
            continue
        yield cell


_DECLARED_UNIT = re.compile(r"단위(?:는|[:：])?\s*([가-힣A-Za-z%]+?)(?:이다|입니다)?(?!\w)")


def _growth(cells, row, periods):
    # Allow arithmetic only within a single annual column, with an explicit
    # reporting basis, metric, unit and confirmation of the reported figures.
    if (len(cells) != 2 or len(periods) != 2 or periods[0] == periods[1]
            or not all(re.fullmatch(r"\d{4}년", p) for p in periods)):
        return None
    first, second = cells
    if (first["header"] != second["header"] or first.get("table") != second.get("table")
            or first.get("column") != second.get("column") or row.locator.kind != "page"
            or any(c.get("row_label") != p for c, p in zip(cells, periods))
            or any(not re.fullmatch(r"(?:\d{1,3}(?:,\d{3})+|\d{1,14})(?:\.\d{1,6})?", c["raw"])
                   or len(c["raw"]) > 21 for c in cells)):
        return None
    metric = re.fullmatch(r"(매출액?|판매량|생산량|영업이익|출하량)\s*\((억원|만원|원|대|개|톤)\)", first["header"])
    if not metric or re.search(r"가정|전망|잠정|예상|누적|정정|추정|연결|별도|제외|기준\s*변경|[*†]", row.text):
        return None
    unit = metric[2]
    declarations = _DECLARED_UNIT.findall(row.text)
    if set(declarations) != {unit} or not re.search(r"확정|실적", row.text):
        return None
    # Rebind both raw values to the grid. Display-only observations must not
    # silently acquire a fiscal scope or metric from surrounding prose.
    tables = (row.native or {}).get("pdf_physical_tables", [])
    if len(tables) != 1 or tables[0].get("notes") or tables[0]["table"] != first.get("table"):
        return None
    grid = {(c["row"], c["column"]): c["raw"] for c in tables[0]["cells"] if c["state"] == "visible"}
    if (len(grid) != len(tables[0]["cells"])
            or grid.get((1, 1)) not in {"회계 연도", "회계연도", "달력 연도", "달력연도"}
            or grid.get((1, first["column"])) != first["header"]
            or any(grid.get((c["row"], 1)) != c["row_label"]
                   or grid.get((c["row"], c["column"])) != c["raw"] for c in cells)):
        return None
    before, after = [Decimal(c["raw"].replace(",", "")) for c in cells]
    if before <= 0:
        return None
    delta = after - before
    rate = calc.percent_change(delta, before, 2)
    return (f"{metric[1]} {periods[0]} {before}{unit} → {periods[1]} {after}{unit} [S1] [S2] "
            f"· 증감 {delta:+}{unit} · 증감률 {rate:+}%")


def _table_reply(row, cells, labels, recheck, periods):
    recheck((row,))
    packet = _packet("displayed_value", "원문의 행과 열, 차트의 계열과 항목을 대조했습니다.")
    for i, cell in enumerate(cells, 1):
        source, observation, _ = displayed_value.present(row, cell, labels, f"S{i}")
        _section_heading(row, source["locator"])
        packet["sources"].append(source)
        packet["observations"].append(observation)
    if len(cells) == 2:
        result = _growth(cells, row, periods)
        if result:
            packet["summary"].append(result)
            packet["question_contract"] = "source_comparison"
            packet["contract_description"] = f"같은 표의 두 실적을 {periods[0]} 기준으로 비교했습니다."
        else:
            packet["status"] = "partial"
            packet["limitations"].append(dict(status="incomparable", note="원문 값은 찾았지만 기간·집계 기준 또는 단위가 불분명해 증감률 계산을 보류했습니다."))
    elif "series" in cells[0]:
        packet["question_contract"] = "chart_series"
        packet["contract_description"] = "원본 슬라이드에 저장된 차트 계열 값입니다. 그래프의 표시 형식과 다를 수 있습니다."
    else:
        packet["limitations"].append(dict(status="displayed_only", note=displayed_value.display_notice(cells[0])))
    return packet


_PAIR = re.compile(
    r"(?:(\d{4}년)\s+)?([가-힣A-Za-z0-9.&-]{2,32})(?:와|과|\s+및)\s+"
    r"([가-힣A-Za-z0-9.&-]{2,32}?)의\s+(?:(\d{4}년)\s+)?"
    r"(영업이익|매출액?|판매량|생산량|출하량)(?:을|를)?\s*비교(?:해\s*(?:줘|주세요))?[.?!\s]*")


def _paired_originals(entries, labels, recheck):
    """Two selected cells are independently addressable, not arithmetic operands."""
    recheck(tuple(row for row, _, _ in entries))
    packet = _packet("displayed_value", "두 원문의 표시값과 각각의 위치를 확인했습니다.")
    packet["status"] = "partial"
    for i, (row, cell, subject) in enumerate(entries, 1):
        marker = f"S{i}"
        source, observation, _ = displayed_value.present(row, cell, labels, marker)
        _section_heading(row, source["locator"])
        packet["sources"].append(source)
        packet["observations"].append(observation)
        packet["summary"].append(f'{subject} · {cell["header"]} · {cell["raw"]} [{marker}]')
    packet["limitations"].append(dict(status="incomparable",
        note="서로 다른 원문에서 찾은 표시값입니다. 기간과 집계 기준의 일치 여부를 확인하지 못해 계산을 보류했습니다."))
    return packet


def _company_cells(match, allowed, labels, recheck):
    before, left, right, after, metric = match.groups()
    if bool(before) == bool(after) or left == right:
        return None
    year = before or after
    found = {}
    for row in allowed:
        tables = (row.native or {}).get("pdf_physical_tables")
        if row.locator.kind != "page" or not tables:
            continue
        title = next((line.strip() for line in row.text.splitlines() if line.strip()), "")
        # Bind each company to a table heading, never to a file name or the retrieval score.
        names = [name for name in (left, right) if re.fullmatch(
            re.escape(name) + r"(?:\s+(?:연간|연도별|실적|매출액?|영업이익|판매량|생산량|출하량|현황|" +
            re.escape(year) + r"))*", title)]
        if len(names) != 1:
            continue
        name, = names
        for cell in _cells(row, [year, metric], [year], None):
            if cell["row_label"] != year:
                continue
            column = re.fullmatch(re.escape(metric) + r"\s*\((억원|만원|원|대|개|톤)\)", cell["header"])
            # A page title alone cannot bind a company to one of several tables.
            if (name in found or not column or len(tables) != 1 or tables[0].get("notes")
                    or tables[0]["table"] != cell.get("table")
                    or set(_DECLARED_UNIT.findall(row.text)) - {column[1]}):
                return None
            found[name] = row, cell, f"{name} {year}"
    if len(found) == 2 and found[left][1]["header"] == found[right][1]["header"]:
        return _paired_originals([found[left], found[right]], labels, recheck)
    return None


def complete(packet, question, allowed, labels, recheck):
    if (packet.get("question_contract") != "explanatory_synthesis" or packet.get("status") == "answered"
            or any(packet.get(key) for key in ("facts", "explanations", "operations", "observations",
                                               "conflicts", "calculations", "calculation_refusals"))
            or any(x["status"] not in {"no_contract_slots", "semantic_support_unverified",
                                       "no_question_word_in_evidence"} for x in packet["limitations"])
            or len(question) > 280 or not _LOOKUP.search(question) or _BLOCK.search(question)):
        return packet
    pair = _PAIR.fullmatch(question.strip())
    if pair and (pair[1] or pair[4]):
        originals = _company_cells(pair, allowed, labels, recheck)
        if originals is not None:
            return originals
        return {**packet, "status": "insufficient", "sources": [], "summary": [],
                "limitations": [dict(status="unconfirmed_lookup",
                                     note="두 기업의 기간·지표·단위가 일치하는 원문 값을 각각 하나씩 확인하지 못했습니다.")]}
    terms = _terms(question)
    if not 2 <= len(terms) <= 18 or len(set(terms)) < 2:
        return packet
    periods = list(dict.fromkeys(_PERIOD.findall(question)))
    compare = bool(_COMPARE.search(question))
    if len(periods) > 2 or compare != (len(periods) == 2):
        return packet
    unit = next((u for pattern, u in _UNITS if re.search(pattern, question, re.I)), None)
    department = "부서" in terms
    found = []
    for row in allowed:
        if not compare:
            for sentence in _sentences(row, terms, unit, department):
                found.append((row, "quote", sentence))
            chart = (row.native or {}).get("pdf_labelled_bars")
            if chart and len(periods) == 1 and periods[0] in chart["points"]:
                period = periods[0]
                context = " ".join(row.text.splitlines()[:2]) + " " + chart["caption"] + " " + period
                if (_matches(terms, context) and _matches_axis(terms, chart["caption"])
                        and (not unit or re.fullmatch(unit, chart["unit"]))):
                    value = chart["points"][period]["raw"]
                    found.append((row, "bar", f'{chart["caption"]} · {period} {value}{chart["unit"]}'))
        if periods or any(t in question for t in ("번호", "코드", "표", "값", "품번", "모델명")):
            for cell in _cells(row, terms, periods, unit):
                found.append((row, "cell", cell))
        if len(found) > (2 if compare else 1):
            break
    if len(found) == 1 and not compare:
        row, kind, value = found[0]
        if kind == "cell":
            return _table_reply(row, [value], labels, recheck, periods)
        return _quote(row, value, labels, recheck, chart=kind == "bar")
    if compare and len(found) == 2:
        by_period = {v["row_label"]: (row, v) for row, _, v in found}
        if set(by_period) == set(periods):
            (a, first), (b, second) = [by_period[p] for p in periods]
            if first["header"] == second["header"]:
                if a == b and first.get("table") == second.get("table"):
                    return _table_reply(a, [first, second], labels, recheck, periods)
                if (a.document_id, a.version) == (b.document_id, b.version) and a != b:
                    return _paired_originals([(*by_period[p], p) for p in periods], labels, recheck)
    # Never promote a semantically similar but unsupported candidate to an answer.
    reason = ("같은 조건에 해당하는 원문이 여러 곳입니다. 문서나 기준을 지정해 주세요." if found else
              "요청한 항목과 조건에 일치하는 값을 확인하지 못했습니다. 아래 검색 후보는 답변 근거로 확정되지 않았습니다.")
    return {**packet, "status": "insufficient", "summary": [], "sources": [],
            "limitations": [{"status": "unconfirmed_lookup", "note": reason}]}
