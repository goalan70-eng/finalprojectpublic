"""Thin command-line entry points for access-scoped search and original export."""

from pathlib import Path

from .authorization import GRADES, AccessScope, Identity, grade_rank, principal_id
from .contracts import Failure
from .generation import LocalGenerator
from .storage import Catalog
from .validation import check_original


def _cli_identity(args) -> Identity:
    """The CLI reader: its principal at `args.grade` (default "1"); grades are never widened silently."""
    if isinstance(args.principal, Identity):
        return args.principal
    return Identity(principal_id(args.principal), grade=grade_rank(getattr(args, "grade", None) or GRADES[0]))


def search(catalog: Catalog, args, events, generator: LocalGenerator | None = None,
           *, document_ids: set[str] | None = None, labels: dict[str, str] | None = None,
           scope: AccessScope | None = None) -> dict:
    from .chat_harness import scoped_search

    if scope is None:
        ids = None if document_ids is None else frozenset(document_ids)
        scope = AccessScope(_cli_identity(args), args.collection, ids)
    result, _ = scoped_search(catalog, args, events, scope, labels or {}, document_ids=document_ids)
    return result


def export_original(target: Path, original: bytes) -> None:
    created = False
    try:
        with target.open("xb") as output:
            created = True
            output.write(original)
    except FileExistsError as error:
        raise Failure("source_resolution", "output_exists") from error
    except OSError as error:
        if created:
            target.unlink(missing_ok=True)
        raise Failure("source_resolution", "output_write_failed") from error


def resolve(catalog: Catalog, args, events) -> dict:
    with events.stage("authorization"):
        source = catalog.authorized_source(_cli_identity(args), args.evidence_id)
        if source is None:
            raise Failure("authorization", "not_found_or_denied")
    with events.stage("validation"):
        check_original(source["original"], source["version"])
        if source["format"] != "pdf" or source["kind"] != "page" or source["number"] < 1:
            raise Failure("validation", "invalid_pdf_page_mapping")
    with events.stage("source_resolution") as meta:
        if args.output.suffix.lower() != ".pdf":
            raise Failure("source_resolution", "invalid_output_format")
        export_original(args.output, source["original"])
        locator = {"kind": source["kind"], "number": source["number"], "printed_label": source["printed_label"]}
        meta.update(evidence_id=args.evidence_id, document_id=source["document_id"], locator=locator)
    return {"status": "resolved", "document_id": source["document_id"], "evidence_id": args.evidence_id,
            "version": source["version"], "sha256": source["version"], "locator": locator,
            "uri": f"{args.output.absolute().as_uri()}#page={source['number']}"}
