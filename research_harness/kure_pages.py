"""KURE v3 page blobs shared by the live index and the offline postings builder.

Keep numerical libraries deferred for installations using only lexical search.
"""
from hashlib import sha256
from itertools import batched
import struct

from . import dense

HEADER = struct.Struct("<4sIII")


def pack(key, matrix):
    """FP32 weights, unsigned 16-bit vocabulary IDs, and a CSR offset per chunk."""
    import numpy as np

    chunks, width = matrix.shape
    if (matrix.format != "csr" or not matrix.has_canonical_format or not 0 < width <= 65536
            or not 0 < chunks <= 2**31 - 1 or matrix.nnz > 2**31 - 1):
        raise ValueError("Unsupported KURE matrix")
    if matrix.nnz and (matrix.indices.min() < 0 or matrix.indices.max() >= width):
        raise ValueError("KURE vocabulary index out of range")
    weights = matrix.data.astype("<f4", copy=False)
    if not np.isfinite(weights).all() or not np.array_equal(weights, matrix.data):
        raise ValueError("Invalid FP32 weights")
    payload = (HEADER.pack(b"KSP3", width, chunks, matrix.nnz) +
               matrix.indptr.astype("<i4", copy=False).tobytes() + weights.tobytes() +
               matrix.indices.astype("<u2").tobytes())
    return sha256(key.encode() + payload).digest() + payload


def unpack(items):
    """Validate sizes before taking buffer views. A damaged page invalidates the request."""
    import numpy as np
    from scipy.sparse import csr_matrix

    offsets, counts, weights, columns = [0], [], [], []
    width = None
    for key, blob in items:
        if not isinstance(blob, bytes) or len(blob) < 32 + HEADER.size:
            raise ValueError("Truncated KURE page")
        buf = memoryview(blob)[32:]
        digest = sha256(key.encode())
        digest.update(buf)
        if digest.digest() != blob[:32]:
            raise ValueError("KURE page checksum mismatch")
        magic, dim, n, count = HEADER.unpack_from(buf)
        start = HEADER.size + 4 * (n + 1)
        if (magic != b"KSP3" or not 0 < dim <= 65536 or width not in (None, dim)
                or n == 0 or start + 6 * count != len(buf)):
            raise ValueError("Incompatible KURE page")
        width = dim
        p = np.frombuffer(buf, "<i4", n + 1, HEADER.size)
        if p[0] != 0 or p[-1] != count or (p[1:] < p[:-1]).any():
            raise ValueError("Invalid KURE chunk offsets")
        counts.append(np.diff(p))
        weights.append(np.frombuffer(buf, "<f4", count, start))
        columns.append(np.frombuffer(buf, "<u2", count, start + 4 * count))
        offsets.append(offsets[-1] + n)
    if not counts:
        raise ValueError("No KURE pages")
    data = np.concatenate(weights)
    indices = np.concatenate(columns, dtype=np.int32)
    if (len(indices) > 2**31 - 1 or (indices.size and indices.max() >= width)
            or not np.isfinite(data).all()):
        raise ValueError("Invalid KURE vector")
    ptr = np.empty(offsets[-1] + 1, dtype=np.int32)
    ptr[0] = 0
    np.concatenate(counts).cumsum(out=ptr[1:])
    matrix = csr_matrix((data, indices, ptr), shape=(offsets[-1], width))
    if not matrix.has_canonical_format:
        raise ValueError("Invalid KURE vocabulary order")
    return matrix, np.asarray(offsets, dtype=np.int64)


def page_blobs(db, keys):
    """Yield stored page blobs in exactly the caller's authorized key order."""
    for group in batched(keys, dense.LOOKUP_CHUNK):
        marks = ",".join("?" * len(group))
        selected = dict(db.execute(f"SELECT key, vector FROM vectors WHERE key IN ({marks})", group))
        for key in group:
            yield key, selected[key]
