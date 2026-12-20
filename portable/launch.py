"""Start Akasha from the Windows run folder: one double-click, no installation.

The folder holds its own Python (python\\), the program (app\\) and its data (data\\). This starts the search server on
this PC only (127.0.0.1), waits until it answers, and opens the default browser at it. Closing the window stops it.

  data\\      catalog.sqlite3 and the files uploaded on the screen (uploads\\). If the folder cannot be written to
             (for example under Program Files), %LOCALAPPDATA%\\Akasha\\data is used instead.
  models\\    put the BGE-M3 folder at models\\bge-m3 (and its libraries, see models\\README.txt) for meaning search.
             Without it the server searches words.

The KURE package uses an isolated guest workspace. The app starts with no AI connection.
"""
from __future__ import annotations

import argparse
import importlib.util
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
import webbrowser

ROOT = Path(__file__).resolve().parents[1]
PREFERRED_PORTS = range(8765, 8776)


def writable(folder: Path) -> bool:
    try:
        folder.mkdir(parents=True, exist_ok=True)
        probe = folder / ".write-test"
        probe.write_bytes(b"")
        probe.unlink()
        return True
    except OSError:
        return False


def data_folder() -> Path:
    here = ROOT / "data"
    if writable(here):
        return here
    elsewhere = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Akasha" / "data"
    if not writable(elsewhere):
        raise SystemExit(f"자료를 저장할 폴더를 만들 수 없습니다: {here} 또는 {elsewhere}")
    if (here / "catalog.sqlite3").exists() and not (elsewhere / "catalog.sqlite3").exists():
        # The folder came with ready reports but is read-only here: start from a copy of them.
        import shutil
        shutil.copytree(here, elsewhere, dirs_exist_ok=True)
    return elsewhere


def free_port() -> int:
    for port in PREFERRED_PORTS:
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    return 0


def meaning_search() -> list[str]:
    model = ROOT / "models" / "bge-m3"
    if (model / "config.json").exists() and importlib.util.find_spec("sentence_transformers") is not None:
        return ["--dense-model", str(model), "--dense-device", "cpu"]
    return ["--no-dense"]


def guest_options(mode: str, data: Path, environment: dict[str, str], disabled: bool) -> list[str]:
    environment.setdefault("AKASHA_GUEST_MODE", "desktop")
    options = ["--guest-root", str(data / ("guest-" + mode)), "--topic-recommendations", "--topic-discovery",
               "--feedback-ranking", "active", "--no-dense"]
    if mode == "app":
        options += ["--guest-chat-switch", "--visual-read", "--reader-request-seconds", "180"]
    for key in list(environment):
        if key.startswith("RH_KURE_"):
            del environment[key]
    environment.update(CUDA_VISIBLE_DEVICES="-1", RH_DENSE="off", HF_HUB_DISABLE_TELEMETRY="1",
                       OPENVINO_TELEMETRY_DISABLED="1", TOKENIZERS_PARALLELISM="false")
    if disabled:
        return options + ["--no-embeddings"]
    model = ROOT / "models" / "kure"
    graph = model / "pooled.onnx"
    if not (model / "model.safetensors").is_file() or not graph.is_file():
        raise SystemExit("검색 모델 파일이 없습니다. ZIP 전체를 새 폴더에 다시 풀어 주세요.")
    environment.update(RH_KURE_MODEL=str(model), RH_KURE_AUTOINDEX="on", RH_KURE_OPENVINO_MODEL=str(graph))
    return options + ["--embedding-choice", "on"]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-embeddings", action="store_true")
    parser.add_argument("--guest", choices=("app", "local"))
    args = parser.parse_args()
    os.chdir(ROOT)
    environment = dict(os.environ, PYTHONIOENCODING="utf-8", HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
    data = data_folder()
    port = free_port()
    command = [sys.executable, "-X", "utf8", "-m", "research_harness.web", "--bind-host", "127.0.0.1",
               "--ui-dir", str(ROOT / "app" / "ui"), "--port", str(port)]
    if args.guest:
        command += guest_options(args.guest, data, environment, args.no_embeddings)
        print("임시 작업공간입니다. 서버를 다시 시작하면 문서와 대화가 초기화됩니다.", flush=True)
        if args.guest == "app":
            print("설정 → AI 연결에서 외부 AI, 로컬 AI, 데모 키(GPT Luna)를 선택하세요. 기본 선택은 데모 키입니다.", flush=True)
    else:
        search = ["--no-embeddings"] if args.no_embeddings else meaning_search()
        command += ["--db", str(data / "catalog.sqlite3"), "--upload-dir", str(data / "uploads"),
                    "--principal", "me", "--collection", "domain", *search]
    print("Akasha를 시작합니다. 처음에는 30초쯤 걸릴 수 있습니다.", flush=True)
    print(f"자료 폴더: {data}", flush=True)
    if not environment.get("AKASHA_ENTRY_PASSWORD_FILE"):
        from research_harness.local_entry import prompt
        salt, digest = prompt()
        environment["_AKASHA_LOCAL_VERIFIER"] = (salt + digest).hex()
    server = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=environment,
                              encoding="utf-8", errors="replace")
    address = []
    opened = threading.Event()
    ready = "Akasha at " if args.guest else "Research Harness v1 at "

    def relay():
        for line in server.stdout:
            line = line.rstrip()
            if line.startswith(ready + "http://127.0.0.1:") and not address:
                address.append(line[len(ready):].split()[0])
                opened.set()
            elif line.startswith('{"search"'):
                configured = "--dense-model" in command or "--embedding-choice" in command
                print("검색 설정: " + ("문서 임베딩 기본 켜짐" if configured else "단어 검색"), flush=True)
            elif line and not line.startswith("올린 파일 보관"):
                print(line, flush=True)
        opened.set()

    threading.Thread(target=relay, daemon=True).start()
    opened.wait(timeout=600)
    if not address:
        print("Akasha를 시작하지 못했습니다. 위의 메시지를 확인하세요.", flush=True)
        if args.guest == "app":
            print("AI 연결 없이 검색만 사용하려면 ‘Akasha 로컬 검색.cmd’를 실행하세요.", flush=True)
        if server.poll() is None:
            server.terminate()
        return 1
    url = address[0] + ("index.html#ask" if args.guest else "")
    print("", flush=True)
    print(f"Akasha가 실행 중입니다: {url}", flush=True)
    print("브라우저가 열리지 않으면 위 주소를 브라우저에 붙여 넣으세요.", flush=True)
    print("이 창을 닫으면 Akasha가 종료됩니다.", flush=True)
    if os.environ.get("AKASHA_NO_BROWSER") != "1":
        webbrowser.open(url)
    try:
        return server.wait()
    except KeyboardInterrupt:
        server.terminate()
        return 0


if __name__ == "__main__":
    sys.exit(main())
