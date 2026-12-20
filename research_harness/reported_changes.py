"""Bind a reported level and its published change without computing a new comparison."""
import re
from decimal import Decimal

from . import annual_comparison, guest_figures
from .fact_evidence import (Observation, Reported, Unverified, _fits, _label, _measure, _period,
                            _quoted, _sentences, compact, delivered_text, heading_year)
from .reading_text import fold


_BASE = re.compile(r"(?P<base>전년\s*동기|전년(?:도)?|전월|직전\s*분기)\s*(?:대비|보다)")
_TREND = re.compile(r"(증가|감소|하락|상승)(?:함|했(?:다|습니다))?\.?")
_NEGATIVE = {"감소", "하락"}
_UNSAFE = re.compile(r"예상|목표|추정|전망|누적|잠정|계획|가정|제외|아니|최신|최근|정정|"
                     r"미만|차이|격차|계산|원인|이유|어느|가장|순위|얼마나\s*더")
_COUNT_UNIT = r"(?:천|만|억|조)?(?:명|건|개소|개|대|가구|톤|원|곳|회)"
_ASKED_UNIT = re.compile(rf"몇\s*({_COUNT_UNIT})|({_COUNT_UNIT})\s*단위|"
                         r"((?:퍼센트|%)\s*(?:포인트|p)?)|(변화율|증가율|감소율|증감률)", re.I)


def _units_match(text, unit):
    for match in _ASKED_UNIT.finditer(text):
        label = match[1] or match[2]
        if not label:
            label = "%p" if re.search(r"포인트|p", match[0], re.I) else "%"
        if label != unit:
            return False
    return True


def _split(sentence):
    text = fold(sentence)
    values = guest_figures.mentions(text)
    if len(values) != 2 or _UNSAFE.search(text):
        return None
    (start, end, level), (left, right, rate) = values
    if rate[0] not in ("%", "%p") or rate[1] <= 0:
        return None
    label = text[:start].strip(" □○●•∙")
    base = _BASE.fullmatch(re.sub(r"^(?:으로|로|이며|이고|,)\s*", "", text[end:left].strip()))
    trend = _TREND.fullmatch(text[right:].strip())
    if not base or not trend or not re.search(r"(?:은|는|이|가)$", label):
        return None
    return label, text[start:end], level, base, text[left:right], rate, trend[1]


def _conflicts(body, rows):
    level, change = rows
    for line in _sentences(body):
        if "%" not in line or compact(level.metric) not in compact(line):
            continue
        fields = _split(line)
        if not fields:
            continue
        label, _, amount, base, _, rate, trend = fields
        if not _label(level.subject, label) or not _measure(level.metric, label):
            continue
        year, part = _period(label)
        year = year or heading_year(body, line)
        if (year, part) != level.period:
            continue
        if amount != level.quantity:
            return True
        signed = -rate[1] if trend in _NEGATIVE else rate[1]
        if compact(base["base"]) == change.basis and (rate[0], signed) != change.quantity:
            return True
    return False


def _same_literal(item, raw, *, negative=False):
    raw = compact(raw)
    if not item.unit or not raw.endswith(compact(item.unit)):
        return False
    number = raw.removesuffix(compact(item.unit))
    if not re.fullmatch(r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?", number):
        return False
    choices = {number, number.replace(",", "")}
    if negative:
        choices.add("-" + number)
    value = compact(item.value)
    return value in choices or value.removesuffix(compact(item.unit)) in choices


def _scope_qualifier(question, subjects):
    """Keep words between the question's period or source and the first requested population."""
    offsets = [question.find(subject) for subject in subjects if subject]
    if not offsets or min(offsets) < 0:
        return None
    prefix = question[:min(offsets)]
    return re.split(r"(?:19|20)\d{2}\s*년(?:도)?\s*|(?:표|보고서|조사|자료|문서)에서\s*", prefix)[-1].strip(" ,")


def _bind(question, quote, body, sentence, fields, items):
    label, raw, amount, base, delta, rate, trend = fields
    year, part = _period(label)
    period = (year or heading_year(body, sentence), part)
    if not period[0] or period[0] not in question or len(items) != 2:
        return None
    if {compact(m["base"]) for m in _BASE.finditer(question)} != {compact(base["base"])}:
        return None
    # A question can ask for the level in percent and its change in points.
    boundary = _BASE.search(question).start()
    if not _units_match(question[boundary:], rate[0]):
        return None
    negative = trend in _NEGATIVE
    if re.search(r"증가|상승|늘었" if negative else r"감소|하락|줄었", question):
        if not (re.search(r"증가|상승|늘었", question) and re.search(r"감소|하락|줄었", question)):
            return None
    pairs = []
    for value, change in (items, items[::-1]):
        subject, metric = _label(value.subject, label), _measure(value.metric, label)
        if (not subject or not metric or not _fits(value.period, period)
                or not _units_match(question[:boundary], compact(value.unit))
                or compact(subject) != compact(change.subject)
                or compact(metric) not in compact(question)
                or not _same_literal(value, raw) or not _same_literal(change, delta, negative=negative)
                or compact(change.period) not in ("", compact(base[0]), compact(value.period))
                or compact(change.metric) not in {compact(metric), compact(base[0]), compact(base[0])+trend}):
            continue
        # Require the full population unless it is the measure itself with
        # its definition in parentheses. No other owner can govern this level.
        owner = re.sub(r"\([^()]*\)$", "", subject)
        if (compact(owner) not in compact(question)
                or compact(label[:-1]).removeprefix(period[0]+"년") not in {
                    compact(subject), compact(subject)+"의"+compact(metric), compact(subject)+compact(metric)}):
            continue
        doc = quote["document_id"]
        first = Observation(doc, sentence, subject, metric, period, raw, amount, prefix=label)
        signed = -rate[1] if negative else rate[1]
        second = Observation(doc, sentence, subject, metric, period, delta, (rate[0], signed),
                             basis=compact(base["base"]), prefix=label)
        pairs.append(Reported("change_statement", (first, second), quote["evidence_id"], _conflicts))
    return pairs[0] if len(pairs) == 1 else None


def reported(shelf, question, request, quotes):
    """Only answer a request for the published observations, never a derived gap."""
    if (request.operation not in ("lookup", "compare", "change") or len(request.operands) != 2 * len(quotes)
            or len(quotes) > 2 or annual_comparison.metrics(question) or _UNSAFE.search(question)
            or len(set(re.findall(r"\d{4}\s*년", question))) != 1
            or len(quotes) == 1 and re.search(r"(?:와|과)\s+(?!(?:전년|전월|직전))|비교|각각|두\s*대상", question)
            or not _BASE.search(question) or len({q["document_id"] for q in quotes}) != 1
            or not all("%" in q["text"] and _BASE.search(q["text"]) for q in quotes)):
        return ()
    reports = []
    for index, quote in enumerate(quotes):
        lines = _quoted(shelf, quote)
        if len(lines) != 1 or not (fields := _split(lines[0])):
            return ()
        items = [o for o in request.operands if o.source == index]
        pair = _bind(question, quote, delivered_text(shelf, quote), lines[0], fields, items)
        if not pair:
            raise Unverified("같은 문장의 대상과 기준 시점, 발표 수치와 증감 방향 및 단위를 확인하세요.")
        reports.append(pair)
    if len({r.rows[0].subject for r in reports}) != len(reports) or len({
            (r.rows[0].period, r.rows[0].metric, r.rows[0].quantity[0], r.rows[1].basis,
             r.rows[1].quantity[0]) for r in reports}) != 1:
        raise Unverified("동일한 지표와 기간, 단위의 각 대상별 공표값이 필요합니다.")
    if len(reports) > 1 and not re.search(r"비교|각각|모두|와\s|과\s|및\s", question):
        raise Unverified("질문에서 요청한 대상의 수치만 선택하세요.")
    owners = [re.sub(r"\([^()]*\)$", "", r.rows[0].subject) for r in reports]
    qualifier = _scope_qualifier(question, owners)
    if qualifier is None:
        raise Unverified("질문한 대상을 원문과 대조하세요.")
    if qualifier and any(not _label(qualifier, r.rows[0].sentence) for r in reports):
        # A section heading is useful for a regional label, but a subgroup
        # threshold needs an explicit population definition.
        if re.search(r"\d", qualifier):
            raise Unverified("대상 집단의 범위가 수치와 함께 확인되는 근거를 인용하세요.")
        for r, quote in zip(reports, quotes, strict=True):
            body = delivered_text(shelf, quote)
            previous = body.partition(r.rows[0].sentence)[0].strip().splitlines()
            markers = re.findall(r"^\s*[□○]?\s*\(([^()]{1,24})\)", "\n".join(previous[-3:]), re.M)
            if not markers or compact(markers[-1]) != compact(qualifier):
                raise Unverified("질문에서 한정한 범위를 확인할 수 있는 본문이 필요합니다.")
    return reports


# A flattened table is usable only with a complete, aligned header, unambiguous
# row group, explicit units and a second check on the published difference.
_INT = r"-?(?:\d{1,3}(?:,\d{3}){1,6}|\d{1,20})"
_ROW = re.compile(rf"(?P<label>[^\d\s].{{0,45}}?)\s+(?P<old>{_INT})\s+(?P<now>{_INT})\s+"
                  rf"(?P<delta>{_INT})(?:\s+(?P<rate>[-+]?\d{{1,12}}(?:\.\d{{1,6}})?))?")
_COLUMNS = re.compile(r"((?:19|20)\d{2})\s*년\s+((?:19|20)\d{2})\s*년\s+증감(?:\s+(증감률))?")
_UNITS = re.compile(r"\(?단위\s*[:：]\s*([가-힣%,· ]+)\)?")
_CODE = re.compile(r"^[A-Z][.)]\s*")


def _rows(body, metric):
    """Keep the table's column order and its nearest group heading."""
    lines = [s.strip() for s in fold(body).splitlines() if s.strip()]
    for index, header in enumerate(lines):
        units = _UNITS.fullmatch(header)
        if not units:
            continue
        start = index + 1
        while start < len(lines) and start <= index + 3 and not _ROW.fullmatch(lines[start]):
            start += 1
        dates = _COLUMNS.fullmatch(" ".join(lines[index+1:start]))
        if not dates or int(dates[2]) != int(dates[1]) + 1:
            continue
        group = ""
        for line in lines[start:]:
            row = _ROW.fullmatch(line)
            if not row or bool(row["rate"]) != bool(dates[3]):
                break
            if not _CODE.match(row["label"]):
                group = compact(row["label"])
            if group == compact(metric):
                yield dates, set(re.split(r"[,·\s]+", units[1])), row


def _row_conflict(body, pair):
    first, second = pair
    for dates, _, row in _rows(body, first.metric):
        if dates[2] == first.period[0] and compact(row["label"]) == compact(first.subject):
            if (row["now"], row["delta"]) != (first.literal, second.literal):
                return True
    return False


def _consistent_rate(raw, old, delta):
    if raw is None:
        return True
    rate = Decimal(raw)
    half_step = Decimal(1).scaleb(rate.as_tuple().exponent) / 2
    return old > 0 and abs(rate * old - delta * 100) <= old * half_step


def change_row(shelf, question, request, quotes):
    if (len(quotes) != 1 or len(request.operands) != 2 or request.operation not in ("lookup", "change")
            or not re.search(r"전년|작년|지난해", question) or _UNSAFE.search(question)
            or re.search(r"확정|비율|증감률|퍼센트|%|각각|합계|평균", question)):
        return None
    quote, = quotes
    if not _ROW.fullmatch(fold(quote["text"].strip())):
        return None
    body = delivered_text(shelf, quote)
    if not body or "…(잘림)" in body or not _quoted(shelf, quote):
        return None
    items = sorted(request.operands, key=lambda o: compact(o.metric) == "증감")
    value, change = items
    if (change.metric != "증감" or not value.metric or not value.subject
            or change.subject != value.subject or value.unit not in ("개", "명", "건", "대", "가구", "톤")
            or change.unit != value.unit or not _units_match(question, value.unit)
            or compact(value.metric) not in compact(question)):
        return None
    matches = [(dates, units, row) for dates, units, row in _rows(body, value.metric)
               if row["label"] == value.subject]
    if len(matches) != 1:
        return None
    dates, units, row = matches[0]
    label = _CODE.sub("", row["label"])
    if (compact(row[0]) != compact(quote["text"]) or value.unit not in units
            or _scope_qualifier(question, [label]) != ""
            or not _label(label, question) or not re.search(r"몇\s*"+value.unit, question)
            or set(re.findall(r"(\d{4})\s*년", question)) != {dates[2]}
            or not re.fullmatch(dates[2]+r"년?", value.period)
            or not re.fullmatch(dates[1]+r"년?\s*[-~]\s*"+dates[2]+r"년?", change.period)
            or value.value not in (row["now"], row["now"].replace(",", ""))
            or change.value not in (row["delta"], row["delta"].replace(",", ""))):
        return None
    if units - {value.unit, "%"}:
        # A mixed-unit header cannot assign a unit by position. Require the
        # same group total described in the surrounding prose with its unit.
        pattern = re.escape(compact(value.metric)) + r"(?:은|는|이|가)[\d,만천억.]+([가-힣])"
        if set(re.findall(pattern, compact(body))) != {value.unit}:
            return None
    old, now, delta = (Decimal(row[k].replace(",", "")) for k in ("old", "now", "delta"))
    if (now - old != delta or min(now, old) < 0 or not delta
            or not _consistent_rate(row["rate"], old, delta)
            or re.search(r"늘|증가" if delta < 0 else r"줄|감소", question)):
        raise Unverified("표에 표시된 기간별 값과 증감 방향을 함께 확인하세요.")
    doc, period = quote["document_id"], (dates[2], "")

    def field(key, number, name):
        return Observation(doc, row[0], value.subject, name, period, row[key],
                           (value.unit, number), prefix=row["label"])

    pair = field("now", now, value.metric), field("delta", delta, value.metric + " 증감")
    return Reported("change_row", pair, quote["evidence_id"], _row_conflict,
                    "잠정 집계 기준으로 " if "잠정" in body else "")
