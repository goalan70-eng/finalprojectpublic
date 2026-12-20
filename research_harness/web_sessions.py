"""Authenticate accounts and scope guest operations to a leased workspace."""

from contextlib import nullcontext
import os
from urllib.parse import parse_qs, urlsplit

from . import ai_doc_analysis, dense, embedding_control, guest_backup, kure, visual_read
from .chat_context import CONTEXT_LIMITS
from .guest_workspaces import GuestWorkspaces
from .storage import Catalog
from .web_catalog import forget_upload
from .web_contract import PREFIX, UPLOAD_GRADE, choice_limit


def embedding_capability(app):
    """Describe configuration, independent of the current page's search preference or index progress."""
    if app.no_embeddings:
        return "disabled"
    with app.memory.active() if hasattr(app, "memory") else nullcontext():
        if (os.environ.get(kure.MODEL_ENV) or dense.active() is not None
                or getattr(app.live_visual, "image_encoder", None) is not None):
            return "available"
    return "unavailable"


class SessionRoutes:
    def workspace_dispatch(self, path, target):
        accounts = self.server.accounts
        if isinstance(accounts, GuestWorkspaces):
            # A client can immediately start its next upload or open a citation.
            # Send mutation receipts only after releasing the upload and workspace leases.
            if self.command != "POST" or path not in (
                f"{PREFIX}/uploads", f"{PREFIX}/registrations",
                f"{PREFIX}/workspace/remove-documents", f"{PREFIX}/workspace/restore",
            ):
                return self.guest_dispatch(path, target, accounts)
            self.deferred = []
            try:
                self.guest_dispatch(path, target, accounts)
            finally:
                receipts, self.deferred = self.deferred, None
            if receipts:
                return self.json(*receipts[0])
            return
        name = f"akasha_auth_{self.server.server_port}"
        token = self.session_token(name)
        cookie = f"Path=/; HttpOnly; SameSite=Strict"
        if path == f"{PREFIX}/login" and self.command == "POST":
            body = self.body({"username", "password"})
            code, fresh = accounts.login(body.get("username"), body.get("password"), token)
            if code == 429:
                return self.json(429, {"status": "failed", "error": "login_throttled"}, [("Retry-After", "60")])
            if fresh is None:
                return self.json(401, {"status": "denied", "error": "invalid_credentials"})
            return self.json(200, {"status": "ready"}, [
                ("Set-Cookie", f"{name}={fresh}; {cookie}; Max-Age={accounts.SESSION_SECONDS}")])
        if path == f"{PREFIX}/logout" and self.command == "POST":
            self.body(set())
            accounts.revoke(token)
            return self.json(200, {"status": "ready"}, [("Set-Cookie", f"{name}=; {cookie}; Max-Age=0")])
        protected = path.startswith(PREFIX + "/")
        if not protected and self.command != "GET":
            return self.denied()
        if not protected and path not in ("/", "/index.html", "/start.html"):
            return self.static(path)
        app, state = accounts.resolve(token)
        if app is None:
            if protected:
                return self.login_required()
            return self.reply(303, b"", "text/plain; charset=utf-8", [("Location", "/login.html")])
        if not protected:
            return self.static(path)
        self.workspace_app, self.session, self.account_token = app, state, token
        self.grade_epoch = app.grade_epoch
        if path == f"{PREFIX}/session" and self.command == "GET":
            return self.json(200, {"status": "ready", "api_version": "v1", "authenticated": True,
                                   "shortcut_hint": not state.shortcut_hint_shown,
                                   "feedback": app.feedback.settings(), "question_history": True, "context_limits": CONTEXT_LIMITS, "embedding_search": embedding_capability(app),
                                   **embedding_control.choice(app)})
        return self.scoped_api(path, target)

    def guest_dispatch(self, path, target, guests):
        name = f"akasha_guest_{self.server.server_port}"
        token = self.session_token(name)
        cookie = "Path=/; HttpOnly; SameSite=Strict; Secure"
        if not path.startswith(PREFIX + "/"):
            return self.static(path) if self.command == "GET" else self.denied()
        if path == f"{PREFIX}/session" and self.command == "GET":
            current = token if self.server.public_host else guests.session(token)
            if current is None:
                return self.json(503, {"status": "failed", "error": "workspace_capacity"})
            headers = [] if current == token else [("Set-Cookie", f"{name}={current}; {cookie}")]
            payload = {"status": "ready", "api_version": "v1", "guest": True, "workspace_tasks": True,
                       "question_history": True, "context_limits": CONTEXT_LIMITS, "remove_uploads": True}
            payload["workspace_backup"] = self.server.guest_backup is not None
            if self.server.entry is not None:
                payload["entry_lock"] = True
                if self.server.public_host:
                    payload["hosted_demo"] = True
                    payload["workspace_expires"] = guests.expiry(current)
            if self.server.guest_backup:
                payload["workspace_backup_bytes"] = guest_backup.BackupLimits.for_capacity(guests.capacity).archive
            payload["topic_recommendations"] = bool(getattr(self.server, "topic_recommendations", False))
            if getattr(self.server, "topic_matches", False):
                payload["topic_matches"] = True
                payload["auto_topics"] = self.server.auto_topics
            if getattr(guests, "topic_luna", None) is not None and not guests.topic_luna.uses_api:
                payload["topic_luna"] = True
                payload["topic_luna_min_batch"] = guests.topic_luna.min_batch
                payload["topic_luna_margin"] = guests.topic_luna.margin
            if getattr(self, "source_navigation", False):
                payload["source_navigation"] = True
            with guests.lease(current) as guest:
                if guest is None:
                    return self.login_required()
                chat = self.active_reader(guest.app)
                if guest.app.topic_luna and guest.app.topic_luna.broker.uses_api:
                    from .topic_api import describe as describe_review
                    payload["tag_review"] = describe_review(guest.app)
                elif guest.app.topic_luna and guest.app.auto_topics:
                    payload["auto_topic_luna"] = guest.app.topic_luna.require_all
                payload["feedback"] = guest.app.feedback.settings()
                payload["shortcut_hint"] = not guest.question.shortcut_hint_shown
                payload["embedding_search"] = embedding_capability(guest.app)
                payload.update(embedding_control.choice(guest.app))
                if chat is not None and getattr(chat, "supports_tools", True):
                    payload["guest_chat"] = chat.provider
                if self.server.guest_chat_choices:
                    from .guest_connections import describe
                    payload["guest_connection"] = describe(guest.app, chat)
                    payload["guest_chat_choices"] = list(self.server.guest_chat_choices)
                if guest.app.identity.grade == UPLOAD_GRADE:
                    payload["topic_setup"] = not guest.question.topic_setup_done
                if guest.app.live_visual is not None:
                    payload["visual_auto"] = True
                for feature in ("visual_index", "visual_layout", "visual_luna_replay"):
                    if getattr(guest.app, feature) is not None:
                        payload["visual_deep_replay" if feature == "visual_luna_replay" else feature] = True
                if visual_read.renderer_available():
                    payload["visual_preview"] = True
                if self.visual_read_ready(guest.app)[0]:
                    payload["visual_read"] = True
            if guests.capacity:
                payload["limits"] = guests.capacity.public_limits()
                payload["question_document_limit"] = choice_limit(guests.capacity)
            return self.json(200, payload, headers)
        with guests.lease(token) as guest:
            if guest is None:
                return self.login_required()
            if path == f"{PREFIX}/workspace/backup-progress" and self.command == "GET":
                if target.query or not self.server.guest_backup:
                    return self.denied()
                return self.json(200, guest.backup_progress or {"phase": "idle"})
            if guest.backup_busy:
                return self.json(429, {"status": "failed", "error": "workspace_backup_busy"})
            if path == f"{PREFIX}/workspace/reset" and self.command == "POST":
                if self.body({"confirm"}).get("confirm") is not True:
                    raise ValueError("Guest reset confirmation required")
                guests.reset(token)
                return self.json(200, {"status": "ready"}, [
                    ("Set-Cookie", f"{name}=; {cookie}; Max-Age=0")])
            self.workspace_app, self.session, self.account_token = guest.app, guest.question, token
            self.guest_job_scope = guest
            self.grade_epoch = guest.app.grade_epoch
            openssl = self.server.guest_backup
            workspace = f"{PREFIX}/workspace"
            if path == f"{workspace}/remove-documents" and self.command == "POST":
                if target.query:
                    raise ValueError("Workspace comes from the session")
                body = self.body({"sources", "confirm"})
                keys = body.get("sources")
                if (body.get("confirm") is not True or not isinstance(keys, list) or not keys
                        or not all(isinstance(key, str) for key in keys) or len(set(keys)) != len(keys)):
                    raise ValueError("Confirm a non-empty selection of distinct uploads")
                # Use the same exclusive lease as restore. No indexing, upload or question may
                # still be reading the guest's files while they are withdrawn.
                with guests.backup_lease(guest) as acquired:
                    if not acquired:
                        return self.guest_busy()
                    return self.remove_guest_documents(guest, keys)
            if openssl and path == f"{workspace}/backup-contract" and self.command == "GET":
                return self.json(200, {"status": "ready", "available": True, "scope": "current_workspace",
                                       "format_version": 1, "method": "POST",
                                       "max_bytes": guest_backup.BackupLimits.for_capacity(guests.capacity).archive,
                                       "export": f"{workspace}/export", "restore": f"{workspace}/restore",
                                       "algorithm": "ML-KEM-768", "restore_mode": "replace"})
            if openssl and self.command == "POST" and path in (f"{workspace}/export", f"{workspace}/restore"):
                if target.query:
                    raise ValueError("Workspace comes from the session")
                with guests.backup_lease(guest) as acquired:
                    if not acquired:
                        return self.json(429, {"status": "failed", "error": "workspace_backup_busy"})
                    return guest_backup.handle(self, guests, guest, path.rsplit("/", 1)[-1],
                                               openssl, self.server.backup_provenance)
            if path == f"{PREFIX}/workspace/tasks" and self.command == "GET":
                if target.query:
                    raise ValueError("Workspace comes from the session")
                with guest.app.memory.active(), Catalog(guest.app.db) as catalog:
                    return self.json(200, {"status": "ready", "tasks": guests.task_snapshot(guest, catalog)})
            parts = path.split("/")
            if guests.capacity and self.command == "POST" and len(parts) == 6 and parts[3] == "registrations" and parts[5] == "cancel":
                self.body(set())
                if not guest.app.own_upload(parts[4]) or not guests.cancel_registration(guest, parts[4]):
                    return self.denied()
                return self.json(200, {"status": "ready"})
            if self.command == "POST" and path in (f"{PREFIX}/uploads", f"{PREFIX}/registrations"):
                if not guest.upload.acquire(blocking=False):
                    return self.guest_busy()
                try:
                    if not guests.upload_slots.acquire(blocking=False):
                        return self.guest_busy()
                    try:
                        return self.scoped_api(path, target)
                    finally:
                        guests.upload_slots.release()
                finally:
                    guest.upload.release()
            return self.scoped_api(path, target)

    def remove_guest_documents(self, guest, keys):
        app = guest.app
        if not app.guest or app.identity.grade != UPLOAD_GRADE:
            return self.denied(403)
        with app.memory.active(), Catalog(app.db) as catalog:
            versions = app.current_versions(catalog)
            items = []
            # Validate the whole selection before the first write. Paths and identifiers
            # come only from the current guest's registered originals.
            for key in keys:
                item = app.visible_source(catalog, key)
                if (not item or not app.own_upload(key) or versions.get(item.document_id) != item.sha
                        or item.path != app.upload_dir / f"{item.sha}.{item.format}"
                        or catalog.upload_file(item.document_id) != (str(item.path), key)):
                    return self.denied()
                items.append(item)
            if any(item.document_id in app.tagging for item in items):
                return self.guest_busy()
            vector_keys = set()
            preview_keys = set()
            cleanup = True
            removed = 0
            try:
                for item in items:
                    vector_keys.update(dense.document_keys(catalog, item.document_id))
                    preview_keys.update(kure.document_previews(catalog, item.document_id))
                    catalog.withdraw(item.document_id)
                    app.ocr.forget(item.document_id)
                    if app.live_visual:
                        guest.visual_queue.pop(item.sha, None)
                        guest.visual_backfill.pop(item.sha, None)
                        guest.visual_failures.discard(item.sha)
                        vector_keys.update(app.live_visual.forget(item.sha))
                    if app.visual_layout and not app.visual_layout.forget(item.document_id, item.sha):
                        cleanup = False
                    if not ai_doc_analysis.purge(app.ai_analysis_dir, item.document_id):
                        cleanup = False
                    if app.topic_luna:
                        app.topic_luna.grant(item.document_id, None)
                    removed += 1
                    guest.semantic.pop(item.document_id, None)
                    guest.semantic_cancelled.discard(item.document_id)
                    guest.topic_failures.discard(item.document_id)
                    guest.index_failures.discard(item.document_id)
                    app.jobs.pop(item.id, None)
                    if forget_upload(item.path, item.id) != "removed":
                        cleanup = False
            finally:
                if removed:
                    removed_items = items[:removed]
                    removed_ids = {item.document_id for item in removed_items}
                    guest.question.forget_documents(removed_ids)
                    app.feedback.forget_documents(removed_ids)
                    app.visual_previews.invalidate_documents({item.document_id for item in removed_items})
                    for item in removed_items:
                        app.manual_regions.forget_version(item.sha)
                    with app.preview_lock:
                        app.previews.clear()
                        app.preview_bytes = 0
                    app.forget_withdrawn_uploads()
                    app.notice_withdrawals(catalog)
                    for report in (dense.forget_vectors(dense.default_cache(app.db), vector_keys),
                                   kure.forget_vectors(app.db, vector_keys, preview_keys)):
                        if report["status"] == "not_cleaned":
                            cleanup = False
            return self.json(200, {"status": "ready", "removed": removed, "cleanup": cleanup})

    def scoped_api(self, path, target):
        with self.app.memory.active(), Catalog(self.app.db) as catalog:
            return self.api(catalog, path.removeprefix(PREFIX + "/").split("/"), parse_qs(target.query))

    def guest_busy(self):
        return self.json(429, {"status": "failed", "error": "workspace_upload_busy"}, [("Retry-After", "2")])

    def session_error(self):
        return "workspace_required" if isinstance(self.server.accounts, GuestWorkspaces) else "login_required"

    def login_required(self):
        self.json(401, {"status": "denied", "error": self.session_error()})

    def backup_contract(self, path):
        if path == ["workspace", "backup-contract"] and self.command == "GET":
            return self.json(200, {"status": "ready", "format_version": 1, "scope": "current_workspace",
                                   "available": False, "method": "POST",
                                   "export": f"{PREFIX}/workspace/export", "restore": f"{PREFIX}/workspace/restore"})
        if path in (["workspace", "export"], ["workspace", "restore"]) and self.command == "POST":
            if urlsplit(self.path).query:
                raise ValueError("Workspace comes from the session")
            self.body(set())
            return self.json(501, {"status": "failed", "error": "workspace_backup_unavailable"})
        return self.denied()
