"""Opt-in CPU inference against a pinned local Horizon Labs model snapshot."""
from functools import cached_property
from hashlib import file_digest
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
import re
from threading import Lock

from .topic_recommendations import digest


MODEL = "Horizon-Labs/multilingual-zeroshot-small"
LICENSE = "Apache-2.0"


class LocalTopicNLI:
    def __init__(self, snapshot, upstream_revision):
        self.path = Path(snapshot).resolve(strict=True)
        if not re.fullmatch(r"[0-9a-f]{40}", upstream_revision or ""):
            raise ValueError("Provide the pinned 40-character Horizon Labs revision")
        names = ("config.json", "model.safetensors", "tokenizer.json", "tokenizer_config.json",
                 "special_tokens_map.json")
        files = {}
        for name in names:
            path = self.path / name
            if path.is_file():
                with path.open("rb") as file:
                    files[name] = file_digest(file, "sha256").hexdigest()
        if not {"config.json", "model.safetensors", "tokenizer.json"} <= files.keys():
            raise ValueError("Local Horizon Labs snapshot requires config, tokenizer and SafeTensors weights")
        try:
            backend = {name: version(name) for name in ("transformers", "torch")}
        except PackageNotFoundError as error:
            raise ValueError("Install the local transformers and torch CPU runtime") from error
        self.manifest = {"model": MODEL, "revision": upstream_revision, "license": LICENSE,
                         "artifact_sha256": files, "backend": backend | {"device": "cpu", "max_tokens": 512}}
        self.revision = digest(self.manifest)
        self.lock = Lock()

    @cached_property
    def runtime(self):
        from transformers import AutoModelForSequenceClassification, AutoTokenizer

        options = {"local_files_only": True, "trust_remote_code": False}
        tokenizer = AutoTokenizer.from_pretrained(self.path, **options)
        model = AutoModelForSequenceClassification.from_pretrained(self.path, use_safetensors=True, **options)
        labels = {name.casefold(): index for name, index in model.config.label2id.items()}
        return tokenizer, model.to("cpu").eval(), [labels["not_entailment"], labels["entailment"]]

    def __call__(self, items):
        from torch import inference_mode

        with self.lock, inference_mode():
            tokenizer, model, labels = self.runtime
            evidence, topics = zip(*items)
            inputs = tokenizer(list(evidence), [f"This excerpt substantially discusses {topic}." for topic in topics],
                               padding=True, truncation="only_first", max_length=512, return_tensors="pt")
            scores = model(**inputs).logits[:, labels].softmax(dim=-1)
            return scores[:, 1].tolist()
