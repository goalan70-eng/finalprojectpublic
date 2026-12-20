from dataclasses import dataclass
from hashlib import sha256
import json
from typing import Literal


class Failure(Exception):
    def __init__(self, stage: str, code: str):
        super().__init__(code)
        self.stage = stage
        self.code = code


@dataclass(frozen=True)
class Locator:
    kind: Literal["page", "slide", "section", "sheet"]
    number: int
    printed_label: str | None = None


@dataclass(frozen=True)
class ExtractedSpan:
    locator: Locator
    text: str
    native: dict | None = None


def stable_id(prefix: str, *parts: object) -> str:
    canonical = json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode()
    return f"{prefix}-{sha256(canonical).hexdigest()}"
