"""Recipient-encrypted transfer of one temporary guest workspace."""

from base64 import b64decode, b64encode
from collections import defaultdict
from dataclasses import asdict, dataclass
from hashlib import file_digest, sha256
import hmac
import json
import math
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import subprocess
from tempfile import mkdtemp, TemporaryDirectory
from time import monotonic

from . import ai_doc_analysis, dense, pdf_reading, term_index
from .authorization import GRADES
from .content_tags import load_taxonomy
from .contracts import Failure, Locator
from .guest_workspaces import MAX_CATALOG_BYTES, MAX_DOCUMENTS, MAX_ORIGINAL_BYTES, MAX_UPLOAD_BYTES, MIB, windows_disk_path
from .document_harness import (LOCATOR_KINDS, PROGRESSIVE_PDF_PARSER, REVISIONS, evidence_id,
                               batch_parser_id, evidence_namespace, parser_identity)
from .source_media import DOCX_SKETCH_METHOD, PAGE_COUNT_METHOD, PPTX_COUNT_METHOD, PPTX_SKETCH_METHOD, SKETCH_METHOD
from .storage import Catalog, Document, Evidence, TagRow
from .validation import check_original

MAX_METADATA = 16 * 1024
BLOCK = MIB
RUNTIME = Path(__file__).resolve().parent.parent / "pqc_runtime"
KEY_FIELDS = {"version", "certificate", "privateKey", "pin"}


@dataclass(frozen=True)
class BackupLimits:
    originals: int
    artifacts: int
    documents: int
    per_file: dict
    catalog: int
    disk: int

    @classmethod
    def for_capacity(cls, capacity):
        if capacity:
            return cls(capacity.originals_mib * MIB, 128 * MIB, capacity.documents,
                       {fmt: capacity.file_bytes(fmt) for fmt in LOCATOR_KINDS},
                       capacity.catalog_mib * MIB, capacity.total_mib * MIB)
        return cls(MAX_ORIGINAL_BYTES, 64 * MIB, MAX_DOCUMENTS,
                   {fmt: MAX_UPLOAD_BYTES for fmt in LOCATOR_KINDS}, MAX_CATALOG_BYTES, 8 * 1024 * MIB)

    @property
    def archive(self):
        # The format also has a bounded manifest. Reserve room for it and the Zstandard/framing overhead.
        return self.originals + self.artifacts + 16 * MIB

    def codec(self):
        return {"documents": self.documents, "bytes": self.originals + self.artifacts,
                "originals": self.originals, "artifacts": self.artifacts,
                "artifactEntry": 16 * MIB, "perFormat": self.per_file}

    def check_disk(self, root, incoming):
        # Incoming archive, authenticated compressed staging, extracted files and the candidate SQLite/journal.
        needed = 2 * incoming + self.originals + self.artifacts + 2 * self.catalog + 64 * MIB
        used = 0
        for folder, _, files in os.walk(root):
            for name in files:
                try:
                    used += Path(folder, name).stat().st_blocks * 512
                except FileNotFoundError:
                    continue
        if needed > min(self.disk - used, shutil.disk_usage(root).free):
            raise Failure("backup", "workspace_backup_disk_limit")


def configured_openssl():
    value = os.environ.get("AKASHA_PQC_OPENSSL", "")
    return value if (os.name == "posix" and value and Path(value).is_absolute() and Path(value).is_file()
                     and shutil.which("node") and (RUNTIME / "recipient_workspace_bridge.py").is_file()) else None


def provenance_key(root):
    override = os.environ.get("AKASHA_PQC_PROVENANCE_FILE")
    path = Path(override) if override else Path(root).resolve() / ".akasha-backup-provenance"
    if override and not path.is_absolute():
        raise ValueError("Backup provenance path must be absolute")
    if not override and not path.exists():
        with TemporaryDirectory(prefix=".provenance-", dir=path.parent) as temporary:
            partial = Path(temporary) / "key"
            with private_file(partial) as file:
                file.write(os.urandom(32))
                file.flush()
                os.fsync(file.fileno())
            try:
                os.link(partial, path)
            except FileExistsError:
                pass
        parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as file:
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError("Unsafe backup provenance key")
        result = file.read(33)
    if len(result) != 32:
        raise ValueError("Invalid backup provenance key")
    return result


def packed(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def password_input(value, minimum):
    if (not isinstance(value, str) or len(value) < minimum or len(value.encode()) > 768
            or any(char in value for char in "\r\n\0")):
        raise ValueError("Invalid key password")
    return value


def generate_key(stage, password, openssl):
    folder = stage / "key"
    subprocess.run(
        ["node", str(RUNTIME / "offline-share.mjs"), "keygen", "--output", str(folder)],
        input=(password + "\n" + password + "\n").encode(), timeout=30, check=True,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        env=dict(os.environ, AKASHA_OPENSSL=openssl, TMPDIR=str(stage), TEMP=str(stage), TMP=str(stage)),
    )
    return {
        "version": 1,
        "certificate": (folder / "recipient.pem").read_text(encoding="ascii"),
        "privateKey": (folder / "recipient-private.pem").read_text(encoding="ascii"),
        "pin": (folder / "fingerprint.txt").read_text(encoding="ascii").strip(),
    }


def key_recipient(key, openssl, stage, *, private):
    if (not isinstance(key, dict) or key.keys() != KEY_FIELDS or type(key["version"]) is not int
            or key["version"] != 1 or not isinstance(key["pin"], str)
            or not re.fullmatch(r"[a-f0-9]{64}", key["pin"])):
        raise ValueError("Invalid key file")
    for field, label in (("certificate", "CERTIFICATE"), ("privateKey", "ENCRYPTED PRIVATE KEY")):
        if not isinstance(key[field], str) or not re.fullmatch(
            rf"-----BEGIN {label}-----\r?\n(?:[a-zA-Z0-9+/=]+\r?\n)+-----END {label}-----\s*", key[field],
        ):
            raise ValueError("Invalid key file")
    file = stage / "recipient_certificate.pem"
    file.write_text(key["certificate"], encoding="ascii")
    result = {"openssl": openssl, "certificate": str(file), "pin": key["pin"]}
    if private:
        file = stage / "protected_private_key.pem"
        descriptor = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="ascii") as protected:
            protected.write(key["privateKey"])
        result.update(privateKey=str(file), allowExpiredForRestore=True)
    return result


def profile(fmt, kind):
    return {"schema": f"akasha-guest-{kind}-1", "extractor": parser_identity(fmt), "model": "-",
            "tokenizer": term_index.METHOD if kind == "bm25" else "-",
            "dimension": "-", "chunking": LOCATOR_KINDS[fmt], "policy": REVISIONS[fmt]}


def file_entry(path, kind, *, document=None, fmt=None):
    with path.open("rb") as file:
        digest = file_digest(file, "sha256").hexdigest()
    item = {"kind": kind, "sha256": digest, "bytes": path.stat().st_size, "path": str(path)}
    if document is not None:
        item.update(document=document, profile=profile(fmt, kind))
    return item


def write_entry(stage, bundle, doc, kind, data, limits, index_profile=None):
    path = stage / f"artifact-{len(bundle['entries'])}.json"
    used = sum(item["bytes"] for item in bundle["entries"] if item["kind"] != "original")
    remaining = min(16 * MIB, limits.artifacts - used)
    encoder = json.JSONEncoder(ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    with private_file(path) as file:
        for part in encoder.iterencode(data):
            encoded = part.encode()
            remaining -= len(encoded)
            if remaining < 0:
                raise Failure("backup", "workspace_backup_limit")
            file.write(encoded)
    entry = file_entry(path, kind, document=doc["sha256"], fmt=doc["format"])
    if index_profile is not None:
        entry["profile"] = index_profile
    bundle["entries"].append(entry)


def embedding_profile(fmt, fusion):
    identity = fusion.backup_profile() if fusion else None
    if not identity:
        return None
    model, dimension = identity
    return profile(fmt, "embedding") | {"model": model, "dimension": str(dimension),
                                       "tokenizer": "cls-l2-f32le-rowkey-v1"}


VISUAL_MEASURES = {"pdf": (PAGE_COUNT_METHOD, SKETCH_METHOD), "pptx": (PPTX_COUNT_METHOD, PPTX_SKETCH_METHOD),
                   "docx": (DOCX_SKETCH_METHOD,)}
PDF_READERS = (pdf_reading.READER_ID, pdf_reading.OFFSET_READER_ID)


def visual_caches(catalog, doc, rows):
    measures = {method: catalog.measures(doc["sha256"], method) for method in VISUAL_MEASURES.get(doc["format"], ())}
    readings = []
    if doc["format"] == "pdf":
        for row in rows:
            for method in PDF_READERS:
                present, body = catalog.page_reading(doc["sha256"], row.locator.number, method)
                if present:
                    readings.append([row.locator.number, method, body])
    measures = {method: values for method, values in measures.items() if values}
    return {"measures": measures, "readings": readings} if measures or readings else None


def restore_visual_caches(catalog, doc, rows, file, capacity):
    data = json.loads(file.read_bytes())
    locations = {row.locator.number for row in rows}
    limit = capacity.pdf_pages if capacity and doc.format == "pdf" else 5000
    reused = 0
    for method, values in data["measures"].items():
        if method not in VISUAL_MEASURES.get(doc.format, ()):
            continue
        kept = {}
        for position, value in values.items():
            if not re.fullmatch("[0-9]{1,4}", position):
                raise ValueError("Invalid visual position")
            number = int(position)
            if method in (PAGE_COUNT_METHOD, PPTX_COUNT_METHOD):
                valid = (number == 0 and type(value) in (int, float)
                         and max(locations, default=1) <= value <= limit and int(value) == value)
            else:
                valid = 1 <= number <= limit and (value is None or
                    (type(value) in (int, float) and math.isfinite(value) and value >= 0))
            if not valid:
                raise ValueError("Invalid visual measurement")
            kept[number] = value
        if catalog.keep_measures(doc.version, method, kept):
            reused += len(kept)
    for number, method, body in data["readings"]:
        if doc.format != "pdf" or method not in PDF_READERS:
            continue
        if type(number) is not int or number not in locations:
            raise ValueError("Invalid reading position")
        if body is not None:
            if not isinstance(body, dict) or set(body) != {"lines", "suspect"}:
                raise ValueError("Invalid cached PDF reading")
            for field, items in body.items():
                if field == "lines" and items is None:
                    continue
                if not isinstance(items, list) or any(not isinstance(item, str) for item in items):
                    raise ValueError("Invalid cached PDF reading")
        if catalog.keep_page_reading(doc.version, number, method, body):
            reused += 1
    return reused


def restore_ai_analysis(app, doc, source_id, label, file, capacity):
    """Validate and restore a preserved AI visual analysis record bound to `(doc.document_id, doc.version)`."""
    if getattr(app, "ai_analysis_dir", None) is None or doc.format != "pdf":
        return 0
    data = json.loads(file.read_bytes())
    limit = capacity.pdf_pages if capacity else ai_doc_analysis.ABSOLUTE_MAX_PAGES
    if (not isinstance(data, dict)
            or data.get("schema") != ai_doc_analysis.SCHEMA_VERSION
            or data.get("version") != doc.version
            or data.get("provenance") != ai_doc_analysis.PROVENANCE
            or not isinstance(data.get("pages"), list)
            or not 1 <= len(data["pages"]) <= limit):
        raise ValueError("Invalid AI analysis backup entry")
    page_count = data.get("page_count")
    if type(page_count) is not int or not len(data["pages"]) <= page_count <= limit:
        raise ValueError("Invalid AI analysis page count")
    pages = []
    for idx, raw in enumerate(data["pages"], start=1):
        if not isinstance(raw, dict):
            raise ValueError("Invalid AI analysis page")
        cleaned = ai_doc_analysis._clean_page(raw, idx)
        if not 1 <= cleaned["page_number"] <= page_count:
            raise ValueError("Invalid AI analysis page number")
        pages.append(cleaned)
    raw_usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    usage = {k: max(0, int(raw_usage.get(k) or 0)) for k in ("input_tokens", "output_tokens", "cached_input")}
    restored = {
        "schema": ai_doc_analysis.SCHEMA_VERSION,
        "document_id": doc.document_id,
        "source_id": source_id,
        "version": doc.version,
        "label": label,
        "model": str(data.get("model") or "unknown")[:160],
        "analyzed_at": str(data.get("analyzed_at") or "")[:64],
        "page_count": page_count,
        "analyzed_pages": len(pages),
        "truncated": bool(data.get("truncated")),
        "provenance": ai_doc_analysis.PROVENANCE,
        "provenance_label": ai_doc_analysis.PROVENANCE_LABEL,
        "summary": str(data.get("summary") or "").strip()[:4000],
        "pages": pages,
        "model_calls": max(0, int(data.get("model_calls") or 0)),
        "usage": usage,
    }
    ai_doc_analysis.save(app.ai_analysis_dir, restored)
    return 1


def provenance_mac(secret, documents, entries, topics, review=None):
    content = {"version": 1, "documents": documents, "entries": entries, "topics": topics}
    if review is not None:
        content["topicReview"] = review
    canonical = json.dumps(content, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hmac.digest(secret, b"akasha-guest-provenance-v1\0" + canonical.encode(), "sha256").hex()


def build_bundle(app, stage, secret, limits):
    bundle = {"documents": [], "entries": []}
    with app.memory.active(), Catalog(app.db) as catalog:
        versions = app.current_versions(catalog)
        topics = catalog.topic_assignments(app.collection)
        taxonomy = load_taxonomy()
        editor_topics = {row["topic_id"]: {"name": row["name"], "description": row["description"]}
                         for row in catalog.editor_topics(app.collection) if not row["hidden"]}
        for tid, forms in catalog.topic_aliases(app.collection).items():
            editor_topics[tid]["aliases"] = forms
        for item in app.upload_sources.values():
            if app.visible_source(catalog, item.id) is None or versions.get(item.document_id) != item.sha:
                raise Failure("backup", "workspace_registration_incomplete")
            entry = catalog.catalog_entry(item.document_id)
            progressive = item.format == "pdf" and entry["extractor"] in (PROGRESSIVE_PDF_PARSER, batch_parser_id())
            if progressive and (catalog.pdf_progress(item.document_id) or {}).get("state") != "complete":
                raise Failure("backup", "workspace_registration_incomplete")
            if entry["relationship"] != "separate" or not (progressive or entry["extractor"] == parser_identity(item.format)):
                raise Failure("backup", "workspace_index_incompatible")
            original = file_entry(item.path, "original")
            if original["sha256"] != item.sha:
                raise Failure("backup", "workspace_backup_invalid")
            doc = {"sha256": item.sha, "format": item.format, "label": entry["label"] or item.label,
                   "grade": GRADES[catalog.document_grade(item.document_id)],
                   "topics": topics.get(item.document_id, []), "manualTopics": item.document_id in topics}
            bundle["documents"].append(doc)
            for tid, label, form in catalog.local_topic_forms(item.document_id, item.sha):
                if tid in doc["topics"] and tid in editor_topics and editor_topics[tid]["name"] == label:
                    editor_topics[tid].setdefault("localForms", {}).setdefault(item.sha, []).append(form)
            bundle["entries"].append(original)
            evidence = catalog.candidates(app.identity, app.collection, [item.document_id], empty=True)
            # Rebuild progressive uploads from the verified original, including
            # their physical page coverage and structured batch observations.
            if not progressive:
                write_entry(stage, bundle, doc, "text", [asdict(row) for row in sorted(
                    evidence, key=lambda row: row.locator.number)], limits)
                rows = term_index.registered_pages(catalog, [item.document_id])
                term_index.warm(catalog, rows)
                terms = catalog.page_terms(term_index.METHOD, [row.evidence_id for row in rows])
                write_entry(stage, bundle, doc, "bm25", terms, limits)
            tags = []
            for tag in catalog.tags_for([item.sha]).get(item.sha, []):
                if tag.axis == "doc_type" and tag.value in taxonomy.doc_types:
                    tags.append(asdict(tag) | {"list_id": None})
                elif tag.axis != "doc_type" and tag.list_id is None:
                    tags.append(asdict(tag))
            write_entry(stage, bundle, doc, "classification", tags, limits)
            if caches := visual_caches(catalog, doc, evidence):
                write_entry(stage, bundle, doc, "visual", caches, limits)
            if (saved_ai := ai_doc_analysis.load(getattr(app, "ai_analysis_dir", None),
                                                 item.document_id, item.sha)) is not None:
                write_entry(stage, bundle, doc, "ocr", saved_ai, limits,
                            profile(item.format, "ocr") | {"schema": ai_doc_analysis.SCHEMA_VERSION})
            fusion = dense.active()
            if not progressive and (cache_profile := embedding_profile(item.format, fusion)):
                keys = [dense.row_key(row) for row in rows]
                vectors = {key: b64encode(vector.tobytes()).decode("ascii")
                           for key, vector in zip(keys, fusion.lookup(keys), strict=True) if vector is not None}
                if vectors:
                    write_entry(stage, bundle, doc, "embedding", vectors, limits, cache_profile)
    if not bundle["documents"]:
        raise Failure("backup", "workspace_backup_empty")
    entries = [{key: value for key, value in entry.items() if key != "path"} for entry in bundle["entries"]]
    if app.topic_luna:
        required, held = app.topic_luna.backup_policy(app.upload_sources.values())
    else:
        required = app.restored_review_required
        held = [doc["sha256"] for doc in bundle["documents"] if doc["sha256"] in app.restored_topic_holds]
    review = {"required": required, "held": sorted(held)} if required or held else None
    proof = {"topics": editor_topics, "mac": provenance_mac(secret, bundle["documents"], entries, editor_topics, review)}
    if review is not None:
        proof["topicReview"] = review
    write_entry(stage, bundle, bundle["documents"][0], "provenance", proof, limits)
    originals = [item for item in bundle["entries"] if item["kind"] == "original"]
    artifacts = [item for item in bundle["entries"] if item["kind"] != "original"]
    if (sum(item["bytes"] for item in originals) > limits.originals
            or sum(item["bytes"] for item in artifacts) > limits.artifacts
            or any(item["bytes"] > 16 * MIB for item in artifacts)):
        raise Failure("backup", "workspace_backup_limit")
    return bundle


def restore_evidence(path, doc, capacity):
    data = json.loads(path.read_bytes())
    max_pages = capacity.pdf_pages if capacity and doc.format == "pdf" else 5000
    if not isinstance(data, list) or not 1 <= len(data) <= max_pages:
        raise ValueError("Invalid locators")
    identity = evidence_namespace(doc)
    rows = []
    previous = 0
    for row in data:
        if set(row) != {"evidence_id", "document_id", "version", "locator", "text", "native"}:
            raise ValueError("Invalid evidence")
        locator = Locator(**row["locator"])
        text = row["text"]
        native = row["native"]
        if (locator.kind != LOCATOR_KINDS[doc.format] or type(locator.number) is not int
                or not previous < locator.number <= max_pages
                or (locator.printed_label is not None and not isinstance(locator.printed_label, str))
                or not isinstance(text, str)
                or (native is not None and not isinstance(native, dict))):
            raise ValueError("Invalid evidence")
        fingerprint = evidence_id(doc.document_id, identity, locator, text)
        if (row["evidence_id"], row["document_id"], row["version"]) != (fingerprint, doc.document_id, doc.version):
            raise ValueError("Evidence does not match its document")
        rows.append(Evidence(fingerprint, doc.document_id, doc.version, locator, text, native))
        previous = locator.number
    return rows


def restore_terms(catalog, path, document_id):
    rows = term_index.registered_pages(catalog, [document_id])
    expected = {row.evidence_id: term_index.fingerprint(row) for row in rows}
    terms = []
    if path is not None:
        seen = set()
        for evidence_id, fingerprint, bags in json.loads(path.read_bytes()):
            if (expected.get(evidence_id) != fingerprint or evidence_id in seen
                    or not isinstance(bags, list) or len(bags) != 3):
                raise ValueError("Invalid search index")
            for bag in bags:
                counts = json.loads(bag)
                if not isinstance(counts, dict) or any(
                        not token or type(count) is not int or not 0 < count <= 10**7 for token, count in counts.items()):
                    raise ValueError("Invalid term counts")
            seen.add(evidence_id)
            terms.append((evidence_id, fingerprint, bags))
        catalog.keep_page_terms(term_index.METHOD, terms)
    result = term_index.warm(catalog, rows)
    return result["loaded"], result["made"]


def check_provenance(verified, secret):
    manifest = verified["manifest"]
    entries, proofs = [], []
    for entry, path in zip(manifest["entries"], verified["paths"], strict=True):
        if entry["kind"] == "provenance":
            if entry["document"] != manifest["documents"][0]["sha256"] or entry["bytes"] > MIB:
                raise ValueError("Invalid backup provenance")
            proofs.append(json.loads(Path(path).read_bytes()))
        else:
            entries.append(entry)
    if len(proofs) != 1:
        raise Failure("backup", "workspace_backup_other_server")
    proof = proofs[0]
    if (not isinstance(proof, dict) or set(proof) not in ({"mac", "topics"}, {"mac", "topics", "topicReview"})
            or not isinstance(proof["mac"], str)):
        raise ValueError("Invalid backup provenance")
    review = proof.get("topicReview")
    if "topicReview" in proof:
        versions = {doc["sha256"] for doc in manifest["documents"]}
        if (not isinstance(review, dict) or set(review) != {"required", "held"}
                or type(review["required"]) is not bool or not isinstance(review["held"], list)
                or any(not isinstance(v, str) or v not in versions for v in review["held"])):
            raise ValueError("Invalid topic review policy")
    expected = provenance_mac(secret, manifest["documents"], entries, proof["topics"], review)
    if not hmac.compare_digest(expected, proof["mac"]):
        raise Failure("backup", "workspace_backup_other_server")
    return proof["topics"], review


def populate(app, verified, topics):
    manifest = verified["manifest"]
    artifacts = defaultdict(dict)
    for entry, path in zip(manifest["entries"], verified["paths"], strict=True):
        if entry["kind"] == "original":
            artifacts[entry["sha256"]]["original"] = (entry, Path(path))
        elif entry["kind"] != "provenance":
            artifacts[entry["document"]][entry["kind"]] = (entry, Path(path))
    count = reused = rebuilt = visual = semantic_reused = semantic_rebuilt = semantic_missing = native_rebuilt = 0
    analysis_reused = 0
    taxonomy = load_taxonomy()
    with app.memory.active(), Catalog(app.db) as catalog:
        from .topic_vocabulary import load_vocabulary
        restored_topics = catalog.restore_editor_topics(app.collection, topics, editor=app.principal)
        for topic_id in load_vocabulary(catalog, app.collection).ai:
            restored_topics.setdefault(topic_id, topic_id)
        for data in manifest["documents"]:
            digest, fmt = data["sha256"], data["format"]
            files = artifacts[digest]
            if fmt not in LOCATOR_KINDS:
                raise ValueError("Unsupported original")
            file_limit = app.capacity.file_bytes(fmt) if app.capacity else MAX_UPLOAD_BYTES
            if files["original"][0]["bytes"] > file_limit:
                raise Failure("backup", "workspace_backup_limit")
            if files.keys() - {"original", "text", "bm25", "classification", "embedding", "visual", "ocr"}:
                raise Failure("backup", "workspace_index_incompatible")
            for kind in ("text", "bm25"):
                if kind in files and files[kind][0]["profile"] != profile(fmt, kind):
                    del files[kind]
            classification_current = ("classification" in files
                                      and files["classification"][0]["profile"] == profile(fmt, "classification"))
            original = files["original"][1]
            check_original(original, digest)
            key = app.add_upload(digest, fmt, data["label"], original, GRADES.index(data["grade"]), catalog=catalog)
            item = app.sources[key]
            doc = Document(item.document_id, digest, item.path.name, fmt, item.rights, item.rights_note,
                           item.collection, parser_identity(fmt))
            if "text" in files:
                rows = restore_evidence(files["text"][1], doc, app.capacity)
                if fmt == "pdf" and getattr(app, "live_visual", None):
                    # Older mixed PDFs omitted scanned pages, including trailing ones.
                    import pypdfium2
                    from .pdf_tables import PDF_RENDER_LOCK
                    with PDF_RENDER_LOCK, pypdfium2.PdfDocument(item.path) as pdf:
                        if len(rows) != len(pdf) or rows[-1].locator.number != len(pdf):
                            del files["text"]
            if "text" in files:
                catalog.publish(doc, item.path, rows, item.policy, label=item.label, actor=app.identity, grade=item.grade,
                                workspace_spans=app.capacity.workspace_spans if app.capacity else 5000)
                catalog.keep_upload_file(doc.document_id, str(item.path), key)
                app.jobs[key] = {"status": "ready", "source_id": key, "document_id": doc.document_id}
                # Refresh inexpensive local rules from the restored evidence.
                # Never replace a manual or model classification with an old rule.
                app.auto_tag(doc.document_id, key, catalog=catalog)
            else:
                code, result = app.publish(catalog, key, scheduled=app.capacity is not None, cancelled=lambda: False)
                while code == 200 and result.get("indexing", {}).get("state") == "indexing":
                    code, result = app.publish(catalog, key, scheduled=True, cancelled=lambda: False, continuation=True)
                if code != 200 or result.get("indexing", {}).get("state", "complete") != "complete":
                    raise Failure("backup", result.get("error", "workspace_index_incompatible"))
                rows = catalog.candidates(app.identity, app.collection, [doc.document_id], empty=True)
                native_rebuilt += len(rows)
                files.pop("bm25", None)
                files.pop("embedding", None)
            if data.get("manualTopics"):
                local = [(digest, restored_topics[tid], topics[tid]["name"], form)
                         for tid in data["topics"] if tid in topics
                         for form in topics[tid].get("localForms", {}).get(digest, [])]
                catalog.set_topic_assignment(app.collection, doc.document_id,
                                             [restored_topics[topic] for topic in data["topics"] if topic in restored_topics],
                                             editor=app.principal, restored_forms=local)
            if "classification" in files:
                grouped = defaultdict(list)
                evidence_ids = {row.evidence_id for row in rows}
                for raw in json.loads(files["classification"][1].read_bytes()):
                    tag = TagRow(**raw)
                    if tag.source == "rule":
                        continue
                    if tag.axis == "doc_type" and tag.value not in taxonomy.doc_types:
                        continue
                    if ("text" not in files or not classification_current) and tag.source != "manual":
                        continue
                    if tag.list_id is not None or (tag.evidence_id and tag.evidence_id not in evidence_ids):
                        raise ValueError("Invalid tag binding")
                    grouped[tag.source].append(tag)
                for source, tags in grouped.items():
                    catalog.replace_tags(digest, source, {tag.axis for tag in tags}, tags)
            if ("text" in files and "visual" in files
                    and files["visual"][0]["profile"] == profile(fmt, "visual")):
                analysis_reused += restore_visual_caches(catalog, doc, rows, files["visual"][1], app.capacity)
            if ("ocr" in files
                    and files["ocr"][0]["profile"] == (profile(fmt, "ocr") | {"schema": ai_doc_analysis.SCHEMA_VERSION})):
                analysis_reused += restore_ai_analysis(app, doc, key, item.label, files["ocr"][1], app.capacity)
            loaded, made = restore_terms(catalog, files["bm25"][1] if "bm25" in files else None, doc.document_id)
            indexed = term_index.registered_pages(catalog, [doc.document_id])
            fusion = dense.active()
            if fusion:
                profile_now = embedding_profile(fmt, fusion)
                if profile_now and "embedding" in files and files["embedding"][0]["profile"] == profile_now:
                    data = json.loads(files["embedding"][1].read_bytes())
                    semantic_reused += fusion.restore_vectors(indexed, {
                        key: b64decode(value, validate=True) for key, value in data.items()})
                try:
                    semantic_rebuilt += fusion.fill(indexed)
                except (OSError, ValueError, RuntimeError, sqlite3.Error):
                    semantic_missing += sum(vector is None for vector in fusion.lookup(
                        [dense.row_key(row) for row in indexed]))
            elif "embedding" in files:
                semantic_missing += len(indexed)
            count += 1
            reused += loaded
            rebuilt += made
            visual += sum(bool(row.native) for row in rows)
    return {"status": "ready", "documents": count, "term_pages_reused": reused,
            "term_pages_rebuilt": rebuilt, "native_pages_restored": visual, "native_pages_rebuilt": native_rebuilt,
            "semantic_pages_reused": semantic_reused, "semantic_pages_rebuilt": semantic_rebuilt,
            "semantic_pages_unavailable": semantic_missing, "analysis_entries_reused": analysis_reused,
            "analysis_cache": "compatible_reused_missing_recalculated_on_demand"}


def receive_restore(handler, guest, stage, limits, root):
    lengths = handler.headers.get_all("Content-Length", [])
    sizes = handler.headers.get_all("X-Akasha-Metadata-Length", [])
    if (handler.headers.get_content_type() != "application/octet-stream"
            or "Transfer-Encoding" in handler.headers or len(lengths) != 1 or len(sizes) != 1
            or any(re.fullmatch(r"[0-9]{1,10}", value) is None for value in lengths + sizes)):
        raise ValueError("Invalid restore request")
    total, metadata_size = int(lengths[0]), int(sizes[0])
    if not 0 < metadata_size <= MAX_METADATA or not metadata_size < total:
        raise ValueError("Invalid restore request")
    if total - metadata_size > limits.archive:
        raise Failure("backup", "workspace_backup_limit")
    limits.check_disk(root, total - metadata_size)
    metadata = json.loads(handler.read_body(metadata_size))
    if not isinstance(metadata, dict) or metadata.keys() != {"protectedKey", "password"}:
        raise ValueError("Invalid restore metadata")
    password = password_input(metadata["password"], 1)
    archive = stage / "archive.akash"
    remaining = total - metadata_size
    archive_bytes = remaining
    deadline = monotonic() + 900
    with private_file(archive) as target:
        while remaining:
            timeout = deadline - monotonic()
            if timeout <= 0:
                raise TimeoutError
            handler.connection.settimeout(min(30, timeout))
            chunk = handler.rfile.read1(min(remaining, BLOCK))
            if not chunk:
                raise ValueError("Truncated archive")
            handler.body_read += len(chunk)
            target.write(chunk)
            remaining -= len(chunk)
            guest.backup_progress = {"phase": "upload", "bytes": archive_bytes - remaining, "total": archive_bytes}
    return archive, metadata["protectedKey"], password


def private_file(path):
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    return os.fdopen(descriptor, "wb")


def handle(handler, guests, guest, operation, openssl, secret):
    from pqc_runtime.recipient_workspace_bridge import (
        RecipientArchiveError, open_recipient_archive, sealed_recipient_archive,
    )

    generation = None
    sent = False
    limits = BackupLimits.for_capacity(guest.app.capacity)
    quota_root = guest.path if getattr(guest.app, "hosted", False) else guests.path.parent
    try:
        handler.connection.settimeout(30)
        with TemporaryDirectory(prefix=".backup-", dir=guest.path) as scratch:
            stage = Path(scratch)
            if operation == "export":
                password = password_input(handler.body({"password"}).get("password"), 16)
                limits.check_disk(quota_root, 0)
                guest.backup_progress = {"phase": "gather"}
                bundle = build_bundle(guest.app, stage, secret, limits)
                guest.backup_progress = {"phase": "encrypt"}
                key = generate_key(stage, password, openssl)
                with sealed_recipient_archive(bundle=bundle, recipient=key_recipient(key, openssl, stage, private=False),
                                              staging_root=stage, timeout=900) as sealed:
                    if sealed["bytes"] > limits.archive:
                        raise Failure("backup", "workspace_backup_limit")
                    headers = [
                        ("Content-Disposition", 'attachment; filename="akasha-workspace.akash"'),
                        ("X-Akasha-Protected-Key", b64encode(packed(key)).decode("ascii")),
                    ]
                    sent = True
                    guest.backup_progress = {"phase": "download", "total": sealed["bytes"]}
                    handler.reply(200, Path(sealed["path"]), "application/octet-stream", headers)
                return
            archive, key, password = receive_restore(handler, guest, stage, limits, quota_root)
            guest.backup_progress = {"phase": "verify"}
            recipient = key_recipient(key, openssl, stage, private=True)
            generation = Path(mkdtemp(prefix="workspace-", dir=guest.path))
            with open_recipient_archive(archive=archive, recipient=recipient, staging_root=stage,
                                        passphrase=password, limits=limits.codec(), timeout=900) as verified:
                topics, review = check_provenance(verified, secret)
                candidate = guests.open_restore(guest, generation)
                guest.backup_progress = {"phase": "catalog"}
                result = populate(candidate, verified, topics)
        guests.activate_restore(guest, candidate, review)
        generation = None
        # Activation is final. Failure to warm an optional index must never undo
        # the swap or cause cleanup to remove the newly restored directory.
        if guests.schedule_restored(guest):
            result["index_pending"] = True
        return handler.json(200, result)
    except Failure as error:
        known = {"workspace_registration_incomplete", "workspace_index_incompatible", "workspace_backup_empty",
                 "workspace_backup_limit", "workspace_storage_limit", "workspace_span_limit",
                 "workspace_backup_other_server", "workspace_backup_disk_limit"}
        code = error.code if error.code in known else "workspace_backup_invalid"
        return handler.json(413 if code.endswith("_limit") else 422, {"status": "failed", "error": code})
    except RecipientArchiveError as error:
        if sent:
            print("Guest backup stage cleanup pending", flush=True)
            return
        limit = error.code == "SIZE_LIMIT"
        return handler.json(413 if limit else 422, {"status": "failed", "error":
                            "workspace_backup_limit" if limit else "workspace_backup_invalid"})
    except (TypeError, ValueError, KeyError, RecursionError):
        return handler.json(422, {"status": "failed", "error": "workspace_backup_invalid"})
    except (BrokenPipeError, ConnectionResetError):
        return
    except (OSError, sqlite3.Error, subprocess.SubprocessError):
        if sent:
            return
        return handler.json(500, {"status": "failed", "error": "workspace_backup_failed"})
    finally:
        if generation is not None:
            try:
                shutil.rmtree(windows_disk_path(generation, recursive=True))
            except OSError:
                print("Guest restore stage cleanup pending", flush=True)
