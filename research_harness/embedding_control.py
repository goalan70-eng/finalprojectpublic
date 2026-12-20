"""Share local model weights while keeping search settings and indexes per workspace."""
from contextlib import nullcontext
import os
import sqlite3
from threading import Lock, Thread

from . import dense, kure
from .storage import Catalog
from .topic_matching import Matcher


MODEL_ERRORS = (ImportError, OSError, RuntimeError, sqlite3.Error, ValueError)


def configuration(args):
    return dense.settings(getattr(args, "db", None), model=getattr(args, "dense_model", None),
                          cache=getattr(args, "dense_cache", None), device=getattr(args, "dense_device", None),
                          enabled=False if getattr(args, "no_dense", False) or getattr(args, "no_embeddings", False) else None)


def site_mode(args):
    if getattr(args, "no_embeddings", False) or not getattr(args, "ui_dir", None):
        return None
    settings = configuration(args)
    if (os.environ.get(kure.MODEL_ENV)
            or (settings.enabled and settings.model and settings.model.is_dir() and dense.library_available())
            or (getattr(args, "visual_layout_config", None) and os.environ.get("AKASHA_VISUAL_IMAGE_MODEL"))):
        return getattr(args, "embedding_choice", None) or "on"
    return None


class Models:
    def __init__(self, args, mode, loader):
        self.args = args
        self.mode = mode
        self.load = loader
        self.lock = Lock()
        self.template = None

    def get(self):
        with self.lock:
            if self.template is None:
                template = self.load(self.args)
                check_model(template["embedder"], template.get("visual_image_encoder"))
                self.template = template
            return self.template


def check_model(text, image=None):
    if os.environ.get(kure.MODEL_ENV):
        kure.preload(wait=True)
    elif text is None and image is None:
        raise RuntimeError("Embedding model unavailable")


def choice(app):
    with app.embedding_settings_lock:
        return {"embedding_choice": app.embedding_mode, "embedding_search_enabled": app.embedding_search_enabled,
                "embedding_revision": app.embedding_revision, "embedding_failed": app.embedding_failed}


def set_search(app, enabled):
    # Search preference never modifies vectors or the encoder, even during a batch.
    with app.embedding_settings_lock:
        if app.embedding_search_enabled != enabled:
            app.embedding_search_enabled = enabled
            app.embedding_revision += 1


def set_mode(app, mode, *, failed=False):
    with app.embedding_settings_lock:
        app.embedding_mode = mode
        app.embedding_failed = failed
        app.embedding_revision += 1


def progress(app, catalog, documents):
    """Count only the current reader's documents. Never return IDs, file names or model paths."""
    if app.embedding_loading:
        return {"state": "loading"}
    if app.embedding_failed:
        return {"state": "failed"}
    if app.no_embeddings:
        return {"state": "off"}
    visual = app.visual_embedding_status(documents.values()) if hasattr(app, "visual_embedding_status") else {}
    if dense.active() is None and not kure.auto_model():
        return {"state": "visual" if getattr(app.live_visual, "image_encoder", None) else "untracked", **visual}
    indexed = pages = failures = 0
    pending = partial = False
    for document, version in documents.items():
        if app.semantic_status:
            job = app.semantic_status(document)
        else:
            job = app.embedding_jobs.get(document)
            if job and job["version"] != version:
                job = None
        if not job:
            pages += catalog.searchable_page_count(document)
            partial = True
            continue
        state = job["state"]
        indexed += job["indexed_pages"]
        pages += job["indexed_pages"] if state == "completed" else catalog.searchable_page_count(document)
        failures += state == "failed"
        pending |= state in ("queued", "indexing", "waiting_for_text")
        partial |= state == "cancelled"
    state = "indexing" if pending else "partial" if failures or partial else "ready"
    return {"state": state, "indexed": indexed, "pages": pages, "failures": failures, **visual}


def connect(app, template):
    """Update consumers that keep direct references to a workspace's search model."""
    fusion = dense.active()
    if app.topic_discovery:
        app.topic_matcher = Matcher(fusion, index_path=dense.default_cache(app.db))
    if app.visual_index is not None:
        app.visual_index.fusion = None
        app.visual_index.attach_semantic(app.visual_dense_cache, fusion)
    if app.live_visual is not None:
        app.live_visual.fusion = fusion
        app.live_visual.image_encoder = template.get("visual_image_encoder")
        app.live_visual.reranker = template.get("visual_reranker")


def change(app, enabled):
    """Called with the workspace memory and embedding lock held, between indexing batches."""
    if app.embedding_mode == ("on" if enabled else "off") and not app.embedding_failed:
        return False
    if not enabled and app.no_embeddings:
        set_mode(app, "off")
        return False
    template = {}
    if enabled:
        if hasattr(app, "memory"):
            template = app.embedding_models.get()
            replacement = dense.workspace_state(template, dense.default_cache(app.db))
            if template["embedder"] is not None and replacement["fusion"] is None:
                raise RuntimeError("Embedding cache unavailable")
        else:
            replacement = app.standalone_embeddings
            if replacement is None:
                replacement = dense.load_state(configuration(app.embedding_models.args))
                check_model(replacement["fusion"])
                app.standalone_embeddings = replacement
    else:
        if not hasattr(app, "memory"):
            app.standalone_embeddings = dense.search_state().copy()
        replacement = dense.load_state(dense.settings(enabled=False))
    # A disabled workspace must never see another workspace's KURE configuration.
    app.no_embeddings = True
    app.embedding_jobs = {}
    dense.search_state().update(replacement)
    connect(app, template)
    app.no_embeddings = not enabled
    set_mode(app, "on" if enabled else "off")
    app.coverage_kept = None
    return True


def backfill(app, documents, *, retry=False):
    """Queue visible versions for single-user/account sites. Caller holds embedding_lock."""
    if app.no_embeddings or not (kure.auto_model() or dense.active() is not None):
        return
    for document, version in documents.items():
        old = app.embedding_jobs.get(document)
        if retry and not (old and old["state"] == "failed"):
            continue
        if old and old["version"] == version and old["state"] in ("queued", "indexing"):
            continue
        app.embedding_jobs[document] = {"state": "queued", "version": version, "indexed_pages": 0}
    if app.embedding_worker and app.embedding_worker.is_alive():
        return
    if not any(job["state"] == "queued" for job in app.embedding_jobs.values()):
        return

    def run():
        with app.memory.active() if hasattr(app, "memory") else nullcontext():
            while True:
                with app.embedding_lock:
                    if app.embedding_worker is not worker:
                        return
                    queued = next(((doc, job) for doc, job in app.embedding_jobs.items()
                                   if job["state"] == "queued"), None)
                    if not queued:
                        app.embedding_worker = None
                        return
                    document, job = queued
                    job["state"] = "indexing"
                try:
                    with Catalog(app.db) as catalog:
                        _fill_document(app, catalog, document, job, worker)
                except Exception:
                    # A bad document must not prevent processing the rest of the queue.
                    job["state"] = "failed"
                    print("Document embedding failed", flush=True)

    worker = Thread(target=run, name="workspace-vector-fill", daemon=True)
    app.embedding_worker = worker
    worker.start()


def _fill_document(app, catalog, document, job, worker):
    cursor = 0
    while True:
        # Do not hold the setting lock while encoding. OFF invalidates even an immediate OFF -> ON.
        if app.current_versions(catalog).get(document) != job["version"]:
            job["state"] = "cancelled"
            return
        if app.embedding_worker is not worker or app.embedding_jobs.get(document) is not job:
            return
        if folder := kure.auto_model():
            report = kure.index_batch(app, catalog, document, cursor, folder)
        else:
            report = dense.index_document_quantum(catalog, document, cursor)
        if not report or not report["indexed"]:
            job["state"] = "completed" if job["indexed_pages"] == catalog.searchable_page_count(document) else "failed"
            return
        cursor = report["last"]
        job["indexed_pages"] += report["indexed"]
