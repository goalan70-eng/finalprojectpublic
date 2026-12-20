"""Narrow readers for reviewed percentage tables and operator-pinned native cells."""
from collections import defaultdict
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import re

from pydantic import BaseModel, ConfigDict, Field

from . import contracts, readers


def regional_share(metric, row):
    spec = metric["reader"]
    if row.version != metric["verified_locator"]["sha256"] or row.locator.kind != "page":
        return readers.Reading("no_match")
    lines = row.text.splitlines()
    for i, header in enumerate(lines):
        match = re.fullmatch(r"Country/region (20\d\d) (20\d\d)", readers.norm(header))
        if not match or i < 2 or match[1] >= match[2]:
            continue
        caption = readers.norm(" ".join(lines[i-2:i]))
        if caption != f"{spec['caption']}, {match[1]} and {match[2]}":
            continue
        by_region = defaultdict(list)
        for j in range(i+1, len(lines)):
            cell = re.fullmatch(r"(.+?) (\d+(?:\.\d+)?)% (\d+(?:\.\d+)?)%", readers.norm(lines[j]))
            if not cell:
                break
            by_region[cell[1]].append((j, cell))
        reading = readers.Reading("bound", lines={i-2, i-1, i})
        for region in metric["geography"]:
            if len(by_region[region]) != 1:
                continue
            j, cell = by_region[region][0]
            for index, year in enumerate(match.groups()):
                raw = cell[index+2]
                if Decimal(raw) > 100:
                    continue
                reading.facts.append(readers.Fact(
                    metric["metric_id"], metric["label_ko"], Decimal(raw), raw, "%", "1", year,
                    "calendar_year_point", "projection" if index else "history", region, metric["scenario"],
                    None, year, "regional_percent_table", row.evidence_id, row.document_id,
                    row.version, readers.locator_of(row), (i-2, i-1, i, j)))
        # Only a verbatim causal statement from the approved report, never free-form inference.
        context = readers.norm(" ".join(lines[max(0, i-8):i-2]))
        sentence = next((s for s in context.split(". ") if s.startswith(f"By {match[2]} in the STEPS,")
                         and "Europe exceeds the share in China, as " in s), None)
        if sentence:
            reading.reason = sentence.rstrip(".") + "."
        return reading
    return readers.Reading("no_match")


class Cell(BaseModel):
    model_config = ConfigDict(strict=True)
    source_id: str
    version: str = Field(pattern=r'^[a-f0-9]{64}$')
    metric: str
    unit: str
    period: str = Field(pattern=r'^20[0-9]{2}$')
    value: str = Field(pattern=r'^\d+(\.\d+)?$')
    category: str
    classification: str | None
    condition: str
    exclusion: str
    locator: dict
    identity: dict
    entity: str | None
    scenario: str | None


def approved_tables():
    """Only server configuration may authorize this offline adapter snapshot."""
    path = os.environ.get("HARNESS_TABLE_FILE")
    digest = os.environ.get("HARNESS_TABLE_SHA256")
    if not path or not digest:
        return []
    try:
        raw = Path(path).read_bytes()
        if hashlib.sha256(raw).hexdigest() != digest:
            return []
        return [Cell.model_validate(c) for group in json.loads(raw).values() for c in group
                if c["structure"] == "table"]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return []


def fill_tables(metric, slots, rows, cells, question):
    identifiers = set(re.findall(r"(?<![A-Za-z0-9])[A-Za-z]{2,}\d+(?![A-Za-z0-9])", question.upper()))
    indexed = defaultdict(list)
    for row in rows:
        indexed[(row.version, row.locator.kind, row.locator.number)].append(row)
    for slot in slots:
        kind, year = slot.want["format"], slot.want["period"]
        hits = []
        for c in cells:
            if identifiers and identifiers != {Path(c.source_id).stem.upper()}:
                continue
            if (c.metric != metric["reader"]["metric"] or c.period != year
                    or c.locator.get("kind") != kind or c.entity or c.scenario):
                continue
            if type(c.locator.get("number")) is not int:
                continue
            classification = c.classification
            if (classification is not None and not any(
                    classification in names for names in contracts.FACT_CLASSES.values())
                    or c.category != (f"{year} {classification}" if classification else year)):
                continue
            if (c.unit != metric["unit"] or c.exclusion != "PHEV" or not c.condition.endswith("BEV only; excludes PHEV")
                    or not all(c.identity.get(key) for key in ("container", "row", "category_column", "value_column"))
                    or c.identity["category_column"] == c.identity["value_column"]):
                continue
            for row in indexed.get((c.version, kind, c.locator["number"]), ()):
                if contracts.eligible_status(slot, classification or "unspecified"):
                    hits.append((row, c))
                else:
                    contracts.note_exclusion(slot)
        if len(hits) != 1:
            continue
        row,c = hits[0]
        identity = c.identity
        slot.status, slot.found_by, slot.evidence_ids = "satisfied", "approved_table", [row.evidence_id]
        slot.note = None
        slot.facts = [readers.Fact(metric["metric_id"], c.metric, Decimal(c.value), c.value,
                     c.unit, "1", year, "calendar_year_point", c.classification or "unspecified",
                     metric["entity"], None, c.condition, json.dumps(identity, sort_keys=True),
                     "native_table", row.evidence_id, row.document_id, row.version, readers.locator_of(row), ())]
    if len({s.facts[0].qualifier for s in slots if s.facts}) > 1:
        for s in slots:
            if s.facts:
                s.status, s.facts, s.note = "conflict", [], "집계 조건 불일치"
        return
    for year in {s.want["period"] for s in slots}:
        group = [s for s in slots if s.want["period"] == year and s.facts]
        if len({(s.facts[0].value,s.facts[0].status,s.facts[0].qualifier) for s in group}) > 1:
            for s in group:
                s.status, s.facts, s.note = "conflict", [], "형식 간 수치·조건 불일치"
