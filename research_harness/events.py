"""Metadata-only local stage events."""

from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
from threading import Lock
from time import perf_counter
from uuid import uuid4

from .contracts import Failure


# One writer at a time in this process (2026-12-08): the web server is threaded and makes a new `Events` per request,
# and unlocked appends to one file lost and broke lines (8 threads x 400 events: 471 lost, 2 broken).
_WRITE = Lock()
# A log at least this large is renamed to `<name>.<UTC time>.jsonl` beside it before the next line, which starts a new
# file under the same name (2026-12-09: the log only grew). Nothing is deleted; old parts are kept as records.
MAX_BYTES = 50 * 1024 * 1024


def _rotate(path: Path) -> None:
    try:
        if path.stat().st_size < MAX_BYTES:
            return
    except OSError:
        return   # no log yet
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    try:
        path.rename(path.with_name(f"{path.stem}.{stamp}{path.suffix}"))
    except OSError:
        pass   # another program holds it open: this line goes to the same file, the next one tries again


class EventWriteFailed(OSError):
    """The event log could not be written. An OSError, so existing handlers apply; they name this cause (2026-12-08)."""


class Events:
    def __init__(self, path: Path | None):
        self.path = path
        self.operation_id = uuid4().hex

    def emit(self, stage, status, seconds, fields):
        if self.path is None:
            return
        event = {"operation_id": self.operation_id, "time_utc": datetime.now(timezone.utc).isoformat(),
                 "stage": stage, "status": status, "duration_seconds": seconds, **fields}
        line = json.dumps(event, ensure_ascii=False) + "\n"
        try:
            with _WRITE:
                _rotate(self.path)
                with self.path.open("a", encoding="utf-8") as file:
                    file.write(line)
        except OSError as error:
            raise EventWriteFailed(*error.args) from error

    @contextmanager
    def stage(self, name):
        start = perf_counter()
        meta = {}
        try:
            yield meta
        except Exception as error:
            code = error.code if isinstance(error, Failure) else type(error).__name__
            self.emit(name, "failed", perf_counter() - start, {"error": code})
            raise
        else:
            self.emit(name, "ok", perf_counter() - start, meta)
