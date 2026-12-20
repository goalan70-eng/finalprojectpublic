"""Fixed content taxonomy and the shape check for per-document axis tags."""
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
import re

AXES = ("topic", "doc_type", "language", "year")
TAXONOMY_PATH = Path(__file__).parent / "data" / "content_taxonomy.json"
LANGUAGES = ("ko", "en", "mixed")
LANGUAGE_NAMES = {"ko": "한국어", "en": "영어", "mixed": "혼합"}
YEAR_RANGE = (1990, 2035)
TOPIC = re.compile(r"[a-z0-9_]{1,32}")
YEAR = re.compile(r"[0-9]{4}")


@dataclass(frozen=True)
class Taxonomy:
    digest: str
    doc_types: dict[str, tuple[str, str]]   # id -> (display name, one-line definition)
    limits: dict[str, int]


@lru_cache(maxsize=None)
def load_taxonomy(path: Path = TAXONOMY_PATH) -> Taxonomy:
    raw = Path(path).read_bytes()
    data = json.loads(raw.decode("utf-8-sig"))
    doc_types = {row["id"]: (row["name"], row["description"]) for row in data["doc_types"]}
    limits = {axis: int(data["limits"][axis]) for axis in AXES}
    return Taxonomy(sha256(raw).hexdigest(), doc_types, limits)


def _valid(axis: str, value: str, taxonomy: Taxonomy) -> bool:
    if axis == "topic":
        return bool(TOPIC.fullmatch(value))
    if axis == "doc_type":
        return value in taxonomy.doc_types
    if axis == "language":
        return value in LANGUAGES
    return bool(YEAR.fullmatch(value)) and YEAR_RANGE[0] <= int(value) <= YEAR_RANGE[1]


def check_axis_tags(value: object, taxonomy: Taxonomy) -> dict[str, tuple[str, ...]]:
    """Return the axis tags as tuples, or raise ValueError("Invalid axis tags")."""
    if not isinstance(value, dict) or value.keys() - set(AXES):
        raise ValueError("Invalid axis tags")
    result = {}
    for axis, values in value.items():
        if (not isinstance(values, list) or len(values) > taxonomy.limits[axis]
                or any(not isinstance(item, str) or not _valid(axis, item, taxonomy) for item in values)):
            raise ValueError("Invalid axis tags")
        result[axis] = tuple(values)
    return result


UNKNOWN = "미상"
UNKNOWN_FACETS = {"year": "발행 연도", "language": "언어"}


def unknown_facet(axis, value):
    return axis in UNKNOWN_FACETS and value == UNKNOWN


FACET_ORDER = (("doc_type", "유형"), ("topic", "주제"), ("year", "발행 연도"), ("language", "언어"))


def effective_tags(catalog, items: dict, versions: dict[str, str]) -> tuple[dict[str, dict[str, list[dict]]], int]:
    """Tags to show for each document: document id -> axis -> [{"value", "name", "source"}], and the count of manual
    topic ids dropped (hidden, or unknown to the collection's topics).

    `items` maps document ids to approved-list entries (`web.Approved`); `versions` holds only the current versions of
    the documents the requester may see, so nothing is read for any other document. An axis a person set in
    `axis_tags` shows only that person's values (an empty list shows none); other axes show the stored rule and AI
    values. The topic axis takes the first of: the editor's choice for the document (`topic_assignments`; skipped when
    it named topics and all of them were dropped), `axis_tags.topic`, then AI values tagged under the collection's
    current list. Topic ids resolve through editor renames and hiding (`topic_vocabulary`); the value shown is the
    resolved id. Topic descriptions are never returned.
    """
    from .topic_vocabulary import load_vocabulary   # topic_vocabulary -> tagger -> content_tags
    from .storage import INDEXED_TOPIC

    taxonomy = load_taxonomy()
    stored = catalog.tags_for(versions[doc] for doc in items if doc in versions)
    collections: dict[str, tuple] = {}
    result, ignored = {}, 0
    for doc, item in items.items():
        if doc not in versions:
            continue
        if item.collection not in collections:
            collections[item.collection] = (load_vocabulary(catalog, item.collection),
                                            catalog.topic_assignments(item.collection))
        vocabulary, assigned = collections[item.collection]

        def name(axis, value):
            if axis == "doc_type":
                return taxonomy.doc_types[value][0] if value in taxonomy.doc_types else None
            return LANGUAGE_NAMES.get(value, value) if axis == "language" else value

        def topics(values, source):
            shown, dropped = {}, 0
            for value in dict.fromkeys(values):
                resolved = vocabulary.resolve(value)
                if resolved is None:
                    dropped += 1
                elif resolved[0] not in shown:     # two ids renamed to one editor topic show once
                    shown[resolved[0]] = {"value": resolved[0], "name": resolved[1], "source": source}
            return list(shown.values()), dropped

        found = [(axis, value, "manual") for axis, values in item.axis_tags.items() if axis in AXES and axis != "topic"
                 for value in dict.fromkeys(values)]
        rows = sorted(stored.get(versions[doc], ()), key=lambda r: r.source != "rule")
        # Earlier rules included forecast and fiscal years. They cannot be
        # presented as publication metadata. Explicit user selections survive.
        rows = [r for r in rows if not (r.source == "rule" and r.axis == "year"
                                         and r.tagger in {"rules-1", "rules-2"})]
        # A validated model decision outranks the local type fallback.
        # Explicit choices (including an empty list) still win on every axis.
        if any(r.axis == "doc_type" and r.source == "ai" and r.value in taxonomy.doc_types for r in rows):
            rows = [r for r in rows if r.axis != "doc_type" or r.source != "rule"]
        found += [(r.axis, r.value, r.source) for r in rows
                  if r.axis in AXES and r.axis != "topic" and r.axis not in item.axis_tags]
        axes: dict[str, list[dict]] = {}
        for axis, value, source in found:
            shown = name(axis, value)
            if shown is not None and all(entry["value"] != value for entry in axes.get(axis, ())):
                axes.setdefault(axis, []).append({"value": value, "name": shown, "source": source})

        # Resolve absence at read time for both old and new documents. A
        # real value replaces the fallback without retagging or migrating data.
        for axis in UNKNOWN_FACETS:
            if axis not in axes and axis not in item.axis_tags:
                axes[axis] = [{"value": UNKNOWN, "name": UNKNOWN, "source": "rule"}]

        topic, decided = [], False
        if doc in assigned:
            topic, dropped = topics(assigned[doc], "manual")
            ignored += dropped
            decided = bool(topic) or not assigned[doc]
        if not decided and "topic" in item.axis_tags:
            topic, dropped = topics(item.axis_tags["topic"], "manual")
            ignored += dropped
            decided = True
        if not decided and vocabulary.list_id:
            matches = [r for r in rows if r.axis == "topic" and r.list_id == vocabulary.list_id]
            topic, _ = topics([r.value for r in matches], "ai")
            indexed = {resolved[0] for r in matches if r.tagger == INDEXED_TOPIC
                       and (resolved := vocabulary.resolve(r.value))}
            for entry in topic:
                if entry["value"] in indexed:
                    entry["indexed"] = True
        if topic:
            axes["topic"] = topic
        result[doc] = axes
    return result, ignored


_LINE_BREAKERS = re.compile(r"[\x00-\x1f\x7f|]+")


def _one_line(name: str) -> str:
    """Control characters and '|' become a space: topic lists stored before the name check may still hold them."""
    return " ".join(_LINE_BREAKERS.sub(" ", str(name)).split())


def facet_line(axes: dict[str, list[dict]]) -> str:
    """One line for the chatbot's report list, in a fixed axis order; empty axes are left out."""
    return " · ".join(f"{label} {', '.join(_one_line(entry['name']) for entry in axes[axis])}"
                      for axis, label in FACET_ORDER if axes.get(axis)
                      and not all(unknown_facet(axis, entry.get("value")) for entry in axes[axis]))
