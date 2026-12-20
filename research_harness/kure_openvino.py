"""Pinned CPU-only KURE graph for document and query embeddings."""

from hashlib import file_digest
import os
from pathlib import Path
from time import monotonic

from .cpu_budget import quiet_threads, threads


GRAPH_ENV = "RH_KURE_OPENVINO_MODEL"
IDLE_SECONDS = 15 * 60
# The pooled, self-contained graph is tied to the verified KURE revision and pooling config.
REVISION = "a2ad884bbb6e8d03f3b5f3973548047bdffb27d4"
GRAPH_SHA256 = "35d00f723c03973d8ef2c089a98a522dcf8a935209cd1f57a7fd37dab7ad905e"
VERSION = "2026.5.1"
IDENTITY = f"openvino-{VERSION}:cpu-f32:{GRAPH_SHA256}"


def configured():
    return os.environ.get(GRAPH_ENV, "").strip()


def single_window():
    """Use the VM's short document batches only for the verified CPU graph."""
    return bool(configured()) and os.environ.get("AKASHA_EMBEDDING_PROFILE") == "azure-d8s-v5"


class Tokenizer:
    """Only the IDs and offsets used by KURE. The graph batch owns padding."""
    def __init__(self, folder):
        from tokenizers import Tokenizer as Backend

        self.backend = Backend.from_file(str(folder / "tokenizer.json"))
        self.backend.no_padding()
        self.backend.no_truncation()
        self.pad_token_id = self.backend.token_to_id("<mask>")
        if self.pad_token_id is None:
            raise ValueError("Missing KURE padding token")

    def __call__(self, text, *, add_special_tokens=True, return_offsets_mapping=False,
                 verbose=False, truncation=False):
        if truncation:
            raise ValueError("KURE inputs must not be silently truncated")
        if isinstance(text, list):
            return {"input_ids": [item.ids for item in self.backend.encode_batch(
                text, add_special_tokens=add_special_tokens)]}
        encoded = self.backend.encode(text, add_special_tokens=add_special_tokens)
        if return_offsets_mapping:
            return {"offset_mapping": encoded.offsets}
        return {"input_ids": encoded.ids}


class Documents:
    """Keep a quiet request ready. Build one faster request only on actual idle work."""

    def __init__(self, path, revision):
        self.path = Path(path)
        if revision != REVISION:
            raise ValueError("Incompatible KURE OpenVINO revision")
        os.environ["OPENVINO_TELEMETRY_DISABLED"] = "1"
        self._quiet = quiet_threads()
        self._requests = {self._quiet: self._compile(self._quiet)}
        self._last_used = monotonic()

    def release(self, *, disabled=False):
        """Called between batches. Retain the verified tokenizer and on-disk page index."""
        if disabled or monotonic() - self._last_used >= IDLE_SECONDS:
            self._requests.clear()

    def _compile(self, workers):
        with self.path.open("rb") as graph:
            if file_digest(graph, "sha256").hexdigest() != GRAPH_SHA256:
                raise ValueError("KURE OpenVINO graph failed integrity check")
        import openvino as ov

        if ov.__version__.split("-", 1)[0] != VERSION:
            raise ValueError("Incompatible KURE OpenVINO runtime")
        compiled = ov.Core().compile_model(str(self.path), "CPU", {
            "INFERENCE_NUM_THREADS": workers, "NUM_STREAMS": "1",
            "INFERENCE_PRECISION_HINT": "f32", "ENABLE_CPU_PINNING": False,
        })
        devices = compiled.get_property("EXECUTION_DEVICES")
        if not devices or not all(str(device).split(".", 1)[0] == "CPU" for device in devices):
            raise RuntimeError("KURE requires the OpenVINO CPU plugin")
        self.devices = tuple(str(device) for device in devices)
        return compiled.create_infer_request()

    def _request(self):
        # Serialized by the KURE runtime. Compiling a graph can outlast an idle interval.
        if not self._requests:
            self._requests[self._quiet] = self._compile(self._quiet)
        workers = threads()
        if workers not in self._requests:
            try:
                self._requests[workers] = self._compile(workers)
            except (RuntimeError, MemoryError):
                # Failure of the optional fast path must not disable document indexing.
                self._requests[workers] = self._requests[self._quiet]
        return self._requests.get(threads(), self._requests[self._quiet])

    def vectors(self, tokenizer, ids):
        import numpy as np
        from scipy.sparse import csr_matrix

        width = max(map(len, ids))
        tokens = np.full((len(ids), width), tokenizer.pad_token_id, dtype=np.int64)
        mask = np.zeros_like(tokens)
        for i, row in enumerate(ids):
            tokens[i, :len(row)] = row
            mask[i, :len(row)] = 1
        inputs = {"input_ids": tokens, "attention_mask": mask}
        output = self._request().infer(inputs, share_inputs=True, share_outputs=True)[0]
        self._last_used = monotonic()
        if output.shape != (len(ids), 36282) or output.dtype != np.float32 or not np.isfinite(output).all():
            raise ValueError("Invalid KURE OpenVINO vectors")
        # The request can recycle its dense output as soon as this call returns.
        return csr_matrix(output)
