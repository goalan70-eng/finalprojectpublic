"""Configure a workspace's reader and attach or detach a driver at runtime."""

import re
from threading import Lock
from time import perf_counter

from . import azure_openai, model_clients, reading
from .events import Events
from .local_model import narrative_model
from .web_cli import reader_budget


def provider_options():
    return [*({"id": p.name, "model": p.model} for p in model_clients.PROVIDERS.values()),
            {"id": "azure", "model": "Azure OpenAI"}]


def supplied_reader(choice, key, name, port, *, body=None):
    """Use only the explicitly supplied key or a verified loopback model."""
    if choice == "azure":
        fields = body or {}
        if set(fields) - ({"provider", "key"} | azure_openai.FIELDS):
            raise ValueError("invalid_connection")
        return azure_openai.AzureOpenAI(fields.get("endpoint"), fields.get("deployment"), key,
                                       fields.get("profile", "default"))
    if choice in model_clients.PROVIDERS:
        if not isinstance(key, str) or not re.fullmatch(r"[\x21-\x7e]{20,400}", key) or name is not None:
            raise ValueError("Invalid key")
        return model_clients.with_key(choice, key)
    if choice != "ollama" or key is not None or not isinstance(name, str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9._:/\-]{0,127}", name):
        raise ValueError("Invalid model")
    return model_clients.ollama_driver(name, port)


def probe_reader(model):
    tools = reading.TOOLS if getattr(model, "supports_tools", True) else ()
    return model.respond("연결 확인입니다. 보고서는 없습니다.", tools,
                         [{"role": "user", "content": "연결 확인입니다. 도구를 쓰지 말고 '확인'이라고만 답하세요."}])


def local_options(port):
    local = model_clients.ollama_models(port)
    return {"running": local["running"], "version": local["version"],
            "models": [{key: row[key] for key in ("name", "size", "parameters", "tools", "vision")}
                       for row in local["models"]]}


class ReaderConnections:
    def _configure_reader(self, args, directory):
        # U1: narrative publication is an operator setting, off unless explicitly enabled.
        self.narrative_publication = getattr(args, "narrative_publication", False) is True
        # Only both operator options together attach the pinned loopback model to the contract path.
        self.generation_probe = (narrative_model(self.generator)
                                 if self.narrative_publication and self.generator is not None else None)
        # Tool-reading answer path (reading.py), off unless the operator attaches a model driver
        # (--reader-provider, model_clients.py).
        self.reader_model = getattr(args, "reader_model", None)
        if self.reader_model is not None and getattr(args, "explicit_reader_effort", False):
            self.reader_model.initial_effort = args.reader_effort
        self.effort_choices = {}
        # The token count of this path with the operator's caps. The money amount of a cost cap is a pending user
        # decision; the bounds set here are tokens, time and text for one question (`reader_bounds`, 2026-12-08).
        self.reader_budget = reader_budget(args)
        # The start page may attach or detach a reader model while the server runs:
        # one of the three companies with a key typed there, or a model the Ollama program on this PC holds.
        # Only an explicitly registered demo key survives detaching the active driver.
        # Never in the simulated organization (no model runtime there), and not when the operator locks it.
        self.reader_setup = directory is None and getattr(args, "reader_setup", True) is not False
        self.ollama_port = getattr(args, "ollama_port", None) or model_clients.OLLAMA_PORT
        self.reader_connecting = Lock()
        self.demo_reader = None

    def reader_options(self):
        """What the start page shows about the AI answer path. Names and counts only: never a key."""
        with self.lock:
            model, demo = self.reader_model, self.demo_reader
        local = (local_options(self.ollama_port) if self.reader_setup
                 else {"running": False, "version": None, "models": []})
        return {"status": "ready", "setup": "open" if self.reader_setup else "locked",
                "visual_read_enabled": self.visual_read_enabled,
                **({"demo_key": {"company": "openai", "model": model_clients.PROVIDERS["openai"].model,
                                 "saved": demo is not None, "active": demo is not None and demo is model}}
                   if self.reader_setup and not self.guest else {}),
                "attached": None if model is None else {
                    "model": getattr(model, "name", None), "external": getattr(model, "external", True) is not False,
                    **({"visual_only": True} if not getattr(model, "supports_tools", True) else {})},
                "providers": provider_options(),
                "ollama": local,
                "documents": {"readable": len(self.sources)},
                # "open": files may be uploaded here (5등급 only).
                "uploads": "open" if self.upload_dir is not None else "approved",
                "tokens": {"used": self.reader_budget.used, "total": self.reader_budget.total}}

    def connect_reader(self, body):
        """Attach the model the start page names, after one small call shows that it answers; or detach.

        The check sends one fixed sentence and the tool descriptions: no document text. A key that is refused, a
        model that is not there or a program that does not answer leaves the earlier state as it was.
        """
        if not self.reader_setup:
            return 403, {"status": "denied", "error": "reader_setup_locked"}
        choice, key, name = body.get("provider"), body.get("key"), body.get("model")
        if choice != "azure" and azure_openai.FIELDS.intersection(body):
            raise ValueError("Unexpected Azure fields")
        if choice in ("demo", "forget_demo"):
            if self.guest or set(body) not in ({"provider"}, {"provider", "key"}):
                raise ValueError("Invalid demo connection")
            if set(body) == {"provider"}:
                return self._use_demo(forget=choice == "forget_demo")
            if choice != "demo":
                raise ValueError("Invalid demo connection")
        if choice == "none" and key is None and name is None:
            with self.lock:
                self.reader_model = None
                self.reader_epoch += 1
                self.visual_previews.invalidate_all()
            Events(self.events).emit("reader_setup", "detached", 0.0, {})
            return 200, {"status": "detached"}
        try:
            model = supplied_reader("openai" if choice == "demo" else choice, key, name, self.ollama_port, body=body)
        except ValueError as problem:
            if choice == "azure":
                return 200, {"status": "failed", "reason": str(problem)}
            if str(problem) in ("ollama_not_running", "ollama_model_missing", "ollama_model_without_tools"):
                return 200, {"status": "failed", "reason": str(problem)}
            raise
        if not self.reader_connecting.acquire(blocking=False):
            return 200, {"status": "failed", "reason": "busy"}
        started = perf_counter()
        try:
            try:
                reply = probe_reader(model)
            except reading.ModelError as failure:
                Events(self.events).emit("reader_setup", "failed", perf_counter()-started,
                                         {"model": model.name, "reason": failure.code, "http_status": failure.status})
                return 200, {"status": "failed", "reason": failure.code, "http_status": failure.status}
            except Exception:  # noqa: BLE001 - a reply of an unexpected shape: the model is not attached
                Events(self.events).emit("reader_setup", "failed", perf_counter()-started,
                                         {"model": model.name, "reason": "driver_fault"})
                return 200, {"status": "failed", "reason": "driver_fault"}
            if model.external:
                self.reader_budget.add(reply.usage or {})
            with self.lock:
                if choice == "demo":
                    self.demo_reader = model
                self.reader_model = model
                self.reader_epoch += 1
                self.visual_previews.invalidate_all()
        finally:
            self.reader_connecting.release()
        seconds = perf_counter()-started
        Events(self.events).emit("reader_setup", "attached", seconds, {"model": model.name, "external": model.external})
        return 200, {"status": "attached", "model": model.name, "external": model.external, "seconds": round(seconds, 1),
                     **({"visual_only": True} if not getattr(model, "supports_tools", True) else {})}

    def _use_demo(self, *, forget):
        """Reuse only this workspace's verified key, without another paid probe."""
        if not self.reader_connecting.acquire(blocking=False):
            return 200, {"status": "failed", "reason": "busy"}
        try:
            with self.lock:
                demo = self.demo_reader
                if demo is None:
                    return 200, {"status": "failed", "reason": "demo_unavailable"}
                if forget:
                    self.demo_reader = None
                    if self.reader_model is not demo:
                        return 200, {"status": "forgotten"}
                self.reader_model = None if forget else demo
                self.reader_epoch += 1
                self.visual_previews.invalidate_all()
                if forget:
                    return 200, {"status": "detached"}
                return 200, {"status": "attached", "model": demo.name, "external": True}
        finally:
            self.reader_connecting.release()
