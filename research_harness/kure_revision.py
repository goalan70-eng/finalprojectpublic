"""Short-lived document batches for authorized local re-indexing. No source text or tokens retained."""

from collections import OrderedDict
from hashlib import sha256
import json
import os
from pathlib import Path
from threading import Lock
from time import monotonic

from . import kure_index


MEMORY_ENV = "RH_KURE_REVISION_MB"
IDLE_SECONDS = 1800


def _budget():
    try:
        if int(os.getenv(kure_index.MEMORY_ENV, "128")) <= 0:
            return 0
        return min(256, max(0, int(os.getenv(MEMORY_ENV, "32")))) * 1024 * 1024
    except ValueError:
        return 0


class Cache:
    """Bound all workspaces together. Retire in-flight writers on invalidation."""

    def __init__(self):
        self.lock = Lock()
        self.data = OrderedDict()
        self.size = 0
        self.generation = 0

    def _remove(self, key):
        self.size -= len(self.data.pop(key)[1]) + 512

    def discard(self, path):
        with self.lock:
            self.generation += 1
            for key in [k for k in self.data if k[0] == path]:
                self._remove(key)

    def _trim(self, now, budget):
        while self.data:
            first = next(iter(self.data))
            if self.size <= budget and self.data[first][0] > now:
                break
            self._remove(first)

    def read(self, key, generation):
        with self.lock:
            now = monotonic()
            self._trim(now, _budget())
            if generation != self.generation or key not in self.data:
                return None
            _, value = self.data.pop(key)
            self.data[key] = now + IDLE_SECONDS, value
            return value

    def write(self, key, value, generation):
        with self.lock:
            now, budget = monotonic(), _budget()
            if generation != self.generation or len(value) + 512 > budget:
                return
            if key in self.data:
                self._remove(key)
            self.size += len(value) + 512
            self.data[key] = now + IDLE_SECONDS, value
            self._trim(now, budget)


cache = Cache()


def _previous(app, current, entry):
    if entry["relationship"] == "revision":
        return entry["target_document_id"]
    if entry["relationship"] != "separate" or not app.guest or not app.own_upload(current.id):
        return None
    # A guest upload gets a new content ID. Its exact label is only a lookup hint.
    # It never establishes a catalog relationship or gives access to another source.
    candidate = None
    for item in app.sources.values():
        if item.document_id == current.document_id:
            break
        if item.label == current.label and item.format == current.format and app.own_upload(item.id):
            candidate = item.document_id
    return candidate


def _policy(catalog, document):
    rules = catalog.db.execute("SELECT principal,effect FROM access_rules WHERE document_id=? "
                               "ORDER BY principal,effect", (document,))
    return [tuple(row) for row in rules]


def _binding(app, catalog, document, version, engine):
    scope = app.scope
    visible = catalog.visible_versions(scope.identity, scope.collection, scope.document_ids)
    if visible.get(document) != (version, True):
        raise ValueError("Document authorization changed during KURE indexing")
    sources = {item.document_id: item for item in app.sources.values()}
    item = sources.get(document)
    if item is None or item.sha != version:
        raise ValueError("KURE upload changed during indexing")
    entry = catalog.catalog_entry(document)
    previous = _previous(app, item, entry)
    rules = _policy(catalog, document)
    grade = catalog.document_grade(document)
    attributes = ("collection", "extractor", "format", "rights", "rights_note")
    settings = [entry[name] for name in attributes]
    marks = [tuple(row) for row in catalog.db.execute(
        "SELECT name,value FROM catalog_marks WHERE name IN ('withdrawals','access_changes') ORDER BY name")]
    grant = [scope.identity.principal, sorted(scope.identity.attributes), scope.identity.grade,
             grade, rules, marks, settings, engine, os.environ.get("RH_KURE_FAST", "on")]

    def key(doc, sha):
        signature = sha256(json.dumps([grant, doc, sha]).encode()).digest()
        return Path(app.db), app.memory.get("kure_owner", object), signature

    donor = None
    if previous in visible and previous in sources and previous != document:
        old_version, live = visible[previous]
        if ((live or entry["relationship"] == "revision") and old_version == sources[previous].sha
                and grade == catalog.document_grade(previous) and rules == _policy(catalog, previous)):
            old = catalog.catalog_entry(previous)
            if settings == [old[name] for name in attributes]:
                donor = key(previous, old_version)
    return key(document, version), donor


class Batches:
    """One preview or page quantum, used synchronously by the background encoder."""

    def __init__(self, resolve):
        self.resolve = resolve
        self.generation = cache.generation
        self.current, self.previous = resolve()
        self.reused = 0

    def check(self):
        if self.resolve() != (self.current, self.previous):
            raise ValueError("KURE authorization changed during indexing")

    def vectors(self, ids, compute):
        # Include batch boundaries, order, prefixes and token lengths. Regrouping
        # the same tokens can change FP32 scores even with identical model weights.
        token = sha256(json.dumps(ids, separators=(",", ":")).encode()).hexdigest()
        saved = None
        if self.previous is not None:
            self.check()
            saved = cache.read((*self.previous, token), self.generation)
        if saved is None:
            result = compute(ids)
            saved = kure_index.pack(token, result)
        else:
            result, _ = kure_index.unpack([(token, saved)])
            self.reused += len(ids)
        cache.write((*self.current, token), saved, self.generation)
        return result


def begin(app, catalog, document, version, engine):
    if not _budget() or not hasattr(app, "memory"):
        return None
    return Batches(lambda: _binding(app, catalog, document, version, engine))
