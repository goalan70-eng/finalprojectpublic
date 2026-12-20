"""One ranking policy for local search and the authorized reader's page suggestions."""
from dataclasses import dataclass, field
import os

from . import kure, retrieval


@dataclass
class _Partial:
    missing: set[str] = field(default_factory=set)
    query: object = None


def merge(semantic, lexical, missing, limit):
    """Keep pending hits at their full-corpus lexical ranks. Fill other positions
    with KURE in order, then any remaining lexical hits. Never add raw scores
    from incompatible engines or assign a preview score to a page.
    """
    chosen = []
    seen = set()
    ready = iter(semantic)

    def add(row):
        location = (row.version, row.locator.kind, row.locator.number)
        if location not in seen:
            seen.add(location)
            chosen.append((row, 1.0 / (1 + len(chosen))))
            return True
        return False

    for row, _ in lexical:
        if len(chosen) >= limit:
            return chosen
        if row.evidence_id in missing:
            add(row)
            continue
        for candidate, _ in ready:
            if add(candidate):
                break
        else:
            add(row)
    for candidate, _ in ready:
        if len(chosen) >= limit:
            break
        add(candidate)
    for row, _ in lexical:
        if len(chosen) >= limit:
            break
        add(row)
    return chosen


def semantic_hits(catalog, allowed, question, limit, model, scope):
    """Return sparse scores before fusion. Both callers supply BM25 over all allowed rows."""
    partial = _Partial() if os.getenv("RH_KURE_PARTIAL", "on") == "on" else None
    hits, reason = kure.rank(catalog, allowed, question, limit, model, scope=scope, partial=partial)
    return hits, reason, partial


def search(catalog, allowed, question, limit, model, scope, labels, *, previews=False, lexical_backup=None):
    """The caller supplies fresh authorized rows. Preview documents are hints only."""
    hits, reason, partial = semantic_hits(catalog, allowed, question, limit, model, scope)
    status = {"profile": "kure_preindexed", "mode": "kure_e"}
    missing = partial.missing if partial else set()
    if hits is not None and not missing:
        return hits, status, []

    words = retrieval.lexical(allowed, question, limit, labels=labels, bm25_only=True)
    if missing:
        status.update(indexed_locations=len(allowed) - len(missing), total_locations=len(allowed))
    if hits:
        status.update(mode="kure_partial", score_kind="reciprocal_rank")
        result = merge(hits, words, missing, limit)
        if lexical_backup is not None:
            lexical_backup.extend(words[:5])
    else:
        status.update(mode="bm25", fallback=reason or "index_incomplete")
        result = words

    hints = []
    if previews and reason in (None, "index_incomplete") and kure.preview_enabled():
        pending = allowed
        if missing:
            docs = {r.document_id for r in allowed if r.evidence_id in missing}
            pending = [r for r in allowed if r.document_id in docs]
        hints = kure.preview_documents(catalog, pending, question, model,
                                      query=partial.query if partial else None)
    return result, status, hints
