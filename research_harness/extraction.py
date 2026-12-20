"""Native PDF text-layer adapter for the first product flow."""

from importlib.metadata import version
from contextlib import ExitStack
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re

from .contracts import ExtractedSpan, Failure, Locator
from .pdf_bars import labelled_bars
from .pdf_context import collect_context, table_title
from .pdf_matrix import PARSER as MATRIX_PARSER
from .pdf_projection_panels import PARSER as PROJECTION_PARSER
from .pdf_tables import (
    PDF_RENDER_LOCK, PDF_TABLE_PARSER, _VisiblePage, extract_ledgers,
    potential_ledger, potential_matrix, potential_physical,
)


# The finer reading of a page takes glyphs more than this many points apart as separate words (`respaced`).
WORD_GAP = 1.5


def pdf_parser_id() -> str:
    # v2 (2026-12-09): word spaces of the finer reading are added to the page text (`respaced`).
    return f"pdf-text-v2/pdfplumber-{version('pdfplumber')}/pdfminer-{version('pdfminer.six')}"


def pdf_ingestion_id() -> str:
    return (f"{pdf_parser_id()}/{PDF_TABLE_PARSER}/{MATRIX_PARSER}/{PROJECTION_PARSER}"
            f"/pdfium-{version('pypdfium2')}/hierarchical-v4-scoped-context/labelled-bars-1")


def respaced(base: str, fine: str) -> str:
    """`base` with the word spaces of `fine` added where that changes no number and scatters no word.

    `base` is the page read with pdfplumber's 3 point word gap, `fine` the same page read with WORD_GAP. Typeset text
    with no space characters has word gaps under 3 points, so `base` holds whole lines as one word; `fine` has them
    apart but also takes letter-spaced type apart ("12 0", "Tr a n s f o r m": measured on the registered reports,
    2026-12-09). A space of `fine` inside a word of `base` is therefore taken only when
      - no digit stands on either side of it, and
      - the word does not fall into single letters (two or more, and over two thirds of its pieces).
    Readings that differ in more than white space give `base` unchanged.
    """
    if base == fine or "".join(base.split()) != "".join(fine.split()):
        return base
    breaks, after_space = [], False      # for each character of the text that is not white space: a space before it
    for char in fine:
        if char.isspace():
            after_space = True
        else:
            breaks.append(after_space)
            after_space = False
    seen = 0

    def word(match):
        nonlocal seen
        text, start = match[0], seen
        seen += len(text)
        cuts = [at for at in range(1, len(text)) if breaks[start + at]
                and not text[at - 1].isdigit() and not text[at].isdigit()]
        if not cuts:
            return text
        pieces = [text[first:last] for first, last in zip([0, *cuts], [*cuts, len(text)])]
        single = sum(1 for piece in pieces if len(piece) == 1 and piece.isalpha())
        return text if single >= 2 and 3 * single > 2 * len(pieces) else " ".join(pieces)

    return re.sub(r"\S+", word, base)


def _page_text(page) -> str:
    base = (page.extract_text() or "").strip()
    return respaced(base, (page.extract_text(x_tolerance=WORD_GAP) or "").strip()) if base else base


def extract_pdf(original: bytes | Path, *, max_pages=None, max_text_bytes=None,
                page_range: tuple[int, int] | None = None, batch_context=None, include_publication=None) -> list[ExtractedSpan]:
    import pdfplumber

    try:
        spans = []
        with ExitStack() as resources:
            input_source = original if isinstance(original, Path) else BytesIO(original)
            pdf = resources.enter_context(pdfplumber.open(input_source))
            if max_pages is not None and len(pdf.pages) > max_pages:
                raise Failure("extraction", "pdf_page_limit")
            first, last = page_range or (1, len(pdf.pages))
            if page_range and not 1 <= first <= last <= len(pdf.pages):
                raise Failure("extraction", "invalid_source_mapping")
            pages = pdf.pages[first - 1:last]
            from . import pdf_publication
            # A continuation after a scan-only cover can still contain the first searchable text.
            if include_publication is None:
                include_publication = first == 1
            publication = pdf_publication.extract(pdf) if include_publication else None
            rendered = None

            def get_rendered():
                import pypdfium2
                nonlocal rendered
                if rendered is None:
                    rendered = pypdfium2.PdfDocument(original)
                return rendered

            def close_renderer():
                if rendered is not None:
                    with PDF_RENDER_LOCK:
                        rendered.close()

            resources.callback(close_renderer)
            text_bytes = 0

            def read_text(page, *, close=True):
                nonlocal text_bytes
                text = _page_text(page)
                if max_text_bytes is not None:
                    size = len(text.encode())
                    text_bytes += size
                    if size > 128 * 1024 or text_bytes > max_text_bytes:
                        raise Failure("extraction", "pdf_text_limit")
                if close:
                    page.close()
                return text

            # Keep a single page open while recovering its tables. A numbered
            # title needs the document-wide declaration scan, ordinary pages do not.
            texts = []
            context = None
            scanned = False
            # This helper is also used directly outside the worker. Never apply a
            # previous document's scan to another input or a different text limit.
            cache_key = None
            if batch_context is not None and page_range and isinstance(original, bytes):
                cache_key = [sha256(original).hexdigest(), max_text_bytes, pdf_ingestion_id()]
            if (cache_key and batch_context.get("key") == cache_key
                    and batch_context.get("next") == first):
                context = batch_context["context"]
                texts = batch_context["texts"]
                scanned = True
            if not page_range:
                texts = [read_text(page) for page in pages]
                with PDF_RENDER_LOCK:
                    context = collect_context(pdf, texts, get_rendered, _VisiblePage)
                scanned = True
            for number, page in enumerate(pages, first):
                offset = number - first
                if offset == len(texts):
                    texts.append(read_text(page, close=False))
                text = texts[offset]
                if not scanned and any(table_title(line) for line in text.splitlines()):
                    # A title on a later page can invalidate an earlier declaration.
                    # Count every title and verify every declaration before binding.
                    preceding = [read_text(p) for p in pdf.pages[:first - 1]]
                    texts.extend(read_text(p) for p in pdf.pages[number:])
                    with PDF_RENDER_LOCK:
                        context = collect_context(pdf, preceding + texts, get_rendered, _VisiblePage)
                    scanned = True
                native = None
                addressed = context is not None and any(table_title(line) in context[1] for line in text.splitlines())
                if addressed or potential_ledger(text) or potential_matrix(text) or potential_physical(text):
                    try:
                        with PDF_RENDER_LOCK:
                            native = extract_ledgers(page, get_rendered, number, context=context)
                    except Exception:
                        # Structured recovery is optional. Preserve the established text-layer result.
                        native = {"pdf_refusals":[{"reason":"ledger_recovery_unavailable"}]}
                if re.search(r"(?im)^(?:그림|차트|도표|Figure|Fig\.)\s*\d", text):
                    try:
                        bars = labelled_bars(page, text)
                    except (ValueError, TypeError, KeyError, ArithmeticError):
                        bars = None
                    if bars:
                        native = {**(native or {}), "pdf_labelled_bars": bars}
                page.close()
                label = re.search(r"(?im)^\s*PAGE\s*\|\s*(\d+)\s*$", text)
                if publication and text:
                    native = {**(native or {}), pdf_publication.KEY: publication}
                    publication = None
                spans.append(ExtractedSpan(Locator("page", number, label[1] if label else None), text,native))
            if page_range and batch_context is not None:
                batch_context.clear()
                if cache_key and scanned and last < len(pdf.pages):
                    batch_context.update(key=cache_key, next=last + 1, context=context, texts=texts[len(pages):])
    except Failure:
        raise
    except MemoryError:
        raise
    except Exception as error:
        raise Failure("extraction", "pdf_parse_failed") from error
    if not spans:
        raise Failure("extraction", "no_text_layer")
    # A PDF whose pages all lack a text layer (slides or scans saved as pictures) comes back with empty pages; the
    # registration keeps them as picture-only pages (document_harness._kept_spans) and only picture reading reaches them.
    return spans
