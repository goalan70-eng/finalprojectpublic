"""Trusted local principals and document policies. Deny takes precedence."""

from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import re

from .contracts import Failure


def principal_id(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", value):
        raise Failure("authorization", "invalid_principal")
    return value


ATTRIBUTES = {"group", "role", "department", "part", "project"}


def policy_selector(value: str) -> str:
    if not isinstance(value, str):
        raise Failure("authorization", "invalid_policy_selector")
    kind, sep, name = value.partition(":")
    if not sep:
        return principal_id(kind)
    if kind not in ATTRIBUTES:
        raise Failure("authorization", "invalid_policy_selector")
    return f"{kind}:{principal_id(name)}"


# Lowest to highest; a report is visible when its rank is at most the user's.
GRADES: tuple[str, ...] = ("1", "2", "3", "4", "5")
GRADE_NAMES = {"1": "1등급", "2": "2등급", "3": "3등급", "4": "4등급", "5": "5등급"}


def grade_rank(value: str) -> int:
    if value not in GRADES:
        raise Failure("authorization", "invalid_grade")
    return GRADES.index(value)


def external_grade_path(db, collection, principal):
    """The web server and the standalone tagging command share the same outbound policy."""
    policy_id = sha256(f"{collection}/{principal}".encode()).hexdigest()[:16]
    path = Path(db)
    return path.with_name(f"{path.name}.{policy_id}.external-grade")


def read_external_block(path: Path) -> int:
    try:
        saved = path.read_text(encoding="ascii").strip()
        return grade_rank(saved) if saved in GRADES else 0
    except FileNotFoundError:
        return grade_rank("2")
    except (OSError, UnicodeError):
        return 0  # An unreadable policy must never widen sharing.


def can_transmit(catalog, item, block):
    """Both the active source list and the registered version must permit transmission."""
    stored = catalog.document_grade(item.document_id)
    return 0 <= item.grade < block and stored is not None and 0 <= stored < block


@dataclass(frozen=True)
class Identity:
    principal: str
    attributes: frozenset[str] = frozenset()
    grade: int = 0

    @property
    def selectors(self) -> frozenset[str]:
        return self.attributes | {self.principal}


def load_simulated_identity(path, principal: str) -> Identity:
    """Resolve the operator's startup principal using a local test directory."""
    records = json.loads(path.read_text(encoding="utf-8-sig"))["identities"]
    record = records.get(principal)
    if not isinstance(record, dict) or record.keys() - ATTRIBUTES:
        raise Failure("authorization", "unknown_simulated_identity")
    values = set()
    for kind, names in record.items():
        if not isinstance(names, list):
            raise Failure("authorization", "invalid_simulated_identity")
        values.update(f"{kind}:{principal_id(name)}" for name in names)
    return Identity(principal, frozenset(values))


def as_identity(value: Identity | str) -> Identity:
    return value if isinstance(value, Identity) else Identity(principal_id(value))


def authorization_params(value: Identity | str) -> dict:
    identity = as_identity(value)
    return {"principal": identity.principal, "selectors": json.dumps(sorted(identity.selectors)),
            "grade": identity.grade}


@dataclass(frozen=True)
class AccessScope:
    """Server-owned maximum for primary, parent and supplemental lookups."""

    identity: Identity
    collection: str
    document_ids: frozenset[str] | None = None

    # Immutable snapshots of already historical editions explicitly included by this request.
    previous_versions: frozenset[tuple[str, str]] = frozenset()

    def accepts_version(self, snapshot, document, version):
        found = snapshot.get(document)
        return found == (version, True) or (
            found == (version, False) and (document, version) in self.previous_versions)

    def selected_ids(self, requested_document_ids=None):
        ids = self.document_ids
        if requested_document_ids is not None:
            requested = frozenset(requested_document_ids)
            ids = requested if ids is None else ids & requested
        return ids

    def candidates(self, catalog, requested_document_ids=None, *, empty=False):
        return catalog.candidates(self.identity, self.collection, self.selected_ids(requested_document_ids),
                                  empty=empty, include_previous=bool(self.previous_versions))

    def pdf_progress(self, catalog, requested_document_ids=None):
        return catalog.visible_pdf_progress(self.identity, self.collection, self.selected_ids(requested_document_ids),
                                            include_previous=bool(self.previous_versions))

    def source(self, catalog, evidence_id, *, include_original=True):
        return catalog.authorized_source(self.identity, evidence_id, self.document_ids,
                                         collection=self.collection, include_original=include_original)

    def allows_evidence(self, catalog, evidence_id, version, document_id=None):
        return catalog.evidence_allowed(self.identity, evidence_id, version, self.document_ids,
                                        collection=self.collection, document_id=document_id)

    def require_current(self, catalog, evidence):
        references = [(row.evidence_id, row.version, row.document_id) for row in evidence]
        if not catalog.evidence_set_allowed(self.identity, references, self.document_ids, collection=self.collection):
            raise Failure("authorization", "not_found_or_denied")


@dataclass(frozen=True)
class DocumentPolicy:
    allow: frozenset[str]
    deny: frozenset[str]

    @classmethod
    def from_cli(cls, allows: list[str], denies: list[str]):
        if not isinstance(allows, list) or not isinstance(denies, list):
            raise Failure("authorization", "invalid_policy_selector")
        return cls(frozenset(map(policy_selector, allows)), frozenset(map(policy_selector, denies)))

    def permits(self, identity: Identity) -> bool:
        return bool(self.allow & identity.selectors) and not (self.deny & identity.selectors)

    def rows(self) -> set[tuple[str, str]]:
        return {(principal, effect) for effect, principals in (("allow", self.allow), ("deny", self.deny))
                for principal in principals}


# Applied in SQLite before any page text is loaded or original bytes are opened.
AUTHORIZED_SQL = """
    EXISTS (SELECT 1 FROM access_rules a
            WHERE a.document_id=d.document_id AND a.effect='allow'
              AND a.principal IN (SELECT value FROM json_each(:selectors)))
    AND NOT EXISTS (SELECT 1 FROM access_rules a
                    WHERE a.document_id=d.document_id AND a.effect='deny'
                      AND a.principal IN (SELECT value FROM json_each(:selectors)))
    AND NOT EXISTS (
        SELECT 1 FROM document_catalog dc JOIN family_denials fd USING(family_id)
        WHERE dc.document_id=d.document_id AND fd.principal=:principal
    )
    AND d.access_grade <= :grade
"""
