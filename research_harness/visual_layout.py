"""Workspace-scoped background inspection over already authorized original PDF pages."""
from dataclasses import dataclass, field
from hashlib import sha256
import json
import os
from contextlib import nullcontext
from pathlib import Path
from queue import Empty, Queue
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
from time import perf_counter
from uuid import uuid4

from .priority_work import PriorityWorkQueue
from .storage import Catalog
from .validation import check_original
from .visual_index import LABELS, normalized
from .visual_live import region_token
from .workspace_memory import windows_disk_path

MODES = {"preliminary":"s", "detailed":"heron", "page":"heron", "document":"heron"}
PRIORITY = {"page": 10, "preliminary": 20, "detailed": 30, "document": 40}
TERMINAL = {"ready", "failed", "cancelled"}


def load_config(path):
    config = json.loads(path.read_text(encoding="utf-8-sig"))
    cores = config.get("cpu_cores", 1)
    if type(cores) is not int or not 1 <= cores <= 2:
        raise ValueError("Layout CPU cores must be one or two")
    return config


COORDINATES = "display_normalized_xyxy_top_left_after_rotation"


@dataclass(frozen=True)
class PageRef:
    evidence_id: str
    document_id: str
    version: str
    page: int
    citation_url: str

    def authority(self):
        return self.evidence_id, self.version, self.document_id

    def original(self):
        return {"evidence_id":self.evidence_id,"document_id":self.document_id,
                "document_sha256":self.version,"physical_page":self.page,
                "citation_url":self.citation_url,"reference_type":"original_pdf_page"}


@dataclass
class LayoutJob:
    owner: object
    epoch: int
    mode: str
    sources: tuple[PageRef, ...]
    state: str = "queued"
    pages: list = field(default_factory=list)
    lock: Lock = field(default_factory=Lock)
    started: float = field(default_factory=perf_counter)
    enqueued: float = field(default_factory=perf_counter)
    cancelled: Event = field(default_factory=Event)
    release: object = None
    scratches: dict = field(default_factory=dict)
    finished_ms: float | None = None

    def view(self):
        with self.lock:
            elapsed = self.finished_ms if self.finished_ms is not None else (perf_counter()-self.started)*1000
            return {"schema":"akasha-visual-page-job-v1","status":self.state,"mode":self.mode,
                    "done":len(self.pages),"total":len(self.sources),"pages":list(self.pages),
                    "elapsed_ms":elapsed,"can_cancel":self.state in ("queued","running"),
                    "can_retry":self.state in ("failed","cancelled"),**({"error":"visual_layout_failed"} if self.state=="failed" else {})}


def page_result(source, raw, model):
    full = source.original() | {"raster_sha256":raw["raster_sha256"]}
    boxes = []
    for entry in raw["boxes"][:64]:
        boxes.append({"body_bbox":normalized(entry["bbox"]),"detection_confidence":entry["score"],
                      "review_status":"full_page","boundary_completeness":"unverified",
                      "expanded_evidence_ref":None})
    return {"evidence_id":source.evidence_id,"document_id":source.document_id,
            "document_sha256":source.version,"physical_page":source.page,
            "rotation_degrees":raw["frame"]["rotation"],"frame":raw["frame"],"full_page_ref":full,
            "coordinate_space":COORDINATES,
            "source":{"version":source.version,"locator":{"kind":"page","number":source.page},
                      "evidence_id":source.evidence_id,"document_id":source.document_id,
                      "citation_url":source.citation_url},
            "classifier":raw.get("classifier","disabled"),
            "regions":boxes,"page_state":"regions_found" if boxes else "no_visual_material","model":"PP-DocLayout-S" if model=="s" else "Heron",
            "revision":raw["profile"]["revision"],
            "performance":{"detection_cache_hit":raw["profile"]["cache_hit"],
                           "render_cache_hit":raw["render"]["render_hit"],
                           "render_ms":raw["render"].get("render_s",0.)*1000,
                           "cache_lookup_ms":raw["profile"].get("cache_lookup_s",0.)*1000,
                           "worker_io_ms":raw.get("source_io_ms",0.),
                           "model_init_ms":raw["profile"]["model_init_s"]*1000,
                           "inference_ms":raw["profile"]["inference_s"]*1000}}


class LayoutWorker:
    def __init__(self, config, directory):
        self.directory = directory
        self.config = config
        self.child = None
        self.exchange = Lock()
        self.closed = False
        self.lock = Lock()

    @staticmethod
    def _read(child, lines):
        try:
            for line in child.stdout:
                lines.put(line)
        except (OSError,ValueError):
            pass
        finally:
            lines.put(None)

    def inspect(self, original, version, page, model, workspace=None, *, allow_ocr=True):
        # A single subprocess has one response stream shared across all guest jobs.
        with self.exchange:
            return self._inspect(original, version, page, model, workspace, allow_ocr)

    def _inspect(self, original, version, page, model, workspace, allow_ocr):
        workspace = self.directory if workspace is None else workspace
        with self.lock:
            if self.closed:
                raise RuntimeError("Layout worker is closed")
            if not self.child or self.child.poll() is not None:
                command = [self.config[k] for k in ("python","worker","small","heron")]
                env = os.environ | {"PYTHONIOENCODING":"utf-8","PYTHONDONTWRITEBYTECODE":"1",
                                    "AKASHA_LAYOUT_CORES":str(self.config.get("cpu_cores",1))}
                if self.config.get("pythonpath"):
                    env["PYTHONPATH"] = os.pathsep.join(self.config["pythonpath"])
                with (self.directory/"worker.log").open("ab") as log:
                    self.child = subprocess.Popen(command+[str(self.directory)],stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,stderr=log,text=True,encoding="utf-8",
                        env=env,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
                self.lines = Queue()
                Thread(target=self._read,args=(self.child,self.lines),daemon=True).start()
            child, lines = self.child, self.lines
        try:
            child.stdin.write(json.dumps({"original":str(original),"version":version,"page":page,"model":model,
                                          "workspace":str(workspace), "allow_ocr":allow_ocr})+"\n")
            child.stdin.flush()
            line = lines.get(timeout=180)
            if line is None:
                raise RuntimeError("Layout worker exited")
            raw = json.loads(line)
            if raw.get("status") != "ready":
                raise RuntimeError("Layout worker could not analyze the page")
            return raw
        except (Empty,OSError,ValueError,RuntimeError):
            self._stop(child)
            raise

    def _stop(self, child):
        with self.lock:
            if child.poll() is None:
                child.kill()
            child.wait()
            child.stdin.close()
            child.stdout.close()
            if self.child is child:
                self.child = None

    def close(self):
        with self.lock:
            self.closed = True
            child = self.child
        if child:
            self._stop(child)


class VisualLayout:
    def __init__(self, app, config_path):
        self.app = app
        self.cfg = load_config(config_path)
        identity = json.dumps([str(app.db.resolve()), app.principal, app.collection], ensure_ascii=False)
        workspace = getattr(app, "workspace_path", None)
        self.directory = windows_disk_path(workspace / "visual-cache" if workspace else
                                           Path(self.cfg["cache"]).resolve() / sha256(identity.encode()).hexdigest()[:32])
        # GuestWorkspaces supplies the same queue and worker used by all guest jobs.
        self.pool = self.admit = None
        self.worker = None if workspace else LayoutWorker(self.cfg, self.directory)
        self.jobs = {}
        self.active = {}
        self.lock = Lock()
        self.closed = False

    def bind(self, pool, worker, admit):
        self.pool, self.worker, self.admit = pool, worker, admit

    def submit(self, owner, epoch, mode, sources):
        identity = (id(owner), epoch, mode, sources)
        with self.lock:
            if self.closed:
                return None
            if identity in self.active:
                return self.active[identity]
            if len(self.active) >= 8:
                return None
            release = self.admit() if self.admit is not None else lambda: None
            if release is None:
                return None
            if len(self.jobs) >= 32:
                oldest = next(key for key, job in self.jobs.items() if job.state in TERMINAL)
                del self.jobs[oldest]
            if self.pool is None:
                self.directory.mkdir(parents=True, exist_ok=True)
                self.pool = PriorityWorkQueue()
            key = uuid4().hex
            job = LayoutJob(owner, epoch, mode, sources, release=release)
            self.active[identity] = key
            self.jobs[key] = job
            self.pool.submit(self._step, identity, job, priority=PRIORITY[mode])
            return key

    def authorized(self, catalog, job):
        if job.epoch != self.app.grade_epoch:
            return False
        current = self.app.current_versions(catalog)
        scope = self.app.scope
        return (all(current.get(ref.document_id) == ref.version for ref in job.sources)
                and catalog.evidence_set_allowed(scope.identity, [p.authority() for p in job.sources],
                                                 scope.document_ids, collection=scope.collection))

    def _lookup(self, catalog, key, owner):
        with self.lock:
            job = self.jobs.get(key)
        if job is None or job.owner is not owner or not self.authorized(catalog, job):
            return None
        return job

    def lookup(self, catalog, key, owner):
        job = self._lookup(catalog, key, owner)
        return job.view() if job is not None else None

    def control(self, catalog, key, owner, action):
        job = self._lookup(catalog, key, owner)
        if job is None:
            return None
        with job.lock:
            if action == "cancel" and job.state not in TERMINAL:
                job.cancelled.set()
                job.state = "cancelling"
            retry = action == "retry" and job.state in ("failed", "cancelled")
        if action == "retry":
            if not retry:
                return 409, job.view()
            new_key = self.submit(owner, job.epoch, job.mode, job.sources)
            return (202, self.accepted(new_key)) if new_key else (
                429, {"status":"failed", "error":"visual_queue_full"})
        return 200, job.view()

    def accepted(self, key):
        with self.lock:
            job = self.jobs[key]
        return {"status":job.view()["status"],
                "job_url":f"/api/v1/research/visual-layout/{key}", "total":len(job.sources)}

    def task_snapshot(self, catalog, owner):
        with self.lock:
            jobs = list(self.jobs.items())
        phases = {"queued":"queued", "running":"analyzing", "cancelling":"cancelling",
                  "ready":"completed", "failed":"failed", "cancelled":"cancelled"}
        tasks = []
        for key, job in jobs:
            if job.owner is owner and self.authorized(catalog, job):
                state = job.view()
                tasks.append(state | {"id":key, "kind":"visual_layout", "name":job.mode,
                                      "phase":phases[state["status"]],
                                      "document_ids":list(dict.fromkeys(ref.document_id for ref in job.sources)),
                                      "job_url":f"/api/v1/research/visual-layout/{key}"})
        return tasks

    def _page_cache(self, version):
        if self.admit is None:
            return self.directory
        if not re.fullmatch(r"[0-9a-f]{64}", version):
            raise ValueError("Invalid visual cache version")
        # 16-hex (64-bit) subdir keeps nested rasters/<64-hex>.json.tmp well below Windows MAX_PATH (260).
        return self.directory / version[:16]

    def _original(self, catalog, page, job, cache_dir):
        scratch = job.scratches.get(cache_dir)
        if scratch is None:
            cache_dir.mkdir(parents=True, exist_ok=True)
            scratch = job.scratches[cache_dir] = TemporaryDirectory(dir=cache_dir, prefix="j")
        # Keep the scratch PDF path short to avoid Windows MAX_PATH (260) failures under deep temp dirs.
        path = Path(scratch.name) / f"{page.version[:12]}.pdf"
        disk_path = windows_disk_path(path)
        if disk_path.exists():
            return path
        original = self.app.scope.source(catalog, page.evidence_id)
        if original is None or original["version"] != page.version:
            raise ValueError("Original version unavailable")
        check_original(original["original"], page.version)
        disk_path.write_bytes(original["original"])
        return path

    def embed_page(self, catalog, document, version, number):
        key = catalog.evidence_at(document, "page", number)
        ref = PageRef(key, document, version, number, "")
        job = LayoutJob(None, self.app.grade_epoch, "preliminary", (ref,))
        if not key or self.closed or not self.authorized(catalog, job):
            return

        def raster():
            # The background scan intentionally discards its raster. Only an image encoder needs it again.
            from .visual_read import render_pdf_page
            source = self.app.scope.source(catalog, key)
            if not source or source["version"] != version:
                raise ValueError("Original version unavailable")
            check_original(source["original"], version)
            return render_pdf_page(source["original"], number).png_bytes

        self.app.live_visual.embed_page(ref, raster)

    def index_page(self, catalog, item, number):
        key = catalog.evidence_at(item.document_id, "page", number)
        ref = PageRef(key, item.document_id, item.sha, number, "")
        job = LayoutJob(None, self.app.grade_epoch, "preliminary", (ref,))
        if not key or self.closed or not self.authorized(catalog, job):
            return
        # A background scan keeps only the compact index. Rasters and the
        # temporary original are removed even if the worker fails.
        self.directory.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=self.directory, prefix="i") as scratch:
            path = Path(scratch) / f"{item.sha[:12]}.pdf"
            disk_path = windows_disk_path(path)
            try:
                os.link(item.path, disk_path)
            except OSError:
                disk_path.write_bytes(item.path.read_bytes())
            options = {} if self.app.ocr.enabled else {"allow_ocr": False}
            raw = self.worker.inspect(path, item.sha, number, "s", Path(scratch), **options)
            if not self.closed and self.authorized(catalog, job):
                self.app.live_visual.publish(ref, raw, "s", raster_directory=Path(scratch))

    def _step(self, identity, job):
        state = "failed"
        try:
            if job.cancelled.is_set():
                state = "cancelled"
                return
            with job.lock:
                job.state = "running"
                page = job.sources[len(job.pages)]
            started = perf_counter()
            queue_ms = (started - job.enqueued) * 1000
            memory = getattr(self.app, "memory", None)
            with (memory.active() if memory else nullcontext()), Catalog(self.app.db) as catalog:
                if not self.authorized(catalog, job):
                    return
                cache_dir = self._page_cache(page.version)
                path = self._original(catalog, page, job, cache_dir)
                io_ms = (perf_counter() - started) * 1000
                model = MODES[job.mode]
                request = (path, page.version, page.page, model)
                raw = self.worker.inspect(*request, cache_dir) if self.admit else self.worker.inspect(*request)
                if not self.authorized(catalog, job):
                    return
                with job.lock:
                    if job.cancelled.is_set():
                        state = "cancelled"
                        return
                    record = page_result(page, raw, model)
                    if getattr(self.app, "live_visual", None):
                        detected = self.app.live_visual.publish(page, raw, model, raster_directory=cache_dir)
                        for box, region in zip(record["regions"], detected.regions):
                            box.update(kind=region.group, label=LABELS[region.group],
                                       citation_url=f"{page.citation_url}&visual_region={region_token(region)}")
                        record["ocr_status"] = raw.get("ocr_status", "not_needed")
                    record["performance"].update(scheduler_wait_ms=queue_ms, source_io_ms=io_ms)
                    job.pages.append(record)
                    if len(job.pages) < len(job.sources):
                        job.enqueued = perf_counter()
                        self.pool.submit(self._step, identity, job, priority=PRIORITY[job.mode])
                        state = None
                    else:
                        state = "ready"
        except Exception:
            # Diagnostics stay in the owning workspace.
            from traceback import format_exc
            self.directory.mkdir(parents=True, exist_ok=True)
            with (self.directory / "jobs.log").open("a", encoding="utf-8") as log:
                log.write(format_exc())
        finally:
            if state is not None:
                try:
                    for scratch in list(job.scratches.values()):
                        try:
                            scratch.cleanup()
                        except OSError:
                            pass
                    job.scratches.clear()
                finally:
                    # Publish the terminal state only after workspace scratch cleanup.
                    # Keep the job active during cleanup so another request cannot duplicate it.
                    with self.lock, job.lock:
                        self.active.pop(identity, None)
                        job.state = "cancelled" if job.cancelled.is_set() else state
                        job.finished_ms = (perf_counter() - job.started) * 1000
                    job.release()

    def forget(self, document_id, version):
        """Drop in-memory job records and per-version disk cache for a withdrawn document."""
        active = []
        with self.lock:
            for key, job in list(self.jobs.items()):
                if any(ref.document_id == document_id or ref.version == version for ref in job.sources):
                    if job.state in TERMINAL:
                        del self.jobs[key]
                    else:
                        active.append(job)
        for job in active:
            with job.lock:
                if job.state not in TERMINAL:
                    job.cancelled.set()
                    job.state = "cancelling"
        if not re.fullmatch(r"[0-9a-f]{64}", version):
            return True
        ok = True
        for name in (version[:16], version):
            target = self.directory / name
            if not target.exists():
                continue
            try:
                if target.is_symlink() or not target.resolve().is_relative_to(self.directory.resolve()):
                    ok = False
                    continue
                shutil.rmtree(windows_disk_path(target, recursive=True))
            except OSError:
                ok = False
        return ok

    def revoke(self):
        with self.lock:
            self.closed = True
            jobs = list(self.jobs.values())
        for job in jobs:
            with job.lock:
                if job.state not in TERMINAL:
                    job.cancelled.set()
                    job.state = "cancelling"

    def close(self):
        self.revoke()
        if self.pool is not None and self.admit is None:
            self.pool.shutdown()
            self.worker.close()
