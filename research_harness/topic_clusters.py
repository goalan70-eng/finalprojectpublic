"""Document vectors and k-means grouping for topic lists (numpy imported lazily, no scikit-learn)."""
from contextlib import closing
from pathlib import Path

from research_harness import dense


def document_vectors(rows, embedder, cache_path: Path, pages: int = 5) -> dict:
    """document_id -> unit vector of the mean of the first ``pages`` non-empty page vectors."""
    import numpy as np

    chosen = {}
    for row in sorted(rows, key=lambda r: (r.document_id, r.locator.number, r.evidence_id)):
        if row.text.strip() and len(chosen.setdefault(row.document_id, [])) < pages:
            chosen[row.document_id].append(row)
    flat = [row for group in chosen.values() for row in group]
    if not flat:
        return {}
    dense.build_cache(cache_path, flat, embedder)
    with closing(dense._connect(Path(cache_path))) as db:
        stored = dict(db.execute("SELECT key, vector FROM vectors"))
    result = {}
    for document_id, group in chosen.items():
        vectors = [np.asarray(dense._vector(stored[key]), dtype=np.float64)
                   for key in map(dense.row_key, group) if key in stored]
        if not vectors:
            continue
        mean = np.mean(vectors, axis=0)
        norm = np.linalg.norm(mean)
        if norm > 0:
            result[document_id] = mean / norm
    return result


def _unit(center):
    import numpy as np

    norm = np.linalg.norm(center)
    return center / norm if norm > 0 else center


def kmeans(x, k: int, seed: int = 0, rounds: int = 50):
    """Spherical k-means (k-means++ start, inner product on unit vectors) -> (labels, centers)."""
    import numpy as np

    n = len(x)
    k = max(1, min(k, n))
    rng = np.random.default_rng(seed)
    picked = [int(rng.integers(n))]
    while len(picked) < k:
        gap = np.clip(1.0 - (x @ x[picked].T).max(axis=1), 0.0, None) ** 2
        if gap.sum() <= 0:  # everything left duplicates a chosen point: take any unchosen index
            rest = [i for i in range(n) if i not in picked]
            picked.append(int(rng.choice(rest)))
        else:
            picked.append(int(rng.choice(n, p=gap / gap.sum())))
    centers = x[picked].copy()
    labels = np.full(n, -1)
    for _ in range(rounds):
        new = (x @ centers.T).argmax(axis=1)
        if (new == labels).all():
            break
        labels = new
        for j in range(k):
            members = x[labels == j]
            if len(members):  # an empty cluster keeps its old center (never NaN)
                centers[j] = _unit(members.mean(axis=0))
    return labels, centers


def _silhouette(x, labels) -> float:
    import numpy as np

    d = np.clip(1.0 - x @ x.T, 0.0, None)
    scores = np.zeros(len(x))
    groups = np.unique(labels)
    for i in range(len(x)):
        own = labels == labels[i]
        if own.sum() < 2:
            continue  # singleton cluster scores 0
        a = d[i, own].sum() / (own.sum() - 1)
        b = min(d[i, labels == g].mean() for g in groups if g != labels[i])
        top = max(a, b)
        scores[i] = (b - a) / top if top > 0 else 0.0
    return float(scores.mean())


def choose_k(x, ks=range(6, 17), seed: int = 0):
    """Best silhouette over candidate k -> (k, labels, centers).

    Silhouette needs 2 <= k < n, so only those candidates are scored; candidates with k > n are dropped.
    When none can be scored (small n) fall back to k = min(n, 6) without scoring; n == 1 gives one group.
    """
    import numpy as np

    n = len(x)
    best = None
    for k in ks:
        if not 2 <= k < n:
            continue
        labels, centers = kmeans(x, k, seed)
        if len(np.unique(labels)) < 2:
            continue
        score = _silhouette(x, labels)
        if best is None or score > best[0]:
            best = (score, k, labels, centers)
    if best is not None:
        return best[1], best[2], best[3]
    k = max(1, min(n, 6))
    labels, centers = kmeans(x, k, seed)
    return k, labels, centers


def representatives(x, labels, centers, ids, per: int = 5) -> dict:
    """label -> up to ``per`` ids, nearest to the cluster center first."""
    import numpy as np

    result = {}
    for j in sorted(set(int(v) for v in labels)):
        members = np.flatnonzero(labels == j)
        sims = x[members] @ centers[j]
        order = sorted(range(len(members)), key=lambda t: (-sims[t], ids[members[t]]))
        result[j] = [ids[members[t]] for t in order[:per]]
    return result
