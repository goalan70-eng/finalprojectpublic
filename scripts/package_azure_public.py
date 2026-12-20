"""Assemble the verified inputs for an offline transfer to the operator's Linux VM."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tarfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def inputs(model, graph):
    from research_harness import demo_documents, kure_openvino
    from research_harness.kure import CACHE_ID
    from research_harness.kure_pages import unpack
    from base64 import b64decode
    if digest(graph) != kure_openvino.GRAPH_SHA256:
        raise ValueError("Unexpected OpenVINO graph")
    yield graph, "models/kure-pooled.onnx"
    assets = ROOT / "research_harness" / "kure-assets.json"
    yield assets, "models/kure-sparse-nano/ARTIFACTS.json"
    for name, expected in json.loads(assets.read_bytes())["files"].items():
        if digest(model / name) != expected:
            raise ValueError("KURE model checksum mismatch: " + name)
        yield model / name, "models/kure-sparse-nano/" + name
    manifest = demo_documents.MANIFEST
    documents = json.loads(manifest.read_bytes())
    if len(documents) != 30 or len({d["sha256"] for d in documents}) != 30:
        raise ValueError("Incomplete automotive preset")
    for row in documents:
        pdf = demo_documents.DIRECTORY / row["file"]
        if pdf.is_symlink() or pdf.parent != demo_documents.DIRECTORY or digest(pdf) != row["sha256"]:
            raise ValueError("Unverified preset PDF")
        yield pdf, "data/automotive-demo/" + pdf.name
    identity = f"{CACHE_ID}:{kure_openvino.IDENTITY}:doc-batch1"
    fingerprint = hashlib.sha256(identity.encode() + b"\0" + manifest.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    index = demo_documents.DIRECTORY / f"kure-{fingerprint}.json"
    data = json.loads(index.read_bytes())
    if data["model"] != identity or not data["pages"]:
        raise ValueError("Wrong Azure index")
    unpack([(k, b64decode(v, validate=True)) for k, v in data["pages"].items()])
    yield index, "data/automotive-demo/" + index.name
    yield manifest, "catalog/automotive_demo.json"
    for path in ("compose.yaml", "compose.capacity.yaml", "compose.kure.yaml", "compose.azure-d8s-v5.yaml",
                 "compose.azure-public.yaml", "deploy/Caddyfile", "deploy/azure-public.sh", "deploy/azure-secrets.sh",
                 "deploy/AZURE_PUBLIC.md",
                 "scripts/book_preview.html", "scripts/export_book.py", "research_harness/public_demo.py",
                 "research_harness/__init__.py"):
        yield ROOT / path, path
    for path in (ROOT / "ui").rglob("*"):
        if path.is_file() and not path.is_symlink() and path.suffix in {".js", ".css", ".html", ".webp", ".svg", ".png", ".woff2", ".txt"}:
            yield path, path.relative_to(ROOT).as_posix()


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--model", type=Path, required=True)
    cli.add_argument("--graph", type=Path, required=True)
    cli.add_argument("--images", type=Path, required=True)
    cli.add_argument("--output", type=Path, required=True)
    args = cli.parse_args()
    if args.output.exists():
        cli.error("Select a new output directory")
    files = list(inputs(args.model, args.graph))
    with tarfile.open(args.images) as archive:
        entries = json.load(archive.extractfile("manifest.json"))
        tags = {v for row in entries for v in row.get("RepoTags") or []}
        if not {"akasha-local:azure-public", "caddy:2-alpine"} <= tags:
            raise ValueError("Both release images are required")
    files.append((args.images, "images.tar"))
    args.output.mkdir(parents=True)
    lines = []
    for src, name in files:
        target = args.output / name
        target.parent.mkdir(parents=True, exist_ok=True)
        if src.is_symlink() or not src.is_file():
            raise ValueError(f"Invalid input: {src.name}")
        shutil.copyfile(src, target)
        if target.suffix == ".sh":
            target.write_bytes(target.read_bytes().replace(b"\r\n", b"\n"))
        lines.append(f"{digest(target)}  {name}\n")
    (args.output / "SHA256SUMS").write_text("".join(lines), encoding="utf-8", newline="\n")
    print(f"Prepared {len(files)} files in {args.output}")


if __name__ == "__main__":
    main()
