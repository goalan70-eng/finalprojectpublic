"""Export the current in-app introduction as one offline HTML file."""

import argparse
from base64 import b64encode
from html import escape
from pathlib import Path
import re


UI = Path(__file__).resolve().parents[1] / "ui"
TEMPLATE = Path(__file__).with_name("book_preview.html")
MIME = {".svg": "image/svg+xml", ".png": "image/png", ".woff2": "font/woff2"}


def asset(match):
    path = (UI / match[1]).resolve()
    if not path.is_relative_to(UI):
        raise ValueError(path)
    uri = f"data:{MIME[path.suffix]};base64," + b64encode(path.read_bytes()).decode("ascii")
    return match[0].replace(match[1], uri)


def render(port, public_host=None):
    if not 1 <= port <= 65535:
        raise ValueError("Invalid local server port")
    if public_host is not None:
        import sys
        sys.path.insert(0, str(UI.parent))
        from research_harness.public_demo import hostname
        hostname(public_host)
    source = (UI / "index.html").read_text(encoding="utf-8")
    start = source.index('<dialog id="book-layer"')
    dialog = source[start:source.index("</dialog>", start) + len("</dialog>")]
    css = (UI / "book.css").read_text(encoding="utf-8")
    script, marker, _ = (UI / "book.js").read_text(encoding="utf-8").partition("// ---- opened from disk")
    if not marker or "</script" in script.lower():
        raise ValueError("Check the offline book script boundary before exporting.")
    notices = "\n".join((UI / path).read_text(encoding="utf-8") for path in
                        ("fonts/LICENSE-Pretendard.txt", "icons/LICENSE-Lucide.txt"))
    values = {
        "port": str(port),
        "host": public_host or "",
        "hint": ("접속 암호를 입력해 개인 작업공간을 여세요." if public_host
                 else "이 PC에서 Akasha를 실행한 뒤 질문 화면을 여세요."),
        "local": "hidden" if public_host else "",
        "book": re.sub(r'src="([^"]+)"', asset, dialog),
        "styles": re.sub(r'url\("((?:icons|fonts)/[^"]+)"\)', asset, css),
        "script": script,
        "notices": escape(notices),
    }
    return re.sub(r"{{(\w+)}}", lambda m: values[m[1]], TEMPLATE.read_text(encoding="utf-8"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, nargs="?", default=Path("Akasha-Book.html"))
    parser.add_argument("--port", type=int, default=19439, help="Default port for the local Akasha app")
    parser.add_argument("--public-host", help="HTTPS demo domain, without scheme or port")
    args = parser.parse_args()
    args.output.write_text(render(args.port, args.public_host), encoding="utf-8")
    print(args.output)
