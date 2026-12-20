"""SQLite catalog, immutable original bytes and authorized evidence."""

from contextlib import contextmanager
from dataclasses import asdict, dataclass
from hashlib import sha256
from typing import Iterable
import copy
import json
from pathlib import Path
import sqlite3
from threading import Lock

from . import workspace_memory

from .authorization import AUTHORIZED_SQL, DocumentPolicy, Identity, as_identity, authorization_params
from .catalog_state import Relationship
from .contracts import Failure, Locator
from .source_observations import CACHE_KEY, OBSERVATION_PAYLOAD_KEYS
from .storage_schema import (
    CATALOG_MARKS, CONTENT_TAGS, INDEXED_TOPIC, PAGE_MEASURES, PAGE_READINGS, PAGE_TERMS, SCHEMA, UPLOAD_FILES,
)
from .storage_topics import (
    ADDED_TOPIC_PREFIX, EDITOR_TOPIC_PREFIX, TOPIC_ALIAS_MAX, TOPIC_DESCRIPTION_MAX, TOPIC_NAME_MAX,
    TagRow, TopicNameError, TopicStorage, _clean_name, clean_topic_form,
)


class ReadOnlyError(TypeError):
    """A page's stored reading, shared between questions, was about to be changed in place."""


def _refuse(self, *args, **kwargs):
    raise ReadOnlyError("a stored page reading is shared between questions and is read-only; copy it to change it")


class _SharedDict(dict):
    """A dict of a stored page reading shared between questions: reads as a dict, refuses changes in place."""
    __setitem__ = __delitem__ = update = setdefault = pop = popitem = clear = __ior__ = _refuse

    def __copy__(self):
        return dict(self)

    def __deepcopy__(self, memo):
        return {copy.deepcopy(key, memo): copy.deepcopy(value, memo) for key, value in self.items()}

    def __reduce__(self):
        return dict, (dict(self),)


class _SharedList(list):
    """A list of a stored page reading shared between questions: reads as a list, refuses changes in place."""
    __setitem__ = __delitem__ = append = extend = insert = remove = pop = clear = sort = reverse = _refuse
    __iadd__ = __imul__ = _refuse

    def __copy__(self):
        return list(self)

    def __deepcopy__(self, memo):
        return [copy.deepcopy(value, memo) for value in self]

    def __reduce__(self):
        return list, (list(self),)


def _shared(value):
    if isinstance(value, dict):
        return _SharedDict((key, _shared(item)) for key, item in value.items())
    if isinstance(value, list):
        return _SharedList(_shared(item) for item in value)
    return value


# Stored page readings decoded once and shared between questions (2026-12-09): decoding every authorized page's JSON
# on every question took 0.7 s of a 1.8 s question on 400 papers. Keyed by the evidence ID and checked against the
# stored text, so a reading refreshed in the catalog is decoded again. Never a way around authorization: a reading is
# only returned for a row the caller's query returned.
_DECODED: dict[str, tuple[str, str, object]] = {}
_DECODED_LOCK = Lock()
DECODED_MAX = 200_000


def _decoded(evidence_id, kind, payload):
    if not payload:
        return _current(kind, None)
    decoded = workspace_memory.store("decoded_evidence", _DECODED, dict)
    with _DECODED_LOCK:
        found = decoded.get(evidence_id)
    if found is not None and found[0] == kind and found[1] == payload:
        return found[2]
    native = _shared(_current(kind, json.loads(payload)))
    with _DECODED_LOCK:
        if len(decoded) >= DECODED_MAX:
            decoded.clear()
        decoded[evidence_id] = (kind, payload, native)
    return native


def prune_decoded(catalog) -> int:
    """Drop the shared readings of pages no longer in ``catalog`` (withdrawn while this process runs). Returns the
    count dropped."""
    decoded = workspace_memory.store("decoded_evidence", _DECODED, dict)
    with _DECODED_LOCK:
        kept = list(decoded)
    gone = set(kept) - catalog.existing_evidence(kept)
    with _DECODED_LOCK:
        for evidence_id in gone:
            decoded.pop(evidence_id, None)
    return len(gone)


def _current(kind, native):
    """Withdraw derived PDF readings stored by an earlier adapter revision."""
    from .source_observation_ingestion import current_native
    return current_native(kind, native)


@dataclass(frozen=True)
class Document:
    document_id: str
    version: str
    filename: str
    format: str
    rights: str
    rights_note: str | None
    collection: str
    extractor: str


@dataclass(frozen=True)
class Evidence:
    evidence_id: str
    document_id: str
    version: str
    locator: Locator
    text: str
    native: dict | None = None


def _topic_lists_by_collection(db: sqlite3.Connection) -> None:
    """A `topic_lists` table made before lists had a collection (2026-12-09, this branch only) is rebuilt with one.

    Its rows keep collection '' (no collection reads them). A rebuild rather than ADD COLUMN: the old key was the list
    id alone, under which keeping the same list for a second collection would replace the first collection's row.
    """
    if _lists_have_collection(db):
        return
    db.execute("BEGIN IMMEDIATE")
    try:
        # Another process may have rebuilt the table while this one waited for the write lock; rebuilding it again
        # would set every row's collection back to ''.
        if not _lists_have_collection(db):
            db.execute("ALTER TABLE topic_lists RENAME TO topic_lists_before_collection")
            db.execute(CONTENT_TAGS.split(";")[0])
            db.execute("""INSERT INTO topic_lists (list_id,collection,created_at,generator,clusters,inputs_json,
                body_json) SELECT list_id,'',created_at,generator,clusters,inputs_json,body_json
                FROM topic_lists_before_collection ORDER BY rowid""")
            db.execute("DROP TABLE topic_lists_before_collection")
        db.commit()
    except BaseException:
        db.rollback()
        raise


def _lists_have_collection(db: sqlite3.Connection) -> bool:
    return "collection" in {row[1] for row in db.execute("PRAGMA table_info(topic_lists)")}


def _document_access_grade(db: sqlite3.Connection) -> None:
    """A catalog made before access grades gains the column; every existing report is grade 0."""
    if _documents_have_grade(db):
        return
    db.execute("BEGIN IMMEDIATE")
    try:
        # Another process may have added it while this one waited for the write lock.
        if not _documents_have_grade(db):
            db.execute("ALTER TABLE documents ADD COLUMN access_grade INTEGER NOT NULL DEFAULT 0")
        db.commit()
    except BaseException:
        db.rollback()
        raise


def _documents_have_grade(db: sqlite3.Connection) -> bool:
    return "access_grade" in {row[1] for row in db.execute("PRAGMA table_info(documents)")}


# Seconds a connection waits for another writer or a running backup before "database is locked" (2026-12-08; sqlite3
# alone waits 5, and a registration failed behind anything that held the catalog longer). The journal mode is left at
# SQLite's default on purpose: the catalog is copied by hand as one file and opened read-only by other tools, and
# write-ahead logging would keep recent changes in -wal/-shm files that such a copy misses.
BUSY_SECONDS = 30
SCHEMA_VERSION = 2
T08_COLUMNS = {
    "documents": "document_id version filename format rights rights_note collection extractor extraction_status original",
    "evidence": "evidence_id document_id kind number printed_label text",
    "access_rules": "document_id principal effect",
    "native_evidence": "evidence_id payload",
}


def has_t08_columns(db: sqlite3.Connection) -> bool:
    """Each T08 table has exactly its columns; any `access_grade` column is ignored (`documents` gets it on open)."""
    return all({r[1] for r in db.execute(f"PRAGMA table_info({table})")} - {"access_grade"} == set(columns.split())
               for table, columns in T08_COLUMNS.items())


def migrate(db: sqlite3.Connection) -> None:
    """Bring a catalog to `SCHEMA_VERSION`: 0 (new or unversioned) -> 1 (catalog tables) -> 2 (`sheet` evidence kind)."""
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version == SCHEMA_VERSION:
        return
    if version not in (0, 1):
        raise Failure("storage","catalog_schema_unsupported")
    if version == 0:
        objects = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
        if objects:
            if not has_t08_columns(db):
                raise Failure("storage","catalog_schema_unsupported")
        db.executescript("BEGIN IMMEDIATE;\n" + SCHEMA + """
            INSERT OR IGNORE INTO document_catalog(document_id,family_id,release_id,relationship)
            SELECT document_id,document_id,document_id,'separate' FROM documents;
            PRAGMA user_version=1;
            COMMIT;
        """)
    _allow_sheet_evidence(db)


def _allow_sheet_evidence(db: sqlite3.Connection) -> None:
    """Version 1 -> 2: rebuild `evidence` so its kind CHECK admits 'sheet'; every row and index is kept."""
    table_sql = db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='evidence'").fetchone()[0]
    if "'sheet'" in table_sql:
        db.execute("PRAGMA user_version=2")
        return
    new_table_sql = table_sql.replace("('page','slide','section')", "('page','slide','section','sheet')")
    if new_table_sql == table_sql:
        raise Failure("storage","catalog_schema_unsupported")
    indexes = [r[0] for r in db.execute(
        "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name='evidence' AND sql IS NOT NULL")]
    db.execute("PRAGMA foreign_keys=OFF")
    try:
        db.execute("BEGIN IMMEDIATE")
        try:
            db.execute(new_table_sql.replace("CREATE TABLE evidence", "CREATE TABLE evidence_v2", 1))
            db.execute("INSERT INTO evidence_v2(evidence_id,document_id,kind,number,printed_label,text) "
                       "SELECT evidence_id,document_id,kind,number,printed_label,text FROM evidence")
            db.execute("DROP TABLE evidence")
            db.execute("ALTER TABLE evidence_v2 RENAME TO evidence")
            for statement in indexes:
                db.execute(statement)
            if db.execute("PRAGMA foreign_key_check").fetchone():
                raise Failure("storage","catalog_migration_failed")
            db.execute("PRAGMA user_version=2")
            db.execute("COMMIT")
        except BaseException as error:
            db.execute("ROLLBACK")
            if isinstance(error, sqlite3.Error):
                raise Failure("storage","catalog_migration_failed") from error
            raise
    finally:
        db.execute("PRAGMA foreign_keys=ON")


def _local_topic_forms(db):
    """Move previous per-document confirmations out of the disposable ranking cache once."""
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='topic_local_forms'").fetchone():
        return
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS topic_local_forms (
            document_id TEXT NOT NULL REFERENCES documents(document_id) ON DELETE CASCADE,
            version TEXT NOT NULL, topic_id TEXT NOT NULL, label TEXT NOT NULL, form TEXT NOT NULL,
            PRIMARY KEY (document_id, version, topic_id, form))""")
        db.execute("""INSERT OR IGNORE INTO topic_local_forms
            SELECT r.document_id, r.version, json_extract(f.value,'$[0]'), json_extract(f.value,'$[1]'),
                   json_extract(f.value,'$[2]')
            FROM topic_recommendations r, json_each(r.result, '$.linked_forms') f
            WHERE f.type='array'""")
        db.execute("""UPDATE topic_recommendations SET result=json_remove(result,'$.linked_forms')
                   WHERE json_type(result,'$.linked_forms') IS NOT NULL""")


def _ensure_registration_epochs(db):
    """Track continuity across withdrawals without retaining IDs of removed documents.

    Before this table existed only the catalog-wide counter was available. Start existing
    documents at today's counter so an already invalidated preference cannot be revived.
    """
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='registration_epochs'").fetchone():
        return
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS registration_epochs (
            document_id TEXT PRIMARY KEY REFERENCES documents(document_id) ON DELETE CASCADE,
            withdrawals INTEGER NOT NULL)""")
        db.execute("""INSERT OR IGNORE INTO registration_epochs
            SELECT document_id, COALESCE((SELECT value FROM catalog_marks WHERE name='withdrawals'), 0)
            FROM documents""")
        db.execute("""CREATE TRIGGER IF NOT EXISTS register_document_epoch AFTER INSERT ON documents
            BEGIN
              INSERT INTO registration_epochs VALUES (
                NEW.document_id, COALESCE((SELECT value FROM catalog_marks WHERE name='withdrawals'), 0));
            END""")


class Catalog(TopicStorage):
    def __init__(self, path: Path):
        # Scoped to the active guest workspace or this catalog connection. No
        # process-global fallback for unpublished page text.
        self.pdf_batches = workspace_memory.store("pdf_batches", {}, dict)
        self.db = sqlite3.connect(path, timeout=BUSY_SECONDS)
        self.db.row_factory = sqlite3.Row
        try:
            workspace_memory.limit_sqlite(self.db, "catalog")
            self.db.execute("PRAGMA foreign_keys=ON")
            migrate(self.db)
            self.db.execute(PAGE_MEASURES)
            self.db.execute(PAGE_TERMS)
            self.db.execute(PAGE_READINGS)
            self.db.execute(UPLOAD_FILES)
            # Derived search text must never replace a native page or its observations.
            self.db.execute("""CREATE TABLE IF NOT EXISTS page_ocr (
                evidence_id TEXT PRIMARY KEY REFERENCES evidence(evidence_id) ON DELETE CASCADE,
                version TEXT NOT NULL, method TEXT NOT NULL, text TEXT NOT NULL)""")
            # Cropped results cannot certify a whole page. Keep them if a full pass finds no text.
            self.db.execute("""CREATE TABLE IF NOT EXISTS page_ocr_full (
                evidence_id TEXT PRIMARY KEY REFERENCES evidence(evidence_id) ON DELETE CASCADE,
                version TEXT NOT NULL, method TEXT NOT NULL, text TEXT NOT NULL)""")
            self.db.execute("""CREATE TABLE IF NOT EXISTS pdf_progress (
                document_id TEXT PRIMARY KEY REFERENCES documents(document_id) ON DELETE CASCADE,
                page_count INTEGER NOT NULL, processed_pages INTEGER NOT NULL DEFAULT 0,
                searchable_pages INTEGER NOT NULL DEFAULT 0, text_bytes INTEGER NOT NULL DEFAULT 0,
                state TEXT NOT NULL DEFAULT 'indexing', failure TEXT)""")
            self.db.execute(CATALOG_MARKS)
            _ensure_registration_epochs(self.db)
            for statement in CONTENT_TAGS.split(";"):
                self.db.execute(statement)
            _local_topic_forms(self.db)
            for event, reference in (("INSERT", "NEW"), ("UPDATE", "OLD"), ("DELETE", "OLD")):
                self.db.execute(f"""CREATE TRIGGER IF NOT EXISTS topic_recommendations_evidence_{event}
                    AFTER {event} ON evidence
                    BEGIN DELETE FROM topic_recommendations WHERE document_id={reference}.document_id; END""")
            _topic_lists_by_collection(self.db)
            _document_access_grade(self.db)
        except (sqlite3.Error, Failure):
            self.db.close()
            raise

    def __enter__(self):
        return self

    def measures(self, version: str, method: str) -> dict[int, float | None]:
        """Page number -> value kept for one stored original by one method (`PAGE_MEASURES`)."""
        return {row["number"]: row["value"] for row in self.db.execute(
            "SELECT number,value FROM page_measures WHERE version=? AND method=?", (version, method))}

    def keep_measures(self, version: str, method: str, values: dict[int, float | None]) -> bool:
        """Keep measurements; the first kept value stays. False when the catalog is busy (they are drawn again later)."""
        try:
            with self.db:
                self.db.executemany("INSERT OR IGNORE INTO page_measures VALUES (?,?,?,?)",
                                    [(version, number, method, value) for number, value in values.items()])
            return True
        except sqlite3.OperationalError:
            return False

    def page_reading(self, version: str, number: int, method: str) -> tuple[bool, dict | None]:
        """(kept, body) of one page's column reading (`PAGE_READINGS`); body None for a page that could not be read."""
        row = self.db.execute("SELECT body FROM page_readings WHERE version=? AND number=? AND method=?",
                              (version, number, method)).fetchone()
        if row is None:
            return False, None
        return True, (json.loads(row["body"]) if row["body"] is not None else None)

    def keep_page_reading(self, version: str, number: int, method: str, body: dict | None) -> bool:
        """Keep one page's column reading; the first kept stays. False when the catalog is busy or read-only."""
        try:
            with self.db:
                self.db.execute("INSERT OR IGNORE INTO page_readings VALUES (?,?,?,?)",
                                (version, number, method,
                                 None if body is None else json.dumps(body, ensure_ascii=False)))
            return True
        except sqlite3.OperationalError:
            return False

    def keep_upload_file(self, document_id: str, path: str, list_id: str) -> bool:
        """Record where an uploaded document's copy is kept (`UPLOAD_FILES`); only for a document the catalog holds."""
        try:
            with self.db:
                return self.db.execute("""INSERT OR REPLACE INTO upload_files
                                          SELECT ?,?,? WHERE EXISTS (SELECT 1 FROM documents WHERE document_id=?)""",
                                       (document_id, path, list_id, document_id)).rowcount > 0
        except sqlite3.OperationalError:
            return False

    def upload_file(self, document_id: str) -> tuple[str, str] | None:
        row = self.db.execute("SELECT path, list_id FROM upload_files WHERE document_id=?", (document_id,)).fetchone()
        return None if row is None else (row["path"], row["list_id"])

    def page_terms(self, method: str, evidence_ids: list[str] | None = None):
        """(evidence ID, fingerprint, (body, title, header) JSON) kept by ``method`` for ``evidence_ids`` (every page
        the catalog holds with None)."""
        if evidence_ids is None:
            return [(row["evidence_id"], row["fingerprint"], (row["body"], row["title"], row["header"]))
                    for row in self.db.execute("""SELECT p.* FROM page_terms p JOIN evidence e USING(evidence_id)
                                                  WHERE p.method=? ORDER BY e.document_id, e.kind, e.number""",
                                               (method,))]
        found = []
        for start in range(0, len(evidence_ids), 500):
            chunk = evidence_ids[start:start + 500]
            marks = ",".join("?" * len(chunk))
            found.extend((row["evidence_id"], row["fingerprint"], (row["body"], row["title"], row["header"]))
                         for row in self.db.execute(
                f"SELECT * FROM page_terms WHERE method=? AND evidence_id IN ({marks})", [method, *chunk]))
        return found

    def pages_without_terms(self, method: str) -> list[str]:
        """Documents with a page that has text and no counts kept by ``method``."""
        return [row[0] for row in self.db.execute("""
            SELECT DISTINCT e.document_id FROM evidence e JOIN documents d USING(document_id)
            WHERE d.extraction_status='ready' AND e.text<>''
            AND NOT EXISTS (SELECT 1 FROM page_terms p WHERE p.evidence_id=e.evidence_id AND p.method=?)
            ORDER BY e.document_id""", (method,))]

    def keep_page_terms(self, method: str, rows) -> int:
        """Keep (evidence ID, fingerprint, (body, title, header) JSON) rows of pages the catalog holds; the number kept.
        A page withdrawn meanwhile is not kept."""
        with self.db:
            before = self.db.total_changes
            self.db.executemany("""INSERT OR IGNORE INTO page_terms
                                   SELECT ?,?,?,?,?,? WHERE EXISTS (SELECT 1 FROM evidence WHERE evidence_id=?)""",
                                [(evidence_id, method, print_, *bags, evidence_id) for evidence_id, print_, bags in rows])
            return self.db.total_changes - before

    def __exit__(self, *_):
        self.db.close()

    def existing(self, doc: Document, policy: DocumentPolicy, relation=None) -> sqlite3.Row | None:
        existing = self.db.execute(
            "SELECT version,format,rights,rights_note,collection,extractor,extraction_status FROM documents WHERE document_id=?",
            (doc.document_id,),
        ).fetchone()
        if existing:
            rules = self.db.execute(
                "SELECT principal,effect FROM access_rules WHERE document_id=?", (doc.document_id,),
            )
            fields = ("version", "format", "rights", "rights_note", "collection", "extractor")
            if (any(existing[key] != getattr(doc, key) for key in fields)
                    or {tuple(rule) for rule in rules} != policy.rows()):
                raise Failure("storage", "registration_conflict")
            if relation is not None:
                row = self.catalog_entry(doc.document_id)
                if (row["relationship"],row["target_document_id"],row["provenance"]) != (
                        relation.kind,relation.target_document_id,relation.provenance):
                    raise Failure("catalog","relationship_conflict")
        return existing

    def _apply_grade(self, document_id, grade):
        """Called inside the same write transaction as the registration or refresh."""
        if grade is None or self.document_grade(document_id) == grade:
            return
        if self.db.execute("""SELECT 1 FROM document_catalog WHERE (document_id=:id AND
                target_document_id IS NOT NULL) OR target_document_id=:id""", {"id": document_id}).fetchone():
            raise Failure("catalog", "grade_conflict")
        self.db.execute("UPDATE documents SET access_grade=? WHERE document_id=?", (grade, document_id))
        self._access_changed()

    def publish(self, doc: Document, original: bytes | Path, evidence: list[Evidence], policy: DocumentPolicy,
                *, relation: Relationship | None = None, label: str | None = None, actor=None,
                grade: int = 0, cancelled=None, workspace_spans=None, pdf_pages=None, upload_key=None) -> bool:
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.check_registration_access(doc.document_id, actor)
            if self.existing(doc, policy, relation):
                self._apply_grade(doc.document_id, grade)
                if cancelled and cancelled():
                    raise Failure("ingestion", "registration_cancelled")
                return False
            relation = relation or Relationship("separate",None,None)
            family, release = self.relationship_ids(doc, relation)
            if relation.target_document_id is not None and self.document_grade(relation.target_document_id) != grade:
                raise Failure("catalog", "grade_conflict")
            if actor is not None and self.db.execute(
                    "SELECT 1 FROM family_denials WHERE family_id=? AND principal=?",
                    (family, as_identity(actor).principal)).fetchone():
                raise Failure("authorization","not_found_or_denied")
            if workspace_spans is not None:
                count = self.db.execute("SELECT count(*) FROM evidence").fetchone()[0]
                if count + len(evidence) > workspace_spans:
                    raise Failure("storage", "workspace_span_limit")
            file_backed = isinstance(original, Path)
            original_size = original.stat().st_size if file_backed else None
            inserted = self.db.execute("""
                INSERT INTO documents (document_id,version,filename,format,rights,rights_note,collection,extractor,extraction_status,original,access_grade)
                VALUES (:document_id,:version,:filename,:format,:rights,:rights_note,:collection,:extractor,'ready',
                        CASE WHEN :original_size IS NULL THEN :original ELSE zeroblob(:original_size) END,:grade)
                """, dict(asdict(doc), original=None if file_backed else original, original_size=original_size,
                          grade=grade))
            if file_backed:
                digest = sha256()
                with original.open("rb") as file, self.db.blobopen("documents", "original", inserted.lastrowid) as blob:
                    while chunk := file.read(1024 * 1024):
                        if cancelled and cancelled():
                            raise Failure("ingestion", "registration_cancelled")
                        blob.write(chunk)
                        digest.update(chunk)
                if digest.hexdigest() != doc.version:
                    raise Failure("ingestion", "source_digest_mismatch")
            self.db.execute("INSERT INTO document_catalog VALUES (?,?,?,?,?,?,?)",
                            (doc.document_id,family,release,relation.kind,relation.target_document_id,
                             relation.provenance,label))
            self.db.executemany("""
                INSERT INTO evidence (evidence_id,document_id,kind,number,printed_label,text)
                VALUES (:evidence_id,:document_id,:kind,:number,:printed_label,:text)
                """, [{"evidence_id": e.evidence_id, "document_id": e.document_id, "text": e.text, **asdict(e.locator)}
                      for e in evidence])
            self.db.executemany("INSERT INTO access_rules VALUES (?,?,?)",
                                [(doc.document_id, principal, effect) for principal, effect in sorted(policy.rows())])
            self.db.executemany("INSERT INTO native_evidence VALUES (?,?)",
                                [(row.evidence_id,json.dumps(row.native,ensure_ascii=False))
                                 for row in evidence if row.native is not None])
            if pdf_pages is not None:
                self.db.execute("INSERT INTO pdf_progress(document_id,page_count) VALUES (?,?)", (doc.document_id, pdf_pages))
                self.db.execute("INSERT INTO upload_files VALUES (?,?,?)", (doc.document_id, str(original), upload_key))
            if cancelled and cancelled():
                raise Failure("ingestion", "registration_cancelled")
        return True

    def pdf_progress(self, document_id):
        row = self.db.execute("""SELECT page_count,processed_pages,searchable_pages,state,failure
            FROM pdf_progress WHERE document_id=?""", (document_id,)).fetchone()
        return dict(row) if row is not None else None

    def set_pdf_progress(self, document_id, version, state, failure=None):
        with self.db:
            self.db.execute("""UPDATE pdf_progress SET state=?,failure=? WHERE document_id=? AND state<>'complete'
                AND EXISTS (SELECT 1 FROM documents WHERE document_id=? AND version=?)""",
                            (state, failure, document_id, document_id, version))

    def append_pdf_batch(self, doc, start, end, evidence, workspace_spans, cancelled):
        text_bytes = sum(len(page.text.encode()) for page in evidence)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            progress = self.db.execute("""SELECT p.* FROM pdf_progress p JOIN documents d USING(document_id)
                WHERE document_id=? AND d.version=? AND p.state='indexing'""", (doc.document_id, doc.version)).fetchone()
            if progress is None or start != progress["processed_pages"] + 1 or not start <= end <= progress["page_count"]:
                raise Failure("storage", "pdf_progress_changed")
            if cancelled():
                raise Failure("ingestion", "registration_cancelled")
            if progress["text_bytes"] + text_bytes > 8 * 1024 ** 2:
                raise Failure("extraction", "pdf_text_limit")
            if self.db.execute("SELECT count(*) FROM evidence").fetchone()[0] + len(evidence) > workspace_spans:
                raise Failure("storage", "workspace_span_limit")
            self.db.executemany("INSERT INTO evidence VALUES (?,?,?,?,?,?)",
                                [(e.evidence_id, e.document_id, e.locator.kind, e.locator.number,
                                  e.locator.printed_label, e.text) for e in evidence])
            self.db.executemany("INSERT INTO native_evidence VALUES (?,?)",
                                [(e.evidence_id, json.dumps(e.native, ensure_ascii=False))
                                 for e in evidence if e.native is not None])
            if cancelled():
                raise Failure("ingestion", "registration_cancelled")
            state = "complete" if end == progress["page_count"] else "indexing"
            self.db.execute("""UPDATE pdf_progress SET processed_pages=?,searchable_pages=searchable_pages+?,
                            text_bytes=text_bytes+?,state=? WHERE document_id=?""",
                            (end, sum(bool(e.text) for e in evidence), text_bytes, state, doc.document_id))

    def document_grade(self, document_id) -> int | None:
        row = self.db.execute("SELECT access_grade FROM documents WHERE document_id=?", (document_id,)).fetchone()
        return None if row is None else row[0]

    def observations_current(self, document_id, revision):
        stale = self.db.execute("""
            SELECT 1 FROM evidence e LEFT JOIN native_evidence n USING(evidence_id)
            WHERE e.document_id=? AND json_extract(n.payload, ?) IS NOT ?
            LIMIT 1
            """, (document_id, f"$.{CACHE_KEY}", revision)).fetchone()
        return stale is None

    def retains_blank_pages(self, document_id):
        return self.db.execute("SELECT 1 FROM evidence WHERE document_id=? AND kind='page' AND text='' LIMIT 1",
                               (document_id,)).fetchone() is not None

    def refresh_observations(self, doc, evidence, policy, relation, actor, *, grade=None, cancelled=None):
        """Commit grade and validated readings together, keeping all citation addresses."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.check_registration_access(doc.document_id, actor)
            if not self.existing(doc, policy, relation):
                raise Failure("storage", "registration_conflict")
            self._replace_observations(doc.document_id, evidence)
            self._apply_grade(doc.document_id, grade)
            if cancelled and cancelled():
                raise Failure("ingestion", "registration_cancelled")

    def stale_documents(self, revisions):
        """Stored documents whose readings predate the current adapter revision."""
        rows = self.db.execute("""
            SELECT d.document_id,d.version,d.filename,d.format,d.rights,d.rights_note,d.collection,d.extractor
            FROM documents d WHERE d.extraction_status='ready' ORDER BY d.document_id
            """).fetchall()
        return [Document(*row) for row in rows
                if not self.observations_current(row["document_id"], revisions[row["format"]])]

    def original(self, document_id, version):
        row = self.db.execute("SELECT original FROM documents WHERE document_id=? AND version=?",
                              (document_id, version)).fetchone()
        return None if row is None else row["original"]

    def maintain_observations(self, doc, evidence):
        """System refresh after an upgrade or restore (DEC-1).

        Changes no access rule, text, citation address or original; it only
        replaces derived readings of the unchanged stored version.
        """
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute("SELECT version,extractor FROM documents WHERE document_id=?",
                                  (doc.document_id,)).fetchone()
            if row is None or (row["version"], row["extractor"]) != (doc.version, doc.extractor):
                raise Failure("storage", "observation_refresh_source_changed")
            self._replace_observations(doc.document_id, evidence)

    def _replace_observations(self, document_id, evidence):
        stored = self.db.execute("""
            SELECT e.evidence_id, n.payload FROM evidence e LEFT JOIN native_evidence n USING(evidence_id)
            WHERE e.document_id=?
            """, (document_id,)).fetchall()
        if {row["evidence_id"] for row in stored} != {row.evidence_id for row in evidence}:
            raise Failure("storage", "observation_refresh_locator_changed")
        updated = {row.evidence_id: {key: value for key, value in row.native.items()
                                     if key in OBSERVATION_PAYLOAD_KEYS} for row in evidence}
        payloads = []
        for row in stored:
            previous = json.loads(row["payload"]) if row["payload"] else {}
            native = {key: value for key, value in previous.items() if key not in OBSERVATION_PAYLOAD_KEYS}
            payloads.append((row["evidence_id"], json.dumps(native | updated[row["evidence_id"]],
                                                           ensure_ascii=False)))
        self.db.executemany("""
            INSERT INTO native_evidence(evidence_id, payload) VALUES (?,?)
            ON CONFLICT(evidence_id) DO UPDATE SET payload=excluded.payload
            """, payloads)

    def check_registration_access(self, document_id, actor):
        if actor is not None and not self.registration_available(actor, document_id):
            raise Failure("authorization", "not_found_or_denied")

    def registration_available(self, identity, document_id, relationship=None):
        params = authorization_params(identity) | {"id": document_id}
        if self.db.execute(f"SELECT 1 FROM documents d WHERE d.document_id=:id AND NOT ({AUTHORIZED_SQL})",
                           params).fetchone():
            return False
        if relationship and relationship.kind in ("revision", "representation"):
            return self.db.execute("""
                SELECT 1 FROM document_catalog c JOIN family_denials fd USING(family_id)
                WHERE c.document_id=? AND fd.principal=?
                """, (relationship.target_document_id, params["principal"])).fetchone() is None
        return True

    def relationship_ids(self, doc, relation):
        family = release = doc.document_id
        target_id = relation.target_document_id
        if target_id is not None:
            target = self.catalog_entry(target_id)
            if target["collection"] != doc.collection:
                raise Failure("catalog","relationship_collection_mismatch")
            if relation.kind == "revision":
                if target["format"] != doc.format:
                    raise Failure("catalog","revision_format_mismatch")
                if self.db.execute("""SELECT 1 FROM document_catalog
                                    WHERE target_document_id=? AND relationship='revision'""",(target_id,)).fetchone():
                    raise Failure("catalog","revision_target_superseded")
                family = target["family_id"]
            elif relation.kind == "representation":
                if target["format"] == doc.format:
                    raise Failure("catalog","representation_format_mismatch")
                family, release = target["family_id"], target["release_id"]
        return family, release

    def catalog_entry(self, document_id):
        entry = self.db.execute("""
            SELECT c.*,d.version,d.format,d.collection,d.rights,d.rights_note,d.extractor
            FROM document_catalog c JOIN documents d USING(document_id) WHERE c.document_id=?
            """,(document_id,)).fetchone()
        if entry is None:
            raise Failure("catalog","document_not_found")
        return entry

    def update_label(self, document_id, label):
        with self.db:
            if not self.db.execute("UPDATE document_catalog SET label=? WHERE document_id=?",
                                   (label,document_id)).rowcount:
                raise Failure("catalog","document_not_found")

    def _access_changed(self):
        # An old permission snapshot must stay invalid even if the same rules are restored.
        self.db.execute("INSERT INTO catalog_marks(name,value) VALUES('access_changes',1) "
                        "ON CONFLICT(name) DO UPDATE SET value=value+1")

    def set_policy(self, document_id, policy):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.catalog_entry(document_id)
            self.db.execute("DELETE FROM access_rules WHERE document_id=?",(document_id,))
            self.db.executemany("INSERT INTO access_rules VALUES (?,?,?)",
                                [(document_id,principal,effect) for principal,effect in sorted(policy.rows())])
            self._access_changed()

    def revoke_family(self, document_id, principal):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            family = self.catalog_entry(document_id)["family_id"]
            self.db.execute("INSERT OR IGNORE INTO family_denials VALUES (?,?)",(family,principal))
            self._access_changed()
        return family

    def withdrawals(self) -> int:
        """How many documents have been withdrawn from this catalog (a running server compares it between requests)."""
        found = self.db.execute("SELECT value FROM catalog_marks WHERE name='withdrawals'").fetchone()
        return found["value"] if found else 0

    def registration_epochs(self, documents):
        """Return the withdrawal counter at registration for current, caller-scoped documents."""
        rows = self.db.execute("""SELECT document_id, withdrawals FROM registration_epochs
                                  WHERE document_id IN (SELECT value FROM json_each(?))""",
                               (self.scope_ids(documents),))
        return {row["document_id"]: row["withdrawals"] for row in rows}

    def existing_evidence(self, ids) -> set[str]:
        """Those of ``ids`` that are still pages of this catalog."""
        ids, found = list(ids), set()
        for start in range(0, len(ids), 500):
            chunk = ids[start:start + 500]
            found.update(row["evidence_id"] for row in self.db.execute(
                f"SELECT evidence_id FROM evidence WHERE evidence_id IN ({','.join('?' * len(chunk))})", chunk))
        return found

    def withdraw(self, document_id) -> dict:
        """Remove one document completely, in one transaction (2026-12-08, CLI `catalog-withdraw`): its original,
        pages, readings, access rules, catalog entry, the family denials recorded against it and, unless another
        document holds the same original, its kept measures. Until now a file registered by mistake or whose rights
        were withdrawn could only be denied; its bytes and text stayed in the catalog and in every later backup.

        Refused while another document is recorded against this one (its revision, its other format, a family it
        heads): removing it would change that document, so that one is named and must be withdrawn first.
        Freed pages are overwritten with zeros, so the content does not stay in the file. Returns identifiers and
        counts only. Vectors in the dense cache and earlier backups are outside the catalog and are not touched.
        """
        self.db.execute("PRAGMA secure_delete=ON")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            version = self.catalog_entry(document_id)["version"]
            copy = self.upload_file(document_id)
            related = self.db.execute("""
                SELECT document_id FROM document_catalog WHERE document_id<>:id
                AND (family_id=:id OR release_id=:id OR target_document_id=:id) ORDER BY document_id LIMIT 1
                """, {"id": document_id}).fetchone()
            if related:
                error = Failure("catalog", "withdraw_blocked_by_related_document")
                error.document_id = related["document_id"]
                raise error
            removed = {}
            for name, statement in (
                    ("page_terms", """DELETE FROM page_terms WHERE evidence_id IN
                                      (SELECT evidence_id FROM evidence WHERE document_id=:id)"""),
                    ("readings", """DELETE FROM native_evidence WHERE evidence_id IN
                                    (SELECT evidence_id FROM evidence WHERE document_id=:id)"""),
                    ("evidence", "DELETE FROM evidence WHERE document_id=:id"),
                    ("access_rules", "DELETE FROM access_rules WHERE document_id=:id"),
                    ("family_denials", "DELETE FROM family_denials WHERE family_id=:id"),
                    ("catalog_entries", "DELETE FROM document_catalog WHERE document_id=:id"),
                    ("page_measures", """DELETE FROM page_measures WHERE version=:version AND NOT EXISTS
                                         (SELECT 1 FROM documents WHERE version=:version AND document_id<>:id)"""),
                    ("page_readings", """DELETE FROM page_readings WHERE version=:version AND NOT EXISTS
                                          (SELECT 1 FROM documents WHERE version=:version AND document_id<>:id)"""),
                    ("content_tags", """DELETE FROM content_tags WHERE version=:version AND NOT EXISTS
                                        (SELECT 1 FROM documents WHERE version=:version AND document_id<>:id)"""),
                    ("topic_assignments", "DELETE FROM topic_assignments WHERE document_id=:id"),
                    ("upload_files", "DELETE FROM upload_files WHERE document_id=:id"),
                    ("documents", "DELETE FROM documents WHERE document_id=:id")):
                removed[name] = self.db.execute(statement, {"id": document_id, "version": version}).rowcount
            # 2026-12-09: the topic lists made from this original no longer name it (its digest), unless another
            # document holds the same original.
            removed["topic_list_inputs"] = 0
            if not self.db.execute("SELECT 1 FROM documents WHERE version=?", (version,)).fetchone():
                for row in self.db.execute("SELECT list_id, collection, inputs_json FROM topic_lists").fetchall():
                    inputs = json.loads(row["inputs_json"])
                    if version in inputs:
                        self.db.execute("UPDATE topic_lists SET inputs_json=? WHERE list_id=? AND collection=?",
                                        (json.dumps([item for item in inputs if item != version]),
                                         row["list_id"], row["collection"]))
                        removed["topic_list_inputs"] += 1
            # A running server sees this count change and drops what it keeps in memory of withdrawn pages.
            self.db.execute("INSERT INTO catalog_marks(name, value) VALUES('withdrawals', 1) "
                            "ON CONFLICT(name) DO UPDATE SET value=value+1")
        for key in tuple(self.pdf_batches):
            if key[0] == document_id:
                self.pdf_batches.pop(key, None)
        # The uploaded copy (path, list id) for the caller to remove (`web.forget_upload`); not for logs.
        return {"document_id": document_id, "version": version, "removed": removed, "upload_copy": copy}

    def reclaim_space(self) -> bool:
        """Rewrite the file without its free pages. False when that cannot be done now (the catalog is in use, or
        there is no room for the rewritten copy); the file then keeps its size and nothing else is lost."""
        try:
            self.db.execute("VACUUM")
            return True
        except sqlite3.OperationalError:
            return False

    _VISIBLE_VERSIONS = f"""
            WITH RECURSIVE visible AS (
                SELECT d.document_id,d.version FROM documents d
                WHERE d.extraction_status='ready' AND d.collection=:collection AND ({AUTHORIZED_SQL})
                AND (:ids IS NULL OR d.document_id IN (SELECT value FROM json_each(:ids)))
            ), superseded(document_id) AS (
                SELECT c.target_document_id FROM document_catalog c JOIN visible v USING(document_id)
                WHERE c.relationship='revision'
                UNION
                SELECT c.target_document_id FROM document_catalog c JOIN superseded s USING(document_id)
                WHERE c.relationship='revision'
            )
    """

    def candidates(self, principal: Identity | str, collection: str, document_ids=None, *,
                   empty=False, include_previous=False) -> list[Evidence]:
        """Authorized pages, latest by default. Pages without text (a picture-only PDF) only with ``empty=True``: picture reading."""
        source = self.db.execute(self._VISIBLE_VERSIONS + """
            SELECT e.*, v.version, n.payload FROM evidence e JOIN visible v USING(document_id)
            LEFT JOIN native_evidence n ON n.evidence_id=e.evidence_id
            WHERE (:previous OR NOT EXISTS (SELECT 1 FROM superseded s WHERE s.document_id=e.document_id))
            AND (:empty OR e.text <> '')
            """, authorization_params(principal) | {"collection": collection, "ids": self.scope_ids(document_ids),
                                                    "empty": bool(empty), "previous": include_previous})
        return [Evidence(r["evidence_id"], r["document_id"], r["version"],
                         Locator(r["kind"], r["number"], r["printed_label"]), r["text"],
                         _decoded(r["evidence_id"], r["kind"], r["payload"])) for r in source]

    def full_ocr_counts(self, document, version, method):
        """Count the authorized original's pages without loading its OCR text for a preview."""
        return self.db.execute("""
            SELECT count(*), count(f.evidence_id)
            FROM evidence e LEFT JOIN page_ocr_full f
              ON f.evidence_id=e.evidence_id AND f.version=? AND f.method=?
            WHERE e.document_id=? AND e.kind='page'
        """, (version, method, document)).fetchone()

    def ocr_pages(self, scope, method, documents=None, *, pending=False, full=False):
        """Return only current, authorized PDF locations. Empty OCR results are cache hits too."""
        rows = self.db.execute(self._VISIBLE_VERSIONS + """
            SELECT e.evidence_id, e.document_id, v.version, e.number, e.printed_label,
                   coalesce(nullif(f.text,''),o.text) AS text
            FROM evidence e JOIN visible v USING(document_id)
            LEFT JOIN page_ocr o ON o.evidence_id=e.evidence_id AND o.version=v.version AND o.method=:method
            LEFT JOIN page_ocr_full f ON f.evidence_id=e.evidence_id AND f.version=v.version AND f.method=:method
            WHERE e.kind='page' AND NOT EXISTS (SELECT 1 FROM superseded s WHERE s.document_id=e.document_id)
            AND ((:pending AND f.text IS NULL AND (:full OR o.text IS NULL))
                 OR (NOT :pending AND (f.text <> '' OR o.text <> '')))
            ORDER BY e.document_id, e.number
            """, authorization_params(scope.identity) | {"collection": scope.collection,
                "ids": self.scope_ids(scope.selected_ids(documents)), "pending": pending, "method": method, "full": full})
        return [Evidence(r["evidence_id"], r["document_id"], r["version"],
                         Locator("page", r["number"], r["printed_label"]), r["text"] or "") for r in rows]

    def save_ocr(self, row, method, *, full=False):
        table = "page_ocr_full" if full else "page_ocr"
        with self.db:
            self.db.execute(f"""INSERT OR REPLACE INTO {table}(evidence_id,version,method,text)
                VALUES (?,?,?,?)""", (row.evidence_id, row.version, method, row.text))

    def ready_evidence(self, document_ids=None, *, native=False, after=0, limit=-1) -> list[Evidence]:
        """Pages of every ready document, for the server-side vector cache (``dense.index_documents``) and the kept
        word counts (``term_index.warm``, with ``native``) only.

        No principal applies: these rows are embedded into hashed keys or counted and never returned to anyone.
        """
        source = self.db.execute("""
            SELECT e.*, d.version, n.payload FROM evidence e JOIN documents d USING(document_id)
            LEFT JOIN native_evidence n ON n.evidence_id=e.evidence_id
            WHERE d.extraction_status='ready' AND e.text <> ''
            AND (:ids IS NULL OR d.document_id IN (SELECT value FROM json_each(:ids)))
            AND e.number > :after
            ORDER BY e.document_id, e.kind, e.number
            LIMIT :limit
            """, {"ids": self.scope_ids(document_ids), "after": after, "limit": limit})
        return [Evidence(r["evidence_id"], r["document_id"], r["version"],
                         Locator(r["kind"], r["number"], r["printed_label"]), r["text"],
                         _current(r["kind"], json.loads(r["payload"])) if native and r["payload"] else None)
                for r in source]

    def searchable_page_count(self, document_id):
        return self.db.execute("SELECT count(*) FROM evidence WHERE document_id=? AND text<>''", (document_id,)).fetchone()[0]

    @staticmethod
    def scope_ids(document_ids):
        return None if document_ids is None else json.dumps(sorted(document_ids))

    @contextmanager
    def evidence_snapshot(self):
        """Read batch progress and candidates at one SQLite revision. Release before model calls."""
        if self.db.in_transaction:
            yield
        else:
            with self.db:
                self.db.execute("BEGIN")
                yield

    def visible_pdf_progress(self, principal, collection, document_ids, *, include_previous=False):
        """Include authorized in-progress PDFs even before they have a searchable page."""
        rows = self.db.execute(self._VISIBLE_VERSIONS + """
            SELECT v.document_id, v.version, p.page_count, p.processed_pages, p.searchable_pages, p.state, p.failure
            FROM visible v JOIN pdf_progress p USING(document_id)
            WHERE (:previous OR NOT EXISTS (SELECT 1 FROM superseded s WHERE s.document_id=v.document_id))
            """, authorization_params(principal) | {"collection": collection, "ids": self.scope_ids(document_ids),
                                                    "previous": include_previous})
        return {row["document_id"]: dict(row) for row in rows}

    def visible_versions(self, principal: Identity, collection: str, document_ids) -> dict:
        rows = self.db.execute(self._VISIBLE_VERSIONS + """
            SELECT v.document_id, v.version,
                NOT EXISTS (SELECT 1 FROM superseded s WHERE s.document_id=v.document_id) AS current
            FROM visible v ORDER BY v.document_id
            """, authorization_params(principal) | {"collection": collection, "ids": self.scope_ids(document_ids)})
        return {row["document_id"]: (row["version"], bool(row["current"])) for row in rows}

    def authorized_source(self, principal: Identity | str, evidence_id: str, document_ids=None,
                          *, collection=None, include_original=True) -> sqlite3.Row | None:
        original = ",d.original" if include_original else ""
        row = self.db.execute(f"""
            SELECT d.document_id,d.version,d.format,d.extractor,e.kind,e.number,e.printed_label,e.text,n.payload{original}
            FROM evidence e JOIN documents d USING(document_id)
            LEFT JOIN native_evidence n ON n.evidence_id=e.evidence_id
            WHERE d.extraction_status='ready' AND e.evidence_id=:evidence_id AND ({AUTHORIZED_SQL})
              AND (:collection IS NULL OR d.collection=:collection)
              AND (:ids IS NULL OR d.document_id IN (SELECT value FROM json_each(:ids)))
            """, authorization_params(principal) | {"evidence_id": evidence_id, "collection": collection,
                                                    "ids": self.scope_ids(document_ids)}).fetchone()
        if row is None or not row["payload"]:
            return row
        current = _current(row["kind"], json.loads(row["payload"]))
        return dict(row) | {"payload": json.dumps(current, ensure_ascii=False)}

    # The viewer's page turner (2026-12-09): the positions of one document and the evidence at one of them. Callers
    # have already checked the document; the evidence found is checked again as a citation of its own.
    def positions(self, document_id: str, kind: str) -> list[int]:
        return [number for number, in self.db.execute(
            "SELECT number FROM evidence WHERE document_id=? AND kind=? ORDER BY number", (document_id, kind))]

    def first_evidence(self, document_id: str):
        """The document's first readable position (저장소 double-click or drop, 2026-12-09), or None."""
        return self.db.execute("SELECT evidence_id,kind,number,printed_label FROM evidence WHERE document_id=? "
                               "ORDER BY number LIMIT 1", (document_id,)).fetchone()

    def evidence_at(self, document_id: str, kind: str, number: int) -> str | None:
        row = self.db.execute("SELECT evidence_id FROM evidence WHERE document_id=? AND kind=? AND number=?",
                              (document_id, kind, number)).fetchone()
        return row[0] if row else None

    def evidence_allowed(self, principal: Identity | str, evidence_id, version, document_ids=None,
                         *, collection=None, document_id=None) -> bool:
        return self.evidence_set_allowed(principal, [(evidence_id, version, document_id)],
                                         document_ids, collection=collection)

    def evidence_set_allowed(self, principal: Identity | str, references, document_ids=None,
                             *, collection=None) -> bool:
        if not references:
            return True
        # Check every dependency against one SQLite read snapshot.
        count, = self.db.execute(f"""
            SELECT COUNT(*) FROM json_each(:references) reference
            JOIN evidence e ON e.evidence_id=json_extract(reference.value,'$[0]')
            JOIN documents d USING(document_id)
            WHERE d.extraction_status='ready' AND d.version=json_extract(reference.value,'$[1]')
              AND (:collection IS NULL OR d.collection=:collection)
              AND (json_extract(reference.value,'$[2]') IS NULL OR d.document_id=json_extract(reference.value,'$[2]'))
              AND (:ids IS NULL OR d.document_id IN (SELECT value FROM json_each(:ids)))
              AND ({AUTHORIZED_SQL})
            """, authorization_params(principal) | {"references": json.dumps(references),
                  "collection": collection, "ids": self.scope_ids(document_ids)}).fetchone()
        return count == len(references)

    def registration(self, principal: Identity | str, document_id: str):
        return self.db.execute(f"""
            SELECT d.document_id,d.version,d.format FROM documents d
            WHERE d.document_id=:id AND d.extraction_status='ready' AND ({AUTHORIZED_SQL})
            """, authorization_params(principal) | {"id": document_id}).fetchone()
