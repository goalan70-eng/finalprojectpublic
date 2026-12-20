"""Password entry for a demo server, separate from document permissions and account login."""
from collections import deque
from dataclasses import dataclass, field
from hmac import compare_digest
from secrets import token_urlsafe
from threading import BoundedSemaphore, Lock
from time import monotonic, time

from .accounts import password_bytes, password_digest
from .guest_workspaces import GuestWorkspaces
from .hosted_workspaces import RecoveryUnavailable
from .web_contract import PREFIX

_ENTRY = f"{PREFIX}/entry"
_PUBLIC = {"/entry.css", "/entry.js", "/fonts/PretendardVariable.woff2", "/icons/akasha-mark.svg"}
_COOKIE = "Path=/; HttpOnly; SameSite=Strict; Secure"


@dataclass
class Visit:
    deadline: float
    workspace: str | None = None
    tabs: dict[str, float] = field(default_factory=dict)


class EntryAccess:
    """Count one recently active browser per session, never all allocated workspaces."""
    SESSION_SECONDS = 8 * 3600
    ACTIVE_SECONDS = 90

    def __init__(self, *, public=False):
        self.public = public
        from .local_entry import entry_verifier
        self.salt, self.digest = entry_verifier(public=public)
        self.lock = Lock()
        self.checks = BoundedSemaphore(2)
        self.attempts = deque()
        self.visits = {}

    def verify(self, password):
        raw = password_bytes(password, 1)
        now = monotonic()
        with self.lock:
            while self.attempts and self.attempts[0] <= now - 60:
                self.attempts.popleft()
            if len(self.attempts) >= 10:
                return 429
        if not self.checks.acquire(timeout=5 if self.public else 0):
            return 429
        try:
            with self.lock:
                if len(self.attempts) >= 10:
                    return 429
            if compare_digest(password_digest(raw, self.salt), self.digest):
                return 200
            with self.lock:
                self.attempts.append(monotonic())
            return 401
        finally:
            self.checks.release()

    def open(self, previous, workspace=None):
        with self.lock:
            visit = self._current(previous)
            if visit and visit.workspace == workspace:
                return previous
            self.visits.pop(previous, None)
            now = monotonic()
            self.visits = {k: v for k, v in self.visits.items() if v.deadline > now}
            if not self.public and len(self.visits) >= 256:
                return None
            token = token_urlsafe(32)
            self.visits[token] = Visit(now + self.SESSION_SECONDS, workspace)
            return token

    def _current(self, token):
        visit = self.visits.get(token)
        if visit and visit.deadline > monotonic():
            return visit
        self.visits.pop(token, None)
        return None

    def valid(self, token):
        with self.lock:
            return self._current(token) is not None

    def revoke(self, token):
        with self.lock:
            self.visits.pop(token, None)

    def matches(self, token, workspace):
        with self.lock:
            visit = self._current(token)
            return bool(visit and workspace and visit.workspace == workspace)

    def online(self, token=None, tab=None, leaving=False):
        with self.lock:
            if tab is not None:
                visit = self._current(token)
                if not visit:
                    return None
                if leaving:
                    visit.tabs.pop(tab, None)
                else:
                    if len(visit.tabs) >= 64 and tab not in visit.tabs:
                        visit.tabs.pop(min(visit.tabs, key=visit.tabs.get))
                    visit.tabs[tab] = monotonic()
            now = monotonic()
            return sum(v.deadline > now and any(seen > now - self.ACTIVE_SECONDS for seen in v.tabs.values())
                       for v in self.visits.values())


def _unlock(handler, gate, name, token):
    body = handler.body({"password", "recovery"} if gate.public else {"password"})
    code = gate.verify(body.get("password"))
    if code == 429:
        return handler.json(429, {"error": "login_throttled"}, [("Retry-After", "60")])
    if code != 200:
        return handler.json(401, {"error": "invalid_credentials"})
    headers = []
    guests = handler.server.accounts
    if isinstance(guests, GuestWorkspaces):
        # Check capacity only after password verification. Reopening a locked browser keeps its files.
        workspace = f"akasha_guest_{handler.server.server_port}"
        old = handler.session_token(workspace)
        if gate.public:
            recovery = body.get("recovery")
            if recovery is not None and (not isinstance(recovery, str) or not recovery):
                raise ValueError("Invalid recovery code")
            try:
                current = guests.session(old, recovery=recovery)
            except RecoveryUnavailable:
                return handler.json(401, {"error": "recovery_unavailable"})
        else:
            current = guests.session(old)
        if current is None:
            return handler.json(503, {"error": "workspace_capacity"})
        if current != old or gate.public:
            ttl = f"; Max-Age={max(1, int(guests.expiry(current) - time()))}" if gate.public else ""
            headers.append(("Set-Cookie", f"{workspace}={current}; {_COOKIE}{ttl}"))
    fresh = gate.open(token, current if gate.public else None)
    if not fresh:
        return handler.json(503, {"error": "workspace_capacity"})
    headers.append(("Set-Cookie", f"{name}={fresh}; {_COOKIE}"))
    handler.json(200, {"status": "ready"}, headers)


def intercept(handler, path):
    """Called after host/origin checks and before any static or workspace dispatch."""
    gate = handler.server.entry
    name = f"akasha_entry_{handler.server.server_port}"
    token = handler.session_token(name)
    if gate.public:
        guests = handler.server.accounts
        workspace = f"akasha_guest_{handler.server.server_port}"
        key = handler.session_token(workspace)
        if gate.valid(token) and (not gate.matches(token, key) or not guests.visit(key)):
            gate.revoke(token)
    if path == _ENTRY and handler.command == "GET":
        info = {"online": gate.online(), "unlocked": gate.valid(token)}
        if gate.public:
            info.update(hosted_demo=True)
        handler.json(200, info)
    elif path == _ENTRY and handler.command == "POST":
        _unlock(handler, gate, name, token)
    elif path == _ENTRY + "/lock" and handler.command == "POST":
        handler.body(set())
        gate.revoke(token)
        names = (name, workspace) if gate.public else (name,)
        handler.json(200, {"status": "ready"}, [
            ("Set-Cookie", f"{cookie}=; {_COOKIE}; Max-Age=0") for cookie in names])
    elif handler.command == "GET" and path in _PUBLIC:
        handler.static(path)
    elif not gate.valid(token):
        if handler.command == "GET" and path in ("/", "/index.html", "/start.html", "/login.html"):
            handler.static("/entry.html")
        else:
            handler.json(401, {"status": "denied", "error": "entry_required"})
    elif gate.public and path == _ENTRY + "/recovery" and handler.command == "POST":
        handler.body(set())
        handler.json(200, {"status": "ready", "code": guests.recovery(key)})
    elif gate.public and path == f"{PREFIX}/workspace/reset" and handler.command == "POST":
        if handler.body({"confirm"}).get("confirm") is not True:
            raise ValueError("Confirm workspace release")
        gate.revoke(token)
        guests.reset(key)
        handler.json(200, {"status": "ready"}, [
            ("Set-Cookie", f"{cookie}=; {_COOKIE}; Max-Age=0") for cookie in (name, workspace)])
    elif path == _ENTRY + "/presence" and handler.command == "POST":
        body = handler.body({"tab", "leaving"})
        tab, leaving = body.get("tab"), body.get("leaving", False)
        if not isinstance(tab, str) or not 1 <= len(tab) <= 64 or type(leaving) is not bool:
            raise ValueError("Invalid presence update")
        count = gate.online(token, tab, leaving)
        if count is None:
            handler.json(401, {"status": "denied", "error": "entry_required"})
        else:
            handler.json(200, {"status": "ready", "online": count})
    else:
        handler.entry_token = token
        return False
    return True
