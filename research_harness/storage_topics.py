"""Topic lists, assignments and per-version tags on the catalog's existing connection."""

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import secrets
import sqlite3
from typing import Iterable

from .authorization import authorization_params
from .storage_schema import INDEXED_TOPIC
from .topic_identity import key as topic_key


# added_topics (2026-12-09): topics the AI added to a collection's current list while tagging a document that fit none
# of them. They belong to that list (a new list leaves them behind) and are AI topics in every other way: shown only
# when attached to a document the requester may see, renamed or hidden by editors like the others.
ADDED_TOPIC_PREFIX = "added_"

EDITOR_TOPIC_PREFIX = "e_"
TOPIC_NAME_MAX, TOPIC_DESCRIPTION_MAX = 15, 120
TOPIC_ALIAS_MAX = 64


class TopicNameError(ValueError):
    """An editor topic name or description that breaks the rules (length, control characters, `|`, duplicate)."""


def _clean_name(name: str) -> str:
    name = clean_topic_form(name)
    if len(name) > TOPIC_NAME_MAX:
        raise TopicNameError("topic_name_invalid")
    return name


def clean_topic_form(name: str) -> str:
    """A lookup or explicit alias may be longer than a new display name."""
    name = name.strip() if isinstance(name, str) else ""
    if not 1 <= len(name) <= TOPIC_ALIAS_MAX or "|" in name or any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise TopicNameError("topic_name_invalid")
    return name


def _clean_description(description: str | None) -> str | None:
    if description is None or not description.strip():
        return None
    description = description.strip()
    if len(description) > TOPIC_DESCRIPTION_MAX or any(ord(c) < 32 or ord(c) == 127 for c in description):
        raise TopicNameError("topic_description_invalid")
    return description


@dataclass(frozen=True)
class TagRow:
    axis: str
    value: str
    source: str
    evidence_id: str | None
    tagger: str
    list_id: str | None


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class TopicStorage:
    """Catalog mixin. Changes and revision checks use the caller's transaction."""

    db: sqlite3.Connection

    def keep_topic_list(self, list_id: str, generator: str, clusters: int, inputs: list[str], body: list[dict], *,
                        collection: str) -> None:
        """Keep one topic list of one collection and make it that collection's current list (`CONTENT_TAGS`).

        A list id the collection already has is kept again as a new row (same content: the id is its digest), so
        going back to an earlier list makes that list current again.
        """
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO topic_lists (list_id,collection,created_at,generator,clusters,"
                            "inputs_json,body_json) VALUES (?,?,?,?,?,?,?)",
                            (list_id, collection, _now(), generator, clusters, json.dumps(inputs, ensure_ascii=False),
                             json.dumps(body, ensure_ascii=False)))

    def current_topic_list(self, collection: str) -> dict | None:
        """The newest topic list of one collection, or None."""
        row = self.db.execute("SELECT * FROM topic_lists WHERE collection=? ORDER BY created_at DESC, rowid DESC "
                              "LIMIT 1", (collection,)).fetchone()
        if not row:
            return None
        added = [{"id": item["topic_id"], "name": item["name"], "description": item["description"], "added": True}
                 for item in self.db.execute("SELECT * FROM added_topics WHERE collection=? AND list_id=? "
                                             "ORDER BY created_at, topic_id", (collection, row["list_id"]))]
        return {"list_id": row["list_id"], "created_at": row["created_at"], "generator": row["generator"],
                "clusters": row["clusters"], "inputs": json.loads(row["inputs_json"]),
                "topics": json.loads(row["body_json"]) + added}

    def add_ai_topic(self, collection: str, list_id: str, name: str, description: str, *, added_by: str) -> str:
        """Add one AI topic to a collection's list (`added_topics`). Refused (TopicNameError "topic_name_taken") when a
        shown editor topic or a topic of that list already has an equivalent name."""
        name, description = _clean_name(name), _clean_description(description)
        if description is None:
            raise TopicNameError("topic_description_invalid")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self._check_name_free(collection, name)
            listed = self.db.execute("SELECT body_json FROM topic_lists WHERE collection=? AND list_id=?",
                                     (collection, list_id)).fetchone()
            if listed is None:
                raise TopicNameError("topic_list_unknown")
            names = [topic["name"] for topic in json.loads(listed["body_json"])]
            names += [row["name"] for row in self.db.execute(
                "SELECT name FROM added_topics WHERE collection=? AND list_id=?", (collection, list_id))]
            if any(topic_key(other) == topic_key(name) for other in names):
                raise TopicNameError("topic_name_taken")
            while True:
                topic_id = ADDED_TOPIC_PREFIX + secrets.token_hex(4)
                if not self.db.execute("SELECT 1 FROM added_topics WHERE collection=? AND list_id=? AND topic_id=?",
                                       (collection, list_id, topic_id)).fetchone():
                    break
            self.db.execute("INSERT INTO added_topics VALUES (?,?,?,?,?,?,?)",
                            (collection, list_id, topic_id, name, description, added_by, _now()))
        return topic_id

    def editor_topics(self, collection: str) -> list[dict]:
        """Editor topics of one collection (hidden ones too, marked), by topic id."""
        return [{**{k: row[k] for k in ("topic_id", "name", "description", "description_source", "from_list_id",
                                        "from_topic_id")}, "hidden": bool(row["hidden"]),
                 "user_defined": row["editor"] != INDEXED_TOPIC}
                for row in self.db.execute("SELECT * FROM editor_topics WHERE collection=? ORDER BY topic_id",
                                           (collection,))]

    def topic_aliases(self, collection):
        result = {}
        for tid, name in self.db.execute("""SELECT a.topic_id, a.name FROM topic_aliases a
                JOIN editor_topics t USING (collection, topic_id)
                WHERE a.collection=? AND t.hidden=0 ORDER BY a.topic_id, a.name""", (collection,)):
            result.setdefault(tid, []).append(name)
        return result

    def change_topic_alias(self, collection, topic, name, *, editor, remove=False):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self._change_topic_alias(collection, topic, name, editor, remove)

    def _change_topic_alias(self, collection, topic, name, editor, remove=False):
        name = clean_topic_form(name)
        target = self.db.execute("""SELECT name FROM editor_topics WHERE collection=? AND topic_id=?
                                    AND hidden=0""", (collection, topic)).fetchone()
        if target is None or "," in name or "，" in name:
            raise TopicNameError("topic_name_invalid")
        if remove:
            self.db.execute("DELETE FROM topic_aliases WHERE collection=? AND topic_id=? AND name=?",
                            (collection, topic, name))
            return
        ident = topic_key(name)
        if ident == topic_key(target[0]) or any(topic_key(alias) == ident
                for alias in self.topic_aliases(collection).get(topic, [])):
            return
        if target[0].casefold() == name.casefold():
            raise TopicNameError("topic_name_invalid")
        self._check_name_free(collection, name)
        self.db.execute("INSERT INTO topic_aliases VALUES (?,?,?,?,?)", (collection, topic, name, editor, _now()))

    def _check_name_free(self, collection: str, name: str, except_id: str | None = None) -> None:
        ident = topic_key(name)
        for tid, forms in self.topic_aliases(collection).items():
            if tid != except_id and any(topic_key(form) == ident for form in forms):
                raise TopicNameError("topic_name_taken")
        for row in self.db.execute("SELECT topic_id,name FROM editor_topics WHERE collection=? AND hidden=0",
                                   (collection,)):
            if row["topic_id"] != except_id and topic_key(row["name"]) == ident:
                raise TopicNameError("topic_name_taken")

    def choose_editor_topics(self, collection, resolve, *, editor):
        """Resolve against the current permitted choices and create missing names in one transaction."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            choices = resolve()
            return [tid if tid is not None else self._insert_editor_topic(collection, name, None, editor)
                    for tid, name in choices]

    def add_editor_topic(self, collection: str, name: str, description: str | None, *, editor: str) -> str:
        name, description = _clean_name(name), _clean_description(description)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            return self._insert_editor_topic(collection, name, description, editor)

    def restore_editor_topics(self, collection, topics, *, editor):
        """Restore a verified private bundle into an empty workspace. Preserve ambiguous historical IDs."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.editor_topics(collection):
                raise TopicNameError("topic_name_taken")
            mapping = {}
            for old, item in topics.items():
                mapping[old] = self._insert_editor_topic(collection, _clean_name(item["name"]),
                    _clean_description(item["description"]), editor, restoring=True)
            for old, item in topics.items():
                for form in item.get("aliases", []):
                    self._change_topic_alias(collection, mapping[old], form, editor)
            return mapping

    def _insert_editor_topic(self, collection, name, description, editor, *, restoring=False):
        if not restoring:
            self._check_name_free(collection, name)
        while True:
            topic_id = EDITOR_TOPIC_PREFIX + secrets.token_hex(4)
            if not self.db.execute("SELECT 1 FROM editor_topics WHERE collection=? AND topic_id=?",
                                   (collection, topic_id)).fetchone():
                break
        self.db.execute("INSERT INTO editor_topics VALUES (?,?,?,?,?,NULL,NULL,0,?,?)",
                        (collection, topic_id, name, description, "editor" if description else None, editor, _now()))
        return topic_id

    def rename_ai_topic(self, collection: str, list_id: str, topic_id: str, name: str, *, editor: str,
                        ai_description: str) -> str:
        """Rename an AI topic: the editor topic standing for it (made here when missing) takes the name."""
        name = _clean_name(name)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute("SELECT topic_id FROM editor_topics WHERE collection=? AND from_list_id=? "
                                  "AND from_topic_id=?", (collection, list_id, topic_id)).fetchone()
            if row:
                self._check_name_free(collection, name, row["topic_id"])
                self.db.execute("UPDATE editor_topics SET name=?,editor=?,updated_at=? WHERE collection=? "
                                "AND topic_id=?", (name, editor, _now(), collection, row["topic_id"]))
                return row["topic_id"]
            self._check_name_free(collection, name)
            while True:
                new_id = EDITOR_TOPIC_PREFIX + secrets.token_hex(4)
                if not self.db.execute("SELECT 1 FROM editor_topics WHERE collection=? AND topic_id=?",
                                       (collection, new_id)).fetchone():
                    break
            self.db.execute("INSERT INTO editor_topics VALUES (?,?,?,?,'ai',?,?,0,?,?)",
                            (collection, new_id, name, ai_description, list_id, topic_id, editor, _now()))
            return new_id

    def update_editor_topic(self, collection: str, topic_id: str, *, editor: str, name: str | None = None,
                            description: str | None = None, hidden: bool | None = None) -> bool:
        """Change name, description and/or hidden of one editor topic. False when there is no such topic."""
        if name is not None:
            name = _clean_name(name)
        if description is not None:
            description = _clean_description(description)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute("SELECT * FROM editor_topics WHERE collection=? AND topic_id=?",
                                  (collection, topic_id)).fetchone()
            if not row:
                return False
            new_hidden = row["hidden"] if hidden is None else int(hidden)
            if name is not None and not new_hidden:
                self._check_name_free(collection, name, topic_id)
            elif name is None and not new_hidden and row["hidden"]:
                self._check_name_free(collection, row["name"], topic_id)   # shown again: its name must be free
            if not new_hidden and row["hidden"]:
                for (form,) in self.db.execute("SELECT name FROM topic_aliases WHERE collection=? AND topic_id=?",
                                               (collection, topic_id)):
                    self._check_name_free(collection, form, topic_id)
            if name is None:
                name = row["name"]
            text, source = row["description"], row["description_source"]
            if description is not None:
                text, source = description, "editor"
            self.db.execute("UPDATE editor_topics SET name=?,description=?,description_source=?,hidden=?,editor=?,"
                            "updated_at=? WHERE collection=? AND topic_id=?",
                            (name, text, source, new_hidden, editor, _now(), collection, topic_id))
        return True

    def set_ai_topic_hidden(self, collection: str, list_id: str, topic_id: str, hidden: bool, *, editor: str) -> None:
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if hidden:
                self.db.execute("INSERT OR REPLACE INTO hidden_ai_topics VALUES (?,?,?,?,?)",
                                (collection, list_id, topic_id, editor, _now()))
            else:
                self.db.execute("DELETE FROM hidden_ai_topics WHERE collection=? AND list_id=? AND topic_id=?",
                                (collection, list_id, topic_id))

    def hidden_ai_topics(self, collection: str, list_id: str) -> set[str]:
        return {row[0] for row in self.db.execute(
            "SELECT topic_id FROM hidden_ai_topics WHERE collection=? AND list_id=?", (collection, list_id))}

    def set_topic_assignment(self, collection: str, document_id: str, topics: list[str] | None, *,
                             editor: str, restored_forms=()) -> None:
        """The topics an editor chose for one document; None removes the choice (back to automatic)."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            # Keep confirmed local spellings only while their target stays selected.
            self.db.execute("""DELETE FROM topic_local_forms WHERE document_id=?
                               AND topic_id NOT IN (SELECT value FROM json_each(?))""",
                            (document_id, json.dumps(topics or [])))
            for version, tid, label, form in restored_forms:
                if tid in (topics or ()):
                    self.db.execute("INSERT OR IGNORE INTO topic_local_forms VALUES (?,?,?,?,?)",
                                    (document_id, version, tid, label, clean_topic_form(form)))
            if topics is None:
                self.db.execute("DELETE FROM topic_assignments WHERE collection=? AND document_id=?",
                                (collection, document_id))
            else:
                self.db.execute("INSERT OR REPLACE INTO topic_assignments VALUES (?,?,?,?,?)",
                                (collection, document_id, json.dumps(list(topics), ensure_ascii=False), editor,
                                 _now()))

    def topic_assignments(self, collection: str) -> dict[str, list[str]]:
        return {row["document_id"]: json.loads(row["topics_json"]) for row in self.db.execute(
            "SELECT document_id,topics_json FROM topic_assignments WHERE collection=? ORDER BY document_id",
            (collection,))}

    def topic_assignment_stamp(self, collection, document):
        """Identify the exact manual save, including a deliberate empty selection."""
        row = self.db.execute("SELECT rowid,updated_at,topics_json FROM topic_assignments "
                              "WHERE collection=? AND document_id=?", (collection, document)).fetchone()
        return tuple(row) if row else None

    def indexed_topic(self, version, list_id):
        """The single grounded primary, separate from a person's choice (including an empty one)."""
        row = self.db.execute("""SELECT value FROM content_tags WHERE version=? AND axis='topic'
                                AND source='ai' AND tagger=? AND list_id=?""", (version, INDEXED_TOPIC, list_id)).fetchone()
        return row[0] if row else None

    def clear_indexed_topic(self, version):
        """An explicit request to classify this version again invalidates only the old automatic vote."""
        with self.db:
            return self.db.execute("""DELETE FROM content_tags WHERE version=? AND axis='topic'
                                      AND source='ai' AND tagger=?""", (version, INDEXED_TOPIC)).rowcount

    def indexed_topic_ids(self, collection):
        return {row[0] for row in self.db.execute("""
            SELECT DISTINCT t.value FROM content_tags t JOIN documents d ON d.version=t.version
            WHERE d.collection=? AND t.axis='topic' AND t.source='ai' AND t.tagger=?
              AND NOT EXISTS (SELECT 1 FROM topic_assignments a WHERE a.collection=d.collection
                              AND a.document_id=d.document_id)""",
            (collection, INDEXED_TOPIC))}

    def keep_indexed_topic(self, collection, document, version, list_id, evidence_id, topic_id, *,
                           proposal, data_revision, validate, replacing=None):
        """Publish the name and assignment together. Never convert it to a manual decision."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.data_revision() != data_revision:
                return False
            if (self.topic_assignment_stamp(collection, document) != replacing
                    or self.indexed_topic(version, list_id)):
                return True
            if not validate():
                return True
            if proposal is not None:
                topic_id = self._insert_editor_topic(collection, _clean_name(proposal), None, INDEXED_TOPIC)
            self.db.execute("""INSERT OR REPLACE INTO content_tags VALUES (?,'topic',?,'ai',?,?,?,?)""",
                            (version, topic_id, evidence_id, INDEXED_TOPIC, list_id, _now()))
            if replacing is not None:
                # Commit the replacement and removal together. A failed write keeps the original selection.
                self.db.execute("DELETE FROM topic_local_forms WHERE document_id=?", (document,))
                self.db.execute("DELETE FROM topic_assignments WHERE collection=? AND document_id=?",
                                (collection, document))
            return True

    def local_topic_forms(self, document, version):
        return [list(row) for row in self.db.execute(
            """SELECT topic_id,label,form FROM topic_local_forms WHERE document_id=? AND version=?
               ORDER BY topic_id,form""", (document, version))]

    def topic_recommendations(self, document, version, profile):
        row = self.db.execute("SELECT result FROM topic_recommendations WHERE document_id=? AND version=? AND profile=?",
                              (document, version, profile)).fetchone()
        if not row:
            return None
        result = json.loads(row["result"])
        if forms := self.local_topic_forms(document, version):
            result["linked_forms"] = forms
        return result

    def topic_peers(self, scope, document):
        """Current, authorized peer summaries only. Never load their quotations."""
        rows = self.db.execute(self._VISIBLE_VERSIONS + """
            SELECT json_extract(r.result,'$.topic_summary') AS summary,
                   COALESCE(a.topics_json, (SELECT json_array(t.value) FROM content_tags t
                       WHERE t.version=v.version AND t.axis='topic' AND t.source='ai' AND t.tagger=:tagger
                         AND t.list_id=(SELECT list_id FROM topic_lists WHERE collection=:collection
                                        ORDER BY created_at DESC, rowid DESC LIMIT 1))) AS chosen
            FROM visible v
            LEFT JOIN topic_recommendations r ON r.document_id=v.document_id AND r.version=v.version
            LEFT JOIN topic_assignments a ON a.document_id=v.document_id AND a.collection=:collection
            WHERE v.document_id<>:target AND NOT EXISTS
                (SELECT 1 FROM superseded s WHERE s.document_id=v.document_id)
            ORDER BY v.document_id
            """, authorization_params(scope.identity) | {"collection": scope.collection,
                 "ids": self.scope_ids(scope.document_ids), "target": document, "tagger": INDEXED_TOPIC})
        for summary, chosen in rows:
            yield (json.loads(summary) if summary else None, json.loads(chosen) if chosen else [])

    def data_revision(self):
        return self.db.execute("PRAGMA data_version").fetchone()[0]

    def keep_topic_recommendations(self, document, version, profile, result, *, data_revision):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.data_revision() != data_revision:
                return
            self.db.execute("""INSERT OR REPLACE INTO topic_recommendations
                SELECT document_id,version,?,? FROM documents WHERE document_id=? AND version=?""",
                (profile, json.dumps(result, ensure_ascii=False), document, version))

    def add_confirmed_topic(self, collection, document, topic, *, previous, fallback, editor, validate,
                            proposed_name=None, linked_form=None, remember_alias=False):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if not validate():
                return False
            row = self.db.execute("SELECT topics_json FROM topic_assignments WHERE collection=? AND document_id=?",
                                  (collection, document)).fetchone()
            current = json.loads(row["topics_json"]) if row else None
            if current != previous:
                return current is not None and topic in current
            values = list(fallback if current is None else current)
            if topic not in values and len(values) >= 3:
                return False
            if proposed_name is not None:
                # Revalidated by the request handler in this same transaction.
                topic = self._insert_editor_topic(collection, _clean_name(proposed_name), None, editor)
            elif linked_form is not None:
                # Only a separate explicit instruction can make this a workspace alias.
                label = self.db.execute("SELECT name FROM editor_topics WHERE collection=? AND topic_id=? AND hidden=0",
                                        (collection, topic)).fetchone()
                if label is None:
                    return False
                if remember_alias:
                    self._change_topic_alias(collection, topic, linked_form, editor)
                self.db.execute("""INSERT OR IGNORE INTO topic_local_forms
                    SELECT document_id,version,?,?,? FROM documents WHERE document_id=? AND collection=?""",
                    (topic, label[0], linked_form, document, collection))
            if topic in values:
                return True
            self.db.execute("INSERT OR REPLACE INTO topic_assignments VALUES (?,?,?,?,?)",
                            (collection, document, json.dumps([*values, topic]), editor, _now()))
            return True

    def replace_tags(self, version: str, source: str, axes: Iterable[str], rows: list[TagRow], *,
                     validate=None) -> bool:
        """In one transaction, replace what one source kept for these axes of one original with `rows`."""
        axes, stamp = list(axes), _now()
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if validate is not None and not validate():
                return False
            self.db.executemany("DELETE FROM content_tags WHERE version=? AND source=? AND axis=?",
                                [(version, source, axis) for axis in axes])
            self.db.executemany("INSERT OR REPLACE INTO content_tags VALUES (?,?,?,?,?,?,?,?)",
                                [(version, r.axis, r.value, r.source, r.evidence_id, r.tagger, r.list_id, stamp)
                                 for r in rows])
        return True

    def tags_for(self, versions: Iterable[str]) -> dict[str, list[TagRow]]:
        found: dict[str, list[TagRow]] = {}
        for version in dict.fromkeys(versions):
            for r in self.db.execute("SELECT axis,value,source,evidence_id,tagger,list_id FROM content_tags "
                                     "WHERE version=? ORDER BY axis,value,source", (version,)):
                found.setdefault(version, []).append(TagRow(*tuple(r)))
        return found

    def tag_state(self, version: str, source: str) -> set[tuple[str, str | None]]:
        """The (tagger, list id) pairs kept for one original by one source, to decide whether tagging is current."""
        return {(r["tagger"], r["list_id"]) for r in self.db.execute(
            "SELECT DISTINCT tagger,list_id FROM content_tags WHERE version=? AND source=?", (version, source))}
