"""Shared HTTP identifiers and constraints for workspace routes."""
import re

from .authorization import GRADES
from .native_numbers import pptx_coordinates

PREFIX = "/api/v1"
KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
DIGEST = re.compile(r"[0-9a-f]{64}")
EVIDENCE = re.compile(r"evidence-[0-9a-f]{64}")
MAX_UPLOAD = 64 * 1024 * 1024
# Only a user at the highest grade (5등급) may upload (lead decision 2026-12-09).
UPLOAD_GRADE = len(GRADES) - 1
UPLOAD_LABEL = re.compile(r"[^\x00-\x1f\x7f]{1,200}")
MEDIA = {"pdf":"application/pdf",
         "pptx":"application/vnd.openxmlformats-officedocument.presentationml.presentation",
         "docx":"application/vnd.openxmlformats-officedocument.wordprocessingml.document",
         "xlsx":"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
         "csv":"text/csv"}
MAX_CHOSEN = 50   # reports a question may be narrowed to with the report selector


class InvalidTopic(ValueError):
    """A topic route value that breaks the rules (design §8): answered 400 `invalid_topic`."""


class SimilarTopic(InvalidTopic):
    """A new spelling needs an explicit decision before allocating another ID."""


def citation_url(key, version, action="", cell=None, native=None, observation=None, *, current=False):
    suffix = f"/{action}" if action else ""
    coordinates = pptx_coordinates(native) if native else (
        {part: cell[part] for part in ("table", "row", "column")} if cell else {})
    if observation is not None:
        coordinates = {"observation": observation["source_cell_id"]}
    position = "".join(f"&{part}={value}" for part, value in coordinates.items())
    current_only = "&current=1" if current else ""
    return f"{PREFIX}/citations/{key}{suffix}?version={version}{position}{current_only}"


def choice_limit(capacity):
    # A storage quota is not an instruction to share thousands of reports with a reader.
    return min(capacity.documents, 100) if capacity else MAX_CHOSEN


def valid_choice(chosen, capacity=None) -> bool:
    """Check selection shape before verifying the approved-list IDs and their versions."""
    return (isinstance(chosen, list) and 1 <= len(chosen) <= choice_limit(capacity)
            and all(isinstance(key, str) for key in chosen) and len(set(chosen)) == len(chosen))
