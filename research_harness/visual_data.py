"""Region-local text recovery for Korean data requests in detailed PDF search."""
import re

from . import retrieval
from .visual_context import CAPTION, blocked, chunk, cover_x, in_area, vertical

# Only remove a terminal request. Preserve the indicator, time, unit and scope.
_REQUEST = re.compile(
    r"\s+(?:(?:관련\s+)?(?:자료|부분|내용)(?:을|를|이|가|은|는)?\s+)?"
    r"(?:(?:찾아|보여|알려)\s*(?:줘|주세요)|(?:보고|알고|확인하고)\s*싶(?:어|어요|습니다)"
    r"|어디(?:에|서)?\s*(?:있|나오|나와|볼\s*수\s*있|확인할\s*수\s*있)(?:어|어요|나요|지|을까)?"
    r"|있(?:어|어요|나요))\s*[?!.]*\s*$"
)


def topic(question):
    """Return a shorter retrieval query only when it still names a subject."""
    brief = _REQUEST.sub("", question).strip()
    if brief != question.strip() and len(set(re.findall(r"[가-힣]{2,}", brief))) >= 2:
        return brief
    return None


def _native_rows(lines):
    # Some PDF producers emit one native text run per word, even for headings.
    native = sorted((line for line in lines if line.get("source", "native") == "native"
                     and line["text"].strip()), key=lambda l: (l["bbox"][1], l["bbox"][0]))
    row = []
    for line in native:
        x, y, right, low = line["bbox"]
        if row:
            _, top, _, bottom = row[0]["bbox"]
            if min(bottom, low) - max(top, y) < .5 * max(low-y, bottom-top):
                yield sorted(row, key=lambda l: l["bbox"][0])
                row = []
        row.append(line)
    if row:
        yield sorted(row, key=lambda l: l["bbox"][0])


def _fragments(row):
    group = []
    for line in row:
        x, y, right, low = line["bbox"]
        if group:
            gap = x - group[-1]["bbox"][2]
            if gap < -.002 or gap > min(.026, 1.6 * (low-y)):
                yield group
                group = []
        group.append(line)
    yield group


def nearby_words(lines, areas, page):
    """Collect short native fragments only when a single region owns the line."""
    results = [[] for _ in areas]
    for row in _native_rows(lines):
        for parts in _fragments(row):
            if any(len(p["text"]) >= 25 for p in parts):
                continue
            item = chunk("body", parts, page)
            text, box = item["text"], item["bbox"]
            if (not retrieval.HANGUL.search(text) or CAPTION.match(text)
                    or len(re.findall(r"[가-힣]{2,}", text)) < 2
                    or any(in_area(box, area) >= .22 for area in areas)):
                continue
            owners = [(vertical(box, a)[0], i) for i, a in enumerate(areas)
                      if cover_x(a, box) >= .57 and vertical(box, a)[0] <= .055
                      and min(a[2], box[2]) - max(a[0], box[0]) >= .65 * (box[2] - box[0])
                      and not blocked(box, a, areas)]
            # A line spanning two panels cannot disambiguate the panels,
            # even if only one of them would pass the width check.
            if len(owners) == 1 and not any(
                    j != owners[0][1] and cover_x(a, box) >= .25
                    and vertical(box, a)[0] <= .055 for j, a in enumerate(areas)):
                gap, i = owners[0]
                results[i].append((gap, item))
    return [[item for _, item in sorted(items, key=lambda v: v[0])[:4]] for items in results]
