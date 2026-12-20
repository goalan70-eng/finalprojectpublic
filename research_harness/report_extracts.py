"""Select short passages from an already authorized report, preserving source locations."""

from collections import Counter
import math
import re

from . import dense
from .domain.adjudication import visible_evidence
from .public_excerpt import evidence_excerpt, without_unbound_numbers
from .retrieval import score_terms


_BREAK = re.compile(r"[\r\n]+|(?<=[.!?。])\s+")
_WORDS = re.compile(r"[^\W\d_]{2,}")
_HIGHLIGHT = re.compile(r"요약|결론|핵심|시사점|전망|summary|conclusion|outlook", re.I)
_SKIP = re.compile(r"^(?:목차|contents|copyright|all rights reserved|page\s+\d+)\b", re.I)
_YEAR = re.compile(r"(?<!\d)(?:19|20)\d{2}(?!\d)")


def _clip(line, limit, first=0):
    if len(line) <= limit:
        return line
    start = max(0, min(first - limit // 3, len(line) - limit + 1))
    end = start + limit - int(start > 0)
    if end < len(line):
        end -= 1
    # Do not turn a truncated value into a different number.
    numeric = "0123456789,."
    if start and line[start - 1] in numeric:
        while start < end and line[start] in numeric:
            start += 1
    if end < len(line) and line[end] in numeric:
        while end > start and line[end - 1] in numeric:
            end -= 1
    return ("…" if start else "") + line[start:end].strip() + ("…" if end < len(line) else "")


def search_excerpt(row, question, limit):
    """Show the matching passage on the authorized page, which can start well past its header."""
    text, notice = evidence_excerpt(row)
    terms = {term for term in score_terms(question) if len(term) > 1}
    lines = [" ".join(line.split()) for line in _BREAK.split(text) if line.strip()]
    if not lines:
        return "", notice

    def relevance(line):
        normalized = line.casefold()
        return sum(term in normalized for term in terms), line != (row.native or {}).get("heading")

    line = max(lines, key=relevance)
    normalized = line.casefold()
    first = min((normalized.index(term) for term in terms if term in normalized), default=0)
    return _clip(line, limit, first), notice


def key_passages(rows, focus="", *, limit=3, numeric=False, rank_pages=False, fusion=None, sparse_rank=None):
    """Prefer requested terms and main findings, then vocabulary shared across the report.

    Keep only a few candidates per location, and prefer coverage over repeated headers.
    For the AI reader, rank_pages returns distinct pages in relevance order.
    No invented connective text, inferred values or extrapolation beyond processed text.
    """
    terms = set(_WORDS.findall(focus.casefold()))
    years = set(_YEAR.findall(focus))
    ordered_rows = sorted(map(visible_evidence, rows), key=lambda item: item.locator.number)
    locations = Counter()
    candidates = []
    seen = set()
    for row in ordered_rows:
        text, notice = evidence_excerpt(row)
        local = []
        words_here = set()
        for part in _BREAK.split(text):
            line = " ".join(part.split())
            if len(line) < 9 or _SKIP.match(line) or line == (row.native or {}).get("heading"):
                continue
            excerpt = _clip(line, 320)
            # Only count values already visible in the safe excerpt. Periods and
            # locator labels alone are not quantitative findings.
            if numeric and not without_unbound_numbers(excerpt)[1]:
                continue
            key = excerpt.casefold()
            if years and years.isdisjoint(_YEAR.findall(key)):
                continue
            words = set(_WORDS.findall(key))
            if not words:
                continue
            words_here.update(words)
            if key in seen:
                continue
            seen.add(key)
            matches = sum(term in key for term in terms)
            if terms and not matches:
                continue
            score = matches * 8 + 2 * bool(_HIGHLIGHT.search(line)) + min(len(words), 12) / 6
            score += int(line.endswith((".", "!", "?", "。")))
            local.append((score, words, row, excerpt, notice))
        locations.update(words_here)
        candidates.extend(sorted(local, key=lambda entry: -entry[0])[:4])

    if not candidates and terms and (fusion is not None or sparse_rank is not None) and ordered_rows:
        # Cross-lingual fallback: rank only the already-authorized rows by stored page vectors.
        try:
            vectors = [] if sparse_rank is not None else fusion.lookup([dense.row_key(row) for row in ordered_rows])
            if sparse_rank is not None:
                hits = sparse_rank(ordered_rows, focus) or []
                ranked_rows = [(score, row) for row, score in hits]
            elif any(vec is not None for vec in vectors):
                q_vec = fusion.query(focus)
                ranked_rows = sorted(
                    ((math.sumprod(vec, q_vec), row) for row, vec in zip(ordered_rows, vectors, strict=True)
                     if vec is not None),
                    key=lambda pair: (-pair[0], pair[1].locator.number),
                )
            else:
                ranked_rows = []
        except Exception:  # noqa: BLE001 - busy or unavailable ranker falls back cleanly
            ranked_rows = []
        seen_sem = set()
        for sim, row in ranked_rows:
            if sim <= 0.0:
                continue
            text, notice = evidence_excerpt(row)
            local = []
            for part in _BREAK.split(text):
                line = " ".join(part.split())
                if len(line) < 9 or _SKIP.match(line) or line == (row.native or {}).get("heading"):
                    continue
                excerpt = _clip(line, 320)
                if numeric and not without_unbound_numbers(excerpt)[1]:
                    continue
                key = excerpt.casefold()
                if years and years.isdisjoint(_YEAR.findall(key)):
                    continue
                words = set(_WORDS.findall(key))
                if not words or key in seen_sem:
                    continue
                seen_sem.add(key)
                score = sim * 12 + 2 * bool(_HIGHLIGHT.search(line)) + min(len(words), 12) / 6
                score += int(line.endswith((".", "!", "?", "。")))
                local.append((score, words, row, excerpt, notice))
            candidates.extend(sorted(local, key=lambda entry: -entry[0])[:2])
            if len(candidates) >= limit * 6:
                break

    def score(entry):
        weight, words = entry[:2]
        return weight + sum(locations[word] > 1 for word in words) / len(words)

    chosen = []
    while candidates and len(chosen) < limit:
        best = max(candidates, key=score)
        _, words, row, excerpt, notice = best
        chosen.append((row, excerpt, notice))
        candidates = [(weight - (other.evidence_id == row.evidence_id), tokens, other, quote, note)
                      for weight, tokens, other, quote, note in candidates
                      if (not rank_pages or other.evidence_id != row.evidence_id)
                      and quote != excerpt and (len(words & tokens) / len(words | tokens) < .8
                                               or re.findall(r"\d+", quote) != re.findall(r"\d+", excerpt))]
    return chosen if rank_pages else sorted(chosen, key=lambda item: item[0].locator.number)
