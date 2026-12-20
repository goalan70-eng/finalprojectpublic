"""Optional CPU reranking of a guest's already authorized live PDF results."""
from collections import OrderedDict
from hashlib import file_digest, sha256
import json
import logging
import math
import os
from pathlib import Path
from threading import Lock
from time import perf_counter

from . import retrieval

LOG = logging.getLogger(__name__)
# Raw logits for this exact model. Marginally negative results may still be
# relevant, notably for Korean questions over English figures.
REJECT_AT = -1.0
TIE_MARGIN = .1
RECOVERY_SIM = .50
RECOVERY_SCORE = 2.0
RECOVERY_LEAD = 1.0

# nlpai-lab/KURE-Reranker-nano, revision ad02a90a6bb00811bc9bfe9fdf2f0fdb7f89ad64.
FILES = {
    "model.safetensors": "41e752090da96fcab4813a9ba82259c31c6d28453c18189322ae63d5599a30c0",
    "config.json": "cadec3925724ceb3c25e8338c3f1a9ccf1090293936c31ab8e7172a9f3a7cfd9",
    "tokenizer.json": "74b2c7ee06335147e64df0c8047f68416658253db4d3e1dfff300c931dd61f61",
}


def _batches(lengths):
    """Use at most two batches and split only when enough padding is saved."""
    n = len(lengths)
    order = sorted(range(n), key=lengths.__getitem__)
    width = lengths[order[-1]]
    saved, cut = max(((width - lengths[order[k - 1]]) * k, k) for k in range(1, n + 1))
    if saved >= max(96, n * width // 5):
        return (order[:cut], order[cut:])
    return (list(range(n)),)


class WorkspaceScores:
    """Small, memory-only cache owned by one live index, never by the shared model."""

    def __init__(self):
        self.entries = OrderedDict()
        self.lock = Lock()

    def get(self, key):
        with self.lock:
            value = self.entries.get(key)
            if value is not None:
                self.entries.move_to_end(key)
            return value

    def put(self, key, values):
        with self.lock:
            self.entries[key] = tuple(values)
            self.entries.move_to_end(key)
            if len(self.entries) > 128:
                self.entries.popitem(last=False)


def _cache_key(question, candidates, texts, first_group):
    # Hash ordered inputs including provenance. No raw text or original is retained.
    payload = [question, first_group, [
        (c.doc, c.version, c.page, c.position, text)
        for (c, _), text in zip(candidates, texts, strict=True)
    ]]
    return sha256(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()).digest()


def _load(directory):
    fast = os.getenv('AKASHA_VISUAL_FAST') == '1'
    for name, expected in FILES.items():
        with (directory / name).open("rb") as src:
            if file_digest(src, "sha256").hexdigest() != expected:
                raise ValueError("unexpected visual model file")
    import torch
    from tokenizers import Tokenizer
    from transformers import AutoModelForSequenceClassification

    tokenizer = Tokenizer.from_file(str(directory / "tokenizer.json"))
    tokenizer.enable_truncation(max_length=256, strategy="only_second")
    tokenizer.enable_padding(pad_id=49999, direction="right")
    model = AutoModelForSequenceClassification.from_pretrained(
        str(directory), local_files_only=True, trust_remote_code=False,
        use_safetensors=True, reference_compile=False, device_map=None,
    ).to("cpu").eval()

    @torch.inference_mode()
    def score(question, texts):
        pairs = tokenizer.encode_batch([(question, text) for text in texts])
        masks = [p.attention_mask for p in pairs]
        ids = [p.ids for p in pairs]
        lengths = [sum(m) for m in masks]
        batches = _batches(lengths) if fast else (list(range(len(pairs))),)
        result = [None] * len(pairs)
        for batch in batches:
            # Right padding only. Never remove a query or a document token.
            width = max(lengths[i] for i in batch)
            inputs = torch.tensor([ids[i][:width] for i in batch], device="cpu")
            mask = torch.tensor([masks[i][:width] for i in batch], device="cpu")
            values = model(input_ids=inputs, attention_mask=mask).logits.flatten().tolist()
            for i, value in zip(batch, values, strict=True):
                result[i] = value
        return result

    # Pay the lazy startup cost before accepting requests.
    score("검색 시험", ["표", "그림"])
    return score


def configured():
    directory = os.environ.get("AKASHA_VISUAL_RERANK_MODEL")
    if not directory or os.environ.get("AKASHA_VISUAL_DETAILS") != "1":
        return None
    try:
        return SelectiveReranker(
            _load(Path(directory)), guard=os.getenv("AKASHA_VISUAL_GUARD") == "1",
            image_review=os.getenv("AKASHA_VISUAL_IMAGE_REVIEW") == "1",
            veto_review=os.getenv("AKASHA_VISUAL_VETO_REVIEW") == "1",
            verify_regions=os.getenv("AKASHA_VISUAL_VERIFY_REGIONS") == "1",
        )
    except Exception as error:
        LOG.warning("Visual reranking unavailable (%s)", type(error).__name__)
        return None


def _text(region):
    parts = [region.caption_detail.text] if region.caption_detail else []
    parts.extend(c.text for c in region.context)
    return "\n".join(dict.fromkeys(parts))


def _generic_image_lead(kind, row, sim, ranked, rejected):
    """A generic image hint is inconclusive. Keep specific classifications binding."""
    region = row.region
    if (kind not in ("chart", "diagram", "map") or region.group != "image"
            or region.subtype is not None or region.type_confidence is not None):
        return False
    if not any(hit.candidate is row and hit.body_rank == 1 for hit in ranked):
        return False
    if not all(hit.cosine < sim for hit in ranked
               if hit.candidate is not row and hit.cosine is not None
               and not any(hit.candidate is rival for rival in rejected)):
        return False
    captions = (region.caption_detail, *region.context)
    return any(c and c.kind == "caption" and c.source == "native" and c.page == row.page
               and c.text.strip() for c in captions)


def _native_korean(row):
    region = row.region
    return any(part and part.page == row.page and part.source == "native"
               and retrieval.HANGUL.search(part.text)
               for part in (region.caption_detail, *region.context))


def _supported(row, score, terms):
    """Use only this region's native caption for corroboration of a marginal logit."""
    if score >= RECOVERY_SCORE or not _native_korean(row):
        return True
    if score <= REJECT_AT:
        return False
    region = row.region
    for part in (region.caption_detail, *region.context):
        if not part or part.kind != "caption" or part.page != row.page or part.source != "native":
            continue
        words = set(retrieval.tokens(part.text))
        words.update(retrieval.stems(part.text))
        if sum(not term.isdecimal() for term in terms & words) >= 2:
            return True
    return False


class SelectiveReranker:
    """One inference slot per server. Never cache requests, results or guest state."""

    def __init__(self, score, *, guard=False, image_review=False, veto_review=False, verify_regions=False):
        self.score = score
        self.guard = guard
        self.image_review = image_review
        self.veto_review = veto_review
        self.verify_regions = verify_regions
        self.gate = Lock()
        self.identity = object()

    def _scores(self, question, candidates, timing, *, first_group=None, memo=None):
        acquired = False
        try:
            texts = [_text(row.region) for row, _ in candidates]
            if not all(text.strip() for text in texts):
                return None
            started = perf_counter()
            if memo is not None:
                key = (self.identity, self.guard, _cache_key(question, candidates, texts, first_group))
                cached = memo.get(key)
                if cached is not None:
                    if timing is not None:
                        timing["visual_rerank_cache"] = (perf_counter() - started) * 1000
                    return cached
            acquired = self.gate.acquire(blocking=False)
            if not acquired:
                return None
            # Any first-group score above the veto threshold rules out abstention.
            # Hold the same slot across a second pass so a concurrent guest
            # cannot cause a partial decision between groups.
            scores = []
            for part in (texts[:first_group], texts[first_group:] if first_group else []):
                if not part or (scores and max(scores) > REJECT_AT):
                    break
                values = list(map(float, self.score(question, part)))
                if len(values) != len(part) or not all(math.isfinite(v) for v in values):
                    return None
                scores.extend(values)
            if memo is not None:
                memo.put(key, scores)
            if timing is not None:
                timing["visual_rerank"] = (perf_counter() - started) * 1000
            return scores
        except Exception as error:
            LOG.warning("Visual reranking skipped (%s)", type(error).__name__)
            return None
        finally:
            if acquired:
                self.gate.release()

    def reorder(self, question, matches, review, timing=None, *, memo=None, terms=None, fallback=False):
        enabled = self.guard and self.verify_regions and terms and retrieval.HANGUL.search(question)
        if enabled:
            # Keep malformed provenance out of the model as well as the result.
            for tier in (matches, review):
                tier[:] = [(row, score) for row, score in tier if all(
                    not part or part.page == row.page
                    for part in (row.region.caption_detail, *row.region.context))]
        group = matches or review
        # Never veto a set that contains unscored results. Do not move candidates
        # across tiers, even if a review lead has the highest cross-encoder score.
        check_all = self.guard and len(matches) + len(review) <= 5
        verify = enabled and check_all and any(_native_korean(row) for row, _ in matches + review)
        if fallback and not verify:
            return
        if not group or (len(group) < 2 and not check_all):
            return
        batch = matches + review if check_all else group[:5]
        # Per-region decisions require all scores, including the review tier.
        split = None if verify else min(5, len(group))
        scores = self._scores(question, batch, timing, first_group=split, memo=memo)
        if scores is None:
            return
        if not fallback and check_all and len(scores) == len(batch) and max(scores) <= REJECT_AT:
            matches.clear()
            review.clear()
            return
        n = min(len(group), 5)
        order = sorted(range(n), key=lambda i: -scores[i])
        # Near ties in the pinned model's raw logits cannot reliably change a lead.
        tied = self.guard and n > 1 and scores[order[0]] - scores[order[1]] < TIE_MARGIN
        if not fallback and not tied:
            group[:n] = [group[i] for i in order]
        if verify:
            kept = {id(row) for (row, _), value in zip(batch, scores, strict=True)
                    if _supported(row, value, terms)}
            for tier in (matches, review):
                tier[:] = [pair for pair in tier if id(pair[0]) in kept]

    def recover(self, question, ranked, kind, timing=None, *, memo=None):
        """Recheck a narrow dense miss. A recovered region is always review-only."""
        if not self.guard:
            return []
        # Require a real region supported by the body shortlist. Compare it
        # against competitors before accepting a single unambiguous lead.
        head = [(hit.candidate, hit.cosine) for hit in ranked[:5]
                if hit.candidate.region.subtype != "page" and hit.cosine is not None]
        if len(head) < 2 or max(sim for _, sim in head) < RECOVERY_SIM:
            return []
        scores = self._scores(question, head, timing, memo=memo)
        if scores is None:
            return []
        first, second = sorted(range(len(head)), key=lambda i: -scores[i])[:2]
        row, sim = head[first]
        if sim < RECOVERY_SIM or scores[first] < RECOVERY_SCORE or scores[first] - scores[second] < RECOVERY_LEAD:
            return []
        if kind and row.region.group not in (kind, "visual"):
            if not self.image_review:
                return []
            # Only a scored, explicitly vetoed rival may be ignored. A tie,
            # an unscored page, or merely weaker support still blocks recovery.
            rejected = [other for (other, cosine), value in zip(head, scores, strict=True)
                        if self.veto_review and cosine > sim and value <= REJECT_AT]
            if not _generic_image_lead(kind, row, sim, ranked[:5], rejected):
                return []
        if not any(hit.candidate is row and hit.body_rank for hit in ranked[:5]):
            return []
        return [head[first]]
