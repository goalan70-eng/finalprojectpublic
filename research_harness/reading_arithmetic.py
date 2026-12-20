"""Check explicit arithmetic in a reader's draft without inferring table columns."""
from decimal import Decimal
import re

from .rate_evidence import rate_conflict
from .reading_text import fold
from .value_checks import _UNIT_AFTER_RE, unsupported_direct_values, value_tokens


def _measurements(text):
    for start, end, token, unit in value_tokens(text):
        suffix = _UNIT_AFTER_RE.match(text, end)
        if not unit or not suffix or len(token) > 24:
            continue
        yield start, suffix.end(), Decimal(token.replace(",", "")), unit.replace(" ", "")


def _published_change(sources, before, after, unit, amount, result_unit):
    """The source may compute a printed change before rounding its two endpoints."""
    delta = after - before
    tolerance = sum(Decimal(1).scaleb(v.as_tuple().exponent) for v in (before, after, amount)) / 2
    if not delta or not amount or abs(abs(delta) - abs(amount)) >= tolerance:
        return False
    for source in sources:
        if not re.search(r"반올림\s*(?:전|하기\s*전|하지\s*않)|\bunrounded\b|before rounding", source, re.I):
            continue
        values = [(v, u) for _, _, v, u in _measurements(source)]
        if values == [(before, unit), (after, unit), (amount, result_unit)]:
            return True
    return False


def _wrong_change(text, first, second, change, sources):
    a, a_end, before, unit = first
    b, b_end, after, other = second
    c, c_end, amount, result_unit = change
    if unit != other:
        return False
    left, right = text[a_end:b].strip(), text[b_end:c].strip()
    if right == "=" and not left and text[b] in "+-":
        # With no whitespace the tokenizer includes the operator in the second value.
        left, after = text[b], abs(after)
    if right == "=" and left in ("+", "-"):
        expected = "%p" if unit == "%" and left == "-" else unit
        return result_unit == expected and (before + after if left == "+" else before - after) != amount
    if left not in ("에서", "→", "->", "to") or not re.fullmatch(r"(?:으?로)?\s*[,(:]?", right):
        return False
    if result_unit != ("%p" if unit == "%" else unit):
        return False  # A relative growth rate is not a percentage-point difference.
    if re.search(r"(?:약|대략|[△▲±])\s*$", text[:a]):
        return False
    direction = re.match(r"\s*\)?\s*(?:(증가|상승|상향|확대)|(감소|하락|하향|축소))", text[c_end:])
    delta = after - before
    signed = text[c] in "+-"
    if not signed and not direction and unit != "%":
        return False
    if signed and (amount < 0) != (delta < 0):
        return True
    if direction and delta and bool(direction[1]) != (delta > 0):
        return True
    return abs(amount) != abs(delta) and not _published_change(sources, before, after, unit, amount, result_unit)


_NAME = r"[가-힣A-Za-z][가-힣A-Za-z·_-]*?"
_ORDER = re.compile(
    rf"({_NAME})(?:이|가|은|는)\s*더\s*"
    r"(?:(?P<higher>많|높|크|큽|컸)|(?P<lower>적|낮|작)|"
    r"(?:많이|크게)\s*(?:(?P<fall>떨어졌|하락했|감소했|줄었)|(?P<rise>올랐|상승했|증가했|늘었)))"
    r"(?:았|었)?(?:습니다|니다|다|음)[.!]?"
)
_NAMED = rf"({_NAME})(?:은|는|이|가|:)\s*"
_LEVELS = re.compile(_NAMED + r"@\s*(?:이고|이며|입니다[.,]?|,)\s*" + _NAMED + r"@(?:입니다|이다)?[.]?")
_YEAR_LABEL = r"((?:19|20)\d{2})\s*년"
_POINT = rf"(?:{_YEAR_LABEL}\s*)?@"
_DELTA = _POINT + r"\s*(?:에서|→)\s*" + _POINT + r"\s*(?:으?로)?\s*@\s*(떨어졌|하락했|감소했|줄었|올랐|상승했|증가했|늘었)"
_CHANGES = re.compile(_NAMED + _DELTA + r"(?:고|으며|지만)[,]?\s*" + _NAMED + _DELTA + r"(?:습니다|다)[.]?")


def _same_interval(first, second, question):
    """One omitted interval is comparable only if the user explicitly specified the same years."""
    if first == second == (None, None):
        return True
    requested = tuple(re.findall(_YEAR_LABEL, question))
    start, end = (first if any(first) else second)
    if not start or not end or start >= end or (requested and requested != (start, end)):
        return False
    if first == second:
        return True
    return (not any(first) or not any(second)) and requested == (start, end)


def reversed_pair(summary, question=""):
    """Return the intact measurements only for a separable, demonstrably inverted conclusion."""
    parts = re.split(r"(?<=[.!])\s+|\n+", summary.strip())
    if len(parts) != 2:
        return None
    if claim := _ORDER.fullmatch(parts[0]):
        facts = parts[1]
    elif claim := _ORDER.fullmatch(parts[1]):
        facts = parts[0]
    else:
        return None
    text = fold(facts)
    values = list(_measurements(text))
    if len(values) not in (2, 6) or "@" in text:
        return None
    for start, end, _, _ in reversed(values):
        text = text[:start] + "@" + text[end:]
    if len(values) == 2 and not (claim["fall"] or claim["rise"]):
        names = _LEVELS.fullmatch(text)
        if not names or values[0][3] != values[1][3]:
            return None
        left, right = names.groups()
        amounts = (values[0][2], values[1][2])
    elif len(values) == 6 and (claim["fall"] or claim["rise"]):
        changes = _CHANGES.fullmatch(text)
        if not changes:
            return None
        left, a0, a1, verb1, right, b0, b1, verb2 = changes.groups()
        if not _same_interval((a0, a1), (b0, b1), question):
            return None
        unit = values[0][3]
        for (a, b, delta), verb in ((values[:3], verb1), (values[3:], verb2)):
            if a[3] != unit or b[3] != unit or delta[3] != ("%p" if unit == "%" else unit):
                return None
            change = b[2] - a[2]
            fall = verb in ("떨어졌", "하락했", "감소했", "줄었")
            if not change or fall != bool(claim["fall"]) or (change < 0) != fall or abs(change) != abs(delta[2]):
                return None
        amounts = (abs(values[2][2]), abs(values[5][2]))
    else:
        return None
    if left == right or claim[1] not in (left, right) or amounts[0] == amounts[1]:
        return None
    chosen, other = amounts if claim[1] == left else reversed(amounts)
    if (chosen < other) != bool(claim["lower"]):
        return facts
    return None


def numeric_flags(question, summary, quotes):
    """Check explicit calculations and direct measurements, never infer a missing operation."""
    text = fold(summary)
    sources = [fold(q["text"]) for q in quotes]
    conflict = rate_conflict(question, text, sources)
    if conflict:
        kind, note = conflict
        return [dict(kind=kind, ref="", note=note)]
    values = list(_measurements(text))
    for triple in zip(values, values[1:], values[2:]):
        if _wrong_change(text, *triple, sources):
            detail = "답변에 적힌 두 값과 계산 결과 또는 증감 방향이 맞지 않습니다."
            return [dict(kind="calculation", ref="", detail=detail,
                         note=detail + " 인용 원문의 두 값과 단위를 확인하고 다시 계산하세요.")]
    missing = unsupported_direct_values(question, text, sources)
    if missing:
        detail = "답변에 제시한 수치를 인용 원문에서 같은 단위로 확인할 수 없습니다."
        note = detail + " 원문 수치와 단위를 확인하고 계산했다면 식을 밝혀 주세요."
        if len(values) > 1:
            return [dict(kind="unverified_value", ref="", unverified=missing, direct_literals=True, detail=detail,
                         note=note + " 확인된 항목만 부분 답변으로 남길 수 있습니다.")]
        return [dict(kind="figures", ref="", detail=detail, note=note)]
    return []
