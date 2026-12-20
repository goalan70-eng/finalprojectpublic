"""Optional local scan recognition. The native catalog is the only source of verified facts."""
from contextlib import nullcontext
from dataclasses import replace
from functools import lru_cache
from hashlib import file_digest, sha256
from importlib.metadata import version
from io import BytesIO
from itertools import islice
from math import isfinite
import os
from pathlib import Path
from secrets import token_hex
import shutil
import subprocess
from threading import Lock, Thread

from . import dense, kure
from .pdf_tables import PDF_RENDER_LOCK
from .storage import Catalog
from .validation import check_original
from .visual_capture import _display_box

EDGE = 2100
MAX_CHARS = 12000
# Across guest workspaces at most one low-priority OCR process may run at a time.
_SLOT = Lock()


@lru_cache(maxsize=1)
def engine():
    """Only use installed local assets. Recompute their fingerprint on server startup."""
    executable = shutil.which("tesseract")
    if not executable and os.name == "nt":
        executable = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Tesseract-OCR/tesseract.exe"
    if not executable or not Path(executable).is_file():
        return None
    exe = Path(executable).resolve()
    dirs = [exe.parent / "tessdata", Path("/usr/share/tesseract-ocr/5/tessdata"),
            Path("/usr/share/tesseract-ocr/4.00/tessdata"), Path("/usr/share/tessdata"),
            Path("/usr/local/share/tessdata"), Path("/opt/homebrew/share/tessdata")]
    if os.getenv("TESSDATA_PREFIX"):
        dirs.insert(0, Path(os.environ["TESSDATA_PREFIX"]))
    try:
        profile = f"local-v3:{EDGE}:kor+eng:11:{version('pypdfium2')}:{version('Pillow')}"
        for directory in dirs:
            models = [directory / (lang + ".traineddata") for lang in ("kor", "eng")]
            if all(file.is_file() for file in models):
                stamp = sha256(profile.encode())
                for file in (exe, *models):
                    with file.open("rb") as stream:
                        stamp.update(file_digest(stream, "sha256").digest())
                return str(exe), str(directory), stamp.hexdigest()
    except (ImportError, OSError):
        pass
    return None


def _regions(page):
    """Ignore text-only pages, small logos and images already covered by searchable text."""
    import pypdfium2 as pdfium
    text = page.get_textpage()
    try:
        # Some reports draw all letters as paths or store each line as a separate tile.
        if not text.count_chars():
            return [(0, 0, 1, 1)] if next(page.get_objects(), None) else []
        return _unread_images(page, text, pdfium.raw.FPDF_PAGEOBJ_IMAGE)
    finally:
        text.close()


def _unread_images(page, text, image_type):
    frame = page.get_bbox()
    regions = []
    images = page.get_objects(filter=[image_type], max_depth=1)
    for obj in islice(images, 256):
        bounds = obj.get_bounds()
        if not all(map(isfinite, bounds)):
            continue
        box = _display_box(bounds, frame, page.get_rotation())
        left, top, right, bottom = box = tuple(min(1, max(0, n)) for n in box)
        if (right - left) * (bottom - top) >= .06:
            regions.append((box, bounds))
    if regions and text.count_chars() < 40:
        return [(0, 0, 1, 1)]
    return [box for box, bounds in regions if len(text.get_text_bounded(*bounds).strip()) < 40]


def _image(pdf, number, *, full=False):
    from PIL import Image
    with PDF_RENDER_LOCK:
        page = pdf[number - 1]
        try:
            regions = [(0, 0, 1, 1)] if full else _regions(page)
            if not regions:
                return None, False
            bitmap = page.render(scale=EDGE / max(page.get_size()))
            try:
                source = bitmap.to_pil().convert("L")
            finally:
                bitmap.close()
        finally:
            page.close()
    if regions != [(0, 0, 1, 1)]:
        # A single OCR pass over just the image regions preserves the relative reading order.
        sheet = Image.new("L", source.size, 255)
        for box in regions:
            area = tuple(round(n * size) for n, size in zip(box, source.size * 2))
            sheet.paste(source.crop(area), area)
        source = sheet
    data = BytesIO()
    source.save(data, format="PNG")
    return data.getvalue(), regions == [(0, 0, 1, 1)]


def recognize(image, config, start):
    exe, models, _ = config
    command = [exe, "stdin", "stdout", "--tessdata-dir", models, "-l", "kor+eng", "--psm", "11"]
    env = dict(os.environ, OMP_THREAD_LIMIT="1", OMP_NUM_THREADS="1")
    flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS if os.name == "nt" else 0
    with start(command, env=env, creationflags=flags, stdin=subprocess.PIPE,
               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
        try:
            output, _ = process.communicate(image, timeout=40)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            raise
        if process.returncode:
            raise ValueError("Text recognition failed")
    return output.decode("utf-8").replace("\x00", "").strip()[:MAX_CHARS]


class ScanIndex:
    """Serialize automatic and user-requested scans and publish authorized pages separately."""

    def __init__(self, app):
        self.app = app
        self.config = engine()
        self.enabled = True
        self.revision = 0
        self.guard = Lock()  # Guest workspaces bind the existing backup/restore gate.
        self._lock = Lock()
        self._thread = None
        self._process = None
        self._running = None
        self._closed = False
        self._queue = {}
        self._jobs = {}
        self._manual = {}

    @property
    def available(self):
        return self.config is not None

    def _cancel(self):
        self._queue.clear()
        self._jobs.clear()
        self._manual.clear()
        if self._process and self._process.poll() is None:
            self._process.kill()

    def configure(self, enabled):
        with self._lock:
            self.enabled = enabled
            self.revision += 1
            self._cancel()

    def wait_for_pending(self):
        """Called after the last preset registration, before users can enqueue new work."""
        with self._lock:
            worker = self._thread
        if worker:
            worker.join()

    def close(self, *, wait=True):
        with self._lock:
            self._closed = True
            self._cancel()
            worker = self._thread
        if wait and worker:
            worker.join()

    def forget(self, document):
        with self._lock:
            self._queue.pop((document, False), None)
            self._queue.pop((document, True), None)
            self._jobs.pop(document, None)
            self._stop(self._manual.pop(document, None))

    def _stop(self, job):
        if job and job["busy"]:
            job.update(busy=False, phase="cancelled")
            if self._running is job and self._process and self._process.poll() is None:
                self._process.kill()
            self.revision += 1

    def _submit(self, document, job):
        self._queue[document, job["full"]] = job
        if self._thread is None:
            self._thread = Thread(target=self._run, daemon=True, name="akasha-pdf-ocr")
            self._thread.start()

    def enqueue(self, document, revision, *, refresh=False):
        with self._lock:
            if not self.enabled or not self.available or self._closed:
                return
            if not refresh and self._jobs.get(document, {}).get("version") == revision:
                return
            job = dict(document_id=document, version=revision, busy=True, recognized=0, failed=0, vector_failed=0, full=False)
            self._jobs[document] = job
            self._submit(document, job)

    def request_full(self, catalog, source, item, action, job_id):
        """Called after source, grade and version checks. A stale cancel cannot affect a new run."""
        document = item.document_id
        progress = catalog.pdf_progress(document)
        if progress and progress["state"] != "complete":
            return "ocr_not_ready"
        if not self.available:
            return "ocr_unavailable"
        total, completed = catalog.full_ocr_counts(document, item.sha, self.config[2])
        if not total or (progress and total != progress["page_count"]):
            return "ocr_not_ready"
        with self._lock:
            if not self.enabled or self._closed:
                return "ocr_disabled"
            job = self._manual.get(document)
            if job and job["version"] != item.sha:
                job = None
            if action == "cancel":
                if not job or job["id"] != job_id:
                    return "ocr_stale"
                self._queue.pop((document, True), None)
                self._stop(job)
                return {}
            if job and job["busy"]:
                return {"total": total, "remaining": total - job["done"]}
            remaining = total - completed
            if action == "start" and remaining:
                job = dict(id="ocr-" + token_hex(12), source_id=source, document_id=document,
                           version=item.sha, name=item.label, full=True, busy=True, phase="queued",
                           done=completed, total=total, recognized=0, failed=0, vector_failed=0)
                self._manual[document] = job
                self.revision += 1
                self._submit(document, job)
            return {"total": total, "remaining": remaining}

    def schedule(self, catalog, *, refresh=False):
        if not self.available or not self.enabled:
            return
        versions = self.app.current_versions(catalog)
        with self._lock:
            for doc, job in list(self._manual.items()):
                if versions.get(doc) != job["version"]:
                    self._stop(self._manual.pop(doc))
                    self._queue.pop((doc, True), None)
        for item in self.app.sources.values():
            if item.format == "pdf" and versions.get(item.document_id) == item.sha:
                self.enqueue(item.document_id, item.sha, refresh=refresh)

    def status(self, versions):
        with self._lock:
            active = [job for jobs in (self._jobs, self._manual) for key, job in jobs.items()
                      if versions.get(key) == job["version"]]
            recognized = {}
            for job in active:
                doc = job["document_id"]
                recognized[doc] = max(recognized.get(doc, 0), job["recognized"])
            return {"enabled": self.enabled, "available": self.available, "revision": self.revision,
                    "full": [job.copy() for job in active if job["full"]],
                    "recognized": sum(recognized.values()),
                    **{k: sum(j[k] for j in active) for k in ("busy", "failed", "vector_failed")}}

    def rows(self, catalog, scope, documents=None):
        if not self.available or not self.enabled:
            return []
        return catalog.ocr_pages(scope, self.config[2], documents)

    def _run(self):
        app = self.app
        while True:
            with self._lock:
                if not self._queue:
                    self._thread = None
                    return
                document, full = next(iter(self._queue))
                job = self._running = self._queue.pop((document, full))
                if full:
                    job["phase"] = "running"
                    self.revision += 1
            try:
                with app.memory.active() if hasattr(app, "memory") else nullcontext():
                    self._scan(document, job)
            except Exception:
                # A missing dependency, unreadable PDF or full cache must not undo a registration.
                job["failed"] += 1
            finally:
                with self._lock:
                    self._running = self._process = None
                    if full and job["busy"]:
                        job["phase"] = "failed" if job["failed"] or job["done"] < job["total"] else "completed"
                        self.revision += 1
                    job["busy"] = False

    def _owns(self, document, job):
        jobs = self._manual if job["full"] else self._jobs
        return jobs.get(document) is job and job["busy"]

    def _active(self, document, job):
        with self._lock:
            return self._owns(document, job)

    def _current(self, catalog, document, job):
        return (self._active(document, job)
                and self.app.current_versions(catalog).get(document) == job["version"])

    def _scan(self, document, job):
        app = self.app
        method = self.config[2]

        def start(*args, **kwargs):
            with self._lock:
                if not self._owns(document, job):
                    raise ValueError("Cancelled")
                self._process = subprocess.Popen(*args, **kwargs)
                return self._process

        with self.guard:
            if not self._active(document, job):
                return
            with Catalog(app.db) as catalog:
                if not self._current(catalog, document, job):
                    return
                todo = catalog.ocr_pages(app.scope, method, [document], pending=True, full=job["full"])
                cached = self.rows(catalog, app.scope, [document])
                job["recognized"] = len(cached)
                if job["full"]:
                    job["done"] = job["total"] - len(todo)
                original = catalog.original(document, job["version"]) if todo else None
        if todo:
            check_original(original, job["version"])
        # Automatic refresh handles embedding settings. A manual resume only needs unfinished pages.
        if not job["full"]:
            for page in cached:
                if app.no_embeddings or not self._active(document, job):
                    break
                self._publish(page, job, cached=True)
        if not todo:
            return
        import pypdfium2 as pdfium
        with PDF_RENDER_LOCK:
            pdf = pdfium.PdfDocument(original)
        try:
            for page in todo:
                with _SLOT:
                    if not self._active(document, job) or document not in app.scope.document_ids:
                        return
                    try:
                        image, whole = _image(pdf, page.locator.number, full=job["full"])
                        if image is None:
                            continue
                        with self.guard:
                            if not self._active(document, job):
                                return
                            with Catalog(app.db) as catalog:
                                if not self._current(catalog, document, job):
                                    return
                        text = recognize(image, self.config, start)
                    except Exception:
                        job["failed"] += 1
                        continue
                self._publish(replace(page, text=text), job, cached=False, whole=whole, had_text=bool(page.text))
                if job["full"]:
                    with self._lock:
                        if self._owns(document, job):
                            job["done"] += 1
                            self.revision += 1
        finally:
            with PDF_RENDER_LOCK:
                pdf.close()

    def _publish(self, page, job, *, cached, whole=False, had_text=False):
        app = self.app
        with self.guard:
            if not self._active(page.document_id, job):
                return
            with Catalog(app.db) as catalog:
                if not self._current(catalog, page.document_id, job):
                    return
                app.scope.require_current(catalog, [page])
                if not cached:
                    catalog.save_ocr(page, self.config[2], full=whole)
                    if page.text and not had_text:
                        job["recognized"] += 1
            if not page.text or app.no_embeddings:
                return
            try:
                with app.embedding_lock:
                    if app.no_embeddings or not self._active(page.document_id, job):
                        return
                    if folder := kure.auto_model():
                        kure.index_ocr(app.db, folder, page)
                    else:
                        dense.fill_rows([page])
            except Exception:
                job["vector_failed"] += 1
