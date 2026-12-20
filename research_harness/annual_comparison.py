"""Closed-form comparisons of annual amounts and changes in operating margin.

This path requires two named subjects, one metric, unambiguous periods, units
and scope. It never derives facts from a ranking, a model response or a title.
"""
from dataclasses import dataclass, replace
from decimal import Decimal, localcontext
import re

from .domain.calc import percent_change
from .measurements import normalize_quantity


_METRICS = {
    "영업이익": r"영업\s*이익(?!률)|\boperating (?:profit|income)\b(?! margin)",
    "매출액": r"매출(?:액)?(?!총|원가)|\b(?:revenues?|sales)\b",
    "순이익": r"(?:당기)?순이익|\bnet (?:profit|income)\b",
}
_YEAR = re.compile(r"(?<!\d)(?:19|20)\d{2}(?!\d)")
_FILING = re.compile(
    r"\b(?:issued|published|filed|dated)(?:\s+on)?\s*:?\s*(?:[0-9]{1,2}[\s./-]+)?"
    r"(?:[a-z]{3,9}[ .,\d-]{1,8})?(?:19|20)\d{2}(?:[-./]\d{1,2}){0,2}"
    r"|(?:발행일|공시일|정정일|게시일)\s*[:：]?\s*(?:19|20)\d{2}년?(?:[. /-]*\d{1,2}[월일]?){0,2}", re.I)
_GROWTH = re.compile(r"증가율|증감률|성장률|growth rate", re.I)
_OTHER_BASIS = re.compile(
    r"분기|반기|개월|\d월|잠정|예상|전망|추정|목표|누적|조정|예비|가이던스|약\s*\d|이상|이하|"
    r"\b(?:Q[1-4]|H[12]|quarter\w*|half|YTD|forecast\w*|estimated?|projected|target|adjusted|"
    r"preliminary|unaudited|approximately|about|guidance)\b", re.I)
_SCOPE = {"연결": r"연결|consolidated", "별도": r"별도|standalone|separate"}
_NUMBER = r"[+−-]?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]{1,12})(?:\.[0-9]{1,8})?"
_MONEY = re.compile(
    rf"(?<![\d,.(])(?:(USD|KRW|EUR|JPY)\s*({_NUMBER})(?:\s+(thousand|million|billion|trillion))?"
    rf"(?![a-z0-9_]|[.,]\d|\s+(?:thousand|million|billion|trillion))"
    rf"|({_NUMBER})\s*(십억|억|조|백만|천만|만|천)?\s*(원|미국 달러|미 달러|엔|유로))", re.I)


def metrics(text):
    return {label for label, pattern in _METRICS.items() if re.search(pattern, text, re.I)}


def without_filing_dates(text):
    return _FILING.sub("", text)


def _quantity(match):
    raw = match[2] or match[4]
    unit = " ".join(filter(None, (match[1], match[3]))) if match[1] else (match[5] or "") + match[6]
    return normalize_quantity(raw.replace(",", ""), row_unit=unit)


def amount_mentions(text):
    for match in _MONEY.finditer(text):
        if q := _quantity(match):
            yield match.start(), match.end(), (q.unit, q.amount)


def amounts(text):
    return {value for _, _, value in amount_mentions(text)}


def periods(question):
    years = sorted(set(map(int, _YEAR.findall(question))))
    if not (_GROWTH.search(question) or margin_change(question)):
        return years if len(years) == 1 else []
    if len(years) == 1 and re.search(r"전년|지난해|작년|year.over.year|yoy", question, re.I):
        return [years[0] - 1, years[0]]
    if len(years) == 2 and years[0] + 1 == years[1]:
        return years
    return []


def margin_change(question):
    return bool(re.search(r"영업\s*이익률|operating (?:profit )?margin", question, re.I)
                and re.search(r"퍼센트\s*포인트|%p|percentage points?", question, re.I))


def missing_periods(question, rows, primary):
    """An additional reading hint only. A period hit does not certify a value."""
    years = periods(question)
    wanted = metrics(question)
    if not wanted or not years:
        return []
    out = []
    for year in years:
        if str(year) not in rows[primary].text:
            for n, row in rows.items():
                if str(year) in row.text and metrics(row.text) & wanted:
                    out.append(n)
                    break
    return out


@dataclass(frozen=True)
class Operand:
    ref: str
    year: int
    assertion: str
    unit: str
    amount: Decimal
    fiscal: bool
    original: tuple[str, str] | None = None
    antecedent: str = ""


@dataclass(frozen=True)
class Calculation:
    summary: str
    operands: tuple[Operand, ...]
    gap_only: tuple[str, str] | None = None

    def render(self, proposed):
        """Retain a concise verdict only if it is exactly the verified winner and gap."""
        if any(op.original for op in self.operands):
            return self.summary + " 정정문이 가리킨 원문에 정정 수치를 반영했습니다."
        if self.gap_only:
            winner, gap = self.gap_only
            if re.fullmatch(rf"{re.escape(winner)}(?:이|가|은|는)\s+{re.escape(gap)}\s+더\s*"
                            r"(?:크다|큽니다|높다|높습니다|많다|많습니다)[.]?", proposed):
                return proposed
        return self.summary

    def supported(self, quotes):
        def compact(s):
            return "".join(s.lower().split())
        for op in self.operands:
            texts = [compact(q["text"]) for q in quotes if q["ref"] == op.ref]
            # Only the parser can supply an antecedent. Do not concatenate arbitrary excerpts.
            for part in (op.antecedent, op.assertion):
                if part and not any(compact(part) in text for text in texts):
                    return False
        return True

    def citations(self, quotes):
        """Keep the governing subject and period visible for a linked, abbreviated erratum."""
        extra = []
        for op in self.operands:
            if op.original:
                ref, text = op.original
                if not any(q["ref"] == ref and text in q["text"] for q in quotes + extra):
                    extra.append(dict(ref=ref, text=text))
        return extra


def _subject_prefix(prefix, name, year, scope):
    """Accept only a self-contained subject and period immediately governing the metric."""
    subject = rf"{re.escape(name)}(?:의|은|는|['’]s)?"
    period = rf"(?:(?:FY|fiscal year)\s*)?{year}(?:\s*(?:회계연도|년도|년))?"
    basis = rf"(?:{_SCOPE[scope]})" if scope else ""
    # No intervening entity, subsidiary, division or quoted speaker is allowed.
    return re.fullmatch(rf"(?:{subject}\s*{period}|(?:(?:in|for)\s+)?{period}\s*,?\s*{subject})"
                        rf"(?:\s+(?:reported|posted|recorded))?\s*{basis}", prefix, re.I) is not None


def named_company(question, shelf, doc):
    title = shelf.title(shelf.tag_of[doc])
    m = re.match(r"[a-zA-Z가-힣][a-zA-Z가-힣0-9.-]{1,30}(?=\s|$)", title)
    if m and re.search(rf"(?<![\w]){re.escape(m[0])}(?=\s|와|과|의|보다|은|는|이|가|,|[.?]|$)", question, re.I):
        return m[0]
    return None


def missing_subjects(question, shelf, documents, quotes, summary):
    """A matched citation may still be about a different company or a missing filing.

    For a named annual comparison, require a quoted amount per company before
    publishing a numeric verdict or ranking, even when no calculation was offered.
    """
    years, targets = periods(question), metrics(question)
    if len(documents) != 2 or len(years) != 1 or len(targets) != 1 or _OTHER_BASIS.search(question):
        return []
    if not (_MONEY.search(summary) or re.search(
            r"보다\s*(?:더\s*)?(?:높|낮|크|큰|작|많|적|앞)|더\s*(?:높|낮|크|큰|작|많|적)|우위|앞섰|앞선|"
            r"격차는|차이는|차액은|[%％]|\b(?:higher|lower|larger|exceeds?|outperformed)\b", summary, re.I)):
        return []
    names = [named_company(question, shelf, doc) for doc in documents]
    if not all(names) or len(set(names)) != 2:
        return []
    scopes = [k for k, v in _SCOPE.items() if re.search(v, question, re.I)]
    if len(scopes) > 1:
        return []
    scope = next(iter(scopes), "")
    metric, = targets

    def backed(doc, name):
        for quote in quotes:
            if quote["document_id"] != doc:
                continue
            for line in re.split(r"(?:[.!?](?:\s+|$)|[\n;])", quote["text"]):
                claim = re.search(_METRICS[metric], line, re.I)
                if (claim and _subject_prefix(line[:claim.start()].strip(), name, years[0], scope)
                        and metrics(line) == {metric} and amounts(line[claim.end():])):
                    return True
        return False

    return [name for doc, name in zip(documents, names) if not backed(doc, name)]


def _delivered(shelf, row):
    return row.evidence_id in shelf.read and shelf.delivered.get(row.evidence_id, "").startswith(row.text)


def _trailing_periods(line, ref, name, metric, scope, years):
    """The company and metric govern both clauses of 'X in 2022 and Y in 2023'."""
    basis = rf"(?:{_SCOPE[scope]})\s+" if scope else ""
    prefix = re.match(rf"{re.escape(name)}(?:['’]s)?\s+(?:(?:reported|posted|recorded)\s+)?"
                      rf"{basis}(?:{_METRICS[metric]})\s+(?:(?:of|was|is|at)\s+)?", line, re.I)
    if not prefix:
        return None
    parts = re.split(r"\s+and\s+", line[prefix.end():], flags=re.I)
    if len(parts) > 2:
        return None
    values = {}
    for part in parts:
        tail = re.fullmatch(r"(.+?)\s+(?:in|for)\s+((?:FY|fiscal year)\s*)?((?:19|20)\d{2})", part, re.I)
        if not tail or not (m := _MONEY.fullmatch(tail[1])) or not (qty := _quantity(m)):
            return None
        year = int(tail[3])
        if year in values or year not in years:
            return None
        values[year] = Operand(ref, year, line, qty.unit, qty.amount, bool(tail[2]))
    return values


def _apply_revision(found, ref, source_ref, text, name, metric, scope):
    """Bind one directed erratum to one earlier assertion, never to every amount on a page."""
    if not source_ref or _OTHER_BASIS.search(without_filing_dates(text)) or metrics(text) != {metric}:
        return False
    lines = [s for s in re.split(r"(?:[.!?](?:\s+|$)|[\n;])", text) if _MONEY.search(s)]
    if len(lines) != 1:
        return False
    statement, = lines
    matches = list(_MONEY.finditer(statement))
    if len(matches) != 1 or not (qty := _quantity(matches[0])):
        return False
    money = matches[0]
    before = statement[:money.start()].strip()
    if not re.fullmatch(r"(?:이다|이었다|입니다|이었습니다)?", statement[money.end():].strip()):
        return False
    target = re.search(_METRICS[metric], before, re.I)
    if not target:
        return False
    candidates = [op for op in found.values() if op.ref == source_ref and op.unit == qty.unit]
    stated = _YEAR.findall(before)
    if stated:
        candidates = [op for op in candidates if stated == [str(op.year)]]
    if len(candidates) != 1:
        return False
    old, = candidates
    prefix = before[:target.start()].strip()
    if not old.fiscal and re.search(r"\bFY\s*\d|회계연도|fiscal year", prefix, re.I):
        return False
    if not re.fullmatch(r"(?:은|는|이|가|:|was|is|of)?", before[target.end():].strip(), re.I):
        return False
    explicit = _subject_prefix(prefix, name, old.year, scope)
    if not explicit:
        # A short correction can inherit the subject from its explicit page link.
        # Reject a new company, a new basis or an unclear period.
        if not re.fullmatch(rf"(?:(?:the|final|audited|corrected|revised|figure|for|(?:FY\s*)?{old.year}년?|"
                            rf"확정|정정|수정된|최종)\s*)*", prefix, re.I):
            return False
    if re.search(r"not\s+(?:replace|supersede|final)|does not|대체하지|정정하지|미확정|"
                 r"추후|예정|보류|취소|\b(?:pending|provisional|withdrawn|cancelled)\b", text, re.I):
        return False
    found[old.year] = replace(old, ref=ref, assertion=statement.strip(), amount=qty.amount, antecedent="",
                              original=None if explicit else (old.ref, old.antecedent + old.assertion))
    return True


def _operands(shelf, doc, name, metric, scope, years, revisions):
    """Only delivered, unambiguous assertions. Unread competing amounts still block math."""
    rows = shelf.pages[doc]
    found = {}
    corrections = []
    for n, row in rows.items():
        ref = f"{shelf.tag_of[doc]}:p{n}"
        if ref in revisions:
            if not _delivered(shelf, row):
                return None
            corrections.append((ref, revisions[ref], row.text))
            continue
        if not row.text:
            return None
        if metric not in metrics(row.text):
            continue
        if not _delivered(shelf, row):
            return None
        antecedent = ""
        for line in re.split(r"(?:[.!?](?:\s+|$)|[\n;])", row.text):
            previous, antecedent = antecedent, ""
            if metric not in metrics(line):
                continue
            if metrics(line) != {metric} or _OTHER_BASIS.search(line):
                return None
            trailing = _trailing_periods(line.strip(), ref, name, metric, scope, years)
            if trailing:
                if found.keys() & trailing.keys():
                    return None
                found.update(trailing)
                continue
            dates = _YEAR.findall(line)
            if len(dates) != 1:
                return None
            year = int(dates[0])
            if year not in years:
                continue
            claims = list(re.finditer(_METRICS[metric], line, re.I))
            if len(claims) > 2 or (len(claims) > 1 and not scope):
                return None
            start = ""
            for i, claim in enumerate(claims):
                prefix = line[:claim.start()].strip()
                kind = next((k for k, v in _SCOPE.items() if re.search(rf"(?:{v})\s*$", prefix, re.I)), "")
                if bool(kind) != bool(scope):
                    return None
                if not i and not _subject_prefix(prefix, name, year, kind):
                    # A paired Korean annual statement may omit the repeated subject.
                    # Verify adjacency in the source before accepting separately quoted sentences.
                    if not (previous and len(claims) == 1 and year == years[-1] and not scope
                            and prefix == f"{year}년에는" and previous + ". " + line in row.text):
                        return None
                    start = previous + ". "
                tail = line[claim.end():claims[i+1].start() if i+1 < len(claims) else len(line)]
                money = list(_MONEY.finditer(tail))
                if len(money) != 1:
                    return None
                m = money[0]
                if not re.fullmatch(r"\s*(?:은|는|이|가|:|of|was|is|at)?\s*", tail[:m.start()], re.I):
                    return None
                # Validate even the skipped side of a paired standalone/consolidated sentence.
                suffix = tail[m.end():].strip()
                if i + 1 < len(claims):
                    if not re.fullmatch(r"(?:이며|이고|,)\s*(?:별도|연결)", suffix):
                        return None
                elif not re.fullmatch(r"(?:이다|이었다|입니다|이었습니다)?", suffix):
                    return None
                if kind != scope:
                    continue
                if year in found:
                    return None
                qty = _quantity(m)
                if qty is None:
                    return None
                if len(years) == 2 and year == years[0] and len(claims) == 1 and suffix:
                    antecedent = line
                assertion = line[:claim.end() + m.end()].strip()
                found[year] = Operand(ref, year, assertion, qty.unit, qty.amount,
                                      bool(re.search(r"\bFY\s*\d|회계연도|fiscal year", line, re.I)),
                                      antecedent=start)
    for ref, source_ref, text in corrections:
        if not _apply_revision(found, ref, source_ref, text, name, metric, scope):
            return None
    return [found[y] for y in years] if set(found) == set(years) else None


def _fmt(value):
    return format(value, ",f").rstrip("0").rstrip(".") if value.as_tuple().exponent < 0 else format(value, ",f")


_TOTAL = re.compile(r"합계|합산|합한|총합|더한|합과|(?<![가-힣])(?:합하|더하)면|\b(?:total|sum)\b", re.I)
_GAP = re.compile(r"차이|차액|더\s*(?:크|커|높|많|큰|낮|작|벌었|벌어)|앞서|격차|우위|difference|gap|higher", re.I)
_RELATIVE = re.compile(r"(?:작은|낮은|적은)\s*(?:쪽|회사|기업)?\s*대비\s*몇\s*(?:%|퍼센트)")
_PAIR_VALUES = re.compile(r"비교|각각|양사|각\s*회사|두\s*회사|compare|both companies", re.I)


def requests_math(question):
    return bool(_GAP.search(question) or _TOTAL.search(question) or _GROWTH.search(question)
                or margin_change(question) or (_PAIR_VALUES.search(question) and metrics(question)
                                                and periods(question)))


def claims_comparison(summary):
    return bool(_MONEY.search(summary) or _GAP.search(summary)
                or re.search(r"(?:보다|쪽이|더)\s*(?:높|낮|많|적|크|큰|작|앞)|우세|앞섰|높습니다|"
                             r"\d\s*(?:%|퍼센트|만\s*달러|억\s*달러)|\b(?:higher|lower|larger)\b", summary, re.I))


def _cited_quarter(shelf, cited, name, year, metric, scope):
    """A quarter can explain a limitation, never supply the requested annual operand."""
    basis = rf"(?:{_SCOPE[scope]})\s*" if scope else ""
    period = rf"(?:{year}년\s*([1-4])분기|Q([1-4])\s+{year}|{year}\s+Q([1-4]))"
    prefix = re.compile(rf"{re.escape(name)}(?:의)?\s*{period}\s*"
                        rf"{basis}(?:{_METRICS[metric]})(?:은|는|이|가|\s+(?:was|is|of))?\s*", re.I)
    for quote in cited:
        row = shelf.read.get(quote["evidence_id"])
        if not row or not _delivered(shelf, row):
            continue
        for line in re.split(r"(?:[.!?](?:\s+|$)|[\n;])", row.text):
            line = line.strip()
            m = prefix.match(line)
            if m and line in quote["text"]:
                money = _MONEY.match(line, m.end())
                if money and _quantity(money) and re.fullmatch(r"(?:이다|입니다|이었다|이었습니다)?", line[money.end():]):
                    return next(part for part in m.groups() if part)
    return None


def limited_disclosure(question, shelf, documents, quotes, output):
    """Render only supported facts when the requested calculation is not comparable."""
    years, wanted = periods(question), metrics(question)
    if len(documents) != 2 or len(years) != 1 or len(wanted) != 1 or _OTHER_BASIS.search(question):
        return False
    scopes = [k for k, pattern in _SCOPE.items() if re.search(pattern, question, re.I)]
    if len(scopes) > 1:
        return False
    scope = next(iter(scopes), "")
    metric, = wanted
    disclosed, withheld, quarters = [], [], []
    for doc in documents:
        name = named_company(question, shelf, doc)
        if not name:
            return False
        cited = [q for q in quotes if q["document_id"] == doc]
        ops = _operands(shelf, doc, name, metric, scope, years, {})
        if ops and Calculation("", tuple(ops)).supported(cited):
            disclosed.append((name, ops[0]))
        elif quarter := _cited_quarter(shelf, cited, name, years[0], metric, scope):
            quarters.append((name, quarter))
        elif not scope and any(re.fullmatch(rf"(?:The\s+)?(?:{re.escape(name)}(?:의|['’]s)?\s+)?{years[0]}년?\s*"
                              rf"(?:{_METRICS[metric]})(?:\s+(?:has not been|was not|is not) disclosed"
                              r"|(?:은|는|을|를)?\s*(?:미공시|공시하지 않았(?:다|습니다)))[.]?",
                              q["text"].strip(), re.I) for q in cited):
            withheld.append(name)
    if len(disclosed) == 2 and disclosed[0][1].unit != disclosed[1][1].unit:
        (left, a), (right, b) = disclosed
        summary = (f"인용한 금액은 {left} {a.unit} {_fmt(a.amount)}, {right} {b.unit} {_fmt(b.amount)}입니다. "
                   "통화가 달라 적용할 환율을 확인하기 전까지 금액 비교를 보류합니다.")
    elif len(disclosed) == len(quarters) == 1 and not disclosed[0][1].fiscal:
        name, quarter = quarters[0]
        summary = (f"{name}의 인용 수치는 {years[0]}년 {quarter}분기 기준입니다. "
                   f"두 회사의 연간 {metric}을 같은 기간으로 비교할 수 없어 계산을 보류합니다.")
    elif output["status"] == "partial" and len(disclosed) == len(withheld) == 1:
        name, op = disclosed[0]
        summary = (f"{name}의 {years[0]}년 {metric}은 {op.unit} {_fmt(op.amount)}입니다. "
                   f"{withheld[0]} 보고서에 미공시로 표시되어 차액은 보류했습니다.")
    else:
        return False
    output.update(status="partial", program_summary=True, summary=summary)
    return True


def _margin_operands(shelf, doc, name, years):
    """Annual rates already in percent must be subtracted in percentage points."""
    values = {}
    for n, row in shelf.pages[doc].items():
        if not re.search(r"영업\s*이익률|operating (?:profit )?margin", row.text, re.I):
            continue
        if not _delivered(shelf, row) or values:
            return None
        match = re.fullmatch(rf"{re.escape(name)}의\s*영업\s*이익률은\s*{years[0]}년\s*({_NUMBER})\s*%"
                             rf"에서\s*{years[1]}년\s*({_NUMBER})\s*%(?:로\s*변동했다)?[.]?", row.text.strip())
        if not match:
            return None
        for year, raw in zip(years, match.groups()):
            value = normalize_quantity(raw.replace(",", ""), row_unit="%")
            if not value:
                return None
            values[year] = Operand(f"{shelf.tag_of[doc]}:p{n}", year, match[0].rstrip("."), "%", value.amount, False)
    return list(values.values()) or None


def calculate(question, shelf, documents, *, revisions=None):
    """Offer a confirmed, program-rendered answer only for simple amount/rate comparisons."""
    margin = margin_change(question)
    targets, years = metrics(question), periods(question)
    if margin:
        if targets or revisions or len(years) != 2 or re.search(r"절대|연결|별도|회계연도|FY", question):
            return None
        targets = {"영업이익률"}
    if len(documents) != 2 or len(targets) != 1 or not years or _OTHER_BASIS.search(question):
        return None
    total = bool(_TOTAL.search(question))
    relative = bool(_RELATIVE.search(question))
    gap_requested = relative or _GAP.search(question) or re.search(r"비교|compare", question, re.I)
    if len(years) > 1 and (total or relative):
        return None
    # Do not replace a multi-part question with a narrower answer.
    remaining = _RELATIVE.sub("", question)
    if re.search(r"맞아|맞나요", question) and re.search(r"실제\s*(?:차이|차액)", question):
        # The user's proposed amount is never an operand.
        remaining = re.sub(r"맞아|맞나요|[\d,]+(?:천만|만|억|백만)?\s*(?:달러|원)", "", remaining)
    if relative:
        remaining = re.sub(r"백만\s*(?:미국\s*)?달러로\s*통일", "", remaining)
    if re.search(r"원인|이유|설명|근거를|평가|해석|분석|요약|전략|추이|표로|그래프|전망|가정|맞아|맞나요|"
                 r"기여|대비액|감소율|증감액|변화율|변동률|전년비|수익률|점유율|순위|전년도와|원으로|달러로|"
                 r"평균|중앙값|배율|비율|환산|통일|%(?!p)|얼마나.*비싼|소수점(?!\s*(?:둘째|두|2))", remaining):
        return None
    if re.search(r"\d", _YEAR.sub("", remaining)) or not requests_math(question):
        return None
    scopes = [k for k, v in _SCOPE.items() if re.search(v, question, re.I)]
    if len(scopes) > 1:
        return None
    scope = next(iter(scopes), "")
    metric, = targets
    names, values = [], []
    for doc in documents:
        name = named_company(question, shelf, doc)
        if not name:
            return None
        if any(name.casefold() in shelf.title(shelf.tag_of[other]).casefold()
               or any(name.casefold() in row.text.casefold() for row in shelf.pages[other].values())
               for other in documents if other != doc):
            return None
        operands = (_margin_operands(shelf, doc, name, years) if margin else
                    _operands(shelf, doc, name, metric, scope, years, revisions or {}))
        if not operands:
            return None
        names.append(name)
        values.append(operands)
    operands = tuple(op for pair in values for op in pair)
    if len({(op.unit, op.fiscal) for op in operands}) != 1 or any(op.amount < 0 for op in operands):
        return None
    if ("회계연도" in question or "FY" in question) and not operands[0].fiscal:
        return None
    if len(years) == 1 and re.search(r"대비|증가|증감|성장|작년|전년|작년도|감소|퍼센트", remaining):
        return None
    period = f"{years[-1]}{' 회계연도' if operands[0].fiscal else '년'}"
    heading = " ".join(filter(None, (period, scope, metric)))
    with localcontext() as context:
        context.prec = 60
        if margin:
            left, right = (b.amount - a.amount for a, b in values)
            delta = left - right
            heading += " 전년 대비 변동 폭"
            unit = gap_unit = "%p"
        elif len(years) == 2:
            if any(a.amount <= 0 for a, b in values):
                return None
            (a, b), (c, d) = values
            left = percent_change(b.amount - a.amount, a.amount, 2)
            right = percent_change(d.amount - c.amount, c.amount, 2)
            # Round the gap once, not the difference of the two rounded percentages.
            delta = percent_change(b.amount * c.amount - d.amount * a.amount, a.amount * c.amount, 2)
            heading += " 전년 대비 증감률"
            unit, gap_unit = "%", "%p"
        else:
            currency = operands[0].unit
            scale, unit = {"KRW": (10**8, "억 원"), "USD": (10**6, "백만 달러"),
                           "JPY": (10**6, "백만 엔"), "EUR": (10**6, "백만 유로")}[currency]
            left, right = (op.amount / scale for op in operands)
            delta, gap_unit = left - right, unit
        if relative and (min(left, right) <= 0 or ("달러" in question and operands[0].unit != "USD")):
            return None
        if (left == right) != (delta == 0):
            return None
        summary = f"{heading}은 {names[0]} {_fmt(left)}{unit}, {names[1]} {_fmt(right)}{unit}입니다."
        if total:
            summary += f" 합계는 {_fmt(left + right)}{unit}입니다."
        if not gap_requested:
            return Calculation(summary, operands)
        short = None
        if delta:
            winner = names[0 if delta > 0 else 1]
            gap = f"{_fmt(abs(delta))}{gap_unit}"
            summary += f" {winner} 쪽이 {gap} 더 높습니다."
            if relative:
                ratio = percent_change(abs(delta), min(left, right), 2)
                summary += f" 작은 금액 대비 {_fmt(ratio)}% 높습니다."
            if not (total or relative or len(years) > 1 or re.search(r"각각|금액|수치|양사|각\s*회사", question)):
                short = winner, gap
        else:
            summary += f" 두 값은 같으며 차이는 0{gap_unit}입니다."
        return Calculation(summary, operands, short)
