"""Four-day private demo catalogs, created only from an unclaimed, verified public template."""
from contextlib import closing
from copy import deepcopy
import hmac
import json
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
from threading import Lock, Thread
from time import time
from uuid import uuid4

from . import kure
from .authorization import GRADES
from .guest_workspaces import Guest, GuestWorkspaces, MIB
from .storage import Catalog
from .web_catalog import UPLOAD_LIST

LIFETIME = 4 * 86400
_ID = re.compile(r"[0-9a-f]{32}")
_GENERATION = re.compile(r"workspace-[a-zA-Z0-9_-]+")


class RecoveryUnavailable(ValueError):
    pass


def _memory_available():
    """Linux cgroup v2. Reclaimable file cache is not application heap."""
    group = Path("/sys/fs/cgroup")
    try:
        limit = int((group / "memory.max").read_text())
        usage = int((group / "memory.current").read_text())
        counters = dict(line.split() for line in (group / "memory.stat").read_text().splitlines())
        return limit - usage + int(counters.get("inactive_file", 0)) >= 1024 * MIB
    except (OSError, ValueError):
        return True


def _publish(root, folder):
    if folder.parent != root or not _GENERATION.fullmatch(folder.name):
        raise ValueError("Invalid private workspace generation")
    pending = root / ".next"
    pending.write_text(folder.name, encoding="ascii")
    pending.replace(root / "current")


def _clone(template, directory, principal, count):
    """No live workspace is ever copied. Rebind the preset's exact allow list before opening it."""
    shutil.copytree(template.app.db.parent, directory)
    manifest = directory / "uploads" / UPLOAD_LIST
    data = json.loads(manifest.read_bytes())
    owner = template.app.principal
    if len(data["documents"]) != count:
        raise ValueError("Incomplete public template")
    for row in data["documents"]:
        if row["allow"] != [owner] or row["deny"]:
            raise ValueError("Unexpected public template policy")
        row["allow"] = [principal]
    manifest.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    with closing(sqlite3.connect(directory / "catalog.sqlite3")) as db, db:
        total = db.execute("SELECT count(*) FROM access_rules").fetchone()[0]
        updated = db.execute("UPDATE access_rules SET principal=? WHERE principal=? AND effect='allow'",
                             (principal, owner)).rowcount
        if updated != count or total != count:
            raise ValueError("Unexpected public template access rules")
        # Withdrawal checks the catalog's absolute path as well as the upload ID.
        for row in data["documents"]:
            src = template.app.upload_dir / row["path"]
            dst = manifest.parent / row["path"]
            if dst.parent != manifest.parent or dst.is_symlink() or not dst.is_file():
                raise ValueError("Unexpected demo document path")
            updated = db.execute("UPDATE upload_files SET path=? WHERE list_id=? AND path=?",
                                 (str(dst), row["id"], str(src))).rowcount
            if updated != 1:
                raise ValueError("Cannot rebind the demo original")


class HostedWorkspaces(GuestWorkspaces):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # The inherited run directory holds only the disposable pristine template.
        self.private = self.path.parent / "hosted-v1"
        self.private.mkdir(mode=0o700, exist_ok=True)
        self._admit = Lock()
        self._template = None
        self._sweeper = None
        path = self.private / ".session-key"
        if not path.exists():
            with path.open("xb") as file:
                file.write(secrets.token_bytes(32))
        self._secret = path.read_bytes()
        if len(self._secret) != 32:
            raise ValueError("Invalid demo signing key")
        self._sweep()

    def prepare_demo(self):
        super().prepare_demo()
        with self._lock:
            self._template = self._guests.pop(self._unclaimed_demo)
            self._unclaimed_demo = None

    def _signed(self, key, purpose):
        signature = hmac.digest(self._secret, (purpose + ":" + key).encode("ascii"), "sha256").hex()
        return key + "." + signature

    def _verify(self, token, purpose):
        if not isinstance(token, str) or len(token) != 97 or not token.isascii():
            return None
        key = token[:32]
        if _ID.fullmatch(key) and hmac.compare_digest(token, self._signed(key, purpose)):
            return key
        return None

    def recovery(self, token):
        key = self._verify(token, "browser")
        if not key or not self.visit(token):
            raise RecoveryUnavailable()
        return self._signed(key, "recover")

    def expiry(self, token):
        with self._lock:
            return self._guests[token].expires if token in self._guests else 0

    def visit(self, token):
        return self.expiry(token) > time()

    def session(self, token, *, preparing=False, recovery=None):
        if preparing:
            return super().session(None, preparing=True)
        # Only initialization is serialized. Uploads, searches and questions use per-workspace leases.
        with self._admit:
            if self._closed:
                return None
            key = self._verify(recovery, "recover") if recovery else self._verify(token, "browser")
            if recovery and not key:
                raise RecoveryUnavailable()
            if key:
                token = self._signed(key, "browser")
                if self.visit(token):
                    return token
                root = self.private / key
                if not (root / "current").is_file() or self._expiry(root) <= time():
                    if recovery:
                        raise RecoveryUnavailable()
                    key = None
            if not _memory_available():
                return None
            fresh = not key
            if fresh:
                if shutil.disk_usage(self.private).free < (self.capacity.originals_mib + 1024) * MIB:
                    return None
                key = uuid4().hex
                token = self._signed(key, "browser")
                root = self.private / key
                root.mkdir(mode=0o700)
            try:
                self._open(token, root, "guest-" + key, fresh)
            except BaseException:
                if fresh and not (root / "current").exists():
                    shutil.rmtree(root, ignore_errors=True)
                raise
            return token

    @staticmethod
    def _expiry(root):
        return int((root / "expires").read_text(encoding="ascii"))

    def _open(self, token, root, principal, fresh):
        if fresh:
            (root / "expires").write_text(str(int(time()) + LIFETIME), encoding="ascii")
            directory = root / "workspace-initial"
            if self._template:
                _clone(self._template, directory, principal, len(self._demo_documents))
            else:
                directory.mkdir(mode=0o700)
        else:
            name = (root / "current").read_text(encoding="ascii")
            directory = root / name
            if not _GENERATION.fullmatch(name) or not directory.is_dir() or directory.is_symlink():
                raise ValueError("Invalid active workspace")
        app = self._open_app(directory, principal)
        _, state = app.browser_session(None, create=True)
        guest = Guest(root, app, state)
        guest.expires = self._expiry(root)
        state.topic_setup_done = bool(self._template or not fresh)
        if fresh and self._template:
            with app.memory.active(), Catalog(app.db) as catalog:
                if set(app.current_versions(catalog).values()) != {d["sha256"] for d, _ in self._demo_documents}:
                    raise ValueError("Private catalog did not inherit the verified public documents")
            guest.semantic = deepcopy(self._template.semantic)
            app.jobs = deepcopy(self._template.app.jobs)
        with self._lock:
            self._bind(guest, app)
            if fresh:
                _publish(root, directory)
            self._guests[token] = guest
        if not fresh:
            self.schedule_restored(guest)

    def _commit_restore(self, guest, app):
        with app.lock:
            app.set_external_block(GRADES[guest.app.external_block])
        _publish(guest.path, app.db.parent)

    def reset(self, token, **options):
        with self._admit:
            with self._lock:
                guest = self._guests.get(token)
                if guest:
                    (guest.path / "current").unlink(missing_ok=True)
            super().reset(token, **options)

    def expire_visitors(self):
        if not self._sweeper or not self._sweeper.is_alive():
            self._sweeper = Thread(target=self._sweep, name="expire-workspaces", daemon=True)
            self._sweeper.start()

    def _sweep(self):
        with self._admit:
            for root in self.private.iterdir():
                if not _ID.fullmatch(root.name) or root.is_symlink() or not root.is_dir():
                    continue
                try:
                    token = self._signed(root.name, "browser")
                    if (root / "current").exists() and self._expiry(root) > time():
                        continue
                    with self._lock:
                        guest = self._guests.get(token)
                        if guest and (guest.active or guest.backup_busy):
                            continue
                        retiring = self._retiring
                    if guest:
                        super().reset(token)
                    elif not retiring:
                        shutil.rmtree(root)
                except (OSError, ValueError):
                    print("Private workspace cleanup pending", flush=True)

    def _remove(self, guest):
        if self._closed and guest.path.parent == self.private and (guest.path / "current").exists():
            return
        super()._remove(guest)

    def close(self):
        if self._sweeper:
            self._sweeper.join()
        if self._template:
            self._template.app.ocr.close()
            kure.forget(self._template.app.db)
        super().close()
