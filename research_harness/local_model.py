"""Opt-in local Ollama integration using an operator-pinned model identity."""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from http.client import HTTPConnection, HTTPException
import json
import re
from pathlib import Path
from threading import Lock
from urllib.parse import urlsplit

from .generation import Generation

NUM_CTX = 4096
NUM_PREDICT = 512
# Contract JSON outputs reached 305 tokens in the 2026-12-06 small test; 1024 leaves room.
CONTRACT_NUM_PREDICT = 1024
MAX_DELIVERY_CHARS = 9000
# Contract revision 7: how a contract generator answers. `select` returns quote IDs that the program
# assembles (default for local models); `compose` writes connecting text (kept for stronger models).
NARRATIVE_MODES = ("select", "compose")


@dataclass
class OllamaLocal:
    port: int
    model: str
    digest: str
    runtime_version: str
    private_log: Path | None = None
    narrative_mode: str = "select"
    lock: Lock = field(default_factory=Lock)

    def read(self, path):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("GET", path)
            response = conn.getresponse()
            if response.status != 200:
                raise ValueError("Local model identity unavailable")
            return json.loads(response.read(65536))
        finally:
            conn.close()

    def verified(self):
        try:
            if self.read("/api/version")["version"] != self.runtime_version:
                return False
            return any(row.get("name")==self.model and row.get("digest")==self.digest
                       for row in self.read("/api/tags")["models"])
        except (OSError, HTTPException, ValueError, KeyError):
            return False

    def generate(self, question, evidence, delivery=None):
        if not evidence or delivery is None or len(delivery.user) > MAX_DELIVERY_CHARS:
            return Generation("unavailable",0,reason="local_generation_evidence_unavailable")
        if not self.lock.acquire(blocking=False):
            return Generation("unavailable",0,reason="local_generator_busy")
        try:
            if not self.verified():
                return Generation("unavailable",0,reason="local_model_identity_unverified")
            return self.invoke(delivery)
        finally:
            self.lock.release()

    def record(self, payload, text, stats, reason):
        """Keep the exact prompt and response only under an operator-chosen private path."""
        if self.private_log is None:
            return
        with self.private_log.open("a", encoding="utf-8") as file:
            file.write(json.dumps({"time_utc": datetime.now(timezone.utc).isoformat(), "model": self.model,
                                   "digest": self.digest, "runtime_version": self.runtime_version,
                                   "request": payload, "response_text": text, "stats": stats, "reason": reason},
                                  ensure_ascii=False) + "\n")

    def invoke(self, delivery, *, schema=None, num_predict=NUM_PREDICT):
        payload = {"model":self.model,"stream":True,"think":False,"keep_alive":"5m",
                   "options":{"temperature":0,"seed":42,"num_ctx":NUM_CTX,"num_predict":num_predict},
                   "messages":[{"role":"system","content":delivery.system},
                               {"role":"user","content":delivery.user}]}
        if schema is not None:
            payload["format"] = schema
        conn = HTTPConnection("127.0.0.1",self.port,timeout=150)
        parts, final, reason = [], None, None
        try:
            conn.request("POST","/api/chat",json.dumps(payload).encode(),{"Content-Type":"application/json"})
            response = conn.getresponse()
            if response.status!=200:
                reason = "local_model_request_failed"
            else:
                for line in response:
                    row = json.loads(line)
                    if row.get("error") or row.get("model")!=self.model:
                        reason = "local_model_response_failed"
                        break
                    parts.append(row.get("message",{}).get("content",""))
                    if row.get("done"):
                        final = row
                        break
        except (OSError, HTTPException, ValueError):
            reason = "local_model_io_failed"
        finally:
            conn.close()
        answer = "".join(parts).strip()
        stats = {key: final.get(key) for key in ("done_reason","prompt_eval_count","eval_count",
                                                 "total_duration","load_duration")} if final else None
        if reason is None and (not final or final.get("done_reason")!="stop" or not answer):
            reason = "local_answer_incomplete"
        if reason is None and (final.get("prompt_eval_count") or 0) >= NUM_CTX - num_predict:
            reason = "local_context_possibly_truncated"
        self.record(payload, answer, stats, reason)
        if reason:
            return Generation("failed",1,self.model,reason=reason,stats=stats)
        if schema is not None:
            # Contract output: checked and filled by narrative_contract, never published as text.
            return Generation("generated",1,self.model,stats=stats,output=answer)
        # Citation, number and unit checks happen against the delivered packet in domain.verify.
        return Generation("generated",1,self.model,answer,stats=stats)


class OllamaNarrative(OllamaLocal):
    """The same pinned loopback runtime as an explanatory-answer-contract generator.

    It sends the delivery's JSON schema as Ollama's structured-output `format` and returns the raw
    JSON text as `Generation.output` for `narrative_contract.decide`. The private log, when the
    profile names one, keeps the exact request and raw output.
    """

    structured_output = True

    def generate(self, question, evidence, delivery=None):
        if delivery is None or delivery.schema is None:
            return Generation("unavailable",0,reason="contract_delivery_missing")
        if not evidence or len(delivery.user) > MAX_DELIVERY_CHARS:
            return Generation("unavailable",0,reason="local_generation_evidence_unavailable")
        if not self.lock.acquire(blocking=False):
            return Generation("unavailable",0,reason="local_generator_busy")
        try:
            if not self.verified():
                return Generation("unavailable",0,reason="local_model_identity_unverified")
            return self.invoke(delivery, schema=delivery.schema, num_predict=CONTRACT_NUM_PREDICT)
        finally:
            self.lock.release()


def narrative_model(local: OllamaLocal) -> OllamaNarrative:
    """The contract generator for an already loaded, pinned loopback profile."""
    return OllamaNarrative(local.port, local.model, local.digest, local.runtime_version, local.private_log,
                           local.narrative_mode)


def load_local_model(path):
    if path is None:
        return None
    config = json.loads(path.read_text(encoding="utf-8-sig"))
    endpoint = urlsplit(config["endpoint"])
    if (endpoint.scheme!="http" or endpoint.hostname!="127.0.0.1" or not endpoint.port
            or endpoint.username or endpoint.password or endpoint.path not in ("","/")
            or endpoint.query or endpoint.fragment or not re.fullmatch(r"[0-9a-f]{64}",config["digest"])):
        raise ValueError("Expected a pinned loopback Ollama configuration")
    log = config.get("private_log")
    mode = config.get("narrative_mode", "select")
    if mode not in NARRATIVE_MODES:
        raise ValueError("Expected narrative_mode select or compose")
    return OllamaLocal(endpoint.port,config["model"],config["digest"],config["runtime_version"],
                       None if log is None else path.parent / log, mode)
