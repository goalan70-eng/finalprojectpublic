"""Native PDF mentions for inspecting a result after retrieval, never for ranking."""
from collections import defaultdict
import re

from . import retrieval
from .visual_context import CAPTION_PREFIX, chunk, HEADING
from .visual_index import Context
from .visual_references import REFERENCE, _LIST, _PREDICATE, _native_rows

# Split at sentence endings, but preserve abbreviations in figure labels and decimals.
_END = re.compile(r"(?<!\bFig)(?<!\bEq)(?<!\bet al)[.!?。！？](?=\s|$)", re.I)
_GENERIC = frozenset("""
    fig figure figures chart charts table tables graph graphs image diagram data results result
    shows show shown showing using based this that for from are with and the was were which
    관련 결과 연구 대상 자료 데이터 어떤 필요 필요해 있는 있는지 비교 비교한 비교하는
    정리한 나타낸 보여주는 나타내는 설명하는 방법 따른 통해 이용한 대한 찾고 구조 그림
    그래프 사진 차트 모형 도식 흐름도 구조도 도표 확인 정리 보고서 질문 알려줘
""".split())


def _terms(text, ignored):
    words = set()
    for word in retrieval.tokens(REFERENCE.sub(" ", text)):
        stem = next(iter(retrieval.stems(word)), word)
        if (len(stem) >= 2 and not stem.isdecimal() and stem not in ignored
                and stem not in _GENERIC and word not in _GENERIC):
            words.add(stem)
    return words


def matching_note(notes, question, ignored):
    """Return one matching passage with literal word/particle matches only."""
    terms = _terms(question, ignored)
    best = None
    for note in notes:
        common = terms & _terms(note.text, ignored)
        if common and (not best or len(common) > len(best["terms"])):
            best = {**note.provenance(), "terms": sorted(common)}
    return best


def _window(rows, index):
    """Join at most one adjacent line per side, within the same column."""
    x, y, right, bottom = rows[index]["bbox"]
    height = bottom - y
    window = [rows[index]]
    for direction in (-1, 1):
        for j in range(index + direction, index + 9 * direction, direction):
            if not 0 <= j < len(rows):
                break
            other = rows[j]
            a, b, c, d = other["bbox"]
            gap = b - bottom if direction > 0 else y - d
            if gap > min(.014, height):
                break
            if min(c, right) <= max(a, x):
                continue
            if (gap >= -.002 and abs(a-x) <= .02 and .7*height <= d-b <= 1.35*height
                    and not HEADING.search(other["text"])):
                if direction < 0:
                    window.insert(0, other)
                else:
                    window.append(other)
            break
    return window


def _mention(rows, index, page, key_for):
    window = _window(rows, index)
    text = " ".join(row["text"] for row in window)
    spans, pos = [], 0
    for row in window:
        spans.append((pos, pos + len(row["text"]), row))
        pos += len(row["text"]) + 1
    start = 0
    for end in [m.end() for m in _END.finditer(text)] + [len(text)]:
        segment = text[start:end]
        offset = start + len(segment) - len(segment.lstrip())
        parts = [row for a, b, row in spans if a < end and b > start]
        start = end
        if not any(row is rows[index] for row in parts):
            continue
        sentence = segment.strip()
        refs = list(REFERENCE.finditer(sentence))
        if len(refs) != 1 or len(sentence) > 600:
            continue
        ref = refs[0]
        if not any(a <= offset + ref.start() < b and row is rows[index] for a, b, row in spans):
            continue
        before = sentence[:ref.start()].strip(" \t<([")
        after = sentence[ref.end():]
        # A trailing label after a comma can introduce an explanation on
        # another line. Do not borrow the preceding clause as its subject.
        if (not re.search(r"[가-힣A-Za-z]", after)
                and not re.search(r"(?:\b(?:in|see|from|of)\s*|[\[(]\s*)$", sentence[:ref.start()], re.I)):
            continue
        if re.search(r"(?<!\w)([가-힣]{2,})\s+\1(?!\w)", sentence):
            continue
        if (_LIST.match(after) or (not before and not _PREDICATE.match(after))
                or re.match(r"\s*(?:개|장)(?:\s|[이가을를은는]|$)", after)
                or len(re.findall(r"[가-힣A-Za-z]", before + after)) < 5):
            continue
        body = chunk("body", parts, page)
        body["text"] = sentence
        body["spans"] = [{"bbox": row["bbox"], "source": "native"} for row in parts]
        yield key_for(ref), Context.from_json(body, page)


def collect(regions, lines, boxes, page, key_for):
    """Store small, page-local excerpts separately from every searchable region."""
    owners, areas = defaultdict(set), list(boxes)
    ambiguous = set()
    for i, region in enumerate(regions):
        captions = [p for p in region.context if p.kind == "caption"]
        if region.caption_detail:
            captions.append(region.caption_detail)
        areas.extend(c.bbox for c in captions)
        keys = {key_for(m) for c in captions if c.source == "native"
                and (m := REFERENCE.match(c.text.lstrip(CAPTION_PREFIX)))}
        if len(keys) != 1:
            ambiguous.update(keys)
        for key in keys:
            owners[key].add(i)
    unique = {k: next(iter(ids)) for k, ids in owners.items() if len(ids) == 1 and k not in ambiguous}
    if not unique:
        return ()
    rows = [chunk("body", words, page) for words in _native_rows(lines, areas)
            if sum(len(w["text"]) + 1 for w in words) <= 601]
    notes = [[] for _ in regions]
    for index, row in enumerate(rows):
        if not REFERENCE.search(row["text"]):
            continue
        for key, note in _mention(rows, index, page, key_for):
            if key not in unique:
                continue
            target = notes[unique[key]]
            if len(target) < 3 and not any(n.text == note.text for n in target):
                target.append(note)
    return tuple(tuple(group) for group in notes)
