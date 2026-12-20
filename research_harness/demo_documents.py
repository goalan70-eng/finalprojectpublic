"""Publisher PDFs for the single-user guest demo. No network access at startup."""

from hashlib import sha256
import json
from pathlib import Path


DIRECTORY = Path(__file__).resolve().parents[1] / "data" / "automotive-demo"
MANIFEST = Path(__file__).with_name("data") / "automotive_demo.json"
ALIASES = {
    "포드": ("Ford",), "GM": ("제너럴모터스", "General Motors"),
    "현대자동차": ("현대차", "Hyundai"), "테슬라": ("Tesla",),
    "토요타": ("도요타", "Toyota"), "폭스바겐": ("Volkswagen", "VW"),
    "스텔란티스": ("Stellantis",), "혼다": ("Honda",), "닛산": ("Nissan",),
    "마쓰다": ("마쯔다", "Mazda"), "스바루": ("Subaru",),
    "전기차": ("전기자동차", "EV"), "수소차": ("수소전기차", "FCEV"),
}


def load(capacity):
    """Only admit the exact reviewed editions, within the operator's configured limits."""
    if not capacity or capacity.workspaces != 1 or not DIRECTORY.is_dir():
        return []
    documents = []
    remaining = capacity.originals_mib * 1024**2
    for entry in json.loads(MANIFEST.read_text(encoding="utf-8")):
        path = DIRECTORY / entry["file"]
        if (len(documents) >= capacity.documents or entry["pages"] > capacity.pdf_pages
                or entry["size"] > min(remaining, capacity.file_bytes("pdf"))):
            print(f"Demo PDF exceeds workspace limits: {path.name}", flush=True)
            continue
        try:
            if not path.is_file() or path.is_symlink():
                continue
            with path.open("rb") as handle:
                data = handle.read(entry["size"] + 1)
        except OSError:
            print(f"Cannot read demo PDF: {path.name}", flush=True)
            continue
        if len(data) != entry["size"] or sha256(data).hexdigest() != entry["sha256"]:
            print(f"Skipping unverified demo PDF: {path.name}", flush=True)
            continue
        documents.append((entry, data))
        remaining -= len(data)
    return documents


def stage(app, catalog, documents):
    """Set editable topics before normal registration can start automatic tagging."""
    keys = []
    topics = {}
    for entry, data in documents:
        key = app.add_upload(entry["sha256"], "pdf", entry["title"], data, grade=0, catalog=catalog)
        if key is None:
            continue
        for name in entry["topics"]:
            if name not in topics:
                topics[name] = catalog.add_editor_topic(app.collection, name, None, editor=app.principal)
                for alias in ALIASES.get(name, ()):
                    catalog.change_topic_alias(app.collection, topics[name], alias, editor=app.principal)
        catalog.set_topic_assignment(app.collection, app.sources[key].document_id,
                                     [topics[name] for name in entry["topics"]], editor=app.principal)
        keys.append(key)
    return keys
