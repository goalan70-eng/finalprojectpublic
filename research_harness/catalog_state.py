"""Operator-confirmed relationships and work accounting for immutable source versions."""

from dataclasses import dataclass
import re

from .contracts import Failure

RELATION_KINDS = ("separate", "revision", "representation", "ambiguous")


@dataclass(frozen=True)
class Relationship:
    kind: str
    target_document_id: str | None
    provenance: str | None

    @classmethod
    def from_fields(cls, kind, target, provenance):
        if kind is None and target is None and provenance is None:
            return None
        if kind not in RELATION_KINDS:
            raise Failure("catalog", "invalid_relationship")
        if target is not None and (not isinstance(target, str)
                                   or not re.fullmatch(r"doc-[0-9a-f]{64}", target)):
            raise Failure("catalog", "invalid_relationship")
        if kind == "separate":
            if target is not None or provenance is not None:
                raise Failure("catalog", "invalid_relationship")
        else:
            if (not isinstance(provenance,str) or not provenance.strip() or len(provenance)>2000
                    or (kind in ("revision","representation") and target is None)):
                raise Failure("catalog", "invalid_relationship")
            provenance = provenance.strip()
        return cls(kind,target,provenance)


def content_label(value):
    if value is not None and (not isinstance(value,str) or len(value)>256):
        raise Failure("catalog", "invalid_label")
    return value.strip() if value is not None else None


@dataclass
class Work:
    new: int = 0
    reused: int = 0
    failed: int = 0
    published: int = 0
    extraction_attempts: int = 0
    embeddings: str = "not_applicable"
