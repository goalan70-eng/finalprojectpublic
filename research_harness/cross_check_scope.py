"""Bind explicit names and local scope for comparisons, independently of retrieval aliases."""
import re

from .domain.affiliates import GROUPS, NAME_END as _END, affiliates, without_affiliates
from .domain.country_names import country_mentions
from .verification_scope import _entity_mentions, extract_known_entities

_TARGET = re.compile(r"(?<!\w)([가-힣A-Za-z0-9·]+(?:전자|산업|에너지|자동차|그룹|운송|제약|정유|건설|기업|상사|회사|공사|금융|중공업|테크|반도체)|[A-Z]사)" + _END)
# Only a single explicit subject, adjacent to the year and financial metric, can
# identify an unlisted company. Do not infer it from a title or an unrelated noun.
_EXPLICIT = re.compile(
    r"^(?:(?:19|20)\d{2}년(?:도)?\s+)?([가-힣A-Za-z][가-힣A-Za-z0-9·-]{2,29}?)(?:의|은|는)?\s+"
    r"(?:(?:19|20)\d{2}년(?:도)?\s+)?(?=매출|영업\s*이익|(?:당기)?순이익)")
_GENERIC = re.compile(r"전체|전년도|보고서|자료|회사|기업|대상|국내|해외|연결|별도|글로벌|전세계|실적|기준|사업|부문|전망|합계|총계|추정|평균|해당|시장|미상|미확인")


def entity(text, question, slots, qslots):
    if len(slots.companies) > 1:
        return ""
    if slots.companies & GROUPS:
        firms = affiliates(text)
        if len(firms) == 1:
            name = next(iter(firms))
            return name if name in affiliates(question) else ""

        return "" if firms else _literal_subject(text, question)
    names = set(_TARGET.findall(text))
    if len(names) > 1:
        return ""
    if names:
        name = names.pop()
        if re.search(r"(?<!\w)" + re.escape(name) + _END, question):
            return name
        if not slots.companies:
            return ""
    if slots.companies and slots.companies <= qslots.companies:
        key = next(iter(slots.companies))
        for part in question.split()[:20]:
            token = re.sub(r"(?:에서는|에서|와|과|의|은|는)$", "", part)
            if key in extract_known_entities(token):
                return token
        return key
    if not slots.companies and not qslots.companies and not slots.regions and not qslots.regions:
        return _literal_subject(text, question)
    return ""


def _literal_subject(text, question):
    a, b = _EXPLICIT.match(text), _EXPLICIT.match(question)
    if (a and b and a[1] == b[1] and a[1].casefold() not in GROUPS
            and not _GENERIC.search(a[1]) and local_scope(a[1]) == ""):
        return a[1]
    return ""


_LOCAL = re.compile(
    r"(?<!\w)(?:(서울|부산|대구|인천|광주|대전|울산|세종|제주)(?:특별자치시|특별자치도|특별시|광역시|시|도)?"
    r"|(경기도|강원(?:특별자치)?도|충청[남북]도|경상[남북]도|전라[남북]도|전북특별자치도|경[남북]|충[남북]|전[남북])"
    r"|([가-힣]{2,8}(?:시|군|구))(?=\s+(?:지역|지사|영업|매출|순이익|판매|실적)))" + _END)
_DIVISION = re.compile(r"(?<!\w)([가-힣a-zA-Z0-9&·-]+?)\s*(사업부문|사업부|부문|사업본부|본부|지사|사업단|사업장|권역|지점|공장|팀|센터)" + _END)
_UNCLEAR = re.compile(r"(?:부문|사업부|지역|범위|지사)\s*(?:미상|미확인|불명)|(?:미상|미확인|불명|해당|일부)\s*(?:부문|사업부|지역|범위|지사)")


def local_scope(text):
    """Empty means no local qualifier was given. None denotes explicitly unclear scope."""
    if _UNCLEAR.search(text):
        return None
    places = {m[1] or m[2] or m[3] for m in _LOCAL.finditer(text)}
    segments = {m[1].casefold() + m[2] for m in _DIVISION.finditer(text)}
    return " · ".join(sorted(places | segments))


def country_scope(text):
    return {labels[0] for _, labels in country_mentions(text)}


def residual_scope(prefix, subject):
    """Keep qualifiers between a dated subject and the field being compared.

    Unknown modifiers are not evidence of equivalent business scope. Only
    normalize exact translations and period/qualifier tokens handled elsewhere.
    """
    prefix = _LOCAL.sub(" ", _DIVISION.sub(" ", prefix))
    prefix = without_affiliates(prefix)
    parts = list(prefix)
    for match, _ in country_mentions(prefix):
        parts[match.start():match.end()] = " " * len(match[0])
    for _, match in _entity_mentions(prefix):
        parts[match.start():match.end()] = " " * len(match[0])
    prefix = "".join(parts)
    words = []
    for token in re.findall(r"[A-Za-z가-힣0-9·-]+", prefix):
        value = re.sub(r"(?:에서는|에선|에는|에서|의|은|는|이|가)$", "", token)
        if not value:
            continue
        if (value == subject or token == subject or extract_known_entities(value)
                or re.fullmatch(r"(?:FY)?(?:19|20)\d{2}(?:년도?)?", value, re.I)):
            continue
        if (local_scope(value) or re.fullmatch(
                r"FY|[1-4]Q|Q[1-4]|[12]H|H[12]|[1-4]분기|[상하]반기|\d+월|연간|누적|YTD|연결|별도|기준|실적|회계연도",
                value, re.I)):
            continue
        words.append(value.casefold())
    return " ".join(words)
