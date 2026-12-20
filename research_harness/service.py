"""Stable imports for callers of the research service.

The chat and document entry points below are re-exports, with no second
implementation or implicit processing of a document during a question.
"""

from .chat_harness import public_hits, scoped_reading, scoped_research, scoped_search, selection_record
from .cli_queries import export_original, resolve, search
from .document_harness import (
    EVIDENCE_NAMESPACES, LOCATOR_KINDS, OFFICE_PARSERS, PROGRESSIVE_PDF_BATCH,
    PROGRESSIVE_PDF_MIN_PAGES, PROGRESSIVE_PDF_PARSER, REVISIONS, SHEET_PARSERS,
    _kept_spans, parser_identity, refresh_stale_observations, register, register_bytes, register_large_pdf,
)
from .source_media import (
    DOCX_SKETCH_METHOD, MAX_KEPT, MEASURE_LOCK, PAGE_COUNTS, PAGE_COUNT_METHOD, PICTURE_SIDE,
    PICTURE_VERDICTS, PPTX_COUNT_METHOD, PPTX_SKETCH_METHOD, SKETCH_METHOD, SKETCH_SIDE,
    THUMBNAIL_SIDE, KeptMeasures, kept_page_count, kept_slide_count, measure_pictures,
    measure_pptx_pictures, measure_stored_pictures, page_count, page_picture, page_sketch,
)
