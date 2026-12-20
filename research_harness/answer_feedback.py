"""One feedback store per principal and catalog. Never store prompts, model output or excerpts."""
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
import json
from pathlib import Path
import sqlite3
from threading import RLock

from .feedback_ranking import digest

REASONS = frozenset({"fact", "calculation", "source", "missing", "intent", "style"})


def affects_ranking(vote, reason):
    """Feedback about the response's wording, omissions or intent is private history only."""
    return vote == "up" or (vote == "down" and reason in (None, "source", "fact", "calculation"))


@dataclass(frozen=True)
class Receipt:
    grade_epoch: int
    reader_epoch: int
    generation: int
    withdrawals: int
    dependencies: tuple
    evidence: tuple
    targets: dict
    query: str | None
    eligible: bool
    external: bool
    status: str


@dataclass
class RankingPolicy:
    store: object
    revision: int
    hints: frozenset
    demoted: frozenset

    def choose(self, ranked, proposed, limit):
        store = self.store
        with store.lock:
            mode = store.mode
            if self.revision != store.revision or mode == "off":
                return ranked
            store.metrics["matched"] += 1
            if proposed != ranked:
                store.metrics["would_change"] += 1
                if set(ranked[:limit]) != set(proposed[:limit]):
                    store.metrics["would_change_membership"] += 1
                if mode == "active":
                    store.metrics["applied"] += 1
                    return proposed
            return ranked


_SCHEMA = """
CREATE TABLE IF NOT EXISTS answer_feedback (
    receipt TEXT PRIMARY KEY, revision INTEGER NOT NULL, vote TEXT, reason TEXT,
    target TEXT, signature TEXT, dependencies TEXT NOT NULL, withdrawals INTEGER NOT NULL,
    answer_status TEXT NOT NULL, updated INTEGER NOT NULL DEFAULT (unixepoch())
);
CREATE INDEX IF NOT EXISTS feedback_query ON answer_feedback(signature,withdrawals);
CREATE TABLE IF NOT EXISTS preference (id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL);
"""


class FeedbackStore:
    def __init__(self, db, principal, collection, *, guest, mode="active"):
        self.lock = RLock()
        self.metrics = Counter()
        self.generation = self.revision = 0
        self.configured = mode if mode in ("shadow", "active") else "off"
        owner = digest([principal, collection])[:24]
        self.path = None if guest else Path(str(db) + f".{owner}.feedback.sqlite3")
        self._memory = None
        self.enabled = True
        if self.path is not None:
            try:
                if not self.path.is_file():
                    return
                with self.connection() as conn:
                    pref = conn.execute("SELECT enabled FROM preference WHERE id=1").fetchone()
                    self.enabled = bool(pref[0]) if pref else True
            except (OSError, sqlite3.Error):
                self.enabled = False

    @contextmanager
    def connection(self):
        with self.lock:
            if self.path is None:
                if self._memory is None:
                    self._memory = sqlite3.connect(":memory:", check_same_thread=False)
                    self._memory.executescript(_SCHEMA)
                with self._memory:
                    yield self._memory
                return
            conn = sqlite3.connect(self.path, timeout=.25)
            try:
                if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='preference'").fetchone():
                    conn.executescript(_SCHEMA)
                with conn:
                    yield conn
            finally:
                conn.close()

    @property
    def mode(self):
        return self.configured if self.enabled else "off"

    def settings(self):
        with self.lock:
            return {"mode": self.mode, "configured": self.configured,
                    "comparison": {k: self.metrics[k] for k in ("matched", "would_change", "applied")},
                    "retention": "workspace" if self.path is None else "personal"}

    def configure(self, enabled):
        if type(enabled) is not bool or self.configured == "off" and enabled:
            raise ValueError("Invalid feedback setting")
        with self.lock:
            with self.connection() as conn:
                conn.execute("INSERT OR REPLACE INTO preference VALUES(1,?)", (enabled,))
            self.enabled = enabled
            self.revision += 1
            return self.settings()

    def invalidate_comparisons(self):
        with self.lock:
            self.revision += 1
            self.metrics.clear()

    def clear(self):
        with self.lock:
            with self.connection() as conn:
                conn.execute("DELETE FROM answer_feedback")
            self.generation += 1
            self.revision += 1
            self.metrics.clear()

    def forget_documents(self, removed):
        # Guest document removal holds an exclusive workspace lease.
        with self.lock:
            if self.path is None and self._memory is not None:
                with self.connection() as conn:
                    for doc in removed:
                        conn.execute("DELETE FROM answer_feedback WHERE instr(dependencies, ?) > 0", (digest(doc),))
            self.revision += 1
            self.metrics.clear()

    def record(self, token, receipt, vote, reason, target, expected):
        """Retrying a write is safe. Keep a revision tombstone on clear to reject late requests."""
        key = digest(token)
        vote = None if vote == "clear" else vote
        if not vote or not target:
            target = None
        else:
            # One atomic vote may cover every cited location. The server supplies the keys.
            keys = (target,) if isinstance(target, str) else target
            target = json.dumps(sorted(set(keys)), separators=(",", ":"))
        with self.lock:
            if self.generation != receipt.generation:
                return None
            with self.connection() as conn:
                conn.execute("BEGIN IMMEDIATE")
                old = conn.execute("SELECT revision, vote, reason, target FROM answer_feedback WHERE receipt=?",
                                   (key,)).fetchone() or (0, None, None, None)
                revision = old[0]
                if (vote, reason, target) == old[1:] and expected in (revision, revision - 1):
                    return revision
                if revision != expected:
                    return -1
                links = [[digest(doc), version] for doc, version in receipt.dependencies] if vote else []
                signature = receipt.query if receipt.eligible and vote else None
                conn.execute("""INSERT OR REPLACE INTO answer_feedback
                    (receipt, revision, vote, reason, target, signature, dependencies, withdrawals, answer_status)
                    VALUES (?,?,?,?,?,?,?,?,?)""",
                             (key, revision + 1, vote, reason, target, signature, json.dumps(links),
                              receipt.withdrawals, receipt.status))
                conn.execute("""DELETE FROM answer_feedback WHERE receipt IN
                    (SELECT receipt FROM answer_feedback ORDER BY rowid DESC LIMIT -1 OFFSET 4096)""")
            self.revision += 1
            return revision + 1

    def policy(self, signature, versions, selected, withdrawals, *, catalog=None):
        """Only the same private workspace, latest versions and allowed selection may contribute."""
        if not signature or self.mode == "off":
            return None
        with self.lock:
            try:
                if self._memory is None and (self.path is None or not self.path.is_file()):
                    return None
                with self.connection() as conn:
                    votes = conn.execute("""SELECT vote, reason, target, dependencies, withdrawals
                        FROM answer_feedback WHERE signature=? AND withdrawals<=?
                        AND target IS NOT NULL ORDER BY rowid DESC""", (signature, withdrawals)).fetchall()
                if not votes:
                    return None
                allowed = {digest(doc): (doc, version) for doc, (version, current) in versions.items()
                           if current and (selected is None or doc in selected)}
                registrations = None
                # The most recent valid vote wins separately for each cited location.
                # Filter on read as well, including votes saved before this rule.
                positive, negative = set(), set()
                for vote, reason, target, encoded, saved_at in votes:
                    if not affects_ranking(vote, reason) or not target.startswith("["):
                        continue
                    links = json.loads(encoded)
                    if not links or any(key not in allowed or allowed[key][1] != version for key, version in links):
                        continue
                    if saved_at != withdrawals:
                        # A matching digest alone cannot distinguish a re-upload of the same bytes.
                        if catalog is None:
                            continue
                        if registrations is None:
                            registrations = catalog.registration_epochs(doc for doc, _ in allowed.values())
                        if any(registrations.get(allowed[key][0], withdrawals) > saved_at for key, _ in links):
                            continue
                    targets = json.loads(target)
                    if not isinstance(targets, list):
                        continue
                    for key in targets:
                        if (isinstance(key, str) and "." in key
                                and key not in positive and key not in negative):
                            (positive if vote == "up" else negative).add(key)
                if positive or negative:
                    return RankingPolicy(self, self.revision, frozenset(positive), frozenset(negative))
                return None
            except (OSError, sqlite3.Error, ValueError, TypeError):
                return None
