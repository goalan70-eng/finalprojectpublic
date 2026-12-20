"""Literal library filtering. Only already authorized, displayable rows enter this module."""
from collections import defaultdict
import re
from unicodedata import normalize

from .domain.navigation import PARTICLE
from .public_excerpt import evidence_excerpt
from .report_extracts import _clip


_NUMBER = re.compile(r"([+-]?)(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?")
_UNIT = re.compile(r"(?:조|억|만|천|백만)?원|대|건|명|개|톤|시간|년|월|일|분기|%p?|kg|km|mm|ml|kwh")
_SENTENCE = re.compile(r"[\r\n]+|(?<=[.!?。])\s+")


def _fold(text):
    return normalize("NFKC", text).casefold().replace("−", "-")


def _term(word):
    # Support both the literal query and a Korean inflection. Keep short nouns like 사과 intact.
    stem = PARTICLE.sub("", word)
    if len(stem) >= 2 and (re.search("[가-힣]", stem) or stem[0].isdigit()):
        word = stem
    number = _NUMBER.match(word)
    if not number:
        prefix = r"(?<![a-z0-9])" if re.match(r"[a-z]+[가-힣]", word) else ""
        return re.compile(prefix + re.escape(word))
    sign, whole, fraction = number.groups()
    digits = whole.replace(",", "")
    grouped = re.sub(r"(?<=\d)(?=(?:\d{3})+$)", ",", digits)
    integer = digits if digits == grouped else f"(?:{digits}|{grouped})"
    literal = re.escape(sign) + integer + re.escape(fraction or "")
    # Do not find 419 inside 1,419, 4190 or 419.5.
    suffix = word[number.end():]
    pattern = r"(?<!\d)(?<!\d[.,])" + literal + r"(?!\d|[.,]\d)"
    if suffix:
        if suffix in ("억원", "만원", "조원", "천원", "백만원"):
            pattern += r"[ \t]*" + suffix[:-1] + r"[ \t]*원"
        else:
            pattern += r"[ \t]*" + re.escape(suffix)
        if suffix == "%":
            pattern += r"(?!p)"
    return re.compile(pattern)


def _patterns(question):
    text = re.sub(r"(?<=\d)\s*(백만|[천만억조])\s+원", r"\1원", _fold(question))
    words = []
    for token in text.split():
        word = token.strip("()[]{}!,?;:\"'")
        if not word:
            continue
        if words and _NUMBER.fullmatch(words[-1]) and _UNIT.fullmatch(PARTICLE.sub("", word)):
            words[-1] += word
        else:
            words.append(word)
    return [_term(w) for w in dict.fromkeys(words)]


def _ranges(text, patterns):
    """Offsets refer to original Unicode code points, including compatibility characters."""
    folded = _fold(text)
    positions = set()
    for pattern in patterns:
        for match in pattern.finditer(folded):
            positions.update(range(*match.span()))
    if len(folded) != len(text):
        # Only short titles and clipped previews need offset conversion.
        boundaries = [len(_fold(text[:i])) for i in range(len(text)+1)]
        positions = {i for i, (a, b) in enumerate(zip(boundaries, boundaries[1:]))
                     if any(j in positions for j in range(a, b))}
    spans = []
    for i in sorted(positions):
        if spans and spans[-1][1] == i:
            spans[-1][1] += 1
        else:
            spans.append([i, i+1])
    return spans


def _preview(row, patterns):
    # Never use raw flattened table numbers for display. A hidden value can still
    # locate the original page but must not appear in a snippet or its offsets.
    visible, notice = evidence_excerpt(row)
    best, score, start = "", 0, 0
    for sentence in _SENTENCE.split(visible):
        folded = _fold(sentence)
        hits = [m.start() for p in patterns if (m := p.search(folded))]
        if len(hits) > score:
            best, score, start = sentence, len(hits), min(hits)
            if score == len(patterns):
                break
    if not score and notice:
        # Keep the surrounding words from the corresponding projected line.
        for raw, public in zip(row.text.split("\n"), visible.split("\n")):
            if raw != public and any(p.search(_fold(raw)) for p in patterns):
                best, start = public, max(0, public.find("…"))
                break
    snippet = _clip(best, 160, start)
    return dict(preview=snippet, highlights=_ranges(snippet, patterns),
                notice=notice if "…" in best else None)


def search(rows, question, labels, offset=0):
    """One result per document. Each term must match its title or the same location."""
    patterns = _patterns(question)
    if not patterns:
        return []
    documents = defaultdict(list)
    for row in rows:
        documents[row.document_id].append(row)
    results = []
    for doc, pages in documents.items():
        title = labels.get(doc, "")
        folded = _fold(title)
        in_title = [p for p in patterns if p.search(folded)]
        missing = [p for p in patterns if p not in in_title]
        hits = {}
        for row in pages:
            text = _fold(row.text)
            if any(not p.search(text) for p in missing):
                continue
            count = len(missing) + sum(bool(p.search(text)) for p in in_title)
            if not count:
                continue
            place = (row.locator.kind, row.locator.number)
            if place not in hits or count > hits[place][0]:
                hits[place] = (count, row)
        if not hits and (missing or offset):
            continue
        info = dict(title_highlights=_ranges(title, patterns), match_count=len(hits), match_index=offset)
        if hits:
            if offset >= len(hits):
                continue
            ordered = sorted(hits.values(), key=lambda pair: (-pair[0], pair[1].locator.number, pair[1].evidence_id))
            row = ordered[offset][1]
            info.update(_preview(row, patterns))
        else:
            row = pages[0]  # title only, for the same access/version recheck
        results.append((row, info))
    return results
