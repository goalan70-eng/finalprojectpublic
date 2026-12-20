"""Build the Windows run folder of Akasha (no installation, double-click to start).

Run with the product's Python environment (the one requirements-t07.txt was installed into):

  <venv>\\Scripts\\python.exe -X utf8 portable\\build.py --out dist\\Akasha [--sample <file.pdf> ...] [--zip]

With the meaning search (BGE-M3) in, run it with the environment requirements-search.txt was installed into too:

  <venv-dense>\\Scripts\\python.exe -X utf8 portable\\build.py --out dist\\Akasha-search --search-model <bge-m3 folder> ...

The KURE guest package uses --kure-model and --openvino-graph with the verified CPU profile.
It includes the shared graph, tokenizer, NumPy and SciPy, without the PyTorch runtime.

What goes in:
  python\\   a copy of the base CPython this environment was made from (no Tcl/Tk, tests, docs or pip) and the
            packages named in requirements-t07.txt, isolated by python312._pth from any Python on the PC.
  app\\      research_harness and ui, and the launcher.
  data\\     empty, or with the --sample files already uploaded and registered as public material (only public files: the folder is
            meant to be shared).
  models\\   empty with a README: the 2.2 GB BGE-M3 model and its libraries are left out to keep the download small.
            With --search-model: models\\bge-m3 holds that model, python\\ the libraries of requirements-search.txt
            (CPU torch, sentence-transformers and what they need), and the samples' pages are embedded already.

The output folder must not exist yet. Nothing outside it is changed.
"""
from __future__ import annotations

import argparse
from hashlib import file_digest
from http.client import HTTPConnection
import importlib.metadata
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from urllib.parse import quote
import zipfile

HERE = Path(__file__).resolve().parent
PRODUCT = HERE.parent
VERSION = f"{sys.version_info.major}{sys.version_info.minor}"
SKIP_LIB = {"site-packages", "test", "tkinter", "idlelib", "turtledemo", "lib2to3", "venv",
            "__pycache__", "pydoc_data"}
SKIP_DLL = re.compile(r"^(_tkinter|tcl|tk)", re.I)
TOP_FILES = ["python.exe", "pythonw.exe", "python3.dll", f"python{VERSION}.dll", "vcruntime140.dll",
             "vcruntime140_1.dll", "LICENSE.txt"]


def requirement_names(listing: str = "requirements-t07.txt") -> list[str]:
    names = []
    for line in (PRODUCT / listing).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith(("#", "-")):
            names.append(re.split(r"[=<>~! ;\[]", line, maxsplit=1)[0])
    return names


def with_dependencies(names: list[str]) -> list[str]:
    """The named distributions and every distribution they need here (extras left out), each once."""
    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name
    found, queue = {}, list(names)
    while queue:
        name = canonicalize_name(queue.pop())
        if name in found:
            continue
        found[name] = importlib.metadata.distribution(name).metadata["Name"]
        for line in importlib.metadata.distribution(name).requires or []:
            need = Requirement(line)
            if need.marker is None or need.marker.evaluate({"extra": ""}):
                queue.append(need.name)
    return sorted(found.values(), key=str.lower)


def copy_python(target: Path, search: bool = False, *, kure: bool = False) -> None:
    base = Path(sys.base_prefix)
    target.mkdir(parents=True)
    for name in TOP_FILES:
        if (base / name).exists():
            shutil.copy2(base / name, target / name)
    shutil.copytree(base / "DLLs", target / "DLLs", ignore=lambda folder, names: [n for n in names if SKIP_DLL.match(n)])
    shutil.copytree(base / "Lib", target / "Lib",
                    ignore=lambda folder, names: [n for n in names if n in SKIP_LIB] if Path(folder) == base / "Lib"
                    else [n for n in names if n == "__pycache__"])
    site = target / "Lib" / "site-packages"
    site.mkdir()
    names = requirement_names()
    if kure:
        # Match the offline CPU installation. OpenVINO is installed without its telemetry client.
        runtime = with_dependencies(["tokenizers", "scipy"])
        names = sorted(set(names) | set(runtime) | {"openvino"}, key=str.lower)
    if search:
        names = sorted(set(names) | set(with_dependencies(requirement_names("requirements-search.txt"))), key=str.lower)
    for name in names:
        dist = importlib.metadata.distribution(name)
        # KURE and OpenVINO may live in separate offline package directories.
        source_site = Path(dist.locate_file("")).resolve()
        for entry in dist.files or []:
            if ".." in entry.parts or "__pycache__" in entry.parts or entry.name == "direct_url.json":
                continue
            source = Path(dist.locate_file(entry)).resolve()
            try:
                relative = source.relative_to(source_site)
            except ValueError:
                continue   # console scripts and other files outside site-packages
            if not source.is_file():
                continue
            (site / relative).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, site / relative)
    # Only these folders, in this order; no PYTHON* variables, user site or registry paths from the PC.
    (target / f"python{VERSION}._pth").write_text("Lib\nDLLs\nLib\\site-packages\n..\\app\nimport site\n",
                                                  encoding="ascii")


def copy_app(target: Path) -> None:
    skip = shutil.ignore_patterns("__pycache__", "*.pyc")
    shutil.copytree(PRODUCT / "research_harness", target / "research_harness", ignore=skip)
    shutil.copytree(PRODUCT / "ui", target / "ui", ignore=skip)
    shutil.copy2(HERE / "launch.py", target / "launch.py")


def register_samples(root: Path, samples: list[Path], search: bool = False) -> list[dict]:
    """Upload each sample through the real server of the new folder, the way the screen does. With the search model
    in, that server runs with it, so the samples' pages are embedded before the folder is shared."""
    data = root / "data"
    python = root / "python" / "python.exe"
    dense = (["--dense-model", str(root / "models" / "bge-m3"), "--dense-device", "cpu"] if search else ["--no-dense"])
    server = subprocess.Popen([str(python), "-X", "utf8", "-m", "research_harness.web",
                               "--db", str(data / "catalog.sqlite3"), "--upload-dir", str(data / "uploads"),
                               "--principal", "me", "--collection", "domain", "--port", "0", *dense,
                               "--user-grade", "5"],   # only a 5등급 user may upload; the folder itself starts at 1등급
                              cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8",
                              errors="replace")
    port = None
    printed = []
    for line in server.stdout:
        printed.append(line.rstrip())
        found = re.search(r"http://127\.0\.0\.1:(\d+)/", line)
        if found:
            port = int(found.group(1))
            break
    if port is None:
        raise SystemExit("새 폴더의 서버가 시작하지 못했습니다:\n" + "\n".join(printed))

    def call(method, path, body=None, headers=None):
        # An upload answers once its pages are registered and, with the search model, embedded: on a CPU that took
        # about 3.5 s a page (160 of the IEA report's 294 pages in 10 minutes), so a long report needs the hour.
        connection = HTTPConnection("127.0.0.1", port, timeout=3600 if search else 600)
        try:
            connection.request(method, path, body, headers or {})
            response = connection.getresponse()
            return response.status, response.read(), response.getheader("Set-Cookie")
        finally:
            connection.close()

    try:
        cookie = call("GET", "/api/v1/session")[2].split(";", 1)[0]
        results = []
        for sample in samples:
            headers = {"Cookie": cookie, "Origin": f"http://127.0.0.1:{port}",
                       "Content-Type": "application/octet-stream", "X-Document-Format": sample.suffix[1:].lower(),
                       "X-Document-Label": quote(sample.stem),
                       # Samples are public files (see --sample): registered at 1등급, so every user grade sees them.
                       "X-Document-Grade": "1"}
            status, body, _ = call("POST", "/api/v1/uploads", sample.read_bytes(), headers)
            detail = json.loads(body)
            while detail.get("status") == "pending":
                time.sleep(2)
                detail = json.loads(call("GET", f"/api/v1/registrations/{detail['source_id']}",
                                         headers={"Cookie": cookie})[1])
            if detail.get("status") != "ready":
                raise SystemExit(f"{sample.name} 등록 실패 ({status}): {detail}")
            results.append({"file": sample.name, "label": sample.stem, "pages": detail.get("work"),
                            "version": detail.get("version")})
        return results
    finally:
        server.terminate()
        server.wait(timeout=30)


README = """Akasha (Windows 실행 폴더)

1. 압축을 푼 뒤 「Akasha 시작.cmd」를 두 번 누르세요.
   - 처음 열 때 Windows가 "PC 보호" 창을 띄우면 「추가 정보」 → 「실행」을 누르세요(서명 없는 파일이라 뜹니다).
2. 검은 창에 "Akasha가 실행 중입니다"가 나오면 브라우저가 열립니다.
   열리지 않으면 검은 창의 주소(http://127.0.0.1:…)를 브라우저에 붙여 넣으세요.
3. 끝낼 때는 검은 창을 닫으세요.

설치가 필요 없습니다. 이 폴더 안의 Python으로만 돌고, 서버는 이 PC 안(127.0.0.1)에서만 열립니다.

- 보고서 올리기: 왼쪽 「출처 추가」 → 「파일 올리기」에서 PDF·PPTX·DOCX·XLSX·CSV를 고르세요. 파일 이름이 보고서 제목이 됩니다.
  올린 파일과 등록 정보는 data 폴더에 남습니다(폴더에 쓸 수 없으면 %LOCALAPPDATA%\\Akasha\\data).
- AI 챗봇: 화면 위 「AI 연결」에서 Anthropic·OpenAI·Gemini API 키를 넣거나 이 PC의 Ollama를 고르세요.
  키를 넣기 전에는 아무것도 외부로 보내지 않습니다. 키는 저장하지 않으며 창을 닫으면 사라집니다.
{search}
- Windows 10/11 64비트용입니다.

{samples}
포함된 소프트웨어: Python {python} (PSF License, python\\LICENSE.txt), 각 라이브러리의 라이선스는
python\\Lib\\site-packages\\*.dist-info 안에 있습니다. 화면 글꼴과 아이콘은 app\\ui\\THIRD_PARTY.md를 보세요.{model}
"""

SEARCH_OUT = """- 의미 검색(BGE-M3)은 용량(약 2.2GB) 때문에 빠져 있습니다. 넣는 방법은 models\\README.txt를 보세요.
  없어도 단어 검색으로 모든 화면이 동작합니다."""
SEARCH_IN = """- 문서 임베딩과 임베딩 기반 검색은 기본으로 켜져 있습니다. 이 PC의 CPU에서 BGE-M3로 뜻이 가까운 쪽을 찾습니다.
  설정 → 일반 및 화면에서 언제든 ‘문서 임베딩’을 변경할 수 있습니다.
  임베딩은 만들고 검색에만 쓰지 않으려면 설정 → 일반 및 화면에서 ‘임베딩 기반 검색’을 끄세요.
  처음 켤 때 모델을 불러오느라 30초~1분 더 걸리고, 메모리를 2~4GB 씁니다. 새로 올린 보고서는 등록할 때
  쪽마다 계산하므로 등록이 단어 검색만 쓸 때보다 오래 걸립니다(쪽 수에 비례)."""
MODEL_NOTE = """
검색 모델: BAAI/bge-m3 (MIT 라이선스, models\\bge-m3\\README.md)."""
MODELS_IN = """의미 검색(BGE-M3)

bge-m3 폴더에 BAAI/bge-m3 모델(MIT 라이선스)이 들어 있고, 필요한 라이브러리는 python 폴더에 들어 있습니다.
설정 → 일반 및 화면에서 ‘문서 임베딩’을 끄면 키워드로만 검색합니다.
"""

MODELS = """의미 검색(BGE-M3) 넣기 — 선택 사항

이 폴더에는 용량 때문에 검색 모델과 그 라이브러리가 빠져 있습니다. 설치하면 다음 실행부터 문서 임베딩이 자동으로 켜집니다.

1. 모델 폴더(BAAI/bge-m3, MIT 라이선스, 약 2.2GB: model.safetensors, tokenizer.json, 1_Pooling 등)를
   이 위치에 두세요:  models\\bge-m3\\config.json 이 보이도록
2. 라이브러리를 이 폴더의 Python에 설치하세요(인터넷 필요, 수백 MB). 이 폴더에서 명령 창을 열고:
   python\\python.exe -m ensurepip
   python\\python.exe -m pip install -r requirements-search.txt

모델 폴더나 라이브러리가 없으면 Akasha는 단어 검색만 씁니다.
"""


def copy_kure(root: Path, model: Path, graph: Path) -> None:
    from research_harness import kure_openvino

    manifest = json.loads((PRODUCT / "research_harness/kure-assets.json").read_text(encoding="utf8"))
    if manifest["revision"] != kure_openvino.REVISION or importlib.metadata.version("openvino") != kure_openvino.VERSION:
        raise ValueError("KURE 또는 OpenVINO 버전이 실행 환경과 일치하지 않습니다.")
    target = root / "models" / "kure"
    for name, digest in {**manifest["files"], "pooled.onnx": kure_openvino.GRAPH_SHA256}.items():
        destination = target / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(graph if name == "pooled.onnx" else model / name, destination)
        with destination.open("rb") as file:
            if file_digest(file, "sha256").hexdigest() != digest:
                raise ValueError(f"KURE 파일 해시 불일치 · {name}")
    license_file = next((root / "python/Lib/site-packages").glob("openvino-*.dist-info/licenses/LICENSE"))
    shutil.copy2(license_file, target / "LICENSE")
    (target / "ORIGIN.txt").write_text(
        f'{manifest["repo"]} @ {manifest["revision"]}\nApache-2.0\n'
        'pooled.onnx is a local export with pooled document and query output for OpenVINO CPU inference.\n'
        f'SHA-256 {kure_openvino.GRAPH_SHA256}\n', encoding="utf8")
    for name, mode in (("Akasha 시작.cmd", "app"), ("Akasha 로컬 검색.cmd", "local")):
        starter = (HERE / "start.cmd").read_text(encoding="ascii")
        (root / name).write_text(starter.replace("%*", f"--guest {mode} %*"), encoding="ascii")
    shutil.copy2(HERE / "사용안내.md", root / "사용안내.md")
    (root / "읽어 주세요.txt").write_text((HERE / "사용안내.md").read_text(encoding="utf8"), encoding="utf-8-sig")


def main() -> int:
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument("--out", type=Path, required=True, help="만들 폴더(없어야 함)")
    cli.add_argument("--sample", type=Path, action="append", default=[],
                     help="미리 올려 둘 공개 PDF·PPTX·DOCX·XLSX·CSV(여러 번 줄 수 있음). 파일 이름이 보고서 제목")
    cli.add_argument("--zip", action="store_true", help="폴더 옆에 <폴더>-windows-x64.zip도 만든다")
    cli.add_argument("--search-model", type=Path,
                     help="의미 검색 모델(BGE-M3) 폴더. 주면 모델과 requirements-search.txt 라이브러리를 함께 넣는다")
    cli.add_argument("--kure-model", type=Path, help="KURE-Sparse-nano 모델 폴더")
    cli.add_argument("--openvino-graph", type=Path, help="KURE 문서용 pooled.onnx")
    args = cli.parse_args()
    kure = args.kure_model is not None
    if kure != (args.openvino_graph is not None) or (kure and (args.search_model or args.sample)):
        cli.error("KURE 게스트 패키지는 --kure-model과 --openvino-graph를 함께 사용하고 샘플을 포함하지 않습니다.")
    if sys.platform != "win32" or sys.prefix == sys.base_prefix:
        cli.error("Windows에서 제품 가상환경(venv)의 Python으로 실행하세요")
    root = args.out.resolve()
    if root.exists():
        cli.error(f"이미 있는 폴더입니다(지우지 않습니다): {root}")
    search = args.search_model is not None
    if search:
        if not (args.search_model / "config.json").is_file() or not (args.search_model / "modules.json").is_file():
            cli.error(f"BGE-M3 모델 폴더가 아닙니다(config.json·modules.json 없음): {args.search_model}")
        try:
            with_dependencies(requirement_names("requirements-search.txt"))
        except (ImportError, importlib.metadata.PackageNotFoundError) as error:
            cli.error(f"이 Python에는 requirements-search.txt 라이브러리가 없습니다: {error}")
    for sample in args.sample:
        if sample.suffix.lower() not in (".pdf", ".pptx", ".docx", ".xlsx", ".csv") or not sample.is_file():
            cli.error(f"PDF·PPTX·DOCX·XLSX·CSV 파일이 아닙니다: {sample}")
    started = time.perf_counter()
    copy_python(root / "python", search, kure=kure)
    copy_app(root / "app")
    (root / "data").mkdir()
    (root / "models").mkdir()
    if kure:
        sys.path.insert(0, str(PRODUCT))
        copy_kure(root, args.kure_model, args.openvino_graph)
    else:
        (root / "models" / "README.txt").write_text(MODELS_IN if search else MODELS, encoding="utf-8-sig")
        shutil.copy2(PRODUCT / "requirements-search.txt", root / "requirements-search.txt")
        shutil.copy2(HERE / "start.cmd", root / "Akasha 시작.cmd")
    if search:
        shutil.copytree(args.search_model, root / "models" / "bge-m3",
                        ignore=shutil.ignore_patterns(".git*", ".cache", "__pycache__"))
    subprocess.run([str(root / "python" / "python.exe"), "-m", "compileall", "-q", "-j", "1",
                    "-s", str(root), str(root / "app")], check=True)
    registered = register_samples(root, [sample.resolve() for sample in args.sample], search) if args.sample else []
    lines = "\n".join(f"  - {item['label']}" for item in registered)
    note = f"미리 올려 둔 보고서(공개 자료):\n{lines}\n" if registered else ""
    if not kure:
        (root / "읽어 주세요.txt").write_text(README.format(samples=note, python=sys.version.split()[0],
                                                         search=SEARCH_IN if search else SEARCH_OUT,
                                                         model=MODEL_NOTE if search else ""), encoding="utf-8-sig")
    files = [path for path in root.rglob("*") if path.is_file()]
    report = {"folder": str(root), "files": len(files), "bytes": sum(path.stat().st_size for path in files),
              "python": sys.version.split()[0], "samples": registered, "search_model": search or kure,
              "kure_openvino": kure,
              "seconds": round(time.perf_counter() - started, 1)}
    if args.zip:
        archive = root.with_name(root.name + "-windows-x64.zip")
        if archive.exists():
            cli.error(f"이미 있는 파일입니다(지우지 않습니다): {archive}")
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, compresslevel=1 if kure else 6) as bundle:
            for path in files:
                bundle.write(path, Path(root.name) / path.relative_to(root))
        report["zip"] = str(archive)
        report["zip_bytes"] = archive.stat().st_size
    print(json.dumps(report, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
