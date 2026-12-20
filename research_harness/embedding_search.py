"""Per-request choice of search signals. Indexing always uses the server's own models."""
from contextlib import contextmanager
from contextvars import ContextVar
import os

from . import dense


_enabled = ContextVar("embedding_search", default=True)


@contextmanager
def preference(use_embeddings: bool):
    token = _enabled.set(use_embeddings)
    try:
        yield
    finally:
        _enabled.reset(token)


def enabled():
    return _enabled.get()


def fusion():
    return dense.active() if enabled() else None


def kure_model():
    from . import kure
    return os.environ.get(kure.MODEL_ENV) if enabled() else None
