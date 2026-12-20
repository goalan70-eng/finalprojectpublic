"""Check directly reported quantities in a text answer against the actual citations."""
from dataclasses import dataclass
from decimal import Decimal
import re

from .annual_comparison import amount_mentions, metrics
from .measurements import normalize_quantity
from .reading_numbers import numbers_not_in
from .reading_text import fold


# Compare explicit quantities, never infer a unit from a bare table cell.
_NUMBER = r"(?:\d{1,3}(?:,\d{3})+|\d{1,12})(?:\.\d{1,8})?"
_COMPOUND = re.compile(
    rf"(?<![\d,.])([+-]?)({_NUMBER})\s*(조|억)\s*({_NUMBER})\s*(억|만)\s*(원|엔|유로)")
_QUANTITY = re.compile(
    rf"(?<![\d,.])([+-]?{_NUMBER})\s*"
    r"(%\s*p(?![a-z])|%\s*포인트|%|퍼센트(?:\s*포인트)?|percentage points?\b|percent\b|"
    r"(?:(?:thousand|million|billion|trillion)\s+)?(?:yen|euros?|US dollars?|vehicles?|people)\b|"
    r"(?:(?:[A-Za-z0-9-]+\s+){0,3})(?:EVSE|stations?|connectors?|ports?|chargers?)\b|"
    r"(?:천만|백만|십만|만|천|억)?\s*(?:명(?!칭)|건(?!설)|대(?!비|상|출|표)|톤|곳|개소|가구|세대|개사|회(?!사|계)))", re.I)
_COUNTER = re.compile(r"(건|곳|개소|가구|세대|개사|회)$")
_EN_COUNT = re.compile(r"\b(EVSE|stations?|connectors?|ports?|chargers?)$", re.I)
_MEASURE = re.compile(rf"(?<![\d,.])([+-]?{_NUMBER})\s*"
                      r"(킬로미터|미터|시간|분(?!기|의|류)|초(?!과)|km|m)(?![a-zA-Z0-9²³/])", re.I)
_SCALES = {"킬로미터": ("m", 1000), "km": ("m", 1000), "미터": ("m", 1), "m": ("m", 1),
           "시간": ("s", 3600), "분": ("s", 60), "초": ("s", 1)}
_YEAR = re.compile(r"(?<!\d)(?:19|20)\d{2}(?=\s*(?:년|회계연도)|\b(?!\s*(?:명|대|건|톤|곳|개소|가구|세대|개사|%|억원)))")


def mentions(text):
    """Return normalized values with offsets, preserving repeated claims and compound amounts."""
    text = re.sub(r"(?<!\d)([+-])(\s+)(?=\d)", lambda m: m[2] + m[1], fold(text))
    values = []
    for match in _COMPOUND.finditer(text):
        sign, a, high, b, low, base = match.groups()
        left = normalize_quantity(a.replace(",", ""), row_unit=high + base)
        right = normalize_quantity(b.replace(",", ""), row_unit=low + base)
        if left and right and left.scale > right.scale:
            value = left.amount + right.amount
            values.append((match.start(), match.end(), (left.unit, -value if sign == "-" else value)))
    if _COMPOUND.search(text):
        text = _COMPOUND.sub(lambda m: " " * len(m[0]), text)
    values.extend(amount_mentions(text))
    for match in _MEASURE.finditer(text):
        if any(start < match.end() and end > match.start() for start, end, _ in values):
            continue  # e.g. a compact money scale already parsed by amount_mentions
        unit, factor = _SCALES[match[2].lower()]
        values.append((match.start(), match.end(), (unit, Decimal(match[1].replace(",", "")) * factor)))
    for match in _QUANTITY.finditer(text):
        number, label = match.groups()
        counter = _COUNTER.search(label)
        en_count = None if counter else _EN_COUNT.search(label.strip())
        if en_count:
            noun = en_count[1].lower()
            base = noun if noun == "evse" else noun.rstrip("s")
            values.append((match.start(), match.end(), (base, Decimal(number.replace(",", "")))))
            continue
        unit = _COUNTER.sub(" units", label).strip() if counter else re.sub(r"%\s*포인트", "%p", label.strip())
        value = normalize_quantity(number.replace(",", ""), row_unit=unit)
        if value:
            base = counter[1] if counter else value.unit
            values.append((match.start(), match.end(), ("곳" if base == "개소" else base, value.amount)))
    return sorted(values)


def quantities(text):
    return {value for _, _, value in mentions(text)}


@dataclass(frozen=True)
class DatedValue:
    year: str
    unit: str
    amount: Decimal
    label: str
    document: str


_FROM_TO = re.compile(
    r"\s*(?P<label>[a-z][a-z &'-]{0,100}?)\s+(?P<verb>increased|rose|grew|decreased|fell|declined|dropped)"
    r"\s+from\s+(?P<first>.{1,64}?)\s+in\s+(?P<start>(?:19|20)\d{2})\s+to\s+"
    r"(?P<last>.{1,64}?)\s+in\s+(?P<end>(?:19|20)\d{2})\s*", re.I)


def _paired_change(clause, doc):
    """Only inherit a common subject across two bare, explicitly dated quantities."""
    m = _FROM_TO.fullmatch(clause)
    if not m or m["start"] >= m["end"]:
        return None
    pair = []
    for year, field in (("start", "first"), ("end", "last")):
        values = mentions(m[field])
        if len(values) != 1 or values[0][:2] != (0, len(m[field])):
            return None
        unit, amount = values[0][2]
        pair.append(DatedValue(m[year], unit, amount, m["label"], doc))
    a, b = pair
    falling = m["verb"].lower() in {"decreased", "fell", "declined", "dropped"}
    if a.unit != b.unit or a.amount == b.amount or (a.amount > b.amount) != falling:
        return None
    return pair


def _dated(text, doc=""):
    """Keep values with their governing year even when one quote contains several."""
    for clause in re.split(r"[;\n]|[.!?](?:\s+|$)", text):
        dates = list(_YEAR.finditer(clause))
        if not dates:
            continue
        if len(dates) == 2 and (pair := _paired_change(clause, doc)):
            yield from pair
            continue
        # English prose can put the date after the amount.
        before = clause[:dates[0].start()]
        after = bool(quantities(before) and re.search(r"\b(?:in|for)\s*(?:FY)?\s*$", before, re.I))
        shared = re.fullmatch(r"\s*([가-힣a-zA-Z ]+?)(?:은|는|이|가)\s*", before)
        for i, date in enumerate(dates):
            if after:
                fragment = clause[dates[i-1].end() if i else 0:date.start()]
            else:
                fragment = clause[date.end():dates[i+1].start() if i+1 < len(dates) else len(clause)]
            for part in re.split(r",\s+|\s+and\s+|이며\s+|이고\s+", fragment):
                label = re.split(r"[\d+\-−]", part, maxsplit=1)[0].strip(" ,:|")
                label = re.sub(r"^(?:회계연도|년도|년)\s*|(?:은|는|이|가)$", "", label).strip()
                if not label and shared:
                    label = shared[1]
                for unit, amount in quantities(part):
                    yield DatedValue(date[0], unit, amount, label, doc)


# A metric label (e.g. 증가율) is not itself a claim about the direction of change.
_FALL = re.compile(r"줄었|줄어|감소(?!율)|하락(?!률)|\b(?:decreas(?:e[ds]?|ing)|fell|falls?|declined?)\b", re.I)
_CHANGE = re.compile(rf"{_FALL.pattern}|늘었|늘어|증가(?!율)|상승(?!률)|\b(?:increas(?:e[ds]?|ing)|rose|rises?|grew)\b", re.I)
_STEADY = re.compile(r"변동(?:이)?\s*없|변화(?:가)?\s*없|그대로|동일|유지")


def _change_pair(question, facts):
    """Only order two dated observations of the same measure in one document."""
    if len(facts) != 2:
        return None
    first, last = sorted(facts, key=lambda f: f.year)
    if (first.year == last.year or first.unit != last.unit or first.document != last.document
            or not first.label or first.label != last.label):
        return None
    years = set(_YEAR.findall(question))
    if years and not years <= {first.year, last.year}:
        return None
    if re.search(r"전년|작년|지난해", question) and (
            int(first.year)+1 != int(last.year) or len(years) == 1 and last.year not in years):
        return None
    return first, last


def _change_series(question, summary, facts):
    """An extra metric may share a quote. Never pick operands by a matching difference."""
    if len(facts) <= 2 or not _CHANGE.search(summary):
        return facts
    stated = {(f.year, f.unit, f.amount) for f in _dated(summary)}
    groups = {}
    for fact in facts:
        label = fact.label
        if len(label) < 2:
            continue
        # Korean agent nouns can also appear as a verb modifying the counted people.
        if label not in question and not (len(label) >= 3 and label.endswith("자") and
                                          re.search(re.escape(label[:-1]) + r"(?:한|하|했|할)", question)):
            continue
        groups.setdefault((fact.document, label, fact.unit), []).append(fact)
    if len(groups) == 1:
        series, = groups.values()
        if len(series) == 2 and all((f.year, f.unit, f.amount) in stated for f in series):
            return series
    return facts


def _verified_change(question, summary, facts):
    direction = _CHANGE.search(summary)
    pair = _change_pair(question, facts)
    if not direction or not pair:
        return None
    first, last = pair
    delta = last.amount - first.amount
    if not delta or (delta < 0) != bool(_FALL.fullmatch(direction[0])):
        return None
    return ("%p" if first.unit == "%" else first.unit, abs(delta))


def trend_supported(question, summary, facts, texts, kind=None):
    """Check sign even for a one-word answer without a numeric difference."""
    directions = {"decrease" if _FALL.fullmatch(m[0]) else "increase" for m in _CHANGE.finditer(summary)}
    if not directions and _STEADY.search(summary):
        directions.add("unchanged")
    if kind and directions and directions != {kind}:
        return False
    if kind:
        directions.add(kind)
    if not directions:
        return True
    pair = _change_pair(question, facts)
    if pair:
        a, b = pair
        expected = "decrease" if b.amount < a.amount else "increase" if b.amount > a.amount else "unchanged"
        return directions == {expected}
    # A report may state a trend without giving the individual values.
    explicit = {"decrease" if _FALL.fullmatch(m[0]) else "increase"
                for text in texts for m in _CHANGE.finditer(text)}
    if any(_STEADY.search(t) for t in texts):
        explicit.add("unchanged")
    return directions <= explicit


def unsupported(summary, quotes, *, question="", inline_only=False, verified_gaps=(), kind=None):
    """Check stated quantities, dated attributions and explicitly derived values separately."""
    claims = quantities(summary).difference(verified_gaps)
    texts = [q["text"] for q in quotes]
    facts = {f for q in quotes for f in _dated(q["text"], q.get("document_id", ""))}
    series = _change_series(question, summary, facts)
    trend = kind if kind in ("increase", "decrease", "unchanged") else None
    if (trend or re.search(r"전년|전월|작년|지난해|대비|증감|늘었|줄었", question + " " + summary)
            or _CHANGE.search(summary)):
        if not trend_supported(question, summary, series, texts, trend):
            return True
    if not claims:
        return False
    cited = set().union(*(quantities(text) for text in texts))
    if inline_only:
        # A direct reader can cite a table body with the scale in a separate
        # header, or the caption of a figure. Keep the page unit/picture
        # checks for those. Only contradict quantities with an explicit basis.
        units = {unit for unit, _ in cited}
        if units & {"%", "%p"}:
            units.update(("%", "%p"))
        claims = {(unit, amount) for unit, amount in claims if unit in units}
        if not claims:
            return False
    derived = _verified_change(question, summary, series)
    # Even a copied number may be false as an asserted increase or decrease.
    if len(series) == 2 and (direction := _CHANGE.search(summary)):
        change = re.search(rf"([+-]?{_NUMBER}\s*(?:명|건|톤|대|%p|%포인트))\s*$",
                           summary[:direction.start()])
        if change and derived not in quantities(change[1]):
            return True
    if derived:
        claims.discard(derived)
    requested = set(_YEAR.findall(question))
    explicit = list(_dated(summary))
    if (len(requested) == 1 and len(claims) == 1 and explicit and not derived
            and requested.isdisjoint(f.year for f in explicit)):
        return True
    for unit, amount in claims & cited:
        matches = [f for f in facts if (f.unit, f.amount) == (unit, amount)]
        years = {f.year for f in matches}
        if not years:
            continue
        stated = {f.year for f in explicit if (f.unit, f.amount) == (unit, amount)}
        if not stated and len(requested) == 1 and len(claims) == 1:
            stated = requested
        if not stated <= years:
            return True
        if len(claims) == 1:
            wanted = metrics(question) or metrics(summary)
            known = set().union(*(metrics(f.label) for f in matches))
            if known and wanted and known.isdisjoint(wanted):
                return True
            # A multi-row excerpt may include another subject in the same year.
            labels = {f.label for f in facts if len(f.label) >= 2 and f.label in question}
            if len(labels) == 1 and not any(f.label in labels for f in matches):
                return True
    missing = claims - cited
    if not missing:
        return False
    # A table may declare its unit separately. Keep the reader's scale/period checks
    # for that case, but never use an unrelated page as proof of an invented value.
    if not cited:
        numerals = [re.sub(r"(?<!\d)(?:19|20)\d{2}\s*년", "", text) for text in texts]
        return not any(re.search(r"\d", text) for text in numerals) or bool(numbers_not_in(summary, numerals))
    return True


_UNAVAILABLE = re.compile(
    r"(?:제공|지원|허용|적용|이용|사용|배송|운영)(?:이|은|는|을)?\s*"
    r"(?:하지\s*않|되지\s*않|하?지\s*못|할\s*수\s*없|불가(?:능)?|금지|안\s*됨|없음)"
    r"|가능하지\s*않|불가능|금지(?:되어|됩니다|한다)|\b(?:not (?:available|provided|allowed|permitted|supported)"
    r"|unavailable|prohibited|cannot be used|does not (?:provide|offer|support))\b", re.I)
_AVAILABLE = re.compile(
    r"(?:제공|지원|허용|적용|이용|사용|배송|운영)(?:합니다|된다|됩니다|한다|하고\s*있|할\s*수\s*있|이?\s*가능)"
    r"|가능(?:합니다|하다|한|해요)|\b(?:available|allowed|permitted|supported|provided|offers?|can be used)\b", re.I)


# Keep decisions independent of service availability. An active service, for
# example, does not establish that a requested expansion has been approved.
_DECISION = re.compile(
    r"(?P<negative>미승인|불승인|미허가|불허|반려|부결|기각|중단|종료|중지|폐지)"
    r"|(?P<positive>승인|허가|가결|재개|재시작|재가동|복구)")
_ACTIVITY = {"중단", "종료", "중지", "폐지", "재개", "재시작", "재가동", "복구"}
_NEGATED = re.compile(r"\s*(?:이|가|을|를)?\s*(?:(?:되|하|받|받으)지\s*(?:않|못)|안\s*(?:되|했)|아니|없)")
_ASSERTED = re.compile(r"\s*(?:됐|되었|했|하였|된|한(?:다|$)|된다|됩니다|합니다|됨|함|입니다|이다|상태|$)")
_MILESTONE = re.compile(r"착공|착수|준공|개통|개장|개시|시행|도입|출시|개발|건설|완공|확정|취소|완료")
_PLANNED = re.compile(r"\s*(?:할|될|을|를|이|가|하기로|될\s*것으로)?\s*(?:예정|계획|검토\s*중|예상|전망|추진\s*중)")
_FINISHED = re.compile(r"\s*(?:이|가|을|를)?\s*(?:완료|마쳤|마무리|끝냈)")
_MONTH = re.compile(r"(?<!\d)(0?[1-9]|1[0-2])\s*월")


def _states(text):
    for clause in re.split(r"[.!?\n;]|(?:지만|으나|반면|하며|하고,|됐고|했고|,\s+but\s+)", text):
        if _UNAVAILABLE.search(clause):
            yield "availability", clause, False
        if _AVAILABLE.search(_UNAVAILABLE.sub("", clause)):
            yield "availability", clause, True
        if re.search(r"검토\s*중|심의\s*중|확정\s*전", clause) and "확정" not in clause:
            yield "확정", clause, False
        if end := re.search(r"(?:공사|사업|공정)(?:를|을|이|가)?\s*(?:마쳤|마무리됐|끝냈|끝났)", clause):
            yield "완료", clause[:end.start()], True
        for m in _MILESTONE.finditer(clause):
            rest, subject = clause[m.end():], clause[:m.start()]
            if _NEGATED.match(rest) or subject.endswith("미") or rest.startswith(" 전"):
                yield m[0], subject, False
            elif _PLANNED.match(rest):
                yield m[0], subject, "planned"
            elif _ASSERTED.match(rest) or _FINISHED.match(rest):
                yield m[0], subject, True
        for m in _DECISION.finditer(clause):
            rest = clause[m.end():]
            family = "activity" if m[0] in _ACTIVITY else "approval"
            if _PLANNED.match(rest):
                yield family, clause[:m.start()], "planned"
                continue
            negated = bool(_NEGATED.match(rest))
            if not negated and not _ASSERTED.match(rest):
                continue  # A proposal, condition or application does not assert a decision.
            yield family, clause[:m.start()], bool(m["positive"]) != negated


_DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def _days(text):
    """Match days across languages without treating a weekday rule as a weekend rule."""
    days = {i for i, name in enumerate("월화수목금토일") if name + "요일" in text}
    words = set(re.findall(r"[a-z]+", text.lower()))
    days.update(i for i, name in enumerate(_DAYS) if name in words or name+"s" in words)
    if "평일" in text or words & {"weekday", "weekdays"}:
        days.update(range(5))
    if "주말" in text or words & {"weekend", "weekends"}:
        days.update((5,6))
    return days


def _contradiction(question, summary, quotes):
    statements = list(_states(summary))
    if not statements:
        return False
    states = [item for q in quotes for item in _states(q["text"])]
    def terms(text):
        words = re.findall(r"[가-힣]{2,}|[a-z]{3,}", text.casefold())
        keys = [re.sub(r"(에서는|에서도|에는|에도|에서|은|는|을|를|의|이|가)$", "", w) for w in words]
        return {k for k in keys if len(k) >= 2 and not re.match(
            r"가능|불가|제공|사용|이용|하지|않|있|없|됩니다|합니다", k)}

    asked = terms(question)
    for family, clause, sign in statements:
        evidence = [(line, value) for kind, line, value in states if kind == family]
        if not evidence:
            # A study, an application or silence about an event cannot establish its occurrence.
            if family != "availability" and (sign is True or sign == "planned"):
                return True
            continue
        if _MILESTONE.fullmatch(family) and (months := _MONTH.findall(clause)):
            # The commissioning date cannot be borrowed from the groundbreaking date.
            evidence = [(line, value) for line, value in evidence
                        if (dates := _MONTH.findall(line)) and int(dates[-1]) == int(months[-1])]
            if not evidence:
                return True
        if family == "availability" and (days := _days(clause) or _days(question)):
            applicable = [(line, value) for line, value in evidence if days <= _days(line)]
            if applicable:
                evidence = applicable
            elif sign and all(_days(line) and not days <= _days(line)
                              and re.search(r"\bonly\b|에만|요일만|평일만|주말만", line, re.I)
                              for line, _ in evidence):
                return True
        # If two rules differ, match the named location or condition before
        # accepting a polarity. Unresolved conflicts need an explicit quote.
        keys = terms(clause)
        scores = [((sum(k in line.casefold() for k in keys), sum(k in line.casefold() for k in asked)), value)
                  for line, value in evidence]
        best = max(score for score, _ in scores)
        if {value for score, value in scores if score == best} != {sign}:
            return True
    return False


def claim_flags(question, summary, quotes, *, inline_only=False, verified_gaps=(), kind=None):
    flags = []
    if unsupported(summary, quotes, question=question, inline_only=inline_only, verified_gaps=verified_gaps, kind=kind):
        flags.append(dict(kind="figures", ref="", note=(
            "답변의 수치가 인용과 맞지 않습니다. 시점, 값과 부호, 단위, %와 %p를 확인하세요. "
            "해당 원문을 추가로 읽고 인용하거나 확인하지 못한 수치를 제외하세요.")))
    if _contradiction(question, summary, quotes):
        flags.append(dict(kind="meaning", ref="", note=(
            "인용문의 상태나 조건과 답변이 다릅니다. 대상과 예외 조건을 확인하고 근거에 맞게 답하세요.")))
    return flags
