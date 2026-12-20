"""Prepare verified automotive company and technology PDFs outside Git before startup."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[1]


def matches(data, entry):
    return len(data) == entry["size"] and sha256(data).hexdigest() == entry["sha256"]


def original(entry, folder):
    if folder is not None:
        for path in folder.glob("*.pdf"):
            if path.is_file() and not path.is_symlink() and path.stat().st_size == entry["size"]:
                data = path.read_bytes()
                if matches(data, entry):
                    return data
    else:
        request = Request(entry["url"], headers={"Accept": "application/pdf"})
        with urlopen(request, timeout=30) as response:
            data = response.read(entry["size"] + 1)
        if matches(data, entry):
            return data
    raise ValueError("목록과 일치하는 PDF를 찾지 못했습니다.")


def main():
    cli = argparse.ArgumentParser(description="자동차 기업과 기술 시연 문서 준비")
    source = cli.add_mutually_exclusive_group(required=True)
    source.add_argument("--from-dir", type=Path, help="기존 원본 PDF 폴더")
    source.add_argument("--download", action="store_true", help="자동차 제조사와 미국 교통부·에너지부의 공개 자료 받기")
    args = cli.parse_args()
    entries = json.loads((ROOT / "research_harness/data/automotive_demo.json").read_text(encoding="utf-8"))
    directory = ROOT / "data/automotive-demo"
    directory.mkdir(parents=True, exist_ok=True)
    failed = 0
    for entry in entries:
        path = directory / entry["file"]
        try:
            if path.exists():
                if path.is_symlink() or path.stat().st_size != entry["size"] or not matches(path.read_bytes(), entry):
                    raise ValueError("기존 파일이 달라 덮어쓰지 않았습니다.")
            else:
                data = original(entry, args.from_dir)
                with path.open("xb") as handle:
                    handle.write(data)
            print(f"준비 완료  {entry['title']}")
        except (OSError, ValueError) as error:
            print(f"{path.name}  {error}")
            failed += 1
    return int(bool(failed))


if __name__ == "__main__":
    raise SystemExit(main())
