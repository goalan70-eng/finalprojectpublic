"""Local document facets. Never infer a publisher from a company mentioned in prose."""
import re
import unicodedata

from .domain import companies

RULES_VERSION = "rules-9"
_YEAR = re.compile(r"(?<!\d)(19[9]\d|20[0-2]\d|203[0-5])(?!\d)")
_PUBLISHED = re.compile(
    r"(?i)^(?:발행\s*(?:일자|일|연도|년도|년월|년)?|발간\s*(?:일자|일|연도|년도|년월|년)?|공표일|배포일|"
    r"publication\s*(?:date|year)|(?:published|issued)(?: online| in print)?(?: on| in)?\b|"
    r"date of (?:publication|issue)|release\s*date|released(?: on)?)"
    r"(?=\s|[:：\d]|$)\s*[:：]?\s*")
_DATE = re.compile(
    r"(?i)^(?:(?:\d{1,2}\s*)?(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
    r"jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
    r"\.?\s*(?:\d{1,2}(?:st|nd|rd|th)?(?:[.,]\s*|\s+))?|"
    r"\d{1,2}[-./]\d{1,2}[-./])?(?:19[9]\d|20[0-2]\d|203[0-5])(?!\d)"
    r"(?:\s*[-./년]\s*\d{1,2}(?:\s*[-./월]\s*\d{1,2})?)?\s*[년월일.]?$")
_REFERENCES = re.compile(r"(?im)^\s*(?:references|bibliography|참고\s*문헌)\s*[:：]?\s*$")


def _lines(text):
    return [" ".join(line.split()) for line in unicodedata.normalize("NFKC", text or "").replace("\x00", " ").splitlines()
            if line.strip()]


# Split only at structural separators or the next labelled field. In
# particular a comma can be part of a legal name or a full English date.
_FIELD = re.compile(
    r"(?i)[|;•\t]+|(?<=\s)·(?=\s)|\s+(?=(?:발\s*[행간]\s*(?:일\s*자?|처|기\s*관|사|연\s*도)|"
    r"공표일|배포일|publication\s*(?:date|year)|release\s*date|publisher|"
    r"published by|issued by|isbn|issn|tel|주소|전화|문의)\s*[:：])")


def _fields(text):
    for line in _lines(_REFERENCES.split(unicodedata.normalize("NFKC", text or "").replace("\t", "|"), 1)[0]):
        for field in _FIELD.split(line):
            value = field.strip()
            if value:
                yield re.sub(r"^발\s*([행간])\s*(일\s*자?|처|기\s*관|사|연\s*도)(?=\s|:|\d|$)",
                             lambda m: m[0].replace(" ", ""), value)


def language_of(texts):
    """Korean and English only. Ignore URLs, identifiers and numeric tables."""
    text = re.sub(r"(?i)https?://\S+|www\.\S+|\S+@\S+|\b[A-Z]*\d+[A-Z0-9]*\b", " ", "\n".join(texts or ()))
    korean = len(re.findall("[가-힣]", text))
    latin = len(re.findall("[A-Za-z]", text))
    if korean + latin < 3 or sum(c.isalpha() for c in text) > 2 * (korean + latin):
        return None
    if korean / (korean + latin) >= .20:
        return "ko"
    # Latin abbreviations alone are not a language sample.
    words = re.findall(r"\b[A-Za-z]{2,}\b", text)
    if not korean and (len(words) < 2 or all(w.isupper() and len(w) <= 4 for w in words)):
        return None
    if not korean:
        # A heading or a loanword such as "data" cannot establish English
        # when several independent foreign function words dominate.
        lowered = {w.casefold() for w in words}
        for markers in ("les des dans une pour avec sur du est aux",
                        "los las del una para con por que en sobre",
                        "der die das mit und den des für von auf"):
            if len(lowered.intersection(markers.split())) >= 3 and not lowered.intersection(
                    {"the", "this", "which", "are", "was", "were", "from", "with"}):
                return None
    if not korean and not re.search(r"(?i)\b(?:the|of|and|for|in|is|are|to|with|from|by|on|this|"
                                   r"hello|english|document|report|results|financial|quarterly|annual|earnings|outlook|"
                                   r"published|statistics|abstract|market|research|review|data|"
                                   r"summary|analysis|was|were|has|have|will|we|our|as|at)\b", text):
        # Short sentences may have no article or preposition. Require two
        # separate English word-shape/grammar cues, not just Latin letters.
        cues = {word.lower() for word in words if word.lower() in {
            "each", "every", "these", "those", "some", "many", "more", "most", "again",
            "before", "after", "during", "between", "across", "under", "through", "without"}}
        cues.update(w.lower() for w in words if len(w) >= 5 and w.islower()
                    and w.endswith(("ing", "ed", "ly", "ness", "ment", "ous", "ght", "tion", "s")))
        if (len(cues) < 2 or re.search(r"[À-ÖØ-öø-ÿ]", text)
                or re.search(r"(?i)\b(?:les|des|dans|une|pour|los|las|una|para|und|der|die|das)\b", text)):
            return None
    return "en"


_EN_DATE = re.compile(
    r"(?i)\b(?:[a-z]{3,9}\.?\s+\d{1,2},?\s+|\d{1,2}\s+[a-z]{3,9}\.?\s+)(?:19|20)\d\d\b")
_ISSN = re.compile(r"(?i)\bISSN(?:\s*\([a-z]+\))?\s*:?\s*\d{4}-\d{3}[\dX]")
_VOLUME = re.compile(r"(?i)\bvol(?:ume)?\.?\s*\d+")
_DATELINE = re.compile(r"^([A-Z][A-Z .'-]{1,36}),\s+(.{7,24}?)\s+[–—-]\s+(.+)")


def _front_years(texts):
    """Release instructions, wire datelines and journal imprints are date-bearing fields."""
    if not texts:
        return set()
    cover = _lines(_REFERENCES.split(texts[0][:5000], 1)[0])[:24]
    years = set()
    for n, line in enumerate(cover):
        if mark := re.match(r"^(?:배포|공표|발행|발간)\s*일\s*시\s*[:：]?\s*(\d{4}\s*[.년/-]\s*\d{1,2}\s*[.월/-]\s*\d{1,2})(?!\d)", line):
            if _DATE.fullmatch(mark[1]):
                years.add(mark[1][:4])
        # Release legends on the cover are often reversed or parenthesized.
        if n < 10:
            for date in _EN_DATE.finditer(line):
                if not _DATE.fullmatch(date[0]):
                    continue
                prefix, suffix = line[:date.start()].strip(), line[date.end():].strip()
                if ((not prefix and re.fullmatch(r"(?i)release(?:\s+highlights)?|(?:accredited )?official statistics", suffix))
                        or (re.search(r"(?i)\((?:released|published|issued)(?: on)?\s*$", prefix) and suffix.startswith(")"))):
                    years.add(date[0][-4:])
        if re.search(r"(?i)^(?:embargoed until (?:release )?|for release |released? )at\b", line):
            dates = [m[0] for m in _EN_DATE.finditer(line) if _DATE.fullmatch(m[0])]
            if len(dates) == 1:
                years.add(dates[0][-4:])
        if n+1 < len(cover) and re.search(r"(?i)\brelease date:\s+next release:", line):
            dates = [m[0] for m in _EN_DATE.finditer(cover[n+1]) if _DATE.fullmatch(m[0])]
            if len(dates) == 2:
                years.add(dates[0][-4:])
        if ((m := _DATELINE.match(line)) and _EN_DATE.fullmatch(m[2]) and _DATE.fullmatch(m[2])
                and re.search(r"(?i)\b(?:announced|reported|released|announces|reports)\b", m[3])):
            years.add(m[2][-4:])
    imprint = " ".join(cover[:8])
    if re.search(r"(?i)\bjournal\b", imprint) and re.search(r"(?i)\bpublished\s*\d{1,2}/\d{2}\b", imprint):
        for match in re.finditer(r"\d+\s*\(((?:199|20[0-3])\d)\)\s*\d+[-–]\d+", imprint):
            if _YEAR.fullmatch(match[1]) and re.search(r"(?i)\bpublished\s*\d{1,2}/" + match[1][-2:] + r"\b", imprint):
                years.add(match[1])
    if _ISSN.search(imprint) and _VOLUME.search(imprint):
        # Exclude DOI numbers and identifier digits. A single year must survive.
        for line in cover[:8]:
            if (_VOLUME.search(line) or re.fullmatch(r"(?:19|20)\d\d[.]\s*\d{1,2}", line)):
                line = re.split(r"(?i)https?://|doi:", line)[0]
                years.update(_YEAR.findall(_ISSN.sub("", line)))
    return years


def years_of(label, texts, *, metadata=None):
    """One explicit publication year. Reporting periods and bare dates are not publication dates."""
    lines = [line for text in texts or () for line in _fields(text)]
    years = set()
    for i, line in enumerate(lines):
        if match := _PUBLISHED.match(line):
            date = line[match.end():] or (lines[i+1] if i+1 < len(lines) else "")
        elif re.search(r"\s*(?:발행|발간|공표|배포)$", line):
            date = re.sub(r"\s*(?:발행|발간|공표|배포)$", "", line)
        elif match := re.fullmatch(r"(?i)(?:statistical|press|news)\s+release\s*[:–—-]?\s+(.+)", line):
            date = match[1]
        elif (re.search(r"(?i)\bfor\s*release\s*at(?=\s|\d|$)", line)
              and not _YEAR.search(line) and i+1 < len(lines)):
            date = lines[i+1]
        else:
            continue
        if _DATE.fullmatch(date) and (match := _YEAR.search(date)):
            years.add(match[1])
    years.update(_front_years(texts))
    if metadata:
        issued = {v[:4] for v in metadata.get("issued", ()) if _YEAR.fullmatch(v[:4])}
        # A conversion timestamp cannot veto an explicit publication date.
        if len(issued) > 1 or (issued and years and issued != years):
            return []
        if not years:
            years = _corroborated_years(texts, metadata, issued)
    return list(years) if len(years) == 1 else []


def _corroborated_years(texts, metadata, issued):
    """Require a front-page date or a publication imprint, not an arbitrary year mention."""
    created = metadata.get("created", ())
    expected = issued or {v[:4] for v in created if _YEAR.fullmatch(v[:4])}
    if len(expected) != 1 or not texts:
        return set()
    # A dated serial issue is distinct from a bare reporting period.
    issues = set()
    for text in texts[:2]:
        front = _lines(_REFERENCES.split(text[:3500], 1)[0])[:16]
        for i, line in enumerate(front):
            if len(line) <= 100 and re.search(r"(?i)\bNo\.\s*\d+|제\s*\d+\s*호|\d{4}-\d+호", line):
                if re.search(r"(?i)(?:19|20)\d\d[.년]\s*\d{1,2}", line):
                    issues.update(_YEAR.findall(line))
            if i and _DATE.fullmatch(line) and re.search(r"(?i)공고|발행|배포|issued|published", front[i-1]):
                issues.update(_YEAR.findall(line))
        if any(re.search(r"(?i)\b(?:technical note|fact sheet)\b", line) for line in front[:3]):
            for line in front:
                if _DATE.fullmatch(line) and re.search(r"(?i)[a-z]{3}", line):
                    issues.update(_YEAR.findall(line))
    cover = _lines(_REFERENCES.split(texts[0][:3500], 1)[0])[:24]
    candidates = issues
    for line in cover:
        # PDF columns sometimes join a dated publication field to unrelated
        # prose. A matching metadata year is required for this relaxed path.
        if mark := _PUBLISHED.match(line):
            part = line[mark.end():]
            match = _YEAR.search(part[:36])
            if match and _DATE.fullmatch(part[:match.end()]) and not _YEAR.search(part[match.end():]):
                candidates.add(match[1])
        # Require an issue/volume and a year on the same bibliographic line.
        if (re.search(r"(?i)\bvol(?:ume)?\.?\s*\d+|\b\d+\s*\(\d+\)\s*(?:[,;]|(?:19|20)\d{2})", line)
                and re.search(r"(?i)\b(?:no\.?|issue)\s*\d+|\bpp?\.?\s*\d+|\d+\s*[-–]\s*\d+", line)
                and not re.search(r"(?i)received|revised|accepted|accessed|https?://", line[:18])):
            candidates.update(_YEAR.findall(re.split(r"(?i)https?://|doi:", line)[0]))
    # A dated cover can corroborate an issue date. Never match the year alone.
    kind = document_type(texts)
    for i, line in enumerate(cover[:10]):
        if i and re.search(r"(?i)기간|결산|전망|예측|회의|접수|수정|마감|기준일|forecast|meeting|deadline|"
                           r"period|as of|received|accepted|revised|modified|effective", cover[i-1]):
            continue
        if not _DATE.fullmatch(line) or not (match := _YEAR.search(line)):
            continue
        year = match[1]
        rest = line.replace(year, "", 1)
        numbers = re.findall(r"\d+", rest)
        month = re.search(r"(?i)[a-z]{3}", rest)
        if month:
            months = "jan feb mar apr may jun jul aug sep oct nov dec".split()
            numbers.insert(0, str(months.index(month[0].lower()) + 1))
        # For a dated title page require a matching creation month and
        # a separate publication heading. Never promote a fiscal year alone.
        if (not issued and i < 5 and kind in {"ir", "policy", "industry"}
                and len(numbers) in (1, 2) and (month or line.startswith(year))
                and any(re.search(_HEADINGS[kind], v, re.I) for v in cover[:5])
                and not re.search(r"(?i)forecast|period ending|기준일|회계연도|예측기간", " ".join(cover[:5]))
                and any(v[:7] == f"{year}-{int(numbers[0]):02d}" for v in created)
                and (len(numbers) == 1 or 1 <= int(numbers[1]) <= 31)):
            candidates.add(year)
        if len(numbers) != 2:
            continue
        stamp = f"{year}-{int(numbers[0]):02d}-{int(numbers[1]):02d}"
        if (stamp in metadata.get("issued", ()) or
                (not issued and stamp in created and kind in {"annual", "ir", "industry", "policy", "statistics"})):
            candidates.add(year)
    return candidates if candidates == expected else set()


# These patterns identify the purpose of the document in its opening headings.
# No filename-only classification and no catch-all assignment on weak evidence.
_HEADINGS = {
    "ir": r"실적\s*(?:발표|설명회|보고)|(?:경영|영업|분기)\s*실적|경영설명회|(?:분기|반기)(?:연결)?재무제표|"
          r"\b(?:earnings (?:call|conference|presentation|release|results)|quarterly earnings|"
          r"investor presentation|financial results|interim (?:consolidated )?financial statements|quarterly results|(?:first|second|third|fourth) quarter (?:\d{4} )?results|consolidated statements of financial position)\b",
    "annual": r"사업보고서|연차보고서|지속가능(?:경영|성)?보고서|감사보고서|"
              r"\b(?:annual report|sustainability report|form 10-k|annual financial statements)\b",
    "industry": r"(?:산업|시장|업종)\s*(?:동향|분석|전망|보고서)|"
                r"\b(?:market|industry|sector|economic|energy)\s+(?:analysis|overview|outlook|report|trends|forecast)\b",
    "policy": r"보도자료|정책(?:방향|브리프|보고서)|시행령|시행규칙|백서|"
              r"\b(?:press release|policy (?:brief|paper|report)|white paper|executive order|proposed rule|inquiry report|guidance note|consultation document)\b",
    "statistics": r"통계(?:연보|월보|공표|자료|속보)|\b(?:statistical (?:release|bulletin|yearbook|tables)|"
                  r"official statistics|statistics bulletin)\b",
    "other": r"^(?:회의록|견적서|청구서|사용자매뉴얼|meeting minutes|invoice|user manual|application form|contact information form)(?:$|[: #])",
}


def _heading_types(lead):
    found = {kind for kind, pattern in _HEADINGS.items() if re.search(pattern, lead, re.I | re.M)}
    if re.search(r"(?im)^(?:.{0,45}\s+)?(?:user(?:['’]s)?|owner['’]s|buying|customer|installation|product) "
                 r"(?:guide|manual)\b|^(?:.{0,40})?(?:사용설명서|이용안내서|구매가이드|회의록)$|"
                 r"^price list\b|^.{0,55}\bprice sheets?\b|^.{0,48}\b(?:trail|hiking) map\b", lead):
        found.add("other")
    if re.search(r"(?im)^(?:.{0,30})?(?:기업분석보고서|기업분석리포트)$|"
                 r"^(?:.{0,40} )?(?:equity research report|industry research)$", lead):
        found.add("industry")
    return found


def metadata_types(value):
    """Reduce untrusted PDF titles and type descriptors to taxonomy identifiers."""
    title = re.sub(r"(?<=[가-힣]) +(?=[가-힣])", "", unicodedata.normalize("NFKC", value))
    found = _heading_types(title)
    if re.search(r"(?i)\b(?:journal article|conference paper|research article|preprint)\b|학술논문", title):
        found.add("paper")
    if re.search(r"(?i)\b(?:infrastructure|investment|sales) trends\b", title):
        found.add("industry")
    if re.search(r"(?i)카탈로그|\b(?:catalogue|catalog)\b", title):
        found.add("other")
    return found


# These cues are too weak to classify a document on their own.
_TYPE_SUPPORT = {
    "ir": (r"분기|\b(?:Q[1-4]|[1-4]Q|quarter)\b", r"영업이익|매출액|\b(?:revenue|operating profit|EBITDA)\b"),
    "annual": (r"회계연도|20\d\d년|fiscal year", r"재무상태표|배출량|ESG|balance sheets?|financial statements"),
    "industry": (r"시장규모|시장점유율|market share|infrastructure|investment|sales", r"전망|수요|forecast|trends|demand"),
    "policy": (r"정부|담당부서|부처|\b(?:government|ministry|department)\b", r"배포|정책|시행|recommendations?|regulations?"),
    "statistics": (r"표\s*\d|\btable\s*\d", r"단위[:：]|\bunits?\s*[:：]|percent change"),
    "paper": (r"\bdoi(?:\.org/|:\s*)10\.", r"접수일|투고일|\b(?:received|accepted|keywords?)\b"),
    "other": (r"제품|상품|사용방법|\b(?:product|operating|installation)\b", r"보증|주의사항|제품구성|instructions|troubleshooting"),
}


def document_type(texts, *, metadata=None):
    lines = _lines("\n".join(_REFERENCES.split(t[:5000], 1)[0] for t in texts[:3]))
    lines = [line for line in lines[:24] if len(line) <= 130 and not line.endswith((".", "?", "!"))
             and not re.search(r"\.{4}|…{2}", line)]
    lines = [re.sub(r"(?<=[가-힣]) +(?=[가-힣])", "", line) for line in lines]
    lines = [v for v in lines if not re.match(
        r"(?i)^(?:(?:see|read|consult|refer to|according to|excerpt from|source|as described in)\b|참고자료|출처[:：])", v)]
    # Keep original headings for anchored matches and allow short wrapped headings.
    lead = "\n".join(lines + [a + " " + b for a, b in zip(lines, lines[1:])
                                if len(a) <= 65 and len(b) <= 65 and not a.endswith((".", "!", "?"))])
    body = "\n".join(_REFERENCES.split(t[:5000], 1)[0] for t in texts[:3])
    imprint = "\n".join(body.splitlines()[:8])
    if (_ISSN.search(imprint) and _VOLUME.search(imprint)
            and re.search(r"(?i)\bdoi(?:\.org/|:\s*)10\.|\bjournal\b|학회지|협회지", imprint)):
        return "paper"
    if (re.search(r"(?im)^(?:embargoed until |for )?release at\b", imprint)
            and re.search(r"(?i)\b(?:estimates?|statistics|statistical)\b", body[:1800])
            and re.search(r"(?i)\b(?:percent|monthly|quarterly)\b", body[:1800])):
        return "statistics"
    if (not re.search(r"정책브리프|정책보고서", lead)
            and re.search(r"(?im)^\s*(?:abstract\b|초\s*록|요\s*약\s*$)", body)
            and re.search(r"(?i)\b(?:key\s*words?|index terms|doi|arxiv|introduction|methods)\b|주제어|핵심어|서\s*론", body)):
        return "paper"
    if re.search(r"(?im)^(?:[\w.-]+ ){0,3}working paper (?:no\.?|series|#|\d)", lead):
        return "paper"
    matches = _heading_types(lead)
    if (re.search(r"(?im)^.{0,70}\bsurvey\b", imprint)
            and re.search(r"(?im)^released at\b", imprint)
            and re.search(r"\d(?:[.,]\d+)?\s*%", body[:2000])):
        matches.add("statistics")
    if re.search(r"(?im)^report to (?:congressional|parliamentary)\b", imprint):
        matches.add("policy")
    if (re.search(r"(?im)^\s*investor relations\s*$", imprint)
            and re.search(r"(?i)\bQ[1-4]\b|분기|earnings", body[:900])):
        matches.add("ir")
    if (re.search(r"(?i)^(?:[A-Z]{2,10} )?technical note\b", lead)
            and re.search(r"(?i)\bdepartment of\b|\bministry of\b", body[:2800])):
        matches.add("policy")
    if re.search(r"(?m)^[◉○]?[가-힣]{2,22}공고제\d{4}-\d+호", lead):
        matches.add("policy")
    if re.search(r"(?im)(?:^|\b)study report$|^연구보고서$", lead) and re.search(
            r"(?i)\b(?:commission|ministry|government|department)\b|정부|위원회", lead):
        matches.add("policy")
    # A filing can contain a market overview. It must be the leading
    # document title, and conflicting publication formats still abstain.
    if "industry" in matches and len(matches) == 2:
        primary, = matches - {"industry"}
        if primary in {"annual", "ir", "policy", "statistics"}:
            for line in lines[:4]:
                if re.search(_HEADINGS["industry"], line, re.I):
                    break
                if re.search(_HEADINGS[primary], line, re.I):
                    return primary
    if matches:
        return next(iter(matches)) if len(matches) == 1 else None
    hints = (metadata or {}).get("types", ())
    if len(hints) == 1 and hints[0] in _TYPE_SUPPORT:
        opening = re.sub(r"(?<=[가-힣]) +(?=[가-힣])", "", body[:1800])
        if all(re.search(cue, opening, re.I) for cue in _TYPE_SUPPORT[hints[0]]):
            return hints[0]
    return None


_PUBLISHER = re.compile(r"(?i)^(?:발행처|발행\s*기관|발간처|발간\s*기관|발행사|"
                        r"published by|issued by|publisher)(?:\s*:\s*|\s+|$)(.*)$")
_ORG = re.compile(r"(?i)(?:연구원|연구소|공사|은행|협회|재단|위원회|진흥원|통계청|부처|주식회사|"
                  r"\b(?:institute|agency|bank|association|commission|committee|laboratory|administration|"
                  r"university|corporation|inc|ltd|corp|plc)\.?)$")


def issuers_of(version, label, first_text, table=None, *, colophon="", second_text="", metadata=None):
    entries = (table if table is not None else companies._default_table()).get("companies", [])
    verified = [e["name"] for e in entries if version in e.get("publisher_of", ())]
    if verified:
        return list(dict.fromkeys(verified))[:2]
    cover = _lines(first_text)[:30]
    second = _lines(second_text)[:20]
    explicit = []
    for text in dict.fromkeys((first_text, second_text, colophon)):
        fields = list(_fields(text))
        for i, field in enumerate(fields):
            if i >= 40 and i < len(fields) - 30:
                continue
            if m := _PUBLISHER.match(field):
                value = m[1] or (fields[i+1] if i+1 < len(fields) else "")
                if value and not _PUBLISHED.match(value) and not _PUBLISHER.match(value):
                    explicit.append(value)
    names = {alias.casefold(): e["name"] for e in entries for alias in companies._entry_names(e)}

    def clean(value):
        value = re.split(r"\s*[|;•]\s*|\s+https?://", value, 1)[0].strip(" ,")
        if re.fullmatch(r"(?i)unknown|none|not available|미상|없음|불명", value):
            return None
        if re.match(r"(?i)^(?:prepared by|subject|source|sponsored by|작성자|연구책임자|자료 제공|분석 대상)(?:\s|:|：)", value):
            return None
        if re.search(r"(?:책임|선임|수석|전문|위촉|주임)연구원$", value):
            return None
        if re.search(r"(?i)\b(?:is|are|was|were|has|have|will|would|should|which|that|using)\b|"
                     r"합니다|하였다|입니다|됩니다|\b(?:data|report)\.$", value):
            return None
        if (2 <= len(value) <= 64 and any(c.isalpha() for c in value)
                and not re.search(r"[@<>:/\\]|[\x00-\x1f]|\b(?:https?|www)\b", value, re.I)):
            return names.get(value.casefold(), value)

    if explicit:
        def parent(value):
            # Keep the department unless the municipality is also on the cover.
            m = re.fullmatch(r"([가-힣]{1,10}[시군구])청\s*[가-힣]{2,16}(?:과|팀|담당관)", value)
            return m[1] if m and m[1] in cover[:6] else value
        return list(dict.fromkeys(parent(v) for s in explicit if (v := clean(s))))[:2]
    # In comparative research a prominent company is often the subject.
    analysis = any(re.search(r"(?i)경쟁사\s*(?:분석|비교)|기업\s*분석|분석\s*대상|"
                     r"\b(?:competitor|competitive|equity|company)\s+(?:analysis|research|comparison)\b",
                     line) for line in [label or "", *cover[:5]])
    kind = document_type([first_text, second_text])
    credits = set()
    for lines in (cover, second, _lines(colophon)[-10:]):
        for i, line in enumerate(lines[:-1]):
            if re.fullmatch(r"(?i)(?:prepared by|sponsored by|source|작성자|자료 제공|연구책임자)\s*[:：]?", line):
                credits.add(lines[i+1].casefold())
    if metadata:
        from .pdf_publication import fingerprint
        # Only expose a spelling already visible on the cover or imprint.
        # A personal author, tool name, subject company or affiliation is not a publisher.
        publishers = metadata.get("publisher", ())
        authors = metadata.get("author", ())
        matches = []
        for line in cover[:8] + second[:4] + _lines(colophon)[-8:]:
            candidate = re.sub(r"(?i)^(?:©|copyright\s*©?)\s*(?:\d{4}\s*)?", "", line)
            candidate = re.split(r"(?i)\s*[|•]|[.,]?\s+all rights reserved", candidate)[0].strip()
            if not (name := clean(candidate)):
                continue
            token = fingerprint(candidate)
            if token in publishers or (not publishers and not analysis and kind != "paper"
                    and candidate.casefold() not in credits and token in authors
                    and re.search(r"(?i)(?:재단|연구소|공단|공사|재단법인|출판사|센터|청|협회|위원회|"
                                  r"\b(?:press|council|bureau|foundation|department|office|authority|"
                                  r"laboratories|services|inc|ltd|corp|corporation|institute|agency))\.?$", candidate)):
                matches.append(name)
        if matches:
            return list(dict.fromkeys(matches))[:2]
    if _ISSN.search(first_text[:700]) and _VOLUME.search(first_text[:700]):
        return []
    if kind == "paper":
        return []  # An author's affiliation is not the publisher.
    # Identify the party actually issuing the release, not a quoted source.
    for line in cover[:20]:
        if m := re.match(r"^[◉○]?([가-힣]{3,20}(?:원|청|처|부|회))\s*공고\s*제\s*\d{4}-\d+호", line):
            return [m[1]]
        if m := _DATELINE.match(line):
            party = re.match(r"(.{2,60}?) (?:today )?(?:announced|reported|released)\b", m[3])
            if (party and _DATE.fullmatch(m[2])
                    and re.search(r"(?i)\b(?:company|group|inc|corp|plc|organization|ltd|association|agency|bank|corporation)\.?$", party[1])
                    and (name := clean(party[1]))):
                return [name]
        if kind == "statistics":
            if m := re.search(r"(?i)\b(?:estimates|statistics|data) released (?:today )?by (?:the )?((?:U\.S\. )?(?:Bureau|Office|Department|Institute) of [a-z ]{3,45})\.(?: |$)", line):
                if name := clean(m[1]):
                    return [name]
    if analysis:
        return []
    if kind == "ir":
        parties = set()
        for line in cover + second:
            for m in re.finditer(r"\(주\)\s*([가-힣A-Za-z0-9]{2,24})\s*\(이하\s*[”‘’“'\"]?회사[”‘’“'\"]?\)", line):
                parties.add(m[1])
        if len(parties) == 1:
            return list(parties)
    if kind == "policy":
        for line in _lines(colophon)[-10:]:
            if m := re.fullmatch(r"\d{4}년 \d{1,2}월 ([가-힣]{3,20}(?:진흥원|연구원|개발원|공단|위원회))(?: [가-힣]{2,15}(?:단|실|팀|과|국)){1,3}", line):
                return [m[1]]
    if cover:
        # Running footers with a page number and the cover title.
        title = " ".join(cover[:8]).casefold()
        for line in _lines(first_text)[-4:] + _lines(second_text)[-4:]:
            foot = re.fullmatch(r"([^|]{3,64})\s*\|\s*(.{6,100}?)\s+\d{1,5}", line)
            if foot and _ORG.search(foot[1].strip()) and (name := clean(foot[1].strip())):
                words = foot[2].casefold().split()
                if len(words) >= 2 and " ".join(words[:3]) in title.split("|")[0]:
                    return [name]
        # An agency next to the final folio must also have a matching
        # acronym in the printed web address.
        last = _lines(colophon)
        footer = re.fullmatch(r"Page \d+ ((?:[A-Z][a-z]+ ){2,6}(?:Service|Agency|Office|Bureau))", last[-1]) if last else None
        if footer:
            initials = "".join(w[0] for w in footer[1].split())
            if re.search(r"(?i)\b" + initials + r"\.(?:gov|org|com)\b", first_text + "\n" + colophon):
                return [footer[1]]
        if (re.fullmatch(r"(?:직제|조직|인사|복무|정관)\s*(?:규칙|규정|세칙)", cover[0])
                and len(cover) > 1 and re.fullmatch(r"[가-힣]{3,18}(?:개발원|진흥원|연구원|재단|공사|공단)", cover[1])):
            return [cover[1]]
        if kind in {"annual", "ir"} or any(re.search(r"(?i)\bearnings\b", line) for line in cover[:4]):
            for line in cover[:8] + last[-5:]:
                owner = re.fullmatch(r"(?i)(?:copyright\s*)?©\s*(?:\d{4}\s+)?(.{2,64}?)\.?\s+all rights reserved\.?", line)
                if owner and owner[1] in cover[:4] and (name := clean(owner[1])):
                    return [name]
    # Government imprints can pair an agency with a publication registry
    # number or a parent department, even without a publisher label.
    if cover:
        agency = re.fullmatch(r"((?:국립|시립|도립)[가-힣]{2,16}(?:원|관|소|청))\s+\d{4}[-.]\d{2}[-.]\d{2}", cover[0])
        if agency and any(re.fullmatch(r"\d{2}-\d{7}-\d{6}-\d{2}", v) for v in cover[1:4]):
            return [agency[1]]
        if (re.fullmatch(r"(?:[A-Z][a-z]+ ){1,5}(?:Service|Bureau|Office|Agency)", cover[0])
                and any(re.match(r"(?:U\.S\.|United States) Department of ", v) for v in cover[1:4])):
            return [cover[0]]
    # A guide's imprint is weaker than a named publisher. Require one
    # corporate rights holder and a matching date, never a copyright year tag.
    if (metadata and not metadata.get("publisher") and colophon
            and any(re.search(r"(?i)\b(?:guide|manual)\b|사용설명서|안내서", v) for v in cover[:5])):
        dates = metadata.get("issued") or metadata.get("created", ())
        holders = set()
        for line in _lines(colophon)[-12:]:
            mark = re.fullmatch(r"(?i)(?:\d+\s+)?(?:copyright\s*)?©\s*(\d{4})\s+(.+)", line)
            if (mark and {v[:4] for v in dates} == {mark[1]}
                    and re.search(r"(?i)\b(?:inc|corp|ltd|corporation|service|agency|bureau)\.?$|주식회사$", mark[2])
                    and (name := clean(mark[2]))):
                holders.add(name)
        if len(holders) == 1:
            return list(holders)
    lines = cover[:8] + second[:6]
    # The entity consolidated in financial statements is distinct from its auditor.
    if kind in ("annual", "ir"):
        for line in lines:
            parent = re.split(r"(?i)\s+and (?:its |the )?subsidiaries\b|(?:와|과)\s*그\s*종속기업", line)[0]
            if parent != line and _ORG.search(parent) and (name := clean(parent)):
                return [names.get(name.removesuffix("주식회사").casefold(), name)]
    # A named organization may precede the document genre on a masthead.
    # Do not treat an industry report's subject as its author.
    if kind in {"annual", "ir", "statistics", "policy"}:
        for i, line in enumerate(cover[:6]):
            genre = re.search(_HEADINGS[kind], line, re.I)
            if not genre:
                continue
            prefix = re.sub(r"(?:\d{4}년?\s*)?(?:[1-4]분기\s*)?$", "", line[:genre.start()]).strip(" :-")
            prefix = re.sub(r"^\d{4}년?\s*(?:[1-4]분기\s*)?", "", prefix)
            if not prefix and i and kind in {"ir", "annual"} and genre.start() == 0:
                above = cover[i-1]
                if re.fullmatch(r"[가-힣]{3,12}", above) and not re.search(r"보고서|자료|목차|분기|개요|목록|현황", above):
                    prefix = above
            if not prefix or re.search(r"\d|[():]|분석|비교|대상|전망", prefix):
                continue
            if re.search(r"(?i)^(?:consolidated|interim|quarterly|annual|financial|분기별|연결|별도|당사|당분기)$", prefix):
                continue
            if (_ORG.search(prefix) or (prefix.isupper() and 2 <= len(prefix.split()) <= 5)
                    or (kind in {"ir", "annual"} and re.fullmatch("[가-힣]{3,12}", prefix))):
                if name := clean(prefix):
                    return [name]
    # Only standalone mastheads and corporate filings justify a weaker inference.
    for line in cover[:6] + second[:3]:
        masthead = line.split("|", 1)[0].strip().lstrip("• ").strip()
        if masthead.casefold() in credits:
            continue
        if masthead.endswith("주식회사") and masthead[:-4].casefold() in names:
            masthead = masthead[:-4]
        words = masthead.split()
        looks_like_name = all(w[0].isupper() or w in {"of", "the", "for", "and", "&"}
                              or not w.isascii() for w in words)
        if masthead.casefold() in names or (_ORG.search(masthead) and looks_like_name and len(words) <= 8):
            if (name := clean(masthead)):
                return [name]
    title = (label or "").replace("_", " ")
    if re.search(r"(?i)실적|사업보고서|연차보고서|재무제표|\b(?:earnings|annual report|financial statements)\b", title):
        if not re.search(r"(?i)분석|비교|전망|\b(?:analysis|comparison|forecast)\b", title):
            hits = {e["name"] for e in entries if any(companies.names_in(companies._pattern(n), title)
                                                     for n in companies._entry_names(e))}
            if len(hits) == 1:
                return list(hits)
    return []
