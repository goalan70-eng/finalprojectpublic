"""Check the evidence contract before publication or use."""

from hashlib import file_digest, sha256
from pathlib import Path

from .contracts import ExtractedSpan, Failure, Locator
from .storage import Evidence


def check_pages(spans: list[ExtractedSpan], kind="page", *, first=1, last=None) -> None:
    """Validate a full extraction or an exact progressive batch before dropping blank spans."""
    if (not isinstance(spans, (list, tuple)) or not spans or type(first) is not int or first < 1
            or (last is not None and (type(last) is not int or last != first + len(spans) - 1))):
        raise Failure("validation", "invalid_source_mapping")
    for number, span in enumerate(spans, first):
        if (not isinstance(span, ExtractedSpan) or not isinstance(span.locator, Locator)
                or span.locator.kind != kind or type(span.locator.number) is not int
                or span.locator.number != number
                or (span.locator.printed_label is not None and not isinstance(span.locator.printed_label, str))):
            raise Failure("validation", "invalid_source_mapping")
        if not isinstance(span.text, str) or (span.native is not None and not isinstance(span.native, dict)):
            raise Failure("validation", "invalid_extracted_span")


def check_results(results: list[Evidence], candidates: list[Evidence]) -> None:
    allowed = {row.evidence_id: row for row in candidates}
    if any(allowed.get(row.evidence_id) != row or row.locator.number < 1 or not row.text.strip()
           for row in results):
        raise Failure("validation", "invalid_ranked_evidence")


def check_original(data: bytes | Path, version: str) -> None:
    if isinstance(data, Path):
        with data.open("rb") as file:
            digest = file_digest(file, "sha256").hexdigest()
    else:
        digest = sha256(data).hexdigest()
    if digest != version:
        raise Failure("validation", "original_digest_mismatch")
