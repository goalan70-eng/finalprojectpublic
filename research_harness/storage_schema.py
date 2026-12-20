"""SQLite table definitions shared by catalog initialization and migrations."""

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    document_id TEXT PRIMARY KEY,
    version TEXT NOT NULL,
    filename TEXT NOT NULL,
    format TEXT NOT NULL,
    rights TEXT NOT NULL,
    rights_note TEXT,
    collection TEXT NOT NULL,
    extractor TEXT NOT NULL,
    extraction_status TEXT NOT NULL CHECK (extraction_status='ready'),
    original BLOB NOT NULL,
    access_grade INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS evidence (
    evidence_id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL REFERENCES documents,
    kind TEXT NOT NULL CHECK (kind IN ('page','slide','section','sheet')),
    number INTEGER NOT NULL CHECK (number>0),
    printed_label TEXT,
    text TEXT NOT NULL,
    UNIQUE(document_id, kind, number)
);
CREATE TABLE IF NOT EXISTS access_rules (
    document_id TEXT NOT NULL REFERENCES documents,
    principal TEXT NOT NULL,
    effect TEXT NOT NULL CHECK (effect IN ('allow','deny')),
    PRIMARY KEY (document_id, principal, effect)
);
CREATE TABLE IF NOT EXISTS native_evidence (
    evidence_id TEXT PRIMARY KEY REFERENCES evidence,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS document_catalog (
    document_id TEXT PRIMARY KEY REFERENCES documents,
    family_id TEXT NOT NULL REFERENCES documents,
    release_id TEXT NOT NULL REFERENCES documents,
    relationship TEXT NOT NULL CHECK (relationship IN ('separate','revision','representation','ambiguous')),
    target_document_id TEXT REFERENCES documents,
    provenance TEXT,
    label TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS one_confirmed_successor
    ON document_catalog(target_document_id) WHERE relationship='revision';
CREATE INDEX IF NOT EXISTS document_catalog_family ON document_catalog(family_id);
CREATE TABLE IF NOT EXISTS family_denials (
    family_id TEXT NOT NULL REFERENCES documents,
    principal TEXT NOT NULL,
    PRIMARY KEY (family_id,principal)
);
"""

# Measurements drawn from a stored PDF original alone (2026-12-07): the fine detail of a page sketch and the page
# count, keyed by the original's digest and the method that drew them, so a restart does not draw them again. Not part
# of the T08 schema check: a catalog without the table gets it when opened. Read only for pages on a request's shelf,
# which are authorized there; never listed or returned. `value` is NULL when the page could not be drawn.
PAGE_MEASURES = """
CREATE TABLE IF NOT EXISTS page_measures (
    version TEXT NOT NULL,
    number INTEGER NOT NULL CHECK (number>=0),
    method TEXT NOT NULL,
    value REAL,
    PRIMARY KEY (version, number, method)
)
"""

# Word counts of a page kept for the word search (2026-12-09, `term_index`): the counts of the page's text, title lines
# and table header text, as JSON objects term -> count, keyed by the evidence ID, the counting method and a fingerprint
# of what was counted. Read back at server start instead of counting again; never listed or returned, and the
# statistics of a ranking are still computed from the caller's authorized candidates. Removed with the document.
PAGE_TERMS = """
CREATE TABLE IF NOT EXISTS page_terms (
    evidence_id TEXT NOT NULL,
    method TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    body TEXT NOT NULL,
    title TEXT NOT NULL,
    header TEXT NOT NULL,
    PRIMARY KEY (evidence_id, method, fingerprint)
)
"""

# Column readings of a PDF page (2026-12-09, `pdf_reading.Readings`): the lines and uncertain rows a reading method
# drew from a stored original, keyed like `page_measures` by the original's digest, page and method, so a restart does
# not read the original again. `body` is NULL when the page could not be read. Read only for pages on a request's
# shelf, which are authorized there; removed with the last document holding the original.
PAGE_READINGS = """
CREATE TABLE IF NOT EXISTS page_readings (
    version TEXT NOT NULL,
    number INTEGER NOT NULL CHECK (number>0),
    method TEXT NOT NULL,
    body TEXT,
    PRIMARY KEY (version, number, method)
)
"""

# Where a document uploaded through the web server keeps its copy (2026-12-09): the file in the upload folder and its
# id in that folder's list, so that `catalog-withdraw` removes them with the document. Written when an upload is
# registered, and at server start for uploads registered before.
UPLOAD_FILES = """
CREATE TABLE IF NOT EXISTS upload_files (
    document_id TEXT PRIMARY KEY,
    path TEXT NOT NULL,
    list_id TEXT NOT NULL
)
"""

# Counters other processes watch (2026-12-09): "withdrawals" goes up with every `withdraw`. Names and counts only.
CATALOG_MARKS = """
CREATE TABLE IF NOT EXISTS catalog_marks (
    name TEXT PRIMARY KEY,
    value INTEGER NOT NULL
)
"""

# Content tags (2026-12-09): the topic lists the AI tagger chose from and the tags kept per stored original (`version`).
# Not part of the T08 schema check: a catalog without the tables gets them when opened. `source` is only the program's
# rules or the AI; people's manual tags are never stored here. Rows are returned only for documents the caller has
# already been authorized for, and are removed with the last document holding the original.
# A topic list belongs to one collection (domain, benchmark, synthetic are kept apart); the same list content in two
# collections is two rows.
INDEXED_TOPIC = "indexed-primary-v1"
CONTENT_TAGS = """
CREATE TABLE IF NOT EXISTS topic_lists (
    list_id TEXT NOT NULL, collection TEXT NOT NULL, created_at TEXT NOT NULL, generator TEXT NOT NULL,
    clusters INTEGER NOT NULL, inputs_json TEXT NOT NULL, body_json TEXT NOT NULL, PRIMARY KEY (list_id, collection));
CREATE TABLE IF NOT EXISTS content_tags (
    version TEXT NOT NULL, axis TEXT NOT NULL, value TEXT NOT NULL,
    source TEXT NOT NULL CHECK (source IN ('rule','ai')), evidence_id TEXT, tagger TEXT NOT NULL,
    list_id TEXT, created_at TEXT NOT NULL, PRIMARY KEY (version, axis, value, source));
CREATE TABLE IF NOT EXISTS editor_topics (
    collection TEXT NOT NULL, topic_id TEXT NOT NULL, name TEXT NOT NULL, description TEXT,
    description_source TEXT CHECK (description_source IN ('editor','ai')), from_list_id TEXT, from_topic_id TEXT,
    hidden INTEGER NOT NULL DEFAULT 0, editor TEXT NOT NULL, updated_at TEXT NOT NULL,
    PRIMARY KEY (collection, topic_id));
CREATE TABLE IF NOT EXISTS hidden_ai_topics (
    collection TEXT NOT NULL, list_id TEXT NOT NULL, topic_id TEXT NOT NULL, editor TEXT NOT NULL,
    updated_at TEXT NOT NULL, PRIMARY KEY (collection, list_id, topic_id));
CREATE TABLE IF NOT EXISTS topic_assignments (
    collection TEXT NOT NULL, document_id TEXT NOT NULL, topics_json TEXT NOT NULL, editor TEXT NOT NULL,
    updated_at TEXT NOT NULL, PRIMARY KEY (collection, document_id));
CREATE TABLE IF NOT EXISTS topic_aliases (
    collection TEXT NOT NULL, topic_id TEXT NOT NULL, name TEXT NOT NULL, editor TEXT NOT NULL,
    created_at TEXT NOT NULL, PRIMARY KEY (collection, topic_id, name),
    FOREIGN KEY (collection, topic_id) REFERENCES editor_topics(collection, topic_id) ON DELETE CASCADE);
CREATE TABLE IF NOT EXISTS added_topics (
    collection TEXT NOT NULL, list_id TEXT NOT NULL, topic_id TEXT NOT NULL, name TEXT NOT NULL,
    description TEXT NOT NULL, added_by TEXT NOT NULL, created_at TEXT NOT NULL,
    PRIMARY KEY (collection, list_id, topic_id));
CREATE TABLE IF NOT EXISTS topic_recommendations (
    document_id TEXT PRIMARY KEY REFERENCES documents(document_id) ON DELETE CASCADE,
    version TEXT NOT NULL, profile TEXT NOT NULL, result TEXT NOT NULL)
"""
