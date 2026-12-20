"""Non-blocking checks on a finished answer. Never change a number or request a repair."""
import re

from .value_checks import amount_key, requested_places, value_tokens
from .verification_scope import extract_periods


_DERIVED = re.compile(
    r"대비|비교|전분기|전년|직전|다음\s*분기|차이|차액|격차|증감|증가|감소|평균|합계|총합|합산|계산|환산|"
    r"보다|더\s*(?:높|낮|크|작|많|적)|"
    r"반올림|(?<![가-힣])약\s*\d|대략|미확인|확인할 수 없|[=÷×]|(?:\d|분기)\s*[~∼–]|"
    r"\b(?:difference|average|change|rounded|approximately|compared|higher|lower|more|less|gap|yoy|qoq)\b", re.I)
_NUMBER = r"(?<![\d.,])(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?!\d|[.,]\d)"
_COUNT = re.compile(rf"({_NUMBER})\s*(곳|개소|개|건|명|대|세대|가구)(?=$|[\s.,!?)]|[은는이가을를의에만과와로]|입니다|으로)")
_ROW = re.compile(rf"{_NUMBER}(?:[ \t|]+{_NUMBER}){{2,}}")
_PERCENT_LIST = re.compile(rf"{_NUMBER}\s*[%％]\s*(?:[,/·]|and|와|과|및)\s*{_NUMBER}\s*[%％]", re.I)
_LABEL = re.compile(r"([가-힣]{2,})(?:은|는|이|가|[:：])\s*$")


def multiple_measurements(summary):
    """Count measurements once even if a counter is also a recognized value unit."""
    starts = {start for start, _, _, unit in value_tokens(summary) if unit}
    starts.update(match.start() for match in _COUNT.finditer(summary))
    return len(starts) > 1


def _label(text, start):
    match = _LABEL.search(text[:start])
    return match[1] if match else None


def _count_review(source, count, *, known_unit):
    """Check only literal counts. A flat row cannot establish which column a number belongs to."""
    number, unit = count.groups()
    if "." in number or re.search(r"\d\s*[십백천만억조]", source):
        return None
    number = number.replace(",", "")
    same_unit = {m[1].replace(",", "") for m in _COUNT.finditer(source) if m[2] == unit}
    # The existing direct-value check already handles comparable labelled units and calculated gaps.
    if number in same_unit or (same_unit and known_unit):
        return None
    rows = _ROW.findall(source)
    if (rows or len(same_unit) == 1) and number not in {n.replace(",", "") for n in re.findall(_NUMBER, source)}:
        return "value_review"
    if any(number == n.replace(",", "") for row in rows for n in re.findall(_NUMBER, row)):
        return "column_review"
    return None


def review(question, summary, quotes):
    """Require explicit periods or a single directly reported value with a checkable citation."""
    if not quotes or not summary or _DERIVED.search(question + " " + summary) or requested_places(question) is not None:
        return None
    values = [v for v in value_tokens(summary) if v[3]]
    counts = list(_COUNT.finditer(summary))
    if not values and not counts:
        return None
    requested = extract_periods(question, strip_editions=True)
    stated = extract_periods(summary, strip_editions=True)
    for name, wanted, given in (("연도", requested.years, stated.years),
                                ("분기", requested.quarters, stated.quarters), ("반기", requested.halves, stated.halves)):
        # A four-digit amount or model number can look like a year.
        if name == "연도" and not all(re.search(r"(?:19|20)\d{2}\s*년", s) for s in (question, summary)):
            continue
        if len(wanted) == len(given) == 1 and wanted != given:
            return dict(kind="value_review", ref="", note=f"질문과 답변의 {name}가 다릅니다. 자료에서 기간을 확인하세요.")
    if len(quotes) != 1 or len(values) > 1 or len(counts) > 1:
        return None
    quote = quotes[0]
    source = quote["text"]

    def notice(note, *, ambiguous=False):
        return dict(kind="column_review" if ambiguous else "value_review", ref=quote["ref"], note=note)

    if counts and not re.search(r"\d\s*[십백천만억조]", summary):
        check = _count_review(source, counts[0], known_unit=bool(values))
        if check == "value_review":
            return notice("답변의 수치를 인용문에서 찾지 못했습니다. 원문에서 값을 확인하세요.")
        if check == "column_review":
            return notice("한 행에 숫자가 여러 개 있습니다. 표에서 항목과 열을 확인하세요.", ambiguous=True)
    if len(values) != 1:
        return None
    start, _, number, unit = values[0]
    if unit == "%" and _PERCENT_LIST.search(source):
        return notice("인용문에 비율이 여러 개 있습니다. 항목과 집계 대상을 확인하세요.", ambiguous=True)
    # Only compare a directly repeated label with one amount, using normalized units.
    label = _label(summary, start)
    if label:
        amounts = {amount_key(n, u) for i, _, n, u in value_tokens(source) if u and _label(source, i) == label}
        key = amount_key(number, unit)
        if len(amounts) == 1 and key not in amounts and not key.startswith("raw:"):
            original, = amounts
            if original.partition(":")[0] == key.partition(":")[0]:
                return notice("같은 항목에 적힌 수치가 답변과 인용문에서 다릅니다. 원문에서 확인하세요.")
    return None
