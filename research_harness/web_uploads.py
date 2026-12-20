"""Document upload, registration and consent for topic review."""
from hashlib import sha256
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from urllib.parse import unquote

from .authorization import GRADES, grade_rank
from .capacity import BLOCK_BYTES
from .guest_workspaces import MAX_UPLOAD_BYTES
from .storage import TopicNameError
from .web_contract import MAX_UPLOAD, MEDIA, UPLOAD_GRADE, UPLOAD_LABEL, InvalidTopic, SimilarTopic


class UploadRoutes:
    def upload(self, catalog):
        formats = self.headers.get_all("X-Document-Format", [])
        lengths = self.headers.get_all("Content-Length", [])
        if (self.headers.get_content_type() != "application/octet-stream"
                or self.headers.get("Transfer-Encoding") or len(formats) != 1 or len(lengths) != 1
                or not re.fullmatch(r"[0-9]{1,10}",lengths[0])):
            raise ValueError("Invalid upload headers")
        fmt = formats[0]
        size = int(lengths[0])
        # "X-Document-Topics" (2026-12-09): the uploader's own topics, percent-encoded JSON {"topics": [ids],
        # "names": [new names]}; without it the AI chooses (while one is attached).
        person = self.headers.get_all("X-Document-Topics", [])
        if len(person) > 1:
            raise ValueError("Invalid upload headers")
        if person:
            try:
                person = json.loads(unquote(person[0], errors="strict"))
            except (UnicodeDecodeError, ValueError):
                person = None
            if (not isinstance(person, dict) or not set(person).intersection({"topics", "names"})
                    or not set(person) <= {"topics", "names", "separate"}):
                return self.json(400, {"status": "failed", "error": "invalid_topic"})
        else:
            person = None
        max_upload = self.app.capacity.file_bytes(fmt) if self.app.capacity else (MAX_UPLOAD_BYTES if self.app.guest else MAX_UPLOAD)
        if size > max_upload:
            error = "workspace_upload_too_large" if self.app.guest else "upload_too_large"
            return self.json(413, {"status": "failed", "error": error})
        if size == 0:
            raise ValueError("Empty upload")
        if self.app.capacity:
            return self.stream_upload(catalog, fmt, size, person)
        try:
            original = self.read_body(size)
        except TimeoutError:
            return self.json(408,{"status":"failed","error":"upload_incomplete"})
        if len(original) != size:
            return self.json(400,{"status":"failed","error":"upload_incomplete"})
        # Closing with unread request bytes can reset the connection on Windows.
        # Only the highest grade may upload; the uploader names the report's grade (missing: the lowest for a new
        # upload, the stored grade for one kept before). Both are checked after the body is read and before anything
        # is kept.
        if self.app.identity.grade != UPLOAD_GRADE:
            return self.json(403,{"status":"denied","error":"upload_grade_required"})
        grades = self.headers.get_all("X-Document-Grade", [])
        if len(grades) > 1 or (grades and grades[0] not in GRADES):
            raise ValueError("Invalid upload grade")
        grade = grade_rank(grades[0]) if grades else None
        if fmt not in MEDIA:
            return self.json(422,{"status":"unsupported","error":"unsupported_format"})
        return self.accept_uploaded(catalog, fmt, original, sha256(original).hexdigest(), grade, person)

    def stream_upload(self, catalog, fmt, size, person):
        if fmt not in MEDIA:
            return self.json(422, {"status": "unsupported", "error": "unsupported_format"})
        grades = self.headers.get_all("X-Document-Grade", [])
        if len(grades) > 1 or (grades and grades[0] not in GRADES):
            raise ValueError("Invalid upload grade")
        grade = grade_rank(grades[0]) if grades else None
        with self.app.upload_lock:
            self.app.ensure_upload_budget(size, catalog=catalog)
        staged = None
        digest = sha256()
        try:
            with NamedTemporaryFile(dir=self.app.upload_dir, prefix=".upload-", suffix=".part", delete=False) as file:
                staged = Path(file.name)
                remaining = size
                while remaining:
                    chunk = self.read_body(min(remaining, BLOCK_BYTES))
                    if not chunk:
                        return self.json(400, {"status": "failed", "error": "upload_incomplete"})
                    file.write(chunk)
                    digest.update(chunk)
                    remaining -= len(chunk)
            if self.request_stale():
                return self.denied()
            return self.accept_uploaded(catalog, fmt, staged, digest.hexdigest(), grade, person)
        except TimeoutError:
            return self.json(408, {"status": "failed", "error": "upload_incomplete"})
        finally:
            if staged is not None:
                staged.unlink(missing_ok=True)

    def finish_registration(self, catalog, key, original=None, *, retry=False):
        if self.app.capacity is None:
            return self.json(*self.app.publish(catalog, key, original))
        found = self.app.registration(catalog, key)
        if found and found["status"] == "ready":
            progress = found.get("indexing")
            if retry and progress and progress["state"] in ("cancelled", "failed"):
                return self.json(*self.server.accounts.queue_registration(self.guest_job_scope, key, catalog))
            if not progress or (retry and progress["state"] == "complete"):
                self.app.background_index(found["document_id"], retry=retry)
                if retry and self.app.background_visual and found.get("format") == "pdf":
                    self.app.background_visual(self.app.sources[key])
            return self.json(200, found)
        return self.json(*self.server.accounts.queue_registration(self.guest_job_scope, key, catalog))

    def upload_review(self, catalog, key, person):
        reviewer = self.app.topic_luna
        if not reviewer:
            return
        item = self.app.visible_source(catalog, key)
        if not item or not self.app.own_upload(key):
            return
        requested = self.headers.get_all("X-Topic-Review" if reviewer.broker.uses_api else "X-Topic-Luna", [])
        connection = self.headers.get("X-Topic-Connection")
        required = self.app.auto_topics and person is None and (reviewer.require_all or requested == ["required"])
        allowed = (self.app.luna_review_available and reviewer.accepts(connection)
                   and requested in (["public"], ["required"]) and person is None
                   and item.grade == 0 and item.grade < self.app.external_block and item.format in ("pdf", "pptx", "docx")
                   and item.document_id not in catalog.topic_assignments(self.app.collection))
        # Opting into a fresh check on re-upload must not restore an earlier local decision.
        if required and allowed and catalog.clear_indexed_topic(item.sha):
            self.app.indexed_topic_revision += 1
        changed = reviewer.grant(item.document_id, item.sha if allowed else None,
                                 required=required, renew=required and allowed, connection_id=connection)
        if changed and allowed and self.app.current_versions(catalog).get(item.document_id) == item.sha:
            self.app.background_index(item.document_id, refresh_topics=True)

    def accept_uploaded(self, catalog, fmt, original, digest, grade, person):
        targets = self.headers.get_all("X-Document-Replaces", [])
        if len(targets) > 1:
            raise ValueError("Invalid replacement")
        target = None
        if targets:
            target = self.app.visible_source(catalog, targets[0])
            if (self.app.upload_dir is None or not target or not self.app.own_upload(target.id)
                    or target.path != self.app.upload_dir / f"{target.sha}.{target.format}"):
                return self.denied()
            versions = self.version_snapshot(catalog)
            if (target.format != fmt or versions.get(target.document_id) != (target.sha, True)
                    or self.app.upload_editions(catalog, versions).get(target.id, "").startswith("이전")):
                return self.json(409, {"status": "failed", "error": "edition_target_changed"})
            if grade is None:
                grade = target.grade
            if grade != target.grade or catalog.document_grade(target.document_id) != grade:
                return self.json(409, {"status": "failed", "error": "edition_grade_mismatch"})
        entry = self.app.upload_sources.get((digest,fmt))
        if entry is not None and self.app.visible_source(catalog, entry.id) is not None:
            if target:
                # A duplicate must never move an older copy to the front or change its permissions.
                if entry.id == target.id:
                    return self.json(200, self.app.registration(catalog, entry.id))
                if (entry.edition_root != (target.edition_root or target.id) or entry.grade != grade
                        or entry.document_id in versions):
                    return self.json(409, {"status": "failed", "error": "edition_already_registered"})
            if self.app.upload_dir is not None and grade is not None:
                self.app.set_upload_grade(entry.id, grade)
            refused = self.uploader_topics(catalog, entry.id, person)
            if not refused:
                self.upload_review(catalog, entry.id, person)
            return refused or self.finish_registration(catalog, entry.id, original)
        if digest in self.app.upload_digests and any(
                item.sha == digest and self.app.visible_source(catalog, item.id)
                for item in self.app.upload_sources.values()):
            return self.json(422,{"status":"failed","error":"upload_format_mismatch"})
        # Bytes the approved list names but this principal may not read stay refused; anything else is kept and
        # registered when the server accepts uploads.
        if self.app.upload_dir is None or digest in self.app.upload_digests or digest in self.app.listed_digests:
            return self.denied()
        names = self.headers.get_all("X-Document-Label", [])
        try:
            label = unquote(names[0], errors="strict").strip() if len(names) == 1 else ""
        except UnicodeDecodeError:
            label = ""
        if not UPLOAD_LABEL.fullmatch(label):
            label = f"올린 파일 {digest[:8]}"
        if target:
            if target.label.casefold() != label.casefold():
                return self.json(409, {"status": "failed", "error": "edition_target_changed"})
            label = target.label
        if person is not None:
            # The choice is checked before anything is kept: a bad one leaves no file behind.
            try:
                ids, names = person.get("topics", []), person.get("names", [])
                self.app.decide_topics(catalog, ids, names, preview=True, separate=person.get("separate"))
            except SimilarTopic:
                return self.json(409, {"status": "failed", "error": "topic_choice_required"})
            except (InvalidTopic, TopicNameError, TypeError):
                return self.json(400, {"status": "failed", "error": "invalid_topic"})
        options = {"edition_root": target.edition_root or target.id} if target else {}
        key = self.app.add_upload(digest, fmt, label, original, 0 if grade is None else grade, catalog=catalog, **options)
        if key is None:
            return self.denied()
        refused = self.uploader_topics(catalog, key, person)
        if not refused:
            self.upload_review(catalog, key, person)
        return refused or self.finish_registration(catalog, key, original)

    def uploader_topics(self, catalog, key, person):
        """Keep the uploader's topics for their file before it is registered (so the AI does not add one for it);
        None when kept or not given, else the refusal to send."""
        if person is None or not self.app.own_upload(key):
            return None
        try:
            topics = self.app.decide_topics(catalog, person.get("topics", []), person.get("names", []),
                                            separate=person.get("separate"))
        except SimilarTopic:
            return self.json(409, {"status": "failed", "error": "topic_choice_required"})
        except (InvalidTopic, TopicNameError):
            return self.json(400, {"status": "failed", "error": "invalid_topic"})
        doc = self.app.all_sources[key].document_id
        self.topic_event(["assign"], lambda meta: catalog.set_topic_assignment(
            self.app.collection, doc, topics, editor=self.app.principal), document_id=doc, count=len(topics))
        return None
