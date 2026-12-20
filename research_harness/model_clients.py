"""Clients for operator-configured model providers."""

from base64 import b64encode
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException
import json
import os
import sys
from time import sleep
from typing import Callable
from urllib import error, request

from .reading import ModelError, Reply, ToolCall

MAX_OUTPUT_TOKENS = 16_000
REQUIRED_TOOLS = {"plan_question", "submit_tags"}
TIMEOUT = 120.0
RETRIES = 2          # after the first try, for 429, 5xx and connection failures
EFFORTS = ("low", "medium", "high")


@dataclass(frozen=True)
class Provider:
    name: str
    key_variable: str
    model: str       # the company's small, low-cost model as documented on 2026-12-07
    url: str


PROVIDERS = {
    "anthropic": Provider("anthropic", "ANTHROPIC_API_KEY", "claude-haiku-5-5", "https://api.anthropic.com/v1/messages"),
    "openai": Provider("openai", "OPENAI_API_KEY", "gpt-6-luna", "https://api.openai.com/v1/responses"),
    "gemini": Provider("gemini", "GEMINI_API_KEY", "gemini-3.5-flash-lite",
                       "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"),
}


def console(line: str) -> None:
    """A line for the operator's console (stderr) only: it goes to no event, no result and no HTTP reply."""
    print(line, file=sys.stderr, flush=True)


def said(body: bytes, secrets=()) -> str:
    """What the provider's error body says, for the operator's console: error type, code, status and a short message.

    Added 2026-12-08: a 400 that named the wrong parameter left only `bad_request`. The three providers put it under
    `error` ({type, message} / {type, code, param, message} / {code, status, message, details[].reason}); a body of
    another shape gives an empty line. Header values (the key) are struck out in case the provider echoes them."""
    try:
        problem = json.loads(body.decode("utf-8", "replace"))
        problem = problem.get("error") if isinstance(problem, dict) else None
    except ValueError:
        problem = None
    if isinstance(problem, str):
        problem = {"message": problem}
    if not isinstance(problem, dict):
        return ""
    parts = [f"{name}={str(problem[name])[:80]}" for name in ("type", "code", "status", "param")
             if isinstance(problem.get(name), (str, int))]
    details = problem.get("details") if isinstance(problem.get("details"), list) else []
    parts += [f"reason={item['reason']}" for item in details if isinstance(item, dict) and isinstance(item.get("reason"), str)]
    message = " ".join(str(problem.get("message") or "").split())[:300]
    line = " ".join(parts + ([f"message={message}"] if message else []))
    for secret in secrets:
        if isinstance(secret, str) and len(secret) >= 8:
            line = line.replace(secret, "***")
    return line


def post(url: str, headers: dict, body: dict, *, opener=None, report_detail=True) -> dict:
    """One JSON request. Errors carry a status and a short code only, never the body or the headers; what the
    provider said goes to the operator's console (`said`)."""
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    for attempt in range(RETRIES + 1):
        try:
            send = opener or request.urlopen
            with send(request.Request(url, data, {"Content-Type": "application/json", **headers}, method="POST"),
                      timeout=TIMEOUT) as reply:
                return json.loads(reply.read().decode("utf-8"))
        except error.HTTPError as failure:
            status = failure.code
            try:
                problem = said(failure.read(), headers.values())
            except Exception:  # noqa: BLE001 - an error body that cannot be read changes nothing about the failure
                problem = ""
            # OpenAI answers an account without credit with 429 `insufficient_quota`: waiting does not help.
            # (Field names from the providers' documentation; not seen in a real reply. Absent: handled as before.)
            spent_up = status == 429 and "insufficient_quota" in problem
            if status in (429, 500, 502, 503, 504, 529) and attempt < RETRIES and not spent_up:
                wait = failure.headers.get("retry-after") if failure.headers else None
                sleep(min(30.0, float(wait)) if wait and wait.replace(".", "", 1).isdigit() else 2.0 * (attempt + 1))
                continue
            kind = {400: "bad_request", 401: "key_rejected", 403: "forbidden", 404: "model_not_found",
                    413: "request_too_large", 429: "rate_limited"}.get(status, "provider_error" if status >= 500 else "http_error")
            if spent_up:
                kind = "quota_exhausted"
            elif status == 400 and "reason=API_KEY_INVALID" in problem:   # Gemini answers an invalid key with 400
                kind = "key_rejected"
            console(f"[읽기 모델] 호출 실패: HTTP {status} → {kind}" + (f" · {problem}" if report_detail and problem else ""))
            raise ModelError(kind, status) from None
        except (error.URLError, TimeoutError, ConnectionError) as failure:
            if attempt < RETRIES:
                sleep(2.0 * (attempt + 1))
                continue
            console(f"[읽기 모델] 호출 실패: 연결하지 못함 ({type(failure).__name__})")
            raise ModelError("connection_failed") from None
        except ValueError:
            raise ModelError("unreadable_reply") from None
    raise ModelError("connection_failed")


def _results(message: dict) -> list[dict] | None:
    """The tool results of a user turn, or None when the turn is plain text."""
    content = message["content"]
    return content if isinstance(content, list) else None


def _split(content) -> tuple[str, str | None]:
    """A tool result as text and, when a page picture comes with it, the PNG in base64."""
    if isinstance(content, str):
        return content, None
    text = "\n".join(block["text"] for block in content if block.get("type") == "text")
    image = next((block["source"]["data"] for block in content if block.get("type") == "image"), None)
    return text, image


class Driver:
    external = True
    images = True

    def __init__(self, provider: Provider, key: str, model: str | None = None, effort: str = "low",
                 send: Callable[[str, dict, dict], dict] = post):
        if not key:
            raise ValueError(f"{provider.key_variable} is not set")
        if effort not in EFFORTS:
            raise ValueError("effort must be low, medium or high")
        self.provider, self.model, self.effort, self._key, self._send = provider, model or provider.model, effort, key, send
        self.name = f"{provider.name}:{self.model}"

    def __repr__(self):  # the key must not appear when a driver is printed or logged
        return f"<reader model {self.name}>"

    def _mine(self, content) -> bool:
        return isinstance(content, dict) and content.get("provider") == self.provider.name

    def supports_visual_read(self) -> bool:
        return False

    def read_visual_regions(self, system, prompt, images, contract, *, cancel=None):
        raise ModelError("visual_read_unsupported")


class Anthropic(Driver):
    def supports_visual_read(self) -> bool:
        return True

    def read_visual_regions(self, system, prompt, images, contract, *, cancel=None):
        from base64 import b64encode
        blocks = [{"type": "text", "text": prompt}]
        for alias, png_bytes in images:
            blocks.append({"type": "text", "text": f"[이미지 영역 {alias}]"})
            blocks.append({"type": "image", "source": {
                "type": "base64", "media_type": "image/png", "data": b64encode(png_bytes).decode("ascii"),
            }})
        tool = {"name": "submit_visual_observations",
                "description": "Submit structured observations from the approved cropped regions only.",
                "input_schema": contract}
        body = {"model": self.model, "max_tokens": MAX_OUTPUT_TOKENS, "system": system, "tools": [tool],
                "tool_choice": {"type": "tool", "name": "submit_visual_observations", "disable_parallel_tool_use": True},
                "output_config": {"effort": self.effort},
                "messages": [{"role": "user", "content": blocks}]}
        reply = self._send(self.provider.url, {"x-api-key": self._key, "anthropic-version": "2026-10-21"}, body)
        if reply.get("stop_reason") == "refusal":
            raise ModelError("refused")
        if reply.get("stop_reason") == "max_tokens":
            raise ModelError("output_cut")
        content = reply.get("content") or []
        usage = reply.get("usage") or {}
        cached = usage.get("cache_read_input_tokens") or 0
        counts = {
            "input_tokens": (usage.get("input_tokens") or 0) + (usage.get("cache_creation_input_tokens") or 0) + cached,
            "output_tokens": usage.get("output_tokens") or 0, "cached_input": cached,
        }
        for block in content:
            if block.get("type") == "tool_use" and block.get("name") == "submit_visual_observations":
                if isinstance(block.get("input"), dict):
                    return block["input"], counts
        raise ModelError("invalid_response", usage=counts)

    def respond(self, system, tools, messages):
        body = {"model": self.model, "max_tokens": MAX_OUTPUT_TOKENS, "system": system, "tools": list(tools),
                "output_config": {"effort": self.effort}, "cache_control": {"type": "ephemeral"},
                "messages": [{"role": m["role"], "content": m["content"]["blocks"] if self._mine(m["content"]) else m["content"]}
                             for m in messages]}
        if len(tools) == 1 and tools[0]["name"] in REQUIRED_TOOLS:
            body["tool_choice"] = {"type": "tool", "name": tools[0]["name"], "disable_parallel_tool_use": True}
        reply = self._send(self.provider.url, {"x-api-key": self._key, "anthropic-version": "2026-10-21"}, body)
        if reply.get("stop_reason") == "refusal":
            console("[읽기 모델] 모델이 답을 거절함 (anthropic stop_reason=refusal)")
            raise ModelError("refused")
        if reply.get("stop_reason") == "max_tokens":
            # Cut at the output limit: a tool call at the end is incomplete (its input came back as {} and every
            # reply was answered with a format error; 2026-12-08). Nothing of a cut reply is used.
            console(f"[읽기 모델] 응답이 출력 한도({MAX_OUTPUT_TOKENS:,} 토큰)에서 잘림 (anthropic stop_reason=max_tokens)")
            raise ModelError("output_cut")
        blocks = reply.get("content") or []
        calls = tuple(ToolCall(block["id"], block["name"], block.get("input") if isinstance(block.get("input"), dict) else {})
                      for block in blocks if block.get("type") == "tool_use")
        usage = reply.get("usage") or {}
        cached = usage.get("cache_read_input_tokens") or 0
        return Reply(calls, {"provider": "anthropic", "blocks": blocks} if blocks else None, {
            "input_tokens": (usage.get("input_tokens") or 0) + (usage.get("cache_creation_input_tokens") or 0) + cached,
            "output_tokens": usage.get("output_tokens") or 0, "cached_input": cached})


class OpenAI(Driver):
    def _responses(self, body):
        return self._send(self.provider.url, {"Authorization": f"Bearer {self._key}"}, body)

    @property
    def luna_assist(self):
        return self.model == "gpt-6-luna"

    local_lookup = compact_evidence = luna_assist

    def supports_visual_read(self) -> bool:
        return True

    def read_visual_regions(self, system, prompt, images, contract, *, cancel=None):
        from base64 import b64encode
        content = [{"type": "input_text", "text": prompt}]
        for alias, png_bytes in images:
            content.append({"type": "input_text", "text": f"[이미지 영역 {alias}]"})
            content.append({"type": "input_image",
                            "image_url": f"data:image/png;base64,{b64encode(png_bytes).decode('ascii')}"})
        body = {
            "model": self.model, "instructions": system,
            "input": [{"role": "user", "content": content}],
            "store": False, "reasoning": {"effort": self.effort},
            "max_output_tokens": MAX_OUTPUT_TOKENS,
            "tools": [{"type": "function", "name": "submit_visual_observations",
                       "description": "Submit structured observations from the approved cropped regions only.",
                       "parameters": contract, "strict": False}],
            "tool_choice": {"type": "function", "name": "submit_visual_observations"},
            "parallel_tool_calls": False,
        }
        reply = self._responses(body)
        if reply.get("status") == "incomplete":
            details = reply.get("incomplete_details")
            why = details.get("reason") if isinstance(details, dict) else None
            raise ModelError("refused" if why == "content_filter" else "output_cut")
        output = reply.get("output") or []
        usage = reply.get("usage") or {}
        counts = {
            "input_tokens": usage.get("input_tokens") or 0,
            "output_tokens": usage.get("output_tokens") or 0,
            "cached_input": (usage.get("input_tokens_details") or {}).get("cached_tokens") or 0,
        }
        for item in output:
            if item.get("type") == "function_call" and item.get("name") == "submit_visual_observations":
                try:
                    parsed = json.loads(item.get("arguments") or "{}")
                except ValueError as exc:
                    raise ModelError("invalid_response", usage=counts) from exc
                if isinstance(parsed, dict):
                    return parsed, counts
        raise ModelError("invalid_response", usage=counts)

    def respond(self, system, tools, messages):
        items = []
        for message in messages:
            content = message["content"]
            if self._mine(content):
                items += content["output"]          # reasoning and function_call items, as returned
            elif (results := _results(message)) is not None and message["role"] == "user":
                for result in results:
                    text, image = _split(result["content"])
                    output = text if image is None else [{"type": "input_text", "text": text},
                                                         {"type": "input_image", "image_url": f"data:image/png;base64,{image}"}]
                    items.append({"type": "function_call_output", "call_id": result["tool_use_id"], "output": output})
            else:
                items.append({"role": message["role"], "content": content if isinstance(content, str) else "(도구 호출 없음)"})
        body = {"model": self.model, "instructions": system, "input": items, "store": False,
                "include": ["reasoning.encrypted_content"], "reasoning": {"effort": self.effort},
                "max_output_tokens": MAX_OUTPUT_TOKENS,
                "tools": [{"type": "function", "name": tool["name"], "description": tool["description"],
                           "parameters": tool["input_schema"], "strict": False} for tool in tools]}
        if len(tools) == 1 and tools[0]["name"] in REQUIRED_TOOLS:
            # The initial operation is mandatory. The answer loop can still use
            # several independent evidence tools in one subsequent response.
            body["tool_choice"] = {"type": "function", "name": tools[0]["name"]}
            body["parallel_tool_calls"] = False
            body["tools"][0]["strict"] = True
        reply = self._responses(body)
        if reply.get("status") == "incomplete":
            # Cut (max_output_tokens) or blocked (content_filter): with a reasoning item only, it used to end as "the
            # model submitted no answer" (2026-12-08). A reply without `status` is handled as before.
            details = reply.get("incomplete_details")
            why = details.get("reason") if isinstance(details, dict) else None
            console(f"[읽기 모델] 응답이 끝나지 않음 (openai status=incomplete reason={str(why)[:60]})")
            raise ModelError("refused" if why == "content_filter" else "output_cut")
        output = reply.get("output") or []
        if any(part.get("type") == "refusal" for item in output if item.get("type") == "message"
               for part in item.get("content") or []):
            raise ModelError("refused")
        calls = []
        for item in output:
            if item.get("type") == "function_call":
                try:
                    arguments = json.loads(item.get("arguments") or "{}")
                except ValueError:
                    arguments = {}
                calls.append(ToolCall(item["call_id"], item["name"], arguments if isinstance(arguments, dict) else {}))
        usage = reply.get("usage") or {}
        return Reply(tuple(calls), {"provider": self.provider.name, "output": output} if output else None, {
            "input_tokens": usage.get("input_tokens") or 0, "output_tokens": usage.get("output_tokens") or 0,
            "cached_input": (usage.get("input_tokens_details") or {}).get("cached_tokens") or 0})


class Gemini(Driver):
    """`generateContent`. A call id carries the function name, which Gemini wants again with the result:
    `<name>|<position in the turn>|<the id Gemini gave, if any>`."""

    # Finish reasons of a reply without a tool call. SAFETY, MAX_TOKENS and MALFORMED_FUNCTION_CALL were seen in
    # recorded replies; the other blocked ones are from the documentation as remembered, not seen.
    STOPPED = {"SAFETY": "refused", "RECITATION": "refused", "BLOCKLIST": "refused", "PROHIBITED_CONTENT": "refused",
               "SPII": "refused", "MAX_TOKENS": "output_cut", "MALFORMED_FUNCTION_CALL": "malformed_call"}

    def supports_visual_read(self) -> bool:
        return True

    def read_visual_regions(self, system, prompt, images, contract, *, cancel=None):
        from base64 import b64encode
        parts = [{"text": prompt}]
        for alias, png_bytes in images:
            parts.append({"text": f"[이미지 영역 {alias}]"})
            parts.append({"inlineData": {"mimeType": "image/png", "data": b64encode(png_bytes).decode("ascii")}})
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": parts}],
            "tools": [{"functionDeclarations": [{
                "name": "submit_visual_observations",
                "description": "Submit structured observations from the approved cropped regions only.",
                "parametersJsonSchema": contract,
            }]}],
            "toolConfig": {"functionCallingConfig": {"mode": "ANY", "allowedFunctionNames": ["submit_visual_observations"]}},
            "generationConfig": {"maxOutputTokens": MAX_OUTPUT_TOKENS, "thinkingConfig": {"thinkingLevel": self.effort}},
        }
        reply = self._send(self.provider.url.format(model=self.model), {"x-goog-api-key": self._key}, body)
        candidates = reply.get("candidates") or []
        if not candidates:
            blocked = (reply.get("promptFeedback") or {}).get("blockReason")
            raise ModelError("refused" if blocked else "empty_reply")
        usage = reply.get("usageMetadata") or {}
        counts = {
            "input_tokens": (usage.get("promptTokenCount") or 0) + (usage.get("toolUsePromptTokenCount") or 0),
            "output_tokens": (usage.get("candidatesTokenCount") or 0) + (usage.get("thoughtsTokenCount") or 0),
            "cached_input": usage.get("cachedContentTokenCount") or 0,
        }
        for part in (candidates[0].get("content") or {}).get("parts") or []:
            fc = part.get("functionCall")
            if isinstance(fc, dict) and fc.get("name") == "submit_visual_observations" and isinstance(fc.get("args"), dict):
                return fc["args"], counts
        finish = candidates[0].get("finishReason")
        if isinstance(finish, str) and finish in self.STOPPED:
            raise ModelError(self.STOPPED[finish], usage=counts)
        raise ModelError("invalid_response", usage=counts)

    def respond(self, system, tools, messages):
        contents = []
        for message in messages:
            content = message["content"]
            if self._mine(content):
                contents.append(content["content"])  # the model's content with its thought signatures, as returned
            elif (results := _results(message)) is not None and message["role"] == "user":
                parts = []
                for result in results:
                    name, _, given = result["tool_use_id"].split("|", 2)
                    text, image = _split(result["content"])
                    response = {"name": name, "response": {"result": text}}
                    if given:
                        response["id"] = given
                    if image is not None:
                        response["response"]["picture"] = {"$ref": "page.png"}
                        response["parts"] = [{"inlineData": {"displayName": "page.png", "mimeType": "image/png", "data": image}}]
                    parts.append({"functionResponse": response})
                contents.append({"role": "user", "parts": parts})
            else:
                contents.append({"role": "user" if message["role"] == "user" else "model",
                                 "parts": [{"text": content if isinstance(content, str) else "(도구 호출 없음)"}]})
        body = {"systemInstruction": {"parts": [{"text": system}]}, "contents": contents,
                "tools": [{"functionDeclarations": [{"name": tool["name"], "description": tool["description"],
                                                     "parametersJsonSchema": tool["input_schema"]} for tool in tools]}],
                # thinkingLevel: generateContent v1beta, as documented on 2026-12-08 for Gemini 3 and later
                # (low/medium/high; Flash-Lite defaults to "minimal" when it is left out).
                "generationConfig": {"maxOutputTokens": MAX_OUTPUT_TOKENS,
                                     "thinkingConfig": {"thinkingLevel": self.effort}}}
        if len(tools) == 1 and tools[0]["name"] in REQUIRED_TOOLS:
            body["toolConfig"] = {"functionCallingConfig": {"mode": "ANY", "allowedFunctionNames": [tools[0]["name"]]}}
        reply = self._send(self.provider.url.format(model=self.model), {"x-goog-api-key": self._key}, body)
        candidates = reply.get("candidates") or []
        if not candidates:
            blocked = (reply.get("promptFeedback") or {}).get("blockReason")
            console(f"[읽기 모델] 응답에 후보가 없음 (gemini blockReason={str(blocked)[:60]})")
            raise ModelError("refused" if blocked else "empty_reply")
        content = candidates[0].get("content") or {}
        parts = content.get("parts") or []
        calls = tuple(ToolCall(f"{part['functionCall']['name']}|{index}|{part['functionCall'].get('id') or ''}",
                               part["functionCall"]["name"],
                               part["functionCall"].get("args") if isinstance(part["functionCall"].get("args"), dict) else {})
                      for index, part in enumerate(parts) if "functionCall" in part)
        finish = candidates[0].get("finishReason")
        if not calls and isinstance(finish, str) and finish in self.STOPPED:
            # No tool call and a finish reason that says why (2026-12-08: these ended as "the model submitted no
            # answer", which reads as "not in the reports"). A reply that carries a call is used as before.
            console(f"[읽기 모델] 응답이 막히거나 잘림 (gemini finishReason={finish})")
            raise ModelError(self.STOPPED[finish])
        usage = reply.get("usageMetadata") or {}
        return Reply(calls, {"provider": "gemini", "content": {"role": "model", "parts": parts}} if parts else None, {
            "input_tokens": (usage.get("promptTokenCount") or 0) + (usage.get("toolUsePromptTokenCount") or 0),
            "output_tokens": (usage.get("candidatesTokenCount") or 0) + (usage.get("thoughtsTokenCount") or 0),
            "cached_input": usage.get("cachedContentTokenCount") or 0})


OLLAMA_PORT = 11434          # where the Ollama program listens unless its own settings say otherwise
OLLAMA_CONTEXT = 32_768      # tokens of conversation the model is loaded with; Ollama cuts older turns beyond it
OLLAMA_OUTPUT = 4_096        # tokens one reply may take
OLLAMA_TIMEOUT = 300.0       # one reply of a small model on a PC, the first one including loading it
OLLAMA_REPLY_BYTES = 8_000_000


def ollama_call(port: int, path: str, body: dict | None = None, timeout: float = OLLAMA_TIMEOUT) -> dict:
    """One request to the Ollama program on this PC: GET without a body, POST with one.

    The host is 127.0.0.1 and nothing else, and `http.client` connects to it directly, so a proxy setting of the
    machine cannot carry the request elsewhere. Errors keep a status only, never Ollama's text.
    """
    connection = HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        if body is None:
            connection.request("GET", path)
        else:
            connection.request("POST", path, json.dumps(body, ensure_ascii=False).encode("utf-8"),
                               {"Content-Type": "application/json"})
        reply = connection.getresponse()
        data = reply.read(OLLAMA_REPLY_BYTES)
        if reply.status != 200:
            raise ModelError({400: "bad_request", 404: "model_not_found"}.get(
                reply.status, "provider_error" if reply.status >= 500 else "http_error"), reply.status)
        payload = json.loads(data.decode("utf-8"))
        if not isinstance(payload, dict):
            raise ModelError("unreadable_reply")
        return payload
    except TimeoutError:
        raise ModelError("timed_out") from None
    except (OSError, HTTPException):
        raise ModelError("connection_failed") from None
    except ValueError:
        raise ModelError("unreadable_reply") from None
    finally:
        connection.close()


def _remote(row: dict) -> bool:
    """Whether Ollama runs this model on another host: it lists such models beside the ones stored here."""
    details = row.get("details") if isinstance(row.get("details"), dict) else {}
    if any(entry.get("remote_host") or entry.get("remote_model") for entry in (row, details)):
        return True
    for field in ("name", "model"):
        name = str(row.get(field) or "").strip().lower()
        if name.endswith(("-cloud", ":cloud")) or "-cloud:" in name or ":cloud-" in name:
            return True
    return False


def _local_models(port, call):
    rows = call(port, "/api/tags", None, 5.0).get("models")
    if not isinstance(rows, (list, tuple)):
        raise ModelError("unreadable_reply")
    for row in rows:
        if not isinstance(row, dict) or _remote(row):
            continue
        name = row.get("name") or row.get("model")
        if isinstance(name, str) and name:
            yield {**row, "name": name}


def _ollama_profile(row, details):
    """Read declared capabilities, never infer vision or tools from a model family or its size."""
    abilities = details.get("capabilities", row.get("capabilities"))
    capabilities = {v.lower() for v in abilities if isinstance(v, str)} if isinstance(abilities, list) else set()
    if "embedding" in capabilities and "completion" not in capabilities:
        capabilities.clear()  # Even an image embedder cannot produce a structured answer.
    info = details.get("model_info")
    context = OLLAMA_CONTEXT
    if isinstance(info, dict):
        length = info.get(f"{info.get('general.architecture')}.context_length")
        if type(length) is int and length > 0:
            context = min(context, length)
    # Avoid sending a boolean to models which accept only named thinking levels.
    thinking = details.get("thinking")
    values = thinking.get("values") if isinstance(thinking, dict) else None
    think = None
    levels = ()
    if "thinking" in capabilities and isinstance(values, list):
        if any(v is False for v in values):
            think = False
            if any(v is True for v in values):
                levels = ("off", "on")
        elif "low" in values:
            think = "low"
            levels = tuple(v for v in ("low", "medium", "high", "xhigh") if v in values)
    return {"tools": "tools" in capabilities, "vision": "vision" in capabilities,
            "context": context, "think": think, "thinking_levels": levels}


def ollama_models(port: int = OLLAMA_PORT, call: Callable[..., dict] = ollama_call) -> dict:
    """List local models, including ones with only a subset of the reader capabilities."""
    try:
        version = call(port, "/api/version", None, 5.0).get("version")
        rows = list(_local_models(port, call))
    except ModelError:
        return {"running": False, "version": None, "models": []}
    models = []
    for row in rows:
        info = {}
        if not isinstance(row.get("capabilities"), list) or not row["capabilities"]:
            try:
                info = call(port, "/api/show", {"model": row["name"]}, 5.0)
            except ModelError:
                continue
            if _remote(info):
                continue
        details = row.get("details") if isinstance(row.get("details"), dict) else {}
        profile = _ollama_profile(row, info)
        models.append({"name": row["name"], "digest": str(row.get("digest") or ""), "size": row.get("size") or 0,
                       "parameters": details.get("parameter_size"), "tools": profile["tools"], "vision": profile["vision"]})
    return {"running": True, "version": version if isinstance(version, str) else None, "models": models}


class Ollama:
    """One local model. Chat uses native tools, explicit image analysis uses a JSON schema."""

    provider = "ollama"
    external = False
    scan_batch_size = 1  # Works with single-image models and keeps page numbers unambiguous.

    def __init__(self, model: str, digest: str = "", port: int = OLLAMA_PORT, call: Callable[..., dict] = ollama_call,
                 context: int = OLLAMA_CONTEXT, *, tools: bool = True, vision: bool = False, think=None,
                 thinking_levels=()):
        if not model:
            raise ValueError("Ollama 모델 이름이 없습니다")
        self.model, self.digest, self.port, self.context, self._call = model, digest, port, context, call
        self.name = f"ollama:{model}"
        self.supports_tools, self.images, self.think = tools, vision, think
        self.thinking_levels = thinking_levels

    def __repr__(self):
        return f"<reader model {self.name}>"

    def supports_visual_read(self) -> bool:
        return self.images

    def supports_hybrid_images(self) -> bool:
        return self.images and self.supports_tools

    def _chat(self, turns, *, cancel=None, **extra):
        if cancel and cancel():
            raise ModelError("cancelled")
        if _remote({"name": self.model}) or (not self.digest and self._call is ollama_call):
            raise ModelError("model_not_found")
        if self.digest:
            # Names are mutable. A removed, replaced or cloud-backed tag needs a fresh connection.
            current = next((r for r in _local_models(self.port, self._call) if r["name"] == self.model), None)
            if current is None or current.get("digest") != self.digest:
                raise ModelError("model_not_found")
        body = {"model": self.model, "messages": turns, "stream": False, **extra,
                "options": {"num_ctx": self.context, "num_predict": min(OLLAMA_OUTPUT, max(1, self.context // 2)),
                            "temperature": 0}}
        if self.think is not None:
            body["think"] = self.think
        if cancel and cancel():
            raise ModelError("cancelled")
        reply = self._call(self.port, "/api/chat", body)
        if cancel and cancel():
            raise ModelError("cancelled")
        if reply.get("error"):
            raise ModelError("provider_error")

        def count(key):
            value = reply.get(key)
            return value if type(value) is int and value >= 0 else 0

        usage = {"input_tokens": count("prompt_eval_count"), "output_tokens": count("eval_count"),
                 "cached_input": count("prompt_eval_cached_count")}
        if usage["input_tokens"] + usage["output_tokens"] >= self.context:
            raise ModelError("context_full", usage=usage)
        if reply.get("done_reason") == "length":
            raise ModelError("output_cut", usage=usage)
        message = reply.get("message")
        if reply.get("done") is False or not isinstance(message, dict):
            raise ModelError("unreadable_reply", usage=usage)
        return message, usage

    def read_visual_regions(self, system, prompt, images, contract, *, cancel=None):
        if not self.images:
            raise ModelError("visual_read_unsupported")
        if cancel and cancel():
            raise ModelError("cancelled")
        if not images:
            raise ModelError("bad_request")
        aliases = ", ".join(alias for alias, _ in images)
        turns = [{"role": "system", "content": system},
                 {"role": "user", "content": f"{prompt}\n첨부 이미지 순서: {aliases}. 지정한 JSON 형식으로만 답하세요.",
                  "images": [b64encode(data).decode("ascii") for _, data in images]}]
        message, usage = self._chat(turns, format=contract, cancel=cancel)
        try:
            result = json.loads(message.get("content"))
        except (ValueError, TypeError):
            raise ModelError("invalid_response", usage=usage) from None
        if not isinstance(result, dict) or any(key not in result for key in contract.get("required", ())):
            raise ModelError("invalid_response", usage=usage)
        for key, spec in contract.get("properties", {}).items():
            if key in result and spec.get("type") == "array":
                values = result[key]
                if not isinstance(values, list) or len(values) < spec.get("minItems", 0):
                    raise ModelError("invalid_response", usage=usage)
        return result, usage

    def respond(self, system, tools, messages):
        if tools and not self.supports_tools:
            raise ModelError("ollama_model_without_tools")
        turns = [{"role": "system", "content": system}]
        for message in messages:
            content = message["content"]
            if isinstance(content, dict) and content.get("provider") == "ollama":
                turns.append(content["message"])
            elif (results := _results(message)) is not None and message["role"] == "user":
                pictures = []
                for result in results:
                    name, _, given = result["tool_use_id"].split("|", 2)
                    blocks = result["content"]
                    text, _ = _split(blocks)
                    turn = {"role": "tool", "tool_name": name, "content": text}
                    if given:
                        turn["tool_call_id"] = given
                    turns.append(turn)
                    if isinstance(blocks, list):
                        for block in blocks:
                            if block.get("type") == "image":
                                if not self.images:
                                    raise ModelError("visual_read_unsupported")
                                pictures.append((block.get("ref") or name, block["source"]["data"]))
                # Preserve the adjacent tool replies even with templates that only render images on user turns.
                if pictures:
                    turns.append({"role": "user", "content": "도구 결과 이미지 순서: " + ", ".join(p[0] for p in pictures),
                                  "images": [p[1] for p in pictures]})
            else:
                turns.append({"role": message["role"], "content": content if isinstance(content, str) else "(도구 호출 없음)"})
        functions = [{"type": "function", "function": {"name": tool["name"], "description": tool["description"],
                                                      "parameters": tool["input_schema"]}} for tool in tools]
        message, usage = self._chat(turns, **({"tools": functions} if functions else {}))
        # Some local templates return the sole tool's argument object as plain JSON.
        # Keep the normal tool validation and citation checks; never infer a tool from prose.
        if not message.get("tool_calls") and len(tools) == 1 and tools[0]["name"] in ("plan_question", "submit_answer"):
            tool = tools[0]
            try:
                args = json.loads(message.get("content") or "")
            except (TypeError, ValueError):
                args = None
            if isinstance(args, dict) and args.keys() == set(tool["input_schema"]["required"]):
                function = {"name": tool["name"], "arguments": args}
                message = dict(message, content="", tool_calls=[{"function": function}])
        calls = []
        for index, item in enumerate(message.get("tool_calls") or []):
            function = item.get("function") if isinstance(item, dict) and isinstance(item.get("function"), dict) else {}
            arguments = function.get("arguments")
            if isinstance(arguments, str):
                try:
                    arguments = json.loads(arguments)
                except ValueError:
                    arguments = {}
            if function.get("name"):
                calls.append(ToolCall(f"{function['name']}|{index}|{item.get('id') or ''}", function["name"],
                                      arguments if isinstance(arguments, dict) else {}))
        kept = message.get("content") or message.get("tool_calls") or message.get("thinking")
        if not kept:
            raise ModelError("empty_reply", usage=usage)
        return Reply(tuple(calls), {"provider": "ollama", "message": message}, usage)


def ollama_driver(model: str, port: int = OLLAMA_PORT, call: Callable[..., dict] = ollama_call) -> Ollama:
    """Resolve the selected local tag again on the server. Never trust flags supplied by the UI."""
    try:
        row = next((r for r in _local_models(port, call) if r["name"] == model), None)
    except ModelError:
        raise ValueError("ollama_not_running") from None
    if row is None or not isinstance(row.get("digest"), str) or not row["digest"]:
        raise ValueError("ollama_model_missing")
    try:
        info = call(port, "/api/show", {"model": model}, 5.0)
    except ModelError:
        raise ValueError("ollama_model_missing") from None
    if _remote(info) or info.get("error"):
        raise ValueError("ollama_model_missing")
    profile = _ollama_profile(row, info)
    if not profile["tools"] and not profile["vision"]:
        raise ValueError("ollama_model_without_tools")
    return Ollama(model, row["digest"], port, call, **profile)


DRIVERS = {"anthropic": Anthropic, "openai": OpenAI, "gemini": Gemini}


def with_key(choice: str, key: str, model: str | None = None, effort: str = "low",
             send: Callable[[str, dict, dict], dict] = post) -> Driver:
    """The driver for one of the three companies with a key that was handed over directly (the start page)."""
    if choice not in PROVIDERS:
        raise ValueError("회사는 anthropic, openai, gemini 중 하나입니다")
    return DRIVERS[choice](PROVIDERS[choice], key, model, effort, send)


def from_environment(choice: str = "auto", model: str | None = None, effort: str = "low", environ=None,
                     send: Callable[[str, dict, dict], dict] = post) -> Driver:
    """The driver for the company whose key the operator has set.

    `choice` names the company, or "auto" takes the one company whose key is present. With "auto", no key or keys of
    several companies is an error that names the variables, so that text is never sent to a company by accident.
    """
    environ = os.environ if environ is None else environ
    if choice == "auto":
        present = [name for name, provider in PROVIDERS.items() if environ.get(provider.key_variable)]
        if len(present) != 1:
            names = ", ".join(provider.key_variable for provider in PROVIDERS.values())
            raise ValueError(f"키가 하나만 있어야 합니다({names} 중 {len(present)}개 설정됨). --reader-provider로 회사를 지정하세요."
                             if present else f"API 키가 없습니다. {names} 중 하나를 환경 변수로 설정하세요.")
        choice = present[0]
    if choice not in PROVIDERS:
        raise ValueError("회사는 anthropic, openai, gemini 중 하나입니다")
    provider = PROVIDERS[choice]
    key = environ.get(provider.key_variable)
    if not key:
        raise ValueError(f"{provider.key_variable} 환경 변수가 설정되지 않았습니다")
    return DRIVERS[choice](provider, key, model, effort, send)
