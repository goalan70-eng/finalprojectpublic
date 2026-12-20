"""Resolve explicit edition and section hints inside the guest's authorized shelf."""
from datetime import date
import re


_STAMP = re.compile(r"(?<!\d)((?:19|20)\d{2})[-_./ ]?(\d{2})[-_./ ]?(\d{2})(?!\d)")
_YEAR = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")
_DAY = re.compile(r"(?<!\d)(\d{1,2})\s*월\s*(\d{1,2})\s*일")
_MONTHS = "January February March April May June July August September October November December".split()
_MONTH_TOKENS = {label.casefold(): f"{n}월" for n, month in enumerate(_MONTHS, 1)
                 for label in (month, month[:3])}
_EN_DATE = re.compile(r"\b(" + "|".join(_MONTHS) + r")\s+(\d{1,2}),?\s+((?:19|20)\d{2})\b", re.I)
_ISSUE_MONTH = re.compile(
    r"(?<!\d)(?:((?:19|20)\d{2})\s*년\s*)?(0?[1-9]|1[0-2])\s*월"
    r"(?=\s*(?:[판호](?=$|[\s.,?!의에은는과와만을를])|발행|발간|공시|보고서|리포트)"
    r"|(?:\s+[가-힣A-Za-z]+){1,2}\s+보고서)")
_ISSUE_LABEL = re.compile(
    r"(?<!\d)((?:19|20)\d{2})(?:[-_./ ]|\s*년\s*)(0?[1-9]|1[0-2])(?:월|(?=$|[ ._/-]))")
_TABLE = re.compile(r"(?<!\w)(?:표|table)\s*(\d{1,3})(?!\d|[.-]\d)", re.I)
_TABLE_HEADER = re.compile(r"^[ \t]*(?:표|table)\s*(\d{1,3})(?!\d|[.-]\d)", re.I | re.M)
_OPENING = re.compile(r"첫\s*(?:문단|단락|페이지|쪽)|서두|opening paragraph|first paragraph", re.I)
_SUMMARY = re.compile(r"요약\s*표|(?<![a-z])summary(?![a-z])", re.I)
_SUMMARY_HEADER = re.compile(r"(?:^|[:：])\s*(?:summary|요약표?)\s*$", re.I | re.M)
_LAYOUT = re.compile(r"그래프|차트|도표|범례|그림|\b(?:chart|graph|figure|legend)\b", re.I)
_TABLE_REQUEST = re.compile(r"요약\s*표|(?<![가-힣])표(?:\s|에|의|를|와|$)|\btables?\b", re.I)
_FOLLOW = re.compile(r"^(?:그럼|그러면|그\s*중|같은|그때|거기|전년|전월|직전|몇\s*(?:달|개월))|만\s*보면\s*\??$")


_BACKREF = re.compile(
    r"^(?:그|해당|같은|앞서|방금|위)\s*(?:인용한\s*|언급한\s*)?"
    r"(?:발표|보고서|공시|자료|문서|문장|문단|구절|본문|표|쪽|페이지)"
    r"|^(?:that|the same|the previous)\s+(?:report|release|page|sentence|paragraph|table)\b", re.I)
_SHORT_TARGET = re.compile(
    r"(?:(?:그럼|그러면|그렇다면)[,\s]*)?([\w·-]+)(?:은|는|도)요?[?.! ]*"
    r"|(?:what|how)\s+about\s+([\w -]+)\??", re.I)
_SAME_CONTEXT = re.compile(
    r"^(?:그|같은|해당)\s*(?:기간|시점|기준|대상|조건|방식|범위|중)|^이\s*중|"
    r"^(?:in|for|using)\s+(?:that|the same)\b", re.I)
_NEW_LOCATION = re.compile(
    r"\d+\s*(?:쪽|페이지)|\b(?:page|figure|fig\.?|chart|p\.)\s*\d+|(?:그림|차트|도표)\s*\d+|"
    r"다른\s*(?:문서|자료|보고서|주제)|(?:제외|말고|빼고)", re.I)
_BODY = re.compile(r"본문|원문\s*문장|해당\s*문장|(?:그|같은)\s*(?:문장|구절)|\b(?:body text|prose)\b", re.I)
_COLUMN_START = re.compile(r"^\s*(?:구\s*분|항목|item|category)\b", re.I)


def title_terms(text):
    """Compare whole title words. Bare numbers can be days, identifiers or editions."""
    return {_MONTH_TOKENS.get(word, word) for word in re.findall(r"[가-힣a-z0-9]{2,}", text.casefold())}


def _date(year, month, day):
    try:
        return date(int(year), int(month), int(day))
    except ValueError:
        return None


def issue_preference(question, labels):
    """A single dated issue can outrank its siblings. Never bind a period of performance."""
    months = _ISSUE_MONTH.findall(question)
    if len(months) != 1 or not months[0][0]:
        return frozenset(), frozenset()
    if re.search(r"월(?:판|호)?\s*(?:과|와|및|,)\s*(?:\d+년\s*)?\d+\s*월"
                 r"|(?:이전|다른|다음|지난|전월|전년|직전|최신)\s*(?:발행본|판|호|보고서)", question):
        return frozenset(), frozenset()
    wanted = tuple(map(int, months[0]))
    series = {}
    for doc, title in labels.items():
        stamps = list(_STAMP.finditer(title))
        matches = stamps or list(_ISSUE_LABEL.finditer(title))
        if len(matches) != 1 or (stamps and not _date(*stamps[0].groups())):
            continue
        match = matches[0]
        name = (title[:match.start()] + title[match.end():]).strip(" _-.").casefold()
        if name:
            series[doc] = name, (int(match[1]), int(match[2]))
    preferred = frozenset(doc for doc, (_, stamp) in series.items() if stamp == wanted)
    if len(preferred) != 1:
        # A shared issue month within one series is a choice, not a tie-breaker.
        related = {series[doc][0] for doc in preferred}
        return (preferred if len(related) == 1 else frozenset()), frozenset()
    name = series[next(iter(preferred))][0]
    others = frozenset(doc for doc, (other, stamp) in series.items() if other == name and stamp != wanted)
    return preferred, others


def prefer_issue(scores, question, labels):
    """Use the same date signal as day-level locators, once per candidate."""
    preferred, siblings = issue_preference(question, labels)
    if len(preferred) == 1 and not _editions(question, labels):
        for key in scores:
            if key[0] in preferred:
                scores[key] += 0.012
    return preferred, siblings


_ABSTRACT = re.compile(r"(?<![가-힣])(?:국문\s*|영문\s*)?초록(?=$|[\s의을은만에])|(?<![a-z])abstract(?![a-z])", re.I)
_ABSTRACT_HEADING = re.compile(r"^[ \t]*(?:(?:국문|영문)\s*초록|초록|abstract)[ \t:：]*$", re.I | re.M)


def requested_abstract(question, shelf, ids):
    """Only one explicit heading in a single selected report is a reliable section locator."""
    if (len(ids) != 1 or not _ABSTRACT.search(question) or _NEW_LOCATION.search(question)
            or re.search(r"대신|본문|비교|영문\s*초록|국문\s*초록", question)):
        return None
    doc, = ids
    pages = [n for n, row in shelf.pages[doc].items() if _ABSTRACT_HEADING.search(row.text)]
    return (doc, pages[0]) if len(pages) == 1 else None


def _changed_totals(plan, quotes, earlier):
    """Only compare locations. The reader decides whether the populations are comparable."""
    from .reading_tables import total_row

    if (not earlier or not quotes or not plan.luna_assist or not earlier[-1].summary
            or not earlier[-1].documents.issubset(plan.selected)
            or not (_FOLLOW.search(plan.question) or _SAME_CONTEXT.search(plan.question))
            or _NEW_LOCATION.search(plan.question)):
        return False
    previous = earlier[-1].cited_pages
    for q in quotes:
        if not total_row(q.get("text", "")):
            return False
        pages = {n for doc, n, version in previous if (doc, version) == (q.get("document_id"), q.get("version"))}
        if not pages or (q.get("locator") or {}).get("number") in pages:
            return False
    return True


def review_hint(plan, reading, earlier=()):
    """Describe observable source gaps, without rejecting an answer or asking the model again."""
    if (reading.get("status") not in ("answer", "partial", "hold") or reading.get("clarification")):
        return None
    if len(plan.preferred_issues) > 1 and not plan.requested_reports:
        return "choose_issue"
    quotes = [q for q in (reading.get("quotes") or []) if q.get("match") in ("exact", "spacing")]
    section = getattr(plan, "requested_section", None)
    if section and not any((q.get("document_id"), (q.get("locator") or {}).get("number")) == section for q in quotes):
        return "requested_section"
    viewed = reading.get("looked_sources") or []
    visual = _LAYOUT.search(plan.question)
    references = quotes + (viewed if visual else [])
    if visual:
        from .graph_reading import requested_pdf_page
        page = requested_pdf_page(plan.question)
        if page and not any((q.get("locator") or {}).get("number") == page for q in references):
            return "requested_page"
    if any(q.get("document_id") in plan.preview_siblings for q in references):
        return "edition"
    if visual and viewed and quotes and not {q.get("ref") for q in quotes}.intersection(
            page.get("ref") for page in viewed):
        return "image_page"
    if not visual and not reading.get("checks") and _changed_totals(plan, quotes, earlier):
        return "aggregate_scope"
    return None


def _chart_lines(row):
    """Short recurring captions can locate a chart even when its page number changed."""
    from .reading_pages import loose_numbers
    if not (loose_numbers(row.text) >= 6 or (row.native or {}).get("pdf_labelled_bars")):
        return set()
    return {line.strip().casefold() for line in row.text.splitlines()
            if 12 <= len(line) <= 100 and len(re.findall(r"[a-zA-Z가-힣]{2,}", line)) >= 4
            and not re.search(r"\d|\.{3}|https?://", line)}


def requests_layout(question):
    return bool(_LAYOUT.search(question) or _TABLE_REQUEST.search(question) or _TABLE.search(question))


def _table_rows(text):
    """Look for repeated short, labelled rows. Never turn this signal into a cell value."""
    run = 0
    for line in text.splitlines():
        if not line.strip():
            continue
        if (len(line) <= 100 and re.search(r"[a-zA-Z가-힣]", line)
                and len(re.findall(r"(?<![\w/])[-(]?\d[\d,.]*%?\)?(?=\s|$)", line)) >= 2):
            run += 1
            if run >= 3:
                return True
        else:
            run = 0
    return False


def layout_pages(scores, shelf, documents, siblings, question):
    """Boost matching layouts within a known report. A sibling is only a search hint."""
    if len(documents) != 1:
        return set()
    doc, = documents
    matches = set()
    if _LAYOUT.search(question) and siblings:
        captions = set()
        for other, number in sorted(scores, key=scores.get, reverse=True)[:6]:
            if other in siblings:
                captions.update(_chart_lines(shelf.pages[other][number]))
        if captions:
            for number, row in shelf.pages[doc].items():
                if captions & _chart_lines(row):
                    matches.add((doc, number))
            if len(matches) != 1:
                matches.clear()
    if _TABLE_REQUEST.search(question) and not _TABLE.search(question):
        summary = bool(_SUMMARY.search(question))
        grids = {(doc, n) for n, row in shelf.pages[doc].items()
                 if (not summary or any(_SUMMARY.search(line) for line in row.text[:600].splitlines()
                                        if len(line) <= 96)) and _table_rows(row.text[:3600])}
        if len(grids) == 1:
            matches.update(grids)
        else:
            # Preserve retrieval order among multiple plausible tables.
            for key in grids & scores.keys():
                scores[key] += 0.012
    for key in matches:
        scores[key] = scores.get(key, 0) + 0.04
    return matches


def prioritize_charts(question, rows, editions):
    """An axis or native chart outranks incidental number pairs on references pages."""
    if not _LAYOUT.search(question):
        return rows
    from .reading_pages import loose_numbers

    def chart(row):
        native = row.native or {}
        likely = bool(native.get("pdf_labelled_bars") or native.get("office_chart_sources")
                      or loose_numbers(row.text) >= 6)
        return row.document_id in editions, likely
    return sorted(rows, key=chart, reverse=True)


def _editions(question, labels):
    """Match dates in labels, never dates found in the body of an unrelated report."""
    wanted = {_date(*m.groups()) for m in _STAMP.finditer(question)}
    for m in _EN_DATE.finditer(question):
        wanted.add(_date(m[3], _MONTHS.index(m[1].title()) + 1, m[2]))
    days = list(_DAY.finditer(question))
    months = re.search(r"(?:(\d{1,2})월(?:과|와|,)\s*)?(\d{1,2})월\s*(?:발간|발행|공시|발표|호|첫\s*문단)", question)
    if not (wanted or days or months):
        return set()
    dates = {doc: stamp for doc, label in labels.items()
             if (match := _STAMP.search(label)) and (stamp := _date(*match.groups()))}
    for day in days:
        years = _YEAR.findall(question[:day.start()])
        if years:
            wanted.add(_date(years[-1], *day.groups()))
        else:
            possible = {d for d in dates.values() if (d.month, d.day) == tuple(map(int, day.groups()))}
            if len(possible) == 1:
                wanted.update(possible)
    if months:
        years = _YEAR.findall(question[:months.start()])
        if years:
            requested = {int(m) for m in months.groups() if m}
            wanted.update(d for d in dates.values() if d.year == int(years[-1]) and d.month in requested)
    return {doc for doc, d in dates.items() if d in wanted}


def _heading(line, question):
    # Match a complete short heading, not a hit on a common word inside a paragraph.
    title = line.strip()
    return (4 <= len(title) <= 64 and title in question and
            bool(re.fullmatch(r"[A-Za-z가-힣]+(?:[ &-]+[A-Za-z가-힣]+){1,5}", title)))


def table_excerpt(text, question):
    """Repeat the original header and one distant, explicitly named row. Never assign cells."""
    if not _TABLE_HEADER.match(text) or len(_TABLE_HEADER.findall(text)) != 1:
        return ""
    lines = text.splitlines()
    rows = {}
    for index, line in enumerate(lines):
        if _COLUMN_START.match(line):
            continue
        cells = line.split()
        start = len(cells)
        while start and re.fullmatch(r"[+−-]?[\d.,]*\d%?", cells[start-1]):
            start -= 1
        if start and len(cells) - start >= 2:
            rows[index] = " ".join(cells[:start]).casefold()
    first = next((n for n in rows if n + 1 in rows), None)
    if first is None or first < 2 or first > 10:
        return ""
    header = lines[:first]
    if not any(re.search(r"\d", line) for line in header[1:]):
        return ""
    targets = [n for n, label in rows.items() if n >= first and len(label) >= 2
               and re.search(r"(?<!\w)" + re.escape(label) + r"(?![a-z0-9])", question.casefold())]
    if len(targets) != 1 or targets[0] < first + 3:
        return ""
    row = targets[0]
    if any(line in header or _COLUMN_START.match(line)
           for line in lines[first:row]):
        return ""
    excerpt = "\n".join([*header, lines[row]])
    return excerpt if len(excerpt) <= 480 else ""


def _reference(question, earlier, labels, *, assisted=False):
    query = question.strip()
    matches = _editions(query, labels)
    explicit = assisted and _BACKREF.search(query)
    if (matches or not earlier or (not explicit and (len(query) > 36 or not _FOLLOW.search(query)))
            or _YEAR.search(query) or _DAY.search(query) or re.search(r"\d+\s*월", query)):
        return query, matches
    from .essential_checks import extract_question_slots
    current = extract_question_slots(query)
    if current.companies or current.regions or not current.periods.empty:
        return query, matches
    prior = getattr(earlier[-1], "question", "") or ""
    matches = _editions(prior, labels)
    new_section = _TABLE.search(query) or _SUMMARY.search(query) or _OPENING.search(query)
    if assisted and _BODY.search(query) and (_TABLE.search(prior) or _SUMMARY.search(prior)):
        new_section = True
    if matches and not new_section:
        query = prior + " " + query
    return query, matches


def _same_series(labels, editions, query):
    """Compare issue dates only when each identifies a unique report in one series."""
    empty = ("", frozenset(), frozenset())
    if not editions or not (_DAY.search(query) or _EN_DATE.search(query) or _STAMP.search(query)
                            or (len(editions) > 1 and re.search("비교|수정|대조", query))):
        return empty
    series = {}
    for doc, label in labels.items():
        matches = _STAMP.findall(label)
        if len(matches) == 1 and (issued := _date(*matches[0])):
            name = _STAMP.sub("", label).strip(" _-.")
            if name:
                series[doc] = (name, issued)
    if not editions <= series.keys():
        return empty
    names = {series[d][0] for d in editions}
    dates = {series[d][1] for d in editions}
    if len(names) != 1 or len(dates) != len(editions):
        return empty
    others = frozenset(doc for doc, (name, stamp) in series.items() if name in names and stamp not in dates)
    label = ", ".join(f"{d.year}년 {d.month}월 {d.day}일" for d in sorted(dates))
    return label, frozenset(editions), others


def _prior_pages(scores, shelf, labels, question, earlier, editions, slots):
    """Boost previous citations only while the exchange and the page version are in scope."""
    question = question.strip()
    if not earlier or not earlier[-1].cited_pages or _NEW_LOCATION.search(question):
        return
    if (_YEAR.search(question) or _DAY.search(question) or _TABLE.search(question)
            or _OPENING.search(question) or _SUMMARY.search(question) or re.search(r"\d+\s*월", question)):
        return
    turn = earlier[-1]
    if not turn.documents <= labels.keys():
        return
    explicit = _BACKREF.search(question)
    target = _SHORT_TARGET.fullmatch(question)
    relative = (slots and "기간" in slots.inherited_fields and len(slots.periods.quarters) == 1
                and not slots.soft_periods.quarters and re.search(r"(?:직전|이전)\s*분기", question))
    if not explicit and not target and not relative and not _SAME_CONTEXT.search(question):
        return
    term = (target[1] or target[2]).strip().casefold() if target else ""
    previous = []
    for doc, number, version in turn.cited_pages:
        if doc not in turn.documents or (editions and doc not in editions):
            continue
        row = shelf.pages.get(doc, {}).get(number)
        if row and row.version == version and (explicit or not term or term in row.text.casefold()):
            previous.append((doc, number))
    # A short follow-up can spend one existing slot on a prior page. A new subject
    # never inherits old facts or limits the search of the remaining documents.
    if previous and not explicit:
        previous = [max(previous, key=lambda key: scores.get(key, 0))]
    for key in previous:
        scores[key] = scores.get(key, 0) + 0.04


def apply(scores, shelf, ids, question, earlier, *, focus=None, slots=None):
    """A locator is a ranking hint, never an authorization rule or factual evidence."""
    labels = {doc: shelf.title(shelf.tag_of[doc]) for doc in ids}
    assisted = focus is not None
    query, editions = _reference(question, earlier, labels, assisted=assisted)
    if assisted:
        _prior_pages(scores, shelf, labels, question, earlier, editions, slots)
    tables = {int(n) for n in _TABLE.findall(query)}
    table_pages = set()
    if not editions and not tables:
        return table_pages, "", frozenset(), frozenset()
    opening = _OPENING.search(query)
    summary = _SUMMARY.search(query)
    body = bool(_BODY.search(query)) if assisted else "본문" in query
    mixed = sum(map(bool, (tables, opening, summary, body))) > 1
    exact_pages, prose_pages = set(), set()
    for doc in ids:
        if editions and doc not in editions:
            continue
        pages = shelf.pages[doc]
        first_prose = None
        for number in sorted(pages):
            key = (doc, number)
            text = pages[number].text[:2000]
            prose = body and len(text) >= 250 and sum(c.isdigit() for c in text) < len(text) * 0.08
            if assisted and prose and not _TABLE_HEADER.match(text):
                prose_pages.add(key)
                if first_prose is None:
                    first_prose = key
            if tables:
                exact = any(int(n) in tables for n in _TABLE_HEADER.findall(text))
                if exact:
                    table_pages.add(key)
            elif opening:
                exact = number == 1
            elif summary:
                exact = _SUMMARY_HEADER.search(text)
            else:
                exact = any(_heading(line, query) for line in text.splitlines())
                if prose and first_prose is None:
                    first_prose = key
            # Reciprocal rank fusion contributes at most 2 / 61. A direct reference
            # should beat a generic semantic match even outside the top 30.
            if exact:
                exact_pages.add(key)
                scores[key] = scores.get(key, 0) + (0.10 if prose else 0.06)
            elif first_prose == key:
                # An opening prose passage is more useful than endnotes for a
                # request for narrative text in a dated release.
                scores[key] = scores.get(key, 0) + 0.05
            elif editions and key in scores:
                scores[key] += 0.012
    issue = _same_series(labels, editions, query)
    if assisted and editions and not issue[1] and earlier and _BACKREF.search(question.strip()):
        issue = _same_series(labels, editions, earlier[-1].question)
    if assisted and issue[1] and (tables or body or opening or summary) and not mixed and len(tables) <= 1:
        # Narrow only the initial preview when every requested edition has a matching section.
        preferred = exact_pages
        if body:
            # A table of contents or a table with a similar heading is not a prose match.
            preferred = (exact_pages & prose_pages) or (prose_pages & scores.keys())
        if preferred and {doc for doc, _ in preferred} == editions:
            focus.update(preferred)
    return table_pages, *issue
