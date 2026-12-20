"""Upload job state, registration outcomes and post-registration indexing."""

from contextvars import copy_context
from importlib.metadata import PackageNotFoundError
import sqlite3
import sys
from threading import Thread
from types import SimpleNamespace

from . import dense, embedding_control
from .authorization import GRADES
from .contracts import Failure
from .events import EventWriteFailed, Events


class Publication:
    """Run the application's registration backend, then schedule the applicable follow-up work."""

    def publish(self, catalog, key, original=None, *, scheduled=False, cancelled=None, continuation=False):
        with self.upload_lock, self.lock:
            # Make the pending transition atomic with respect to removal of a failed attempt.
            item = self.sources.get(key)
            if item is None:
                return 409, {"status": "failed", "error": "grade_changed"}
            if not scheduled and self.jobs.get(key, {}).get("status") == "pending":
                return 202, {"status": "pending", "source_id": key, "access_grade": GRADES[item.grade]}
            if not scheduled:
                self.ensure_document_slot(catalog, retry=item)
            self.jobs[key] = {"status": "pending", "source_id": key, "phase": "extracting"}
        response = self._registration_response(catalog, key, item, original, scheduled, cancelled, continuation)
        status, body = response
        try:
            if status == 200:
                self._index_registered(catalog, key, item, body)
        finally:
            # Polling must see the final job state even when a follow-up step raises.
            with self.lock:
                self.jobs[key] = body
                if body["status"] in ("ready", "failed", "unsupported"):
                    self.remember_upload_failure(item, body["status"] != "ready")
        if status == 200:
            self._schedule_background(item, body)
        return response

    def _registration_response(self, catalog, key, item, original, scheduled, cancelled, continuation):
        args = SimpleNamespace(source=item.path, rights=item.rights, rights_note=item.rights_note,
                               collection=item.collection, allow=sorted(item.policy.allow),
                               deny=sorted(item.policy.deny), expected_sha256=item.sha,
                               relationship=item.relationship, label=item.label, actor=self.identity,
                               access_grade=item.grade, cancelled=cancelled, workspace_spans=None,
                               # Keep a physical page ID even when OCR is currently switched off.
                               # Empty pages remain excluded from native text search.
                               visual_pages=self.live_visual is not None or self.ocr.available)
        response = 500, {"status": "failed", "error": "registration_failed", "source_id": key}
        try:
            result = self._register_source(catalog, args, item, key, original, scheduled, cancelled, continuation)
            body = {field: result[field] for field in ("document_id", "version", "format", "created", "work")}
            if "indexing" in result:
                body["indexing"] = result["indexing"]
            # The grade the report is stored at: an approved-list report keeps the list's grade, whatever the
            # uploader chose (2026-12-09 review).
            stored = catalog.document_grade(body["document_id"])
            body["access_grade"] = GRADES[item.grade if stored is None else stored]
            response = 200, dict(body, status="ready", source_id=key)
        except Failure as error:
            if error.code == "not_found_or_denied":
                response = 404, {"status": "denied", "error": "not_found_or_denied"}
            else:
                status = "unsupported" if error.code == "unsupported_format" else "failed"
                response = 422, {"status": status, "error": error.code, "stage": error.stage, "source_id": key}
                if hasattr(error, "work"):
                    response[1]["work"] = error.work
        except PackageNotFoundError:
            response = 422, {"status": "failed", "error": "pdf_dependency_unavailable", "source_id": key}
        except (OSError, sqlite3.Error) as error:
            # 2026-12-08: a log that cannot be written is named as the cause (the CLI already does).
            code = "event_write_failed" if isinstance(error, EventWriteFailed) else "registration_failed"
            if scheduled and getattr(error, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL:
                response = 413, {"status": "failed", "error": "workspace_catalog_limit",
                                 "stage": "storage", "source_id": key}
            else:
                response = 500, {"status": "failed", "error": code, "source_id": key}
            if hasattr(error, "work"):
                response[1]["work"] = error.work
        except Exception as error:
            # 2026-12-08: any other error (a reader bug, a reading that does not fit its schema) used to leave the
            # job "pending" until restart and the browser without a reply. The job ends failed; the traceback still
            # goes to the operator's console.
            if self.guest:
                print("Guest document registration failed", flush=True)
            else:
                sys.excepthook(*sys.exc_info())
            if hasattr(error, "work"):
                response[1]["work"] = error.work
        return response

    def _index_registered(self, catalog, key, item, body):
        progress = body.get("indexing")
        more_text = progress and progress["state"] == "indexing"
        document = body["document_id"]
        if not progress and key.startswith("up-") and self.upload_dir is not None:
            catalog.keep_upload_file(document, str(item.path), key)
        if not more_text or progress["searchable_pages"] > 0:
            self._index_searchable(catalog, document)
        if not more_text:
            self._tag_registered(catalog, document, key)

    def _index_searchable(self, catalog, document):
        if self.background_index is not None:
            if not self.topic_recommendations:
                self.background_index(document)
        elif self.embedding_models:
            with self.embedding_lock:
                version = self.current_versions(catalog).get(document)
                if version:
                    embedding_control.backfill(self, {document: version})
        elif not self.no_embeddings:
            dense.index_documents(catalog, [document], Events(self.events))

    def _tag_registered(self, catalog, document, key):
        # A live guest topic worker consumes the same authorized text for
        # all facets. Standalone and restore paths still tag immediately.
        if not self.facets_with_topics:
            self.auto_tag(document, key, catalog=catalog)
        if not self.topic_recommendations and self.tagging_model() is not None:
            context = copy_context()
            thread = Thread(target=context.run, args=(self.auto_tag, document, key), daemon=True, name="auto-tag")
            with self.lock:
                self.tagging[document] = thread
            thread.start()

    def _schedule_background(self, item, body):
        progress = body.get("indexing")
        if item.format == "pdf" and (not progress or progress["state"] == "complete"):
            self.ocr.enqueue(body["document_id"], body["version"], refresh=True)
        if self.topic_recommendations and self.background_index is not None:
            self.background_index(body["document_id"])
        if (item.format == "pdf" and self.background_visual
                and (not progress or progress["state"] == "complete")):
            self.background_visual(item)
