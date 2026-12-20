"""Metric name groups from the draft term table: question words and original row names for the same metric.

A question word refers only to rows whose name is exactly a name of its group; no partial match. The table
holds names and where each original row name was seen, never values.
"""

from functools import lru_cache
import json
from pathlib import Path
import re

TABLE = Path(__file__).with_name("metric_terms.json")


@lru_cache(maxsize=1)
def _groups():
    data = json.loads(TABLE.read_text(encoding="utf-8"))
    groups = []
    for entry in data["terms"]:
        names = tuple(dict.fromkeys(entry["names"]))
        rows = tuple(entry.get("row_names", names))
        groups.append((names, frozenset(name.casefold() for name in rows)))
    return tuple(groups)


@lru_cache(maxsize=1)
def _apart():
    """Longer wordings that contain a name of a group but are another metric (``apart_names``), longest first."""
    data = json.loads(TABLE.read_text(encoding="utf-8"))
    names = {name for entry in data["terms"] for name in entry.get("apart_names", ())}
    return re.compile("|".join(map(re.escape, sorted(names, key=len, reverse=True))), re.I) if names else None


def without_other_metrics(text: str) -> str:
    """The text with every other-metric wording blanked (same length), so a shorter name inside it is not read:
    "명목 GDP 성장률" does not ask for the "GDP 성장률" row (2026-12-08)."""
    pattern = _apart()
    return pattern.sub(lambda found: " " * len(found[0]), text or "") if pattern else text or ""


def synonyms(name: str) -> tuple[str, ...]:
    """Every name that refers to a row called ``name`` (the name itself first)."""
    folded = (name or "").casefold()
    found = [name]
    for names, rows in _groups():
        if folded in rows:
            found.extend(other for other in names if other.casefold() != folded)
    return tuple(dict.fromkeys(found))


def question_aliases(label: str) -> tuple[str, ...]:
    """Question words, other than the row name itself, that refer to a row called ``label``."""
    return synonyms(label)[1:]


def rows_named_by(word: str) -> tuple[str, ...]:
    """Row names a question word can refer to (the word itself first)."""
    folded = (word or "").casefold()
    found = [word]
    for names, rows in _groups():
        if folded in {name.casefold() for name in names}:
            found.extend(name for name in names if name.casefold() in rows and name.casefold() != folded)
    return tuple(dict.fromkeys(found))


def question_words():
    """Every name in the table, longest first, for finding metric words in a question."""
    return tuple(sorted({name for names, _ in _groups() for name in names}, key=len, reverse=True))
