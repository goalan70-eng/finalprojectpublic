"""Source discovery from the local KURE E cache for this catalog."""
from collections import defaultdict
from contextlib import closing
from hashlib import file_digest, sha256
from io import BytesIO
from itertools import batched
import argparse
import importlib.util
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
from threading import Event, Lock, Thread
from time import monotonic
from weakref import ref
from zipfile import BadZipFile

from . import dense, kure_index, kure_openvino, kure_revision, workspace_memory
from .domain.evidence_search import comparison_parts

LOG = logging.getLogger(__name__)
MODEL_ENV = "RH_KURE_MODEL"
COMPARISON_ENV = "RH_KURE_COMPARISON"
PREVIEW_ENV = "RH_KURE_PREVIEW"
FAST_ENV = "RH_KURE_FAST"
REFINE_ENV = "RH_KURE_REFINE"
PREVIEW_WAIT_SECONDS = .18
PRELOAD_ENV = "RH_KURE_PRELOAD"
PRIORITY_ENV = "RH_KURE_PRIORITY"
QUERY_WAIT_SECONDS = 1.5
FOREGROUND_WAIT_SECONDS = .25
SHARED_QUERY_WAIT_SECONDS = 3.0
MANIFEST = Path(__file__).with_name("kure-assets.json")
REVISION = "a2ad884bbb6e8d03f3b5f3973548047bdffb27d4"
V2_ID = f"kure-e:{REVISION}:fp32:384:48:masked-prefix:v2"
CACHE_ID = f"kure-e:{REVISION}:fp32:384:48:masked-prefix:csr16:v3"
QUERY_PREFIX = "[Q] "
DOC_PREFIX = "[D] "
WINDOW, OVERLAP, BATCH = 384, 48, 2


def cache_identity():
    if not kure_openvino.configured():
        return CACHE_ID
    # Changing padding and batch boundaries can change FP32 rounding. Never
    # silently mix vectors across these layouts, including in revision caches.
    suffix = ":doc-batch1" if kure_openvino.single_window() else ""
    return f"{CACHE_ID}:{kure_openvino.IDENTITY}{suffix}"


def document_batch_size():
    # The foreground handoff runs after every inference. Bound its wait to one
    # window on the VM without changing document chunking or query batching.
    return 1 if kure_openvino.single_window() else BATCH


def document_engine():
    return "openvino" if kure_openvino.configured() else "torch"


def cache_paths(catalog_path):
    path = Path(catalog_path).resolve()
    return tuple(workspace_memory.windows_disk_path(path.with_name(path.name + suffix))
                 for suffix in (".kure-v3.sqlite3", ".kure-ov-v3.sqlite3", ".kure-ov-b1-v3.sqlite3"))


def cache_path(catalog_path):
    torch, openvino, single = cache_paths(catalog_path)
    if kure_openvino.single_window():
        return single
    return openvino if kure_openvino.configured() else torch


def _v2_path(path):
    return path.with_name(path.name.removesuffix(".kure-v3.sqlite3") + ".kure-v2.sqlite3")


def forget(catalog_path):
    kure_revision.cache.discard(Path(catalog_path))
    for path in cache_paths(catalog_path):
        kure_index.cache.discard(path)


def paragraph_chunks(tokenizer, text):
    from bisect import bisect_left, bisect_right

    offsets = tokenizer(text, add_special_tokens=False, return_offsets_mapping=True,
                        verbose=False)["offset_mapping"]
    starts = [start for start, end in offsets if end > start]
    if not starts:
        return [text]
    boundaries = sorted({0, len(text), *starts})
    preferred = [m.end() for m in re.finditer(r"\n[ \t]*\n|\n", text)]
    capacity = WINDOW - len(tokenizer(DOC_PREFIX, verbose=False)["input_ids"]) - 4
    result, left = [], 0
    while left < len(text):
        i = bisect_left(starts, left)
        end = starts[i + capacity] if i + capacity < len(starts) else len(text)
        early = starts[min(i + int(capacity * .78), len(starts) - 1)]
        preferred_index = bisect_right(preferred, end) - 1
        if end < len(text) and preferred_index >= 0 and early < preferred[preferred_index]:
            end = preferred[preferred_index]
        while end > left and len(tokenizer(DOC_PREFIX + text[left:end], verbose=False)["input_ids"]) > WINDOW:
            end = boundaries[max(0, bisect_left(boundaries, end) - 2)]
        if end <= left:
            raise ValueError("KURE chunk cannot fit")
        result.append(text[left:end])
        if end == len(text):
            return result
        next_left = starts[max(i + 1, bisect_left(starts, end) - OVERLAP)]
        left = max(left + 1, next_left)
    return result


class Encoder:
    _after_batch = None
    _openvino = None

    def __init__(self, model_dir, *, after_batch=None):
        self._after_batch = after_batch
        model_dir = Path(model_dir)
        manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        if manifest["revision"] != REVISION:
            raise ValueError("KURE manifest revision mismatch")
        for name, digest in manifest["files"].items():
            with (model_dir / name).open("rb") as source:
                if file_digest(source, "sha256").hexdigest() != digest:
                    raise ValueError(f"KURE asset failed integrity check: {name}")
        if graph := kure_openvino.configured():
            self.tokenizer = kure_openvino.Tokenizer(model_dir)
            self._openvino = kure_openvino.Documents(graph, REVISION)
            return

        import torch
        from transformers import AutoModelForMaskedLM, AutoTokenizer
        from .cpu_budget import threads
        torch.set_num_threads(threads())
        self.tokenizer = AutoTokenizer.from_pretrained(model_dir, local_files_only=True, trust_remote_code=False)
        self.model = AutoModelForMaskedLM.from_pretrained(
            model_dir, local_files_only=True, trust_remote_code=False, use_safetensors=True,
            dtype=torch.float32).to("cpu").eval()
        code = model_dir / "pooling.py"
        spec = importlib.util.spec_from_file_location("akasha_pinned_kure_pooling", code)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        parameters = json.loads((model_dir / "1_ShiftedTopKSpladePooling/config.json").read_text(encoding="utf-8"))
        self.pool = module.ShiftedTopKSpladePooling(**parameters)
        self._canonical = torch.as_tensor(self.pool.canonical_ids, dtype=torch.long)
        self._masked = torch.as_tensor(self.pool.masked_vocab_ids, dtype=torch.long)

    def _pool(self, batch, logits):
        """The pinned max pool can apply monotone transforms once per vocabulary ID."""
        import torch

        pool = self.pool
        if (os.environ.get(FAST_ENV, "on") != "on" or pool.pooling_strategy != "max"
                or pool.top_k is not None or pool.activation_function != "relu"):
            return pool(dict(batch, token_embeddings=logits))["sentence_embedding"]
        valid = batch["attention_mask"].bool()
        for token in pool.prefix_token_ids:
            valid &= batch["input_ids"] != token
        # Inference owns this tensor. Ignore padding and query/document prefixes.
        logits[~valid] = -torch.inf
        peak = (logits.amax(dim=1) - pool.logit_shift).relu().log1p()
        peak.index_fill_(-1, self._masked, 0.)
        folded = peak.new_zeros((len(peak), pool.embedding_dimension))
        return folded.scatter_reduce_(-1, self._canonical.expand_as(peak), peak, reduce="amax", include_self=False)

    def token_ids(self, texts, prefix):
        return self.tokenizer([prefix + text for text in texts], truncation=False,
                              verbose=False)["input_ids"]

    def vectors(self, ids):
        if self._openvino is not None:
            return self._openvino.vectors(self.tokenizer, ids)

        import torch
        from scipy.sparse import csr_matrix
        from .cpu_budget import threads

        # Apply a budget change on the inference thread, between serialized batches.
        workers = threads()
        if torch.get_num_threads() != workers:
            torch.set_num_threads(workers)
        batch = self.tokenizer.pad({"input_ids": ids}, return_tensors="pt")
        with torch.inference_mode():
            logits = self.model(**batch).logits
            result = self._pool(batch, logits)
        return csr_matrix(result.float().numpy())

    def query(self, text):
        ids = self.token_ids([text], QUERY_PREFIX)
        if len(ids[0]) > 512:
            raise ValueError("KURE query is too long")
        return self.vectors(ids)

    def queries(self, texts):
        ids = self.token_ids(texts, QUERY_PREFIX)
        if len(ids[0]) > 512:
            raise ValueError("KURE query is too long")
        if any(len(part) > 512 for part in ids[1:]):
            ids = ids[:1]
        matrix = self.vectors(ids)
        return [matrix[i:i+1] for i in range(len(ids))]

    def _document_vectors(self, ids):
        graph = kure_openvino.configured()
        if not graph:
            return self.vectors(ids)
        if self._openvino is not None and self._openvino.path == Path(graph):
            return self.vectors(ids)
        # A process cannot switch a loaded encoder to an unverified graph.
        return kure_openvino.Documents(graph, REVISION).vectors(self.tokenizer, ids)

    def _document_batch(self, ids, reuse=None):
        result = self._document_vectors(ids) if reuse is None else reuse.vectors(ids, self._document_vectors)
        if self._after_batch is not None:
            self._after_batch()
        return result

    def pages(self, rows, *, samples=None, reuse=None):
        from scipy.sparse import vstack

        batches = [paragraph_chunks(self.tokenizer, row.text) for row in rows]
        chunks = self.token_ids([chunk for group in batches for chunk in group], DOC_PREFIX)
        if any(len(ids) > WINDOW for ids in chunks):
            raise ValueError("KURE document chunk is too long")
        grouped = [None] * len(chunks)
        if samples:
            start = 0
            for row, group in zip(rows, batches, strict=True):
                key = dense.row_key(row)
                for offset in range(len(group)):
                    grouped[start + offset] = samples.get((cache_identity(), key, offset))
                start += len(group)
        order = sorted((i for i, matrix in enumerate(grouped) if matrix is None), key=lambda i: len(chunks[i]))
        for batch in batched(order, document_batch_size()):
            matrix = self._document_batch([chunks[i] for i in batch], reuse)
            for offset, i in enumerate(batch):
                grouped[i] = matrix[offset:offset + 1]
        start = 0
        for group in batches:
            stop = start + len(group)
            yield vstack(grouped[start:stop], format="csr")
            start = stop

    def preview(self, rows, *, samples=None, reuse=None):
        """Only three paragraph windows, even when their pages are very long."""
        from scipy.sparse import vstack

        chunks = [(row, index, text) for row in rows
                  for index, text in enumerate(paragraph_chunks(self.tokenizer, row.text))]
        chosen = [chunks[i] for i in sorted({0, len(chunks) // 2, len(chunks) - 1})]
        ids = self.token_ids([text for _, _, text in chosen], DOC_PREFIX)
        if any(len(tokens) > WINDOW for tokens in ids):
            raise ValueError("KURE preview chunk is too long")
        matrix = vstack([self._document_batch(list(part), reuse) for part in batched(ids, document_batch_size())],
                        format="csr")
        # Keep at most three windows in this guest's job. The full index still
        # requires every other window of the same exact visible page.
        if samples is not None:
            for i, (row, offset, _) in enumerate(chosen):
                samples[cache_identity(), dense.row_key(row), offset] = matrix[i:i+1]
        return matrix


def _preview_key(rows):
    # Bind the sample to the complete visible sequence, not just its first page.
    return sha256(("spread3:" + "".join(dense.row_key(r) for r in rows)).encode()).hexdigest()


def _ordered(rows):
    return sorted(rows, key=lambda row: (row.locator.kind, row.locator.number, row.evidence_id))


def document_previews(catalog, document):
    from .domain.adjudication import visible_evidence
    rows = [visible_evidence(row) for row in catalog.ready_evidence([document])]
    return {_preview_key(_ordered(rows))} if len(rows) > 3 else set()


def forget_vectors(catalog_path, keys, previews):
    """A withdrawal applies to inactive engines too, including any legacy read path."""
    forget(catalog_path)
    torch, *engines = cache_paths(catalog_path)
    reports = [dense.forget_vectors(path, keys, preview_keys=previews)
               for path in (torch, *engines, _v2_path(torch)) if path.is_file()]
    if not reports:
        return {"status": "no_cache"}
    for report in reports:
        if report["status"] == "not_cleaned":
            return report
    return {"status": "cleaned", "removed": sum(r.get("removed", 0) for r in reports),
            "file_space": "reclaimed" if all(r.get("file_space") == "reclaimed" for r in reports)
            else "not_reclaimed"}


def build_preview(path, rows, encoder_factory, *, samples=None, reuse=None):
    """A sample must never make an incomplete page or document look indexed."""
    from scipy.sparse import save_npz

    if len(rows) <= 3:
        return 0
    rows = _ordered(rows)
    key = _preview_key(rows)
    with closing(dense._connect(path, write=True)) as db:
        with db:
            db.execute("INSERT OR IGNORE INTO meta VALUES ('model',?)", (cache_identity(),))
            if dense._identity(db) != cache_identity():
                raise ValueError("KURE preview identity differs")
            db.execute("CREATE TABLE IF NOT EXISTS previews (key TEXT PRIMARY KEY, vector BLOB NOT NULL)")
            if db.execute("SELECT 1 FROM previews WHERE key=?", (key,)).fetchone():
                return 0
        encoder = encoder_factory()
        options = {"reuse": reuse} if reuse is not None and hasattr(encoder, "_document_batch") else {}
        matrix = encoder.preview(rows, samples=samples, **options)
        if reuse is not None:
            reuse.check()
        blob = BytesIO()
        save_npz(blob, matrix, compressed=False)
        with db:
            db.execute("INSERT OR IGNORE INTO previews VALUES (?,?)", (key, blob.getvalue()))
        return matrix.shape[0]


def preview_documents(catalog, allowed, question, model_dir, *, query=None):
    """Offer separate document hints, never add provisional pages to BM25 evidence."""
    if not preview_enabled() or not allowed:
        return []
    try:
        filename = next((name for _, schema, name in catalog.db.execute("PRAGMA database_list")
                         if schema == "main"), None)
        if not filename or not (path := cache_path(filename)).is_file():
            return []
        groups = defaultdict(list)
        for row in allowed:
            groups[row.document_id, row.version].append(row)
        owners = {}
        for rows in groups.values():
            if len(rows) > 3:
                ordered = _ordered(rows)
                owners[_preview_key(ordered)] = ordered[0]
        if not owners:
            return []
        vectors = {}
        with closing(dense._connect(path, timeout=.05)) as db:
            db.execute("BEGIN")
            if dense._identity(db) != cache_identity():
                return []
            for batch in batched(owners, dense.LOOKUP_CHUNK):
                marks = ",".join("?" * len(batch))
                vectors.update(db.execute(f"SELECT key, vector FROM previews WHERE key IN ({marks})", batch))
        if not vectors:
            return []
        if query is None:
            query, _ = _runtime.query(model_dir, question, preview=True)
        if query is None:
            return []
        scores = _page_scores(vectors, query)
        return [owners[key] for key in sorted(scores, key=lambda k: (-scores[k], dense._tie(owners[k])))
                if scores[key] > 0][:5]
    except (OSError, sqlite3.Error, ImportError, KeyError, ValueError, RuntimeError, BadZipFile):
        return []


def _migrate(previous, batch):
    """Read only eligible exact-text keys. The previous index stays read-only."""
    from scipy.sparse import load_npz

    migrated = {}
    try:
        with closing(dense._connect(previous, timeout=.05)) as db:
            db.execute("BEGIN")
            if dense._identity(db) != V2_ID:
                return {}
            marks = ",".join("?" * len(batch))
            for key, blob in db.execute(f"SELECT key,vector FROM vectors WHERE key IN ({marks})",
                                        [k for k, _ in batch]):
                migrated[key] = kure_index.pack(key, load_npz(BytesIO(blob)))
    except (OSError, sqlite3.Error, KeyError, TypeError, ValueError, BadZipFile, EOFError):
        return {}  # Rebuild damaged or incompatible old pages from the source.
    return migrated


def build(path, rows, encoder_factory, *, samples=None, reuse=None):
    """Write one complete document at a time. Compatible pages are reused."""

    by_document = defaultdict(dict)
    for row in rows:
        by_document[row.document_id][dense.row_key(row)] = row
    encoder = None
    added = 0
    previous = _v2_path(path)
    migrate = not kure_openvino.configured() and previous.is_file()
    with closing(dense._connect(path, write=True)) as db:
        with db:
            db.execute("INSERT OR IGNORE INTO meta VALUES ('model',?)", (cache_identity(),))
            if dense._identity(db) != cache_identity():
                raise ValueError("KURE cache identity differs; rebuild it in a new catalog directory")
            kure_index.prepare(db)
        for group in by_document.values():
            existing = dense.existing_keys(db, group)
            missing = [(key, row) for key, row in group.items() if key not in existing]
            if not missing:
                continue
            entries = []
            for batch in batched(missing, 8):
                if migrate:
                    migrated = _migrate(previous, batch)
                    entries.extend(migrated.items())
                    batch = [(key, row) for key, row in batch if key not in migrated]
                    if not batch:
                        continue
                if encoder is None:
                    encoder = encoder_factory()
                group_rows = [row for _, row in batch]
                options = {"samples": samples} if samples else {}
                if reuse is not None and hasattr(encoder, "_document_batch"):
                    options["reuse"] = reuse
                matrices = encoder.pages(group_rows, **options)
                for (key, _), matrix in zip(batch, matrices, strict=True):
                    entries.append((key, kure_index.pack(key, matrix)))
            if reuse is not None:
                reuse.check()
            with db:
                inserted = db.executemany("INSERT OR IGNORE INTO vectors VALUES (?,?)", entries)
            # total_changes also includes the snapshot invalidation trigger.
            added += inserted.rowcount
    return added


def ready_vectors(path, rows):
    return _read_vectors(path, sorted({dense.row_key(row) for row in rows}))


def search_coverage(catalog_path, rows):
    """Count only the caller's authorized page keys, without reading vectors or encoding a query."""
    keys = [dense.row_key(row) for row in rows]
    path = cache_path(catalog_path)
    legacy = not path.is_file() and not kure_openvino.configured()
    if legacy:
        path = _v2_path(path)
    available = set()
    if keys and path.is_file():
        try:
            with closing(dense._connect(path, timeout=.05)) as db:
                db.execute("BEGIN")
                if dense._identity(db) == (V2_ID if legacy else cache_identity()):
                    available = dense.existing_keys(db, keys)
        except (OSError, sqlite3.Error):
            return {"mode": "lexical", "reason": "index_unavailable", "pages": len(keys), "missing": None}
    missing = sum(key not in available for key in keys)
    if not missing and keys:
        mode, reason = "kure_e", None
    elif available and not legacy and os.environ.get("RH_KURE_PARTIAL", "on") == "on":
        mode, reason = "kure_partial", "index_incomplete"
    else:
        mode, reason = "lexical", "index_incomplete" if keys else "no_candidates"
    return {"mode": mode, "reason": reason, "pages": len(keys), "missing": missing}


def topic_scores(catalog_path, references, forms):
    """Score the first windows of a bounded sample of authorized indexed pages in one query batch."""
    rows = [row for row, _ in references]
    stored = ready_vectors(cache_path(catalog_path), rows)
    if not stored or not forms:
        return {}
    matrix, offsets = kure_index.unpack((key, stored[key]) for key in map(dense.row_key, rows))
    reference = None
    for start, (_, weight) in zip(offsets[:-1], references, strict=True):
        first = matrix[start:start+1]
        length = float(first.multiply(first).sum()) ** .5
        if length:
            weighted = first * (weight / length)
            reference = weighted if reference is None else reference + weighted
    if reference is None:
        return {}
    queries, _ = _runtime.query(auto_model(), tuple(forms))
    if queries is None or len(queries) != len(forms):
        return {}
    scores = {}
    for form, query in zip(forms, queries, strict=True):
        norm = float(query.multiply(query).sum()) ** .5
        if norm:
            scores[form] = float(query.multiply(reference).sum()) / norm
    return scores


def _read_vectors(path, keys, *, identity=None):
    """Check every distinct authorized key before copying any page payloads."""
    if not keys or not path.is_file():
        return None
    vectors = {}
    with closing(dense._connect(path, timeout=.05)) as db:
        db.execute("BEGIN")
        if dense._identity(db) != (identity or cache_identity()):
            return None
        # Keep the existence checks and reads in one snapshot. A new upload
        # can otherwise force us to discard all the vectors already copied.
        for batch in batched(keys, dense.LOOKUP_CHUNK):
            parameters = ",".join("?" * len(batch))
            count, = db.execute(f"SELECT count(*) FROM vectors WHERE key IN ({parameters})", batch).fetchone()
            if count != len(batch):
                return None
        for batch in batched(keys, dense.LOOKUP_CHUNK):
            parameters = ",".join("?" * len(batch))
            vectors.update(db.execute(f"SELECT key, vector FROM vectors WHERE key IN ({parameters})", batch))
    return vectors


class Runtime:
    """Serialize inference, with one bounded handoff slot and nonblocking model loading."""
    def __init__(self):
        self._init = Lock()
        self._compute = Lock()
        self._indexing = Event()
        self._preview_waiter = Lock()
        self._handoff = Lock()
        self._pending = None
        self._model = None
        self._loading = False
        self._loaded = Event()
        self._retry_at = 0.0

    def _load(self, folder):
        try:
            model = Encoder(folder, after_batch=self._yield_query)
        except Exception as error:  # Optional model setup must leave BM25 available.
            LOG.warning('KURE model initialization failed (%s)', type(error).__name__)
            with self._init:
                self._retry_at = monotonic() + 60
        else:
            with self._init:
                self._model = model
        finally:
            with self._init:
                self._loading = False
                self._loaded.set()

    def preload(self, folder, *, retry=False):
        """Start at most one local load. The server can serve BM25 immediately."""
        with self._init:
            if self._model is not None or self._loading or (not retry and monotonic() < self._retry_at):
                return
            self._loading = True
            self._loaded.clear()
            try:
                Thread(target=self._load, args=(folder,), name="kure-load", daemon=True).start()
            except RuntimeError:
                self._loading = False
                self._retry_at = monotonic() + 60
                self._loaded.set()
                LOG.warning("KURE loader unavailable")

    def ensure_ready(self, folder):
        """An explicit request can retry a failed load without waiting for the automatic cooldown."""
        self.preload(folder, retry=True)
        if not self._loaded.wait(180) or self._model is None:
            raise RuntimeError("KURE model unavailable")

    def _yield_query(self):
        # Keep _compute locked against other jobs. Only the selected request
        # may run the encoder, on its own thread, until it signals completion.
        with self._handoff:
            slot, self._pending = self._pending, None
        if slot is not None:
            ready, done = slot
            ready.set()
            done.wait()

    def index(self, folder, path, rows, *, preview=False, samples=None, reuse=None):
        """Load once, and serialize GPU-free page batches with foreground queries."""
        def encoder():
            with self._init:
                start = self._model is None and not self._loading and monotonic() >= self._retry_at
                if start:
                    self._loading = True
                    self._loaded.clear()
                wait = self._loading
            if start:
                self._load(folder)
            elif wait:
                self._loaded.wait(180)
            if self._model is None:
                raise RuntimeError("KURE model unavailable")
            return self._model

        with self._compute:
            self._indexing.set()
            try:
                return (build_preview if preview else build)(path, rows, encoder, samples=samples, reuse=reuse)
            finally:
                self._indexing.clear()
                # Covers migration, cache hits and exceptions without another batch.
                self._yield_query()

    def query(self, folder, question, *, preview=False):
        self.preload(folder)
        with self._init:
            model = self._model
            if model is None:
                return None, "model_loading" if self._loading else "model_unavailable"

        def encode():
            if isinstance(question, tuple):
                return model.queries(question), None
            return model.query(question), None

        # The hosted demo has multiple independent visitors. Wait for another query
        # without claiming the one handoff slot reserved for an indexing job.
        shared = not preview and os.environ.get("RH_KURE_SHARED_QUERIES") == "on"
        wait = SHARED_QUERY_WAIT_SECONDS if shared and not self._indexing.is_set() else 0
        if self._compute.acquire(timeout=wait):
            try:
                return encode()
            finally:
                self._compute.release()
        if wait or not self._preview_waiter.acquire(timeout=QUERY_WAIT_SECONDS if shared else 0):
            return None, "model_busy"
        try:
            if not self._indexing.is_set():
                # Two interactive requests may overlap. Bound the wait instead
                # of starting a second encoder or queuing an arbitrary backlog.
                if (preview or os.environ.get(PRIORITY_ENV, "on") != "on"
                        or not self._compute.acquire(timeout=FOREGROUND_WAIT_SECONDS)):
                    return None, "model_busy"
                try:
                    return encode()
                finally:
                    self._compute.release()
            if os.environ.get(PRIORITY_ENV, "on") != "on":
                if not preview or not self._compute.acquire(timeout=PREVIEW_WAIT_SECONDS):
                    return None, "model_busy"
                try:
                    return encode()
                finally:
                    self._compute.release()
            ready, done = Event(), Event()
            try:
                with self._handoff:
                    if not self._indexing.is_set():
                        return None, "model_busy"
                    self._pending = ready, done
                if not ready.wait(PREVIEW_WAIT_SECONDS if preview else QUERY_WAIT_SECONDS):
                    return None, "model_busy"
                return encode()
            finally:
                done.set()
                with self._handoff:
                    self._pending = None
        finally:
            self._preview_waiter.release()


_runtime = Runtime()


def release_openvino(*, disabled=False):
    """Never compete with a query, the indexer or its foreground handoff."""
    runtime = _runtime
    engine = getattr(runtime._model, "_openvino", None)
    if not isinstance(engine, kure_openvino.Documents) or not runtime._compute.acquire(blocking=False):
        return
    try:
        engine.release(disabled=disabled)
    finally:
        runtime._compute.release()


def preload(*, wait=False):
    folder = os.environ.get(MODEL_ENV)
    if folder and wait:
        _runtime.ensure_ready(folder)
    elif folder and os.environ.get(PRELOAD_ENV, "on") == "on":
        _runtime.preload(folder)


def auto_model():
    if os.environ.get("RH_KURE_AUTOINDEX") == "on":
        return os.environ.get(MODEL_ENV)
    return None


def preview_enabled():
    return bool(auto_model()) and os.environ.get(PREVIEW_ENV, "on") == "on"


def index_preview(app, catalog, document, folder, samples, *, stats=None):
    from .domain.adjudication import visible_evidence
    version = app.current_versions(catalog).get(document)
    if not version:
        return 0
    rows = [visible_evidence(row) for row in catalog.ready_evidence([document])]
    if any(row.version != version for row in rows):
        return 0
    reuse = kure_revision.begin(app, catalog, document, version, cache_identity())
    count = _runtime.index(folder, cache_path(app.db), rows, preview=True, samples=samples, reuse=reuse)
    if stats is not None:
        stats["reused_chunks"] = reuse.reused if reuse else 0
    return count


class VectorCapacityError(RuntimeError):
    """SQLite could not grow the vector store. Text search remains available."""


def storage_pressure(app, remaining):
    """Estimate from allocated non-free pages. The SQLite limit is authoritative."""
    limit = getattr(getattr(app, "memory", None), "byte_limits", {}).get("vectors")
    if not limit or remaining <= 0:
        return False
    try:
        with closing(dense._connect(cache_path(app.db), timeout=.05)) as db:
            db.execute("BEGIN")
            pages = db.execute("PRAGMA page_count").fetchone()[0]
            free = db.execute("PRAGMA freelist_count").fetchone()[0]
            size = db.execute("PRAGMA page_size").fetchone()[0]
            count, payload = db.execute("SELECT count(*),sum(length(vector)) FROM vectors").fetchone()
        used = (pages - free) * size
        # Exclude the fixed metadata and previews from the per-location slope.
        return bool(count and used + remaining * (payload / count + size / 2) > limit)
    except (OSError, sqlite3.Error):
        return False


def index_ocr(db, folder, page):
    """Use the normal per-text cache without changing native page coverage."""
    return _runtime.index(folder, cache_path(db), [page])


def index_batch(app, catalog, document, after, folder, limit=2, *, samples=None):
    """Only the current guest can schedule their own visible upload."""
    from .domain.adjudication import visible_evidence
    version = app.current_versions(catalog).get(document)
    if not version:
        raise ValueError("Document is no longer available")
    rows = [visible_evidence(row) for row in catalog.ready_evidence([document], after=after, limit=limit)]
    if any(row.version != version for row in rows):
        raise ValueError("Document changed during KURE indexing")
    reuse = kure_revision.begin(app, catalog, document, version, cache_identity()) if rows else None
    try:
        added = _runtime.index(folder, cache_path(app.db), rows, samples=samples, reuse=reuse) if rows else 0
    except sqlite3.Error as exc:
        if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL:
            raise VectorCapacityError("KURE vector storage is full") from exc
        raise
    return {"indexed": len(rows), "added": added, "last": rows[-1].locator.number if rows else after,
            "reused_chunks": reuse.reused if reuse else 0}


def _score_queries(vectors, queries):
    """Decode each authorized page once for the original and optional parts."""
    import numpy as np
    from scipy.sparse import load_npz, vstack

    scores = [{} for _ in queries]
    column = (vstack(queries, format="csr") if len(queries) > 1 else queries[0]).T
    for keys in batched(vectors, 64):
        pages = [load_npz(BytesIO(vectors[key])) for key in keys]
        lengths = [page.shape[0] for page in pages]
        if 0 in lengths:
            raise ValueError("Empty KURE page")
        # Only the one score per chunk becomes dense. Implicit zero scores
        # participate in the maximum exactly like a single sparse page.
        values = (vstack(pages, format="csr") @ column).toarray()
        maxima = np.maximum.reduceat(values, np.cumsum([0, *lengths[:-1]]), axis=0)
        for target, maxima_column in zip(scores, maxima.T, strict=True):
            target.update(zip(keys, map(float, maxima_column), strict=True))
    return scores


def _page_scores(vectors, query):
    return _score_queries(vectors, [query])[0]


def _queries(question, model_dir, parts):
    if parts and os.environ.get(FAST_ENV, "on") == "on" and hasattr(_runtime._model, "queries"):
        return _runtime.query(model_dir, (question, *parts))
    query, reason = _runtime.query(model_dir, question)
    if query is None:
        return None, reason
    queries = [query]
    try:
        for part in parts:
            extra, _ = _runtime.query(model_dir, part)
            if extra is None:
                return [query], None
            queries.append(extra)
    except (ValueError, RuntimeError):
        return [query], None
    return queries, None


def _rank_queries(path, index, question, model_dir, compare):
    """Memoize only complete inputs, never evidence, scores or a transient fallback."""
    comparison = compare and os.environ.get(COMPARISON_ENV, "on") == "on"
    parts = comparison_parts(question) if comparison else ()
    model = _runtime._model
    if (model is None or not isinstance(index, kure_index.Index) or index.matrix.format != "csc"
            or os.environ.get(kure_index.QUERY_CACHE_ENV, "on") != "on"):
        return _queries(question, model_dir, parts)

    inputs = (cache_identity(), os.fsdecode(model_dir), QUERY_PREFIX, os.environ.get(FAST_ENV, "on"),
              comparison, question, parts)
    key = (ref(model), sha256(json.dumps(inputs).encode()).digest())
    cached = kure_index.cache.get_queries(path, index, key)
    if cached is not None:
        return cached, None
    queries, reason = _queries(question, model_dir, parts)
    if (reason is None and queries is not None and len(queries) == 1 + len(parts)
            and model is _runtime._model and all(q.shape == (1, index.matrix.shape[1]) for q in queries)):
        kure_index.cache.put_queries(path, index, key, queries)
    return queries, reason


def _cover_parts(ranked, part_scores, allowed, keys, scores):
    """Keep the first three results and cover complementary subqueries."""
    if not part_scores or not allowed:
        return ranked
    chosen = ranked[:3]
    for part in part_scores:
        i = min(range(len(allowed)), key=lambda i: (-part[keys[i]], dense._tie(allowed[i])))
        row = allowed[i]
        if part[keys[i]] > 0 and all(row.evidence_id != old.evidence_id for old, _ in chosen):
            chosen.append((row, scores[keys[i]]))
    ids = {row.evidence_id for row, _ in chosen}
    return chosen + [hit for hit in ranked if hit[0].evidence_id not in ids]


def _leaders(values, allowed, count):
    """Keep all boundary ties until the ordinary document/location tie-break."""
    import numpy as np

    scores = np.asarray(values)
    if scores.shape != (len(allowed),) or not np.isfinite(scores).all():
        raise ValueError("Invalid KURE scores")
    if count >= len(allowed):
        candidates = np.flatnonzero(scores > 0)
    else:
        cut = scores.max() if count == 1 else np.partition(scores, -count)[-count]
        candidates = np.flatnonzero(scores >= cut if cut > 0 else scores > 0)
    return sorted(candidates.tolist(), key=lambda i: (-float(scores[i]), dense._tie(allowed[i])))[:count]


def _ranked_hits(allowed, values, limit, *, refine_index=None, query=None):
    if not allowed or limit <= 0:
        return []
    scores, *parts = values
    # A subquery may select a page below the overall cutoff, even with a zero main score.
    winners = [i for part in parts for i in _leaders(part, allowed, 1)]
    count = len(allowed) if refine_index is not None else min(len(allowed), limit)
    while True:
        positions = _leaders(scores, allowed, count)
        ranked = [(allowed[i], float(scores[i])) for i in positions]
        ranked = _cover_parts(ranked, parts, [allowed[i] for i in winners], winners, scores)
        if refine_index is not None and len(positions) > 5:
            from . import kure_refine
            by_id = {row.evidence_id: i for i, row in enumerate(allowed)}
            order = [by_id[row.evidence_id] for row, _ in ranked]
            order = kure_refine.consensus(refine_index, query, positions, order, allowed)
            ranked = [(allowed[i], scores[i]) for i in order]
        seen = set()
        unique = []
        for row, score in ranked:
            location = (row.version, row.locator.kind, row.locator.number)
            if location not in seen:
                unique.append((row, float(score)))
                seen.add(location)
            if len(unique) == limit:
                return unique
        if len(positions) < count or count == len(allowed):
            return unique
        # Aliases of a physical location occupied slots. Fill from the full ranking.
        count = len(allowed)


def rank(catalog, allowed, question, limit, model_dir, *, scope=None, partial=None):
    """Rank authorized rows. Only a caller merging full-scope BM25 may opt into partial results."""
    filename = next(name for _, schema, name in catalog.db.execute("PRAGMA database_list") if schema == "main")
    if not allowed:
        if filename:
            forget(filename)
        return None, "no_candidates"
    if not filename:
        return None, "index_unavailable"
    try:
        keys = [dense.row_key(row) for row in allowed]
        path = cache_path(filename)
        def load(rows, row_keys, available=None):
            # Even identical content may belong to different authorized document IDs.
            selection = None if scope is None else sha256(json.dumps(
                [(r.document_id, r.evidence_id) for r in rows]).encode()).digest()
            return kure_index.load(path, cache_identity(), row_keys, scope, selection, available=available)

        available = set() if partial is not None else None
        index = load(allowed, keys, available)
        if index is None and available:
            ready = []
            ready_keys = []
            for row, key in zip(allowed, keys, strict=True):
                if key in available:
                    ready.append(row)
                    ready_keys.append(key)
                else:
                    partial.missing.add(row.evidence_id)
            # Revalidate the exact subset against a fresh snapshot before scoring.
            allowed, keys = ready, ready_keys
            index = load(allowed, keys)
            if index is None:
                return None, "index_incomplete"
        if index is None:
            # Existing pre-indexed installations may search a complete v2 until
            # the first v3 build. Never combine generations or fill missing rows.
            old = (None if path.exists() or kure_openvino.configured() else
                   _read_vectors(_v2_path(path), sorted(set(keys)), identity=V2_ID))
            if old is None:
                return None, "index_incomplete"
        queries, reason = _rank_queries(path, index, question, model_dir, limit >= 5 and len(keys) > 5)
        if queries is None:
            return None, reason
        if partial is not None and partial.missing:
            partial.query = queries[0]
        if index is None:
            values = [[s[k] for k in keys] for s in _score_queries(old, queries)]
        else:
            values = index.score(queries)
        refine = (os.environ.get(REFINE_ENV) == "on" and limit >= 5 and isinstance(index, kure_index.Index))
        if refine:
            from . import kure_refine
            kure_refine.separate(index, queries, values, allowed)
        return _ranked_hits(allowed, values, limit, refine_index=index if refine else None, query=queries[0]), None
    except (OSError, sqlite3.Error, ImportError, KeyError, ValueError, RuntimeError, BadZipFile, EOFError):
        return None, "model_or_index_unavailable"


def main(argv=None):
    from .domain.adjudication import visible_evidence
    from .storage import Catalog

    parser = argparse.ArgumentParser(description="Build an offline KURE E cache for an existing catalog.")
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--model", default=os.environ.get(MODEL_ENV), type=Path)
    parser.add_argument("--document", action="append", help="Existing document ID, repeat for multiple documents.")
    parser.add_argument("--disk-postings", action="store_true",
                        help="Build a disk inverted index for this exact set of locations.")
    args = parser.parse_args(argv)
    if not args.db.is_file() or args.model is None:
        parser.error("an existing --db and a verified local --model are required")
    with Catalog(args.db) as catalog:
        rows = [visible_evidence(row) for row in catalog.ready_evidence(args.document)]
    if not rows:
        parser.error("the selected catalog scope has no ready text locations")
    total = build(cache_path(args.db), rows, lambda: Encoder(args.model))
    if args.disk_postings:
        from . import kure_postings
        with closing(dense._connect(cache_path(args.db), write=True)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            kure_postings.build(db, cache_identity(), [dense.row_key(row) for row in rows])
    print(json.dumps({"model_revision": REVISION, "locations": len(rows), "added": total}))


if __name__ == "__main__":
    main()
