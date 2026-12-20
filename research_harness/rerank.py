"""Optional local reranking for document retrieval."""

from hashlib import sha256
import os
from pathlib import Path

RERANK_TOP = 50
MAX_LENGTH = 512
BATCH = 16
SCORE_MEMO = 4096
MODEL_ENV = "RH_RERANK_MODEL"
DEVICE_ENV = "RH_RERANK_DEVICE"

_STATE = {"loaded": False, "reranker": None}


class LocalReranker:
    """bge-reranker-v2-m3 from a local folder (safetensors, offline); float16 on CUDA."""

    def __init__(self, model_dir, device=None):
        os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ["TRANSFORMERS_OFFLINE"] = "1"
        import torch  # only when the feature is on
        from transformers import AutoModelForSequenceClassification, AutoTokenizer
        self.torch = torch
        self.device = device or os.environ.get(DEVICE_ENV, "cuda")
        dtype = torch.float16 if self.device.startswith("cuda") else torch.float32
        self.tokenizer = AutoTokenizer.from_pretrained(str(model_dir), local_files_only=True)
        self.model = AutoModelForSequenceClassification.from_pretrained(
            str(model_dir), local_files_only=True, trust_remote_code=False, use_safetensors=True,
            dtype=dtype).to(self.device).eval()

    def score(self, question, texts):
        scores = []
        for start in range(0, len(texts), BATCH):
            chunk = texts[start:start + BATCH]
            batch = self.tokenizer([question] * len(chunk), chunk, padding=True, truncation="only_second",
                                   max_length=MAX_LENGTH, return_tensors="pt").to(self.device)
            with self.torch.inference_mode():
                scores += self.model(**batch).logits.view(-1).float().tolist()
        return scores


class Rerank:
    def __init__(self, scorer):
        self.scorer = scorer
        self._scores = {}

    def _key(self, question, row):
        return question, row.evidence_id, sha256(row.text.encode("utf-8")).hexdigest()

    def scores(self, question, rows):
        todo = [row for row in rows if self._key(question, row) not in self._scores]
        if todo:
            if len(self._scores) + len(todo) > SCORE_MEMO:
                self._scores.clear()
            for row, score in zip(todo, self.scorer.score(question, [row.text for row in todo]), strict=True):
                self._scores[self._key(question, row)] = float(score)
        return [self._scores[self._key(question, row)] for row in rows]

    def rerank(self, page_ranking, question, limit):
        top = page_ranking[:RERANK_TOP]
        scores = self.scores(question, [row for row, _ in top])
        order = sorted(range(len(top)), key=lambda i: (-scores[i], i))
        return ([(top[i][0], scores[i]) for i in order] + page_ranking[RERANK_TOP:])[:limit]


def _from_environment():
    model = os.environ.get(MODEL_ENV)
    if not model:
        return None
    from . import dense
    if os.environ.get(dense.CACHE_ENV) or os.environ.get(dense.MODEL_ENV):
        raise ValueError("reranking and dense fusion cannot both be on")
    return Rerank(LocalReranker(Path(model)))


def active():
    """The configured reranker, or None when the feature is off (the default)."""
    if not _STATE["loaded"]:
        _STATE["reranker"] = _from_environment()
        _STATE["loaded"] = True
    return _STATE["reranker"]


def configure(reranker):
    """Use ``reranker`` (None = off) instead of reading the environment."""
    _STATE.update(loaded=True, reranker=reranker)


def reset():
    _STATE.update(loaded=False, reranker=None)
