"""Conservative query intent and reranking for the optional live PDF caption index."""
import re

from . import retrieval

# Ignore broad visual words when measuring topic coverage. A type match by
# itself must not be counted as a subject match.
KINDS = {
    "table": r"표|비교표|분포표|빈도표|table",
    "chart": r"(?:막대|선|원)?그래프|차트|산점도|chart|graph|plot",
    "image": r"사진|이미지|영상|photo(?:graph)?s?|images?|micrographs?",
    "diagram": r"개념도|단면도|구성도|구조도|모식도|흐름도|순서도|공정도|절차도|도식|도면|설계도|다이어그램|diagram|schematic|flowchart",
    "map": r"지도|위치도|map",
    "equation": r"수식|방정식|equation|formula",
}
INTENT = re.compile(r"(?<!\w)(?:" + "|".join(f"(?P<{k}>{v})" for k, v in KINDS.items()) +
                    r")(?:으로|에서|은|는|을|를|이|가|와|과|로|의)?(?!\w)", re.I)


def requested_kind(question):
    kinds = {m.lastgroup for m in INTENT.finditer(question)}
    return kinds.pop() if len(kinds) == 1 else None


def subject_terms(question, stop_words):
    words = set(retrieval.tokens(INTENT.sub(" ", question))) - stop_words
    words -= {"find", "please", "figure", "figures", "document", "report", "page"}
    return {next(iter(retrieval.stems(w)), w) for w in words if len(w) > 1} - stop_words


def assess(ranked, question, roots):
    """Rank complementary signals. A type on its own never establishes relevance."""
    kind = requested_kind(question)
    korean = bool(retrieval.HANGUL.search(question))
    results = []
    supported = set()
    seen = set()
    for hit in ranked:
        row = hit.candidate
        region = row.region
        key = row.doc, row.version, row.page, region.bbox
        if key in seen:
            continue
        seen.add(key)
        sim = hit.cosine
        text = " ".join(c.text for c in region.context)
        if region.caption_detail:
            text += " " + region.caption_detail.text
        tokens = set(retrieval.page_tokens(text))
        tokens.update(retrieval.stems(text))
        common = len(roots & tokens)
        aligned = kind is not None and region.group == kind
        conflict = kind is not None and region.group not in (kind, "visual")
        # In a scoped search there may be no other document to compare with.
        # Use the strongest competing object instead of comparing the hit to itself.
        other = max((alt.cosine for alt in ranked if alt.candidate.version != row.version), default=None)
        if other is None:
            other = max((alt.cosine for alt in ranked if alt.candidate != row), default=sim)
        distinctive = sim >= .52 and sim - other >= .035
        if korean:
            good = (sim >= .59 and not conflict or sim >= .54 and aligned or distinctive
                    or sim >= .54 and common >= 2 or sim >= .56 and not conflict and
                    (common > 0 or hit.body_rank == 1))
        else:
            good = ((not conflict and (sim >= .60 or sim >= .56 and common >= 2))
                    or common >= max(2, len(roots) * .4))
        if good:
            supported.add((row.doc, row.version))
        context_bonus = .02 if hit.body_rank and hit.body_rank <= 3 else 0.
        # The native term index includes bilingual glossary expansions. A term
        # corroborated by the context shortlist is stronger than a caption alone.
        if hit.body_rank and hit.body_rank <= 10 and hit.lexical:
            context_bonus += .03
        rank = sim + .025 * aligned - .025 * conflict + .01 * min(3, common) + context_bonus
        direct = good and not conflict and (common > 0 or sim >= .60)
        # Only individually corroborated near matches can appear as review
        # leads outside the versions that passed the question-level gate.
        corroborated = good or sim >= .52 and (hit.lexical > 0 or aligned)
        if corroborated or sim >= .50:
            results.append((rank, hit, direct, corroborated))
    if not supported:
        return []
    kept = [(score, hit, direct) for score, hit, direct, corroborated in results
            if corroborated or (hit.candidate.doc, hit.candidate.version) in supported]
    return sorted(kept, key=lambda entry: -entry[0])
