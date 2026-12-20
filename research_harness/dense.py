"""Optional local dense retrieval, caching and hybrid ranking."""

from array import array
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from hashlib import file_digest, sha256
import importlib.util
from importlib.metadata import version as package_version
from itertools import batched
import json
import math
import os
from pathlib import Path
import sqlite3
import sys
from threading import Condition, Lock, RLock, local
from time import perf_counter
from urllib.parse import quote

from . import workspace_memory

RRF_K = 60
DENSE_TOP = 20
DENSE_WEIGHT = 1.0
QUERY_MEMO = 256
INDEX_BATCH = 8
LOOKUP_CHUNK = 500
CACHE_ENV = "RH_DENSE_CACHE"
MODEL_ENV = "RH_DENSE_MODEL"
DEVICE_ENV = "RH_DENSE_DEVICE"
SWITCH_ENV = "RH_DENSE"
OFF_VALUES = frozenset({"off", "0", "false", "no"})
DEFAULT_MODEL = Path(__file__).resolve().parents[1] / "models" / "bge-m3"
DEFAULT_DEVICE = "cpu"

_STATE = {"loaded": False, "fusion": None, "status": None}
# One load at a time: parallel first requests (e.g. registrations in threads) must not load the model
# concurrently, which torch refuses ("Cannot copy out of meta tensor").
_LOAD = RLock()


def row_key(row) -> str:
    """Cache key for one evidence row: version, physical locator and text digest."""
    return _page_key(row.version, row.locator.kind, row.locator.number, row.text)


def _page_key(version, kind, number, text):
    text_digest = sha256(text.encode("utf-8")).hexdigest()
    return sha256(json.dumps([version, kind, number, text_digest]).encode()).hexdigest()


def document_keys(catalog, document_id) -> set[str]:
    """Vector keys of a registered document's pages that no other registered document shares (for withdrawing it).
    The pages are taken as ``index_documents`` embeds them, so the keys are the ones the cache holds."""
    from .domain.adjudication import visible_evidence
    mine = {row_key(visible_evidence(row)) for row in catalog.ready_evidence([document_id])}
    for version, kind, number, text in catalog.db.execute(
            """SELECT o.version, e.kind, e.number, o.text FROM (
                   SELECT * FROM page_ocr UNION ALL SELECT * FROM page_ocr_full
               ) o JOIN evidence e USING(evidence_id)
               WHERE e.document_id=? AND o.text<>''""", (document_id,)):
        mine.add(_page_key(version, kind, number, text))
    others = [row[0] for row in catalog.db.execute(
        """SELECT d.document_id FROM documents d JOIN documents w ON w.version=d.version
           WHERE w.document_id=? AND d.document_id<>?""", (document_id, document_id))]
    if others:
        mine -= {row_key(visible_evidence(row)) for row in catalog.ready_evidence(others)}
    return mine


def forget_vectors(cache, keys, *, preview_keys=()) -> dict:
    """Remove the vectors of ``keys`` from the cache file (2026-12-09, `catalog-withdraw`), with their bytes
    overwritten and the file rewritten when it is not in use. Never raises."""
    if cache is None or not Path(cache).exists():
        return {"status": "no_cache"}
    keys = sorted(keys)
    try:
        with closing(sqlite3.connect(cache, timeout=30)) as db:
            db.execute("PRAGMA secure_delete=ON")
            removed = 0
            with db:
                if preview_keys and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                                               "AND name='previews'").fetchone():
                    db.executemany("DELETE FROM previews WHERE key=?", [(k,) for k in preview_keys])
                for start in range(0, len(keys), LOOKUP_CHUNK):
                    chunk = keys[start:start + LOOKUP_CHUNK]
                    removed += db.execute(f"DELETE FROM vectors WHERE key IN ({','.join('?' * len(chunk))})",
                                          chunk).rowcount
            try:
                db.execute("VACUUM")
                space = "reclaimed"
            except sqlite3.OperationalError:
                space = "not_reclaimed"
    except sqlite3.Error as error:
        return {"status": "not_cleaned", "error": type(error).__name__}
    return {"status": "cleaned", "removed": removed, "file_space": space}


def _tie(row):
    return row.document_id, row.locator.number, row.evidence_id


def _unit(values) -> array:
    vector = array("f", map(float, values))
    norm = math.sqrt(math.sumprod(vector, vector))
    if not norm:
        raise ValueError("embedding has zero norm")
    return array("f", (value / norm for value in vector))


def _vector(blob) -> array:
    vector = array("f")
    vector.frombytes(blob)
    return vector


def _dense_shortlist(scored, query):
    """Screen large authorized sets in blocks, keeping near ties for exact scoring."""
    if len(scored) <= DENSE_TOP or len(scored) * len(query) < 65536:
        return scored
    try:
        import numpy as np
    except ImportError:
        return scored
    # No persistent copy of a reader's selection. Bound scratch memory to
    # 4 MiB of float64 rows for the standard 1,024-dimensional embedder.
    q = np.asarray(query, dtype=np.float64)
    scores = np.empty(len(scored), dtype=np.float64)
    for start in range(0, len(scored), 512):
        block = np.asarray([v for _, v in scored[start:start + 512]], dtype=np.float64)
        scores[start:start + len(block)] = np.einsum("ij,j->i", block, q)
        del block
    if not np.isfinite(scores).all():
        return scored
    # Both operands are unit vectors. Retain a conservative rounding margin
    # around the cutoff, then use the same sumprod and tie ordering as before.
    cutoff = np.partition(scores, -DENSE_TOP)[-DENSE_TOP]
    margin = 4 * len(query) * sys.float_info.epsilon
    return [scored[i] for i in np.flatnonzero(scores >= cutoff - margin)]


def library_available() -> bool:
    """Whether the model library can be imported (checked without importing it)."""
    return importlib.util.find_spec("sentence_transformers") is not None


class LocalEmbedder:
    """BGE-M3 dense question/page embedding from a local folder (safetensors, offline)."""

    def __init__(self, model_dir, device=None):
        os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ["TRANSFORMERS_OFFLINE"] = "1"
        from sentence_transformers import SentenceTransformer  # only when the feature is on
        model_dir = Path(model_dir)
        self.model = SentenceTransformer(str(model_dir), device=device or os.environ.get(DEVICE_ENV, DEFAULT_DEVICE),
                                         local_files_only=True, trust_remote_code=False,
                                         model_kwargs={"use_safetensors": True})
        self.model.max_seq_length = 8192
        files = {}
        for path in sorted(model_dir.rglob("*")):
            relative = path.relative_to(model_dir)
            if (path.is_file() and not any(part.startswith(".") for part in relative.parts)
                    and path.suffix.lower() in {".safetensors", ".json", ".model", ".txt", ".vocab"}
                    and not path.name.lower().startswith(("license", "readme", "notice"))):
                with path.open("rb") as source:
                    files[relative.as_posix()] = file_digest(source, "sha256").hexdigest()
        policy = {"files": files, "tokens": 8192, "pooling": "CLS+L2", "unit": "physical-page",
                  "device": device or os.environ.get(DEVICE_ENV, DEFAULT_DEVICE),
                  "packages": [package_version(name) for name in ("torch", "transformers", "sentence-transformers")]}
        self.identity = "bge-m3:" + sha256(json.dumps(policy, sort_keys=True).encode()).hexdigest()

        self.backup_model = sha256((self.identity + ":" + package_version("tokenizers")).encode()).hexdigest()
        self.backup_dimension = self.model.get_sentence_embedding_dimension()

    def encode(self, texts):
        return self.model.encode(list(texts), normalize_embeddings=True, convert_to_numpy=True,
                                 show_progress_bar=False).tolist()


class CacheMismatch(ValueError):
    pass


class SemanticBusy(RuntimeError):
    """A background embedding owns the model, so search can answer lexically immediately."""


def _connect(path: Path, *, write=False, timeout=5.0):
    path = workspace_memory.windows_disk_path(Path(path))
    if write:
        db = sqlite3.connect(path, timeout=timeout)
        workspace_memory.limit_sqlite(db, "vectors")
        db.execute("CREATE TABLE IF NOT EXISTS meta (name TEXT PRIMARY KEY, value TEXT NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS vectors (key TEXT PRIMARY KEY, vector BLOB NOT NULL)")
        return db
    # as_uri treats the '?' in the Windows extended path prefix as a host.
    uri = "file:" + quote(str(path)) if os.name == "nt" and str(path).startswith("\\\\?\\") else path.absolute().as_uri()
    return sqlite3.connect(uri + "?mode=ro", uri=True, timeout=timeout)


def _identity(db):
    found = db.execute("SELECT value FROM meta WHERE name='model'").fetchone()
    return found and found[0]


def existing_keys(db, keys):
    """Look up just this registration batch in the vector primary key index."""
    found = set()
    for batch in batched(keys, LOOKUP_CHUNK):
        marks = ",".join("?" * len(batch))
        found.update(key for key, in db.execute(f"SELECT key FROM vectors WHERE key IN ({marks})", batch))
    return found


def build_cache(path, rows, embedder, batch=32) -> int:
    """Embed rows missing from the cache at ``path``; returns how many were added."""
    with closing(_connect(Path(path), write=True)) as db:
        stored = _identity(db)
        if stored is None:
            db.execute("INSERT INTO meta VALUES ('model', ?)", (embedder.identity,))
        elif stored != embedder.identity:
            raise CacheMismatch(f"vector cache was built with {stored!r}, not {embedder.identity!r}")
        todo = {row_key(row): row.text for row in rows}
        for key in existing_keys(db, todo):
            del todo[key]
        items = sorted(todo.items(), key=lambda item: len(item[1]))
        for start in range(0, len(items), batch):
            chunk = items[start:start + batch]
            vectors = embedder.encode([text for _, text in chunk])
            db.executemany("INSERT INTO vectors VALUES (?, ?)",
                           [(key, _unit(vector).tobytes()) for (key, _), vector in zip(chunk, vectors, strict=True)])
            db.commit()
        db.commit()
        return len(items)


class _Locked:
    """The fusion's embedder behind its lock, so page batches and questions take turns."""

    def __init__(self, embedder, lock):
        self.identity, self._embedder, self._lock = embedder.identity, embedder, lock

    def encode(self, texts):
        with self._lock:
            return self._embedder.encode(texts)

    def try_encode(self, texts):
        if not self._lock.acquire(blocking=False):
            raise SemanticBusy()
        try:
            return self._embedder.encode(texts)
        finally:
            self._lock.release()


class _SearchGate:
    """Let foreground queries take the model between one-page background batches."""

    def __init__(self):
        self.condition = Condition()
        self.busy = False
        self.waiting_queries = 0

    def __enter__(self):
        with self.condition:
            self.waiting_queries += 1
            try:
                self.condition.wait_for(lambda: not self.busy)
                self.busy = True
            finally:
                self.waiting_queries -= 1

    def acquire(self, blocking=True):
        if blocking:
            self.__enter__()
            return True
        with self.condition:
            if self.busy or self.waiting_queries:
                return False
            self.busy = True
            return True

    def release(self):
        self.__exit__()

    def __exit__(self, *_):
        with self.condition:
            self.busy = False
            self.condition.notify_all()

    @contextmanager
    def background(self):
        with self.condition:
            self.condition.wait_for(lambda: not self.busy and self.waiting_queries == 0)
            self.busy = True
        try:
            yield
        finally:
            self.__exit__()


class _BackgroundEmbedder(_Locked):
    def encode(self, texts):
        with self._lock.background():
            return self._embedder.encode(texts)


class Fusion:
    def __init__(self, cache_path, embedder, *, preload=True, query_gate=None):
        self.cache = Path(cache_path)
        self.embedder = embedder
        self.lock = query_gate if query_gate is not None else Lock()
        self.background_gate = query_gate
        self._memo = Lock()
        self.vectors = {}
        self.counts = {"fused": 0, "vectors_missing": 0, "failed": 0, "model_busy": 0,
                       "query_embeddings": 0, "query_cache_hits": 0}
        self.last_failure = None
        if self.cache.exists():
            with closing(_connect(self.cache)) as db:
                stored = _identity(db)
                if stored is not None and stored != embedder.identity:
                    raise CacheMismatch(f"vector cache was built with {stored!r}, not {embedder.identity!r}")
                if preload:
                    for key, blob in db.execute("SELECT key, vector FROM vectors"):
                        self.vectors[key] = _vector(blob)
        self._queries = {}
        self._query_timing = local()

    def _count(self, name, failure=None):
        with self._memo:
            self.counts[name] += 1
            if failure is not None:
                self.last_failure = failure

    def lookup(self, keys):
        """Vectors for ``keys`` (None where missing); vectors added since the start are read from the cache."""
        missing = [key for key in dict.fromkeys(keys) if key not in self.vectors]
        if missing and self.cache.exists():
            with closing(_connect(self.cache)) as db:
                # A first background fill creates the SQLite file before it publishes the tables.
                # Until then the requested keys are missing, just as when the file did not exist.
                if not self.vectors and not db.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='vectors'").fetchone():
                    return [None] * len(keys)
                for start in range(0, len(missing), LOOKUP_CHUNK):
                    chunk = missing[start:start + LOOKUP_CHUNK]
                    marks = ",".join("?" * len(chunk))
                    for key, blob in db.execute(f"SELECT key, vector FROM vectors WHERE key IN ({marks})", chunk):
                        self.vectors[key] = _vector(blob)
        return [self.vectors.get(key) for key in keys]

    def prune(self) -> int:
        """Drop the vectors held in memory that the cache file no longer has (`forget_vectors` by another process).
        Returns the count dropped."""
        if not self.cache.exists():
            return 0
        with closing(_connect(self.cache)) as db:
            stored = {key for key, in db.execute("SELECT key FROM vectors")}
        with self._memo:
            gone = [key for key in self.vectors if key not in stored]
            for key in gone:
                self.vectors.pop(key, None)
        return len(gone)

    def reset_query_timing(self):
        self._query_timing.value = None

    def query_timing(self):
        return getattr(self._query_timing, "value", None)

    def query(self, text: str) -> array:
        with self._memo:
            found = self._queries.get(text)
            if found is not None:
                self.counts["query_cache_hits"] += 1
        waited = model_ms = 0.
        if found is None:
            ready = perf_counter()
            if not self.lock.acquire(blocking=False):
                raise SemanticBusy()
            try:
                waited = (perf_counter() - ready) * 1000
                with self._memo:
                    found = self._queries.get(text)
                    if found is not None:
                        self.counts["query_cache_hits"] += 1
                if found is None:
                    encode = getattr(self.embedder, "try_encode", self.embedder.encode)
                    start = perf_counter()
                    found = _unit(encode([text])[0])
                    model_ms = (perf_counter() - start) * 1000
                    with self._memo:
                        if len(self._queries) >= QUERY_MEMO:
                            self._queries.pop(next(iter(self._queries)))
                        self._queries[text] = found
                        self.counts["query_embeddings"] += 1
            finally:
                self.lock.release()
        self._query_timing.value = waited, model_ms
        return found

    def fill(self, rows, batch=INDEX_BATCH) -> int:
        if self.background_gate is not None:
            wrapper = _BackgroundEmbedder(self.embedder, self.background_gate)
        else:
            wrapper = _Locked(self.embedder, self.lock)
        return build_cache(self.cache, rows, wrapper, batch)

    def backup_profile(self):
        model = getattr(self.embedder, "backup_model", None)
        dimension = getattr(self.embedder, "backup_dimension", None)
        if sys.byteorder != "little" or not model or not isinstance(dimension, int) or dimension < 1:
            return None
        return model, dimension

    def restore_vectors(self, rows, vectors):
        expected = {row_key(row) for row in rows}
        with closing(_connect(self.cache, write=True)) as db, db:
            db.execute("INSERT OR IGNORE INTO meta VALUES ('model', ?)", (self.embedder.identity,))
            if _identity(db) != self.embedder.identity:
                raise CacheMismatch("Incompatible workspace vector cache")
            for key, blob in vectors.items():
                if key not in expected or len(blob) != 4 * self.embedder.backup_dimension:
                    raise CacheMismatch("Invalid workspace vector binding")
                values = _vector(blob)
                norm = math.sumprod(values, values)
                if not math.isfinite(norm) or not 0.999 <= norm <= 1.001:
                    raise CacheMismatch("Invalid workspace vector values")
            db.executemany("INSERT OR REPLACE INTO vectors VALUES (?, ?)", vectors.items())
        return len(vectors)

    def dense_ranking(self, candidates, question, vectors=None):
        vectors = self.lookup([row_key(row) for row in candidates]) if vectors is None else vectors
        scored = [(row, vector) for row, vector in zip(candidates, vectors, strict=True) if vector is not None]
        if not scored:
            return []
        q = self.query(question)
        similarities = [(row, math.sumprod(vector, q)) for row, vector in _dense_shortlist(scored, q)]
        return sorted(similarities, key=lambda pair: (-pair[1], _tie(pair[0])))[:DENSE_TOP]

    def fuse(self, candidates, question, page_ranking, limit):
        """The fused ranking, or None when the word search must answer (a missing vector, a failed embedding)."""
        vectors = self.lookup([row_key(row) for row in candidates])
        if any(vector is None for vector in vectors):
            self._count("vectors_missing")
            return None
        try:
            dense = self.dense_ranking(candidates, question, vectors)
        except SemanticBusy:
            self._count("model_busy")
            return None
        except Exception as error:  # noqa: BLE001 - any embedding failure leaves the word search
            self._count("failed", type(error).__name__)
            return None
        fused = {}
        for rank, (row, _) in enumerate(page_ranking, 1):
            fused[row.evidence_id] = [row, 1.0 / (RRF_K + rank)]
        for rank, (row, _) in enumerate(dense, 1):
            fused.setdefault(row.evidence_id, [row, 0.0])[1] += DENSE_WEIGHT / (RRF_K + rank)
        ranked = sorted(fused.values(), key=lambda pair: (-pair[1], _tie(pair[0])))
        self._count("fused")
        return [(row, score) for row, score in ranked][:limit]


@dataclass(frozen=True)
class Settings:
    enabled: bool
    model: Path | None
    cache: Path | None
    device: str
    origin: dict = field(default_factory=dict)   # setting -> "option" | "environment" | "default" | None


def default_cache(db) -> Path:
    db = Path(db)
    return workspace_memory.windows_disk_path(db.with_name(f"{db.stem}.dense.sqlite3"))


def settings(db=None, *, model=None, cache=None, device=None, enabled=None, environ=None) -> Settings:
    """Where the model and cache are: option > environment > default. Without ``db`` there is no default cache."""
    env = os.environ if environ is None else environ
    origin = {}

    def pick(name, option, variable, default):
        if option is not None:
            origin[name] = "option"
            return option
        if env.get(variable):
            origin[name] = "environment"
            return env[variable]
        origin[name] = "default" if default is not None else None
        return default

    found_model = pick("model", model, MODEL_ENV, DEFAULT_MODEL)
    found_cache = pick("cache", cache, CACHE_ENV, default_cache(db) if db is not None else None)
    found_device = pick("device", device, DEVICE_ENV, DEFAULT_DEVICE)
    if enabled is None:
        enabled = env.get(SWITCH_ENV, "").strip().casefold() not in OFF_VALUES
    return Settings(bool(enabled), Path(found_model) if found_model is not None else None,
                    Path(found_cache) if found_cache is not None else None, str(found_device), origin)


def start(found: Settings, loader=None) -> dict:
    """Load the fusion described by ``found`` or record why the word search answers; returns ``status()``."""
    with _LOAD:
        _STATE.update(_load_state(found, loader))
    return status_report()


def _load_state(found, loader=None, *, model_only=False):
    from . import rerank
    status = {"mode": "lexical", "reason": None, "device": found.device,
              "model": found.model.name if found.model else None, "error": None,
              "model_path": str(found.model) if found.model else None,
              "cache_path": str(found.cache) if found.cache else None,
              "origin": dict(found.origin), "load_seconds": None}
    fusion = embedder = None
    explicit = {found.origin.get("model"), found.origin.get("cache")} & {"option", "environment"}
    if not found.enabled:
        status["reason"] = "disabled"
    elif os.environ.get(rerank.MODEL_ENV):
        if explicit:
            raise ValueError("reranking and dense fusion cannot both be on")
        status["reason"] = "reranker_on"
    elif found.cache is None and not model_only:
        status["reason"] = "cache_not_set"
    elif found.model is None or not found.model.is_dir():
        status["reason"] = "model_missing"
    elif loader is None and not library_available():
        status["reason"] = "library_missing"
    else:
        started = perf_counter()
        try:
            embedder = (loader or LocalEmbedder)(found.model, found.device)
        except Exception as error:  # noqa: BLE001 - a model that cannot load leaves the word search
            status.update(reason="load_failed", error=type(error).__name__)
        else:
            try:
                if not model_only:
                    fusion = Fusion(found.cache, embedder)
            except CacheMismatch:
                status["reason"] = "cache_mismatch"
            except sqlite3.Error as error:
                status.update(reason="cache_unreadable", error=type(error).__name__)
            else:
                status["mode"] = "dense"
        status["load_seconds"] = round(perf_counter() - started, 3)
    return {"loaded": True, "fusion": fusion, "status": status, "embedder": embedder}


def load_state(found):
    """Build an isolated embedding state, leaving the installed search state untouched."""
    return _load_state(found)


def prepare_workspaces(found):
    """Load one CPU model, with no shared document or query vectors."""
    from . import rerank
    if os.environ.get(rerank.MODEL_ENV):
        raise ValueError("The authenticated server does not use a global reranker")
    template = _load_state(found, model_only=True)
    if template["embedder"] is not None:
        import torch
        if torch.get_num_threads() > 2:
            torch.set_num_threads(2)
    template["query_gate"] = _SearchGate()
    return template


def workspace_state(template, cache):
    """Create a workspace-private fusion while reusing the CPU model's weights."""
    status = dict(template["status"], cache_path=str(cache))
    fusion = None
    if template["embedder"] is not None:
        try:
            fusion = Fusion(cache, template["embedder"], preload=False, query_gate=template["query_gate"])
        except CacheMismatch:
            status.update(mode="lexical", reason="cache_mismatch")
        except sqlite3.Error as error:
            status.update(mode="lexical", reason="cache_unreadable", error=type(error).__name__)
    return {"loaded": True, "fusion": fusion, "status": status}


def attach_workspace(template, cache):
    state = workspace_state(template, cache)
    workspace_memory.store("dense", state, lambda: state)


def search_state():
    return workspace_memory.store("dense", _STATE, lambda: _load_state(settings(enabled=False)))


def prune_vectors() -> int:
    """Drop from the loaded fusion the vectors its cache file no longer has; never raises (0 when none is loaded)."""
    fusion = search_state()["fusion"]
    if fusion is None:
        return 0
    try:
        return fusion.prune()
    except sqlite3.Error:
        return 0


def active():
    """The loaded fusion, or None for the word search."""
    state = search_state()
    if not state["loaded"]:
        with _LOAD:
            if not state["loaded"]:
                state.update(_load_state(settings()))
    return state["fusion"]


def status_report() -> dict:
    """Operator status: mode, reason, device and question counts (no paths for the browser; see ``start``)."""
    active()
    state = search_state()
    report = dict(state["status"])
    fusion = state["fusion"]
    report["queries"] = dict(fusion.counts) if isinstance(fusion, Fusion) else None
    report["last_failure"] = fusion.last_failure if isinstance(fusion, Fusion) else None
    return report


status = status_report


def coverage(rows) -> dict:
    """How many of ``rows`` (one reader's candidates) have no vector; None when the fusion is not loaded."""
    fusion = active()
    if not isinstance(fusion, Fusion):
        return {"pages": len(rows), "missing": None}
    return {"pages": len(rows), "missing": sum(vector is None for vector in fusion.lookup([row_key(r) for r in rows]))}


def cache_stamp():
    """What the vector cache holds now, cheaply, so a count over pages can be kept until it changes: the file's
    write time and size (any commit rewrites it) with the row count and last row id. None without a loaded fusion or
    a cache file; a fresh object (equal to nothing) when unreadable."""
    fusion = active()
    if not isinstance(fusion, Fusion) or not fusion.cache.exists():
        return None
    try:
        written = fusion.cache.stat()
        with closing(_connect(fusion.cache)) as db:
            rows = tuple(db.execute("SELECT count(*), max(rowid) FROM vectors").fetchone())
        return (written.st_mtime_ns, written.st_size) + rows
    except (OSError, sqlite3.Error):
        return object()


def fill_rows(rows):
    """Embed ``rows`` missing from the cache with the loaded model; None when it is not loaded."""
    fusion = active()
    return fusion.fill(rows) if isinstance(fusion, Fusion) else None


def index_document_quantum(catalog, document_id, after, limit=2):
    """Publish one small, workspace-private BGE batch and report committed pages."""
    from .domain.adjudication import visible_evidence

    fusion = active()
    if not isinstance(fusion, Fusion):
        return None
    rows = [visible_evidence(row) for row in catalog.ready_evidence([document_id], after=after, limit=limit)]
    if not rows:
        return {"indexed": 0, "added": 0, "last": after}
    added = fusion.fill(rows, batch=limit)
    if any(vector is None for vector in fusion.lookup([row_key(row) for row in rows])):
        raise RuntimeError("Semantic batch was not published")
    return {"indexed": len(rows), "added": added, "last": rows[-1].locator.number}


def index_documents(catalog, document_ids, events) -> dict:
    """Make the vectors of the given documents (None = every ready document); never raises.

    Server-side work after registration or for the fill command: the rows are every page of the
    documents, whoever may read them, and only hashed keys and vectors are written.
    """
    fusion = active()
    report = {"status": "skipped", "reason": search_state()["status"]["reason"], "rows": 0, "added": 0}
    fields = {"documents": len(document_ids) if document_ids is not None else "all"}
    if not isinstance(fusion, Fusion):
        events.emit("dense_index", "skipped", 0.0, fields | {"reason": report["reason"]})
        return report
    from .domain.adjudication import visible_evidence
    started = perf_counter()
    try:
        rows = [visible_evidence(row) for row in catalog.ready_evidence(document_ids)]
        report.update(rows=len(rows), reason=None)
        report.update(status="ready", added=fusion.fill(rows))
    except Exception as error:  # noqa: BLE001 - registration stands; the pages keep the word search
        report.update(status="failed", added=None, error=type(error).__name__)
    seconds = perf_counter() - started
    report["seconds"] = round(seconds, 3)
    events.emit("dense_index", "ok" if report["status"] == "ready" else "failed", seconds,
                fields | {key: report[key] for key in ("rows", "added")} | ({"error": report["error"]}
                                                                        if "error" in report else {}))
    return report


def configure(fusion):
    """Use ``fusion`` (None = off) instead of reading the environment."""
    status = {"mode": "dense" if fusion is not None else "lexical", "reason": None if fusion is not None else "disabled",
              "device": None, "model": None, "error": None, "model_path": None, "cache_path": None,
              "origin": {}, "load_seconds": None}
    _STATE.update(loaded=True, fusion=fusion, status=status)


def reset():
    """Forget any configuration; the next search reads the environment again."""
    _STATE.update(loaded=False, fusion=None, status=None)


def main(argv=None):
    import argparse
    from .authorization import GRADES, Identity, grade_rank, principal_id
    from .domain.adjudication import visible_evidence
    from .storage import Catalog
    parser = argparse.ArgumentParser(prog="python -m research_harness.dense")
    sub = parser.add_subparsers(dest="command", required=True)
    build = sub.add_parser("build", help="embed one principal's authorized current pages into a vector cache")
    build.add_argument("db", type=Path)
    build.add_argument("cache", type=Path)
    build.add_argument("model", type=Path)
    build.add_argument("--principal", required=True)
    build.add_argument("--collection", required=True)
    build.add_argument("--device", default=None)
    # 2026-12-09: vectors are only served through scoped views, so the cache covers every grade by default.
    build.add_argument("--grade", choices=GRADES, default=GRADES[-1])
    args = parser.parse_args(argv)
    reader = Identity(principal_id(args.principal), grade=grade_rank(args.grade))
    with Catalog(args.db) as catalog:
        # The same page text the search path passes to lexical(), so the keys match.
        rows = [visible_evidence(row) for row in catalog.candidates(reader, args.collection)]
    added = build_cache(args.cache, rows, LocalEmbedder(args.model, args.device))
    print(json.dumps({"rows": len(rows), "added": added}))


if __name__ == "__main__":
    main()
