"""Conservative sentence bindings for the numeric and qualitative cross checks."""
from dataclasses import replace
from decimal import Decimal
import re

from .cross_check import Claim, Finding
from .cross_check_scope import country_scope, entity, local_scope, residual_scope
from .essential_checks import extract_known_entities, extract_question_slots
from .verification_scope import extract_periods
from .guest_figures import mentions
from .reading_text import fold

_METRIC = {
    "매출총이익": r"매출\s*총이익(?!률)|\bgross profit\b(?! margin)",
    "매출원가": r"매출\s*원가|\bcost of sales\b",
    "영업비용": r"영업\s*비용|\boperating expenses?\b",
    "연구개발비": r"연구\s*개발비|\bresearch and development expenses?\b",
    "부채총계": r"부채\s*총계|\btotal liabilities\b",
    "영업이익률": r"영업\s*이익률|operating (?:profit )?margin",
    "영업이익": r"영업\s*이익(?!률)|operating (?:profit|income)\b(?! margin)",
    "매출액": r"매출(?:액)?(?!\s*(?:총|원가|이익))|\brevenues?\b|\bnet sales\b",
    "순이익": r"(?:당기)?순이익(?!률)|\bnet (?:profit|income)\b(?! margin)",
    "판매량": r"판매(?:량|대수)|sales volume|vehicle sales",
    "점유율": r"점유율|시장\s*비중|market share",
    "성장률": r"성장률|경제성장|성장할|성장\s+할|growth rate",
    "시장규모": r"시장\s*규모|market size",
}
_PATTERNS = {k:re.compile(v, re.I) for k, v in _METRIC.items()}
_MONEY = {"매출액", "영업이익", "순이익", "시장규모", "영업비용", "매출총이익", "매출원가", "연구개발비", "부채총계"}
_MARKET = re.compile(r"(?<!\w)([가-힣a-zA-Z][가-힣a-zA-Z0-9-]+?)\s*시장\s*점유율")
_YEAR = re.compile(r"(?<!\d)(?:19|20)\d{2}(?!\d)")
_DATE = re.compile(r"(20\d{2})년\s*(1[0-2]|0?[1-9])월(?:\s*\d{1,2}일)?\s*(?:발표|발간|공시|전망치|전망\b)")
_FIRM = re.compile(r"([가-힣A-Za-z0-9]+(?:연구원|연구소|증권|은행|협회|기관))|(?:발행처|출처|자료)\s*[:：]\s*([\w&.-]+)")
_FUTURE = re.compile(
    r"전망|예상|추정|예측|forecast|expect|projected|outlook|(?:될|할|날|들|를|일)\s*것(?:이|입|으로|\b)", re.I)
# An amount mentioned in a denial, a target or an unconfirmed plan is not an asserted outcome.
_NOT_ASSERTED = re.compile(
    r"아니(?:다|라|며|었|고|랍|란|에요|어|므|지만|죠|지요)|아닌|아님|아닙|아닐|아냐|"
    r"사실(?:과\s*(?:다르|다릅|달)|이\s*아)|사실무근|잘못된|잘못\s*(?:기재|보도)|"
    r"지\s*(?:않|못)|부인(?:했|하|한|합)|미확인|미확정|계획|예정|"
    r"\b(?:not|never|denied|denies|incorrect|unconfirmed|plans? to)\b", re.I)
_APPROX = re.compile(r"약\s*\d|가량|수준|내외|대략|approximately|about |almost |nearly ", re.I)
_RISK = re.compile(r"최소|최대|이상|이하|미만|초과|상회|하회|목표|조정\s*전|적자|손실|잠정|적어도|"
                   r"~|[<>≤≥]|(?:more|less) than|at least|up to|\bloss\b|not |preliminary|예시|가정", re.I)
_PERIOD_TOKEN = re.compile(
    r"(?<![A-Za-z0-9])(?:(?P<fy>FY)?(?P<year>(?:19|20)\d{2})[-.]?)?"
    r"(?P<part>Q[1-4]|[1-4]Q|H[12]|[12]H)(?P<suffix>(?:19|20)\d{2}|\d{2})?(?![A-Za-z0-9])", re.I)
_SUBANNUAL = re.compile(r"[1-4]\s*분기|[상하]반기|\b(?:[1-4]Q|Q[1-4]|H[12]|[12]H)\b", re.I)
_OTHER_GRAIN = re.compile(r"\bYTD\b|누적|\d+\s*개월|\d+\s*월|연초\s*이후", re.I)
_SPLIT = re.compile(r"(?<=[.?!。])\s+|[\n;；]+")
_EV = re.compile(r"전기차|배터리\s*전기|순수전기|battery[- ]electric|\bBEVs?\b", re.I)
_WORLD = re.compile(r"세계\s*경제|글로벌\s*경제|world economy|global economy", re.I)


def period_text(text):
    """Expand compact report periods for parsing only. Quotes retain the original text."""
    def expand(match):
        year, part, suffix = match.group("year", "part", "suffix")
        if suffix and len(suffix) == 2:
            suffix = "20" + suffix
        return " " + " ".join(filter(None, (match["fy"], year, suffix, part.upper()))) + " "

    return _PERIOD_TOKEN.sub(expand, text).strip()


def _granularity(text):
    periods = extract_periods(text)
    tokens = sorted(periods.quarters) + sorted(periods.halves)
    for match in _OTHER_GRAIN.finditer(text):
        token = re.sub(r"\s+", "", match[0]).upper()
        tokens.append("누적" if token in ("YTD", "연초이후") else token)
    return " ".join(dict.fromkeys(tokens))


def metrics(text):
    return {name for name, p in _PATTERNS.items() if p.search(text)}


def metric_label(text):
    """A bare label can inherit a table unit. A qualified label can describe another measure."""
    label = fold(text).strip()
    return next((name for name, pattern in _PATTERNS.items() if pattern.fullmatch(label)), None)


def complete_prefix(original, limit):
    """Do not turn a clipped statement into an assertion by dropping its final qualifiers."""
    if len(original) <= limit:
        return original
    end = 0
    for boundary in _SPLIT.finditer(original, 0, limit + 1):
        if boundary.start() <= limit:
            end = boundary.start()
    return original[:end]


def sentences(text):
    # Join wrapped words without joining distinct table rows. Recheck against the stored page.
    raw = re.sub(r"(?<=[가-힣a-zA-Z,])[ \t]*\r?\n[ \t]*(?=[a-z가-힣]|\d+(?:\.\d+)?%)", " ", complete_prefix(text, 12000))
    for part in _SPLIT.split(raw):
        part = part.strip()
        if 12 <= len(part) <= 480:
            yield part


def _precision(raw, value):
    m = re.search(r"\d[\d,]*(?:\.\d+)?", raw)
    if not m:
        return Decimal(0)
    n = Decimal(m[0].replace(",", ""))
    if not n:
        return Decimal(0)
    return abs(value / n) * Decimal(1).scaleb(n.as_tuple().exponent)


def _outlook_values(text, metric, values):
    """Only bind an explicitly named annual value, never the previous year or the change."""
    if metric == "성장률" and _WORLD.search(text):
        pair = re.search(r"(20\d{2})년\s*세계\s*경제(?:는|가)?", text)
        if pair:
            matches = [v for v in values if v[2][0] == "%" and
                       re.match(r"\s*(?:\([^()]{1,30}\))?\s*성장\s*할", text[v[1]:])]
            return pair[1], matches
    return None, values


def numeric_claims(question, sentence, evidence, qslots, requested):
    """Split an explicit enumeration only when both operands have the same unambiguous prefix."""
    if not requested or _NOT_ASSERTED.search(sentence) or not _YEAR.search(sentence):
        return []
    found = metrics(sentence)
    if not found & requested:
        return []
    if len(found) < 2:
        single = numeric(question, sentence, evidence, qslots, found=found)
        return [single] if single else []
    if len(found) != 2 or len(set(_YEAR.findall(sentence))) != 1:
        return []
    matches = sorted((_PATTERNS[m].search(sentence).start(), m) for m in found)
    # Only adjacent clauses. Never transfer an issuer, period or denominator to a new subject.
    start, second = matches[0][0], matches[1][0]
    prefix, left, right = sentence[:start], sentence[:second], sentence[second:]
    if not _YEAR.search(prefix) or not re.search(r"(?:,|이며|이고|이고,|및|and|과|와)\s*$", left, re.I):
        return []
    values = mentions(fold(left))
    if len(values) != 1 or len(mentions(fold(right))) != 1:
        return []
    if not re.fullmatch(r"[\s,]*(?:이며|이고|및|and|과|와)?[\s,]*", fold(left)[values[0][1]:], re.I):
        return []
    claims = []
    for part in (left, prefix + right):
        item = numeric(question, part, evidence, qslots, found=metrics(part) & requested)
        if item:
            claims.append(item)
    return claims


def _comparison_scope(question, display_text, qslots, slots, region):
    """Exclude other scopes and flag missing qualifiers for user review."""
    # A country may not be in the short alias list used to rank documents.
    # Compare the explicit names on either side of the amount as well.
    countries = country_scope(display_text)
    if len(countries) > 1:
        # The amount could represent a subset or the combined market.
        return
    requested_countries = country_scope(question)
    if requested_countries and countries and not countries <= requested_countries:
        return
    # A broad region such as Asia does not replace a specific country.
    extra_countries = sorted(c for c in countries if not extract_known_entities(c) & slots.regions)
    region = " · ".join(filter(None, (region, *extra_countries)))
    # A reference to an earlier publication in a trailing clause is not a monthly result.
    grain = _granularity(display_text.split("전망하며")[0])
    requested_grain = _granularity(_DATE.sub(" ", question))
    if requested_grain and grain and not set(grain.split()) <= set(requested_grain.split()):
        return
    if qslots.basis and slots.basis and qslots.basis != slots.basis:
        return
    if "연결" in display_text and "별도" in display_text:
        return
    if re.search(r"회계연도|FY\s*\d", display_text, re.I):
        grain = "회계연도 " + grain
    basis = " ".join(filter(None, (slots.basis, grain, "PPP" if "PPP" in display_text else "")))
    detail = local_scope(display_text)
    requested_detail = local_scope(question)
    if detail and requested_detail and not set(detail.split(" · ")) <= set(requested_detail.split(" · ")):
        return
    if ((requested_detail and not detail) or (qslots.basis and not slots.basis)
            or (requested_grain and not grain) or (requested_countries and not countries and not region)):
        detail = None
    return region, basis, detail


def numeric(question, sentence, evidence, qslots, *, found):
    """Require a unique subject, requested year, metric and compatible local quantity."""
    text = fold(sentence)
    if len(found) != 1 or _RISK.search(text):
        return
    metric = next(iter(found))
    date = _DATE.search(text)
    published = f"{date[1]}-{int(date[2]):02}" if date else ""
    origin = _FIRM.search(text)
    if origin:
        evidence = replace(evidence, origin_id=origin[1] or origin[2])
    display_text = _DATE.sub(" ", text)
    years = set(_YEAR.findall(display_text))
    values = mentions(display_text)
    year, values = _outlook_values(display_text, metric, values)
    if year is None and len(years) == 1:
        year = next(iter(years))
    if not year or year not in _YEAR.findall(_DATE.sub(" ", question)) or not values:
        return
    if metric == "점유율" and _EV.search(text) and _EV.search(question):
        # Split a Q4 share from an explicitly labelled full-year share on the same line.
        if len(values) > 1 and not _granularity(question):
            values = [v for v in values if re.match(r"\s*(?:over|for) the full year", display_text[v[1]:], re.I)
                      or re.match(r"\s*of the (?:EU|European Union) market share", display_text[v[1]:], re.I)]
            if len(values) == 1 and "full year" in display_text[values[0][1]:]:
                display_text = _SUBANNUAL.sub(lambda m: " " * len(m[0]), display_text)
        subject = "전기차"
    elif metric in ("성장률", "시장규모", "판매량") and _EV.search(text) and _EV.search(question):
        subject = "전기차 시장" if "시장" in text and "시장" in question else "전기차"
    elif _WORLD.search(display_text) and _WORLD.search(question) and metric == "성장률":
        subject = "세계경제"
    elif metric == "점유율" and (market := _MARKET.search(question)):
        label = _MARKET.search(display_text)
        if not label or market[1].casefold() != label[1].casefold():
            return
        if residual_scope(question[:market.start()], "") != residual_scope(display_text[:label.start()], ""):
            return
        subject = market[1] + " 시장"
    else:
        subject = ""
    if not values:
        return
    first_value_start = values[0][0]
    corrected = None
    if len(values) == 2 and re.search(r"정정|바로잡", display_text):
        old, new = values
        if old[2][0] != new[2][0] or not re.search(r"에서|→|대신|을|를", display_text[old[1]:new[0]]):
            return
        if not re.search(r"으로|로|정정", display_text[new[1]:]):
            return
        corrected = old[2][1]
        values = [new]
    if len(values) != 1:
        return
    start, end, (unit, value) = values[0]
    if metric in _MONEY and unit not in {"KRW", "USD", "JPY", "EUR"}:
        return
    if metric in {"점유율", "성장률", "영업이익률"} and unit not in {"%", "%p"}:
        return
    if metric == "판매량" and unit != "대":
        return
    if re.search(r"증가율|증감률|감소율|전년\s*대비|YoY|change in|fell by|grew by|"
                 r"(?:원|엔|달러|유로|대)\s*(?:씩\s*)?(?:증가|감소|늘|줄|하락|상승)", display_text, re.I):
        return
    slots = extract_question_slots(display_text)
    subject = subject or entity(display_text, question, slots, qslots)
    if not subject:
        return
    # A company's share and the market-wide share are different observations.
    # Keep the market when matching an explicitly named issuer, including a
    # subsidiary. An unrequested or unknown owner cannot confirm a conflict.
    owner = ""
    if metric == "점유율" and (slots.companies or qslots.companies):
        owner = entity(display_text, question, slots, qslots)
        if not owner:
            return
    if subject == "전기차" and metric == "점유율":
        if re.search(r"EU27 and Norway|EU(?:27)?와 노르웨이", display_text, re.I):
            region = "EU27 + 노르웨이"
        elif re.search(r"\bEU\b|\bEU27\b|유럽연합", display_text, re.I):
            region = "EU"
        else:
            region = " · ".join(sorted(slots.regions))
        if not region or (qslots.regions and not (qslots.regions & slots.regions)
                          and not (region.startswith("EU") and qslots.regions & {"eu", "europe"})):
            return
        metric = "BEV 점유율" if re.search(r"배터리\s*전기|순수전기|battery[- ]electric|\bBEV", text, re.I) else "점유율"
    else:
        if subject.startswith("전기차") and slots.companies and not owner:
            subject = entity(display_text, question, slots, qslots)
            if not subject:
                return
        region = " · ".join(sorted(slots.regions))
        if not region and re.search(r"글로벌|전\s*세계|worldwide|global", display_text, re.I):
            region = "글로벌"
        if qslots.regions and not slots.regions <= qslots.regions:
            return
    if owner and owner != subject:
        subject = f"{owner} · {subject}"
    scope = _comparison_scope(question, display_text, qslots, slots, region)
    if scope is None:
        return
    region, basis, detail = scope
    scenario = " ".join(re.findall(r"기준\s*시나리오|낙관|비관|보수적|고성장|저성장|조정후|조정\s*영업", display_text))
    raw = display_text[start:end]
    approx = bool(_APPROX.search(display_text[max(0, start-16):end+5]))
    kind = "forecast" if _FUTURE.search(text) else "actual"
    if detail is not None and (metric in _MONEY or metric == "영업이익률"):
        heading = _PATTERNS[metric].search(display_text)
        if heading:
            # A line of business may be specified after the metric, too.
            # In a correction the old value and the correction verb are not scope.
            middle = display_text[heading.end():first_value_start]
            middle = re.sub(r"^(?:은|는|이|가|\s*(?:was|is|were|are)\b)", "", middle, flags=re.I)
            middle = re.sub(r"(?:약|전망(?:치)?(?:는|은)?|예상(?:치)?(?:는|은)?)\s*$", "", middle)
            extra = residual_scope(display_text[:heading.start()] + " " + middle, subject)
            detail = " · ".join(filter(None, (detail, extra)))
    return Claim(subject, metric, year, unit, value, evidence, ("약 " if approx else "")+raw,
                 basis, region, scenario, kind, _precision(raw, value), published, corrected, approx, detail)


# Only compare a directly attributed direction. The reader handles
# conditional language and descriptions of more complex causal links.
_OUTCOME = re.compile(
    r"(?:(?P<up>(?:증가|상승)(?:할|세를 보일)|확대될|늘어날|오를)|"
    r"(?P<down>(?:감소|하락)(?:할|세를 보일)|축소될|줄어들|내릴))"
    r"\s*(?:전망(?:이다|입니다)?|것으로\s*예상(?:된다|됩니다))[.!。]?$")
_REASON = re.compile(r"(?:이유|원인|요인)(?:은|는)\s+(.+?)(?:이다|입니다)[.!。]?$")
_TOPIC_REQUEST = re.compile(r"(?:에\s*대한\s*|의\s*)?(전망|이유|원인|요인|견해|배경)")


def view_claims(question, sentence, ref):
    request = _TOPIC_REQUEST.search(question)
    if not request or _NOT_ASSERTED.search(sentence) or re.search(r"않|아니|무관|제외|부인", sentence):
        return []
    # The topic must literally appear as the subject in both sources. Keep
    # subperiods and local modifiers in the matching context.
    topic = question[:request.start()].strip()
    topic = _YEAR.sub("", topic).removeprefix("년").strip()
    if not topic or len(topic) > 72 or _YEAR.search(topic):
        return []
    years = set(_YEAR.findall(sentence))
    if len(years) > 1 or (_YEAR.search(question) and years != set(_YEAR.findall(question))):
        return []
    text = re.sub(r"^(?:19|20)\d{2}년?\s*", "", sentence.strip())
    match = re.match(re.escape(topic) + r"(?:은|는|이|가)?\s+", text)
    if not match:
        return []
    predicate = text[match.end():]
    if request[1] == "전망":
        direct = _OUTCOME.fullmatch(predicate)
        if not direct:
            return []
        terms = ["증가" if direct["up"] else "감소"]
        kind = "direction"
    else:
        reasons = _REASON.fullmatch(predicate)
        if not reasons:
            return []
        terms = re.split(r"(?:과|와|,|및)\s+", reasons[1])
        if any(not re.fullmatch(r"[\w· -]{2,40}", term) for term in terms):
            return []
        kind = "factor"
    return [Claim(topic, request[1], next(iter(years), ""), "view", Decimal(0), ref, term, kind=kind)
            for term in terms]


def compare_views(claims):
    groups = {}
    for c in claims:
        groups.setdefault(c.key, []).append(c)
    for group in groups.values():
        docs = {c.evidence.document_id for c in group}
        if len(docs) < 2:
            continue
        factors = {c.display for c in group}
        if group[0].kind == "direction":
            if len(factors) == 2 and all(
                    len({c.display for c in group if c.evidence.document_id == doc}) == 1 for doc in docs):
                yield Finding("different_view", tuple(group), 0)
            continue
        for factor in sorted(factors):
            related = tuple(c for c in group if c.display == factor)
            status = "common_view" if {c.evidence.document_id for c in related} == docs else "additional_view"
            yield Finding(status, related, 0)
