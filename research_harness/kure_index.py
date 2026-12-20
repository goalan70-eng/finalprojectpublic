"""Lossless page vectors and bounded, authorization-specific KURE search indexes.

Keep numerical imports lazy so a BM25-only installation has no model dependencies.
"""
from collections import OrderedDict
from contextlib import closing
from dataclasses import dataclass, field
from functools import cached_property
from hashlib import sha256
from itertools import batched, count
import os
from threading import Lock
from time import monotonic
from weakref import WeakValueDictionary

from . import dense, kure_postings, workspace_memory
from .kure_pages import HEADER as HEADER, pack as pack, page_blobs, unpack

MEMORY_ENV = "RH_KURE_MEMORY_MB"
QUERY_CACHE_ENV = "RH_KURE_QUERY_CACHE"
MIB = 1024 * 1024
IDLE_SECONDS = 300
MAX_SELECTIONS = 2
MAX_INDEXES = 16
MAX_QUERIES = 32


def prepare(db):
    """Use an index-local generation, including commits from other SQLite connections."""
    db.execute("INSERT OR IGNORE INTO meta VALUES ('generation',hex(randomblob(16)))")
    for action in ("insert", "update", "delete"):
        db.execute(f"CREATE TRIGGER IF NOT EXISTS kure_{action} AFTER {action} ON vectors BEGIN "
                   "UPDATE meta SET value=hex(randomblob(16)) WHERE name='generation'; END")
    # A new key cannot change any complete, exact-key selection. REPLACE can
    # silently delete its victim in SQLite, so catch it before the insert too.
    db.execute("INSERT OR IGNORE INTO meta VALUES ('revision',hex(randomblob(16)))")
    for action in ("insert", "update", "delete"):
        when = "WHEN EXISTS(SELECT 1 FROM vectors WHERE key=NEW.key)" if action == "insert" else ""
        db.execute(f"CREATE TRIGGER IF NOT EXISTS kure_revision_{action} BEFORE {action} ON vectors {when} BEGIN "
                   "UPDATE meta SET value=hex(randomblob(16)) WHERE name='revision'; END")


def _budget():
    try:
        return min(4096, max(0, int(os.environ.get(MEMORY_ENV, "128")))) * MIB
    except ValueError:
        return 0


class Index:
    def __init__(self, matrix, offsets, *, inverted):
        self.matrix = matrix.tocsc() if inverted else matrix
        self.offsets = offsets
        x = self.matrix
        self.size = x.data.nbytes + x.indices.nbytes + x.indptr.nbytes + offsets.nbytes
        if inverted:
            self.size += 4 * x.shape[0]  # Reserve space for optional FP32 norms.

    @cached_property
    def norms(self):
        """Only a retained CSC needs a reusable norm for each chunk."""
        import numpy as np

        x = self.matrix
        sums = np.bincount(x.indices, weights=x.data * x.data, minlength=x.shape[0])
        return np.maximum(np.sqrt(sums).astype(np.float32), 1e-9)

    def score(self, queries):
        import numpy as np
        from scipy.sparse import vstack

        x, start = self.matrix, self.offsets[:-1]
        if any(q.shape != (1, x.shape[1]) for q in queries):
            raise ValueError("Incompatible KURE query")
        if x.format == "csc":
            return [np.maximum.reduceat(x[:, q.indices] @ q.data, start) for q in queries]
        values = (x @ vstack(queries, format="csr").T).toarray()
        return list(np.maximum.reduceat(values, start, axis=0).T)


@dataclass
class _Selection:
    index: Index
    expires: float
    accessed: int
    queries: OrderedDict = field(default_factory=OrderedDict)
    query_bytes: int = 0

    def remove_query(self, key):
        self.query_bytes -= self.queries.pop(key)[1]


@dataclass
class _Workspace:
    binding: tuple
    selections: OrderedDict = field(default_factory=OrderedDict)


class _Load:
    """Kept alive only by in-flight decodes for this file."""


class Cache:
    """One authorization and file generation per path. Never slice a wider index."""
    def __init__(self):
        self.lock = Lock()
        self.entries = {}
        self._order = count()
        self._loads = WeakValueDictionary()

    def start(self, path):
        with self.lock:
            return self._loads.setdefault(path, _Load())

    def discard(self, path):
        with self.lock:
            self.entries.pop(path, None)
            # A decode already in progress must not republish a discarded snapshot.
            self._loads.pop(path, None)

    def _items(self):
        for path, workspace in self.entries.items():
            for key, item in workspace.selections.items():
                yield path, key, item

    def _trim(self, now, budget):
        items = sorted(self._items(), key=lambda row: row[2].accessed)
        keep_queries = os.environ.get(QUERY_CACHE_ENV, "on") == "on"
        for _, _, item in items:
            while item.queries:
                oldest = next(iter(item.queries))
                if keep_queries and item.queries[oldest][2] > now:
                    break
                item.remove_query(oldest)
        total = sum(item.index.size + item.query_bytes for _, _, item in items)
        for n, (path, key, item) in enumerate(items):
            if item.expires > now and len(items) - n <= MAX_INDEXES and total <= budget:
                break
            group = self.entries[path].selections
            del group[key]
            if not group:
                del self.entries[path]
            total -= item.index.size + item.query_bytes

    def lookup(self, path, binding, budget, selection=None):
        with self.lock:
            now = monotonic()
            self._trim(now, budget)
            workspace = self.entries.get(path)
            if workspace is None:
                return None
            if workspace.binding != binding:
                del self.entries[path]
                return None
            item = workspace.selections.get(selection)
            if item is not None:
                workspace.selections.move_to_end(selection)
                item.expires = now + IDLE_SECONDS
                item.accessed = next(self._order)
                return item.index
        return None

    def remember(self, path, binding, index, budget, selection=None, load=None):
        if index.size > budget:
            return
        with self.lock:
            if load is not None and self._loads.get(path) is not load:
                return
            workspace = self.entries.setdefault(path, _Workspace(binding))
            if workspace.binding != binding or selection in workspace.selections:
                return
            now = monotonic()
            workspace.selections[selection] = _Selection(index, now + IDLE_SECONDS, next(self._order))
            while len(workspace.selections) > MAX_SELECTIONS:
                workspace.selections.popitem(last=False)
            self._trim(now, budget)

    def _resident(self, path, index):
        workspace = self.entries.get(path)
        if workspace:
            return next((s for s in workspace.selections.values() if s.index is index), None)

    def get_queries(self, path, index, key):
        with self.lock:
            item = self._resident(path, index)
            if item is None:
                return None
            if key in item.queries:
                now = monotonic()
                vectors, size, expires = item.queries.pop(key)
                if expires <= now:
                    item.query_bytes -= size
                    return None
                item.queries[key] = vectors, size, now + IDLE_SECONDS
                return vectors
        return None

    def put_queries(self, path, index, key, vectors):
        """Only cache successful encodings on the very same live selection."""
        size = sum(q.data.nbytes + q.indices.nbytes + q.indptr.nbytes for q in vectors)
        if size > MIB:
            return
        with self.lock:
            item = self._resident(path, index)
            if item is None or key in item.queries:
                return
            # A short query should never evict an index to make room for itself.
            used = sum(s.index.size + s.query_bytes for _, _, s in self._items())
            room = min(MIB, _budget() - used + item.query_bytes)
            if size > room:
                return
            while len(item.queries) >= MAX_QUERIES or item.query_bytes + size > room:
                item.remove_query(next(iter(item.queries)))
            item.queries[key] = tuple(vectors), size, monotonic() + IDLE_SECONDS
            item.query_bytes += size


cache = Cache()


def _generation(db):
    return dict(db.execute("SELECT name,value FROM meta WHERE name IN ('generation','revision')"))


class Streaming:
    """Score large scopes in bounded batches without retaining their page vectors."""
    def __init__(self, path, identity, generation, keys, postings=None):
        self.path, self.identity, self.generation, self.keys = path, identity, generation, keys
        self.postings = postings

    def score(self, queries):
        import numpy as np

        scores = [[] for _ in queries]
        with closing(dense._connect(self.path, timeout=.05)) as db:
            db.execute("BEGIN")
            if dense._identity(db) != self.identity or _snapshot(_generation(db)) != self.generation:
                raise ValueError("KURE index changed")
            if self.postings:
                return kure_postings.score(db, self.postings, self.keys, queries)
            for group in batched(self.keys, 64):
                part = Index(*unpack(page_blobs(db, group)), inverted=False)
                for dest, values in zip(scores, part.score(queries), strict=True):
                    dest.append(values)
        return [np.concatenate(group) for group in scores]


def _snapshot(marks):
    return marks.get("revision") or marks.get("generation")


def load(path, identity, keys, scope, selection=None, *, available=None):
    """Only keys from the caller's fresh authorization decision enter this lookup."""
    if not keys or not path.is_file():
        cache.discard(path)
        return None
    budget = _budget() if scope is not None else 0
    pending = cache.start(path) if budget else None
    with closing(dense._connect(path, timeout=.05)) as db:
        db.execute("BEGIN")
        if dense._identity(db) != identity:
            cache.discard(path)
            return None
        marks = _generation(db)
        generation = _snapshot(marks)
        stat = path.stat()
        # Older databases have no append-safe revision, retain their original
        # conservative binding until their next write through prepare().
        legacy = () if marks.get("revision") else (stat.st_mtime_ns, stat.st_size)
        binding = (workspace_memory.store("kure_owner", None, object), scope, identity, generation,
                   stat.st_dev, stat.st_ino, *legacy)
        selection = (selection, sha256("".join(keys).encode()).digest())
        if not generation:
            budget = 0
        hit = cache.lookup(path, binding, budget, selection) if budget else None
        if not budget:
            cache.discard(path)
        if hit is not None:
            return hit
        postings = kure_postings.matching(db, identity, generation, keys, budget)
        if postings:
            return Streaming(path, identity, generation, keys, postings)
        total = 0
        for group in batched(dict.fromkeys(keys), dense.LOOKUP_CHUNK):
            marks = ",".join("?" * len(group))
            count, size = db.execute(f"SELECT count(*),sum(length(vector)) FROM vectors WHERE key IN ({marks})",
                                     group).fetchone()
            if count != len(group):
                if available is None:
                    cache.discard(path)
                else:
                    # Only collect keys of the already-authorized request, from
                    # this same SQLite snapshot. Keep other complete selections.
                    available.update(dense.existing_keys(db, keys))
                return None
            total += size
        if total > max(64 * MIB, budget):
            return Streaming(path, identity, generation, keys)
        matrix, offsets = unpack(page_blobs(db, keys))
    estimate = matrix.nnz * 8 + (matrix.shape[1] + 1 + matrix.shape[0]) * 4 + offsets.nbytes
    result = Index(matrix, offsets, inverted=estimate <= budget)
    if result.matrix.format == "csc":
        cache.remember(path, binding, result, budget, selection, pending)
    return result
