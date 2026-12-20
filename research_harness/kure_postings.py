"""Optional, offline-built inverted lists for a fixed large KURE selection.

Keep them in the same SQLite transaction domain as the source vectors. No file of
a wider selection is opened or filtered to answer a narrower authorized request.
"""
from hashlib import sha256
from itertools import batched
import struct

from . import dense
from .kure_pages import page_blobs, unpack

BLOCK_BYTES = 32 * 1024 * 1024
HEADER = struct.Struct("<II")
ADDRESS = struct.Struct("<Ii")


def _signature(identity, revision, keys):
    return sha256((identity + "|" + revision + "|" + "".join(sorted(keys))).encode()).hexdigest()


def matching(db, identity, revision, keys, budget):
    row = db.execute("SELECT value FROM meta WHERE name='posting_scope'").fetchone()
    if not row or not revision:
        return None
    signature, size = row[0].split(":")
    if int(size) > budget and signature == _signature(identity, revision, keys):
        return signature
    return None


def _groups(db, keys):
    group, size = [], 0
    for batch in batched(keys, dense.LOOKUP_CHUNK):
        marks = ",".join("?" * len(batch))
        sizes = dict(db.execute(f"SELECT key,length(vector) FROM vectors WHERE key IN ({marks})", batch))
        for key in batch:
            if key not in sizes:
                raise ValueError("Incomplete KURE posting source")
            if group and size + sizes[key] > BLOCK_BYTES:
                yield group
                group, size = [], 0
            group.append(key)
            size += sizes[key]
    if group:
        yield group


def _digest(signature, block, term, data):
    digest = sha256(signature.encode() + ADDRESS.pack(block, term))
    digest.update(data)
    return digest.digest()


def _records(signature, block, matrix, offsets):
    import numpy as np

    columns = matrix.tocsc()
    width = columns.shape[1]
    data = HEADER.pack(width, len(offsets)) + offsets.astype("<i8", copy=False).tobytes()
    yield block, -1, _digest(signature, block, -1, data) + data
    # Exactly one record per vocabulary ID, including the empty lists. A missing
    # record is corruption, not an implicit zero that could change the ranking.
    positions = memoryview(columns.indices.astype("<i4", copy=False)).cast("B")
    weights = memoryview(columns.data.astype("<f4", copy=False)).cast("B")
    pointers = columns.indptr.astype("<i8") * 4
    for term in range(width):
        a, b = pointers[term:term+2]
        data = bytes(positions[a:b]) + bytes(weights[a:b])
        yield block, term, _digest(signature, block, term, data) + data


def build(db, identity, keys):
    """Called only by the offline CLI, with an exclusive writer transaction."""

    if not keys or dense._identity(db) != identity:
        raise ValueError("KURE posting identity mismatch")
    revision, = db.execute("SELECT value FROM meta WHERE name='revision'").fetchone()
    signature = _signature(identity, revision, keys)
    db.execute("CREATE TABLE IF NOT EXISTS kure_postings (block INTEGER, term INTEGER, payload BLOB NOT NULL,"
               "PRIMARY KEY(block,term)) WITHOUT ROWID")
    # Updates, withdrawals and REPLACE invalidate all derived postings atomically.
    db.execute("""CREATE TRIGGER IF NOT EXISTS kure_clear_postings AFTER UPDATE OF value ON meta
                  WHEN NEW.name='revision' AND EXISTS(SELECT 1 FROM meta WHERE name='posting_scope')
                  BEGIN DELETE FROM kure_postings; DELETE FROM meta WHERE name='posting_scope'; END""")
    db.execute("DELETE FROM kure_postings")
    size = 0
    for block, group in enumerate(_groups(db, sorted(keys))):
        matrix, offsets = unpack(page_blobs(db, group))
        size += matrix.nnz * 8 + offsets.nbytes + 4 * matrix.shape[0]
        db.executemany("INSERT INTO kure_postings VALUES (?,?,?)", _records(signature, block, matrix, offsets))
    db.execute("INSERT OR REPLACE INTO meta VALUES ('posting_scope',?)", (f"{signature}:{size}",))


def _checked(signature, block, term, blob):
    data = memoryview(blob)[32:]
    if len(blob) < 32 or _digest(signature, block, term, data) != blob[:32]:
        raise ValueError("Corrupt KURE postings")
    return data


def score(db, signature, keys, queries):
    import numpy as np

    order = sorted(range(len(keys)), key=keys.__getitem__)
    result = [np.zeros(len(keys), dtype=np.float32) for _ in queries]
    start = 0
    for block in range(len(keys)):
        row = db.execute("SELECT payload FROM kure_postings WHERE block=? AND term=-1", (block,)).fetchone()
        if not row:
            raise ValueError("Missing KURE posting header")
        data = _checked(signature, block, -1, row[0])
        if len(data) < HEADER.size:
            raise ValueError("Short KURE posting header")
        width, count = HEADER.unpack_from(data)
        offsets = np.frombuffer(data, "<i8", offset=HEADER.size)
        if (len(offsets) != count or count < 2 or offsets[0] or (np.diff(offsets) <= 0).any()
                or count - 1 > len(keys) - start):
            raise ValueError("Invalid KURE posting offsets")
        positions = order[start:start+count-1]
        for query, out in zip(queries, result, strict=True):
            if query.shape != (1, width) or not query.has_canonical_format:
                raise ValueError("Incompatible KURE posting query")
            values = np.zeros(offsets[-1], dtype=np.float32)
            # Traverse the terms in the same order as the in-memory CSC kernel.
            for batch in batched(map(int, query.indices), dense.LOOKUP_CHUNK):
                marks = ",".join("?" * len(batch))
                cursor = db.execute(f"SELECT term,payload FROM kure_postings WHERE block=? AND term IN ({marks}) "
                                    "ORDER BY term", (block, *batch))
                for expected, (term, blob) in zip(batch, cursor, strict=True):
                    if term != expected:
                        raise ValueError("Wrong posting term")
                    data = _checked(signature, block, term, blob)
                    if len(data) % 8:
                        raise ValueError("Invalid KURE posting size")
                    n = len(data) // 8
                    ids = np.frombuffer(data, "<i4", n)
                    weights = np.frombuffer(data, "<f4", n, 4 * n)
                    if n and (ids[0] < 0 or ids[-1] >= len(values) or (np.diff(ids) <= 0).any()):
                        raise ValueError("Invalid KURE posting order")
                    values[ids] += weights * query.data[np.searchsorted(query.indices, term)]
            out[positions] = np.maximum.reduceat(values, offsets[:-1])
        start += count - 1
        if start == len(keys):
            break
    return result
