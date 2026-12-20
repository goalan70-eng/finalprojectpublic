"""Disk-backed, run-scoped workspaces for the login-free demo."""

from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
import os
from pathlib import Path
import shutil
import sqlite3
from threading import BoundedSemaphore, Condition, Event, Lock
from time import monotonic
from uuid import uuid4

from . import demo_documents, dense, embedding_control, index_jobs, kure
from .priority_work import PriorityWorkQueue
from .visual_layout import LayoutWorker
from .storage import Catalog
from .topic_recommendations import analyze_document, needs_review, profile as topic_profile
from .topic_luna import Workspace as TopicReview
from .workspace_memory import windows_disk_path


MIB = 1024 * 1024
MAX_WORKSPACES = 64
MAX_UPLOAD_BYTES = 16 * MIB
MAX_ORIGINAL_BYTES = 32 * MIB
MAX_DOCUMENTS = 16
MAX_CATALOG_BYTES = 96 * MIB
MAX_VECTOR_BYTES = 24 * MIB
MAX_INDEX_JOBS = 8
BACKGROUND_PRIORITY = 40


def lock_run(file):
    """One serving process per guest data directory, including recovery after a crash."""
    if os.name == "nt":
        import msvcrt
        file.seek(0)
        msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)


@dataclass
class Guest:
    path: Path
    app: object
    question: object
    active: int = 0
    preparing_demo: bool = False
    expires: int = 0
    revoked: bool = False
    backup_busy: bool = False
    backup_progress: dict | None = None
    upload: Lock = field(default_factory=Lock)
    indexing: dict[str, str] = field(default_factory=dict)
    index_failures: set[str] = field(default_factory=set)
    semantic: dict = field(default_factory=dict)
    semantic_cancelled: set[str] = field(default_factory=set)
    topic_failures: set[str] = field(default_factory=set)
    registrations: dict[str, Event] = field(default_factory=dict)
    demo_queue: deque[str] = field(default_factory=deque)
    visual_queue: dict = field(default_factory=dict)
    visual_backfill: dict = field(default_factory=dict)
    visual_failures: set = field(default_factory=set)
    scanning: bool = False
    scan_lock: Lock = field(default_factory=Lock)


class GuestWorkspaces:
    def __init__(self, root, open_app, *, capacity=None, backup_enabled=False, topic_luna=None, documents=()):
        self._demo_documents = documents
        self._unclaimed_demo = None
        self.topic_luna = topic_luna
        self.backup_enabled = backup_enabled
        self.capacity = capacity
        root = Path(root).resolve()
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = root / "guest-workspaces-v1"
        self.marker = self.path / ".akasha-guest-run"
        self.guard = (root / ".akasha-guest.lock").open("a+b")
        try:
            lock_run(self.guard)
            if self.path.is_symlink() or (self.path.exists() and not self.path.is_dir()):
                raise ValueError("Invalid guest workspace directory")
            if self.path.exists():
                if not self.marker.is_file() and any(self.path.iterdir()):
                    raise ValueError("Guest directory contains unmanaged files")
                shutil.rmtree(windows_disk_path(self.path, recursive=True))
            self.path.mkdir(mode=0o700)
            self.marker.touch()
        except BaseException:
            self.guard.close()
            raise
        self._open_app = open_app
        self._lock = Lock()
        self._released = Condition(self._lock)
        self._guests = {}
        self._retiring = 0
        self._registration_jobs = 0
        self._semantic_jobs = 0
        self._closed = False
        self._executor = PriorityWorkQueue(workers=capacity.jobs if capacity else 1)
        self._visual_worker = None
        self._visual_jobs = 0
        self.background_compute = Lock()
        self.upload_slots = BoundedSemaphore(2)

    def prepare_demo(self):
        """Build one pristine, unclaimed workspace before the HTTP listener starts."""
        from . import demo_index

        if not self.capacity or self.capacity.workspaces != 1:
            raise ValueError("Prepared demo requires a single-workspace server")
        demo_index.require_sources(self._demo_documents)
        token = self.session(None, preparing=True)
        if not token:
            raise RuntimeError("Cannot prepare a demo in an occupied workspace")
        with self._released:
            guest = self._guests[token]
            next_log = monotonic() + 20
            while guest.active:
                self._released.wait(timeout=20)
                if monotonic() >= next_log:
                    count = sum(job["state"] == "completed" for job in guest.semantic.values())
                    print(f"Demo: {len(self._demo_documents) - len(guest.registrations)} registered, "
                          f"{count}/{len(self._demo_documents)} indexed", flush=True)
                    next_log = monotonic() + 20
        guest.app.ocr.wait_for_pending()
        with guest.app.memory.active(), Catalog(guest.app.db) as catalog:
            result = demo_index.verify(guest.app, catalog, self._demo_documents)
        with self._lock:
            guest.preparing_demo = False
            self._unclaimed_demo = token
        print(f"Demo ready: {result['documents']} PDFs, {result['pages']} indexed pages, "
              f"{result['topics']} topics, {result['ocr']} OCR passages", flush=True)

    def session(self, token, *, preparing=False):
        with self._lock:
            if self._closed:
                return None
            if not preparing and self._unclaimed_demo is not None:
                token, self._unclaimed_demo = self._unclaimed_demo, None
                return token
            if token in self._guests:
                return token
            limit = self.capacity.workspaces if self.capacity else MAX_WORKSPACES
            if len(self._guests) + self._retiring >= limit:
                return None
            key = uuid4().hex
            root = self.path / key
            directory = root
            if self.backup_enabled:
                root.mkdir(mode=0o700)
                directory = root / "workspace-initial"
                directory.mkdir(mode=0o700)
            app = self._open_app(directory, f"guest-{key}")
            token, state = app.browser_session(None, create=True)
            guest = self._guests[token] = Guest(root, app, state, preparing_demo=preparing)
            self._bind(guest, app)
        # Only a newly created session reaches here. Restores and returning tabs keep their own choices.
        if self._demo_documents:
            try:
                with app.memory.active(), Catalog(app.db) as catalog:
                    keys = demo_documents.stage(app, catalog, self._demo_documents)
                    if preparing:
                        from . import demo_index
                        demo_index.seed(app, self._demo_documents)
                if keys:
                    self._queue_demo(guest, keys)
                    state.topic_setup_done = True
            except Exception:
                self.reset(token)
                raise
        return token

    def _bind(self, guest, app):
        app.ocr.guard = guest.scan_lock
        if self.topic_luna is not None and app.topic_discovery:
            from .topic_audit import Harness
            app.topic_luna = TopicReview(
                self.topic_luna, lambda doc, version, key: self._review_current(guest, app, doc, version, key),
                on_approve=lambda job: self._review_current(guest, app, job.document, job.version, job.key, job))
            if self.topic_luna.uses_api:
                from .topic_api import bind
                bind(app, self.topic_luna.default_reader)
            else:
                app.topic_audit = Harness(self.topic_luna)
        app.facets_with_topics = getattr(app, "topic_recommendations", False)
        app.background_index = lambda document, **options: self.enqueue(guest, document, **options)
        app.semantic_status = lambda document: self.semantic_status(guest, document)
        app.prioritize_index = lambda documents: self.prioritize(guest, documents)
        if layout := getattr(app, "visual_layout", None):
            if self._visual_worker is None:
                directory = self.path / "layout-worker"
                directory.mkdir()
                self._visual_worker = LayoutWorker(layout.cfg, directory)
            layout.bind(self._executor, self._visual_worker, lambda: self._admit_visual(guest))
            if getattr(app, "live_visual", None):
                app.background_visual = lambda item: self._queue_visual(guest, app, item)
                app.visual_embedding_status = lambda versions: self._visual_status(guest, versions)

    def _visual_status(self, guest, versions):
        with self._lock:
            return {"visual_pending": sum(len(guest.visual_backfill.get(v, ())) for v in versions),
                    "visual_failures": len(guest.visual_failures.intersection(versions))}

    def _queue_visual(self, guest, app, item):
        with self._lock:
            if self._closed or guest.revoked or guest.app is not app:
                return
            guest.visual_queue.setdefault(item.sha, (item, None))
            self._schedule_visual(guest)

    def _schedule_visual(self, guest):
        # Called under _lock. A queued page does not lease the workspace, so a
        # long scan can yield between pages for backup, restore or withdrawal.
        if (self._closed or guest.revoked or guest.backup_busy or guest.scanning
                or not (guest.visual_queue or guest.visual_backfill)):
            return
        guest.scanning = True
        self._executor.submit(self._scan_visual, guest, priority=BACKGROUND_PRIORITY)

    def _scan_visual(self, guest):
        with guest.scan_lock:
            with self._lock:
                if guest.visual_backfill and not (self._closed or guest.revoked or guest.backup_busy):
                    version, todo = next(iter(guest.visual_backfill.items()))
                    document, page = todo[-1]
                    app = guest.app
                    guest.active += 1
                else:
                    todo = None
            if todo:
                try:
                    with app.embedding_lock, app.memory.active(), Catalog(app.db) as catalog:
                        if not app.no_embeddings and guest.visual_backfill.get(version) is todo:
                            app.visual_layout.embed_page(catalog, document, version, page)
                            if app.live_visual.missing_embeddings(version, page):
                                with self._lock:
                                    guest.visual_failures.add(version)
                except Exception:
                    with self._lock:
                        guest.visual_failures.add(version)
                finally:
                    with self._lock:
                        if guest.visual_backfill.get(version) is todo:
                            todo.pop()
                            if not todo:
                                del guest.visual_backfill[version]
                        guest.scanning = False
                        self._schedule_visual(guest)
                    self._release(guest)
                return
            self._scan_one_page(guest)

    def _scan_one_page(self, guest):
        with self._lock:
            if self._closed or guest.revoked or guest.backup_busy or not guest.visual_queue:
                guest.scanning = False
                return
            version = next(iter(guest.visual_queue))
            item, todo = guest.visual_queue.pop(version)
            app = guest.app
            guest.active += 1
        try:
            with app.memory.active(), Catalog(app.db) as catalog:
                if app.current_versions(catalog).get(item.document_id) != version:
                    todo = None
                    return
                if todo is None:
                    done = app.live_visual.pages(version)
                    todo = [n for n in reversed(catalog.positions(item.document_id, "page")) if n not in done]
                if todo:
                    page = todo.pop()
                    try:
                        app.visual_layout.index_page(catalog, item, page)
                    except Exception:
                        # One unreadable scan must not invalidate registration or later pages.
                        app.live_visual.failed(version, page)
        finally:
            with self._lock:
                guest.scanning = False
                if todo and not guest.revoked:
                    guest.visual_queue[version] = (item, todo)
                self._schedule_visual(guest)
            self._release(guest)

    def _review_current(self, guest, app, document, version, key, approval=None):
        """Recheck access before sending a batch and before accepting its result."""
        with self._lock:
            if (not app.luna_review_available
                    or self._closed or guest.revoked or guest.backup_busy or guest.app is not app
                    or document in guest.semantic_cancelled):
                return False
            guest.active += 1
        try:
            with app.memory.active(), Catalog(app.db) as catalog:
                item = next((src for src in app.sources.values() if src.document_id == document), None)
                stamp = catalog.topic_assignment_stamp(app.collection, document)
                if (not item or item.sha != version or not app.own_upload(item.id)
                        or not app.external_allowed(catalog, item)
                        or app.current_versions(catalog).get(document) != version
                        or (stamp is not None and not app.topic_luna.replacing(document, version, stamp))):
                    return False
                progress = catalog.pdf_progress(document)
                if progress and progress["state"] != "complete":
                    return False
                vocabulary, _, profile = topic_profile(app, catalog)
                if app.auto_topics and catalog.indexed_topic(version, vocabulary.list_id):
                    return False
                record = catalog.topic_recommendations(document, version, profile)
                if not record or record["partial"] or record.get("review_key") != key:
                    return False
                if app.topic_luna.checking(document, key, approval):
                    if catalog.document_grade(document) != 0:
                        return False
                    if approval is None:
                        return True
                    from .indexed_topics import apply_primary

                    def active():
                        with self._lock:
                            return not (self._closed or guest.revoked or guest.app is not app
                                        or guest.backup_busy or document in guest.semantic_cancelled
                                        or not app.luna_review_available)

                    return apply_primary(app, catalog, document, active, approval=approval)
                return approval is None and needs_review(app, catalog, document, record, vocabulary)
        finally:
            self._release(guest)

    def resolve(self, token):
        with self._lock:
            guest = self._guests.get(token)
            return (None, None) if guest is None else (guest.app, guest.question)

    def semantic_status(self, guest, document):
        with self._lock:
            return self._semantic_status(guest, document)

    @staticmethod
    def _semantic_status(guest, document):
        state = guest.semantic.get(document)
        if not state or state.get("_topic_only") or getattr(guest.app, "no_embeddings", False):
            return None
        public = {key: value for key, value in state.items() if key != "last" and not key.startswith("_")}
        if document in guest.semantic_cancelled and state["state"] != "cancelled":
            public["cancel_requested"] = True
        return public

    @contextmanager
    def lease(self, token):
        with self._lock:
            guest = self._guests.get(token)
            if guest is not None:
                guest.active += 1
        try:
            yield guest
        finally:
            if guest is not None:
                self._release(guest)

    def reset(self, token):
        with self._lock:
            guest = self._guests.pop(token, None)
            if guest is None:
                return
            guest.revoked = True
            for cancel in guest.registrations.values():
                cancel.set()
            self._retiring += 1
            delete = guest.active == 0
        if getattr(guest.app, "visual_layout", None) is not None:
            guest.app.visual_layout.revoke()
        guest.app.ocr.close()
        if delete:
            self._remove(guest)

    def _admit_visual(self, guest):
        with self._lock:
            if guest.revoked or self._closed or self._visual_jobs >= MAX_INDEX_JOBS:
                return None
            self._visual_jobs += 1
            guest.active += 1

        def release():
            with self._lock:
                self._visual_jobs -= 1
            self._release(guest)
        return release

    @contextmanager
    def backup_lease(self, guest):
        # Wait for the current page only. Keep the next page from racing an
        # exclusive operation and avoid occupying global upload slots while waiting.
        if not guest.scan_lock.acquire(timeout=5):
            yield False
            return
        try:
            # The last HTTP reader may have sent its reply and still be closing
            # the catalog. Never bypass the exclusive check below.
            with self._released:
                self._released.wait_for(lambda: guest.active == 1 or guest.revoked,
                                        timeout=3 if getattr(guest.app, "hosted", False) else .2)
            with self._exclusive_lease(guest) as acquired:
                yield acquired
        finally:
            guest.scan_lock.release()

    @contextmanager
    def _exclusive_lease(self, guest):
        first = self.upload_slots.acquire(blocking=False)
        second = first and self.upload_slots.acquire(blocking=False)
        acquired = False
        try:
            if second:
                with self._lock:
                    acquired = guest.active == 1 and not guest.revoked and not guest.backup_busy and not self._closed
                    if acquired:
                        guest.backup_busy = True
                        guest.backup_progress = {"phase": "prepare"}
            yield acquired
        finally:
            if acquired:
                with self._lock:
                    guest.backup_progress = None
                    guest.backup_busy = False
                    self._schedule_semantic()
                    self._schedule_visual(guest)
            if second:
                self.upload_slots.release()
            if first:
                self.upload_slots.release()

    def open_restore(self, guest, directory):
        app = self._open_app(directory, guest.app.principal)
        app.ocr.configure(False)  # Only the activated workspace may run background scans.
        if getattr(guest.app, "embedding_mode", None) in ("on", "off"):
            with app.memory.active(), app.embedding_lock:
                embedding_control.change(app, guest.app.embedding_mode == "on")
                app.embedding_search_enabled = guest.app.embedding_search_enabled
                app.embedding_revision = guest.app.embedding_revision + 1
        # The restoring request owns the transaction and fills only missing vectors before activation.
        app.background_index = lambda *args, **kwargs: None
        return app

    def _commit_restore(self, guest, app):
        """Only persistent workspaces need to publish a generation on disk."""

    def activate_restore(self, guest, app, review=None):
        _, state = app.browser_session(None, create=True)
        with self._lock:
            if guest.revoked or not guest.backup_busy:
                raise ValueError("Workspace is unavailable")
            previous = guest.app.db.parent
            if previous.parent != guest.path or app.db.parent.parent != guest.path:
                raise ValueError("Workspace destination is invalid")
            old_layout = guest.app.visual_layout
            # Restoring documents must not change this guest's outgoing transmission policy.
            app.external_block = guest.app.external_block
            kure.forget(guest.app.db)
            self._bind(guest, app)
            # Respect both workspaces' requirements but never restore consent or a model response.
            required = guest.app.topic_luna.require_all if guest.app.topic_luna else guest.app.restored_review_required
            required = required or bool(review and review["required"])
            held = set(review["held"]) if review else set()
            if app.topic_luna:
                app.topic_luna.require_all = required
                for item in app.upload_sources.values():
                    if required or item.sha in held:
                        app.topic_luna.grant(item.document_id, None, required=True)
            else:
                # The local-only server must not silently reclassify a held document on reindex.
                app.restored_review_required = required
                app.restored_topic_holds = {item.sha for item in app.upload_sources.values()
                                            if required or item.sha in held}
            app.ocr.configure(guest.app.ocr.enabled)
            self._commit_restore(guest, app)
            guest.app.ocr.close(wait=False)  # restore already owns scan_lock
            guest.app, guest.question = app, state
            guest.visual_queue.clear()
            guest.visual_backfill.clear()
            guest.visual_failures.clear()
            guest.index_failures.clear()
            guest.semantic.clear()
            guest.semantic_cancelled.clear()
            guest.topic_failures.clear()
        if old_layout is not None:
            old_layout.revoke()
        try:
            shutil.rmtree(windows_disk_path(previous, recursive=True))
        except OSError:
            print("Guest workspace cleanup pending", flush=True)

    def schedule_restored(self, guest):
        for item in guest.app.upload_sources.values():
            if item.format == "pdf":
                guest.app.ocr.enqueue(item.document_id, item.sha)
        # Indexed topics are derived again from the restored, visible content.
        if getattr(guest.app, "background_visual", None):
            for item in guest.app.upload_sources.values():
                if item.format == "pdf":
                    guest.app.background_visual(item)
        if not getattr(guest.app, "auto_topics", False) and (
                getattr(guest.app, "no_embeddings", False) or not kure.auto_model()):
            return False
        # The restore request may still have the previous workspace's search
        # context. Choose the queue from the newly activated workspace.
        with guest.app.memory.active():
            for item in guest.app.upload_sources.values():
                self.enqueue(guest, item.document_id)
        return bool(guest.app.upload_sources)

    def _release(self, guest):
        with self._lock:
            guest.active -= 1
            self._released.notify_all()
            delete = guest.revoked and guest.active == 0
        if delete:
            self._remove(guest)

    def _remove(self, guest):
        kure.forget(guest.app.db)
        # Each directory is created here directly under the marked, exclusively locked run.
        try:
            shutil.rmtree(windows_disk_path(guest.path, recursive=True))
        except OSError:
            # Keep counting the retired workspace if its files could not be removed. Restart retries cleanup.
            print("Guest workspace cleanup pending", flush=True)
        else:
            with self._lock:
                self._retiring -= 1

    def _queue_demo(self, guest, keys):
        # A new single-user workspace reserves just one slot for its entire preset.
        # Keep all waiting files visible and cancellable, including on a duplicate upload.
        with self._lock, guest.app.lock:
            for key in keys:
                guest.app.jobs[key] = {"status": "pending", "phase": "queued", "source_id": key}
                guest.registrations[key] = Event()
            guest.demo_queue.extend(keys)
            self._start_registration(guest, keys[0])

    def _start_registration(self, guest, key):
        self._registration_jobs += 1
        guest.active += 1
        self._executor.submit(self._register, guest, key, guest.registrations[key])

    def queue_registration(self, guest, key, catalog):
        pending = {"status": "pending", "phase": "queued", "source_id": key}
        with self._lock:
            if guest.revoked:
                return 401, {"status": "failed", "error": "workspace_required"}
            if key in guest.registrations:
                return 202, pending
            if self._registration_jobs >= MAX_INDEX_JOBS:
                result = {"status": "failed", "error": "workspace_queue_full", "source_id": key}
                with guest.app.lock:
                    guest.app.jobs[key] = result
                return 429, result
            with guest.app.upload_lock, guest.app.lock:
                item = guest.app.sources.get(key)
                if item is None:
                    return 409, {"status": "failed", "error": "grade_changed"}
                guest.app.ensure_document_slot(catalog, retry=item)
                guest.app.jobs[key] = pending
            guest.registrations[key] = Event()
            self._start_registration(guest, key)
            return 202, pending

    def cancel_registration(self, guest, key):
        with self._lock:
            cancel = guest.registrations.get(key)
            if cancel is None:
                item = guest.app.sources.get(key)
                if item is None:
                    return False
                document = item.document_id
                info = guest.semantic.get(document)
                if document in guest.indexing:
                    guest.semantic_cancelled.add(document)
                    return True
                if info and info["state"] == "queued":
                    info["state"] = "cancelled"
                    info.pop("_samples", None)
                    return True
                return False
            cancel.set()
            return True

    def task_snapshot(self, guest, catalog):
        """Read the existing registration and indexing state of the leased workspace."""
        with self._lock:
            indexing = guest.indexing.copy()
            semantic = {document: self._semantic_status(guest, document) for document in guest.semantic}
            semantic_cancelled = guest.semantic_cancelled.copy()
            failures = guest.index_failures.copy()
            active_registrations = set(guest.registrations)
            cancellable = {key for key, cancel in guest.registrations.items() if not cancel.is_set()}
        with guest.app.lock:
            jobs = guest.app.jobs.copy()
        tasks = []
        for key, job in jobs.items():
            item = guest.app.visible_source(catalog, key)
            if item is None:
                continue
            index_phase = indexing.get(item.document_id)
            code = job.get("error")
            progress = catalog.pdf_progress(item.document_id)
            meaning = semantic.get(item.document_id)
            if progress and progress["state"] != "complete":
                state = progress["state"]
                if state == "indexing":
                    phase = "text_indexing"
                elif key in cancellable and job["status"] == "pending":
                    phase = job["phase"]
                else:
                    phase = state
                tasks.append({"id": key, "name": item.label, "phase": phase, "indexing": progress, "semantic": meaning,
                              "can_cancel": state == "indexing" and key in cancellable,
                              "can_retry": state in ("cancelled", "failed") and key not in active_registrations})
                continue
            if (getattr(guest.app, "live_visual", None) and item.format == "pdf" and job["status"] == "ready"):
                live = guest.app.live_visual
                total = len(catalog.positions(item.document_id, "page"))
                failed, _ = live.problems(item.sha)
                done = len(live.pages(item.sha)) + failed
                if done < total:
                    tasks.append({"id": "visual-" + key, "name": item.label, "phase": "visual_inspection",
                                  "progress": {"done": done, "total": total}})
            if index_phase:
                phase = index_phase
            elif meaning and meaning["state"] in ("queued", "cancelled"):
                phase = "lexical_ready" if meaning["state"] == "queued" else "cancelled"
            elif item.document_id in failures:
                phase = "failed"
            elif job["status"] == "pending":
                phase = job["phase"]
            elif job["status"] == "ready":
                phase = "completed"
            elif job["status"] in ("failed", "unsupported") and code != "registration_cancelled":
                phase = "failed"
            else:
                continue
            tasks.append({"id": key, "name": item.label, "phase": phase,
                          **({"indexing": progress} if progress else {}),
                          "semantic": meaning,
                          "can_cancel": (phase in ("queued", "extracting") and key in cancellable)
                          or (index_phase is not None and item.document_id not in semantic_cancelled)
                          or (meaning is not None and meaning["state"] == "queued"),
                          "can_retry": phase == "cancelled" or (phase == "failed" and (
                              item.document_id in failures or code in ("registration_failed", "workspace_queue_full")))})
        if layout := getattr(guest.app, "visual_layout", None):
            tasks.extend(layout.task_snapshot(catalog, guest.question))
        return tasks

    def _register(self, guest, key, cancel, continuation=False):
        again = False
        try:
            if cancel.is_set() and not continuation:
                with guest.app.lock:
                    guest.app.jobs[key] = {"status": "failed", "error": "registration_cancelled", "source_id": key}
                return
            with self.background_compute, guest.app.memory.active(), Catalog(guest.app.db) as catalog:
                code, body = guest.app.publish(catalog, key, scheduled=True, cancelled=cancel.is_set, continuation=continuation)
                if code == 200 and body.get("indexing", {}).get("state") == "indexing":
                    with self._lock:
                        if not guest.revoked and not self._closed:
                            self._executor.submit(self._register, guest, key, cancel, True)
                            again = True
        except (OSError, sqlite3.Error, ValueError):
            with guest.app.lock:
                guest.app.jobs[key] = {"status": "failed", "error": "registration_failed", "source_id": key}
        finally:
            if not again:
                with self._lock:
                    self._registration_jobs -= 1
                    guest.registrations.pop(key, None)
                    if guest.demo_queue and guest.demo_queue[0] == key:
                        guest.demo_queue.popleft()
                        if guest.demo_queue and not guest.revoked and not self._closed:
                            self._start_registration(guest, guest.demo_queue[0])
                    self._schedule_semantic()
                self._release(guest)

    def _switch_visual_embeddings(self, guest, documents):
        """Change only the vector backfill. Page inspection is independent."""
        live = guest.app.live_visual
        if not live:
            return
        if guest.app.no_embeddings:
            guest.visual_backfill.clear()
            return
        for document, version in documents.items():
            if document in guest.semantic_cancelled or version in guest.visual_backfill:
                continue
            if pages := live.missing_embeddings(version):
                guest.visual_backfill[version] = [(document, n) for n in reversed(pages)]
                guest.visual_failures.discard(version)
        self._schedule_visual(guest)

    def switch_embeddings(self, guest, documents, *, retry=False):
        """Reschedule remaining work between batches. Keep completed vectors and explicit cancellations."""
        with self._lock:
            if guest.revoked or self._closed:
                return
            off = guest.app.no_embeddings
            sparse = None if off else kure.auto_model()
            self._switch_visual_embeddings(guest, documents)
            if not off and not sparse and dense.active() is None:
                return
            for document in tuple(guest.semantic) if off else documents:
                if document in guest.semantic_cancelled:
                    continue
                info = index_jobs.switch_job(guest.semantic.get(document, {}), off=off, sparse=sparse,
                                             retry=retry, submitted=document in guest.indexing,
                                             topics=getattr(guest.app, "topic_recommendations", False))
                if info is None:
                    continue
                # Already submitted workers read this replacement when their turn starts.
                guest.semantic[document] = info
                guest.index_failures.discard(document)
            self._schedule_semantic()
            last_disabled = off and all(item.app.no_embeddings for item in self._guests.values())
        if last_disabled:
            kure.release_openvino(disabled=True)

    def enqueue(self, guest, document, *, retry=False, refresh_topics=False):
        with self._lock:
            off = getattr(guest.app, "no_embeddings", False)
            sparse = None if off else kure.auto_model()
            topic_only = off or (not sparse and dense.active() is None)
            if topic_only and not getattr(guest.app, "topic_recommendations", False):
                return
            if guest.revoked or self._closed or document in guest.indexing:
                return
            info = index_jobs.registration_job(guest.semantic.get(document), topic_only=topic_only, sparse=sparse,
                                               retry=retry, refresh_topics=refresh_topics)
            if info is None:
                return
            guest.semantic[document] = info
            guest.semantic_cancelled.discard(document)
            guest.index_failures.discard(document)
            self._schedule_semantic()

    def prioritize(self, guest, documents):
        """A user selection gets one earlier quantum without starving other uploads."""
        with self._lock:
            if guest.revoked or self._closed:
                return
            for document in documents:
                info = guest.semantic.get(document)
                if info and info.get("_sparse") and info["state"] in ("queued", "indexing"):
                    info["_preferred"] = True

    def _schedule_semantic(self):
        """Promote documented waiting work through the existing bounded executor."""
        if self._closed or self._registration_jobs:
            return
        def priority(item):
            info = item[1]
            return (not info.get("_preferred"), bool(info.get("_preview_checked")))

        for guest in self._guests.values():
            if guest.backup_busy:
                continue
            for document, info in sorted(guest.semantic.items(), key=priority):
                if self._semantic_jobs >= MAX_INDEX_JOBS:
                    return
                if info["state"] != "queued" or document in guest.indexing:
                    continue
                self._semantic_jobs += 1
                guest.indexing[document] = "lexical_ready"
                guest.active += 1
                preferred = info.pop("_preferred", False)
                self._executor.submit(self._index, guest, document, priority=BACKGROUND_PRIORITY - int(preferred))

    def topic_failed(self, guest, document):
        with self._lock:
            return document in guest.topic_failures

    def primary_status(self, guest, document):
        """Include lexical-only work, which has no public semantic progress."""
        with self._lock:
            state = guest.semantic.get(document, {}).get("state")
            if state in ("queued", "indexing", "waiting_for_text"):
                return "pending"
            if state in ("failed", "cancelled") or document in guest.topic_failures:
                return "unavailable"
            return "suggestions_only"

    def _recommend(self, guest, catalog, document, *, partial):
        if not getattr(guest.app, "topic_recommendations", False):
            return
        failed = False
        try:
            analyze_document(guest.app, catalog, document, partial=partial)
            if not partial and getattr(guest.app, "auto_topics", False):
                from .indexed_topics import apply_primary

                def active():
                    with self._lock:
                        return not (self._closed or guest.revoked or document in guest.semantic_cancelled)

                apply_primary(guest.app, catalog, document, active)
        except Exception:
            failed = True
            print("Guest topic recommendation failed", flush=True)
            if not partial:
                self._recover_facets(guest, document)
        with self._lock:
            if failed:
                guest.topic_failures.add(document)
            else:
                guest.topic_failures.discard(document)

    def _recover_facets(self, guest, document):
        """A failed index must not prevent local classification of complete text."""
        app = guest.app
        if not getattr(app, "facets_with_topics", False) or guest.revoked or document in guest.semantic_cancelled:
            return
        try:
            with app.memory.active(), Catalog(app.db) as catalog:
                version = app.current_versions(catalog).get(document)
                progress = catalog.pdf_progress(document)
                if not version or (progress and progress["state"] != "complete"):
                    return
                key = next((s.id for s in app.sources.values()
                            if s.document_id == document and s.sha == version and app.own_upload(s.id)), None)
                if key and not catalog.tag_state(version, "rule"):
                    if app.auto_tag(document, key, catalog=catalog).get("status") == "ready":
                        app.indexed_topic_revision += 1
        except (OSError, sqlite3.Error, RuntimeError, ValueError):
            print("Guest facet recovery failed", flush=True)

    def _index(self, guest, document):
        with guest.app.embedding_lock:
            self._index_batch(guest, document)

    def _process_index_batch(self, guest, document, info, catalog):
        """Read text progress, run one index quantum, then classify complete documents."""
        began = monotonic()
        progress = catalog.pdf_progress(document)
        batch = index_jobs.IndexBatch(progress["state"] if progress else "complete")
        sparse, cursor = info["_sparse"], info["last"]
        if not batch.paused and not info["_topic_only"]:
            if not sparse:
                if cursor == 0 and not info.get("_backfill"):
                    self._recommend(guest, catalog, document, partial=True)
                batch.report = dense.index_document_quantum(catalog, document, cursor)
            elif (not guest.preparing_demo and batch.complete and not info.get("_preview_checked")
                  and kure.preview_enabled() and catalog.searchable_page_count(document) > 3):
                samples, stats = {}, {}
                try:
                    batch.preview_chunks = kure.index_preview(guest.app, catalog, document, sparse, samples, stats=stats)
                    batch.samples = samples
                except (ImportError, OSError, sqlite3.Error, RuntimeError, ValueError):
                    batch.preview_chunks = 0
                    print("Guest KURE preview unavailable", flush=True)
                batch.preview_reused = stats.get("reused_chunks", 0)
            else:
                batch.report = kure.index_batch(guest.app, catalog, document, cursor, sparse, samples=info.get("_samples"))
        finished = monotonic()
        expected = 0 if info["_topic_only"] else catalog.searchable_page_count(document)
        batch.expected_pages = expected
        if sparse and batch.report:
            completed = batch.processed(info)
            if completed == expected or cursor == 0 or completed // 32 != info["indexed_pages"] // 32:
                batch.pressure = kure.storage_pressure(guest.app, expected - completed)
        if batch.ready_for_topics(info):
            self._recommend(guest, catalog, document, partial=False)
        return batch, began, finished

    def _index_batch(self, guest, document):
        again = failed = False
        capacity_error = False
        try:
            with self._lock:
                stopped = guest.revoked or document in guest.semantic_cancelled
                info = guest.semantic[document]
                if not stopped and not self._closed and any(ws.registrations for ws in self._guests.values()):
                    self._executor.submit(self._index, guest, document, priority=BACKGROUND_PRIORITY)
                    again = True
                    return
                if not stopped:
                    if not info["_topic_only"]:
                        guest.indexing[document] = "semantic_indexing"
                    info["state"] = "indexing"
            if not stopped:
                with self.background_compute, guest.app.memory.active(), Catalog(guest.app.db) as catalog:
                    batch, began, finished = self._process_index_batch(guest, document, info, catalog)
                with self._lock:
                    retain = batch.record(info, began, finished, closing=self._closed,
                                          cancelled=guest.revoked or document in guest.semantic_cancelled)
                    if retain:
                        self._executor.submit(self._index, guest, document, priority=BACKGROUND_PRIORITY)
                        again = True
                    elif info["state"] == "queued":
                        # Yield to the next document before another sparse batch.
                        guest.semantic[document] = guest.semantic.pop(document)
            else:
                with self._lock:
                    info["state"] = "cancelled"
        except (ImportError, OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
            failed = True
            capacity_error = isinstance(exc, kure.VectorCapacityError)
            print("Guest indexing failed", flush=True)
            self._recover_facets(guest, document)
        finally:
            if not again:
                with self._lock:
                    self._semantic_jobs -= 1
                    guest.indexing.pop(document, None)
                    if failed:
                        guest.index_failures.add(document)
                        guest.semantic[document]["state"] = "failed"
                        if capacity_error:
                            guest.semantic[document]["error"] = "vector_capacity"
                    if guest.semantic[document]["state"] != "queued":
                        guest.semantic[document].pop("_samples", None)
                    self._schedule_semantic()
                self._release(guest)

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            guests = list(self._guests.values())
            for guest in guests:
                guest.revoked = True
                for cancel in guest.registrations.values():
                    cancel.set()
            self._retiring += len(self._guests)
            self._guests.clear()
        # Requests have drained. Cancel queued work by marking its workspace before joining the workers.
        for guest in guests:
            guest.app.ocr.close()
            kure.forget(guest.app.db)
            if getattr(guest.app, "visual_layout", None) is not None:
                guest.app.visual_layout.revoke()
        self._executor.shutdown()
        if self.topic_luna is not None:
            self.topic_luna.close()
        if self._visual_worker is not None:
            self._visual_worker.close()
        try:
            shutil.rmtree(windows_disk_path(self.path, recursive=True))
        finally:
            self.guard.close()
