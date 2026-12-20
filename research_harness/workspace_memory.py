"""Request-local routing to an authenticated workspace's in-memory stores."""

from contextlib import contextmanager
from contextvars import ContextVar
import os
from pathlib import Path
from threading import Lock


_current = ContextVar("workspace_memory", default=None)


def windows_disk_path(directory, *, recursive=False):
    """A short root can contain long upload paths when traversing a whole workspace."""
    name = str(directory)
    if os.name != "nt" or name.startswith("\\\\?\\") or (not recursive and len(name) < 180):
        return directory
    name = os.path.abspath(name)
    if name.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + name[2:])
    return Path("\\\\?\\" + name)


class WorkspaceMemory:
    def __init__(self, byte_limits=None):
        self.byte_limits = byte_limits or {}
        self._stores = {}
        self._lock = Lock()

    @contextmanager
    def active(self):
        token = _current.set(self)
        try:
            yield
        finally:
            _current.reset(token)

    def get(self, key, factory):
        with self._lock:
            if key not in self._stores:
                self._stores[key] = factory()
            return self._stores[key]


def store(key, default, factory):
    workspace = _current.get()
    return default if workspace is None else workspace.get(key, factory)


def limit_sqlite(db, key):
    workspace = _current.get()
    limit = workspace.byte_limits.get(key) if workspace is not None else None
    if limit is not None:
        page_size = db.execute("PRAGMA page_size").fetchone()[0]
        db.execute(f"PRAGMA max_page_count={limit // page_size}")
