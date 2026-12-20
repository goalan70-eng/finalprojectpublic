"""HTTP body, response, static file and lifecycle handling shared by all routes."""

from contextlib import nullcontext
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler
import json
import mimetypes
from pathlib import Path
import re
import select
from shutil import copyfileobj
import socket
import sqlite3
from urllib.parse import unquote, urlsplit

from . import embedding_search
from .capacity import BLOCK_BYTES, MIB
from .contracts import Failure
from .events import EventWriteFailed
from .guest_workspaces import GuestWorkspaces
from .web_contract import MAX_UPLOAD, PREFIX


class HTTPHandler(BaseHTTPRequestHandler):
    timeout = 30
    entry_token = None

    # Answered under any grade, as they carry no report: the grade itself, who the server answers for, and the
    # browser session (its reply sets the cookie).
    GRADE_ROUTES = (f"{PREFIX}/identity", f"{PREFIX}/identity/grade", f"{PREFIX}/identity/external-grade",
                    f"{PREFIX}/session")

    @property
    def app(self):
        return self.workspace_app or self.server.app

    @property
    def question_session(self):
        """This browser's question session; reading it marks this request as one that may have changed it."""
        self.session_used = self.session
        return self.session

    def log_message(self, *_):
        return

    def reply(self, code, data, media, headers=()):
        path = urlsplit(self.path).path
        if self.entry_token and code < 400 and not self.server.entry.valid(self.entry_token):
            code, headers = 401, ()
            data = b'{"status":"denied","error":"entry_required"}'
            media = "application/json; charset=utf-8"
        if self.account_token and code < 400 and self.server.accounts.resolve(self.account_token)[0] is None:
            code, headers = 401, ()
            data = json.dumps({"status": "denied", "error": self.session_error()}).encode()
            media = "application/json; charset=utf-8"
        # A reply to an API request begun under another user grade may hold reports above the grade now chosen: it is
        # refused, and the question session this request used forgets what it kept (design §4.4). Static files and
        # the grade routes are answered as they are. A 409 is replaced too: a request whose reports left the scope
        # finds its source state changed, and the cause the page must hear is the grade.
        if ((code < 400 or code == 409) and path.startswith("/api/") and path not in self.GRADE_ROUTES
                and self.app is not None and self.app.grade_epoch != self.grade_epoch):
            if self.session_used is not None:
                self.session_used.reset()
            code, headers = 409, ()
            data = json.dumps({"status": "failed", "error": "grade_changed"}).encode()
            media = "application/json; charset=utf-8"
        with data.open("rb") if isinstance(data, Path) else nullcontext() as file:
            self.reply_content(code, data, media, headers, file)

    def reply_content(self, code, data, media, headers, file):
        self.send_response(code)
        self.send_header("Content-Type", media)
        self.send_header("Content-Length", str(data.stat().st_size if file is not None else len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; "
                         "style-src 'self' 'unsafe-inline'; frame-ancestors 'self'; object-src 'none'; base-uri 'none'")
        for key, value in headers:
            self.send_header(key, value)
        self.end_headers()
        if file is None:
            self.wfile.write(data)
        else:
            copyfileobj(file, self.wfile, BLOCK_BYTES)

    def json(self, code, body, headers=()):
        if getattr(self, "deferred", None) is not None:
            self.deferred.append((code, body, headers))
            return
        self.reply(code,json.dumps(body,ensure_ascii=False).encode(),"application/json; charset=utf-8",headers)

    def denied(self, code=404):
        self.json(code,{"status":"denied","error":"not_found_or_denied"})

    def read_body(self, size):
        data = self.rfile.read(size)
        self.body_read += len(data)
        return data

    def discard_unread_body(self):
        # Windows resets a connection that closes with unread request bytes, which can
        # lose a reply sent before the body was read. Nothing here is kept or parsed.
        lengths = self.headers.get_all("Content-Length", [])
        if ("Transfer-Encoding" in self.headers or len(lengths) != 1
                or not re.fullmatch(r"[0-9]{1,10}", lengths[0])):
            return
        capacity = getattr(self.app, "capacity", None)
        drain = max(MAX_UPLOAD, capacity.upload_mib * MIB + 1) if capacity else MAX_UPLOAD
        remaining = min(int(lengths[0]) - self.body_read, drain)
        try:
            while remaining > 0 and (piece := self.rfile.read(min(remaining, 65536))):
                remaining -= len(piece)
        except OSError:
            pass

    def body(self, allowed):
        if self.headers.get_content_type() != "application/json" or self.headers.get("Transfer-Encoding"):
            raise ValueError("Invalid request body")
        lengths = self.headers.get_all("Content-Length", [])
        if len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,5}", lengths[0]):
            raise ValueError("Invalid request length")
        size = int(lengths[0])
        if not 1 <= size <= 16384:
            raise ValueError("Invalid request length")
        result = json.loads(self.read_body(size))
        if not isinstance(result,dict) or result.keys() - allowed:
            raise ValueError("Invalid fields")
        return result

    def session_token(self, name="harness_session"):
        try:
            value = SimpleCookie(self.headers.get("Cookie","")).get(name)
            return value.value if value is not None else None
        except CookieError:
            return None

    def static(self, path):
        ui = getattr(self.server, "ui", None) or getattr(self.app, "ui", None)
        if not ui:
            return self.json(200,{"status":"ready","api_version":"v1","ui":"unavailable"}) if path == "/" else self.denied()
        # The main address (/) is the question screen; opened there, it shows the booklet introduction
        # (a dialog of index.html) over itself first. The AI connection is the book's chapter 06
        # (index.html#connect); start.html only forwards there.
        local = ui / unquote(path).lstrip("/")
        file = (ui / "index.html" if path == "/"
                else local / "index.html" if path.endswith("/") else local).resolve()
        types = {".html",".js",".mjs",".css",".svg",".png",".jpg",".webp",".woff2",".ico"}
        if not file.is_relative_to(ui) or not file.is_file() or file.suffix not in types:
            return self.denied()
        media = "text/javascript; charset=utf-8" if file.suffix in (".js",".mjs") else (
            mimetypes.guess_type(file)[0] or "application/octet-stream")
        return self.reply(200,file.read_bytes(),media)

    def request_stale(self) -> bool:
        """A reading stops when the page went away or the user grade changed since this request began: its pages may
        be above the grade now chosen, and its reply would be refused anyway (2026-12-09 review)."""
        return (self.client_disconnected() or self.app.grade_epoch != self.grade_epoch
                or bool(self.entry_token and not self.server.entry.valid(self.entry_token))
                or self.reader_epoch != self.app.reader_epoch
                or bool(self.account_token and self.server.accounts.resolve(self.account_token)[0] is None))

    def client_disconnected(self) -> bool:
        conn = getattr(self, "connection", None)
        if conn is None:
            return False
        try:
            readable, _, _ = select.select([conn], [], [], 0)
        except OSError:
            return True
        except (ValueError, TypeError, AttributeError):
            return False
        if not readable:
            return False
        try:
            return conn.recv(1, socket.MSG_PEEK) == b""
        except OSError:
            return True

    def handle_api(self):
        self.body_read = 0
        self.entry_token = None
        self.workspace_app = self.account_token = self.guest_job_scope = None
        try:
            choices = self.headers.get_all("X-Akasha-Embedding-Search", [])
            if choices not in ([], ["on"], ["off"]):
                raise ValueError("Invalid embedding search preference")
            with embedding_search.preference(not self.server.no_embeddings and choices != ["off"]):
                self.dispatch()
        except (ValueError, UnicodeError):
            self.json(400,{"status":"failed","error":"invalid_request"})
        except Failure as error:
            if error.code == "workspace_storage_limit":
                self.json(413, {"status": "failed", "error": error.code})
            elif (error.stage, error.code) == ("authorization", "not_found_or_denied"):
                self.denied()
            else:
                self.json(400 if error.stage == "retrieval" else 422,{"status":"failed","stage":error.stage,"error":error.code})
        except ConnectionError:
            pass
        except EventWriteFailed:
            self.json(500,{"status":"failed","error":"event_write_failed"})   # 2026-12-08: the cause is named
        except (OSError, sqlite3.Error) as error:
            if getattr(error, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL and isinstance(
                    getattr(self.server, "accounts", None), GuestWorkspaces):
                self.json(413, {"status": "failed", "error": "workspace_storage_limit"})
            else:
                self.json(500, {"status": "failed", "error": "local_io_failed"})
        self.discard_unread_body()

    do_GET = do_POST = handle_api
