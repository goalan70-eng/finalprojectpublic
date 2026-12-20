"""Workspace-local alternatives. A similarity score never grants identity or access."""
from array import array
from collections import OrderedDict
import math
import re
from threading import Lock
from pathlib import Path
from tempfile import TemporaryDirectory

from . import topic_identity as identity


MAX_VECTORS = 512
MAX_AUDIT_VECTORS = 8192
MAX_PAIRS = 2
HANGUL = re.compile("[가-힣]")
DIGITS = re.compile(r"\d+")


def _variants(name):
    value = identity.key(name)
    return identity.FORMS.get(value, (value,))


def comparable(a, b):
    """Reject exact, numbered and obvious parent/child pairs before semantic review."""
    if identity.incompatible(a, b):
        return False
    a, b = identity.fold(a), identity.fold(b)
    if (identity.key(a) == identity.key(b) or DIGITS.findall(a) != DIGITS.findall(b)
            or not all(any(ch.isalpha() for ch in text) for text in (a, b))):
        return False
    for left in _variants(a):
        for right in _variants(b):
            x, y = left.replace(" ", ""), right.replace(" ", "")
            if x != y and (x in y or y in x):
                return False
    return True


def _spelling(a, b):
    if a.replace(" ", "") == b.replace(" ", ""):
        return True
    # Restrict spelling hints to familiar spelling variants, not short edit distances
    # such as different chemicals or nearly spelled product names.
    def common(text):
        return re.sub(r"([a-z]{2})our\b", r"\1or", text).replace("isation", "ization")
    return a.isascii() and b.isascii() and common(a) == common(b)


def _shortlist(queries, labels):
    """Keep one complete comparison in the workspace cache, independent of random tag IDs."""
    query = sorted(set(queries))
    choices = set(labels).difference(query)
    slots = MAX_VECTORS - len(query)
    if len(choices) <= slots:
        return [*query, *sorted(choices)]
    # Spelling and exact aliases are always checked over the entire list.
    # Split the semantic budget between scripts so cross-language matches
    # without shared characters can still reach the encoder.
    def grams(text):
        return set(text.split()) | {text[i:i+2] for i in range(len(text)-1)}
    wanted = [grams(text) for text in query]
    def priority(text):
        parts = grams(text)
        return (-max(len(parts & terms) / max(1, len(parts | terms)) for terms in wanted), text)
    ranked = sorted(choices, key=priority)
    selected = set()
    for korean in (True, False):
        group = [name for name in ranked if bool(HANGUL.search(name)) == korean]
        selected.update(group[:slots//2])
    return [*query, *sorted(selected), *[name for name in ranked if name not in selected][:slots-len(selected)]]


class Matcher:
    def __init__(self, fusion, *, index_path=None):
        # One instance per workspace. The fusion owns the shared CPU model gate.
        self.fusion = fusion
        self.vectors = OrderedDict()
        self.index_path = index_path
        self._scratch = None
        self.audit_queries = OrderedDict()
        self.audit_vectors = OrderedDict()
        self.lock = Lock()

    def _vectors(self, texts, cached_only, *, audit=False, labels=False):
        if not self.fusion or not texts:
            return {}
        model = self.fusion.embedder
        names = list(dict.fromkeys(texts))
        with self.lock:
            cache = self.audit_vectors if audit else self.vectors
            if audit and not labels:
                cache = self.audit_queries
            limit = MAX_AUDIT_VECTORS if labels else MAX_VECTORS
            found = {}
            for name in names:
                k = (model.identity, name)
                if k in cache:
                    found[name] = cache[k]
                    cache.move_to_end(k)
                elif audit and not labels and k in self.audit_vectors:
                    found[name] = self.audit_vectors[k]
            if cached_only:
                return found
            use_disk = labels and self.index_path is not None
            if use_disk and len(found) < len(names):
                from . import topic_vectors
                loaded = topic_vectors.read(self.index_path, model, [n for n in names if n not in found])
                for name, vec in loaded.items():
                    found[name] = cache[model.identity, name] = vec
                    if len(cache) > limit:
                        cache.popitem(last=False)
            missing = [name for name in names if name not in found]
            for start in range(0, len(missing), 32):
                batch = missing[start:start+32]
                try:
                    with self.fusion.lock:
                        encoded = model.encode(batch)
                    for name, vec in zip(batch, encoded, strict=True):
                        norm = math.sqrt(sum(v*v for v in vec))
                        if norm > 0 and math.isfinite(norm):
                            found[name] = cache[model.identity, name] = array("f", (v/norm for v in vec))
                            if len(cache) > limit:
                                cache.popitem(last=False)
                except (OSError, ValueError, RuntimeError, TypeError, ArithmeticError):
                    break  # Keep exact identities and local spelling hints usable.
            if use_disk and missing:
                topic_vectors.write(self.index_path, model, missing, found)
            return found

    def audit_neighbors(self, names, targets, context, *, confidence=None):
        """Rank only authorized forms. Preserve case for acronyms and symbols."""
        if not self.fusion or not targets:
            return {}
        try:
            import numpy as np
        except ImportError:
            return {}
        if self.index_path is None and len(targets) > MAX_AUDIT_VECTORS:
            with self.lock:
                if self.index_path is None:
                    self._scratch = TemporaryDirectory()
                    self.index_path = Path(self._scratch.name) / "tags.sqlite3"
        queries = [name.rstrip("!?.,#。") or name for name in names]
        expanded = {i: f"{q} — {context}" for i, q in enumerate(queries)
                    if context and q.isascii() and q.isalpha() and len(q) <= 6}
        lookup = self._vectors([*queries, *expanded.values()], False, audit=True)
        if not all(q in lookup for q in queries):
            return {}
        # Bound temporary matrices even for collections larger than the LRU.
        scores = [{} for _ in names]
        for start in range(0, len(targets), 512):
            batch = targets[start:start + 512]
            vectors = self._vectors([f for _, f in batch], False, audit=True, labels=True)
            if not all(f in vectors for _, f in batch):
                return {}
            try:
                matrix = np.asarray([vectors[f] for _, f in batch], dtype=np.float32)
                similarity = np.asarray([lookup[q] for q in queries], dtype=np.float32) @ matrix.T
                for i, text in expanded.items():
                    if text in lookup:
                        similarity[i] = 0.8 * similarity[i] + 0.2 * (np.asarray(lookup[text]) @ matrix.T)
            except ValueError:
                return {}
            for i, row in enumerate(similarity):
                for j in np.flatnonzero(row >= 0.48):
                    tid = batch[j][0]
                    scores[i][tid] = max(scores[i].get(tid, 0), float(row[j]))
        ranked = {i: sorted(values, key=lambda t: (-values[t], t))[:6] for i, values in enumerate(scores)}
        if confidence is not None:
            for i, ids in ranked.items():
                first = scores[i][ids[0]] if ids else 0
                second = scores[i][ids[1]] if len(ids) > 1 else 0
                confidence[i] = first, first - second
        return ranked

    def topic_scores(self, reference, forms):
        """Use the existing page vector and this workspace's bounded label cache."""
        norm = math.sqrt(sum(x*x for x in reference))
        if not norm:
            return {}
        vectors = self._vectors(forms, cached_only=False)
        return {form: sum(x*y for x, y in zip(reference, vector)) / norm
                for form, vector in vectors.items() if len(vector) == len(reference)}

    def compare(self, queries, targets, *, within=False, cached_only=False):
        """Return only ID pairs from the supplied authorized snapshot, strongest first."""
        pairs = []
        texts = set()
        for qid, query in queries:
            for tid, target in targets:
                if (within and qid >= tid) or not comparable(query, target):
                    continue
                a, b = identity.fold(query), identity.fold(target)
                pairs.append((qid, tid, a, b))
                texts.add(b)
        if not pairs:
            return []
        vectors = self._vectors(_shortlist([a for _, _, a, _ in pairs], texts), cached_only) if self.fusion else {}
        ranked = []
        for qid, tid, a, b in pairs:
            if _spelling(a, b):
                score = 1.0
            elif a in vectors and b in vectors and len(vectors[a]) == len(vectors[b]):
                score = sum(x*y for x,y in zip(vectors[a], vectors[b]))
                cross = bool(HANGUL.search(a)) != bool(HANGUL.search(b))
                if score < (0.75 if cross else 0.86):
                    continue
            else:
                continue
            ranked.append((-score, qid, tid))
        return [(qid, tid) for _, qid, tid in sorted(ranked)]

    def review_pairs(self, shortlist, pool):
        """Only indices of already approved local candidate names, independent of other documents."""
        ids, packet = shortlist
        names = {item["name"] for item in pool}
        choices = [(i, name) for i, raw in enumerate(packet["tags"])
                   if (name := raw.split(" (", 1)[0]) in names]
        pairs = self.compare(choices, choices, within=True)[:MAX_PAIRS]
        return (ids, dict(packet, pairs=[list(pair) for pair in pairs])) if pairs else shortlist
