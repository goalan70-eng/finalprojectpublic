"""Workspace-specific connections. Never put user-supplied drivers in the server pool."""

from . import model_clients, reading, topic_api
from .guest_chat import GuestReader
from .web_readers import probe_reader, provider_options, supplied_reader


def describe(app, reader):
    demo = app.demo_reader
    return {
        "provider": reader.provider if reader else None,
        "model": reader.name if reader else None,
        "visual_only": not getattr(reader, "supports_tools", True),
        "using_demo": demo is not None and reader is demo,
        "demo": demo.provider if demo else None,
        "tag_review": topic_api.describe(app),
        "providers": provider_options(),
        **({"hosted": True, "managed": app.managed_demo} if getattr(app, "hosted", False) else {}),
    }


def _failed(reason):
    return 200, {"status": "failed", "reason": reason}


def change(server, app, session, body):
    """Hold the question slot through validation and commit only after a successful probe."""
    choice = body.get("provider")
    if not isinstance(choice, str):
        raise ValueError("Invalid provider")
    if getattr(app, "hosted", False) and (
            choice == "ollama" or (app.managed_demo and (choice == "forget_demo" or "save_demo" in body))):
        return 403, {"status": "denied"}
    if not session.lock.acquire(blocking=False):
        return _failed("busy")
    try:
        if choice in model_clients.PROVIDERS or choice in ("ollama", "azure"):
            local = choice == "ollama"
            if local:
                if set(body) != {"provider", "model"}:
                    raise ValueError("Invalid local connection")
            elif choice == "azure":
                if "save_demo" in body or "company" in body or "model" in body:
                    return 403, {"status": "denied"}
            elif (set(body) - {"provider", "key", "save_demo"} or "key" not in body
                  or type(body.get("save_demo", False)) is not bool
                  or (body.get("save_demo") and choice != "openai")):
                return 403, {"status": "denied"}
            budget = server.guest_chat_budget
            if not local and budget.exhausted():
                return _failed("token_budget_exhausted")
            try:
                driver = supplied_reader(choice, body.get("key"), body.get("model"), app.ollama_port, body=body)
            except ValueError as error:
                if choice == "azure":
                    return _failed(str(error))
                if str(error) in ("ollama_model_missing", "ollama_model_without_tools", "ollama_not_running"):
                    return _failed(str(error))
                return _failed("invalid_connection")
            try:
                reply = probe_reader(driver)
            except reading.ModelError as error:
                if not local and error.usage:
                    budget.add(error.usage)
                return _failed(error.code)
            except Exception:
                return _failed("driver_fault")
            if not local:
                budget.add(reply.usage or {})
            reader = GuestReader.from_driver(choice, driver)
        elif choice in ("demo", "forget_demo") and set(body) == {"provider", "company"}:
            reader = app.demo_reader
            if reader is None or body["company"] != reader.provider or reader.provider not in ("openai", "azure"):
                return _failed("demo_unavailable")
        elif choice == "none" and set(body) == {"provider"}:
            reader = None
        else:
            return 403, {"status": "denied"}
        with app.lock:
            current = None if app.guest_reader_detached else app.guest_reader_override or server.guest_chat
            if choice == "forget_demo":
                app.demo_reader = None
                reader = None if current is reader else current
            elif body.get("save_demo"):
                app.demo_reader = reader
            changed = current is not reader
            if changed:
                app.guest_reader_override = reader
                app.guest_reader_detached = reader is None
                app.reader_epoch += 1
                topic_api.bind(app, reader)
                app.visual_previews.invalidate_all()
                session.reset()
            state = describe(app, reader)
        return 200, {"status": "attached" if reader else "detached", "changed": changed,
                     "provider": state["provider"], "model": state["model"],
                     "external": reader is not None and reader.external, "guest_connection": state}
    finally:
        session.lock.release()
