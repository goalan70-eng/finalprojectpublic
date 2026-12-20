"""Recognize and bind single-region Korean annual vehicle sales statements."""

import re

from ..public_excerpt import verified_prose_lines
from ..storage import Evidence
from .readers import Fact, locator_of, norm, to_decimal

METRIC = "regional_annual_vehicle_sales"
LABEL = "판매량"
_REGION = r"(?P<region>[0-9A-Za-z가-힣·-]{1,32}\s*지역)"
_YEAR = r"(?P<year>20[0-9]{2})년"
_SUBJECT = rf"{_REGION}의\s+{_YEAR}\s+{LABEL}"
_QUESTION = re.compile(rf"(?:(?:이번에는|그럼|그러면)\s+)?{_SUBJECT}(?:은|는)?(?:\s+얼마인가요)?\s*[?？]?")
_YEAR_ONLY = re.compile(rf"(?:(?P<prefix>그럼|그러면|이번에는)\s+)?{_YEAR}(?P<topic>은|는)?\s*[?？]?")
_YEAR_SALES = re.compile(rf"(?:그럼|그러면|이번에는)\s+{_YEAR}\s+{LABEL}(?:은|는)?(?:\s+얼마인가요)?\s*[?？]?")
_DEMONSTRATIVE_REGION = r"(?:그|이|저|해당|어느)\s*지역"
_DEMONSTRATIVE = re.compile(rf"{_DEMONSTRATIVE_REGION}(?:은|는|이|가)?\s*[?？]?")
_COUNT = r"(?P<count>[1-9][0-9]{0,2}(?:,[0-9]{3}){1,3}|[1-9][0-9]{0,11}|0)"
_STATEMENT = re.compile(rf"{_SUBJECT}(?:은|는)\s+{_COUNT}\s*대(?:입니다|이다)?[.。]?")
# Consume quoted spans first so punctuation inside a quotation is not a statement boundary.
_SENTENCE_MARKS = re.compile(
    r'“[^”]*(?:”|$)|‘[^’]*(?:’|$)|「[^」]*(?:」|$)|『[^』]*(?:』|$)|"[^"]*(?:"|$)|'
    r'(?P<boundary>(?<=[.!?。！？])\s+)'
)


def explicit(question: str) -> tuple[str, str] | None:
    match = _QUESTION.fullmatch(norm(question))
    if match and not re.fullmatch(_DEMONSTRATIVE_REGION, match["region"]):
        return match["region"], match["year"]
    return None


def follow_up_year(question: str, *, prior_sales=False) -> str | None:
    text = norm(question)
    if prior_sales and (repeated := _YEAR_SALES.fullmatch(text)):
        return repeated["year"]
    match = _YEAR_ONLY.fullmatch(text)
    return match["year"] if match and (match["prefix"] or match["topic"]) else None


def ambiguous_region(question: str) -> bool:
    question = norm(question)
    match = _QUESTION.fullmatch(question)
    return (_DEMONSTRATIVE.fullmatch(question) is not None
            or bool(match and re.fullmatch(_DEMONSTRATIVE_REGION, match["region"])))


def _sentences(paragraph: str):
    start = 0
    for mark in _SENTENCE_MARKS.finditer(paragraph):
        if mark.lastgroup == "boundary":
            yield paragraph[start:mark.start()]
            start = mark.end()
    yield paragraph[start:]


def facts(row: Evidence, region: str, year: str):
    prose = verified_prose_lines(row)
    if not prose:
        return
    key = region.replace(" ", "").casefold()
    lines = row.text.split("\n")
    for number in sorted(prose):
        for sentence in _sentences(norm(lines[number])):
            match = _STATEMENT.fullmatch(sentence)
            if not match or match["region"].replace(" ", "").casefold() != key or match["year"] != year:
                continue
            yield Fact(METRIC, LABEL, to_decimal(match["count"]), match["count"], "대", "1",
                       year, "calendar_year", "reported", match["region"], None, None, None,
                       "regional_sales_statement", row.evidence_id, row.document_id, row.version,
                       locator_of(row), (number,))
