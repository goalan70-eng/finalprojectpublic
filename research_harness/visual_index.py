"""Version-bound, opt-in visual index from precomputed, operator-approved geometry."""
from dataclasses import dataclass, field
import json
import re
from types import MappingProxyType

from . import embedding_search

LABELS = MappingProxyType({
    "table": "표", "chart": "차트·그래프", "diagram": "다이어그램",
    "equation": "수식", "map": "지도", "image": "사진·이미지", "visual": "시각 자료",
})
DIGEST = re.compile(r"[0-9a-f]{64}")
SUBTYPE = re.compile(r"[a-z][a-z0-9-]{0,39}")


def unit(value):
    return type(value) in (int, float) and 0 <= value <= 1


def normalized(box):
    if not isinstance(box, (list, tuple)) or len(box) != 4 or not all(unit(x) for x in box):
        raise ValueError("Invalid visual region")
    if not (box[0] < box[2] and box[1] < box[3]):
        raise ValueError("Invalid visual region bounds")
    return tuple(box)


@dataclass(frozen=True)
class Context:
    kind: str
    text: str
    page: int
    bbox: tuple[float, ...]
    source: str
    spans: tuple[tuple[tuple[float, ...], str], ...] = ()

    @classmethod
    def from_json(cls, row, page):
        kind, text, source = row["kind"], row["text"], row["source"]
        if (kind not in ("caption", "heading", "body", "ocr") or source not in ("native", "ocr") or
                not isinstance(text, str) or not text.strip() or len(text) > 600 or
                type(row["page"]) is not int or row["page"] != page):
            raise ValueError("Invalid visual context provenance")
        bbox = normalized(row["bbox"])
        spans = row.get("spans", [])
        if not isinstance(spans, list) or len(spans) > 8:
            raise ValueError("Invalid visual context spans")
        locations = []
        for part in spans:
            part_bbox, part_source = normalized(part["bbox"]), part["source"]
            if (part_source not in ("native", "ocr") or part_bbox[0] < bbox[0] or part_bbox[1] < bbox[1]
                    or part_bbox[2] > bbox[2] or part_bbox[3] > bbox[3]):
                raise ValueError("Invalid context span location")
            locations.append((part_bbox, part_source))
        return cls(kind, text, page, bbox, source, tuple(locations))

    def provenance(self):
        return {"kind": self.kind, "text": self.text, "page": self.page, "bbox": self.bbox,
                "source": self.source,
                "spans": [{"bbox": bbox, "source": source} for bbox, source in self.spans]}


@dataclass(frozen=True)
class Region:
    group: str
    subtype: str | None
    bbox: tuple[float, ...]
    confidence: float | None
    verified_boundary: bool = True
    context: tuple[Context, ...] = ()
    full_page_highlight: bool = False
    display_bbox: tuple[float, ...] | None = None
    association_review: bool = False
    type_confidence: float | None = None
    caption_detail: Context | None = None

    @property
    def contextual_highlight(self):
        return self.verified_boundary and not self.association_review

    @classmethod
    def from_json(cls, source, page=1, contextual=False):
        group, bbox = source.get("group") or "visual", normalized(source["bbox"])
        # Older sidecars use a separate graph type. Keep their original region order and citations.
        if group == "graph":
            group = "chart"
        subtype, confidence = source.get("subtype"), source.get("confidence")
        if (
            group not in LABELS
            or subtype is not None and (not isinstance(subtype, str) or not SUBTYPE.fullmatch(subtype))
            or confidence is not None and not unit(confidence)
        ):
            raise ValueError("Invalid visual region")
        if not contextual:
            return cls(group, subtype, bbox, confidence)
        boundary, context = source["verified_boundary"], source["context"]
        if type(boundary) is not bool or not isinstance(context, list) or len(context) > 20:
            raise ValueError("Invalid visual context region")
        review = source.get("association_review", False)
        if type(review) is not bool:
            raise ValueError("Invalid visual context review state")
        type_confidence = source.get("type_confidence")
        if type_confidence is not None and not unit(type_confidence):
            raise ValueError("Invalid visual type confidence")
        approved = normalized(source.get("display_bbox",bbox)) if boundary else None
        return cls(group, subtype, bbox, confidence, boundary,
                   tuple(Context.from_json(c, page) for c in context), True, approved, review, type_confidence)


@dataclass(frozen=True)
class VisualPage:
    review: bool
    regions: tuple[Region, ...]
    # A display-only sidecar. Regions and their embedding inputs stay unchanged.
    reference_notes: tuple[tuple[Context, ...], ...] = field(default=(), compare=False, repr=False)


class VisualIndex:
    def __init__(self, path):
        if path.stat().st_size > 16 * 1024 * 1024:
            raise ValueError("Visual index sidecar exceeds 16 MiB")
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        self.contextual = data["schema"] == "akasha-visual-context-v2"
        if (not self.contextual and data["schema"] != "akasha-visual-index-v1") or not isinstance(data["model"], str) or not data["model"]:
            raise ValueError("Invalid visual index version or model")
        self.model = data["model"]
        self.strategy = data.get("strategy", "C")
        self.policy = data.get("policy", "")
        self.semantic = data.get("semantic", False)
        self.semantic_floor = data.get("semantic_floor", .52)
        self.lexical_floor = data.get("lexical_floor", .30)
        self.provenance_scoring = data.get("provenance_scoring", False)
        self.relevance_threshold = data.get("relevance_threshold")
        self.relevance_relative = data.get("relevance_relative", .14)
        self.confirmation = None
        self.fusion = None
        if self.contextual and (self.strategy not in ("A", "B", "C", "D", "fallback") or not self.policy
                                or type(self.semantic) is not bool or not unit(self.semantic_floor)
                                or not isinstance(self.lexical_floor, (int, float))
                                or not 0 <= self.lexical_floor <= 12
                                or type(self.provenance_scoring) is not bool
                                or (self.provenance_scoring and self.strategy != "D")
                                or (self.relevance_threshold is not None and
                                    (not self.provenance_scoring or not unit(self.relevance_threshold)))
                                or not unit(self.relevance_relative)):
            raise ValueError("Invalid visual retrieval strategy")
        if "confirmation" in data:
            from .visual_relevance import VisualConfirmation
            if not self.contextual or not self.semantic or self.provenance_scoring or self.strategy != "D":
                raise ValueError("Visual confirmation requires the contextual hybrid baseline")
            self.confirmation = VisualConfirmation.from_json(data["confirmation"])
        docs = {}
        for row in data["pages"]:
            version, page = row["version"], row["page"]
            review, regions = row["review"], row["regions"]
            if (
                not isinstance(version, str) or not DIGEST.fullmatch(version)
                or type(page) is not int or page < 1 or type(review) is not bool
                or not isinstance(regions, list) or len(regions) > 64
            ):
                raise ValueError("Invalid visual page binding")
            pages = docs.setdefault(version, {})
            if page in pages:
                raise ValueError("Duplicate visual page binding")
            pages[page] = VisualPage(review, tuple(Region.from_json(entry,page,self.contextual) for entry in regions))
        self.docs = MappingProxyType({
            version: MappingProxyType(dict(sorted(pages.items()))) for version, pages in docs.items()
        })

    def pages(self, version):
        return self.docs.get(version, {})

    def region(self, version, page, position):
        item = self.pages(version).get(page)
        return item.regions[position] if item is not None and 0 <= position < len(item.regions) else None

    def attach_semantic(self, path, shared):
        if path is None or not self.semantic or shared is None:
            return
        from .dense import CacheMismatch, Fusion
        try:
            candidate = Fusion(path, shared.embedder)
        except (OSError, CacheMismatch):
            return
        # The regular page search and visual context search share a single model.
        candidate.lock = shared.lock
        self.fusion = candidate

    def search(self, eligible, question, limit):
        from .visual_context import rank
        fusion = self.fusion if embedding_search.enabled() else None
        if not self.provenance_scoring:
            return rank(eligible, question, self.strategy, limit, fusion=fusion,
                        floor=self.semantic_floor, lexical_floor=self.lexical_floor)
        from .visual_association import reliable_scores, select_reliable
        scores = reliable_scores(eligible, question, self.strategy, fusion)
        return select_reliable(scores, limit, self.relevance_threshold, self.relevance_relative)

    def search_tiers(self, eligible, question, limit):
        if self.confirmation is None:
            return self.search(eligible,question,limit), []
        from .visual_context import rank_signals
        fusion = self.fusion if embedding_search.enabled() else None
        ranked = rank_signals(eligible,question,self.strategy,limit,fusion=fusion,
                              floor=self.semantic_floor,lexical_floor=self.lexical_floor)
        confirmed, uncertain = self.confirmation.split(ranked)
        return ([(hit.candidate,hit.score) for hit in confirmed],
                [(hit.candidate,hit.score) for hit in uncertain])
