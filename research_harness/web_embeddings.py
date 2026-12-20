"""Workspace-local switches and search coverage reporting."""
import json
import os

from . import dense, embedding_control, embedding_search, kure
from .domain.adjudication import visible_evidence
from .storage import Catalog


class EmbeddingRoutes:
    def configure_embeddings(self, catalog):
        app = self.app
        if not app.embedding_models:
            return self.denied(403)
        body = self.body({"enabled", "initial", "search"})
        if set(body) == {"search"} and type(body["search"]) is bool:
            embedding_control.set_search(app, body["search"])
            return self.embedding_settings(catalog)
        enabled, initial = body.get("enabled"), body.get("initial", False)
        if "search" in body or type(enabled) is not bool or type(initial) is not bool:
            raise ValueError("Invalid embedding choice")
        with app.embedding_lock:
            # Two tabs may open the same new workspace. The first answer wins.
            if not initial or app.embedding_mode == "ask":
                app.embedding_loading = enabled and app.no_embeddings
                try:
                    changed = embedding_control.change(app, enabled)
                except embedding_control.MODEL_ERRORS:
                    embedding_control.set_mode(app, app.embedding_mode, failed=True)
                    return self.json(503, {"status": "failed", "error": "embedding_unavailable"})
                finally:
                    app.embedding_loading = False
                if changed or enabled:
                    documents = app.current_versions(catalog) if enabled else {}
                    if app.guest:
                        self.server.accounts.switch_embeddings(self.guest_job_scope, documents, retry=not changed)
                    elif enabled:
                        embedding_control.backfill(app, documents, retry=not changed)
                    if enabled:
                        app.ocr.schedule(catalog, refresh=True)
        return self.embedding_settings(catalog)

    def embedding_settings(self, catalog):
        app = self.app
        return self.json(200, {"status": "ready", **embedding_control.choice(app),
                               "embedding_progress": embedding_control.progress(app, catalog, app.current_versions(catalog))})


SEARCH_PUBLIC = ("mode", "reason", "device", "model", "pages", "missing", "queries", "error", "last_failure")


def search_status(app, catalog, *, operator=False):
    """Which search can answer this server's principal and why.

    Counted over the principal's own current pages only. ``operator`` adds local paths and where each
    setting came from (start line only, not the browser).
    """
    if os.environ.get(kure.MODEL_ENV):
        rows = [visible_evidence(row) for row in app.scope.candidates(catalog)]
        if app.no_embeddings:
            report = {"mode": "lexical", "reason": "model_unavailable" if app.embedding_failed else "disabled",
                      "pages": len(rows), "missing": None}
        else:
            report = kure.search_coverage(app.db, rows)
            if not embedding_search.enabled() or not app.embedding_search_enabled:
                report.update(mode="lexical", reason="search_disabled")
        return {key: report.get(key) for key in SEARCH_PUBLIC} | {
            "device": "cpu", "model": "KURE-Sparse-nano", "document_engine": kure.document_engine()}
    report = dense.status() | search_coverage(app, catalog)
    if report["mode"] == "dense" and (not embedding_search.enabled() or not app.embedding_search_enabled):
        report.update(mode="lexical", reason="search_disabled")
    elif report["mode"] == "dense" and report["missing"]:
        report.update(mode="lexical", reason="vectors_missing")
    keys = SEARCH_PUBLIC + (("model_path", "cache_path", "origin", "load_seconds") if operator else ())
    return {key: report.get(key) for key in keys}


def search_coverage(app, catalog):
    """``dense.coverage`` over the principal's current pages, kept until those pages or the vector cache change.

    Counting reads every readable page (6363 on the trial catalog: 1.4-1.6 s), and the question screen and its book
    both ask on every opening. The pages follow from the visible document versions, the vectors from what the cache
    holds; while both are as they were, the count is too. A read that raced a change keeps the older key, so the next
    request counts again.
    """
    scope = app.scope
    versions = catalog.visible_versions(scope.identity, scope.collection, scope.document_ids)
    words = tuple((doc, (catalog.pdf_progress(doc) or {}).get("processed_pages")) for doc in versions)
    key = (tuple(versions.items()), words, dense.cache_stamp())
    with app.lock:
        kept = app.coverage_kept
    if kept is not None and kept[0] == key:
        return dict(kept[1])
    found = dense.coverage([visible_evidence(row) for row in scope.candidates(catalog)])
    with app.lock:
        app.coverage_kept = (key, found)
    return dict(found)


def search_line(app):
    with Catalog(app.db) as catalog:
        return json.dumps({"search": search_status(app, catalog, operator=True)}, ensure_ascii=False)
