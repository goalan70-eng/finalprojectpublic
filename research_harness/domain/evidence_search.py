"""Bounded search helpers. Candidate order never authorizes a fact or a calculation."""
from collections import defaultdict
import re


RANKED_DEPTH = 10
EXPANDED_DEPTH = 50
_COMPARE = re.compile(r"각각|비교|증감|증가율|차이|대비|모두|(?:^|\s)각\s")
_JOIN = r"(?:(?:와|과)\s+|\s+및\s+|,\s*)"
_PERIOD = re.compile(r"(?<!\d)(?:\d{4}년(?:\s*(?:[1-4]분기|상반기|하반기|(?:1[0-2]|0?[1-9])월))?"
                     r"|[1-4]분기|상반기|하반기|(?:1[0-2]|0?[1-9])월)")
_SUBJECTS = re.compile(r"(?P<left>[\w.&-]{2,32})" + _JOIN + r"(?P<right>[\w.&-]{2,32})(?=\s|[?？.]|$)")


def comparison_parts(question):
    """Two search hints, never interpreted as the user's authoritative conditions."""
    question = question.strip()
    if not question or len(question) > 512:
        return ()
    sentences = [s for s in re.split(r"(?<=[?？])\s*(?:(?:또한|또|그리고|한편)\s+)?", question) if s.strip()]
    if len(sentences) == 2 and all(re.search(r"\w", part) for part in sentences):
        return tuple(sentences)
    if len(sentences) != 1 or not _COMPARE.search(question):
        return ()
    periods = list(_PERIOD.finditer(question))
    if len(periods) == 2:
        left, right = periods
        if not re.fullmatch(_JOIN, question[left.end():right.start()]):
            return ()
        a, b = left[0], right[0]
        if a.endswith("년") != b.endswith("년") or a[-1] != b[-1]:
            return ()
        if re.match(r"\d{4}년", a) and not re.match(r"\d{4}년", b):
            b = a[:5] + " " + b
        if "".join(a.split()) == "".join(b.split()):
            return ()
        return tuple(question[:left.start()] + part + question[right.end():] for part in (a, b))
    if len(periods) > 2:
        return ()
    pairs = list(_SUBJECTS.finditer(question))
    if len(pairs) != 1 or len(re.findall(_JOIN, question)) != 1:
        return ()
    pair, = pairs
    left, right = pair["left"], pair["right"]
    # Do not cut a Korean noun ending in 과 (성과, 결과, 효과, ...).
    if pair[0][len(left):].startswith("과") and left.endswith(("성", "결", "효", "평", "통", "학", "외", "내")):
        return ()
    if right.endswith(("의", "를", "을")) and len(right) > 2:
        left += right[-1]
    if left == right:
        return ()
    return tuple(question[:pair.start()] + part + question[pair.end():] for part in (left, right))


def expand(ranked, allowed):
    """Yield extra candidates lazily, without inheriting any facts across pages."""
    allowed_by_id = {row.evidence_id: row for row in allowed}
    head = [row for row in ranked[:RANKED_DEPTH] if allowed_by_id.get(row.evidence_id) == row]
    seen = {row.evidence_id for row in head}
    neighbours = defaultdict(list)
    for row in allowed:
        if row.locator.kind == "page":
            neighbours[row.document_id, row.version, row.locator.number].append(row)
    adjacent = []
    for row in head[:5]:
        if row.locator.kind != "page":
            continue
        for n in (row.locator.number - 1, row.locator.number + 1):
            adjacent.extend(neighbours.get((row.document_id, row.version, n), ()))
    for stage, candidates in (("adjacent", adjacent), ("top20", ranked[RANKED_DEPTH:20]),
                              ("top50", ranked[20:EXPANDED_DEPTH])):
        fresh = []
        for row in candidates:
            if row.evidence_id not in seen and allowed_by_id.get(row.evidence_id) == row:
                seen.add(row.evidence_id)
                fresh.append(row)
        if fresh:
            yield stage, fresh


def include_sources(hits, packet, limit):
    """Preserve three leading hits. Give remaining slots to verified answer sources."""
    first = hits[:limit]
    if limit <= 3 or len(hits) <= limit or packet.get("status") != "answered":
        return first
    markers = {fact["marker"] for fact in packet.get("facts", ()) if fact.get("marker")}
    markers.update(item["marker"] for item in packet.get("observations", ()) if item.get("marker"))
    ids = {item["evidence_id"] for item in packet.get("sources", ())
           if item.get("marker") in markers or item.get("found_by") == "source_quote"}
    if not ids or ids <= {row.evidence_id for row, _ in first}:
        return first
    # No fabricated score or citation for a neighbouring page outside the ranking.
    rest = sorted(hits[3:], key=lambda pair: pair[0].evidence_id not in ids)
    return hits[:3] + rest[:limit - 3]
