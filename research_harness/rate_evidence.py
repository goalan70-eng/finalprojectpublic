"""Check percentages against individual quoted observations, not a pool of digits."""

from dataclasses import dataclass
from decimal import Decimal
import re

from .value_checks import _UNIT_AFTER_RE, extract_metrics, value_tokens
from .verification_scope import _COMPANY_CANONS, _POWERTRAIN_CANONS, _REGION_CANONS, extract_known_entities


_UP = re.compile(r"(?:\+|＋|(?:\b(?:rose|increased|grew|gained|up|increase|gain|rise)\s*(?:by|of)?))\s*$", re.I)
_DOWN = re.compile(r"(?:[-−△▲]|\b(?:fell|decreased|declined|dropped|down|decrease|decline|drop)\s*(?:by|of)?)\s*$", re.I)
_TOTAL = re.compile(r"전체|전사|총계|합계|종합|(?<!\w)총\s+|\b(?:total|overall|aggregate|company-wide)\b", re.I)
_SUBSET = re.compile(r"전체\s*(?:중|에서|대비)|가운데|그중|\b(?:of the total|out of)\b", re.I)
_PERCENT_HEADER = re.compile(r"(?:\(|\[|단위\s*[:：])\s*(?:%|percent|퍼센트)\s*(?:\)|\]|$)", re.I | re.M)
_PARTS = re.compile(
    r"(?:부문|사업부|품목|항목|제품|지역|업종)별|세부\s*(?:항목|품목|부문)|하위\s*(?:항목|분류)"
    r"|\b(?:among\b[^.;\n]{0,65}\b(?:categories|divisions|segments|industries|products)"
    r"|by (?:product|segment|region|division|category))\b", re.I,
)


@dataclass(frozen=True)
class Rate:
    magnitude: Decimal
    unit: str
    direction: int
    prefix: str
    component: bool

    @property
    def signed(self):
        return -self.magnitude if self.direction < 0 else self.magnitude

    @property
    def follows(self):
        return bool(re.match(r"\s*(?:에서|→|->|to\b)", self.prefix, re.I))


def _rates(text):
    previous = 0
    component = False
    table_percent = _PERCENT_HEADER.search(text)
    for start, end, token, unit in value_tokens(text):
        if unit not in ("%", "%p") and not (not unit and table_percent):
            continue
        left = text[previous:start]
        previous = _UNIT_AFTER_RE.match(text, end).end() if unit else end
        right = text[previous:previous + 16].lstrip()
        if re.search(r"[.!?。]\s", left):
            component = False
        if _TOTAL.search(left):
            component = False
        elif _PARTS.search(left):
            component = True
        if token.startswith("-") or _DOWN.search(left):
            direction = -1
        elif token.startswith("+") or _UP.search(left):
            direction = 1
        elif re.match(r"감소|하락|하향|줄었|낮아|축소|떨어", right):
            direction = -1
        elif re.match(r"증가|상승|상향|늘었|높아|확대|올랐", right):
            direction = 1
        else:
            direction = 0
        yield Rate(abs(Decimal(token.replace(",", ""))), unit or "%", direction, left, component)


def _operands(rates, texts):
    """Bind observations in answer order. An explicit source transition fixes the order."""
    sources = [r for text in texts for r in _rates(text) if r.unit == "%"]
    if len(rates) == 2:
        pair = []
        for rate in rates:
            matches = [r for r in sources if r.magnitude == rate.magnitude
                       and (not rate.direction or not r.direction or r.direction == rate.direction)]
            if len(matches) != 1:
                return None
            pair.append(matches[0])
        if len(texts) == 1 and len(sources) == 2 and sources[1].follows and pair[0] is sources[1]:
            return None
    elif not rates and len(sources) == 2 and len(texts) == 1 and sources[1].follows:
        pair = sources
    else:
        return None
    first, last = pair
    if first is last or first.component != last.component:
        return None
    metrics = [set(extract_metrics(r.prefix)) for r in pair]
    if all(metrics) and metrics[0].isdisjoint(metrics[1]):
        return None
    subjects = [extract_known_entities(r.prefix) for r in pair]
    for group in (_COMPANY_CANONS, _REGION_CANONS, _POWERTRAIN_CANONS):
        a, b = (s & group for s in subjects)
        if a and b and a.isdisjoint(b) and not (rates and all(
                extract_known_entities(rate.prefix) & expected for rate, expected in zip(rates, (a, b)))):
            return None
    return first.signed, last.signed


def supported_difference(summary, texts, missing):
    """Verify only the missing change, never waive a missing operand."""
    claims = list(_rates(summary))
    if len(claims) not in (1, 3):
        return False
    change = claims[-1]
    if change.unit != missing["unit"] or change.magnitude != abs(Decimal(missing["value"])):
        return False
    if any(r.unit != "%" for r in claims[:-1]):
        return False
    pair = _operands(claims[:-1], texts)
    if not pair:
        return False
    start, end = pair
    delta = end - start
    if change.unit == "%":
        # Relative growth needs an explicit transition and a positive base.
        return (len(claims) == 3 and claims[1].follows and start > 0 and bool(change.direction)
                and change.signed * start == delta * 100)
    return change.signed == delta if change.direction else change.magnitude == abs(delta)


def rate_conflict(question, summary, texts, *, check_subject=True):
    """Only a clear contradiction across all matches can block a single-rate claim."""
    if not re.search(r"[%％]|퍼센트|percent", summary, re.I):
        return None
    claims = list(_rates(summary))
    if len(claims) != 1:
        return None
    claim = claims[0]
    matches = [r for text in texts for r in _rates(text)
               if r.unit == claim.unit and r.magnitude == claim.magnitude]
    if not matches:
        return None
    if check_subject:
        asks_total = _TOTAL.search(question) and not _SUBSET.search(question)
        claims_total = _TOTAL.search(summary) and not _SUBSET.search(summary)
        if (asks_total or claims_total) and all(r.component for r in matches):
            return "subject", "세부 항목의 수치만 인용했습니다. 전체 수치가 확인되는 원문을 인용하세요."
    if claim.direction and all(r.direction == -claim.direction for r in matches):
        return "direction", "답변의 증감 방향과 인용한 비율의 방향이 반대입니다. 원문의 부호와 대상을 확인하세요."
    return None
