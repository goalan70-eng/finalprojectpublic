"""Optional evidence ranking only. Nothing here validates a fact or an operand."""
from collections import Counter

from . import dense


def separate(index, queries, scores, allowed):
    """When both conditions point at the same page, emphasize their differences."""
    if len(queries) != 3:
        return
    _, left, right = scores
    best = [min(range(len(allowed)), key=lambda i: (-values[i], dense._tie(allowed[i])))
            for values in (left, right)]
    if best[0] != best[1] or min(left[best[0]], right[best[1]]) <= 0:
        return
    common = queries[1].minimum(queries[2]) * .75
    scores[1:] = index.score([q - common for q in queries[1:]])


def consensus(index, query, original, selected, allowed):
    """Only replace slot five on agreement of two independent scoring rules."""
    import numpy as np

    if len(original) <= 5 or selected[4] not in original[:5]:
        return selected
    docs = {allowed[i].document_id for i in original[:3]}
    if allowed[selected[4]].document_id not in docs:
        return selected
    candidates = [i for i in original[:50] if allowed[i].document_id in docs]
    matrix, p = index.matrix, index.offsets
    offsets = np.concatenate([np.arange(p[i], p[i+1]) for i in candidates])
    starts = np.cumsum([0, *[p[i+1] - p[i] for i in candidates[:-1]]])
    # Only query columns of already authorized rows participate in document frequency.
    columns = matrix[:, query.indices].tocsr()
    sub = columns[offsets].tocoo()
    weights = query.data[sub.col]
    boost = np.empty(len(weights), dtype=np.float64)
    for doc in docs:
        mask = np.repeat([r.document_id == doc for r in allowed], np.diff(p))
        counts = np.bincount(columns[mask].indices, minlength=query.nnz)
        relevant = mask[offsets[sub.row]]
        boost[relevant] = 1 + np.log((1 + mask.sum()) / (1 + counts[sub.col[relevant]]))
    if matrix.format == "csc":
        norm = index.norms[offsets]
    else:
        chunks = matrix[offsets]
        norm = np.maximum(np.sqrt(np.asarray(chunks.multiply(chunks).sum(axis=1)).ravel()), 1e-9)

    def aggregate(values):
        return np.bincount(sub.row, values, minlength=len(offsets))

    views = (aggregate(sub.data * weights) / norm, aggregate(sub.data * weights * boost),
             aggregate(weights * boost))
    votes = []
    for values in views:
        maxima = np.maximum.reduceat(values, starts)
        winning = min(range(len(candidates)), key=lambda i: (-maxima[i], dense._tie(allowed[candidates[i]])))
        votes.append(candidates[winning])
    winner, count = Counter(votes).most_common(1)[0]
    if count >= 2 and winner not in selected[:5]:
        return selected[:4] + [winner] + [i for i in selected[4:] if i != winner]
    return selected
