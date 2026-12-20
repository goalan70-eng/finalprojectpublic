"""Isolated ChatGPT subscription transport for local use."""
from contextlib import contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time


EXE = Path.home() / "AppData/Local/Programs/OpenAI/Codex/bin/codex.exe"
MODEL = "gpt-6-luna"
EFFORT = "low"
CALL_SECONDS_BY_EFFORT = {"low": 75, "medium": 90, "high": 120, "xhigh": 180}
STALE_VISUAL_SECONDS = 3600
VISUAL_TMP_PREFIX = "akasha-vread-"
_VISUAL_ATTACHMENT_SUPPORT: bool | None = None


class InterruptedResponse(RuntimeError):
    """The CLI produced no terminal usage event."""


class CancelledResponse(InterruptedResponse):
    """The caller withdrew this request. Never retry it."""


class SubscriptionFailure(RuntimeError):
    """Rejected response with optional terminal usage, without a retry signal."""

    def __init__(self, message, usage=None):
        super().__init__(message)
        self.usage = usage


DISABLED = (
    "shell_tool incremental_exec_tools incremental_tools view_image apps plugins browser_use_external "
    "image_generation multi_agent multi_agent_v2 skill_search memories"
).split()


def supports_visual_attachments() -> bool:
    """Verify locally whether the installed Codex CLI supports `-i` / `--image` attachments.

    Never sends a network or model request; treats missing or inaccessible binaries as unsupported.
    """
    global _VISUAL_ATTACHMENT_SUPPORT
    if _VISUAL_ATTACHMENT_SUPPORT is not None:
        return _VISUAL_ATTACHMENT_SUPPORT
    try:
        if not EXE.is_file():
            _VISUAL_ATTACHMENT_SUPPORT = False
            return False
        run = subprocess.run(
            [str(EXE), "exec", "--help"],
            capture_output=True, encoding="utf8", errors="replace", timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        help_text = (run.stdout or "") + "\n" + (run.stderr or "")
        _VISUAL_ATTACHMENT_SUPPORT = (run.returncode == 0 and ("--image" in help_text or "-i," in help_text))
    except (OSError, subprocess.SubprocessError):
        _VISUAL_ATTACHMENT_SUPPORT = False
    return _VISUAL_ATTACHMENT_SUPPORT


def _cleanup_stale_visual_dirs(max_age: float = STALE_VISUAL_SECONDS, limit: int = 16) -> None:
    """Bounded cleanup of orphaned private crop directories left by hard crashes."""
    base = Path(tempfile.gettempdir())
    cutoff = time.time() - max_age
    cleaned = 0
    try:
        for entry in base.iterdir():
            if cleaned >= limit:
                break
            if not entry.name.startswith(VISUAL_TMP_PREFIX) or entry.is_symlink() or not entry.is_dir():
                continue
            try:
                if entry.stat().st_mtime < cutoff:
                    shutil.rmtree(entry, ignore_errors=True)
                    cleaned += 1
            except OSError:
                continue
    except OSError:
        return


def _parse_events(stdout: str, returncode: int, *, tag_only: bool = False):
    # Retain accounting even when the CLI or its JSON contract fails. Do
    # not expose stream contents or infer usage from an incomplete turn.
    events = []
    malformed = False
    for line in stdout.splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except ValueError:
            if not tag_only and not returncode:
                raise
            malformed = True
            continue
        if isinstance(event, dict):
            events.append(event)
        else:
            malformed = True
    usage = [e.get("usage") for e in events if e.get("type") == "turn.completed"]
    measured = usage[0] if len(usage) == 1 and isinstance(usage[0], dict) else None
    if returncode:
        raise SubscriptionFailure("Subscription failed", measured)
    items = [e.get("item") for e in events if e.get("type") in {"item.started", "item.completed"}]
    if (malformed or sum(e.get("type") == "turn.started" for e in events) != 1
            or any(e.get("type") in {"turn.failed", "error"} for e in events)
            or any(not isinstance(item, dict) or item.get("type") not in {"agent_message", "reasoning"}
                   for item in items)):
        raise SubscriptionFailure("Unexpected subscription response", measured)
    messages = [e["item"].get("text") for e in events if e.get("type") == "item.completed"
                and e["item"].get("type") == "agent_message"]
    if not usage:
        raise InterruptedResponse("Incomplete subscription response")
    if not messages or not isinstance(messages[-1], str) or measured is None:
        raise SubscriptionFailure("Incomplete subscription response", measured)
    try:
        return json.loads(messages[-1]), measured
    except ValueError:
        if not tag_only:
            raise
        raise SubscriptionFailure("Invalid structured reply", measured) from None


def login_options():
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        "PATH", "PATHEXT", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "HOMEDRIVE", "HOMEPATH",
        "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PROGRAMDATA", "PROGRAMFILES", "COMSPEC"}}
    opts = dict(env=env, capture_output=True, encoding="utf8", errors="replace",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    login = subprocess.run([str(EXE), "-c", "forced_login_method=chatgpt", "login", "status"],
                           timeout=15, **opts)
    if login.returncode or "Logged in using ChatGPT" not in login.stdout + login.stderr:
        raise RuntimeError("Subscription unavailable")
    return opts


# Scope the experimental flags to the isolated process. No host skill is
# available to these report readers, so its description is unnecessary.
REPORT_OPTIONS = (
    "-c", "features.skip_host_skill_discovery=true",
    "-c", "features.omit_skill_descriptions=true",
    "-c", "suppress_unstable_features_warning=true",
)


_reader_cancel = ContextVar("luna_reader_cancel", default=None)
_reader_effort = ContextVar("luna_reader_effort", default=None)
_tag_effort = ContextVar("luna_tag_effort", default=None)


@contextmanager
def tag_request(effort):
    """A shared worker may serve different workspaces on successive jobs."""
    token = _tag_effort.set(effort)
    try:
        yield
    finally:
        _tag_effort.reset(token)


def current_effort():
    return _reader_effort.get() or EFFORT


def call_seconds(effort=None):
    """Limit one subscription invocation, independently of the question budget."""
    level = current_effort() if effort is None else effort
    if level not in CALL_SECONDS_BY_EFFORT:
        raise ValueError("Unsupported Luna reasoning effort")
    return CALL_SECONDS_BY_EFFORT[level]


@contextmanager
def reading_request(cancel, effort=None):
    """Scope cancellation and effort to this question's text and image calls."""
    token = _reader_cancel.set(cancel if cancel is not None else (lambda: False))
    level = _reader_effort.set(effort)
    try:
        yield
    finally:
        _reader_effort.reset(level)
        _reader_cancel.reset(token)


def structured(system, prompt, contract, *, tag_only=False):
    cancel = _reader_cancel.get() if not tag_only else None
    effort = _tag_effort.get() or (EFFORT if tag_only else current_effort())
    timeout = call_seconds(effort)
    opts = login_options()
    with tempfile.TemporaryDirectory(prefix="akasha-luna-") as tmp:
        tmp = Path(tmp)
        schema = tmp / "result.json"
        schema.write_text(json.dumps(contract), encoding="utf8")
        guide = tmp / "system.md"
        guide.write_text(system, encoding="utf8")
        cmd = [
            str(EXE), "-a", "never", "exec", "--ignore-user-config", "--ignore-rules",
            "--ephemeral", "-s", "read-only", "--skip-git-repo-check",
            *(p for flag in DISABLED for p in ("--disable", flag)),
            *(REPORT_OPTIONS if tag_only or cancel is not None else ()),
            "-c", "web_search=disabled", "-c", "forced_login_method=chatgpt",
            "-c", "model_reasoning_effort=" + effort, "--model", MODEL, "--json",
            "-c", "model_instructions_file=" + json.dumps(guide.as_posix()),
            "--output-schema", str(schema), "--cd", str(tmp), "-",
        ]
        if cancel is not None:
            return _run_reader(cmd, tmp, prompt, opts, cancel, timeout)
        run = subprocess.run(cmd, cwd=tmp, input=prompt, timeout=timeout, **opts)
    return _parse_events(run.stdout, run.returncode, tag_only=tag_only)


def structured_visual(system, prompt, contract, images, *, cancel=None):
    """Send approved cropped PNG bytes via private temp files with opaque names and strict cleanup.

    `images` is a sequence of `(alias, png_bytes)` pairs (at most 2 regions). Never places
    credentials, source text, or image bytes on the command line.
    """
    if not images or len(images) > 2:
        raise ValueError("Expected 1 or 2 cropped images")
    effort = current_effort()
    timeout = call_seconds(effort)
    if not supports_visual_attachments():
        raise RuntimeError("Visual attachments unsupported")
    _cleanup_stale_visual_dirs()
    opts = login_options()
    tmp_path = Path(tempfile.mkdtemp(prefix=VISUAL_TMP_PREFIX))
    if os.name == "posix":
        try:
            os.chmod(tmp_path, 0o700)
        except OSError:
            pass
    try:
        schema = tmp_path / "result.json"
        schema.write_text(json.dumps(contract), encoding="utf8")
        guide = tmp_path / "system.md"
        guide.write_text(system, encoding="utf8")
        image_flags = []
        for idx, (_alias, png_bytes) in enumerate(images, start=1):
            if not isinstance(png_bytes, (bytes, bytearray)) or not png_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
                raise ValueError("Invalid PNG payload")
            img_path = tmp_path / f"r{idx}.png"
            img_path.write_bytes(bytes(png_bytes))
            image_flags.extend(("-i", str(img_path)))
        cmd = [
            str(EXE), "-a", "never", "exec", "--ignore-user-config", "--ignore-rules",
            "--ephemeral", "-s", "read-only", "--skip-git-repo-check",
            *(p for flag in DISABLED for p in ("--disable", flag)),
            *REPORT_OPTIONS,
            "-c", "web_search=disabled", "-c", "forced_login_method=chatgpt",
            "-c", "model_reasoning_effort=" + effort, "--model", MODEL, "--json",
            "-c", "model_instructions_file=" + json.dumps(guide.as_posix()),
            "--output-schema", str(schema),
            *image_flags,
            "--cd", str(tmp_path), "-",
        ]
        return _run_reader(cmd, tmp_path, prompt, opts, cancel if cancel is not None else _reader_cancel.get(), timeout)
    finally:
        shutil.rmtree(tmp_path, ignore_errors=True)


def _run_reader(cmd, tmp_path, prompt, opts, cancel, timeout):
    if cancel and cancel():
        raise CancelledResponse("Cancelled report request")
    proc = None
    try:
        popen_opts = {k: v for k, v in opts.items() if k != "capture_output"}
        proc = subprocess.Popen(
            cmd, cwd=tmp_path, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **popen_opts
        )
        deadline = time.monotonic() + timeout
        stdout = ""
        stderr = ""
        sent = False
        while True:
            if cancel and cancel():
                proc.kill()
                try:
                    proc.communicate(timeout=5)
                except subprocess.SubprocessError:
                    pass
                raise CancelledResponse("Cancelled report request")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                proc.kill()
                try:
                    proc.communicate(timeout=5)
                except subprocess.SubprocessError:
                    pass
                raise subprocess.TimeoutExpired(cmd, timeout)
            try:
                stdout, stderr = proc.communicate(
                    input=prompt if not sent else None,
                    timeout=min(remaining, 0.25) if cancel else remaining,
                )
                break
            except subprocess.TimeoutExpired:
                sent = True
                continue
        return _parse_events(stdout or "", proc.returncode, tag_only=False)
    finally:
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
                proc.wait(timeout=5)
            except (OSError, subprocess.SubprocessError):
                pass
