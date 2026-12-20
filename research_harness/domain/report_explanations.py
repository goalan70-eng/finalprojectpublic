"""Quote explicit Korean outlook explanations from already selected originals."""

from collections import defaultdict
import re
from unicodedata import normalize

from ..public_excerpt import evidence_excerpt, verified_prose_lines
from .companies import _pattern as name_pattern, names_in
from ..retrieval import tokens
from ..storage import Evidence


_OUTLOOK = re.compile(r"전망|예상|추정|예측")
_ASK_REASON = re.compile(r"왜|이유|까닭|원인|어떤\s+근거")
_REPORT_COUNT = re.compile(r"(?<!\w)(한|두|세|네|\d+)\s*(?:개(?:의)?\s*)?(?:보고서|자료|연구)")
_COUNTS = {"한": "1", "두": "2", "세": "3", "네": "4"}
_ONE_REFERENCE = re.compile(r"^\s*(?:이|해당|선택한|한)\s+(?:보고서|자료)(?:에서는|에서|는|가|의)(?=\s|$)")
_REASON_STATEMENT = re.compile(
    r"^(?:(?:이|본|해당)\s+)?보고서(?:는|에서는)\s+.+"
    r"(?:(?:이유|원인|까닭)[를을]\s+.+(?:으로|로|이라고|라고)\s+(?:설명|제시|판단)(?:한다|했다|합니다|했습니다)"
    r"|(?:이유|원인|까닭)(?:으로|로)\s+.+(?:들었다|꼽았다|제시했다|제시한다))[.。]$"
)
_CAUSE_END = re.compile(r"(?:때문|덕분)(?:이다|입니다)[.。]$")
_CAUSE_CLAUSE = re.compile(r"(?:이유|원인|까닭)[은는]\s+")
_OTHER_ATTRIBUTION = re.compile(r"따르면|인용|다른\s+(?:보고서|자료)|(?:보고서|자료|연구)(?:에\s+따라|에선|에서는|는)")
_CONDITION_CUE = re.compile(r"조건|전제|때만|경우|한해서|한해|한하여")
_CONDITION_REFERENCE = re.compile(r"^(?:이|해당)\s+(?:전망|예상|추정|예측|판단|설명)(?:은|는|이|가|의)?\s")
_RESTRICTS = re.compile(r"때만|경우에?만|한해서|한해|한하여|조건에서만|전제로|전제하에")
_APPLICATION_END = re.compile(r"(?:적용|유효|성립|유지)(?:한다|됩니다|된다|하다|합니다)[.。]$"
                              r"|전제로\s+(?:한다|삼는다)[.。]$")
_TOPIC_BREAK = re.compile(r"^(?:보고서|자료|연구)|^(?:두|한|양쪽|각각|해당|및|과|와|에서|에|은|는|이|가|의|을|를|도)$")
_PARTICLE = re.compile(r"(?<=.{2})(?:에서|에게|으로|로|의|을|를|은|는|이|가|도)$")
_TOPIC_SHIFT = re.compile(r"^(?:반면|한편|다만|별도로|그러나)")
# Narrative quote candidates (explanatory answer contract §2.5, decisions U7 and U8).
MAX_REPORTS = 3
QUOTES_PER_DOCUMENT = 6
QUOTES_TOTAL = 18
# Revision 6: each delivered page first gets up to this many quotes, in page priority order.
MIN_QUOTES_PER_PAGE = 2
_DIGIT = re.compile(r"\d")  # any Unicode decimal digit, including full-width forms
_SENTENCE_END = re.compile(r"[.!?。．]$")
_NOTES = {
    "missing": "원문에서 이 이유에 적용되는 조건을 확인하지 못했습니다.",
    "ambiguous": "원문에 조건이 있지만 이 이유에 적용되는 조건을 특정할 수 없습니다.",
}


def requested_count(question: str, named_labels: list[str], limit: int = 2) -> int:
    """Bound this path to questions about one or two reports' outlook reasons.

    The structured answer path keeps the default limit of two. The explanatory narrative
    path may ask for up to three reports (contract decision U8); more is out of scope.
    """
    if limit not in (2, MAX_REPORTS):
        raise ValueError("report limit must be 2 or 3")
    question = normalize("NFKC", question)
    counts = {_COUNTS.get(value, value) for value in _REPORT_COUNT.findall(question)}
    if len(named_labels) > limit or counts - {str(n) for n in range(1, limit + 1)} or len(counts) > 1:
        return 0
    if not (_OUTLOOK.search(question) and _ASK_REASON.search(question)):
        return 0
    if len(named_labels) >= 2:
        return len(named_labels)
    if counts and counts != {"1"}:
        return int(next(iter(counts)))
    if not named_labels:
        return int(bool(_ONE_REFERENCE.match(question)))
    label = re.escape(normalize("NFKC", named_labels[0]))
    if "각각" in question and re.search(rf"\S+(?:과|와)\s+{label}|{label}(?:과|와)\s+\S+", question):
        return 2
    return 1


def _requested_topic(question: str, labels: list[str]) -> set[str]:
    """Match explicit nearby topic words and years, without guessing from a report title."""
    question = normalize("NFKC", question)
    for label in labels:
        question = re.sub(re.escape(normalize("NFKC", label)), " ", question, flags=re.IGNORECASE)
    words = tokens(question)
    required = {word for word in words if re.fullmatch(r"20\d{2}(?:년)?", word)}
    for index, word in enumerate(words):
        if not _OUTLOOK.match(word):
            continue
        for term in reversed(words[max(0, index - 2):index]):
            if _TOPIC_BREAK.search(term):
                break
            required.add(_PARTICLE.sub("", term))
    return required


def _reason(sentence: str) -> bool:
    if not _OUTLOOK.search(sentence):
        return False
    return bool(_REASON_STATEMENT.fullmatch(sentence) or
                (_CAUSE_CLAUSE.search(sentence) and _CAUSE_END.search(sentence)
                 and not _OTHER_ATTRIBUTION.search(sentence)))


def _sentences(row: Evidence) -> list[tuple[str, str, bool, int]] | None:
    """Split public excerpt lines into (original, normalized, prose, line number) sentences."""
    # PDF text lines and verified native DOCX paragraphs can carry exact quotes.
    # Other lines are retained as barriers when deciding whether two statements are linked.
    if row.locator.kind not in ("page", "section"):
        return None
    text, _ = evidence_excerpt(row)
    lines = text.split("\n")
    eligible = verified_prose_lines(row) if row.locator.kind == "section" else range(len(lines))
    return [
        (sentence, normalize("NFKC", sentence), number in eligible, number)
        for number, line in enumerate(lines)
        for sentence in re.split(r"(?<=[.!?。．])\s+", line.strip())
    ]


def _condition(sentences: list[tuple], index: int) -> tuple[int | None, str]:
    """Link the reason at `index` to one nearby restricting condition sentence, if any."""
    conditions = [i for i, (_, sentence, prose, _) in enumerate(sentences)
                  if prose and i != index and _CONDITION_CUE.search(sentence)]
    if len(conditions) == 1:
        end = conditions[0]
        original, candidate, _, _ = sentences[end]
        between = sentences[index + 1:end]
        if (0 < end - index <= 2 and all(prose and _CAUSE_END.search(line) and not _OUTLOOK.search(line)
                                       and not _TOPIC_SHIFT.search(line) for _, line, prose, _ in between)
                and "…" not in original and _CONDITION_REFERENCE.match(candidate)
                and _RESTRICTS.search(candidate) and _APPLICATION_END.search(candidate)):
            return end, "supported"
    return None, "ambiguous" if conditions else "missing"


def _read(row: Evidence, topic: set[str]) -> dict | None:
    sentences = _sentences(row)
    if sentences is None:
        return None
    reasons = [i for i, (original, sentence, prose, _) in enumerate(sentences)
               if prose and "…" not in original and _reason(sentence)]
    if len(reasons) != 1:
        return None
    index = reasons[0]
    reason, normalized_reason, _, _ = sentences[index]
    reason_words = set(tokens(normalized_reason))
    reason_words |= {_PARTICLE.sub("", word) for word in reason_words}
    if not topic <= reason_words:
        return None
    end, status = _condition(sentences, index)
    condition = sentences[end][0] if end is not None else None
    return {"reason": reason, "condition": condition, "condition_status": status,
            "condition_note": _NOTES.get(status)}


# Whole-sentence quote candidates (contract revision 2026-12-06). Only the narrative quote path
# uses these; `build` keeps its line-based sentences so the default explanations do not change.
_TERMINAL = re.compile(r"[.!?。．][\"'”’)\]」』]*(?=\s|$)")
_ABBREVIATION = re.compile(r"(?:al|e\.g|i\.e|vs|Figs?|Nos?|Mrs?|Ms|Dr|Inc|Co|Corp|Ltd|St|Jan|Feb|Mar|Apr|Jun|Jul"
                           r"|Aug|Sept?|Oct|Nov|Dec|[A-Z]|[IVX]{1,4})")
_LINE_END = re.compile(r"[.!?。．][\"'”’)\]」』]*$")
_LEADER = re.compile(r"\.{4,}|…|·{3,}|(?:\. ){3,}")
_ENUMERATOR = re.compile(r"^(?:[IVX]{1,4}|[A-Za-z]|\d+)[.)]\s")
_KOREAN_PREDICATE = re.compile(r"(?:다|요|음|함|임|됨|짐|봄|옴|움|것|라|오|자|까|지|죠|네)[.!?。．][\"'”’)\]」』]*$")
_HANGUL = re.compile(r"[가-힣]")
# Captions, figure and table titles, source and note lines never wrap into prose.
_CAPTION = re.compile(r"^\s*(?:[\[<(〈【]?\s*(?:그림|표|도표|Figure|Fig\.|Table|Chart|Box)(?=[\s\d\].:>)〉】가-힣A-Z])"
                      r"|(?:자료|주|출처|Sources?|Notes?)\s*[:：])", re.IGNORECASE)
# A sentence opening with a bare particle or a footnote mark continues text from outside the span.
_BROKEN_START = re.compile(r"^(?:(?:과|와|을|를|은|는|가|의|에|로|으로|도|만|에서|에게)\s|[*※†‡])")
# A line at least this share of the page's typical line width, without a sentence end, wraps into the next.
WRAP_SHARE = 0.6
MIN_KOREAN_WORDS = 4
MIN_LATIN_WORDS = 6
# Revision 7: a line opening with an explicit bullet mark is a quote candidate without a sentence end.
# A plain line without a sentence end is never a bullet. Dashes and the middle dot count only before a space.
_BULLET_MARKS = "▪▫•◦‣⁃∙»›▶▷►■□◆◇○●◎✓✔❖➢➤\uf0a7\uf0a8\uf0b7\uf06c\uf06e\uf0d8\uf0fc①-⑳"
_BULLET = re.compile(rf"^\s*(?:[{_BULLET_MARKS}]|[-–—·](?=\s))\s*")
# A bullet mark inside a line: two columns of bullets run together.
_INNER_BULLET = re.compile(rf"\s[{_BULLET_MARKS}]\s")
# Outline numbering such as "(1)", "(가)", "2.", "B)" starts a new item, never a bullet's continuation.
_OUTLINE = re.compile(r"^\s*(?:\((?:\d+|[가-하]|[A-Za-z]|[ivxIVX]+)\)|(?:\d+|[IVX]{1,4}|[A-Za-z]|[가-하])[.)])\s")
# Figure and chart descriptions ("... is shown.") describe a picture, not the report's view.
_FIGURE_TEXT = re.compile(r"\b(?:is|are)\s+(?:shown|illustrated|depicted|plotted)\b[^.!?]*[.!?]$", re.IGNORECASE)
# Letter-spaced text: five single characters in a row, each followed by a space ("I C E a n d").
_SPACED = re.compile(r"(?:(?<!\S)\S\s){5}")
# A title in Latin script: three or more words of four letters or more, all capitalized.
_TITLE_WORD = re.compile(r"[A-Za-z][A-Za-z’'-]{3,}")
# A Korean bullet opening with a short label and a colon or a spaced dash is a heading
# ("사업 착수 단계: …", "방법론 - …").
_LABEL_HEADING = re.compile(r"^(?:[^:：]{1,20}[:：]|[^-–—]{1,12}\s[-–—])\s")
# A bullet never continues into a line opening with a title or box mark.
_TITLE_MARK = re.compile(r"^\s*[❙|\[<〈【《「『]")


def _title(flat: str) -> bool:
    long_words = [word for word in flat.split() if _TITLE_WORD.fullmatch(word.strip(",.;:()?!"))]
    return len(long_words) >= 3 and all(word[0].isupper() for word in long_words)


def _whole_sentence(original: str) -> bool:
    """A complete prose sentence: not a heading, contents line, enumerator or fragment."""
    flat = " ".join(original.split())
    if (_DIGIT.search(flat) or _LEADER.search(flat) or _ENUMERATOR.match(flat) or _BROKEN_START.match(flat)
            or not _SENTENCE_END.search(flat.rstrip("\"'”’)]」』"))):
        return False
    words = flat.split()
    if _HANGUL.search(flat):
        return len(words) >= MIN_KOREAN_WORDS and bool(_KOREAN_PREDICATE.search(flat))
    first = next((ch for ch in flat if ch.isalpha()), "")
    return len(words) >= MIN_LATIN_WORDS and first.isupper()


def _excluded(original: str) -> bool:
    """Revision 7: captions, source and note lines, figure descriptions, letter-spaced text, run-together
    bullets and titles in Latin script (every long word capitalized)."""
    flat = " ".join(original.split())
    return bool(_CAPTION.match(flat) or _FIGURE_TEXT.search(flat) or _SPACED.search(flat + " ")
                or _INNER_BULLET.search(flat) or (not _HANGUL.search(flat) and _title(flat)))


def _bullet_quote(original: str) -> bool:
    """A bullet item without its mark: enough words of text, no digits, not a bare title or source list.

    A Korean bullet ends in Hangul (a list of sources ends in a name or an abbreviation) and does not
    open with a short label and a colon (a heading). Latin titles are left out by `_excluded`.
    """
    flat = " ".join(original.split())
    if _DIGIT.search(flat) or _LEADER.search(flat) or _BROKEN_START.match(flat) or _OUTLINE.match(flat):
        return False
    words = flat.split()
    if _HANGUL.search(flat):
        return (len(words) >= MIN_KOREAN_WORDS and bool(_HANGUL.fullmatch(flat.rstrip(".。,;)\"'”’")[-1:]))
                and not _LABEL_HEADING.match(flat))
    first = next((ch for ch in flat if ch.isalpha()), "")
    return len(words) >= MIN_LATIN_WORDS and first.isupper()


def _typical_width(lines: list[str]) -> int:
    # One-word lines (chart values, page numbers, labels) are not text lines (revision 7).
    widths = sorted(len(line.rstrip()) for line in lines if len(line.split()) > 1 and not _CAPTION.match(line))
    return widths[min(len(widths) - 1, int(len(widths) * 0.75))] if widths else 0


def _wraps(lines: list[str], number: int, typical: int) -> bool:
    stripped = lines[number].rstrip()
    return bool(stripped and not _LINE_END.search(stripped) and not _LEADER.search(stripped)
                and not _CAPTION.match(stripped) and len(stripped) >= WRAP_SHARE * typical
                and number + 1 < len(lines) and lines[number + 1].strip())


def _page_bullets(text: str) -> list[tuple[str, int, int, int, int]]:
    """Bullet items of a page as (original without the mark, line, start, line_end, end).

    A bullet continues on the next line while its line wraps (same test as sentences) and the next
    line is not another bullet, an outline number, a footnote, a caption or a title-mark line.
    """
    lines = text.split("\n")
    typical = _typical_width(lines)
    starts = [0]
    for line in lines:
        starts.append(starts[-1] + len(line) + 1)
    out = []
    for number, line in enumerate(lines):
        mark = _BULLET.match(line)
        if not mark or mark.end() >= len(line.rstrip()):
            continue
        last = number
        while _wraps(lines, last, typical):
            following = lines[last + 1]
            if (_BULLET.match(following) or _OUTLINE.match(following) or _CAPTION.match(following)
                    or _BROKEN_START.match(following.lstrip()) or _TITLE_MARK.match(following)):
                break
            last += 1
        end = len(lines[last].rstrip())
        out.append((text[starts[number] + mark.end():starts[last] + end], number, mark.end(), last, end))
    return out


def _page_sentences(text: str) -> list[tuple[str, int, int, int, int]]:
    """Sentences of a PDF page as (original, line, start, line_end, end), joining wrapped lines.

    A line continues into the next only when it is long against the page's typical width, has no
    sentence end and is not a contents or caption line; short headings stay apart. The typical
    width is the 75th percentile of non-caption lines, so one wide caption does not keep body lines
    from joining. The original keeps its line breaks: it is the exact text between the positions.
    """
    lines = text.split("\n")
    typical = _typical_width(lines)
    starts = [0]
    for line in lines:
        starts.append(starts[-1] + len(line) + 1)
    position = lambda offset: next((number, offset - starts[number]) for number in range(len(lines))
                                   if starts[number] <= offset < starts[number + 1])
    out, first = [], 0
    for number, line in enumerate(lines):
        if _wraps(lines, number, typical):
            continue
        block_start, block_end = starts[first], starts[number] + len(line)
        block, cursor = text[block_start:block_end], 0
        for match in _TERMINAL.finditer(block):
            token = re.search(r"(\S+)$", block[:match.start()])
            if token and _ABBREVIATION.fullmatch(token.group(1).rsplit("(", 1)[-1]):
                continue
            while cursor < match.start() and block[cursor].isspace():
                cursor += 1
            if cursor < match.start():
                (line_a, start), (line_b, end) = position(block_start + cursor), position(block_start + match.end() - 1)
                out.append((block[cursor:match.end()], line_a, start, line_b, end + 1))
            cursor = match.end()
        first = number + 1
    return out


def _quote_sentences(row: Evidence, reading=None) -> list[tuple[str, str, bool, int, int, int, int, bool]]:
    """(original, normalized, prose, line, start, line_end, end, bullet) for quotable positions.

    For a page, positions are in `reading.lines` when the page has a column reading (revision 7),
    otherwise in the stored page text. Items touching a row the reading marks uncertain are left out, and
    so are items touching a derived line whose text does not occur in the stored page text.
    """
    if row.locator.kind == "page":
        derived = reading is not None and bool(reading.lines)
        text = "\n".join(reading.lines) if derived else row.text
        uncertain = reading.suspect if reading is not None else frozenset()
        stored = "".join(row.text.split())
        lines = text.split("\n")
        bad = {number for number, line in enumerate(lines)
               if "".join(line.split()) in uncertain or (derived and "".join(line.split()) not in stored)}
        items = sorted([(*item, False) for item in _page_sentences(text)] + [(*item, True) for item in _page_bullets(text)],
                       key=lambda item: (item[1], item[2]))
        return [(original, normalize("NFKC", " ".join(original.split())), True, line, start, line_end, end, bullet)
                for original, line, start, line_end, end, bullet in items
                if not bad.intersection(range(line, line_end + 1))]
    originals = row.text.split("\n")
    out = []
    for original, sentence, prose, number in _sentences(row) or []:
        line = originals[number] if number < len(originals) else ""
        # Unmasked and digit-free sentences occur verbatim in the original line.
        start = line.index(original) if line.count(original) == 1 else -1
        out.append((original, sentence, prose and start >= 0, number, start, number, start + len(original), False))
    return out


def _quotes(row: Evidence, reading=None) -> list[dict]:
    """Every quotable original sentence or bullet of one evidence row, with kind and exact position."""
    found = _quote_sentences(row, reading)
    sentences = [(original, sentence, prose, line) for original, sentence, prose, line, *_ in found]
    usable = [(_bullet_quote(original) if bullet else prose and "…" not in original and _whole_sentence(original))
              and not _excluded(original)
              for original, _, prose, _, _, _, _, bullet in found]
    # A usable bullet replaces the sentences it contains.
    spans = [(item[3], item[5]) for item, ok in zip(found, usable) if ok and item[7]]
    usable = [ok and (item[7] or not any(first <= item[5] and item[3] <= last for first, last in spans))
              for item, ok in zip(found, usable)]
    derived = reading.reader if row.locator.kind == "page" and reading is not None and reading.lines else None
    kinds = ["statement"] * len(sentences)
    linked: dict[int, tuple[int | None, str]] = {}
    for index, (_, sentence, _, _) in enumerate(sentences):
        if usable[index] and _reason(sentence):
            kinds[index] = "reason"
            linked[index] = _condition(sentences, index)
    for end, status in linked.values():
        if status == "supported" and kinds[end] == "statement":
            kinds[end] = "condition"
    items = []
    for index, (original, _, _, number, start, line_end, end, _) in enumerate(found):
        if not usable[index]:
            continue
        item = {"text": original, "kind": kinds[index], "evidence_id": row.evidence_id,
                "version": row.version, "locator": {"kind": row.locator.kind, "number": row.locator.number,
                                                    "printed_label": row.locator.printed_label},
                "line": number, "start": start, "line_end": line_end, "end": end, "reading": derived,
                "condition_status": None, "condition_note": None, "condition": None}
        if index in linked:
            end, status = linked[index]
            item.update(condition_status=status, condition_note=_NOTES.get(status),
                        condition=sentences[end][0] if end is not None else None)
        items.append(item)
    return items


def _overlap(question_words: set[str], text: str) -> int:
    folded = normalize("NFKC", " ".join(text.split())).casefold()
    return sum(1 for word in question_words if word in folded)


def _question_words(question: str) -> set[str]:
    words = tokens(normalize("NFKC", question))
    return {stripped for word in words if len(stripped := _PARTICLE.sub("", word).casefold()) >= 2}


def quote_candidates(sources: list[dict], selected_by_id: dict[str, Evidence], *,
                     named_documents=(), max_reports: int = MAX_REPORTS, question: str = "",
                     preferred_documents=(), required_names=(), readings=None) -> list[dict]:
    """Original reason, condition and statement sentences that a narrative may quote by ID.

    Sentences with masked or visible digits are excluded (U7): their numbers can only be
    delivered as bound facts. More than `max_reports` reports with candidates yields none,
    as in `build`, because the narrative cannot tell which reports were meant.

    Order (revision 6): all pages of `preferred_documents` (published by the subjects the question names)
    before other pages; within each of these two tiers, pages keep their delivered order and every page
    first gets up to MIN_QUOTES_PER_PAGE quotes before any page gets more, so the delivery budget, which
    keeps quotes in this order, cannot be taken by one page or report. Within a page, sentences sharing
    more question words come first, ties in page order. Caps per document and in total are unchanged.
    With `required_names`, only sentences naming one of them as a whole name are candidates.
    `readings(row)` (revision 7) may give a page's column reading; positions then refer to its lines.
    """
    if not 1 <= max_reports <= MAX_REPORTS:
        raise ValueError("at most three reports")
    preferred = frozenset(preferred_documents)
    patterns = [name_pattern(name) for name in required_names]
    words = _question_words(question) if question else set()
    pages: list[tuple[str, list[dict]]] = []
    seen = set()
    for source in sources:
        doc = source["document_id"]
        row = selected_by_id.get(source["evidence_id"])
        if (named_documents and doc not in named_documents) or row is None:
            continue
        if (row.document_id, row.version) != (doc, source["version"]) or row.evidence_id in seen:
            continue
        seen.add(row.evidence_id)
        reading = readings(row) if readings is not None else None
        items = [dict(item, document_id=doc, label=source["label"], marker=source["marker"])
                 for item in _quotes(row, reading)
                 if not patterns or any(names_in(pattern, item["text"]) for pattern in patterns)]
        if words:
            items.sort(key=lambda item: -_overlap(words, item["text"]))
        if items:
            pages.append((doc, items))
    if len({doc for doc, _ in pages}) > max_reports:
        return []
    out: list[dict] = []
    per_document: dict[str, int] = defaultdict(int)
    for tier in ([page for page in pages if page[0] in preferred], [page for page in pages if page[0] not in preferred]):
        taken = [0] * len(tier)
        for share in (MIN_QUOTES_PER_PAGE, None):
            for index, (doc, items) in enumerate(tier):
                stop = len(items) if share is None else min(len(items), share)
                while taken[index] < stop and per_document[doc] < QUOTES_PER_DOCUMENT:
                    out.append(items[taken[index]])
                    taken[index] += 1
                    per_document[doc] += 1
    return out[:QUOTES_TOTAL]


def build(question: str, sources: list[dict], selected_by_id: dict[str, Evidence],
          named_documents: list[str], named_labels: list[str], count: int) -> list[dict]:
    """Keep each answer and citation within the same selected source version and location."""
    topic = _requested_topic(question, named_labels)
    reports = defaultdict(list)
    for source in sources:
        doc = source["document_id"]
        if named_documents and doc not in named_documents:
            continue
        if excerpt := _read(selected_by_id[source["evidence_id"]], topic):
            reports[doc].append({**excerpt, "document_id": doc, "label": source["label"], "marker": source["marker"]})
    items = [options[0] for options in reports.values() if len(options) == 1]
    # With no specific titles, several equally plausible reports cannot establish which were meant.
    return items if len(reports) <= count else []
