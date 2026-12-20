"""Workspace-local label vectors. Only exact authorized text keys are read."""
from array import array
from contextlib import closing
from hashlib import sha256
import sqlite3

from . import dense


def _key(model, text):
    return sha256(("tag-v1\0" + model.identity + "\0" + text).encode()).digest()


def _open(path):
    # Share the workspace vector-file quota and lifecycle with the page index.
    # Page lookups and backup use the separate vectors table.
    db = dense._connect(path, write=True, timeout=1)
    try:
        db.execute("CREATE TABLE IF NOT EXISTS topic_vectors "
                   "(key BLOB PRIMARY KEY, value BLOB NOT NULL)")
    except Exception:
        db.close()
        raise
    return db


def read(path, model, labels):
    # Called in blocks of at most 512 labels.
    keys = {_key(model, label): label for label in labels}
    if not keys:
        return {}
    dimension = getattr(model, "backup_dimension", None)
    result = {}
    try:
        with closing(_open(path)) as db:
            marks = ",".join("?" for _ in keys)
            for key, blob in db.execute(f"SELECT key,value FROM topic_vectors WHERE key IN ({marks})", tuple(keys)):
                if not blob or len(blob) % 4 or (dimension and len(blob) != 4 * dimension):
                    continue
                result[keys[key]] = array("f", blob)
    except (OSError, sqlite3.Error):
        return {}
    return result


def write(path, model, labels, vectors):
    try:
        with closing(_open(path)) as db, db:
            db.executemany("INSERT OR REPLACE INTO topic_vectors VALUES (?,?)",
                           ((_key(model, name), vectors[name].tobytes()) for name in labels if name in vectors))
    except (OSError, sqlite3.Error):
        # A full or busy cache must not disable lexical or in-memory review.
        return
