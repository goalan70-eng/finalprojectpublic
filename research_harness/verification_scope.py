"""Parse subjects, reporting periods, and accounting basis from the question and its history."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Iterable

from .domain.affiliates import GROUPS, affiliates, without_affiliates
from .value_checks import calendar_text, extract_metrics, metric_matches


# ---- Normalization helpers --------------------------------------------------

def compact(text: str | None) -> str:
    if not text:
        return ""
    return re.sub(r"[\s·•\-_/()\[\],.:;\"'‘’`]+", "", str(text).casefold())


# ---- Rule 2: Company / Region / Entity matching & strict mismatch block -----

_ENTITY_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    # Major automakers / OEMs & corporations
    ("hyundai_kia", ("현대기아차", "현대·기아", "현대-기아", "현대기아", "hyundai-kia", "hyundai kia")),
    ("hyundai", ("현대차", "현대자동차", "hyundai motor", "hyundai")),
    ("kia", ("기아", "기아차", "kia corp", "kia")),
    ("toyota", ("토요타", "도요타", "toyota")),
    ("honda", ("혼다", "honda")),
    ("tesla", ("테슬라", "tesla")),
    ("byd", ("비야디", "byd")),
    ("geely", ("지리", "geely")),
    ("suzuki", ("스즈키", "suzuki")),
    ("nissan", ("닛산", "nissan")),
    ("volkswagen", ("폭스바겐", "volkswagen", "vw")),
    ("bmw", ("bmw",)),
    ("mercedes", ("벤츠", "메르세데스", "mercedes", "mercedes-benz")),
    ("gm", ("지엠", "general motors", "gm")),
    ("ford", ("포드", "ford")),
    ("samsung", ("삼성전자", "삼성sdi", "삼성", "samsung")),
    ("lg", ("lg에너지솔루션", "lg전자", "lg화학", "lg")),
    ("sk", ("sk하이닉스", "sk온", "sk on", "sk")),
    # Regions & countries
    ("south_korea", ("대한민국", "한국", "한국계", "국내", "south korea", "korea")),
    ("united_states", ("미국", "미국계", "대미", "united states", "u.s.", "u.s", "usa")),
    ("china", ("중국", "중국산", "대중국", "china")),
    ("non_china", ("비중국", "非중국", "non-china", "non china")),
    ("japan", ("일본", "일본계", "japan")),
    ("germany", ("독일", "germany")),
    ("france", ("프랑스", "france")),
    ("spain", ("스페인", "spain")),
    ("ireland", ("아일랜드", "ireland")),
    ("italy", ("이탈리아", "italy")),
    ("uk", ("영국", "united kingdom", "u.k.", "britain")),
    ("india", ("인도", "india")),
    ("eu", ("유럽연합", "european union", "eu")),
    ("europe", ("유럽", "유럽계", "europe")),
    ("north_america", ("북미", "north america", "n. america")),
    ("asia", ("아시아", "asia")),
    ("mexico", ("멕시코", "mexico")),
    ("canada", ("캐나다", "canada")),
    ("brazil", ("브라질", "brazil")),
    ("denmark", ("덴마크", "denmark")),
    ("norway", ("노르웨이", "norway")),
    ("turkiye", ("튀르키예", "터키", "türkiye", "turkiye", "turkey")),
    ("switzerland", ("스위스", "switzerland")),
    ("poland", ("폴란드", "poland")),
    ("malta", ("몰타", "malta")),
    # Powertrain / segment subjects
    ("bev", ("배터리 전기차", "배터리전기차", "순수전기차", "bev")),
    ("icev", ("내연기관차", "내연기관", "icev")),
    ("phev", ("플러그인 하이브리드", "phev")),
)

_GENERIC_SUBJECTS = frozenset({
    "", "전체", "합계", "총계", "글로벌", "세계", "전세계", "전 세계",
    "total", "all", "global", "world", "overall", "summary",
})

_NON_ENTITY_POSSESSIVE = re.compile(
    r"^(?:위|앞|아래|다음|이|그|해당|두|세|각|전체|모든|최근|최신|금년|올해|내년|작년|전년|"
    r"보고서|문서|자료|결과|표|차트|그래프|그림|항목|수치|지표|비중|비율|규모|금액|가격|성장률|증감률)$"
)


def _entity_patterns() -> list[tuple[str, re.Pattern[str]]]:
    compiled = []
    for canon, aliases in _ENTITY_GROUPS:
        parts = []
        for alias in sorted(aliases, key=len, reverse=True):
            esc = re.escape(alias)
            if re.fullmatch(r"[A-Za-z0-9.\- ]+", alias):
                parts.append(rf"(?<![A-Za-z0-9]){esc}(?![A-Za-z0-9])")
            else:
                # Korean suffixes can be attached, but a name embedded in a
                # longer word is not itself an issuer.
                parts.append(rf"(?<![가-힣A-Za-z]){esc}")
        compiled.append((canon, re.compile("|".join(parts), re.I)))
    return compiled


_COMPILED_ENTITIES = _entity_patterns()

# Short homonyms need context. A general noun in a sentence is not
# sufficient evidence for imposing a company or a country filter.
_ISSUER_CONTEXT = re.compile(
    r"(?:의|가|는|에서)?\s*(?:자동차|모터스|그룹|기업|매출|영업|이익|판매|생산|실적|주가|사업보고서)")
_HOMONYMS = {
    "지리": _ISSUER_CONTEXT,
    "기아": _ISSUER_CONTEXT,
    "인도": re.compile(r"에서|의|산|계|와|로|에|(?:가|는)?\s*(?:국가|시장|지역|현지|진출|수출|수입|경제|정부|판매|생산)"),
}


def valid_entity_mention(canon, text, match):
    """Apply the same word and context boundaries to search and exclusions."""
    word = match[0]
    if canon in _COMPANY_CANONS or canon in _REGION_CANONS and re.search("[가-힣]$", word):
        from .domain.companies import longer_name
        longer = longer_name(text, *match.span())
        if (longer and not (canon in GROUPS and affiliates(longer))
                and not re.match(r"(?:이었|였|이야|인데|인가|입니다|이에요|예요)", text[match.end():])):
            return False
    return (word not in _HOMONYMS or _HOMONYMS[word].match(text, match.end()) is not None
            or re.fullmatch(r"(?:그럼\s*)?" + word + r"(?:은|는)?[?.! ]*", text) is not None)


def _entity_mentions(text):
    for canon, pattern in _COMPILED_ENTITIES:
        for match in pattern.finditer(text):
            if valid_entity_mention(canon, text, match):
                yield canon, match


def extract_known_entities(text: str | None) -> set[str]:
    """Extract canonical known company/region/country/subject identifiers from text."""
    if not text:
        return set()
    cleaned = str(text)
    found = {canon for canon, _ in _entity_mentions(cleaned)}

    # Disambiguate compound names so they don't also trigger partial substrings erroneously
    if "non_china" in found:
        # Remove plain 'china' only if text doesn't independently mention China outside Non-China/비중국
        stripped = re.sub(r"(?:비중국|非중국|non[- ]?china)", " ", cleaned, flags=re.I)
        if not any(pat.search(stripped) for canon, pat in _COMPILED_ENTITIES if canon == "china"):
            found.discard("china")
    if "hyundai_kia" in found:
        stripped = re.sub(r"(?:현대기아차|현대·기아|현대-기아|현대기아|hyundai[- ]kia)", " ", cleaned, flags=re.I)
        if not any(pat.search(stripped) for canon, pat in _COMPILED_ENTITIES if canon == "hyundai"):
            found.discard("hyundai")
        if not any(pat.search(stripped) for canon, pat in _COMPILED_ENTITIES if canon == "kia"):
            found.discard("kia")
    if "eu" in found:
        stripped = re.sub(r"(?:유럽연합|european union|\beu\b)", " ", cleaned, flags=re.I)
        if not any(pat.search(stripped) for canon, pat in _COMPILED_ENTITIES if canon == "europe"):
            found.discard("europe")
    return found


def canonical_entity(name: str | None) -> str:
    """Return canonical entity key if recognized, else normalized compact form."""
    if not name:
        return ""
    norm = compact(name)
    if norm in _GENERIC_SUBJECTS:
        return ""
    known = extract_known_entities(name)
    if len(known) == 1:
        return next(iter(known))
    return norm


def _entities_compatible(canon_a: str, canon_b: str) -> bool:
    if not canon_a or not canon_b or canon_a == canon_b:
        return True
    # Compatible hierarchy pairs (e.g. Hyundai-Kia includes Hyundai/Kia; EU ~ Europe)
    compat_pairs = {
        frozenset(("hyundai_kia", "hyundai")),
        frozenset(("hyundai_kia", "kia")),
        frozenset(("eu", "europe")),
    }
    return frozenset((canon_a, canon_b)) in compat_pairs


def _strip_report_publisher_prefix(question: str) -> str:
    """Remove report-title attribution prefixes ('한국은행 보고서에서', 'ACEA 보고서 기준') from entity targets."""
    cleaned = re.sub(
        r"(?:[가-힣A-Za-z0-9·\- ]{1,30}?)\s*(?:보고서|리포트|자료|발표|문서)(?:에서|에|의|기준|상)?",
        " ",
        question,
    )
    return cleaned


def check_entity_mismatch(question: str, subject: str | None, context_text: str = "") -> str | None:
    """Strictly detect company/region/entity mismatch between question and observation subject.

    Returns a Korean rejection reason when a clear conflict exists, else None.
    """
    if not subject or compact(subject) in _GENERIC_SUBJECTS:
        return None
    obs_entities = extract_known_entities(subject)
    if not obs_entities:
        # Check custom Korean company/organization name mismatch via possessive in question
        m = re.match(r"^\s*([가-힣A-Za-z0-9\-]{2,15})의\s+", question)
        if m and not _NON_ENTITY_POSSESSIVE.match(m.group(1)):
            q_owner = compact(m.group(1))
            s_comp = compact(subject)
            if q_owner and s_comp and q_owner not in s_comp and s_comp not in q_owner:
                # Only block if subject is not mentioned anywhere in the question
                if s_comp not in compact(question):
                    return f"질문 대상('{m.group(1)}')과 원문 대상('{subject}')이 일치하지 않습니다."
        return None

    q_entities = extract_known_entities(_strip_report_publisher_prefix(question))
    if not q_entities:
        # Question didn't constrain to a specific known entity/region
        return None

    # Allow when ANY entity in obs_entities matches or is compatible with ANY entity in q_entities
    for oe in obs_entities:
        if any(_entities_compatible(oe, qe) for qe in q_entities):
            return None
    # Also check full question (in case publisher name itself IS the queried company, e.g. Toyota presentation)
    q_full_entities = extract_known_entities(question)
    for oe in obs_entities:
        if any(_entities_compatible(oe, qe) for qe in q_full_entities):
            return None

    return f"질문에서 요청한 기업·지역·대상과 다른 대상('{subject}')의 수치이므로 차단했습니다."


_COMPANY_CANONS: frozenset[str] = frozenset({
    "hyundai_kia", "hyundai", "kia", "toyota", "honda", "tesla", "byd", "geely",
    "suzuki", "nissan", "volkswagen", "bmw", "mercedes", "gm", "ford", "samsung", "lg", "sk",
})
_REGION_CANONS: frozenset[str] = frozenset({
    "south_korea", "united_states", "china", "non_china", "japan", "germany", "france",
    "spain", "ireland", "italy", "uk", "india", "eu", "europe", "north_america", "asia",
    "mexico", "canada", "brazil", "denmark", "norway", "turkiye", "switzerland", "poland", "malta",
})
_POWERTRAIN_CANONS: frozenset[str] = frozenset({"bev", "icev", "phev"})

_PREVIOUS_QUARTER = re.compile(r"(?:직전|이전)\s*분기|previous quarter", re.I)
_FOLLOWUP_WORD = re.compile(
    r"(?:그럼|그렇다면|그러면|아니|그거|그것|이거|그룹|위|앞|방금|둘|두|중|회사|기업|곳|어디|어느|쪽|더|"
    r"다시|같은|이어서|그대로|직전|해당|전년|이전|연간|온기|분기|반기|기간|기준|실제|실적|전망|연결|별도|"
    r"출처|근거|표로|그래프로|차트로|비교|대비|같이|함께|각각|정리|확인|추가|바꿔|보여|알려|말해|"
    r"높아|낮아|얼마(?:였(?:나요|죠|어|지|나)|예요|야)?|인가요|입니다|해|줘|주세요|도|은|는|의|이|가|과|와|을|를|로|으로|요|만|에서|"
    r"그|차이|증감|연도|년도|FY|[QH][1-4]|[1-4][QH]|(?:19|20)\d{2}년?|[1-4]분기|상반기|하반기)",
    re.I,
)


def _continuation(text: str, slots: ConversationSlots) -> bool:
    """Keep the conversation, but only inject constraints for understood fragments."""
    if not text or len(text) > 200:
        return False
    if _MALGO_SPLIT_RE.search(text):
        # A correction still needs a recognized replacement.
        text = _MALGO_SPLIT_RE.split(text)[-1]
    if not (slots.metrics or slots.companies or slots.regions or not slots.periods.empty
            or slots.basis or _COMPARE_FOLLOWUP_RE.search(text)
            or _PREVIOUS_QUARTER.search(text) or re.search(r"직전|같은|다시|그거|그것|이거|방금", text)):
        return False
    # Ignore only a translated field/segment label. An unknown parenthesis
    # may itself identify the subject of a new question.
    if slots.metrics:
        for label in re.finditer(r"\(([A-Za-z &.-]+)\)", text):
            if (set(extract_metrics(label[1])) & set(slots.metrics)
                    or text[:label.start()].rstrip().endswith("부문")):
                text = text.replace(label[0], " ")
                text = re.sub(r"\S+\s*부문(?=\s)", " ", text)
    text = without_affiliates(text)
    letters = list(text)
    for _, m in _entity_mentions(text):
        letters[m.start():m.end()] = " " * len(m[0])
    for start, end, _ in metric_matches(text):
        letters[start:end] = " " * (end - start)
    remainder = "".join(letters)
    # Unrecognized names in other scripts must also stop implicit inheritance.
    for token in re.findall(r"[^\W_]+", remainder):
        pos = 0
        while pos < len(token):
            match = _FOLLOWUP_WORD.match(token, pos)
            if not match:
                return False
            pos = match.end()
    return True


_COMPARE_SUBJECTS = re.compile(r"둘\s*중|두\s*(?:회사|기업|곳)|서로|비교|어디가\s*더|어느\s*쪽")
_COMPARE_FOLLOWUP_RE = re.compile(_COMPARE_SUBJECTS.pattern + r"|표로|그래프로|차트로|출처|근거")
_CORRECTION_RE = re.compile(
    r"(?:아니\s*,?\s*|아\s+)?(?P<old>[가-힣A-Za-z0-9·\-\s]{1,20}?)\s*말고(?!도)\s*(?P<new>[가-힣A-Za-z0-9·\-\s()&]{1,36})",
    re.I,
)
_MALGO_SPLIT_RE = re.compile(r"\s*말고(?!도)\s*")
_CLAUSE_DELIM_RE = re.compile(r"(?:에서는|에서|[,.:;?!])\s+")
_LEADING_PERIOD_TOKEN_RE = re.compile(
    r"^(?:(?:FY\s*)?(?:19|20)\d{2}\s*(?:년(?:도)?)?|['’‘]\d{2}\s*년?|[1-4]\s*분기|\bQ[1-4]\b|\b[1-4]Q\b|"
    r"상반기|하반기|\b1H\b|\b2H\b|\bH[12]\b|연간|온기|회계연도)\s+",
    re.I,
)
_ADD_PERIOD_ALONGSIDE_RE = re.compile(
    r"(?:(?:19|20)\d{2}\s*년(?:도)?|FY\s*(?:19|20)?\d{2}|[1-4]\s*분기|\bQ[1-4]\b|\b[1-4]Q\b|"
    r"상반기|하반기|전년|작년|지난해)\s*(?:도|하고|과|와)?\s*(?:같이|함께|추가|비교|포함)"
    r"|(?:같이|함께)\s*(?:보여|비교|알려).{0,16}(?:(?:19|20)\d{2}\s*년|[1-4]\s*분기|상반기|하반기)",
    re.I,
)
_ANNUAL_GRAIN_RE = re.compile(
    r"연간|온기|회계연도|12개월|full\s*year|annual|fiscal\s*year|\bFY\s*(?:19|20)?\d{2}\b|"
    r"(?:19|20)\d{2}년\s*3월\s*종료\s*회계연도",
    re.I,
)
_SUBANNUAL_GRAIN_RE = re.compile(
    r"반기|상반기|하반기|6개월|six\s*months|half[- ]year|\b(?:1H|2H|H1|H2)\b|"
    r"[1-3]\s*분기\s*(?:누적|실적)?|\b[1-3]Q\b|\bQ[1-3]\b|three\s*months|nine\s*months",
    re.I,
)
_ACTUAL_CUE_RE = re.compile(
    r"확정\s*실적|실제\s*(?:실적|생산량|매출|수치)|(?<!예상\s)(?<!전망\s)실적(?:\s*(?:은|는|이|가|을|를|으로|기준)|(?=[?.,!\s]|$))|\bactuals?\b",
    re.I,
)
_FORECAST_CUE_RE = re.compile(r"전망|예상|가이던스|수정\s*전망|\b(?:forecast|outlook|guidance|estimate)\b", re.I)


@dataclass(frozen=True)
class ConversationSlots:
    """Structured constraints resolved across the current question and valid prior turns."""
    companies: frozenset[str] = frozenset()
    regions: frozenset[str] = frozenset()
    metrics: tuple[str, ...] = ()
    periods: "PeriodSet" = None  # type: ignore[assignment]
    soft_periods: "PeriodSet" = None  # type: ignore[assignment]
    period_grain: str = ""            # "annual" | "subannual" | ""
    basis: str = ""                   # "연결" | "별도" | ""
    actual_vs_forecast: str = ""      # "actual" | "forecast" | ""
    inherited_fields: tuple[str, ...] = ()
    effective_question: str = ""
    specific_companies: frozenset[str] = frozenset()

    @property
    def company_targets(self):
        """Preserve exact subsidiaries for display and search, keeping broader keys for recall."""
        groups = set()
        for firm in self.specific_companies:
            groups.update(extract_known_entities(firm) & GROUPS)
        return (self.companies - groups) | self.specific_companies

    def __post_init__(self):
        if self.periods is None:
            object.__setattr__(self, "periods", PeriodSet(frozenset(), frozenset(), frozenset()))
        if self.soft_periods is None:
            object.__setattr__(self, "soft_periods", PeriodSet(frozenset(), frozenset(), frozenset()))

    @property
    def scope(self) -> str:
        if self.regions:
            return "region"
        if self.companies:
            return "company"
        return ""


def _extract_period_grain(text: str | None) -> str:
    if not text:
        return ""
    has_ann = bool(_ANNUAL_GRAIN_RE.search(text))
    has_sub = bool(_SUBANNUAL_GRAIN_RE.search(text))
    if has_ann and not has_sub:
        return "annual"
    if has_sub and not has_ann:
        return "subannual"
    return ""


def _find_corrections(raw: str) -> list[tuple[int, int, str, str]]:
    """Locate strictly scoped `'X 말고 Y'` corrections without crossing clause or year boundaries.

    Returns list of `(replace_start, replace_end, old_phrase, new_phrase)` spans in `raw`
    where `[replace_start:replace_end]` covers `old_phrase + ' 말고 '` so replacing it with
    `""` removes ONLY the negated target `X` while keeping preceding context (e.g. `FY2025 연간 매출에서`) intact.
    """
    text = str(raw or "")
    matches = list(_MALGO_SPLIT_RE.finditer(text))
    if not matches:
        return []
    found: list[tuple[int, int, str, str]] = []
    prev_end = 0
    for idx, m in enumerate(matches):
        next_start = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        before = text[prev_end:m.start()]
        after_full = text[m.end():next_start]
        new_clause = re.split(r"[.?!\n]", after_full, maxsplit=1)[0].strip()
        if not before.strip() or not new_clause:
            prev_end = m.end()
            continue

        # 1. Never cross clause/scope delimiters such as '에서', ',', '.' before '말고'
        seg_offset = 0
        for delim in _CLAUSE_DELIM_RE.finditer(before):
            if before[delim.end():].strip():
                seg_offset = delim.end()
        candidate = before[seg_offset:]
        # Strip leading conversational interjections ('아니,', '아 ')
        interj = re.match(r"^\s*(?:아니\s*,?\s*|아\s+)", candidate)
        if interj:
            seg_offset += interj.end()
            candidate = before[seg_offset:]

        # 2. If `new_clause` does NOT introduce a period/grain, never swallow leading year/period tokens into `old`!
        new_has_period = not extract_periods(new_clause).empty or bool(_extract_period_grain(new_clause))
        if not new_has_period:
            while True:
                pm = _LEADING_PERIOD_TOKEN_RE.match(candidate)
                if not pm or not candidate[pm.end():].strip():
                    break
                seg_offset += pm.end()
                candidate = before[seg_offset:]

        # 3. Cap negated `old` phrase to at most the last 3 tokens immediately before '말고'
        tok_matches = list(re.finditer(r"\S+", candidate))
        if len(tok_matches) > 3:
            keep_from = tok_matches[-3].start()
            seg_offset += keep_from
            candidate = before[seg_offset:]

        old_phrase = candidate.strip()
        if old_phrase:
            lead_ws = len(candidate) - len(candidate.lstrip())
            replace_start = prev_end + seg_offset + lead_ws
            found.append((replace_start, m.end(), old_phrase, new_clause))
        prev_end = m.end()
    return found


def _strip_cancelled_clauses(raw: str | None) -> str:
    """Remove only the strictly scoped negated `X 말고 ` phrase(s), preserving earlier years/clauses."""
    text = str(raw or "")
    corrections = _find_corrections(text)
    if not corrections:
        return text
    parts = []
    cursor = 0
    for start, end, _old, _new in corrections:
        if start >= cursor:
            parts.append(text[cursor:start])
            cursor = end
    parts.append(text[cursor:])
    return " ".join("".join(parts).split())


def extract_question_slots(question: str | None) -> ConversationSlots:
    """Extract structured constraints from a single question, honoring scoped 'X 말고 Y' corrections."""
    raw = str(question or "")
    # Remove ONLY the strictly scoped negated 'X 말고' phrase before extracting active slots (fixes B2/BL16)
    active_text = _strip_cancelled_clauses(raw)
    cleaned_for_entities = _strip_report_publisher_prefix(active_text)
    ents = extract_known_entities(cleaned_for_entities) | extract_known_entities(active_text)
    companies = frozenset(ents & _COMPANY_CANONS)
    regions = frozenset(ents & _REGION_CANONS)
    metrics = extract_metrics(active_text)
    periods = extract_periods(active_text, strip_editions=True)
    grain = _extract_period_grain(active_text)
    basis = single_accounting_basis(active_text)
    avf = ""
    if _ACTUAL_CUE_RE.search(active_text) and not _FORECAST_CUE_RE.search(active_text):
        avf = "actual"
    elif _FORECAST_CUE_RE.search(active_text) and not _ACTUAL_CUE_RE.search(active_text):
        avf = "forecast"
    return ConversationSlots(
        companies=companies,
        specific_companies=frozenset(affiliates(active_text)) if companies & GROUPS else frozenset(),
        regions=regions,
        metrics=metrics,
        periods=periods,
        period_grain=grain,
        basis=basis,
        actual_vs_forecast=avf,
        effective_question=raw,
    )


def _cancelled_slots(question: str) -> tuple[set[str], set[str], set[str], set[str]]:
    """Return `(cancelled_companies, cancelled_regions, cancelled_metrics, cancelled_bases)` from scoped 'X 말고 Y'."""
    c_comp, c_reg, c_met, c_bas = set(), set(), set(), set()
    for _start, _end, old, _new in _find_corrections(question or ""):
        ents = extract_known_entities(old)
        c_comp |= ents & _COMPANY_CANONS
        c_reg |= ents & _REGION_CANONS
        c_met |= set(extract_metrics(old))
        c_bas |= extract_accounting_basis(old)
    return c_comp, c_reg, c_met, c_bas


def _inherit_periods(question, cur, prior_slots, entity_switched, inherited):
    # 4. Periods: merge ONLY when user explicitly adds another period ('2023년도 같이'),
    # NEVER merge prior years on metric/segment '같이' ('자동차 부문 매출도 같이 확인해줘', fixes BL16).
    years = set(cur.periods.years)
    quarters = set(cur.periods.quarters)
    halves = set(cur.periods.halves)
    soft_quarters: set[str] = set()
    soft_halves: set[str] = set()
    add_period_alongside = bool(_ADD_PERIOD_ALONGSIDE_RE.search(question))
    last_prior_years = next((ps.periods.years for ps in reversed(prior_slots) if ps.periods.years), frozenset())
    explicit_year_changed = bool(
        cur.periods.years and not add_period_alongside and last_prior_years
        and not (set(cur.periods.years) & last_prior_years)
    )
    explicit_annual = (cur.period_grain == "annual")

    # A new edition is a boundary for earlier periods, not a year of results.
    if release_dates(question):
        prior_slots = ()
    elif prior_slots and cur.periods.empty and not entity_switched and not explicit_annual:
        anchor = prior_slots[-1]
        dates = release_dates(anchor.effective_question)
        if dates and anchor.periods.empty:
            prior_slots = ()
            if len(dates) == 1 and _PREVIOUS_QUARTER.search(question):
                year, month = dates[0]
                quarter = (month - 1) // 3
                years.add(str(year - 1 if quarter == 0 else year))
                quarters.add(f"Q{quarter or 4}")
                inherited.append("기간")
        elif _PREVIOUS_QUARTER.search(question):
            # Shift a single explicit observation period. Neither a comparison nor an older
            # turn can supply a missing anchor, even when the last answer used a date.
            prior_slots = ()
            p = anchor.periods
            if len(p.years) == len(p.quarters) == 1 and not p.halves:
                year = int(next(iter(p.years)))
                quarter = int(next(iter(p.quarters))[1]) - 1
                years.add(str(year if quarter else year - 1))
                quarters.add(f"Q{quarter or 4}")
                inherited.append("기간")

    if not years or add_period_alongside:
        for ps in reversed(prior_slots):
            if ps.periods.years:
                years |= set(ps.periods.years)
                if "기간" not in inherited:
                    inherited.append("기간")
                if not add_period_alongside:
                    break

    # Sub-annual periods (quarters / halves):
    # - Never inherit onto an explicit annual question or an explicit different-year question (BL16).
    # - When switching to a different company without stating a quarter/half (BL11), record as a
    #   soft hint (`soft_periods`) for user confirmation instead of a hard `period_mismatch_flags` blocker!
    can_inherit_subannual = not explicit_annual and not explicit_year_changed
    if can_inherit_subannual and not quarters and not cur.periods.halves:
        for ps in reversed(prior_slots):
            if ps.periods.quarters:
                if entity_switched:
                    soft_quarters |= set(ps.periods.quarters)
                else:
                    quarters |= set(ps.periods.quarters)
                break
    if can_inherit_subannual and not halves and not cur.periods.quarters:
        for ps in reversed(prior_slots):
            if ps.periods.halves:
                if entity_switched:
                    soft_halves |= set(ps.periods.halves)
                else:
                    halves |= set(ps.periods.halves)
                break
    periods = PeriodSet(frozenset(years), frozenset(quarters), frozenset(halves))
    soft_periods = PeriodSet(frozenset(), frozenset(soft_quarters), frozenset(soft_halves))

    # 5. Period grain (annual vs subannual): never overwrite explicit year switch with prior grain
    grain = cur.period_grain
    if not grain and not explicit_year_changed:
        for ps in reversed(prior_slots):
            if ps.period_grain:
                grain = ps.period_grain
                break
    return periods, soft_periods, grain, explicit_year_changed, explicit_annual


def resolve_conversation_slots(question: str, earlier: Iterable = ()) -> ConversationSlots:
    """Resolve current question constraints by inheriting omitted slots from recent valid turns (F7/F1).

    Explicit overrides in the current turn take priority; omitted slots inherit from the most
    recent prior turn first (e.g. A1 매출액 -> A2 영업이익 -> A3 '그럼 혼다는?' inherits 영업이익).
    Never overwrites an explicit year/grain with prior-turn sub-annual/forecast constraints (BL16),
    and treats prior-company quarters/halves as soft confirmation hints rather than hard blockers
    when switching to a different company (BL11).
    """
    cur = extract_question_slots(question)
    prior_list = list(earlier or ())
    if not prior_list:
        return cur

    has_correction = bool(_find_corrections(question))
    if not _continuation(question, cur):
        return cur

    # Extract slots from each prior turn (oldest -> newest) so the newest explicit turn wins
    prior_slots = []
    for item in reversed(prior_list):
        previous = getattr(item, "question", "") or ""
        previous_slots = extract_question_slots(previous)
        prior_slots.append(previous_slots)
        if not _continuation(previous, previous_slots):
            break
    prior_slots.reverse()
    c_comp, c_reg, c_met, c_bas = _cancelled_slots(question)
    inherited: list[str] = []

    is_compare_or_format = bool(_COMPARE_FOLLOWUP_RE.search(question))

    last_prior_companies = next((ps.companies for ps in reversed(prior_slots) if ps.companies), frozenset())
    last_prior_regions = next((ps.regions for ps in reversed(prior_slots) if ps.regions), frozenset())
    last_prior_metrics = next((set(ps.metrics) for ps in reversed(prior_slots) if ps.metrics), set())

    entity_switched = bool(cur.companies and last_prior_companies and not (set(cur.companies) & last_prior_companies))
    previous_firms = next((ps.specific_companies for ps in reversed(prior_slots) if ps.companies), frozenset())
    if cur.specific_companies and previous_firms and not cur.specific_companies & previous_firms:
        entity_switched = True
    region_switched = bool(cur.regions and last_prior_regions and not (set(cur.regions) & last_prior_regions))
    metric_switched = bool(cur.metrics and last_prior_metrics and not (set(cur.metrics) & last_prior_metrics))

    # Topic-switch / self-contained reset (Step 4):
    # - Switching BOTH subject (region/company) AND metric (e.g. "독일 가격 변화" -> "중국 브랜드 점유율은?")
    #   is a fresh topic, NOT slot inheritance: reset prior search/context constraints cleanly.
    # - A self-contained question carrying its own subject + metric + explicit period(s) (even if
    #   prefaced casually with "그럼 ...") must also NOT inherit stale prior-topic constraints.
    if not has_correction:
        if not is_compare_or_format and (entity_switched or region_switched) and metric_switched:
            return cur
        if (cur.companies or cur.regions) and cur.metrics and not cur.periods.empty and (
                not is_compare_or_format or entity_switched or region_switched):
            return cur

    # Formatting refers to the last answer. Only a comparison (including
    # reformatting a comparison) brings back multiple earlier companies.
    companies = set(cur.companies)
    specifics = set(cur.specific_companies)
    if not companies:
        compare = _COMPARE_SUBJECTS.search(question) or (
            is_compare_or_format and prior_slots and _COMPARE_SUBJECTS.search(prior_slots[-1].effective_question))
        for ps in reversed(prior_slots):
            companies.update(ps.companies - c_comp)
            if not ps.companies & c_comp:
                specifics.update(ps.specific_companies)
            if companies and not compare:
                break
        if companies:
            inherited.append("대상 기업")

    # 2. Regions: explicit override wins; never leak regions across a fresh company-only switch unless explicitly kept
    regions = set(cur.regions)
    if not regions and not (cur.companies and not is_compare_or_format):
        for ps in reversed(prior_slots):
            cand = set(ps.regions) - c_reg
            if cand:
                regions = cand
                break
            # A complete company question already reset the scope when it was asked.
            # A later follow-up must not resurrect a region from before that reset.
            if ps.companies and ps.metrics and not ps.periods.empty:
                break
        if regions:
            inherited.append("대상 지역")

    # 3. Metrics: MOST RECENT explicit metric wins (fixes F7: A2 영업이익 beats A1 매출액!)
    metrics = list(cur.metrics)
    if not metrics:
        for ps in reversed(prior_slots):
            cand = [m for m in ps.metrics if m not in c_met]
            if cand:
                metrics = cand
                inherited.append("지표")
                break

    periods, soft_periods, grain, explicit_year_changed, explicit_annual = _inherit_periods(
        question, cur, prior_slots, entity_switched, inherited,
    )

    # 6. Accounting basis (연결 vs 별도): most recent non-cancelled basis wins
    basis = cur.basis
    if not basis:
        for ps in reversed(prior_slots):
            if ps.basis and ps.basis not in c_bas:
                basis = ps.basis
                inherited.append("회계 기준")
                break

    # 7. Actual vs forecast: never leak prior-year forecast/outlook onto an explicit different-year actual query!
    avf = cur.actual_vs_forecast
    if not avf and not explicit_year_changed and not explicit_annual:
        for ps in reversed(prior_slots):
            if ps.actual_vs_forecast:
                avf = ps.actual_vs_forecast
                break

    # Build effective_question combining current question + inherited constraints for downstream guards
    extra_parts = []
    if companies and not cur.companies:
        extra_parts.append(" ".join(sorted(companies | specifics)))
    if regions and not cur.regions:
        extra_parts.append(" ".join(sorted(regions)))
    if metrics and not cur.metrics:
        extra_parts.append(" ".join(metrics))
    if basis and not cur.basis:
        extra_parts.append(f"{basis} 기준")
    if periods.years and not cur.periods.years:
        extra_parts.append(" ".join(f"{y}년" for y in sorted(periods.years)))
    eff_q = f"{question} ({', '.join(extra_parts)})" if extra_parts else question

    return ConversationSlots(
        companies=frozenset(companies),
        specific_companies=frozenset(specifics),
        regions=frozenset(regions),
        metrics=tuple(metrics),
        periods=periods,
        soft_periods=soft_periods,
        period_grain=grain,
        basis=basis,
        actual_vs_forecast=avf,
        inherited_fields=tuple(inherited),
        effective_question=eff_q,
    )


_CANON_KO_LABEL: dict[str, str] = {
    "toyota": "토요타", "honda": "혼다", "hyundai_kia": "현대-기아", "hyundai": "현대차", "kia": "기아",
    "tesla": "테슬라", "byd": "BYD", "geely": "지리", "suzuki": "스즈키", "nissan": "닛산",
    "volkswagen": "폭스바겐", "bmw": "BMW", "mercedes": "메르세데스-벤츠", "gm": "GM", "ford": "포드",
    "samsung": "삼성", "lg": "LG", "sk": "SK",
    "japan": "일본", "north_america": "북미", "united_states": "미국", "europe": "유럽", "eu": "EU",
    "china": "중국", "non_china": "비중국", "south_korea": "한국", "asia": "아시아", "germany": "독일",
}


def format_inherited_context(slots: ConversationSlots) -> str:
    """Format a compact, explicit Korean constraint line for the model's follow-up prompt."""
    if not slots.inherited_fields and slots.soft_periods.empty:
        return ""
    parts = []
    if slots.companies:
        parts.append("대상 기업: " + ", ".join(_CANON_KO_LABEL.get(c, c) for c in sorted(slots.company_targets)))
    if slots.regions:
        parts.append("대상 지역: " + ", ".join(_CANON_KO_LABEL.get(r, r) for r in sorted(slots.regions)))
    elif slots.companies:
        parts.append("범위: 전사(지역 부문 수치로 대체 금지)")
    if slots.metrics:
        parts.append("지표(직전 질문 우선): " + ", ".join(slots.metrics))
    period_parts = [
        *sorted(slots.periods.years),
        *sorted(slots.periods.quarters),
        *sorted(slots.periods.halves),
    ]
    if period_parts:
        parts.append("기간: " + " ".join(period_parts))
    if slots.period_grain == "annual":
        parts.append("기간 단위: 연간/회계연도(반기·6개월 수치와 직접 순위 비교 금지)")
    if slots.basis:
        parts.append(f"회계 기준: {slots.basis}")
    soft_tokens = sorted(slots.soft_periods.quarters | slots.soft_periods.halves)
    if soft_tokens:
        parts.append("직전 기업 참고 분기·반기: " + ", ".join(soft_tokens))
    if not parts:
        return ""
    scope_phrase = "연간·전사" if slots.period_grain == "annual" else "기간·전사"
    extra_soft = (
        "\n※ 직전 질문과 다른 기업으로 전환되었습니다. 새 기업 자료에 같은 분기·반기("
        + ", ".join(soft_tokens)
        + ")가 없고 다른 분기·반기 실적만 있다면, 다른 분기를 바로 확정하지 말고 해당 분기가 없음을 밝히며 "
        "확인 가능한 분기 기준으로 안내할지 되묻거나(status='clarify') 기간 차이를 명확히 적어 partial로 안내하세요."
        if soft_tokens
        else ""
    )
    return (
        "[이어받은 질문 해석 기준] " + " | ".join(parts)
        + f"\n※ 직전 질문이 바꾼 지표를 우선 유지하세요. 요청한 {scope_phrase} 자료가 없으면 다른 지표(예: 매출)나 지역 부문 수치로 대체하지 말고 한계를 밝히세요."
        + extra_soft
    )


# ---- Rule 3: Year / Quarter / Half-Year strict mismatch blocking ------------

_RELEASE_REFERENCE = re.compile(
    r"(?<!\d)(?P<year>(?:19|20)\d{2})\s*년\s*(?P<month>0?[1-9]|1[0-2])\s*월(?:\s*\d{1,2}\s*일자?)?"
    r"(?:\s*(?:과|와|및|,)\s*(?:(?P<year2>(?:19|20)\d{2})\s*년\s*)?"
    r"(?P<month2>0?[1-9]|1[0-2])\s*월(?:\s*\d{1,2}\s*일자?)?)?"
    r"(?=\s*(?:발표|발행|발간|공시|보고서|리포트|보도자료|본문|첫\s*(?:문단|단락)|[A-Z][a-z]+ [A-Z]))"
    r"|(?<!\d)(?P<leading>0?[1-9]|1[0-2])월\s*\d{1,2}일자\s*(?P<trailing>(?:19|20)\d{2})년\s*(?=자료|보고서|발표)"
)
_EDITION_TITLE_RE = re.compile(
    r"(?<!\d)(?:19|20)\d{2}\s*년\s*0?(?:[1-9]|1[0-2])\s*월"
    r"(?:\s*(?:과|와|및)\s*0?(?:[1-9]|1[0-2])\s*월)?\s*(?:발표|발간|발행|기준)?\s*(?:보고서|리포트|판|edition)"
    r"|\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+(?:19|20)\d{2}\s+(?:report|outlook|edition|update)\b"
    r"|(?:1H|H1|2H|H2|FY)\s*(?:19|20)\d{2}\s*(?:보고서|리포트|실적\s*발표)",
    re.I,
)
_FILING_DATE_RE = re.compile(
    r"\b(?:issued|published|filed|dated)(?:\s+on)?\s*:?\s*(?:[0-9]{1,2}[\s./-]+)?"
    r"(?:[a-z]{3,9}[ .,\d-]{1,8})?(?:19|20)\d{2}(?:[-./]\d{1,2}){0,2}"
    r"|(?:발행일|공시일|정정일|게시일)\s*[:：]?\s*(?:19|20)\d{2}년?(?:[. /-]*\d{1,2}[월일]?){0,2}",
    re.I,
)
_YEAR_FULL_RE = re.compile(
    r"(?:(?<![\d.])(?:FY\s*)?((?:19|20)\d{2})(?=\s*(?:년|\.\d|Q[1-4]|H[12]|상반기|하반기|\b|$|[^\d%원엔달러대명개건톤]))"
    r"|['’‘](\d{2})(?=\s*(?:년|\.[1-4]Q|Q[1-4]|H[12]|분기|\b|[\s)\-~/])))",
    re.I,
)
_QUARTER_RE = re.compile(r"(?:([1-4])\s*분기|\bQ([1-4])\b|\b([1-4])Q\b)", re.I)
_HALF_RE = re.compile(r"(상반기|\b1H\b|\bH1\b)|(하반기|\b2H\b|\bH2\b)", re.I)
_YOY_HINT_RE = re.compile(r"전년|작년|지난해|증감|증가율|감소율|성장률|변화|비교|대비|추이|cagr|\byoy\b|year[- ]over[- ]year", re.I)
_QOQ_HINT_RE = re.compile(r"전\s*분기|직전\s*분기|\bqoq\b", re.I)


@dataclass(frozen=True)
class PeriodSet:
    years: frozenset[str]
    quarters: frozenset[str]
    halves: frozenset[str]

    @property
    def all_tokens(self) -> set[str]:
        return set(self.years) | set(self.quarters) | set(self.halves)

    @property
    def empty(self) -> bool:
        return not (self.years or self.quarters or self.halves)


def release_dates(text: str) -> list[tuple[int, int]]:
    """Dated publications only. Measurement dates such as '…일 기준' stay binding."""
    dates = []
    for match in _RELEASE_REFERENCE.finditer(calendar_text(text)):
        year = int(match["year"] or match["trailing"])
        dates.append((year, int(match["month"] or match["leading"])))
        if match["month2"]:
            dates.append((int(match["year2"] or year), int(match["month2"])))
    return dates


def strip_edition_dates(text: str) -> str:
    cleaned = _RELEASE_REFERENCE.sub(" ", calendar_text(text))
    return _FILING_DATE_RE.sub(" ", _EDITION_TITLE_RE.sub(" 보고서", cleaned))


def extract_periods(text: str | None, *, strip_editions: bool = False) -> PeriodSet:
    if not text:
        return PeriodSet(frozenset(), frozenset(), frozenset())
    cleaned = strip_edition_dates(str(text)) if strip_editions else str(text)
    years: set[str] = set()
    for m in _YEAR_FULL_RE.finditer(cleaned):
        if m.group(1):
            years.add(m.group(1))
        elif m.group(2):
            yy = int(m.group(2))
            if 0 <= yy <= 39:
                years.add(f"20{yy:02d}")
    # Also handle ranges like 2025.4-2026.3 or '23-'26
    for m in re.finditer(r"['’‘](\d{2})\s*[-~–]\s*['’‘]?(\d{2})", cleaned):
        y1, y2 = int(m.group(1)), int(m.group(2))
        if 0 <= y1 <= 39 and 0 <= y2 <= 39:
            years.add(f"20{y1:02d}")
            years.add(f"20{y2:02d}")
    quarters: set[str] = set()
    for m in _QUARTER_RE.finditer(cleaned):
        q = m.group(1) or m.group(2) or m.group(3)
        quarters.add(f"Q{q}")
    halves: set[str] = set()
    for m in _HALF_RE.finditer(cleaned):
        if m.group(1):
            halves.add("H1")
        if m.group(2):
            halves.add("H2")
    return PeriodSet(frozenset(years), frozenset(quarters), frozenset(halves))


def check_period_mismatch(question: str, obs_period: str | None, *, allow_prior_on_change: bool = True) -> str | None:
    """Strictly detect year / quarter / half-year mismatch between question and observation period."""
    if not obs_period:
        return None
    q_per = extract_periods(question, strip_editions=True)
    o_per = extract_periods(obs_period, strip_editions=False)
    if o_per.empty:
        return None

    # Allow FY2026 <-> 2025.4-2026.3 (fiscal year ending 2026 spans 2025 and 2026)
    allowed_years = set(q_per.years)
    if allow_prior_on_change and q_per.years and _YOY_HINT_RE.search(question):
        for y in list(q_per.years):
            allowed_years.add(str(int(y) - 1))
    # Fiscal year notation (FY2026 or 2026.3) naturally mentions 2025.4-2026.3
    if re.search(r"\bFY\s*(?:19|20)\d{2}\b", question, re.I) and len(o_per.years) == 2:
        if o_per.years & allowed_years:
            allowed_years |= set(o_per.years)

    if q_per.years and o_per.years and not (o_per.years & allowed_years):
        return f"질문 연도({', '.join(sorted(q_per.years))})와 원문 연도({', '.join(sorted(o_per.years))})가 일치하지 않습니다."

    allowed_quarters = set(q_per.quarters)
    if allow_prior_on_change and q_per.quarters and _QOQ_HINT_RE.search(question):
        for q in list(q_per.quarters):
            qn = int(q[1])
            allowed_quarters.add(f"Q{4 if qn == 1 else qn - 1}")
    if q_per.quarters and o_per.quarters and not (o_per.quarters & allowed_quarters):
        return f"질문 분기({', '.join(sorted(q_per.quarters))})와 원문 분기({', '.join(sorted(o_per.quarters))})가 일치하지 않습니다."

    if q_per.halves and o_per.halves and not (o_per.halves & q_per.halves):
        return f"질문 반기({', '.join(sorted(q_per.halves))})와 원문 반기({', '.join(sorted(o_per.halves))})가 일치하지 않습니다."

    return None


# ---- Rule 4: Consolidated vs Separate accounting basis strict blocking ------

_CONSOLIDATED_RE = re.compile(r"연결(?:\s*(?:기준|재무제표|손익|실적|매출|영업이익|순이익))?|\bconsolidated\b", re.I)
_SEPARATE_RE = re.compile(
    r"별도(?:\s*(?:기준|재무제표|손익|실적|매출|영업이익|순이익))?|"
    r"개별\s*(?:기준|재무제표|손익|실적)|"
    r"\b(?:separate|standalone|non[- ]?consolidated)\b",
    re.I,
)


def extract_accounting_basis(text: str | None) -> set[str]:
    """Return subset of {'연결', '별도'} explicitly stated in `text`."""
    if not text:
        return set()
    found = set()
    if _CONSOLIDATED_RE.search(text):
        found.add("연결")
    if _SEPARATE_RE.search(text):
        found.add("별도")
    return found


def single_accounting_basis(text: str | None) -> str:
    """Return '연결' or '별도' when unambiguous, else ''."""
    found = extract_accounting_basis(text)
    return next(iter(found)) if len(found) == 1 else ""


def check_basis_conflict(basis_a: str | set[str], basis_b: str | set[str]) -> str | None:
    """Strictly block mixing or mismatching Consolidated ('연결') and Separate ('별도') bases."""
    a = {basis_a} if isinstance(basis_a, str) and basis_a else (set(basis_a) if isinstance(basis_a, (set, frozenset)) else set())
    b = {basis_b} if isinstance(basis_b, str) and basis_b else (set(basis_b) if isinstance(basis_b, (set, frozenset)) else set())
    a &= {"연결", "별도"}
    b &= {"연결", "별도"}
    if len(a) == 1 and len(b) == 1 and a != b:
        return f"회계 기준이 충돌합니다({next(iter(a))} 기준 vs {next(iter(b))} 기준). 연결·별도 기준은 혼용할 수 없습니다."
    return None
