"""HTTP adapter restricted to loopback or one explicitly configured HTTPS origin."""

# Configure only the server executable, before importing numerical libraries.
if __name__ == "__main__":
    from .cpu_budget import configure
    configure()

# Keep the existing web.* import surface for CLI callers, fixture servers and HTTP integrations.
# Route modules import their own dependencies directly and never import this entry point.
from collections import OrderedDict, deque
from dataclasses import replace
from tempfile import NamedTemporaryFile
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import re
import secrets
import signal
import sys
from threading import BoundedSemaphore, Lock, Thread
from time import monotonic, perf_counter
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

from .accounts import AccountStore
from . import public_demo
from .answer_feedback import FeedbackStore
from .feedback_ranking import query_key, ranking
from .web_feedback import issue_receipt
from .authorization import (
    GRADES, AccessScope, as_identity, grade_rank, can_transmit, external_grade_path, load_simulated_identity,
    principal_id, read_external_block,
)
from .capacity import MIB, Capacity
from .content_tags import facet_line
from .contracts import Failure
from . import dense, entry_access, kure, model_clients, reading, term_index, topic_recommendations, visual_read
from . import capture_links, effort_settings, embedding_control, review_candidates
from .domain import companies, deterministic_query
from .domain.adjudication import visible_evidence
from .events import Events
from .generation import Generation, public_generation
from . import demo_documents, guest_backup
from .guest_workspaces import (GuestWorkspaces, MAX_CATALOG_BYTES, MAX_DOCUMENTS, MAX_ORIGINAL_BYTES,
                               MAX_VECTOR_BYTES, windows_disk_path)
from .local_model import load_local_model
from .exact_tokens import ExactTokenizer
from .presentation import presentation_view, reading_view
from .chat_context import CONTEXT_LIMITS, DEFAULT_EARLIER
from .chat_harness import QuestionSession, scoped_reading, scoped_research, scoped_search
from .document_harness import refresh_stale_observations, register, register_bytes, register_large_pdf
from .storage import Catalog
from .workspace_memory import WorkspaceMemory
from .web_analysis import AnalysisRoutes
from .web_citations import CitationRoutes
from .web_catalog import (
    Approved, SourceCatalog, UPLOAD_LIST, forget_upload, load_approved, load_topic_editors,
    record_upload_files,
)
from .web_catalog_topics import CatalogTopics
from .web_cli import parse_server_args, reader_bounds, reader_budget
from .web_contract import DIGEST, PREFIX, valid_choice
from .web_embeddings import EmbeddingRoutes, search_line
from .web_questions import QuestionRoutes
from .web_readers import ReaderConnections
from .web_registration import Publication
from .web_research import ResearchRoutes
from .web_routes import WorkspaceRoutes
from .web_sessions import SessionRoutes, embedding_capability
from .web_transport import HTTPHandler
from .web_topics import TopicRoutes
from .web_uploads import UploadRoutes
from .web_visual import VisualRoutes
from . import visual_appearance
from .visual_index import VisualIndex
from .visual_live import LiveVisualIndex
from .visual_luna import VisualLunaReplay
from .visual_layout import VisualLayout
from .pdf_ocr import ScanIndex

MAX_SESSIONS = 256
MAX_QUESTION_TURNS = 64


class App(SourceCatalog, CatalogTopics, ReaderConnections, Publication):
    def __init__(self, args):
        self.db, self.events = args.db, args.events
        self.ai_analysis_dir = Path(self.db).resolve().parent / "ai_analyses"
        self.guest = getattr(args, "guest", False)
        self.capacity = getattr(args, "capacity", None)
        self._configure_search(args)
        self._configure_previews(args)
        self._configure_workspace(args)
        directory = getattr(args, "simulated_identities", None)
        self._configure_identity(args, directory)
        self._configure_sources(args, directory)
        self._configure_reader(args, directory)
        self.guest_reader_override = None
        self.guest_reader_detached = False
        self.luna_review_available = getattr(args, "guest_chat", None) in (None, "luna")
        self.jobs = self.restored_upload_failures()
        self.lock = Lock()
        # Goes up by one at every change of the user grade: a reply to a request begun under another grade is
        # refused (Handler.reply, design §4.4).
        self.grade_epoch = 0
        self.reader_epoch = 0  # Regrading the same bytes does not change the PDF's version hash.
        self._rebuild_views()
        self.ocr = ScanIndex(self)
        self.coverage_kept = None   # (key, dense.coverage result): see search_status
        self.tagging = {}           # document id -> the thread tagging it after its registration (auto_tag)
        self.withdrawals_seen = None   # Catalog.withdrawals() when last looked at (notice_withdrawals)

    def _configure_search(self, args):
        self.background_index = None
        self.facets_with_topics = False
        self.background_visual = None
        self.semantic_status = None
        self.embedding_models = getattr(args, "embedding_models", None)
        self.embedding_mode = self.embedding_models.mode if self.embedding_models else None
        self.embedding_failed = getattr(args, "embedding_failed", False)
        if self.embedding_failed:
            self.embedding_mode = "off"
        self.embedding_settings_lock = Lock()
        self.embedding_loading = False
        self.embedding_search_enabled = True
        self.embedding_revision = 0
        self.embedding_jobs = {}
        self.embedding_lock = Lock()
        self.embedding_worker = self.standalone_embeddings = None
        self.visual_dense_cache = getattr(args, "visual_dense_cache", None)
        self.no_embeddings = getattr(args, "no_embeddings", False) or self.embedding_mode in ("ask", "off")
        self.topic_recommendations = bool(getattr(args, "topic_recommendations", False))
        self.topic_discovery = self.topic_recommendations and bool(getattr(args, "topic_discovery", False))
        self.auto_topics = self.topic_discovery and bool(getattr(args, "auto_topics", True))
        self.indexed_topic_revision = 0
        self.topic_luna = None
        self.restored_review_required = False
        self.restored_topic_holds = set()
        self.topic_matcher = None
        self.topic_form_cache = {}  # One local extraction per open document, scoped to this guest.
        self.topic_classifier = getattr(args, "topic_classifier", None)

    def _configure_previews(self, args):
        self.workspace_path = getattr(args, "workspace_path", None)
        self.previews = OrderedDict()
        self.preview_bytes = 0
        self.preview_lock = Lock()
        self.workspace_generation = secrets.token_hex(16)
        self.capture_links = capture_links.CaptureLinks()
        self.manual_regions = visual_read.ManualRegionStore()
        self.visual_previews = visual_read.VisualPreviewStore()
        self.visual_read_enabled = getattr(args, "visual_read", False) is True
        visual_file = getattr(args, "visual_index_file", None)
        self.visual_index = VisualIndex(visual_file) if visual_file is not None else None
        luna_file = getattr(args, "visual_luna_replay", None)
        self.visual_luna_replay = VisualLunaReplay(luna_file, visual_file) if luna_file is not None else None
        if self.visual_index is not None and self.workspace_path is None and not self.no_embeddings:
            self.visual_index.attach_semantic(getattr(args, "visual_dense_cache", None), dense.active())

    def _configure_workspace(self, args):
        self.principal, self.collection = principal_id(args.principal), args.collection
        self.feedback = FeedbackStore(self.db, self.principal, self.collection, guest=self.guest,
                                      mode=getattr(args, "feedback_ranking", "active"))
        self.external_grade_file = external_grade_path(self.db, self.collection, self.principal)
        self.external_block = read_external_block(self.external_grade_file)
        layout_config = getattr(args, "visual_layout_config", None)
        self.visual_layout = VisualLayout(self, layout_config) if layout_config is not None else None
        self.live_visual = None
        if self.guest and self.visual_layout and self.visual_layout.cfg.get("auto_index") is True:
            self.live_visual = LiveVisualIndex()
            if self.visual_index is None:
                self.visual_index = self.live_visual

    def _configure_identity(self, args, directory):
        model = getattr(args, "local_model", None)
        reader_model = getattr(args, "reader_model", None)
        if directory is not None and (self.collection != "synthetic" or model is not None or reader_model is not None):
            raise ValueError("Simulated identities require synthetic data and no model runtime")
        identity = (load_simulated_identity(directory, self.principal) if directory is not None
                    else as_identity(self.principal))
        # The user's access grade: the lowest unless the server is started with --user-grade (design §3).
        self.identity = replace(identity, grade=grade_rank(getattr(args, "user_grade", GRADES[0])))
        self.simulated = directory is not None
        # Design §4: this server's principal may change topics only when it is on the operator's editor list. Without
        # the option nobody may; the list is independent of simulated identities, the collection and any model.
        editors = getattr(args, "topic_editors", None)
        self.topic_editor = editors is not None and self.principal in load_topic_editors(editors)
        self.ui = args.ui_dir.resolve() if args.ui_dir else None
        self.generator = load_local_model(model)
        gguf = getattr(args, "exact_token_gguf", None)
        self.exact_tokenizer = ExactTokenizer(gguf) if gguf is not None else None
        self.sessions: OrderedDict[str, QuestionSession] = OrderedDict()

    def _configure_sources(self, args, directory):
        approved = getattr(args, "approved", None)
        listed = load_approved(approved) if approved is not None else {}
        # Every file the approved list names, for any principal or collection: such bytes are never taken as a new
        # upload, so a document the list refuses or revokes for this principal cannot come back that way.
        self.listed_digests = frozenset(item.sha for item in listed.values())
        # Uploads without an approved list: any PDF, PPTX or DOCX the person sends is kept in this folder and
        # registered for this principal only. Bytes that the approved list names keep the list's rules (a refused
        # or revoked document cannot come back this way). Not in the simulated organization, and only for the
        # domain collection (synthetic and benchmark material comes from its own lists).
        upload_dir = getattr(args, "upload_dir", None)
        self.upload_dir = None
        if upload_dir is not None:
            if directory is not None or self.collection != "domain":
                raise ValueError("Uploads without approval are only for the domain collection")
            self.upload_dir = windows_disk_path(Path(upload_dir).resolve())
            self.upload_dir.mkdir(parents=True, exist_ok=True)
            kept = self.upload_dir / UPLOAD_LIST
            if kept.exists():
                taken = {item.document_id for item in listed.values()}
                for key, item in load_approved(kept).items():
                    if key not in listed and item.document_id not in taken:
                        listed[key] = item
        self.upload_lock = Lock()
        self.upload_stamp = self._upload_stamp()
        # The sources this principal may have before the access grade; `_rebuild_views` derives what the grade shows.
        self.all_sources = {key: item for key, item in listed.items()
                            if item.collection == self.collection and item.policy.permits(self.identity)
                            and item.classification != "unclassified"
                            and (directory is None or item.classification is not None)}

    def preview_get(self, key):
        with self.preview_lock:
            content = self.previews.get(key)
            if content is not None:
                self.previews.move_to_end(key)
            return content

    def preview_keep(self, key, content):
        limit = 12 * 1024**2
        size = len(content)
        if size > limit:
            return
        with self.preview_lock:
            if key in self.previews:
                return
            while self.preview_bytes + size > limit:
                _, removed = self.previews.popitem(last=False)
                self.preview_bytes -= len(removed)
            self.previews[key] = content
            self.preview_bytes += size

    def set_grade(self, grade):
        """Change the user grade while the server runs (design §4.4): every view follows it, and every page session
        forgets its earlier answers, which may hold reports above the new grade. The same grade changes nothing."""
        rank = grade_rank(grade)
        with self.lock:
            if rank == self.identity.grade:
                return
            self.identity = replace(self.identity, grade=rank)
            self.topic_form_cache = {}
            kure.forget(self.db)
            self._rebuild_views()
            self.coverage_kept = None
            self.visual_previews.invalidate_all()
            self.manual_regions.clear()
            for state in self.sessions.values():
                state.reset()
            # Last: a request that sees the new epoch also sees the new views (handlers read them without the lock).
            self.feedback.invalidate_comparisons()
            self.grade_epoch += 1
            # Under the lock, so changes are logged in the order they were made.
            Events(self.events).emit("identity_grade", "ok", 0.0, {"grade": rank})

    def set_external_block(self, grade):
        """Persist the first blocked grade for this catalog and principal. Caller holds self.lock."""
        rank = grade_rank(grade)
        path = self.external_grade_file
        with NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="ascii") as pending:
            pending.write(grade)
        try:
            Path(pending.name).replace(path)
        finally:
            Path(pending.name).unlink(missing_ok=True)
        if self.external_block != rank:
            self.external_block = rank
            self.visual_previews.invalidate_all()
            for state in self.sessions.values():
                state.reset()
            self.feedback.invalidate_comparisons()
            self.grade_epoch += 1

    def external_allowed(self, catalog, item):
        return self.sources.get(item.id) == item and can_transmit(catalog, item, self.external_block)

    def external_scope(self):
        # Limit the SQL grade and the source IDs independently, including during re-registration.
        ceiling = min(self.identity.grade, self.external_block - 1)
        return AccessScope(replace(self.identity, grade=ceiling), self.collection,
                           frozenset(item.document_id for item in self.sources.values() if item.grade <= ceiling))

    def browser_session(self, token, *, create=False):
        with self.lock:
            state = self.sessions.get(token)
            if state is not None:
                self.sessions.move_to_end(token)
                return token, state
            if not create:
                return None, None
            token = secrets.token_urlsafe(32)
            if len(self.sessions) == MAX_SESSIONS:
                self.sessions.popitem(last=False)
            state = self.sessions[token] = QuestionSession()
            return token, state

    def ensure_upload_budget(self, size, *, catalog):
        if not self.guest:
            return
        self.ensure_document_slot(catalog)
        byte_limit = self.capacity.originals_mib * MIB if self.capacity else MAX_ORIGINAL_BYTES
        # An unpublished failure still owns its bytes until explicitly discarded.
        kept_bytes = sum(saved.path.stat().st_size for saved in self.upload_sources.values())
        if kept_bytes + size > byte_limit:
            raise Failure("upload", "workspace_storage_limit")

    def ensure_document_slot(self, catalog, *, retry=None):
        """Check under upload_lock before keeping a new file or moving a failure back to pending."""
        if not self.guest:
            return
        limit = self.capacity.documents if self.capacity else MAX_DOCUMENTS
        if len(self.upload_sources) < limit:
            return

        def unpublished_failure(item):
            return (catalog is not None and self.jobs.get(item.id, {}).get("status") in ("failed", "unsupported")
                    and catalog.document_grade(item.document_id) is None)

        # A staged file, queued job or published edition already holds its slot.
        if retry is not None and not unpublished_failure(retry):
            return
        if sum(not unpublished_failure(item) for item in self.upload_sources.values()) >= limit:
            raise Failure("upload", "workspace_storage_limit")

    def _register_source(self, catalog, args, item, key, original, scheduled, cancelled, continuation):
        events = Events(self.events)
        if scheduled:
            args.parser_limits = self.capacity
            args.cancelled, args.workspace_spans = cancelled, self.capacity.workspace_spans
            if key.startswith("up-") and item.path.suffix.lower() == ".pdf":
                result = register_large_pdf(catalog, args, key, self.capacity, cancelled, continuation=continuation)
                if result is not None:
                    return result
            return register_bytes(catalog, args, events, item.path)
        if original is None:
            return register(catalog, args, events)
        return register_bytes(catalog, args, events, original)


def open_workspace_app(args, template, root, principal, grade, *, allow_reader=False, guest=False, capacity=None):
    # The server's startup snapshot may predate a successful retry in another
    # workspace. Only a preset "on" may inherit that loaded model automatically.
    if template.get("embedding_failed"):
        models = template["embedding_models"]
        loaded = models.template
        if loaded is not None:
            template = dict(loaded, embedding_models=models)
    db = windows_disk_path(root / "catalog.sqlite3")
    config = SimpleNamespace(db=db, events=None if guest else root / "events.jsonl", principal=principal,
                             collection="domain", user_grade=grade, upload_dir=root / "uploads",
                             ui_dir=args.ui_dir, reader_setup=allow_reader, guest=guest, capacity=capacity,
                             feedback_ranking=getattr(args, "feedback_ranking", "active"),
                             no_embeddings=getattr(args, "no_embeddings", False),
                             embedding_models=template.get("embedding_models"),
                             embedding_failed=template.get("embedding_failed", False),
                             topic_recommendations=guest and getattr(args, "topic_recommendations", False),
                             topic_discovery=guest and getattr(args, "topic_discovery", False),
                             auto_topics=getattr(args, "auto_topics", True),
                             topic_classifier=getattr(args, "topic_classifier", None) if guest else None)
    if guest:
        config.workspace_path = root
        config.guest_chat = getattr(args, "guest_chat", None)
        config.ollama_port = getattr(args, "ollama_port", None) or model_clients.OLLAMA_PORT
        for option in ("visual_index_file", "visual_dense_cache", "visual_luna_replay", "visual_layout_config", "visual_read"):
            setattr(config, option, getattr(args, option, None))
    else:
        config.visual_read = getattr(args, "visual_read", False)
    app = App(config)
    limits = {"catalog": MAX_CATALOG_BYTES, "vectors": MAX_VECTOR_BYTES} if guest else None
    if capacity is not None:
        limits = {"catalog": capacity.catalog_mib * MIB, "vectors": capacity.vectors_mib * MIB}
    app.memory = WorkspaceMemory(limits)
    with app.memory.active():
        dense.attach_workspace(template, dense.default_cache(db))
        if app.embedding_mode == "on" and template["embedder"] is not None and dense.active() is None:
            app.embedding_mode, app.no_embeddings, app.embedding_failed = "off", True, True
        embedding_control.connect(app, template)
        if app.topic_recommendations:
            with Catalog(db) as catalog:
                topic_recommendations.seed_topics(catalog, app.collection)
    return app


def workspace_search_template(args):
    return dense.prepare_workspaces(dense.settings(
        model=getattr(args, "dense_model", None), device="cpu",
        enabled=False if getattr(args, "no_dense", False) or getattr(args, "no_embeddings", False) else None))


def load_search_models(args):
    template = workspace_search_template(args)
    if getattr(args, "visual_layout_config", None) and not getattr(args, "no_embeddings", False):
        if template.get("embedder") is not None:
            from . import visual_rerank
            template["visual_reranker"] = visual_rerank.configured()
        template["visual_image_encoder"] = visual_appearance.configured()
    return template


def initial_search_models(args):
    models = getattr(args, "embedding_models", None)
    if models is None:
        return load_search_models(args)
    if models.mode == "on":
        try:
            return dict(models.get(), embedding_models=models)
        except embedding_control.MODEL_ERRORS:
            return dict(dense.prepare_workspaces(dense.settings(enabled=False)),
                        embedding_models=models, embedding_failed=True)
    return dict(dense.prepare_workspaces(dense.settings(enabled=False)), embedding_models=models)


class AccountWorkspaces:
    """The session, account and workspace are resolved exclusively by the server."""

    SESSION_SECONDS = 8 * 60 * 60
    LOGIN_LIMIT = 60

    def __init__(self, args):
        self.store = AccountStore(args.workspace_root)
        self.args = args
        self.lock = Lock()
        self.password_checks = BoundedSemaphore(2)
        self.attempts = deque()
        self.sessions = OrderedDict()
        self.apps = {}
        self.data = self.store.root / "workspaces"
        self.data.mkdir(mode=0o700, exist_ok=True)
        if self.data.is_symlink():
            raise ValueError("The workspace directory must be local")
        self.dense_template = initial_search_models(args)

    def login(self, username, password, previous_token):
        now = monotonic()
        with self.lock:
            while self.attempts and self.attempts[0] <= now - 60:
                self.attempts.popleft()
            if len(self.attempts) >= self.LOGIN_LIMIT or not self.password_checks.acquire(blocking=False):
                return 429, None
            self.attempts.append(now)
        try:
            account = self.store.verify(username, password)
        finally:
            self.password_checks.release()
        if account is None:
            return 401, None
        with self.lock:
            self._drop(previous_token)
            for token, (_, deadline) in tuple(self.sessions.items()):
                if deadline <= now:
                    self._drop(token)
            if len(self.sessions) >= MAX_SESSIONS * 4:
                self._drop(next(iter(self.sessions)))
            app = self.apps.get(account.workspace)
            if app is None:
                app = self._open(account)
                self.apps[account.workspace] = app
            token, _ = app.browser_session(None, create=True)
            self.sessions[token] = (app, monotonic() + self.SESSION_SECONDS)
            return 200, token

    def _open(self, account):
        root = self.data / account.workspace
        if not re.fullmatch(r"[0-9a-f]{32}", account.workspace) or root.is_symlink():
            raise ValueError("Invalid workspace directory")
        root.mkdir(mode=0o700, exist_ok=True)
        return open_workspace_app(self.args, self.dense_template, root, account.username, account.grade,
                                  allow_reader=account.allow_reader and getattr(self.args, "account_reader_setup", False))

    def resolve(self, token):
        with self.lock:
            active = self.sessions.get(token)
            if active is None:
                return None, None
            app, deadline = active
            if deadline <= monotonic():
                self._drop(token)
                return None, None
            _, state = app.browser_session(token)
            if state is None:
                self._drop(token)
                return None, None
            return app, state

    def revoke(self, token):
        with self.lock:
            self._drop(token)

    def _drop(self, token):
        removed = self.sessions.pop(token, None)
        if removed is not None:
            with removed[0].lock:
                removed[0].sessions.pop(token, None)


class Handler(EmbeddingRoutes, TopicRoutes, UploadRoutes, VisualRoutes, AnalysisRoutes, CitationRoutes,
              QuestionRoutes, ResearchRoutes, WorkspaceRoutes, SessionRoutes, HTTPHandler):
    def dispatch(self):
        self.grade_epoch = self.app.grade_epoch if self.app is not None else None
        self.session = self.session_used = None
        host = f"127.0.0.1:{self.server.server_port}"
        origin = self.headers.get("Origin")
        origin_allowed = f"http://{host}"
        # The local profile redirects localhost only for the initial page. Hosted origins never
        # receive a local exception other than the container's own health probe.
        if self.server.public_host:
            if (self.command == "GET" and self.path == "/healthz" and self.headers.get("Host") == host
                    and self.client_address[0] == "127.0.0.1"):
                return self.json(200, {"status": "ready"})
            if not public_demo.accepts(self, self.server.public_host):
                return self.denied(403)
        elif (self.command == "GET" and self.headers.get("Host") == f"localhost:{self.server.server_port}"
                and urlsplit(self.path).path == "/" and origin is None
                and self.headers.get("Sec-Fetch-Site") in (None,"none","same-origin")):
            return self.reply(302,b"","text/plain; charset=utf-8",[("Location",f"{origin_allowed}/")])
        elif (self.headers.get("Host") != host
                or self.headers.get("Sec-Fetch-Site") not in (None,"none","same-origin")
                or (origin is not None and origin != origin_allowed)
                or (self.command == "POST" and origin != origin_allowed)):
            return self.denied(403)
        target = urlsplit(self.path)
        path = target.path
        if self.command == "GET" and path == "/healthz":
            return self.json(200, {"status": "ready"})
        if self.server.entry is not None and entry_access.intercept(self, path):
            return
        if getattr(self.server, "accounts", None) is not None:
            return self.workspace_dispatch(path, target)
        if self.command == "GET" and path == f"{PREFIX}/session":
            token, state = self.app.browser_session(self.session_token(), create=True)
            response = {"status": "ready", "api_version": "v1", "question_history": True, "context_limits": CONTEXT_LIMITS,
                        "embedding_search": embedding_capability(self.app), **embedding_control.choice(self.app)}
            response["feedback"] = self.app.feedback.settings()
            if self.server.entry is not None:
                response["entry_lock"] = True
            response["shortcut_hint"] = not state.shortcut_hint_shown
            if self.app.topic_editor:
                response["topic_setup"] = not state.topic_setup_done
            if self.app.visual_index is not None:
                response["visual_index"] = True
                if self.app.visual_luna_replay is not None:
                    response["visual_deep_replay"] = True
            if self.app.visual_layout is not None:
                response["visual_layout"] = True
            if visual_read.renderer_available():
                response["visual_preview"] = True
            if self.visual_read_ready()[0]:
                response["visual_read"] = True
            return self.json(200,response,[
                ("Set-Cookie",f"harness_session={token}; Path={PREFIX}; HttpOnly; SameSite=Strict")])
        if not path.startswith(PREFIX + "/"):
            return self.static(path) if self.command == "GET" else self.denied()
        _, self.session = self.app.browser_session(self.session_token())
        if self.session is None:
            return self.denied(403)
        with Catalog(self.app.db) as catalog:
            return self.api(catalog, path.removeprefix(PREFIX + "/").split("/"), parse_qs(target.query))

    def research_query(self, catalog):
        state = self.question_session
        scope = self.app.scope
        with state.lock:
            state.clear_active()
            request = deterministic_query.Request.model_validate(
                self.body({"operations", "presentation", "evidence_query"}))
            result, dependencies = scoped_research(catalog, request, Events(self.app.events), scope, self.app.labels)
            self.attach_citations(result)
            if self._verified_versions(catalog, scope, dependencies) is None:
                return self.json(409, {"status": "failed", "error": "source_state_changed"})
            return self.json(200, result)

    def comparison_followup(self, catalog, prior, mode):
        started = perf_counter()
        scope = self.app.scope
        packet = dict(question_contract="comparison_visualization", status="insufficient", summary=[], sources=[],
                      facts=[], calculations=[], calculation_refusals=[], conflicts=[], slots=[], vintages=[],
                      retrieval_log=[], targeted_queries=[], explanations=[], limitations=[], narrative=None,
                      narrative_status="not_generated", verification=None)
        if prior:
            refs = [(ref["evidence_id"], ref["version"], ref["document_id"]) for ref in prior.sources]
            if catalog.evidence_set_allowed(scope.identity, refs, scope.document_ids, collection=scope.collection):
                snapshot = self.version_snapshot(catalog)
                if all(snapshot.get(ref["document_id"]) == (ref["version"], True) for ref in prior.sources):
                    packet.update(status="answered", summary=["직전에 확인한 비교를 그래프로 표시합니다."],
                                  sources=prior.sources, facts=prior.facts, comparison=prior.dataset | {"view": "chart"})
        if packet["status"] != "answered":
            packet["limitations"].append({"status": "clarification_needed",
                                          "note": "현재 사용할 직전 비교가 없습니다. 기업·지역·기간을 넣어 다시 비교해 주세요."})
        result = {"status": "evidence_only" if packet["sources"] else "empty", "evidence": [], "answer": packet,
                  "generation": public_generation(Generation("unavailable", 0, reason="deterministic_visualization"))}
        if mode is not None:
            result["presentation"] = presentation_view(mode, [], [], packet)
        Events(self.app.events).emit("comparison_visualization", packet["status"], perf_counter()-started,
                                     {"source_count": len(packet["sources"]), "model_calls": 0})
        return self.json(200, result)

    def _remember_turn(self, result, current, pending=None):
        state = self.question_session
        result["turn_id"] = state.remember(current, pending, limit=MAX_QUESTION_TURNS)
        result["turn_index"] = state.turn_index
        result["oldest_turn_index"] = next(iter(state.turns.values())).index

    def answer_question(self, catalog, text, limit, mode, reader=False, selected=None, *, remember=False, previous=None,
                        plan=None, context_turns=DEFAULT_EARLIER, text_only=False):
        state = self.question_session
        scope = self.app.scope
        versions = self.version_snapshot(catalog)
        reader_model = self.active_reader()
        if reader and not getattr(reader_model, "supports_tools", True):
            return self.json(409, {"status": "failed", "error": "reader_unavailable"})
        ai_reading = reader and reader_model is not None
        external = ai_reading and getattr(reader_model, "external", True) is not False
        if external:
            scope = self.app.external_scope()
            permitted = frozenset(catalog.visible_versions(scope.identity, scope.collection, scope.document_ids))
            # Explicit mixed selection must not yield a misleading partial answer. An unfiltered
            # question can search only the permitted shelf, before constructing any model input.
            if (selected is not None and not selected <= permitted) or (not permitted and versions):
                return self.json(403, {"status": "denied", "error": "external_sharing_not_allowed"})
            if selected is None:
                selected = permitted

        scope = self.edition_scope(scope, versions)
        coverage, prior, comparison, history, earlier = self._question_context(
            catalog, state, selected, versions, previous, external, context_turns)
        if plan is None and re.fullmatch(r"\s*(?:그|이|직전)\s*(?:비교\s*)?결과를?\s*(?:그래프|차트)로\s*"
                        r"보여\s*(?:줘|주세요)[.!?\s]*", text):
            if comparison and selected is not None and any(ref["document_id"] not in selected for ref in comparison.sources):
                comparison = None
            return self.comparison_followup(catalog, comparison, mode)
        inherited = None
        clarify = False
        if plan is None and (not ai_reading or prior is not None):
            text, inherited, clarify = self._resolve_sales(catalog, scope, text, selected, prior)

        # Self-contained questions only. Do not learn another turn's topic by accident.
        signature = None if inherited or clarify or (plan and plan.reply) else query_key(text)
        withdrawals = catalog.withdrawals()
        policy = self.app.feedback.policy(signature, versions, selected, withdrawals, catalog=catalog)
        labels = self.app.edition_labels(catalog, versions)
        with ranking(policy):
            if (not text_only and not clarify and not (plan and plan.reply)
                    and review_candidates.capture_query(text) is not None):
                result, dependencies = self._browse_visuals(catalog, scope, text, selected, earlier, labels, versions)
            elif ai_reading and not clarify:
                part = effort_settings.question_part(text, earlier, selected)
                reader_model = effort_settings.for_task(self.app, reader_model, part)
                result, dependencies = self._read_question(
                    catalog, scope, text, selected, reader_model, earlier, plan, labels=labels)
                dependencies = self._with_review_choices(catalog, scope, result, dependencies, text, plan,
                                                         labels, versions)
            else:
                result, dependencies = self._search_question(catalog, scope, text, selected, limit, clarify, labels=labels)
            if not clarify and not result.get("visual_results"):
                dependencies = self._ocr_choices(catalog, scope, selected, text, limit, result, dependencies, plan)
        if mode is not None and not self._present_question(catalog, scope, result, mode):
            return self.denied()
        if inherited:
            dependencies = (*dependencies, inherited)
        current = self._verified_versions(catalog, scope, dependencies)
        if current is None:
            return self.json(409, {"status": "failed", "error": "source_state_changed"})

        pending = state.record_answer(text, result.get("answer"), result.get("reading"), history, plan,
                                      provider=reader_model.provider if plan else None,
                                      local_guest=self.app.guest and not ai_reading)
        if not context_turns:
            state.sales = state.comparison = None
            state.reading = ()
        if remember:
            if previous and previous not in state.turns:
                result["context_expired"] = True
            self._remember_turn(result, current, pending)
        if coverage:
            # A queued question may start several batches after prioritization.
            # Use the lexical snapshot the harness actually evaluated.
            snapshot = {item["document_id"]: item for item in result.get("search_coverage", ())}
            result["search_coverage"] = [item | snapshot.get(item["document_id"], {}) for item in coverage
                                         if current.get(item["document_id"]) == (item["version"], True)]
        if self.grade_epoch == self.app.grade_epoch and self.reader_epoch == self.app.reader_epoch:
            if getattr(getattr(plan, "resolved_slots", None), "inherited_fields", ()):
                signature = None
            issue_receipt(self.app, state, result, dependencies, current, signature, external, withdrawals)
        return self.json(200, result)

    def _search_question(self, catalog, scope, text, selected, limit, clarify, *, labels):
        args = SimpleNamespace(question=text, limit=limit, principal=self.app.principal, collection=self.app.collection)
        result, dependencies = scoped_search(catalog, args, Events(self.app.events), scope, labels,
                                             document_ids=frozenset() if clarify else selected,
                                             guest_lookup=self.app.guest,
                                             generation_probe=self.app.generation_probe,
                                             exact_tokenizer=self.app.exact_tokenizer,
                                             narrative_publication=self.app.narrative_publication)
        answer = result["answer"]
        if clarify:
            answer["limitations"].append({"status": "clarification_needed",
                                          "note": "어느 지역의 판매량을 확인할까요? 지역과 연도를 함께 알려 주세요."})
        if not result["evidence"] and not answer["sources"]:
            result["status"] = "empty"
        self.attach_citations(result)
        return result, dependencies

    def _read_question(self, catalog, scope, text, selected, reader_model, earlier, plan, *, labels):
        # The report list carries each document's content tags as a hint; the shelf keeps the lines of its own
        # documents only.
        tags, _ = self.app.content_tags(catalog)
        read, served = scoped_reading(catalog, text, Events(self.app.events), scope, labels,
                                      reader_model,
                                      # the token cap guards cost: a model on this PC is not counted against it
                                      budget=self.budget_for(reader_model),
                                      document_ids=selected, earlier=earlier,
                                      cancel=self.request_stale,
                                      facets={doc: facet_line(axes) for doc, axes in tags.items() if axes},
                                      finder=self.app.document_finder(catalog, tags, scope=scope), plan=plan,
                                      ai_analysis_dir=self.app.ai_analysis_dir, text_only=True)
        result = {"status": "reading", "evidence": [], "reading": read["reading"]}
        if "search_coverage" in read:
            result["search_coverage"] = read["search_coverage"]
        self.decorate_reading(result["reading"], served, tags, question=(plan.query or text) if plan else None)
        if plan and plan.essential_only:
            from .report_locators import review_hint
            if hint := review_hint(plan, result["reading"], earlier):
                result["reading"]["review_hint"] = hint
                if hint in ("requested_page", "requested_section") and result["reading"]["status"] == "answer":
                    result["reading"]["status"] = "partial"
        if plan and plan.selected and plan.action != "discover" and plan.selected != plan.scope:
            keys = self.app.source_ids()
            result["reading"]["target_sources"] = [keys[doc] for doc in plan.selected]
        return result, tuple(served)

    def _present_question(self, catalog, scope, result, mode):
        answer = result.get("answer")
        sources = []
        for hit in result["evidence"]:
            source = scope.source(catalog, hit["evidence_id"], include_original=False)
            if source is None or (source["document_id"], source["version"]) != (hit["document_id"], hit["version"]):
                return False
            sources.append(json.loads(source["payload"]) if source["payload"] else None)
        result["presentation"] = (presentation_view(mode, result["evidence"], sources, answer) if answer is not None
                                  else reading_view(mode, result["reading"]))
        return True

    def digest(self, catalog):
        """핵심 정리 (lead request 2026-12-09): the AI reads one chosen report and writes its key points with quotes.

        One report per request, so the page can show each as it arrives and stop between them; the reading path's
        bounds apply to each. The report goes through the report selector's check (an id the principal cannot choose
        gets the common denial) and the reading runs on a shelf of that report only, with no earlier questions and no
        document finder. The page's question session is left as it is: a digest is not a question to follow up."""
        state = self.question_session
        with state.lock:
            body = self.body({"document"})
            key = body.get("document")
            if not valid_choice([key]):
                raise ValueError("Invalid document")
            reader_model = effort_settings.for_task(self.app, self.app.reader_model, "summary")
            if reader_model is None or not getattr(reader_model, "supports_tools", True):
                return self.json(409, {"status": "failed", "error": "reader_unavailable"})
            selected = self.chosen_documents(catalog, [key])
            if selected is None:
                return self.denied()
            item = self.app.sources.get(key)
            if item is None:
                return self.denied()
            if not self.reader_allowed(catalog, item, reader_model):
                return self.json(403, {"status": "denied", "error": "external_sharing_not_allowed"})
            versions = self.version_snapshot(catalog)
            scope = self.edition_scope(self.app.scope, versions)
            tags, _ = self.app.content_tags(catalog)
            read, served = scoped_reading(catalog, reading.DIGEST_QUESTION, Events(self.app.events), scope,
                                          self.app.edition_labels(catalog, versions), reader_model,
                                          budget=(self.app.reader_budget if getattr(reader_model, "external", True)
                                                  is not False else None),
                                          document_ids=selected, cancel=self.request_stale,
                                          facets={doc: facet_line(axes) for doc, axes in tags.items() if axes},
                                          digest=True, ai_analysis_dir=self.app.ai_analysis_dir)
            result = {"status": "ready", "document": key, "reading": read["reading"]}
            self.decorate_reading(result["reading"], served, tags)
            if self._verified_versions(catalog, scope, served) is None:
                return self.json(409, {"status": "failed", "error": "source_state_changed"})
            return self.json(200, result)


class LocalServer(ThreadingHTTPServer):
    # server_close() joins request threads only when they are not daemons. A reply
    # leaves before its catalog closes, so returning earlier keeps SQLite files open.
    daemon_threads = False
    allow_reuse_address = False
    # The listen queue's default (5) is too short on Windows: a page left while its requests are in flight (the
    # question screen asks for every report's registration at once) fills it, and the next page's files are refused
    # (ERR_CONNECTION_REFUSED) instead of waiting.
    request_queue_size = 128
    public_host = None
    next_cleanup = 0

    def service_actions(self):
        super().service_actions()
        kure.release_openvino()
        if self.public_host and monotonic() >= self.next_cleanup:
            self.next_cleanup = monotonic() + 60
            self.accounts.expire_visitors()

    def server_close(self):
        try:
            super().server_close()
            # Tagging started by a registration finishes before the catalog is let go (a model call may take a while).
            accounts = getattr(self, "accounts", None)
            if isinstance(accounts, GuestWorkspaces):
                accounts.close()
                return
            apps = accounts.apps.values() if accounts is not None else (getattr(self, "app", None),)
            for app in apps:
                if scans := getattr(app, "ocr", None):
                    scans.close()
                if worker := getattr(app, "embedding_worker", None):
                    app.embedding_worker = None
                    worker.join()
                if getattr(app, "db", None):
                    kure.forget(app.db)
                for thread in list(getattr(app, "tagging", {}).values()):
                    thread.join(timeout=120)
        finally:
            if tokenizer := getattr(getattr(self, "app", None), "exact_tokenizer", None):
                tokenizer.close()
            if layout := getattr(getattr(self,"app",None),"visual_layout",None):
                layout.close()


# Bound delays when a foreground question and document status checks share the interpreter.
SWITCH_INTERVAL = 0.0005


def fill_missing_vectors(db, events, say=print) -> dict:
    """Embed the registered pages that have no vector (``dense.index_documents``); never raises. Prints counts only."""
    try:
        with Catalog(db) as catalog:
            missing = dense.coverage([visible_evidence(row) for row in catalog.ready_evidence()])["missing"]
            if not missing:
                return {"status": "skipped", "missing": missing or 0}
            say(f"검색 벡터가 없는 쪽 {missing:,}개를 뒤에서 채웁니다. 다 채울 때까지 그 범위의 질문은 단어 검색으로 "
                f"찾습니다.", flush=True)
            report = dense.index_documents(catalog, None, events)
    except Exception as error:  # noqa: BLE001 - the pages keep the word search; dense-fill can be run later
        report = {"status": "failed", "error": type(error).__name__}
    if report.get("status") == "ready":
        say(f"검색 벡터 채움 끝: {report['added']:,}쪽 ({report['seconds']:.0f}초).", flush=True)
    else:
        say(f"검색 벡터를 채우지 못했습니다 ({report.get('error') or report.get('reason')}). "
            f"서버를 멈추고 dense-fill 명령으로 채우세요.", flush=True)
    return report


def warm_caches(app, events) -> dict:
    """Prepare at start what a first question would make (2026-12-09: 2.6 s for the first question on 400 papers,
    0.7 s after): kept word counts, this server's decoded page readings and its labels' company names. Only
    process-local caches are filled; nothing is returned to anyone. Never raises."""
    started = perf_counter()
    try:
        with Catalog(app.db) as catalog:
            if app.withdrawals_seen is None:
                app.withdrawals_seen = catalog.withdrawals()   # before reading: a withdrawal meanwhile is pruned
            report = term_index.warm_documents(catalog)
            scope = app.scope
            report["readings"] = len(scope.candidates(catalog))   # decodes and keeps them (storage._decoded)
            companies.Resolver(scope.document_ids or (), app.labels)
    except Exception as error:  # noqa: BLE001 - each is then made when a question needs it
        report = {"failed": type(error).__name__}
    events.emit("warm_caches", "failed" if "failed" in report else "ok", perf_counter()-started, report)
    return report


def server(args):
    from .guest_chat import GuestReader, PROVIDERS
    public_host = public_demo.validate(args)
    gate = entry_access.EntryAccess(public=bool(public_host)) if getattr(args, "entry_lock", False) else None
    provider = getattr(args, "guest_chat", None)
    if provider is not None and provider not in PROVIDERS:
        raise ValueError("Unsupported guest chat provider")
    if getattr(args, "topic_luna", False):
        raise ValueError("Subscription-based tag review is no longer supported")
    sys.setswitchinterval(min(sys.getswitchinterval(), SWITCH_INTERVAL))
    mode = embedding_control.site_mode(args)
    if mode:
        args = SimpleNamespace(**vars(args), embedding_models=embedding_control.Models(args, mode, load_search_models))
    no_embeddings = getattr(args, "no_embeddings", False)
    guest_root = getattr(args, "guest_root", None)
    guest_chat = None
    switchable = getattr(args, "guest_chat_switch", False)
    if switchable and not public_host and (guest_root is None or getattr(args, "bind_host", "127.0.0.1") != "127.0.0.1"
                       or getattr(args, "reader_setup", True) is False):
        raise ValueError("Guest connection setup requires an unlocked loopback guest server")
    if provider and public_host:
        guest_chat = public_demo.managed_reader(args)
    elif provider:
        if guest_root is None or getattr(args, "bind_host", "127.0.0.1") != "127.0.0.1":
            raise ValueError("Guest chat requires a loopback guest server")
        guest_chat = GuestReader(provider, getattr(args, "reader_model_id", None),
                                 getattr(args, "reader_effort", "low"),
                                 ollama_port=getattr(args, "ollama_port", None) or model_clients.OLLAMA_PORT)
        if getattr(args, "explicit_reader_effort", getattr(args, "reader_effort", None) is not None):
            guest_chat.initial_effort = args.reader_effort
    guest_budget = reader_budget(args) if switchable or (guest_chat and guest_chat.external) else None
    openssl = guest_backup.configured_openssl() if guest_root is not None else None
    if guest_root is not None:
        capacity = Capacity.from_environment(local=getattr(args, "bind_host", "127.0.0.1") == "127.0.0.1")
        if public_host and not capacity:
            raise ValueError("The hosted demo requires per-workspace storage limits")
        template = initial_search_models(args)
        broker = None
        if guest_budget and getattr(args, "topic_discovery", False) and getattr(args, "topic_recommendations", False):
            from .topic_api import ApiBroker
            broker = ApiBroker(guest_chat, guest_budget)
        demo = args.ui_dir and getattr(args, "topic_discovery", False) and getattr(args, "demo_documents", False)
        def new_guest(root, principal):
            workspace = open_workspace_app(args, template, root, principal, "5", guest=True, capacity=capacity)
            if public_host:
                workspace.reader_setup = False
                workspace.hosted = True
                workspace.managed_demo = guest_chat is not None
                workspace.demo_reader = guest_chat
            return workspace

        from .hosted_workspaces import HostedWorkspaces
        workspace_type = HostedWorkspaces if public_host else GuestWorkspaces
        accounts = workspace_type(guest_root, new_guest, capacity=capacity,
            backup_enabled=openssl is not None, topic_luna=broker,
            documents=demo_documents.load(capacity) if demo else ())
    else:
        accounts = AccountWorkspaces(args) if getattr(args, "workspace_root", None) is not None else None
    app = None if accounts is not None else App(args)
    if app and mode == "on":
        try:
            embedding_control.check_model(dense.active())
        except embedding_control.MODEL_ERRORS:
            app.embedding_mode, app.no_embeddings, app.embedding_failed = "off", True, True
    try:
        if getattr(args, "prepare_demo", False):
            accounts.prepare_demo()
        http = LocalServer((getattr(args, "bind_host", "127.0.0.1"), args.port), Handler)
    except BaseException:
        if isinstance(accounts, GuestWorkspaces):
            accounts.close()
        raise
    http.app, http.accounts = app, accounts
    http.entry = gate
    http.public_host = public_host
    http.no_embeddings = no_embeddings
    http.guest_chat = guest_chat
    http.guest_chat_choices = ("key", "demo") if public_host else ("key", "ollama", "demo") if switchable else ()
    http.guest_chat_budget = guest_budget
    http.visual_read = bool(getattr(args, "visual_read", False))
    http.guest_backup = openssl
    if http.guest_backup:
        try:
            http.backup_provenance = guest_backup.provenance_key(guest_root)
        except (OSError, ValueError):
            http.server_close()
            raise
    http.topic_recommendations = guest_root is not None and getattr(args, "topic_recommendations", False)
    http.topic_matches = http.topic_recommendations and getattr(args, "topic_discovery", False)
    http.auto_topics = http.topic_matches and getattr(args, "auto_topics", True)
    http.ui = args.ui_dir.resolve() if args.ui_dir else None
    if not no_embeddings and not mode:
        kure.preload()
    return http


def serve_until_shutdown(http):
    def stop(_signal, _frame):
        # BaseServer.shutdown waits for the serving loop from another thread.
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        Thread(target=http.shutdown, name="http-shutdown", daemon=True).start()

    previous = signal.signal(signal.SIGTERM, stop)
    try:
        http.serve_forever()
    finally:
        signal.signal(signal.SIGTERM, previous)


def main():
    args = parse_server_args(__doc__)
    if args.workspace_root is not None or args.guest_root is not None:
        with server(args) as http:
            profile = "private demo" if http.public_host else "temporary guest" if args.guest_root is not None else "authenticated"
            origin = f"https://{http.public_host}" if http.public_host else f"http://127.0.0.1:{http.server_port}"
            print(f"Akasha at {origin}/ ({profile})", flush=True)
            serve_until_shutdown(http)
        return
    if args.db.exists():
        # DEC-1: refresh readings left by an earlier adapter before serving.
        with Catalog(args.db) as catalog:
            report = refresh_stale_observations(catalog, Events(args.events))
        if report["checked"]:
            print(json.dumps({key: report[key] for key in ("checked", "refreshed", "failed")},
                             ensure_ascii=False), flush=True)
    started = perf_counter()
    settings = embedding_control.configuration(args)
    if embedding_control.site_mode(args) in ("ask", "off"):
        settings = replace(settings, enabled=False)
    found = dense.start(settings)
    Events(args.events).emit("search_mode", found["mode"], perf_counter()-started,
                             {key: found[key] for key in ("reason", "device", "model", "error")})
    if args.db.exists() and getattr(args, "upload_dir", None) is not None:
        record_upload_files(args.db, args.upload_dir)
    if not embedding_control.site_mode(args) and found["mode"] == "dense" and args.db.exists() and not getattr(args, "no_dense_fill", False):
        # Pages registered while the model was off have no vector, and one missing vector turns a question back to
        # the word search; they are filled in the background (questions take turns with the batches).
        Thread(target=fill_missing_vectors, args=(args.db, Events(args.events)), daemon=True,
               name="vector-fill").start()
    with server(args) as http:
        if http.app.embedding_mode == "on" and args.db.exists() and not getattr(args, "no_dense_fill", False):
            with Catalog(args.db) as catalog, http.app.embedding_lock:
                embedding_control.backfill(http.app, http.app.current_versions(catalog))
        if args.db.exists():
            # What the first question would otherwise make, in the background: the word counts of every registered
            # page (read back from the catalog), the decoded readings of this server's pages and the company names
            # of its report labels. A question asked meanwhile makes what it needs itself.
            Thread(target=warm_caches, args=(http.app, Events(args.events)), daemon=True,
                   name="warm-caches").start()
        print(search_line(http.app),flush=True)
        if args.db.exists():
            # Design §6: a person's topic id that the current topic list no longer has is ignored with a warning
            # (a count only; no topic name or description is printed).
            with Catalog(args.db) as catalog:
                ignored = http.app.content_tags(catalog)[1]
            if ignored:
                print(f"현재 주제 목록에 없는 직접 정한 주제 {ignored}건은 무시합니다(승인 목록의 axis_tags 확인).",
                      flush=True)
        if http.app.reader_model is not None:
            total = args.reader_total_tokens
            print(f"읽기 경로 모델: {http.app.reader_model.name} · "
                  f"토큰 누적 상한 {f'{total:,}' if total is not None else '없음'} · 질문 하나의 상한: "
                  f"토큰 {f'{args.reader_request_tokens:,}' if args.reader_request_tokens else '없음'}, "
                  f"시간 {f'{args.reader_request_seconds}초' if args.reader_request_seconds else '없음'}, "
                  f"글 {args.reader_read_chars or reading.MAX_READ_CHARS:,}자",flush=True)
        if http.app.upload_dir is not None:
            print(f"올린 파일 보관: {http.app.upload_dir} (승인 목록 없이 업로드 허용)",flush=True)
        print(f"Research Harness v1 at http://127.0.0.1:{http.server_port}/",flush=True)
        serve_until_shutdown(http)


if __name__ == "__main__":
    main()
