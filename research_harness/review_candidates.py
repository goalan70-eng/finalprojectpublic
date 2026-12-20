"""Offer scoped navigation choices without treating search hits as evidence."""
import re

from . import graph_reading, retrieval, table_scope
from .reading_pages import is_tabular_or_visual_page


LIMIT = 3
_VISUAL = (r"(?:그래프|차트|그림(?!자)|도표|도판|인포그래픽|흐름도|다이어그램|도면|구조도|사진|이미지|삽화|"
           r"(?<![가-힣])(?:표|도식|지도|수식|멀티모달)|\b(?:fig\.?|figures?|charts?|graphs?|tables?|images?|photos?|diagrams?)\b)")
# A compound suffix is meaningful only next to a request to see an existing table.
# Keep the preceding noun in the search topic and avoid common non-table endings.
_COMPOUND_TABLE = r"(?<=[가-힣]{2})(?<![목지발대투공좌상])표"
_TARGET = rf"(?:{_VISUAL}|{_COMPOUND_TABLE})" + r"(?:\s*(?:제|#)?\s*[a-z]?\d+(?:[.-]\d+)*[a-z]?\s*)?(?:들)?"
_REQUEST_END = (r"\s*(?:줘요?|주세요|줄래요?|주실래요?|주시겠(?:어요|습니까)|"
                r"(?:줄|주실)\s*수\s*있(?:나|어|을까|으신가)요?)?[.?!\s]*$")
_LOCATE = re.compile(_TARGET + r"의?\s*위치[만를도]?\s*(?:좀\s*)?(?:알려|보여|찾아)" + _REQUEST_END, re.I)
_BROWSE = re.compile(
    _TARGET + r"(?:만|을|를|도)?\s*"
    r"(?:좀\s*)?(?:찾아\s*(?:서\s*)?)?(?:보여|찾아|띄워|열어)" + _REQUEST_END, re.I)
_EN_BROWSE = re.compile(r"^(?:please\s+)?(?:show|display|find|open)\s+(?:me\s+)?.*?" + _VISUAL, re.I)
_ANALYSIS = re.compile(r"알려|설명|요약(?!\s*표)|비교하|비교해|분석해|분석하|계산해|그려|만들어|"
                       r"\b(?:and\s+(?:explain|compare|read|summari[sz]e)|create|draw)\b", re.I)
_TABLE_ID = r"([a-z]?\d+(?:[.-]\d+)*[a-z]?)(?![A-Za-z0-9])"
_TABLE = re.compile(r"(?<!\w)(?:표|table)\s*(?:제|#)?\s*" + _TABLE_ID, re.I)
_TABLE_LINE = re.compile(r"^[\s<〈【\[]*(?:표|table)\s*(?:제|#)?\s*" + _TABLE_ID, re.I | re.M)
_TABLE_WORD = re.compile(r"(?<![가-힣])표(?=[\s\d#의를만도에]|$)|\btables?\b", re.I)
_SCOPE_FLAGS = {"table_scope", "column_review", "value_review", "comparison_order", "subject", "period", "basis", "revision", "unit"}

# A request about an existing illustration is local even if it asks for a reading.
# Keep ordinary text questions, including values from machine-readable tables, in chat.
_PICTURE = re.compile(
    r"그래프|차트|도표|도판|인포그래픽|다이어그램|도해|삽화|흐름도|구성도|막대그림|꺾은선|도면|구조도|"
    r"(?<![가-힣])(?:그림(?!자)|사진|이미지|도식|지도(?=\s|[의를가에상]|$)|수식|멀티모달)|"
    r"\b(?:fig\.?|figures?|charts?|graphs?|photos?|illustrations?|diagrams?|images?|maps?|equations?)\b", re.I)
_CREATE = re.compile(
    r"(?:그래프|그림|도표|차트|표|이미지)(?:으?로|를|을)?\s*(?:다시\s*)?(?:만들|그려|작성|생성|변환|시각화)|"
    r"(?:그래프|차트|그림|도표|이미지)으?로\s*(?:보여|나타내|정리|표시)|"
    rf"(?:그래프|차트|그림|도표|사진|이미지|캡[처쳐]|(?<![가-힣])표|{_COMPOUND_TABLE})(?:들)?(?:[은는을를도])?\s*"
    r"(?:말고|없이|제외|빼고|(?:보여\s*주|그리|넣|포함하)지\s*말)|"
    r"\b(?:draw|create|generate|plot|without)\b", re.I)
_CAPTURE = re.compile(r"캡[처쳐]|스크린\s*샷|잘라\s*(?:서\s*)?보여|\bscreenshot\b", re.I)
_TITLE = re.compile(r'「[^」]+」|『[^』]+』|《[^》]+》|〈[^〉]+〉|“[^”]+”|‘[^’]+’|"[^"]+"')


def _intent_text(question):
    # A quoted table number can itself be the target. Keep offsets so
    # the search topic still includes any actual document title.
    def mask(match):
        label = match[0][1:-1].strip()
        return label.ljust(len(match[0])) if _TABLE.fullmatch(label) else "·" * len(match[0])
    return _TITLE.sub(mask, question)


def table_question(question):
    intent = _intent_text(question)
    if _TABLE_WORD.search(intent) or re.search(r"표\s*[A-Z]?\d+|데이터\s*표", intent):
        return True
    target = _LOCATE.search(intent) or _BROWSE.search(intent)
    return bool((target and target[0].startswith("표"))
                or (_CAPTURE.search(intent) and re.search(_COMPOUND_TABLE, intent)))


def capture_query(question):
    """The matching text for local visual navigation, or None for ordinary chat."""
    intent = _intent_text(question)
    if _CREATE.search(intent):
        return None
    topic = _browse_query(question, intent)
    if topic is not None:
        return topic
    if not (_PICTURE.search(intent) or _CAPTURE.search(intent)):
        return None
    # Keep the user's topic and locations. Do not manufacture an answer from caption words.
    topic = _CAPTURE.sub(" ", _PICTURE.sub(" ", question))
    return re.sub(r"(?:^|\s)(?:관련(?:된)?|해당|그|이|만|좀|을|를|에서|위치|(?:찾아|보여|알려|읽어|해)?(?:줘요?|주세요)?)(?=\s|$)",
                  " ", topic.strip(" .?!")).strip()


def browse_query(question):
    """Only a request to see existing figures/tables can bypass answering."""
    return _browse_query(question, _intent_text(question))


def _browse_query(question, intent):
    if match := _LOCATE.search(intent):
        return question[:match.start()].strip()
    if _ANALYSIS.search(intent):
        return None
    if match := _BROWSE.search(intent):
        return re.sub(r"(?:관련(?:된)?|에\s*대한|(?<!\w)(?:해당|같은|그))\s*$", "", question[:match.start()]).strip()
    if _EN_BROWSE.search(intent):
        return re.sub(_VISUAL + r"|\b(?:please|show|display|find|open|me|the|of|for)\b", " ", question,
                      flags=re.I).strip(" .?!")
    return None


def _visuals(question, rows, *, topical=False):
    tables = set(_TABLE.findall(question.lower()))

    def matches(text):
        return bool(tables.intersection(_TABLE_LINE.findall(text.lower())))

    return list(graph_reading.matching_pages(question, rows, topical=topical,
                                             table_caption=matches if tables else None))


def _distinct(rows):
    """Offer different documents first, then different headings, then more pages."""
    seen, docs, groups = set(), set(), set()
    first, sections, rest = [], [], []
    for row in rows:
        identity = row.evidence_id, row.locator.number
        if identity in seen:
            continue
        seen.add(identity)
        group = row.document_id, table_scope.heading(row.text)
        if row.document_id not in docs:
            first.append(row)
        elif group not in groups:
            sections.append(row)
        else:
            rest.append(row)
        docs.add(row.document_id)
        groups.add(group)
        if len(first) == LIMIT:
            break
    return (first + sections + rest)[:LIMIT]


def _label_choice(query, rows):
    """Reserve at most one alternative for a compact figure label matching multiple topic words."""
    terms = {t for t in retrieval.score_terms(query) if not t.isdigit()}
    if len(terms) < 2:
        return []
    best, choice = (0, 0), []
    for row in rows:
        if row.locator.kind != "page":
            continue
        for label in graph_reading.figure_labels(row.text):
            words = retrieval.page_tokens(label)
            shared = terms.intersection(words)
            score = len(shared), -len(words)
            if len(shared) >= 2 and score > best:
                best, choice = score, [row]
    return choice


def _prioritize(preferred, others):
    """Reserve specific locations before diversifying the remaining options."""
    ordered = {}
    for row in [*preferred, *_distinct(others)]:
        ordered.setdefault((row.evidence_id, row.locator.number), row)
    return list(ordered.values())[:LIMIT]


def _table_headers(query, rows):
    """Korean table headers often join several words in extracted PDF text."""
    terms = retrieval.tokens(query)
    if not any(re.fullmatch(r"[가-힣]{2,}", term) for term in terms):
        return []
    matches = []
    for row in rows:
        for line in row.text[:500].splitlines()[:5]:
            header = "".join(retrieval.tokens(line))
            if all(term in header for term in terms) and is_tabular_or_visual_page(row):
                matches.append(row)
                break
    return matches


def browse(question, rows, *, semantic=None, prior=""):
    """Find authorized locations. The caller may render them for the user only."""
    topic = capture_query(question)
    if topic is None:
        return []
    intent = _intent_text(question)
    explicit = (_TABLE.search(intent) or any(graph_reading.requested_locations(intent))
                or graph_reading.office_locations(intent))
    query = topic or ("" if explicit else prior)
    possible = _visuals(intent, rows, topical=bool(query))
    if not possible:
        return []
    if not query:
        return _distinct(possible)
    hits = retrieval.page_bm25(possible, query, 12)
    if semantic and not explicit:
        # Never accept an unscoped ranking or an unrelated zero-score placeholder.
        allowed = {row.evidence_id: row for row in possible}
        ranked = [allowed[row.evidence_id] for row, score in semantic(possible, query)
                  if score > 0 and row.evidence_id in allowed]
    else:
        ranked = possible if explicit else []
    words = [row for row, score in hits if score > 0]
    table = table_question(question)
    if table and not explicit and not words:
        words = _table_headers(query, possible)
    # Keep the leading lexical and semantic hits. A matching label can break a tie among the rest.
    head = [*words[:1], *ranked[:1]]
    tail = [*words[1:], *ranked[1:]]
    if not explicit and table:
        # Different search methods can point to different pages of the same report.
        return _prioritize(head, [*head, *tail])
    alternative = []
    if not explicit and not table:
        seen = {row.evidence_id for row in head}
        options = {r.evidence_id: r for r in tail if r.evidence_id not in seen}
        alternative = _label_choice(query, options.values())
    return _distinct([*head, *alternative, *tail])


def layout_choices(question, read, served):
    """Optional navigation for comparisons, never evidence of a wrong answer."""
    from . import claim_review, clarifications
    if read.get("status") not in {"answer", "partial"} or read.get("review_hint"):
        return []
    if not (clarifications.asks_ranking(question) or claim_review.multiple_measurements(read.get("summary", ""))):
        return []
    cited = dict.fromkeys(q.get("evidence_id") for q in read.get("quotes", ())
                          if q.get("match") in {"exact", "spacing"})
    rows = {row.evidence_id: row for row in served if row.evidence_id in cited}
    return _distinct(rows[key] for key in cited if key in rows and is_tabular_or_visual_page(rows[key])
                     and (rows[key].native or len(rows[key].text.strip()) >= 40))


def related(read, ranked, shown):
    """Optional navigation only. Prefer an unrepresented report over more of the cited report."""
    if read.get("status") not in {"answer", "partial"} or read.get("visual_read") or not read.get("quotes"):
        return []
    represented = {q["document_id"] for q in read["quotes"] if q.get("document_id")}
    candidates = (r for r in ranked if r.evidence_id not in shown and r.text.strip())
    return _distinct(sorted(candidates, key=lambda r: r.document_id in represented))


def alternatives(question, read, ranked, served, *, unverified=()):
    """Only observed ambiguity warrants suggestions. Do not second-guess a complete answer."""
    from .reading_recovery import reported_gap
    status = read.get("status")
    if status == "failed" and read.get("reason") in {"model_subscription", "model_timeout",
                                                     "model_connection_failed", "time_limit"}:
        # Keep the failure visible. Only show authorized, previously opened search results.
        delivered = {r.evidence_id: r for r in served}
        return _distinct(delivered[r.evidence_id] for r in ranked if r.evidence_id in delivered)
    flags = {f.get("kind") for f in read.get("checks", ())}
    visual = read.get("visual_read") or {}
    uncertain = (any(o.get("verification_status") in {"ai_unverified", "unreadable", "conflict"}
                     for o in visual.get("observations", ()))
                 or any(i.get("needs_review") for i in visual.get("interpretations", ())))
    if (status not in {"answer", "partial", "hold", "clarify"} or read.get("clarification")
            or not (uncertain or flags & _SCOPE_FLAGS or read.get("review_hint")
                    or reported_gap(read.get("summary"))
                    or status in {"hold", "partial", "clarify"})):
        return []
    by_id = {row.evidence_id: row for row in served}
    if status == "hold" and unverified:
        # A second rejected location in the same document takes priority over
        # diversity among unrelated search hits. Never publish the failed text.
        return _prioritize((by_id[key] for key in unverified if key in by_id), ranked)
    refs = [*(read.get("quotes") or ()), *(read.get("looked_sources") or ())]
    cited = [by_id[q["evidence_id"]] for q in refs if q.get("evidence_id") in by_id]
    if visual:
        return _distinct(cited)
    if read.get("review_hint") == "requested_section":
        return _distinct([*ranked[:1], *cited, *ranked[1:]])
    if _TABLE_WORD.search(question) or re.search(_VISUAL, question, re.I):
        # An image selected by the model need not be the requested image. Keep the best
        # topic hit alongside cited pages, even when a diagram has no machine-readable axes.
        return _distinct(_visuals(question, [*ranked[:1], *cited, *ranked[1:]], topical=True))
    if "table_scope" in flags:
        ranked = [r for r in ranked if table_scope.heading(r.text) or is_tabular_or_visual_page(r)]
    return _distinct([*cited, *ranked])
