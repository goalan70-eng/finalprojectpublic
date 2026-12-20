"""Choose a unique chart page from authorized PDF evidence without asking a model."""
from dataclasses import dataclass
import re
import unicodedata

from .reading_pages import loose_numbers
from .visual_context import CAPTION_PREFIX

_CHART = r"(?:그림|도표|도판|(?:막대|선|원)?그래프|차트|\b(?:figure|fig\.?|chart|graph)(?![a-z]))"
_MENTION = re.compile(_CHART, re.I)
_NUMBERED = re.compile(
    _CHART + r"[ \t]*(?:제|#|No\.?)?[ \t]*(?:[(\[])?"
    r"(?P<id>[A-Z]?\d+(?:[.-]\d+)*[a-z]?|[IVXLCDM]+)(?![a-z0-9]|[./-]\d)"
    r"(?:호|번)?(?:[)\]](?=[가-힣]))?", re.I)
_UNRESOLVED_LABEL = re.compile(
    r"\s*(?:제|#|No\.?|[([〈<]|\d|(?:[A-Z]+|[a-z])(?![a-zA-Z])|\S{1,6}\s*번째)|\s+[가-힣](?=의|에서|[.():\]]|$)")
_PANEL_OR_RANGE = re.compile(r"\s*(?:\([a-z0-9]+\)|[–—−~-]\s*(?:\d|[a-z](?![a-z])))", re.I)
_PAGE = re.compile(r"(?<!\d)(\d+)\s*(?:쪽|페이지)|\b(?:p\.|page|페이지)\s*(\d+)(?!\d)", re.I)
_PAGE_RANGE = re.compile(r"\d+\s*(?:[–—−~,/-]|과|와|및)\s*\d+\s*(?:쪽|페이지)")
_LOOKUP = re.compile(
    r"수치|얼마|몇|값|비율|비중|점유율|증감|변화율|퍼센트|비교|읽어|판독|추세|추이|흐름|정점|최대|최소|"
    r"각각|범례|막대|선의 색|단위|순위|최[저고]|가장|[가-힣][량률액수]|매출|이익|"
    r"\b(?:values?|rates?|share|percent\w*|how (?:many|much)|read|compare|trend|legend|highest|lowest)\b", re.I)
_OTHER_TASK = re.compile(
    r"(?<![가-힣])표(?:\s|\d|에|의|로|를)|데이터\s*표|본문|요약|어디|몇\s*(?:쪽|페이지)|만들|그려|"
    r"(?:문서|보고서|위치|페이지|쪽)(?:을|를)?\s*찾|"
    r"(?:그래프|차트|그림)(?:로|으로|[은는]? *없이| *말고)|직전|앞서|이전 답|지난 답|"
    r"\b(?:tables?|summari[zs]e|instead|without|previous answer|draw|create|generate)\b", re.I)
_CONTEXT = re.compile(
    r"그럼|그러면|그렇다면|그\s*중|같은|방금|(?:^|\s)(?:그|위|해당|다음|이전)\s+|"
    r"\b(?:same|previous|those|that one|next one)\b", re.I)
_REFERENCE = re.compile(
    r"^(?:[\])）〉》】]?(?:은|는|이 |가 |의 |에서|을 |를 )|참조|참고|shows?\b|illustrates?\b|presents?\b|depicts?\b|"
    r"(?:and\b|or\b|[,;·]|과|와)\s*(?:\d|table\b|표|" + _CHART + r")|[)）][.。]?$)", re.I)
_FIGURE_INDEX = re.compile(
    r"(?:list\s+of\s+(?:figures|charts|graphs)|(?:그림|도표|그래프)\s*(?:목차|목록|차례))\s*[:.]?", re.I)
_CONTENTS = re.compile(r"(?:(?:table of )?contents|figures|charts|graphs|목\s*차|차\s*례)\s*[:.]?", re.I)
_LEADER = re.compile(r"(?:\.[ \t]*){3,}|…{2,}")


@dataclass(frozen=True)
class GraphRequest:
    number: str | None
    page: int | None


def _describes_figure(question, label, other):
    """A chart type or a unit instruction may refer back to one numbered figure."""
    if not label or not other[0].endswith(("그래프", "차트")):
        return False
    between = question[label.end():other.start()]
    tail = question[other.end():]
    return bool((re.fullmatch(r"의\s*(?:[\w-]{1,12}\s*)?", between) and re.match(r"에서|의|에\s", tail))
                or (between.startswith("에서") and re.match(r"(?:에\s*표시|의?\s*단위)", tail)))


def graph_request(question: str, *, has_history=False) -> GraphRequest | None:
    # The image reader gets just one page and the current question. Keep dependent turns in chat.
    question = unicodedata.normalize("NFKC", question)
    if has_history and _CONTEXT.search(question):
        return None
    mentions = list(_MENTION.finditer(question))
    if not mentions or _OTHER_TASK.search(question) or not _LOOKUP.search(question):
        return None
    mention = mentions[0]
    label = _NUMBERED.match(question, mention.start())
    if len(mentions) > 1 and (len(mentions) != 2 or not _describes_figure(question, label, mentions[1])):
        return None
    if _PAGE_RANGE.search(question) or re.search(r"(?:번째|째|번)\s*$", question[:mention.start()]):
        return None
    # A requested but unsupported identifier must not silently turn into
    # an unnumbered request for whichever other page has a recognizable chart.
    if not label and _UNRESOLVED_LABEL.match(question[mention.end():]):
        return None
    if label and _PANEL_OR_RANGE.match(question[label.end():]):
        return None
    pages = {int(a or b) for a, b in _PAGE.findall(question)}
    if len(pages) > 1:
        return None
    if label and re.match(r"\s*(?:과|와|및|,|/|~|&|and\b)\s*(?:\d+(?!\d|년|월|분기)|[IVXLCDM]+\b)",
                          question[label.end():], re.I):
        return None
    return GraphRequest(label["id"].lower() if label else None, next(iter(pages), None))


_TITLE_SEPARATOR = re.compile(r"\s*([.:\]〉》】)>])\s*(?=\S)")
_CROSS_REFERENCE = re.compile(r"\b(?:see(?: also)?|cf\.?|refer to|compare(?:d)? (?:with|to)|and|or)\s*$", re.I)


def _adjacent_captions(line, first):
    """PDF extraction can join parallel headings. Suggest the page only for manual viewing."""
    separator = _TITLE_SEPARATOR.match(line, first.end())
    if not separator:
        return
    start = separator.end()
    for label in _NUMBERED.finditer(line, start):
        stop = _TITLE_SEPARATOR.match(line, label.end())
        if not stop or stop[1] != separator[1]:
            continue
        title = line[start:label.start()].rstrip(CAPTION_PREFIX)
        start = stop.end()
        if title and not _CROSS_REFERENCE.search(title):
            yield label["id"].lower()


def _page_captions(text: str, *, adjacent=False) -> set[str] | None:
    """None denotes a list page. An empty set can still be an unnumbered chart."""
    numbers = set()
    contents = False
    leaders = 0
    for raw in text.splitlines():
        line = unicodedata.normalize("NFKC", raw.strip())
        if _FIGURE_INDEX.fullmatch(line):
            return None
        if _CONTENTS.fullmatch(line):
            contents = True
        if _LEADER.search(line):
            leaders += 1
            continue
        heading = line.lstrip(CAPTION_PREFIX)
        match = _NUMBERED.match(heading)
        if match:
            suffix = heading[match.end():].lstrip()
            if not _REFERENCE.match(suffix) and not _PANEL_OR_RANGE.match(suffix):
                numbers.add(match["id"].lower())
                if adjacent:
                    numbers.update(_adjacent_captions(heading, match))
    # A wrapped title can have the dots and page number on a separate line.
    if (contents and (len(numbers) > 1 or leaders)) or (len(numbers) > 1 and leaders > 1):
        return None
    return numbers


def choose_graph(request: GraphRequest, rows):
    """Uncertain or multiple pages fall through to the usual scoped reader."""
    target = None
    for row in rows:
        if row.locator.kind != "page" or (request.page is not None and row.locator.number != request.page):
            continue
        numbers = _page_captions(row.text)
        if numbers is None:
            continue
        if request.number:
            if request.number not in numbers:
                continue
        elif not numbers:
            if not (loose_numbers(row.text) >= 6 or (row.native or {}).get("pdf_labelled_bars")
                    or (request.page and _MENTION.search(row.text))):
                continue
        if target is not None:
            return None
        target = row
    return target


def requested_locations(question):
    question = unicodedata.normalize("NFKC", question)
    return ({m["id"].lower() for m in _NUMBERED.finditer(question)},
            {int(a or b) for a, b in _PAGE.findall(question)})


def requested_pdf_page(question):
    """A physical PDF page, never an inferred figure, printed page, range, or exclusion."""
    text = unicodedata.normalize("NFKC", question)
    if (not re.search(r"\bPDF\s*(?:page\s*|p\.\s*)?\d+", text, re.I) or _PAGE_RANGE.search(text)
            or re.search(r"목차|인쇄|제외|말고|빼고|아닌|printed|except|instead", text, re.I)):
        return None
    _, pages = requested_locations(text)
    return next(iter(pages)) if len(pages) == 1 else None


def office_locations(question):
    targets = set()
    for kind, label in (("slide", r"슬라이드|slide"), ("section", r"절|section")):
        for a, b in re.findall(rf"(?<!\d)(\d+)\s*(?:번\s*)?(?:{label})|(?:{label})\s+(\d+)", question, re.I):
            targets.add((kind, int(a or b)))
    return targets


def figure_labels(text):
    """Short lines next to detached axis values, or an actual numbered caption."""
    axes = loose_numbers(text) >= 6
    for raw in text.splitlines():
        line = raw.strip().lstrip(CAPTION_PREFIX)
        if label := _NUMBERED.match(line):
            rest = line[label.end():].strip()
            if not _REFERENCE.match(rest) and not _PANEL_OR_RANGE.match(rest):
                yield rest
        elif axes and 0 < len(line) <= 80:
            yield line


def matching_pages(question, rows, *, topical=False, table_caption=None):
    """Keep multiple possible chart locations for a person to inspect. Never choose an AI target here."""
    from .reading_pages import is_tabular_or_visual_page
    numbers, pages = requested_locations(question)
    positions = office_locations(question)
    for row in rows:
        if positions and (row.locator.kind, row.locator.number) not in positions:
            continue
        if pages and (row.locator.kind != "page" or row.locator.number not in pages):
            continue
        captions = _page_captions(row.text, adjacent=bool(numbers))
        if (captions is None and not (pages and not numbers)) or (numbers and not numbers.intersection(captions or ())):
            continue
        if table_caption is not None:
            if table_caption(row.text):
                yield row
        elif captions or pages or positions or (topical and row.text.strip()):
            # A raster chart can leave only its surrounding prose in the index. A topic hit
            # can be offered to the user without certifying the existence of a chart.
            yield row
        elif is_tabular_or_visual_page(row) and (row.native or not row.text.strip() or len(row.text.strip()) >= 40):
            # Very short text alone is not evidence of a visual. Explicit locations still work.
            yield row
