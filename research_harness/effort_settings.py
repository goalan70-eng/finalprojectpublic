"""Workspace-local reasoning preferences for the demo readers."""
from copy import copy
import re

from . import codex_subscription, comparison_evidence, guest_chat, model_clients


DEFAULTS = {
    "chat": "high", "follow": "high", "compare": "xhigh", "summary": "medium",
    "auto_tag": "low", "audit": "low", "expand": "medium",
    "visual": "low", "analysis": "high",
}
API_LEVELS = {
    ("openai", "gpt-6-luna"): ("none", "low", "medium", "high", "xhigh", "max"),
    ("anthropic", "claude-haiku-5-5"): ("low", "medium", "high", "xhigh", "max"),
    ("gemini", "gemini-3.5-flash-lite"): ("minimal", "low", "medium", "high"),
}
LOCAL_MODELS = {"qwen3.5:4b", "qwen3:4b-instruct"}


def _capabilities(reader):
    driver = reader
    if isinstance(reader, guest_chat.GuestReader):
        driver = reader.driver
        if isinstance(driver, guest_chat.Luna):
            return "luna", tuple(codex_subscription.CALL_SECONDS_BY_EFFORT)
    if isinstance(driver, model_clients.Driver):
        if driver.provider.name == "azure":
            return driver.name, API_LEVELS.get(("openai", driver.profile), ())
        pair = driver.provider.name, driver.model
        return driver.name, API_LEVELS.get(pair, ())
    if isinstance(driver, model_clients.Ollama):
        levels = driver.thinking_levels if driver.model in LOCAL_MODELS else ()
        return f"{driver.name}@{driver.digest}", levels
    return None, ()


def _recommended(level, choices):
    if "on" in choices:
        return "off" if level == "low" else "on"
    if level in choices:
        return level
    return "high" if level == "xhigh" and "high" in choices else choices[0]


def profile(app, reader):
    if reader is None or not (app.guest or app.reader_setup):
        return None
    key, levels = _capabilities(reader)
    if len(levels) < 2:
        return {"model": reader.name, "levels": []} if key or getattr(reader, "provider", None) == "opencode" else None
    parts = []
    if getattr(reader, "supports_tools", True):
        parts.extend(("chat", "follow", "compare", "summary"))
    if getattr(app, "topic_luna", None) is not None and (key == "luna" or isinstance(
            getattr(reader, "driver", None), model_clients.Driver)):
        parts.extend(("auto_tag", "audit", "expand"))
    if reader.supports_visual_read():
        if app.visual_read_enabled:
            parts.append("visual")
        parts.append("analysis")
    defaults = {part: _recommended(DEFAULTS[part], levels) for part in parts}
    initial = getattr(reader, "initial_effort", None)
    saved = app.effort_choices.get(key, {})
    values = {}
    for part, default in defaults.items():
        fallback = initial if initial in levels and part not in ("auto_tag", "audit", "expand") else default
        value = saved.get(part, fallback)
        values[part] = value if value in levels else default
    return {"model": reader.name, "key": key, "levels": list(levels), "defaults": defaults, "values": values}


def change(app, reader, body):
    """Called under the workspace lock. Never write to shared readers or the shared tag broker."""
    state = profile(app, reader)
    if not state or not state["levels"]:
        return 403, {"error": "effort_unavailable"}
    if body.get("key") != state["key"]:
        return 409, {"error": "reader_changed"}
    if set(body) == {"key", "reset"} and body["reset"] is True:
        values = state["defaults"].copy()
    elif (set(body) == {"key", "part", "level"} and isinstance(body["part"], str)
          and body["part"] in state["values"] and body["level"] in state["levels"]):
        values = {**state["values"], body["part"]: body["level"]}
    else:
        raise ValueError("Invalid reasoning preference")
    app.effort_choices[state["key"]] = values
    if "auto_tag" in values:
        app.topic_luna.effort = values["auto_tag"]
        app.topic_audit.efforts = (values["audit"], values["expand"])
    return 200, {"status": "ready", "reasoning": {**state, "values": values}}


def question_part(text, earlier, selected):
    # Use the existing comparison signal and explicit task words. No extra model call.
    if re.search(r"요약|\bsummari[sz]e\b", text, re.I):
        return "summary"
    if re.search(r"비교|대조|\bcompare\b", text, re.I) or comparison_evidence.is_pair("answer", text, len(selected or ())):
        return "compare"
    return "follow" if earlier else "chat"


def for_task(app, reader, part):
    """Snapshot the selected level, keeping the original queue, transport and access checks."""
    state = profile(app, reader)
    level = state.get("values", {}).get(part) if state else None
    if level is None:
        return reader
    result = copy(reader)
    if state["key"] == "luna":
        result.effort = level
    else:
        driver = result
        if isinstance(reader, guest_chat.GuestReader):
            driver = result.driver = copy(reader.driver)
        if isinstance(driver, model_clients.Ollama):
            driver.think = {"on": True, "off": False}.get(level, level)
        else:
            driver.effort = level
    return result
