"""Prepare only the pinned public demonstration documents, never a returning user's data."""

from base64 import b64decode, b64encode
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from . import demo_documents, dense, kure, kure_index
from .domain.adjudication import visible_evidence
from .kure_pages import unpack


def require_sources(documents):
    manifest = json.loads(demo_documents.MANIFEST.read_text(encoding="utf-8"))
    if (not manifest or [entry for entry, _ in documents] != manifest
            or len({item["sha256"] for item in manifest}) != len(manifest)):
        raise ValueError("The complete verified PDF set is required. Run scripts/prepare_automotive_demo.py first.")
    if not kure.auto_model():
        raise ValueError("Prepared demo requires an enabled KURE model with automatic indexing")


def index_path():
    # Batch size, runtime, model revision, windowing and source editions must all match.
    identity = kure.cache_identity().encode() + b"\0" + demo_documents.MANIFEST.read_bytes().replace(b"\r\n", b"\n")
    return demo_documents.DIRECTORY / ("kure-" + sha256(identity).hexdigest() + ".json")


def save(vectors):
    """Portable data only. No SQLite schema, principal, session, paths or chat history."""
    unpack(vectors.items())
    path = index_path()
    data = {"model": kure.cache_identity(),
            "pages": {key: b64encode(blob).decode("ascii") for key, blob in vectors.items()}}
    with TemporaryDirectory(dir=path.parent) as folder:
        temporary = Path(folder) / path.name
        temporary.write_text(json.dumps(data, sort_keys=True, separators=(",", ":")), encoding="ascii")
        temporary.replace(path)
    return path


def seed(app, documents):
    """The ordinary registration pipeline still matches each page by original, locator and text."""
    if app.no_embeddings or getattr(app, "embedding_failed", False):
        raise ValueError("Cannot start a prepared demo without embeddings")
    path = index_path()
    if not path.exists():
        print("Building demo embeddings before accepting connections", flush=True)
        return
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 64 * 1024**2:
        raise ValueError("Invalid demo index file")
    payload = json.loads(path.read_bytes())
    pages = payload["pages"]
    if (payload["model"] != kure.cache_identity() or not isinstance(pages, dict)
            or not 0 < len(pages) <= sum(entry["pages"] for entry, _ in documents)
            or any(not re.fullmatch("[0-9a-f]{64}", key) for key in pages)):
        raise ValueError("Incompatible demo index")
    rows = [(key, b64decode(blob, validate=True)) for key, blob in pages.items()]
    unpack(rows)
    with closing(dense._connect(kure.cache_path(app.db), write=True)) as db, db:
        db.execute("INSERT OR IGNORE INTO meta VALUES ('model',?)", (kure.cache_identity(),))
        if dense._identity(db) != kure.cache_identity():
            raise ValueError("Incompatible workspace vector model")
        kure_index.prepare(db)
        db.executemany("INSERT OR IGNORE INTO vectors VALUES (?,?)", rows)
    print(f"Loaded {len(rows)} prepared KURE page vectors", flush=True)


def verify(app, catalog, documents):
    """Do not advertise readiness for a partial catalog or a lexical fallback."""
    versions = app.current_versions(catalog)
    labels = {row["topic_id"]: row["name"] for row in catalog.editor_topics(app.collection) if not row["hidden"]}
    topics = catalog.topic_assignments(app.collection)
    expected = {row["sha256"]: row for row, _ in documents}
    if set(versions.values()) != set(expected) or len(versions) != len(documents):
        raise ValueError("Some demo PDFs failed registration")
    rows = []
    for doc, version in versions.items():
        entry = expected[version]
        actual = {labels.get(key) for key in topics.get(doc, ())}
        if actual != set(entry["topics"]):
            raise ValueError("Demo topic mismatch: " + entry["file"])
        state = app.semantic_status(doc) or {}
        pages = [visible_evidence(row) for row in catalog.ready_evidence([doc])]
        if (not pages or state.get("profile") != "kure_e" or state["state"] != "completed"
                or state["indexed_pages"] != len(pages)):
            raise ValueError("Demo indexing incomplete: " + entry["file"])
        rows.extend(pages)
    # Automatic OCR may extract additional text on an already indexed page.
    # Re-evaluate it locally with the host's OCR configuration, separate from native vectors.
    ocr_rows = app.ocr.rows(catalog, app.scope)
    coverage = kure.search_coverage(app.db, rows + ocr_rows)
    if coverage["mode"] != "kure_e" or coverage["missing"] != 0:
        raise ValueError("Demo search coverage incomplete")
    return {"documents": len(versions), "topics": len(labels), "pages": len(rows), "ocr": len(ocr_rows)}
