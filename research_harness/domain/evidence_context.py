"""Retain a directly supported briefing passage at its authorized original location."""

import re

from ..public_excerpt import without_unbound_numbers
from ..retrieval import tokens
from . import readers


_SCRIPT = re.compile(r"script|발표 스크립트|발표 대본", re.IGNORECASE)
_OVERVIEW = re.compile(r"introduction|overview|summary|개요|요약|서론", re.IGNORECASE)
_EXPLICIT_SCOPE = re.compile(
    r"(?:\d+\s*(?:쪽|페이지|슬라이드)|\b(?:page|slide)\s*\d+|"
    r"(?:실적|확정|전망|예측|계획|원문)\s*(?:만|외)|제외|\bonly\b|\bexclude\b)", re.IGNORECASE,
)
_END = re.compile(r"[.!?。．][)）”\"']?$")
_MAX_PASSAGE = 1400


def _passage(row, *, script=False):
    lines = [line.strip() for line in row.text.splitlines() if line.strip()]
    if not lines:
        return ""
    if script:
        if not _SCRIPT.fullmatch(lines[0]):
            return ""
        if len(lines) > 2 and re.fullmatch(r"\d{1,4}", lines[-1]) and _END.search(lines[-2]):
            lines.pop()
        if len(lines) < 2 or not _END.search(lines[-1]):
            return ""
        passage = "\n".join(lines)
    else:
        if not _OVERVIEW.fullmatch(lines[0]) or len(lines) < 4:
            return ""
        start = next((i for i in (1, 2) if _END.search(lines[i]) and len(tokens(lines[i])) >= 10), None)
        if start is None:
            return ""
        end = start
        while end < len(lines) and _END.search(lines[end]) and len(tokens(lines[end])) >= 10:
            end += 1
        passage = "\n".join(lines[:end])
    return passage if len(passage) <= _MAX_PASSAGE else ""


def _linked(previous, script):
    def phrases(text):
        words = tokens(text)
        return {group for group in zip(words, words[1:], words[2:]) if all(word.isalpha() for word in group)}

    shared = phrases(previous) & phrases(script)
    return any(set(first).isdisjoint(second) for first in shared for second in shared)


def _set_excerpt(source, passage):
    text, notice = without_unbound_numbers(passage)
    source["excerpt"] = text
    if notice:
        source["excerpt_notice"] = notice


def preserve(packet, question, allowed, read_context, *, max_sources):
    """Enrich existing references and add at most one explicitly linked next page."""
    if packet["status"] != "partial" or _EXPLICIT_SCOPE.search(question):
        return
    pages = {(row.document_id, row.version, row.locator.number): row for row in allowed if row.locator.kind == "page"}
    cited = {(ref["document_id"], ref["version"], ref["locator"]["number"]) for ref in packet["sources"]
             if ref["locator"]["kind"] == "page"}
    next_page = None
    for source in reversed(packet["sources"]):
        if source["locator"]["kind"] != "page":
            continue
        identity = (source["document_id"], source["version"], source["locator"]["number"])
        previous = pages.get(identity)
        if previous is None or previous.evidence_id != source["evidence_id"] or not (passage := _passage(previous)):
            continue
        if source.get("found_by") == "briefing_context" and not source["excerpt"]:
            read_context(previous)
            _set_excerpt(source, passage)
        if next_page is not None or len(packet["sources"]) >= max_sources:
            continue
        successor = (*identity[:2], identity[2] + 1)
        candidate = pages.get(successor)
        if (successor not in cited and candidate is not None and (script := _passage(candidate, script=True))
                and _linked(passage, script)):
            next_page = candidate, source["label"], script
    if next_page is None:
        return
    candidate, label, passage = next_page
    row = read_context(candidate)
    marker = f"S{len(packet['sources']) + 1}"
    reference = dict(marker=marker, evidence_id=row.evidence_id, document_id=row.document_id,
                     version=row.version, locator=readers.locator_of(row), label=label,
                     found_by="adjacent_source_script", context_only=True)
    _set_excerpt(reference, passage)
    packet["sources"].append(reference)
    packet["limitations"].append({"status": "source_context",
                                  "note": f"같은 판본의 다음 쪽 발표 대본 [{marker}]을 확인할 수 있습니다."})
