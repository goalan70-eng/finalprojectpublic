"""Document Harness. Register originals, extract native structure and verify evidence before publication.

The catalog is the boundary with search and tag processing. No reader, question
history or tag generation is involved in building a document's evidence.
"""

from dataclasses import asdict
from hashlib import file_digest, sha256
from pathlib import Path
import sqlite3
from time import perf_counter

from . import term_index
from .authorization import DocumentPolicy, as_identity
from .capacity import preserve_pdfium_text, read_spans
from .catalog_state import Work, content_label
from .contracts import ExtractedSpan, Failure, Locator, stable_id
from .domain import adjudication
from .extraction import extract_pdf, pdf_ingestion_id, pdf_parser_id
from .office import extract_office
from .sheet_extraction import SHEET_FORMATS, extract_sheet
from .office_render import slide_count
from .source_media import PAGE_COUNT_METHOD, PPTX_COUNT_METHOD, measure_pictures, measure_pptx_pictures, page_count
from .source_observation_ingestion import REVISIONS, observation_payload
from .storage import Catalog, Document, Evidence
from .validation import check_original, check_pages


# Changes to canonical extraction require a new parser identity. Presentation hints
# are optional so existing citations and identical registrations can still be reused.
OFFICE_PARSERS = {"pptx": "native-pptx-v1", "docx": "native-docx-v3"}
# docx v2 keeps v1 locators and span text rules for existing content, hence the same citation IDs.
# v3 (2026-12-07) reads Word's non-breaking hyphen as "-" instead of dropping it; text without one is unchanged.
EVIDENCE_NAMESPACES = {"native-docx-v2": "native-docx-v1", "native-docx-v3": "native-docx-v1"}
# XLSX/CSV (2026-12-09): sheet spans with sheet-coordinate cells; facts from uniform ledgers and wide tables.
SHEET_PARSERS = {"xlsx": "native-xlsx-v1", "csv": "native-csv-v1"}
LOCATOR_KINDS = {"pdf": "page", "pptx": "slide", "docx": "section", "xlsx": "sheet", "csv": "sheet"}
PROGRESSIVE_PDF_MIN_PAGES = 64
PROGRESSIVE_PDF_BATCH = 24
PROGRESSIVE_PDF_PARSER = "pdfium-progressive-text-v1"


def batch_parser_id():
    return "pdf-batches-v2/" + pdf_ingestion_id()


def evidence_namespace(doc: Document) -> str:
    """Keep citation identities stable across compatible parser revisions and backup restores."""
    if doc.format == "pdf" and doc.extractor != PROGRESSIVE_PDF_PARSER:
        return pdf_parser_id()
    return EVIDENCE_NAMESPACES.get(doc.extractor, doc.extractor)


def evidence_id(document_id: str, namespace: str, locator: Locator, text: str) -> str:
    return stable_id("evidence", document_id, namespace, asdict(locator), sha256(text.encode()).hexdigest())


def _verified_evidence(doc: Document, spans: list[ExtractedSpan], *, visual_pages=False,
                       first=1, last=None, structured_batch=False) -> list[Evidence]:
    """Bind parsed structure and observations to a verified span of this exact document."""
    check_pages(spans, LOCATOR_KINDS[doc.format], first=first, last=last)
    legacy = doc.extractor == PROGRESSIVE_PDF_PARSER
    if structured_batch or legacy:
        # A text-only parser cannot supply its own native cells. Old citations
        # can acquire structure only through a fresh pass over the original.
        if not structured_batch and any(span.native is not None for span in spans):
            raise Failure("validation", "invalid_extracted_span")
        kept = (span for span in spans if span.text or visual_pages)
    else:
        kept = spans if visual_pages and doc.format == "pdf" else _kept_spans(spans, doc.format)
    namespace = evidence_namespace(doc)
    rows = []
    for span in kept:
        native = None
        if structured_batch or not legacy:
            raw = span.native or {}
            native = raw | observation_payload(raw, span.locator.kind)
        key = evidence_id(doc.document_id, namespace, span.locator, span.text)
        rows.append(Evidence(key, doc.document_id, doc.version, span.locator, span.text, native))
    return rows


def register_large_pdf(catalog, args, upload_key, limits, cancelled, *, continuation=False):
    """Use the existing registration worker; publish original before reading page text."""
    digest = args.expected_sha256
    document_id = stable_id("doc", args.collection, "pdf", digest)
    policy = DocumentPolicy.from_cli(args.allow, args.deny)
    if not policy.permits(as_identity(args.actor)):
        raise Failure("authorization", "not_found_or_denied")
    if (args.rights == "synthetic") != (args.collection == "synthetic"):
        raise Failure("ingestion", "rights_collection_mismatch")
    catalog.check_registration_access(document_id, args.actor)
    progress = catalog.pdf_progress(document_id)
    if progress is None and catalog.registration(args.actor, document_id):
        return None
    page_count = progress["page_count"] if progress else read_spans(
        args.source, "pdf-probe", limits, cancelled, expected_sha256=digest)
    if type(page_count) is not int or page_count < 1:
        raise Failure("validation", "invalid_source_mapping")
    if page_count < PROGRESSIVE_PDF_MIN_PAGES:
        return None
    legacy = progress is not None and catalog.catalog_entry(document_id)["extractor"] == PROGRESSIVE_PDF_PARSER
    doc = Document(document_id, digest, args.source.name, "pdf", args.rights, args.rights_note,
                   args.collection, PROGRESSIVE_PDF_PARSER if legacy else batch_parser_id())
    result = {"document_id": document_id, "version": digest, "format": "pdf", "created": progress is None,
              "work": asdict(Work())}
    if progress is None:
        catalog.publish(doc, args.source, [], policy, relation=args.relationship, label=content_label(args.label),
                        actor=args.actor, grade=args.access_grade, cancelled=cancelled,
                        pdf_pages=page_count, upload_key=upload_key)
        return result | {"indexing": catalog.pdf_progress(document_id)}
    else:
        catalog.existing(doc, policy, args.relationship)
        if not continuation:
            check_original(args.source, digest)
        catalog.set_pdf_progress(document_id, digest, "indexing")
    start = (progress["processed_pages"] if progress else 0) + 1
    try:
        if start <= page_count:
            first = start
            last = min(first + PROGRESSIVE_PDF_BATCH - 1, page_count)
            cache_key = (doc.document_id, doc.version, doc.extractor, limits.pdf_pages)
            batch_cache = catalog.pdf_batches.pop(cache_key, {})
            spans = read_spans(args.source, "pdf-legacy" if legacy else "pdf", limits, cancelled,
                               page_range=(first, last), expected_sha256=digest, batch_cache=batch_cache,
                               include_publication=not progress["searchable_pages"])
            evidence = _verified_evidence(doc, spans, first=first, last=last, structured_batch=True,
                                          visual_pages=getattr(args, "visual_pages", False))
            catalog.append_pdf_batch(doc, first, last, evidence, limits.workspace_spans, cancelled)
            if batch_cache and last < page_count and len(catalog.pdf_batches) < limits.jobs:
                catalog.pdf_batches[cache_key] = batch_cache
            try:
                term_index.warm(catalog, [adjudication.visible_evidence(row) for row in evidence if row.text])
            except sqlite3.Error:
                # The search path can count these already published rows on demand.
                pass
    except Exception as error:
        code = error.code if isinstance(error, Failure) else "registration_failed"
        state = "cancelled" if code == "registration_cancelled" else "failed"
        catalog.set_pdf_progress(document_id, digest, state, code)
        raise
    return result | {"indexing": catalog.pdf_progress(document_id)}


def parser_identity(fmt: str) -> str | None:
    """The extractor identity a format's documents are registered under now."""
    return pdf_ingestion_id() if fmt == "pdf" else OFFICE_PARSERS.get(fmt) or SHEET_PARSERS.get(fmt)


def register(catalog: Catalog, args, events) -> dict:
    return _register(catalog,args,events,None)


def register_bytes(catalog: Catalog, args, events, original: bytes | Path) -> dict:
    """Publish the supplied bytes using metadata chosen by the caller's trusted policy."""
    return _register(catalog,args,events,original)


def _register(catalog, args, events, original):
    work = Work()
    started = perf_counter()
    try:
        result = _registration(catalog,args,events,original,work)
    except Exception as error:
        work.failed = 1
        error.work = asdict(work)
        events.emit("registration_work","failed",perf_counter()-started,error.work)
        raise
    result["work"] = asdict(work)
    events.emit("registration_work","ok",perf_counter()-started,result["work"])
    # The new pages' word counts, kept for the word search (never fails a registration).
    if result.get("document_id"):
        term_index.warm_documents(catalog, [result["document_id"]])
    return result


def _registration(catalog, args, events, original, work):
    with events.stage("ingestion") as meta:
        fmt = args.source.suffix.lower().removeprefix(".")
        if fmt not in LOCATOR_KINDS:
            raise Failure("ingestion", "unsupported_format")
        if (args.rights == "synthetic") != (args.collection == "synthetic"):
            raise Failure("ingestion", "rights_collection_mismatch")
        if original is None:
            try:
                original = args.source.read_bytes()
            except OSError as error:
                raise Failure("ingestion", "source_read_failed") from error
        if isinstance(original, Path):
            with original.open("rb") as file:
                digest = file_digest(file, "sha256").hexdigest()
        else:
            digest = sha256(original).hexdigest()
        if args.expected_sha256 and args.expected_sha256.lower() != digest:
            raise Failure("ingestion", "source_digest_mismatch")
        extractor = parser_identity(fmt)
        doc = Document(stable_id("doc", args.collection, fmt, digest), digest,
                       args.source.name, fmt, args.rights, args.rights_note, args.collection, extractor)
        meta.update(document_id=doc.document_id, version=digest, format=doc.format)
    relation = getattr(args,"relationship",None)
    label = content_label(getattr(args,"label",None))
    actor = getattr(args,"actor",None)
    with events.stage("authorization"):
        policy = DocumentPolicy.from_cli(args.allow, args.deny)
        if actor is not None and not policy.permits(as_identity(actor)):
            raise Failure("authorization","not_found_or_denied")
        catalog.check_registration_access(doc.document_id,actor)
    with events.stage("storage_lookup") as meta:
        reused = bool(catalog.existing(doc, policy, relation))
        refresh = reused and not catalog.observations_current(doc.document_id, REVISIONS[fmt])
        work.reused = int(reused)
        meta.update(document_id=doc.document_id, reused=reused, observation_refresh=refresh)
    # Access grade rank chosen by the caller (approved list or upload). Registering the same original again with
    # another grade changes the stored grade (design §4.1); a caller that names no grade (the CLI) leaves it as stored.
    grade = getattr(args, "access_grade", None)
    if grade is None and relation is not None and relation.target_document_id is not None:
        # 2026-12-10: a new revision or representation registered without a grade takes its target's grade (a linked
        # report keeps one grade), instead of 1등급 and a grade_conflict. An unknown target stays None (not found later).
        grade = catalog.document_grade(relation.target_document_id)
    cancelled = getattr(args, "cancelled", None)
    if reused and not refresh and grade is not None and catalog.document_grade(doc.document_id) != grade:
        with events.stage("publication") as meta:
            catalog.publish(doc, original, [], policy, relation=relation, label=label, actor=actor, grade=grade,
                            cancelled=cancelled)
            meta.update(document_id=doc.document_id, reused=True, grade=grade)
    if not reused or refresh:
        if cancelled and cancelled():
            raise Failure("ingestion", "registration_cancelled")
        keep_blank = (catalog.retains_blank_pages(doc.document_id) if refresh
                      else getattr(args, "visual_pages", False))
        evidence = _evidence(doc, original, events, work, parser=getattr(args, "parser", None),
                             visual_pages=keep_blank, limits=getattr(args, "parser_limits", None),
                             cancelled=cancelled)
        work.new = int(not reused)
        with events.stage("publication") as meta:
            if refresh:
                catalog.refresh_observations(doc, evidence, policy, relation, actor, grade=grade, cancelled=cancelled)
            else:
                limits = {"cancelled": cancelled, "workspace_spans": getattr(args, "workspace_spans", None)}
                reused = not catalog.publish(doc, original, evidence, policy,relation=relation,label=label,actor=actor,
                                             grade=grade or 0, **limits)
                work.published = int(not reused)
            work.reused = int(reused)
            meta.update(document_id=doc.document_id, version=doc.version, reused=reused)
    if not isinstance(original, Path) and fmt == "pdf" and not catalog.measures(doc.version, PAGE_COUNT_METHOD):
        measure_pictures(catalog, doc.version, original, events)
    elif not isinstance(original, Path) and fmt == "pptx" and not catalog.measures(doc.version, PPTX_COUNT_METHOD):
        measure_pptx_pictures(catalog, doc.version, original, events)
    result = asdict(doc)
    result.pop("filename")  # Registration remains usable without reflecting private input filenames.
    return dict(result, sha256=digest, created=not reused, extraction_status="ready")


def _evidence(doc, original, events, work, *, parser=None, visual_pages=False, limits=None, cancelled=None):
    fmt = doc.format
    with events.stage("extraction") as meta:
        work.extraction_attempts += 1
        if limits is not None:
            spans = read_spans(original, fmt, limits, cancelled, expected_sha256=doc.version)
        elif parser is not None:
            spans = parser(original, fmt)
        elif fmt == "pdf":
            spans = extract_pdf(original)
        elif fmt in SHEET_FORMATS:
            spans = extract_sheet(original, fmt)
        else:
            spans = extract_office(original, fmt)
        meta.update(document_id=doc.document_id, extractor=doc.extractor)
        if isinstance(spans, (list, tuple)):
            meta.update(pages=len(spans), empty_pages=sum(not getattr(span, "text", None) for span in spans))
    with events.stage("validation") as meta:
        # Check the physical extent before intentionally dropping any blank pages.
        last = None
        if limits is not None:
            # Isolated workers already checked the physical extent against the exact input bytes.
            last = len(spans)
        elif fmt == "pdf":
            last = page_count(original)
        elif fmt == "pptx":
            last = slide_count(original.read_bytes() if isinstance(original, Path) else original)
        if fmt in ("pdf", "pptx") and not last:
            raise Failure("validation", "invalid_source_mapping")
        evidence = _verified_evidence(doc, spans, visual_pages=visual_pages, last=last)
        meta.update(document_id=doc.document_id, evidence_count=len(evidence),
                    picture_only=not any(row.text for row in evidence))
    return evidence


def _kept_spans(spans, fmt):
    """Pages with text; a PDF with no text on any page keeps all its pages, empty (2026-12-07, picture-only PDF).

    Empty pages are never searched, ranked, embedded or quoted: `Catalog.candidates` leaves them out unless asked,
    and only `scoped_reading` asks, for a model that takes page images, under the same access rules.
    """
    kept = [span for span in spans if span.text]
    if kept:
        return kept
    if fmt != "pdf":
        raise Failure("extraction", "no_text_layer")
    return list(spans)


def refresh_stale_observations(catalog: Catalog, events) -> dict:
    """Re-read stored originals whose readings predate the current adapters (DEC-1).

    Runs after an upgrade or restore without user registration. A document that
    cannot be refreshed keeps its readings withdrawn and is listed as failed.
    """
    report = {"status": "ready", "revisions": dict(REVISIONS), "checked": 0, "refreshed": [], "failed": []}
    with events.stage("observation_refresh") as meta:
        for doc in catalog.stale_documents(REVISIONS):
            report["checked"] += 1
            expected = parser_identity(doc.format)
            reason = None
            progress = catalog.pdf_progress(doc.document_id) if doc.format == "pdf" else None
            if progress and doc.extractor in (PROGRESSIVE_PDF_PARSER, batch_parser_id()):
                expected = doc.extractor
            if doc.extractor != expected:
                reason = "extractor_changed"
            else:
                try:
                    original = catalog.original(doc.document_id, doc.version)
                    if original is None or sha256(original).hexdigest() != doc.version:
                        raise Failure("storage", "original_digest_mismatch")
                    keep_blank = catalog.retains_blank_pages(doc.document_id)
                    if progress:
                        last = progress["processed_pages"]
                        if page_count(original) != progress["page_count"]:
                            raise Failure("validation", "invalid_source_mapping")
                        spans = extract_pdf(original, page_range=(1, last), max_text_bytes=8 * 1024**2)
                        if doc.extractor == PROGRESSIVE_PDF_PARSER:
                            spans = preserve_pdfium_text(original, spans)
                        rows = _verified_evidence(doc, spans, last=last, visual_pages=keep_blank,
                                                  structured_batch=True)
                    else:
                        rows = _evidence(doc, original, events, Work(), visual_pages=keep_blank)
                    catalog.maintain_observations(doc, rows)
                except Failure as error:
                    reason = error.code
                except Exception as error:  # extraction of a stored original must not stop the batch
                    reason = f"extraction_failed:{type(error).__name__}"
            if reason is None:
                report["refreshed"].append(doc.document_id)
            else:
                report["failed"].append({"document_id": doc.document_id, "format": doc.format, "reason": reason})
        meta.update(checked=report["checked"], refreshed=len(report["refreshed"]), failed=len(report["failed"]))
    return report
