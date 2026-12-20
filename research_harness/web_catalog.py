"""Approved documents, per-principal upload lists, and registration visibility."""

from dataclasses import dataclass, field, replace
import json
from pathlib import Path
import sqlite3

from . import ai_doc_analysis, dense, kure, term_index
from .authorization import AccessScope, DocumentPolicy, GRADES, grade_rank, principal_id
from .catalog_state import Relationship
from .content_tags import check_axis_tags, effective_tags, load_taxonomy
from .contracts import Failure, stable_id
from .events import Events
from .guest_workspaces import windows_disk_path
from .storage import Catalog, prune_decoded
from .web_contract import DIGEST, KEY, UPLOAD_GRADE


# User uploads stored alongside their local file registry.
UPLOAD_LIST = "uploads.json"
UPLOAD_NOTE = "이 PC에서 사용자가 올린 파일"


@dataclass(frozen=True)
class Approved:
    id: str
    label: str
    path: Path
    sha: str
    rights: str
    rights_note: str | None
    collection: str
    policy: DocumentPolicy
    relationship: Relationship | None
    classification: str | None = None
    tags: tuple[str, ...] = ()
    axis_tags: dict[str, tuple[str, ...]] = field(default_factory=dict)
    grade: int = 0   # access grade rank (authorization.grade_rank): visible to a user at this rank or above

    # Presentation history for personal uploads. Each copy retains its own access, deletion and backup lifecycle.
    edition_root: str | None = None

    @property
    def format(self):
        return self.path.suffix.removeprefix(".").lower()

    @property
    def document_id(self):
        return stable_id("doc", self.collection, self.format, self.sha)

    def listing(self):
        result = {"id": self.id, "label": self.label, "format": self.format}
        if self.tags:
            result["tags"] = self.tags
        return result


def load_approved(path):
    records = {}
    for row in json.loads(path.read_text(encoding="utf-8-sig"))["documents"]:
        relation = row.get("relationship")
        tags = row.get("tags", [])
        if not isinstance(tags, list) or any(not isinstance(tag, str) or not tag.strip() or len(tag) > 64
                                             for tag in tags):
            raise ValueError("Invalid content tags")
        # Older approved lists may carry a retired facet. Keep the file intact.
        raw_axes = row.get("axis_tags", {})
        if isinstance(raw_axes, dict) and "issuer" in raw_axes:
            raw_axes = {k: v for k, v in raw_axes.items() if k != "issuer"}
        axis_tags = check_axis_tags(raw_axes, load_taxonomy())
        if relation is not None and (not isinstance(relation,dict)
                                     or relation.keys() - {"kind","target_document_id","provenance"}):
            raise ValueError("Invalid approved relationship")
        relation = Relationship.from_fields(relation.get("kind"),relation.get("target_document_id"),
                                           relation.get("provenance")) if relation else None
        try:
            grade = grade_rank(row.get("access_grade", GRADES[0]))
        except Failure as error:
            raise ValueError("Invalid approved manifest") from error
        item = Approved(id=row["id"], label=row["label"], path=path.parent / row["path"], sha=row["sha256"],
                        rights=row["rights"], rights_note=row.get("rights_note"), collection=row["collection"],
                        policy=DocumentPolicy.from_cli(row["allow"], row.get("deny", [])), relationship=relation,
                        classification=row.get("classification"), tags=tuple(tags),
                        axis_tags=axis_tags, grade=grade, edition_root=row.get("edition_root"))
        if (not KEY.fullmatch(item.id) or item.id in records or not DIGEST.fullmatch(item.sha)
                or (item.edition_root is not None and (not isinstance(item.edition_root, str)
                    or not KEY.fullmatch(item.edition_root) or not item.edition_root.startswith("up-")))
                or any(previous.document_id==item.document_id for previous in records.values())
                or item.rights not in ("public", "approved-local", "synthetic")
                or item.classification not in (None, "public", "restricted", "unclassified")
                or item.collection not in ("domain", "synthetic", "benchmark")
                or (item.rights == "synthetic") != (item.collection == "synthetic")):
            raise ValueError("Invalid approved manifest")
        records[item.id] = item
    return records


def load_topic_editors(path: Path) -> frozenset[str]:
    """The principals who may change topics, from `{"editors": [...]}` (design §4). A missing file, another shape or
    an empty list raises ValueError: the server does not start on an operator's mistake."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        editors = data.get("editors") if isinstance(data, dict) and data.keys() == {"editors"} else None
        if not isinstance(editors, list) or not editors or any(not isinstance(value, str) for value in editors):
            raise ValueError("Invalid topic editors")
        return frozenset(principal_id(value) for value in editors)
    except (OSError, ValueError, Failure) as error:
        raise ValueError("Invalid topic editors") from error


class SourceCatalog:
    """Maintain the workspace's sources and their visible versions."""

    def upload_editions(self, catalog, versions):
        """Number only registered copies visible to this principal. An unsuccessful upload cannot take the lead."""
        groups = {}
        for item in self.sources.values():
            if item.id.startswith("up-") and versions.get(item.document_id) == (item.sha, True):
                if item.edition_root and item.format == "pdf":
                    progress = catalog.pdf_progress(item.document_id)
                    if progress and progress["state"] != "complete":
                        # A progressive PDF has a ready row before extraction can fail or be cancelled.
                        continue
                groups.setdefault(item.edition_root or item.id, []).append(item)
        marks = {}
        for group in groups.values():
            if len(group) > 1:
                for number, item in enumerate(group[:-1], start=1):
                    marks[item.id] = f"이전 판본 {number}"
                marks[group[-1].id] = "대표 판본"
        return marks

    def edition_labels(self, catalog, versions):
        """Distinguish identically named files in results, reader context and citations."""
        marks = self.upload_editions(catalog, versions)
        labels = dict(self.labels)
        for item in self.sources.values():
            mark = marks.get(item.id)
            if not mark and versions.get(item.document_id) == (item.sha, False):
                mark = "이전 판본"
            if mark:
                labels[item.document_id] = f"{item.label} · {mark}"
        return labels

    def add_upload(self, digest, fmt, label, original, grade=0, *, edition_root=None, catalog=None):
        """Keep an uploaded file that no approved list names, and add it to this server's sources.

        The file is stored as <digest>.<format> in the upload folder and recorded in its list, so it is there again
        after a restart. It is allowed for this principal only.
        `grade` is the access grade rank the uploader chose; it is kept in the list as the grade id.
        """
        key = f"up-{digest[:24]}-{fmt}"
        with self.upload_lock:
            item = self.all_sources.get(key)
            if item is not None:
                return key
            path = self.upload_dir / f"{digest}.{fmt}"
            kept = self.upload_dir / UPLOAD_LIST
            rows = json.loads(kept.read_text(encoding="utf-8"))["documents"] if kept.exists() else []
            if any(row["id"] == key for row in rows):
                # Kept before for another principal sharing this folder: that upload stays theirs.
                return None
            size = original.stat().st_size if isinstance(original, Path) else len(original)
            self.ensure_upload_budget(size, catalog=catalog)
            created = not path.exists()
            if created and isinstance(original, Path):
                original.replace(path)
            elif created:
                partial = path.with_suffix(path.suffix + ".part")
                try:
                    partial.write_bytes(original)
                    partial.replace(path)
                finally:
                    partial.unlink(missing_ok=True)
            item = Approved(id=key, label=label, path=path, sha=digest, rights="approved-local",
                            rights_note=UPLOAD_NOTE, collection=self.collection,
                            policy=DocumentPolicy.from_cli([self.principal], []), relationship=None,
                            grade=grade, edition_root=edition_root)
            row = {"id": key, "label": label, "path": path.name, "sha256": digest,
                   "rights": "approved-local", "rights_note": UPLOAD_NOTE, "collection": self.collection,
                   "allow": [self.principal], "deny": [], "access_grade": GRADES[grade]}
            if edition_root is not None:
                row["edition_root"] = edition_root
            rows.append(row)
            try:
                self._keep_uploads(kept, rows)
            except OSError:
                if created:
                    path.unlink(missing_ok=True)
                raise
            self._put_source(item)
        return key

    def set_upload_grade(self, key, grade):
        """The uploader sends a file kept before again with another grade: record the new grade (design §4.3).

        Called only for an upload this user can see now, so a report above the user's grade keeps its grade."""
        with self.upload_lock:
            item = self.sources.get(key)
            if item is None or not key.startswith("up-") or item.grade == grade:
                return
            kept = self.upload_dir / UPLOAD_LIST
            rows = json.loads(kept.read_text(encoding="utf-8"))["documents"]
            for row in rows:
                if row["id"] == key:
                    row["access_grade"] = GRADES[grade]
            self._keep_uploads(kept, rows)
            self._put_source(replace(item, grade=grade))
            self.visual_previews.invalidate_documents({item.document_id})
            self.manual_regions.forget_version(item.sha)
            self.topic_form_cache = {}
            kure.forget(self.db)

    @staticmethod
    def _keep_uploads(kept, rows):
        partial = kept.with_suffix(".json.part")
        partial.write_text(json.dumps({"documents": rows}, ensure_ascii=False, indent=1), encoding="utf-8")
        partial.replace(kept)

    def _upload_stamp(self):
        """What the upload list file is now (change time and size), or None without one."""
        if self.upload_dir is None:
            return None
        try:
            found = (self.upload_dir / UPLOAD_LIST).stat()
        except OSError:
            return None
        return found.st_mtime_ns, found.st_size

    def notice_withdrawals(self, catalog) -> dict | None:
        """After a `catalog-withdraw` while this server runs (2026-12-09), drop what this process keeps of the
        withdrawn pages: decoded readings (with their text), word counts and page vectors. The catalog no longer
        returns those pages, so no answer used them; this lets them leave memory too instead of at the next start.
        One small read per request; the pruning only when the count has changed. Never raises."""
        try:
            count = catalog.withdrawals()
        except sqlite3.Error:
            return None
        if count == self.withdrawals_seen:
            return None
        first, self.withdrawals_seen = self.withdrawals_seen is None, count
        if first:
            # Nothing is kept yet that the catalog lacks: the start's warm-up (warm_caches) records the count before
            # it reads anything, and without it the caches are filled from this catalog by requests after this one.
            return None
        self.topic_form_cache = {}
        self.feedback.invalidate_comparisons()
        self.visual_previews.invalidate_all()
        self.manual_regions.clear()
        kure.forget(self.db)
        try:
            active_rows = {
                r["document_id"]: r["version"]
                for r in catalog.db.execute("SELECT document_id, version FROM documents WHERE extraction_status='ready'")
            }
            dropped = {"readings": prune_decoded(catalog), "word_counts": term_index.prune(catalog),
                       "vectors": dense.prune_vectors(),
                       "ai_analyses": ai_doc_analysis.prune(self.ai_analysis_dir, active_rows)}
        except sqlite3.Error:
            return None
        self.coverage_kept = None
        Events(self.events).emit("withdrawn_pages", "dropped", 0.0, dropped)
        return dropped

    def forget_withdrawn_uploads(self) -> int:
        """Drop uploads whose row left the upload list while this server runs (`catalog-withdraw` removes the row with
        the document, 2026-12-09), so they leave the listing, the scope and the model's documents at once instead of
        at the next start. Checked on every request: one stat of the list file unless it changed."""
        stamp = self._upload_stamp()
        if stamp == self.upload_stamp:
            return 0
        with self.upload_lock:
            kept = self.upload_dir / UPLOAD_LIST
            try:
                ids = {row["id"] for row in json.loads(kept.read_text(encoding="utf-8"))["documents"]}
            except FileNotFoundError:
                ids = set()
            except (OSError, ValueError, KeyError, TypeError):
                return 0   # being written: the next request reads it again
            with self.lock:
                gone = [key for key in self.all_sources if key.startswith("up-") and key not in ids]
                if gone:
                    gone_items = [self.all_sources[key] for key in gone if key in self.all_sources]
                    self.visual_previews.invalidate_documents({item.document_id for item in gone_items})
                    for item in gone_items:
                        self.manual_regions.forget_version(item.sha)
                    kure.forget(self.db)
                    self.topic_form_cache = {}
                    self.all_sources = {key: item for key, item in self.all_sources.items() if key not in gone}
                    self._rebuild_views()
                self.upload_stamp = stamp
        return len(gone)

    def _put_source(self, item):
        """Add or replace one uploaded source, with every view derived from the sources."""
        with self.lock:
            previous = self.all_sources.get(item.id)
            self.all_sources = dict(self.all_sources, **{item.id: item})
            self._rebuild_views()
            if previous is not None and previous.grade != item.grade:
                self.reader_epoch += 1
                for state in self.sessions.values():
                    state.forget_documents({item.document_id})

    def _rebuild_views(self):
        """Derive the views from `all_sources`: the sources, scope and labels hold the reports at or below the user's
        grade; the upload lookups hold every source this principal may have, so bytes of a report above the grade are
        never taken as a new upload."""
        sources = {key: item for key, item in self.all_sources.items() if item.grade <= self.identity.grade}
        self.sources = sources
        self.scope = AccessScope(self.identity, self.collection,
                                 frozenset(item.document_id for item in sources.values()))
        self.labels = {item.document_id: item.label for item in sources.values()}
        self.upload_sources = {(item.sha, item.format): item for item in self.all_sources.values()}
        self.upload_digests = {sha for sha, _ in self.upload_sources}

    def visible_source(self, catalog, key):
        item = self.sources.get(key)
        # A listed report not registered yet has no catalog row to filter by grade: compare the list's grade here.
        if (item is not None and item.grade <= self.identity.grade
                and catalog.registration_available(self.identity, item.document_id, item.relationship)):
            return item
        return None

    def current_versions(self, catalog):
        """Document id -> current version, for the documents of this server's scope only."""
        scope = self.scope
        return {doc: version for doc, (version, current)
                in catalog.visible_versions(scope.identity, scope.collection, scope.document_ids).items() if current}

    def content_tags(self, catalog):
        """Content tags of the current versions this server may show (content_tags.effective_tags), and the count of
        manual topic ids the current topic list no longer knows. Tags are hints: they never narrow a search or shelf."""
        return effective_tags(catalog, {item.document_id: item for item in self.sources.values()},
                              self.current_versions(catalog))

    def source_ids(self):
        """Document id -> approved-list id, for the documents of this server's list."""
        return {item.document_id: key for key, item in self.sources.items()}

    def own_upload(self, key) -> bool:
        """Whether `key` is a file this server's principal uploaded (its uploads are the only "up-" sources it has)."""
        return isinstance(key, str) and key.startswith("up-") and key in self.sources

    def _failure_marker(self, item):
        # Only the persistent upload directory needs a restart hint. Never infer
        # failure from a missing catalog entry (it could simply be unregistered).
        if (self.guest or self.upload_dir is None or item.sha in self.listed_digests
                or item.id != f"up-{item.sha[:24]}-{item.format}"
                or item.path != self.upload_dir / f"{item.sha}.{item.format}"):
            return None
        return self.upload_dir / f".{item.path.name}.failed"

    def restored_upload_failures(self):
        jobs = {}
        for key, item in self.all_sources.items():
            marker = self._failure_marker(item)
            if marker and marker.is_file():
                jobs[key] = {"status": "failed", "source_id": key, "error": "registration_failed"}
        return jobs

    def remember_upload_failure(self, item, failed):
        marker = self._failure_marker(item)
        if marker is None:
            return
        try:
            if failed:
                marker.touch(exist_ok=False)
            else:
                marker.unlink(missing_ok=True)
        except OSError:
            # An unavailable status cache must not change the actual registration result.
            pass

    def discard_failed_upload(self, catalog, key):
        """Discard only an unpublished upload in this workspace, even if the screen is stale."""
        with self.upload_lock, self.lock:
            if self.upload_dir is None or self.identity.grade != UPLOAD_GRADE or not self.own_upload(key):
                return False
            item = self.visible_source(catalog, key)
            job = self.jobs.get(key)
            if (not item or not job or job.get("status") not in ("failed", "unsupported")
                    or catalog.document_grade(item.document_id) is not None
                    or item.sha in self.listed_digests or key != f"up-{item.sha[:24]}-{item.format}"
                    or item.path != self.upload_dir / f"{item.sha}.{item.format}"):
                return False
            # An approved original, another user's upload and a successfully published edition must survive.
            kept = self.upload_dir / UPLOAD_LIST
            rows = json.loads(kept.read_text(encoding="utf-8"))["documents"]
            matches = [row for row in rows if row["id"] == key]
            if (len(matches) != 1 or matches[0].get("path") != item.path.name
                    or matches[0].get("sha256") != item.sha or matches[0].get("allow") != [self.principal]):
                return False
            topics = catalog.topic_assignments(self.collection).get(item.document_id)
            self._keep_uploads(kept, [row for row in rows if row["id"] != key])
            try:
                if topics is not None:
                    catalog.set_topic_assignment(self.collection, item.document_id, None, editor=self.principal)
                item.path.unlink(missing_ok=True)
            except (OSError, sqlite3.Error):
                self._keep_uploads(kept, rows)
                if topics is not None:
                    catalog.set_topic_assignment(self.collection, item.document_id, topics, editor=self.principal)
                raise
            self.remember_upload_failure(item, False)
            self.jobs.pop(key, None)
            self.all_sources = {k: source for k, source in self.all_sources.items() if k != key}
            self._rebuild_views()
        if self.topic_luna:
            self.topic_luna.grant(item.document_id, None)
        return True

    def registration(self, catalog, key):
        """The registration state of `key`, or None when it left the sources meanwhile (the grade was lowered)."""
        item = self.sources.get(key)
        if item is None:
            return None
        found = catalog.registration(self.identity, item.document_id)
        if found:
            detail = dict(found, status="ready", source_id=key)
            progress = catalog.pdf_progress(item.document_id)
            if progress is not None:
                detail["indexing"] = progress
            if self.semantic_status and (meaning := self.semantic_status(item.document_id)):
                detail["semantic"] = meaning
            stats = ai_doc_analysis.document_text_stats(
                catalog, item.document_id, found["format"], indexing=progress, version=found["version"]
            )
            if stats["needs_ai_analysis"]:
                detail["needs_ai_analysis"] = True
                detail["text_chars"] = stats["text_chars"]
                if stats["page_count"] is not None:
                    detail["page_count"] = stats["page_count"]
                if stats["large_document_warning"]:
                    detail["large_document_warning"] = True
            if (saved := ai_doc_analysis.summary_meta(self.ai_analysis_dir, item.document_id, found["version"])) is not None:
                detail["ai_analysis"] = saved
            return detail
        with self.lock:
            job = self.jobs.get(key)
        if job and job["status"]!="ready":
            return job
        return {"status":"empty","source_id":key}


def forget_upload(path, list_id) -> str:
    """Remove an uploaded copy and its row in the upload folder's list after its document left the catalog:
    "removed", or "not_removed" when the file or list could not be changed (left for the operator)."""
    path = Path(path)
    path = windows_disk_path(path.parent) / path.name
    kept = path.parent / UPLOAD_LIST
    try:
        if kept.exists():
            rows = json.loads(kept.read_text(encoding="utf-8"))["documents"]
            left = [row for row in rows if row.get("id") != list_id]
            if len(left) != len(rows):
                SourceCatalog._keep_uploads(kept, left)
        path.unlink(missing_ok=True)
    except (OSError, ValueError, KeyError):
        return "not_removed"
    return "removed"


def record_upload_files(db, upload_dir) -> int:
    """Record the copies of uploads registered before their place was kept (`storage.UPLOAD_FILES`)."""
    kept = Path(upload_dir) / UPLOAD_LIST
    if not kept.exists():
        return 0
    recorded = 0
    with Catalog(db) as catalog:
        for key, item in load_approved(kept).items():
            if catalog.upload_file(item.document_id) is None:
                recorded += catalog.keep_upload_file(item.document_id, str(item.path.resolve()), key)
    return recorded
