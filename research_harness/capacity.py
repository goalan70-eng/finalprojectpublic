"""Limits and isolated document parsing for larger guest workspaces."""

from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic

from .contracts import ExtractedSpan, Failure, Locator


MIB = 1024 ** 2
BLOCK_BYTES = MIB

# Local, single-user profile. These are ceilings, not preallocated files.
# Original bytes also live in SQLite, with extra room for rollback journals.
DESKTOP_LIMITS = {
    "UPLOAD_MIB": 512, "OFFICE_MIB": 128, "ORIGINALS_MIB": 20 * 1024, "DOCUMENTS": 3000,
    "TEMP_MIB": 128 * 1024, "CATALOG_MIB": 28 * 1024, "VECTORS_MIB": 6 * 1024,
    "DERIVED_MIB": 64, "PARSER_MIB": 3072, "PDF_PAGES": 2000,
    "WORKSPACE_SPANS": 150_000, "WORKSPACES": 1, "HEAVY_JOBS": 1, "PARSER_SECONDS": 300,
}


@dataclass(frozen=True)
class Capacity:
    upload_mib: int
    office_mib: int
    originals_mib: int
    documents: int
    total_mib: int
    catalog_mib: int
    vectors_mib: int
    derived_mib: int
    parser_mib: int
    pdf_pages: int
    workspace_spans: int
    workspaces: int
    jobs: int
    timeout_seconds: int

    @classmethod
    def from_environment(cls, *, local=True):
        mode = os.environ.get("AKASHA_GUEST_MODE", "standard")
        if mode == "standard":
            return None
        if mode not in ("expanded", "desktop"):
            raise ValueError("AKASHA_GUEST_MODE must be standard, expanded or desktop")
        if mode == "desktop" and not local:
            raise ValueError("Desktop capacity is restricted to loopback")

        def number(key, default, low, high):
            if mode == "desktop":
                default = high = DESKTOP_LIMITS[key]
            value = os.environ.get("AKASHA_" + key, str(default))
            if not value.isascii() or not value.isdecimal() or len(value) > 6 or not low <= int(value) <= high:
                raise ValueError(f"AKASHA_{key} must be between {low} and {high}")
            return int(value)

        result = cls(
            number("UPLOAD_MIB", 128, 1, 128), number("OFFICE_MIB", 16, 1, 32),
            number("ORIGINALS_MIB", 1024, 1, 1024), number("DOCUMENTS", 100, 1, 100),
            number("TEMP_MIB", 8192, 128, 8192), number("CATALOG_MIB", 1280, 16, 2048),
            number("VECTORS_MIB", 96, 8, 256), number("DERIVED_MIB", 16, 1, 32),
            number("PARSER_MIB", 1536, 256, 3072), number("PDF_PAGES", 512, 1, 1000),
            number("WORKSPACE_SPANS", 3500, 1, 5000), number("WORKSPACES", 2, 1, 8),
            number("HEAVY_JOBS", 1, 1, 2), number("PARSER_SECONDS", 150, 5, 300),
        )
        if result.upload_mib > result.originals_mib or result.catalog_mib < result.originals_mib + 16:
            raise ValueError("The catalog needs space for the original budget and its evidence")
        # Rollback journals may coexist with the database files; both parser slots may belong to one workspace.
        reserved = result.originals_mib + 2 * (result.catalog_mib + result.vectors_mib)
        reserved += result.jobs * result.derived_mib + 16
        if result.workspaces * reserved > result.total_mib:
            raise ValueError("The guest workspace reservations exceed AKASHA_TEMP_MIB")
        return result

    def file_bytes(self, fmt):
        return (self.upload_mib if fmt == "pdf" else min(self.upload_mib, self.office_mib)) * MIB

    def public_limits(self):
        return {"pdf_mib": self.upload_mib, "office_mib": min(self.upload_mib, self.office_mib),
                "originals_mib": self.originals_mib, "documents": self.documents,
                "pdf_pages": self.pdf_pages}


def read_spans(source, fmt, limits, cancelled, *, page_range=(), expected_sha256=None, batch_cache=None,
               include_publication=True):
    """Read only the bounded, trusted worker output. Cancel the isolated parser when asked."""
    if cancelled and cancelled():
        raise Failure("extraction", "registration_cancelled")
    with TemporaryDirectory(prefix=".parse-", dir=source.parent) as staging:
        output = Path(staging) / "spans.jsonl"
        status = Path(staging) / "state"
        context_path = Path(staging) / "batch.json"
        if batch_cache is not None:
            if expected_sha256 and page_range and batch_cache.get("version") == expected_sha256:
                context_path.write_bytes(batch_cache["payload"])
            batch_cache.clear()
        byte_limit = limits.file_bytes("pdf" if fmt.startswith("pdf") else fmt)
        command = [sys.executable, "-B", "-m", "research_harness.capacity", str(source), fmt,
                   str(output), str(status), str(limits.parser_mib), str(limits.derived_mib),
                   str(limits.pdf_pages), expected_sha256 or "-", str(byte_limit), str(int(include_publication)),
                   *(str(page) for page in page_range)]
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, cwd=Path(__file__).resolve().parent.parent,
                              creationflags=flags) as worker:
            deadline = monotonic() + limits.timeout_seconds
            try:
                while worker.poll() is None:
                    if cancelled and cancelled():
                        raise Failure("extraction", "registration_cancelled")
                    if monotonic() >= deadline:
                        raise Failure("extraction", "parser_time_limit")
                    try:
                        worker.wait(timeout=.15)
                    except subprocess.TimeoutExpired:
                        pass
            finally:
                if worker.poll() is None:
                    worker.kill()
                    worker.wait()
            if worker.returncode or not status.exists():
                raise Failure("extraction", "parser_resource_limit")
        outcome, _, expected = status.read_text(encoding="ascii").partition(":")
        if outcome != "ok":
            raise Failure("extraction", outcome)
        if output.stat().st_size > limits.derived_mib * MIB:
            raise Failure("extraction", "derived_storage_limit")
        if cancelled and cancelled():
            raise Failure("extraction", "registration_cancelled")
        with output.open(encoding="utf-8") as file:
            if fmt == "pdf-probe":
                return int(file.read())
            spans = [ExtractedSpan(Locator(**row["locator"]), row["text"], row["native"])
                     for line in file if (row := json.loads(line))]
            if not expected.isdecimal() or len(spans) != int(expected):
                raise Failure("validation", "invalid_source_mapping")
            if batch_cache is not None and context_path.is_file() and context_path.stat().st_size <= MIB:
                batch_cache.update(version=expected_sha256, payload=context_path.read_bytes())
            return spans


def _worker(source, fmt, output, status, parser_mib, derived_mib, pdf_pages, digest, byte_limit, include_publication, *pages):
    from dataclasses import asdict
    if sys.platform.startswith("linux"):
        import resource
        memory = int(parser_mib) * MIB
        disk = int(derived_mib) * MIB
        resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
        resource.setrlimit(resource.RLIMIT_FSIZE, (disk, disk))
    try:
        original = Path(source)
        if digest != "-":
            # Parse the exact bytes that were verified, even if the upload path is replaced mid-batch.
            with original.open("rb") as stream:
                original = stream.read(int(byte_limit) + 1)
            if len(original) > int(byte_limit) or sha256(original).hexdigest() != digest:
                raise Failure("validation", "original_digest_mismatch")
        if fmt == "pdf-probe":
            with open(output, "w", encoding="ascii") as file:
                file.write(str(pdf_page_count(original, int(pdf_pages))))
            Path(status).write_text("ok", encoding="ascii")
            return
        context_path = Path(output).with_name("batch.json")
        batch_context = {}
        if pages and digest != "-" and context_path.exists():
            batch_context = json.loads(context_path.read_bytes())
            context_path.unlink()
        if fmt in ("pdf", "pdf-legacy"):
            from .extraction import extract_pdf
            page_range = tuple(map(int, pages)) or None
            spans = extract_pdf(original, max_pages=int(pdf_pages), max_text_bytes=8 * MIB,
                                page_range=page_range, batch_context=batch_context if digest != "-" else None,
                                include_publication=include_publication == "1")
            if fmt == "pdf-legacy":
                spans = preserve_pdfium_text(original, spans)
        else:
            # The caller enforces the smaller input bound for these in-memory adapters.
            if isinstance(original, Path):
                original = original.read_bytes()
            if fmt in {"docx", "pptx"}:
                from .office import extract_office
                spans = extract_office(original, fmt)
            else:
                from .sheet_extraction import extract_sheet
                spans = extract_sheet(original, fmt)
        # Keep native file parsers inside the bounded worker. Check the actual
        # page/slide count independently, then verify the transport count too.
        if fmt == "pdf" and not pages:
            count = pdf_page_count(original, int(pdf_pages))
        elif fmt == "pptx":
            from .office_render import slide_count
            count = slide_count(original)
        else:
            count = len(spans)
        if count != len(spans):
            raise Failure("validation", "invalid_source_mapping")
        written = 0
        with open(output, "wb") as file:
            for span in spans:
                row = (json.dumps(asdict(span), ensure_ascii=False) + "\n").encode()
                written += len(row)
                if written > int(derived_mib) * MIB:
                    raise Failure("extraction", "derived_storage_limit")
                file.write(row)
        if batch_context:
            # Optional reuse is bounded by the existing per-worker disk quota.
            data = json.dumps(batch_context, ensure_ascii=False, separators=(",", ":")).encode()
            if len(data) <= min(MIB, int(derived_mib) * MIB - written):
                context_path.write_bytes(data)
    except Failure as error:
        result = error.code
    except MemoryError:
        result = "parser_resource_limit"
    else:
        result = f"ok:{count}"
    Path(status).write_text(result, encoding="ascii")


def pdf_page_count(source, maximum):
    from pypdfium2 import PdfDocument, PdfiumError

    try:
        with PdfDocument(source) as pdf:
            count = len(pdf)
    except (OSError, PdfiumError) as error:
        raise Failure("extraction", "pdf_parse_failed") from error
    if not 1 <= count <= maximum:
        raise Failure("extraction", "pdf_page_limit")
    return count


def preserve_pdfium_text(source, spans):
    """Preserve citation text and locators of previously registered PDFium batches."""
    from .pdf_tables import PDF_RENDER_LOCK
    with PDF_RENDER_LOCK:
        text = pdf_text_batch(source, spans[0].locator.number, spans[-1].locator.number)
        return [ExtractedSpan(old.locator, old.text, span.native) for old, span in zip(text, spans, strict=True)]


def pdf_text_batch(source, start, stop):
    from pypdfium2 import PdfDocument, PdfiumError

    try:
        with PdfDocument(source) as pdf:
            if not 1 <= start <= stop <= len(pdf):
                raise Failure("extraction", "invalid_source_mapping")
            for physical in range(start, stop + 1):
                with closing(pdf[physical - 1]) as page, closing(page.get_textpage()) as text_page:
                    text = text_page.get_text_bounded().replace("\r\n", "\n").strip()
                if len(text.encode()) > 128 * 1024:
                    raise Failure("extraction", "pdf_text_limit")
                yield ExtractedSpan(Locator("page", physical), text, None)
    except (OSError, PdfiumError) as error:
        raise Failure("extraction", "pdf_parse_failed") from error


if __name__ == "__main__":
    _worker(*sys.argv[1:])
