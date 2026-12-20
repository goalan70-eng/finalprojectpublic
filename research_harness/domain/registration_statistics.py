"""Verify reported vehicle-registration statistics against complete, adjacent PDF sentences."""
from decimal import Decimal
import re

from ..fact_evidence import Observation, Reported, Unverified
from ..reading_text import fold
from .country_names import title_country


_DATE = r"(?:19|20)\d{2} Q[1-4]"
_PLACE = r"[A-Z][A-Za-z'-]*(?: [A-Z][A-Za-z'-]*){0,5}"
_PERCENT = r"(?:\d{1,2}|100)(?:\.\d+)?"
_COUNT = re.compile(
    rf"(?:During|In) (?P<date>{_DATE}), (?P<count>\d{{1,3}}(?:,\d{{3}})+|\d+) "
    rf"vehicles were registered for the first time in (?P<place>{_PLACE})\.")
_DIRECTION = {"increase": 1, "increased": 1, "rose": 1, "grew": 1, "rise": 1,
              "decrease": -1, "decreased": -1, "fell": -1, "declined": -1, "fall": -1}
_RELATION = r"(?:compared (?:to|with)|versus|vs\.?)"
_RATE = re.compile(rf"({_PERCENT})% {_RELATION} ({_DATE})")
_CHANGE = re.compile(
    rf"New vehicle registrations in (?P<place>{_PLACE}) in (?P<date>{_DATE}) "
    rf"(?P<verb>increased|decreased|rose|fell|grew|declined) (?:by )?(?P<rates>{_RATE.pattern}"
    rf"(?:,? (?:and )?by {_RATE.pattern})*)\.")
_MODEL = re.compile(rf"(?P<name>[A-Z][\w -]{{0,60}}?)\s+was\s+the\s+(?:most\s+common|leading)\s+"
                    rf"(?:generic\s+)?model\s+for\s+new\s+car\s+registrations\s+in\s+(?P<date>{_DATE})\.")
_MAKES = re.compile(rf"(?:During|In) (?P<date>{_DATE}), the (?P<top>top )?(?P<n>two|three|four|five|\d) "
                    rf"(?P<leading>leading )?makes for new (?P<cars>car )?registrations in (?P<place>{_PLACE}) "
                    rf"were (?P<list>.+?)\.(?=\s|$)")
_SHARE = re.compile(rf"([A-Z][\w &-]{{0,50}}) \(({_PERCENT})%\)")
_REFERENCE = re.compile(r"(?<=\.) \[[A-Z]{2,10}\d{2,10}\]")
_UNSAFE = re.compile(r"정정|전망|추정|잠정|가정|제외|아닌|않은|차이|계산|대수로|퍼센트\s*포인트|%p|"
                     r"\b(?:revised|corrected|estimated|forecast|provisional|withdrawn|not|excluding)\b", re.I)


def _metric(text):
    # Normalize an auxiliary in an English field label only. The original
    # (including the full verb and direction) must still match the source grammar.
    return re.sub(r"\b(?:was|were) ", "", " ".join(text.casefold().split()))


def _source_label(label, clause, required):
    """A field can name a whole noun phrase or its head, within this specific clause."""
    field = _metric(label)
    return (re.search(required, field) is not None and
            re.search(r"(?<!\w)" + re.escape(field) + r"(?!\w)", _metric(clause)) is not None)


def _pair(shelf, quotes):
    """Verify sentence boundaries in the exact reading used for the quote, including column order."""
    if (len(quotes) not in (1, 2) or len({q["evidence_id"] for q in quotes}) != 1
            or any(q.get("match") not in ("exact", "spacing") or q.get("source") == "chart_values"
                   for q in quotes)):
        return None
    eid = quotes[0]["evidence_id"]
    row = shelf.read.get(eid)
    body = shelf.delivered.get(eid, "")
    if not row or row.locator.kind != "page" or not body.startswith(row.text):
        return None
    # Only bibliographic identifiers after a period may be omitted. Keep all
    # conditions, negations and additional comparison years inside the sentences.
    def plain(text):
        return _REFERENCE.sub("", " ".join(text.split()))

    parts = [plain(q["text"]) for q in quotes]
    if len(parts) == 1:
        parts = re.split(r"(?<=\.) ", parts[0], maxsplit=1)
    if len(parts) != 2 or any(not part.endswith(".") for part in parts):
        return None
    # Restore document order while retaining the submitted citation indices.
    indices = (0, 0) if len(quotes) == 1 else (0, 1)
    if len(quotes) == 2 and (_CHANGE.fullmatch(parts[0]) or _MAKES.fullmatch(parts[0])):
        parts.reverse()
        indices = (1, 0)
    readings = shelf.columns(row) if any(q.get("source") == "columns" for q in quotes) else (row.text,)
    for original in readings:
        text = plain(original)
        joined = " ".join(parts)
        if text.count(joined) != 1:
            continue
        before, _, after = text.partition(joined)
        if after and not after.startswith(" "):
            continue
        # The first sentence may follow a short standalone section title.
        previous = before.rstrip().rsplit(".", 1)[-1].strip()
        if previous and (len(previous) > 80 or _UNSAFE.search(previous) or not any(
                plain(line) == previous for line in original.splitlines())):
            continue
        return parts, indices
    return None


def _valid_rate(rate, value, date, baseline, change, place):
    if (rate.subject not in (place, f"New vehicle registrations in {place}", f"{place} vehicle registrations")
            or rate.value not in (value, value + "%") or rate.unit != "%"):
        return False
    direction = _DIRECTION[change["verb"]]
    label = re.sub(_RELATION, "compared to", _metric(rate.metric))
    if re.fullmatch(rf"{date} {_RELATION} {baseline}", rate.period):
        return _DIRECTION.get(label) == direction or _source_label(
            label, change[0].partition(" in " + date)[0], r"\bregistrations\b")
    verb, _, period = label.partition(" compared to ")
    return rate.period == date and _DIRECTION.get(verb) == direction and period == baseline.casefold()


_PREVIOUS = r"(?:전년(?:도)?|작년|지난해)(?:동기|같은분기|동일분기)"
_FIRST = r"(?:1위|최다|(?:(?:건수|대수)가)?가장많은|가장많이등록된)"
_MAKE = r"(?:제조사|브랜드)"
_QUESTION_DATE = re.compile(r"(?<!\d)((?:19|20)\d{2})\s*년\s*([1-4])\s*분기")
_REQUEST = r"(?:알려|말해|보여|설명해)?(?:줘|주세요|줄래|줄래요)?"
_COUNT_FIELD = re.compile(
    r"(?:은|이|의)?(?:총|모두)?(?:몇대|대수|등록대수)(?:이|였|였는|인)?(?:고|인지|가요|과|와|며|야)?(?:그리고)?")
_RATE_FIELD = re.compile(
    r"(?:대비|보다|에비해|와비교해)?(?:얼마나)?"
    r"(?:(?:몇)?(?:퍼센트|%)(?:나|만큼)?(?:증가|감소|변동|변화|상승|하락|높|낮|늘|줄|달라졌)?"
    r"(?:했|했는|한|았|었|았는|었는|하였)?|(?:증감률|증가율|감소율|변동률)(?:도|은|을|이)?)"
    rf"(?:얼마)?(?:인가요|이야|어|나요|니|죠|습니까|지|는지|어떻게돼)?{_REQUEST}")


def _scope(question, place, date, label):
    """Remove only verified period, geography and report context. Keep all population qualifiers."""
    question = " ".join(fold(question).split())
    if _QUESTION_DATE.findall(question) != [(date[:4], date[-1])]:
        return ""
    question = _QUESTION_DATE.sub(" ", question)
    if re.findall(_PLACE, question) != [place]:
        return ""
    question = re.sub(re.escape(place) + r"(?:에서|의|에)?", " ", question)
    question = question.strip()
    report = re.match(r"^(?:([가-힣]+) )?(?:차량|자동차) 등록 (?:통계|보고서)에서 ", question)
    if report:
        if report[1] and not title_country(report[1], label):
            return ""
        question = question[report.end():]
    return re.sub(r"[\s,，.?!？]", "", question)


def _asks_total(scope, sign):
    population = re.match(r"(?:전체)?(?:(?:처음|최초|신규)등록(?:된|한)?(?:전체)?차량|차량(?:의)?신규등록|신규등록(?=대수))", scope)
    if not population:
        return False
    detail = scope[population.end():]
    # Match the count, reference period and requested change as separate fields.
    parts = re.split(_PREVIOUS, detail)
    if len(parts) != 2:
        return False
    amount, change = parts
    if not _COUNT_FIELD.fullmatch(amount) or not _RATE_FIELD.fullmatch(change):
        return False
    return not re.search(r"증가|높|늘|상승" if sign < 0 else r"감소|낮|줄|하락", change)


def _asks_leaders(scope, cars):
    # A complete rank token must bind to each population. In particular the
    # suffix of a multi-digit ordinal cannot satisfy either field.
    model = re.match(rf"신규승용차등록{_FIRST}(?:차종|모델)(?:과|와|및)?", scope)
    if not model:
        return False
    population = "신규승용차등록" if cars else "신규등록"
    make = re.match(rf"{population}{_FIRST}{_MAKE}", scope[model.end():])
    if not make:
        return False
    share = scope[model.end() + make.end():]
    return bool(re.fullmatch(rf"(?:과|와|및)?(?:그|해당)?(?:{_MAKE})?의?(?:비중|점유율|비율)"
                             rf"(?:은|이|을)?(?:얼마|몇퍼센트|몇%)?(?:인가요|야|인지)?{_REQUEST}", share))


def _total(scope, count, change, items, doc):
    date, place = change["date"], change["place"]
    sign = _DIRECTION[change["verb"]]
    if (not count or count["date"] != date or count["place"] != place or not _asks_total(scope, sign)):
        return None
    baseline = str(int(date[:4]) - 1) + date[4:]
    rates = _RATE.findall(change["rates"])
    # The reader may return several baselines from the same complete sentence.
    # Bind every submitted rate independently; never take a rate by list position.
    if len({p for _, p in rates}) != len(rates):
        return None
    verified = {}
    for item in items[1:]:
        matches = [(year, value) for value, year in rates if _valid_rate(item, value, date, year, change, place)]
        if len(matches) != 1 or matches[0][0] in verified:
            return None
        verified.update(matches)
    if baseline not in verified:
        return None
    value = verified[baseline]
    amount = items[0]
    if Decimal(value) == 0 or (sign < 0 and Decimal(value) > 100):
        return None
    if (amount.period != date or amount.unit not in ("vehicles", "대")
            or amount.subject not in ("vehicles", place)
            or _metric(amount.metric) not in ("vehicles registered for the first time", "registered for the first time",
                                              "new vehicle registrations")
            or amount.value not in (count["count"], count["count"].replace(",", ""))):
        return None
    period = date[:4], date[-2:]
    return (Observation(doc, count[0], place, "신규 등록 차량 대수", period, count["count"],
                        ("대", Decimal(count["count"].replace(",", "")))),
            Observation(doc, change[0], place, "신규 등록 차량 증감률", period, value,
                        ("%", sign * Decimal(value)), basis=baseline))


def _winner(ranking):
    if bool(ranking["top"]) == bool(ranking["leading"]):
        return None
    entries = [_SHARE.fullmatch(item) for item in re.split(r", (?:and )?| and (?=[A-Z])", ranking["list"])]
    n = {"two": 2, "three": 3, "four": 4, "five": 5}.get(ranking["n"], ranking["n"])
    if len(entries) != int(n) or len(entries) < 2 or not all(entries):
        return None
    shares = [Decimal(item[2]) for item in entries]
    if (len({item[1].casefold() for item in entries}) != len(entries) or sum(shares) > 100
            or any(a <= b for a, b in zip(shares, shares[1:]))):
        return None
    return entries[0].groups()


def _leaders(scope, car, ranking, items, doc):
    date, place = ranking["date"], ranking["place"]
    if (not car or car["date"] != date or len(items) != 2 or not _asks_leaders(scope, ranking["cars"])
            or not (winner := _winner(ranking))):
        return None
    model, make = items
    first, second = car[0], ranking[0]
    name, value = winner
    # A question asking for a name can yield either (name, rank) or
    # (category, name). Both must describe the one explicitly ranked subject.
    named_rank = model.subject == car["name"] and (model.value.casefold(), model.unit) in {
        ("1", "위"), ("1위", ""), ("most common", ""), ("most common generic model", ""), ("most common model", "")}
    ranked_name = (not model.unit and model.value == car["name"] and
                   model.subject in ("", "new car registrations", car["name"]))
    if (model.period != date or make.period != date or not (named_rank or ranked_name)
            or not _source_label(_metric(model.metric).removesuffix(" rank"), first, r"\bmodel\b|new car registrations")
            or make.subject != name or make.value not in (value, value + "%") or make.unit != "%"
            or not _source_label(re.sub(r" (?:make )?share$|^share (?:for|of) ", "", _metric(make.metric)),
                                 second.partition(" were ")[0], r"\bmakes\b|\bregistrations\b")):
        return None
    period = date[:4], date[-2:]
    population = "신규 승용차 등록" if ranking["cars"] else "신규 등록"
    return (Observation(doc, first, place, "신규 승용차 등록 1위 차종", period, car["name"], None),
            Observation(doc, second, place, population + " 1위 제조사 비중", period, name,
                        ("%", Decimal(value)), basis=population))


def _conflicts(body, rows):
    """Compare individual observations, even if a competing claim omits the other half."""
    first, last = rows
    date, place = " ".join(first.period), first.subject
    text = _REFERENCE.sub("", " ".join(body.split()))
    if date not in text:
        return False
    if first.quantity:
        for count in _COUNT.finditer(text):
            if (count["date"] == date and count["place"] == place
                    and Decimal(count["count"].replace(",", "")) != first.quantity[1]):
                return True
        for change in _CHANGE.finditer(text):
            if change["date"] == date and change["place"] == place:
                for value, baseline in _RATE.findall(change["rates"]):
                    if baseline == last.basis and _DIRECTION[change["verb"]] * Decimal(value) != last.quantity[1]:
                        return True
    else:
        for ranking in _MAKES.finditer(text):
            if (ranking["date"] != date or ranking["place"] != place
                    or bool(ranking["cars"]) != ("승용차" in last.basis)):
                continue
            winner = _winner(ranking)
            if not winner or (winner[0], Decimal(winner[1])) != (last.literal, last.quantity[1]):
                return True
        # Preserve physical lines before the name so a section heading cannot
        # become part of the model. The description itself can wrap freely.
        for car in _MODEL.finditer(body):
            if car["date"] != date or " ".join(car["name"].split()) == first.literal:
                continue
            # The place, when present, is in the adjacent ranking sentence.
            tail = _REFERENCE.sub("", " ".join(body[car.end() - 1:].split()))
            following = _MAKES.match(tail.removeprefix(". "))
            if following and following["place"] != place:
                continue
            return True
    return False


def reported(shelf, question, request, quotes):
    """Resolve roles by citation and unit, never by the reader's operand order."""
    if "등록" not in question or not re.search(r"전년|작년|지난해|차종|모델|브랜드|제조사|비중|점유율", question):
        return None
    if not any(re.search(r"new (?:vehicle |car )?registrations|vehicles were registered",
                         " ".join(q["text"].split()), re.I) for q in quotes):
        return None
    pair = _pair(shelf, quotes)
    if (not pair or len(shelf.pages) != 1 or _UNSAFE.search(question)
            or request.operation not in ("lookup", "compare", "rank")):
        raise Unverified("동일한 등록 통계의 두 문장을 조건과 함께 인용하세요.")
    (first, second), (left, right) = pair
    amounts = [o for o in request.operands if o.unit != "%"]
    rates = [o for o in request.operands if o.unit == "%"]
    if (len(amounts) != 1 or not rates or amounts[0].source != left or any(o.source != right for o in rates)
            or _UNSAFE.search(first + " " + second)):
        raise Unverified("각 항목의 값과 단위를 해당 원문의 인용 번호에 연결하세요.")
    items = amounts + rates
    doc = quotes[0]["document_id"]
    rows = None
    if (change := _CHANGE.fullmatch(second)) and request.operation != "rank":
        scope = _scope(question, change["place"], change["date"], quotes[0].get("label", ""))
        rows = _total(scope, _COUNT.fullmatch(first), change, items, doc)
        kind = "registrations"
    elif ranking := _MAKES.fullmatch(second):
        scope = _scope(question, ranking["place"], ranking["date"], quotes[0].get("label", ""))
        rows = _leaders(scope, _MODEL.fullmatch(first), ranking, items, doc)
        kind = "leaders"
    if not rows:
        raise Unverified("지역·기간·등록 대상과 비교 기준 또는 순위가 모두 일치하는 근거를 확인하세요.")
    return Reported(kind, rows, quotes[0]["evidence_id"], _conflicts)
