"""Bounded page rendering and per-workspace visual previews for the reader."""

from __future__ import annotations

from base64 import b64encode
from collections import OrderedDict
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import math
from pathlib import Path
import re
import secrets
from threading import Lock
from time import monotonic

from .pdf_tables import PDF_RENDER_LOCK
from .public_excerpt import evidence_excerpt
from .visual_index import LABELS as VISUAL_LABELS, Region


MAX_REGIONS = 2
MAX_LONG_EDGE = 1600
MAX_FULL_PAGE_SIDE = 4096
MAX_TOTAL_IMAGE_BYTES = 4 * 1024 * 1024
MAX_EXCERPT_CHARS = 2000
MIN_BOX_SPAN = 0.01
PREVIEW_TTL_SECONDS = 300.0
MAX_PREVIEWS_PER_APP = 24
MAX_MANUAL_REGIONS = 64

COORDINATE_SPACE = "display_normalized_xyxy_top_left_after_rotation"
PREVIEW_ID_RE = re.compile(r"vr_[0-9a-f]{32}")
MANUAL_TOKEN_RE = re.compile(r"m[0-9a-f]{24}")

_RECIPIENTS = {
    "luna": "OpenAI",
    "openai": "OpenAI",
    "azure": "Microsoft Azure OpenAI",
    "anthropic": "Anthropic(Claude)",
    "gemini": "Google(Gemini)",
}

def recipient_label(provider: str | None) -> str | None:
    if not provider:
        return None
    return _RECIPIENTS.get(provider, provider)


def renderer_available() -> bool:
    """Return True when pypdfium2 and Pillow are importable in this process."""
    try:
        import pypdfium2  # noqa: F401
        from PIL import Image  # noqa: F401
        return True
    except ImportError:
        return False


def validate_bbox(raw) -> tuple[float, float, float, float]:
    """Validate finite, ordered normalized coordinates in display space after rotation."""
    if not isinstance(raw, (list, tuple)) or len(raw) != 4:
        raise ValueError("Invalid visual crop coordinates")
    values = []
    for coord in raw:
        if isinstance(coord, bool) or not isinstance(coord, (int, float)) or not math.isfinite(coord):
            raise ValueError("Invalid visual crop coordinates")
        values.append(float(coord))
    x0, y0, x1, y1 = values
    if not (0.0 <= x0 < x1 <= 1.0 and 0.0 <= y0 < y1 <= 1.0):
        raise ValueError("Visual crop coordinates out of bounds")
    if (x1 - x0) < MIN_BOX_SPAN or (y1 - y0) < MIN_BOX_SPAN:
        raise ValueError("Visual crop area is too small")
    return (round(x0, 6), round(y0, 6), round(x1, 6), round(y1, 6))


@dataclass(frozen=True)
class RenderedCrop:
    png_bytes: bytes
    sha256: str
    width: int
    height: int
    page_width: float
    page_height: float
    rotation: int


def render_pdf_page(
    original: bytes | Path,
    page_number: int,
    *,
    max_long_edge: int = MAX_LONG_EDGE,
    max_bytes: int = MAX_TOTAL_IMAGE_BYTES,
) -> RenderedCrop:
    """Render one complete authorized PDF page cleanly as a PNG.

    Uses PDF_RENDER_LOCK and pypdfium2, preserves PDF page rotation and crop box,
    never draws a red viewer overlay, caps long edge and PNG byte size, and returns
    deterministic bytes with SHA-256 digest.
    """
    return render_pdf_crop(
        original,
        page_number,
        (0.0, 0.0, 1.0, 1.0),
        max_long_edge=max_long_edge,
        max_bytes=max_bytes,
    )


def render_pdf_crop(
    original: bytes | Path,
    page_number: int,
    bbox: tuple[float, float, float, float],
    *,
    max_long_edge: int = MAX_LONG_EDGE,
    max_bytes: int = MAX_TOTAL_IMAGE_BYTES,
) -> RenderedCrop:
    """Render a clean cropped (or full-page) PNG of one authorized PDF page.

    Uses PDF_RENDER_LOCK and pypdfium2. Accounts for PDF page rotation and crop box,
    never draws any red viewer overlay, caps the long edge and total PNG byte size,
    and returns deterministic bytes with SHA-256 digest.
    """
    import pypdfium2
    from PIL import Image

    x0, y0, x1, y1 = validate_bbox(bbox)
    full_page = (x0 == 0.0 and y0 == 0.0 and x1 == 1.0 and y1 == 1.0)
    if type(page_number) is not int or page_number < 1:
        raise ValueError("Invalid PDF page number")
    with PDF_RENDER_LOCK, pypdfium2.PdfDocument(original) as pdf:
        if page_number > len(pdf):
            raise ValueError("PDF page out of range")
        page = pdf[page_number - 1]
        try:
            disp_w, disp_h = page.get_size()
            rotation = int(page.get_rotation())
            if disp_w <= 0 or disp_h <= 0:
                raise ValueError("Invalid PDF page dimensions")
            if full_page:
                scale = max(0.5, min(3.0, max_long_edge / max(disp_w, disp_h)))
            else:
                crop_pts_w = max((x1 - x0) * disp_w, 1.0)
                crop_pts_h = max((y1 - y0) * disp_h, 1.0)
                scale_for_crop = max_long_edge / max(crop_pts_w, crop_pts_h)
                scale_for_page = MAX_FULL_PAGE_SIDE / max(disp_w, disp_h)
                scale = max(0.5, min(3.0, scale_for_crop, scale_for_page))
            bitmap = page.render(scale=scale)
            try:
                rendered = bitmap.to_pil().convert("RGB")
                if full_page:
                    cropped = rendered.copy()
                else:
                    left = max(0, min(rendered.width - 1, math.floor(x0 * rendered.width)))
                    top = max(0, min(rendered.height - 1, math.floor(y0 * rendered.height)))
                    right = max(left + 1, min(rendered.width, math.ceil(x1 * rendered.width)))
                    bottom = max(top + 1, min(rendered.height, math.ceil(y1 * rendered.height)))
                    cropped = rendered.crop((left, top, right, bottom)).copy()
            finally:
                bitmap.close()
        finally:
            page.close()

    if max(cropped.width, cropped.height) > max_long_edge:
        ratio = max_long_edge / max(cropped.width, cropped.height)
        cropped = cropped.resize(
            (max(1, round(cropped.width * ratio)), max(1, round(cropped.height * ratio))),
            Image.Resampling.LANCZOS,
        )

    png_bytes = _encode_png(cropped)
    while len(png_bytes) > max_bytes and max(cropped.width, cropped.height) > 360:
        cropped = cropped.resize(
            (max(1, round(cropped.width * 0.8)), max(1, round(cropped.height * 0.8))),
            Image.Resampling.LANCZOS,
        )
        png_bytes = _encode_png(cropped)
    if len(png_bytes) > max_bytes:
        raise ValueError("visual_payload_too_large")
    return RenderedCrop(
        png_bytes=png_bytes,
        sha256=sha256(png_bytes).hexdigest(),
        width=cropped.width,
        height=cropped.height,
        page_width=float(disp_w),
        page_height=float(disp_h),
        rotation=rotation,
    )


def _encode_png(image) -> bytes:
    buf = BytesIO()
    image.save(buf, format="PNG", optimize=True, compress_level=6)
    return buf.getvalue()


class ManualRegionStore:
    """App/guest-scoped mapping from opaque `m<24hex>` tokens to validated manual boxes.

    Never shared across guest workspaces; cleared on grade change, withdrawal, removal,
    reset, and restore.
    """

    def __init__(self, limit: int = MAX_MANUAL_REGIONS):
        self._limit = limit
        self._lock = Lock()
        self._items: OrderedDict[tuple[str, int, str], Region] = OrderedDict()

    def register(self, version: str, page: int, bbox: tuple[float, float, float, float]) -> str:
        clean = validate_bbox(bbox)
        region = Region(
            group="visual",
            subtype="manual",
            bbox=clean,
            confidence=None,
            verified_boundary=True,
            context=(),
            full_page_highlight=True,
            display_bbox=clean,
        )
        token = "m" + secrets.token_hex(12)
        key = (version, page, token)
        with self._lock:
            self._items[key] = region
            self._items.move_to_end(key)
            while len(self._items) > self._limit:
                self._items.popitem(last=False)
        return token

    def lookup(self, version: str, page: int, token: str) -> Region | None:
        if not MANUAL_TOKEN_RE.fullmatch(token):
            return None
        key = (version, page, token)
        with self._lock:
            region = self._items.get(key)
            if region is not None:
                self._items.move_to_end(key)
            return region

    def forget_version(self, version: str) -> None:
        with self._lock:
            for key in [k for k in self._items if k[0] == version]:
                del self._items[key]

    def clear(self) -> None:
        with self._lock:
            self._items.clear()


@dataclass(frozen=True)
class BoundRegion:
    alias: str
    source_id: str
    document_id: str
    version: str
    evidence_id: str
    physical_page: int
    printed_label: str | None
    doc_label: str
    region_kind: str
    region_token: str | None
    region_group: str
    bbox: tuple[float, float, float, float]
    png_bytes: bytes
    sha256: str
    width: int
    height: int
    rotation: int
    citation_url: str
    page_citation_url: str
    excerpt: str
    send_scope: str = "page"
    locator_kind: str = "page"
    display_only: bool = False

    @property
    def locator(self):
        location = {"kind": self.locator_kind, "number": self.physical_page, "printed_label": self.printed_label}
        if self.display_only:
            location["display_only"] = True
        return location


@dataclass
class VisualPreview:
    preview_id: str
    owner_session_id: int
    workspace_generation: str
    principal: str
    grade_epoch: int
    provider: str | None
    model: str | None
    can_send: bool
    question: str
    source_ids: tuple[str, ...]
    document_versions: dict[str, str]
    regions: tuple[BoundRegion, ...]
    excerpts: tuple[dict, ...]
    excerpt_chars: int
    total_image_bytes: int
    created_at: float
    expires_at: float
    consumed: bool = False
    in_flight: bool = False
    external: bool = True

    @property
    def capture_summary(self):
        return bool(self.regions and self.regions[0].send_scope == "capture")


class VisualPreviewStore:
    """Short-lived, one-use preview bindings scoped to one session and workspace generation."""

    def __init__(self, *, ttl: float = PREVIEW_TTL_SECONDS, limit: int = MAX_PREVIEWS_PER_APP):
        self._ttl = ttl
        self._limit = limit
        self._lock = Lock()
        self._records: OrderedDict[str, VisualPreview] = OrderedDict()

    def create(self, preview: VisualPreview) -> VisualPreview:
        now = monotonic()
        with self._lock:
            self._prune_locked(now)
            self._records[preview.preview_id] = preview
            self._records.move_to_end(preview.preview_id)
            while len(self._records) > self._limit:
                self._records.popitem(last=False)
        return preview

    def _prune_locked(self, now: float) -> None:
        expired = [pid for pid, rec in self._records.items() if now > rec.expires_at and not rec.in_flight]
        for pid in expired:
            del self._records[pid]

    def claim(
        self,
        preview_id: str,
        *,
        owner_session_id: int,
        workspace_generation: str,
        principal: str,
        grade_epoch: int,
        provider: str,
        model: str,
        question: str,
        source_ids: tuple[str, ...],
        current_versions: dict[str, str],
        external: bool = True,
        now: float | None = None,
    ) -> tuple[str, VisualPreview | None]:
        """Atomically validate and claim a one-use preview binding.

        Returns `(code, preview)` where `code == "ok"` on success.
        """
        if not isinstance(preview_id, str) or not PREVIEW_ID_RE.fullmatch(preview_id):
            return "invalid", None
        check_now = monotonic() if now is None else now
        with self._lock:
            rec = self._records.get(preview_id)
            if rec is None:
                return "not_found", None
            if (rec.owner_session_id != owner_session_id
                    or rec.workspace_generation != workspace_generation
                    or rec.principal != principal):
                return "denied", None
            if rec.consumed or rec.in_flight:
                return "visual_preview_replayed", None
            if check_now > rec.expires_at:
                del self._records[preview_id]
                return "visual_preview_expired", None
            if not rec.can_send or rec.provider != provider or rec.model != model or rec.external != external:
                return "visual_preview_mismatch", None
            if rec.grade_epoch != grade_epoch:
                del self._records[preview_id]
                return "visual_preview_stale", None
            if rec.question != question or rec.source_ids != source_ids:
                return "visual_preview_mismatch", None
            for doc_id, bound_version in rec.document_versions.items():
                if current_versions.get(doc_id) != bound_version:
                    del self._records[preview_id]
                    return "visual_preview_stale", None
            for region in rec.regions:
                if sha256(region.png_bytes).hexdigest() != region.sha256:
                    del self._records[preview_id]
                    return "visual_preview_corrupt", None
            rec.consumed = True
            rec.in_flight = True
            return "ok", rec

    def discard(self, preview_id: str, *, owner_session_id: int, workspace_generation: str, principal: str) -> None:
        """Cancel only a pending preview belonging to this session. Preserve replay checks."""
        with self._lock:
            rec = self._records.get(preview_id)
            if (rec and rec.owner_session_id == owner_session_id and rec.workspace_generation == workspace_generation
                    and rec.principal == principal and not rec.in_flight and not rec.consumed):
                del self._records[preview_id]

    def finish(self, preview_id: str) -> None:
        """Drop all PNG bytes immediately once dispatch completes while keeping a consumed tombstone."""
        with self._lock:
            rec = self._records.get(preview_id)
            if rec is not None:
                rec.in_flight = False
                rec.consumed = True
                rec.regions = ()
                rec.excerpts = ()
                rec.total_image_bytes = 0

    def invalidate_all(self) -> None:
        with self._lock:
            self._records.clear()

    def invalidate_documents(self, document_ids) -> None:
        gone = set(document_ids)
        if not gone:
            return
        with self._lock:
            for pid in [
                key for key, rec in self._records.items()
                if not gone.isdisjoint(rec.document_versions.keys())
            ]:
                del self._records[pid]

    def count(self) -> int:
        with self._lock:
            return len(self._records)


def preview_response(preview: VisualPreview, *, recipient: str | None) -> dict:
    """Build the client-facing preview payload with exact cropped PNG data URLs."""
    regions_out = []
    for region in preview.regions:
        data_url = "data:image/png;base64," + b64encode(region.png_bytes).decode("ascii")
        regions_out.append({
            "alias": region.alias,
            "source_id": region.source_id,
            "document_id": region.document_id,
            "version": region.version,
            "evidence_id": region.evidence_id,
            "label": region.doc_label,
            "region_label": VISUAL_LABELS.get(region.region_group, "시각 자료"),
            "locator": region.locator,
            "region_kind": region.region_kind,
            "send_scope": region.send_scope,
            "region_token": region.region_token,
            "bbox": list(region.bbox),
            "coordinate_space": COORDINATE_SPACE,
            "width": region.width,
            "height": region.height,
            "rotation": region.rotation,
            "image_bytes": len(region.png_bytes),
            "sha256": region.sha256,
            "preview_data_url": data_url,
            "citation_url": region.citation_url,
            "page_citation_url": region.page_citation_url,
        })
    return {
        "status": "ready",
        "preview_id": preview.preview_id,
        "expires_in": max(0, int(round(preview.expires_at - preview.created_at))),
        "can_send": preview.can_send,
        "external": preview.external,
        "recipient": recipient if preview.can_send else None,
        "provider": preview.provider if preview.can_send else None,
        "model": preview.model if preview.can_send else None,
        "question": preview.question,
        "documents": list(preview.source_ids),
        "excerpts": list(preview.excerpts),
        "excerpt_chars": preview.excerpt_chars,
        "total_image_bytes": preview.total_image_bytes,
        "includes_history": False,
        "regions": regions_out,
    }


def collect_region_excerpt(row, region: Region | None, max_chars: int) -> str:
    """Build a bounded supporting native text excerpt for one authorized PDF page/region."""
    if max_chars <= 0:
        return ""
    pieces = []
    seen = set()
    if region is not None:
        for part in getattr(region, "context", ()) or ():
            if getattr(part, "source", None) != "native":
                continue
            text = " ".join(str(part.text).split()).strip()
            if text and text not in seen:
                seen.add(text)
                pieces.append(text)
    if not pieces and row is not None:
        text, _ = evidence_excerpt(row)
        cleaned = " ".join(str(text).split()).strip()
        if cleaned:
            pieces.append(cleaned)
    joined = "\n".join(pieces).strip()
    if len(joined) > max_chars:
        joined = joined[: max(0, max_chars - 1)].rstrip() + "…"
    return joined
