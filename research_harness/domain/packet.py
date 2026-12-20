"""Internal transport contract. IDs are local to one authorized answer."""
from dataclasses import dataclass, field
from decimal import Decimal
import json
import re
from unicodedata import normalize
from pydantic import BaseModel, ConfigDict, Field

from . import registry
from .contracts import identifier_pattern, source_identifier


class SourceBinding(BaseModel):
    model_config = ConfigDict(strict=True, allow_inf_nan=False)
    marker: str = Field(pattern=r"^S[1-9]\d*$")
    evidence_id: str
    document_id: str
    version: str
    locator: dict


class EvidenceFact(SourceBinding):
    fact_id: str = Field(pattern=r"^(?:F\d{3,}|fact-[0-9a-f]{64})$")
    slot_id: str
    metric_id: str
    label: str
    value: str
    unit: str
    scale: str
    entity: str | None
    period: str | None
    scenario: str | None
    qualifier: str | None
    status: str
    binding: str
    lines: list[int]
    column: str | None
    period_class: str | None = None
    raw: str | None = None
    source_cell_id: str | None = None


class EvidenceRequirement(BaseModel):
    slot_id: str
    status: str
    kind: str
    requirement: str
    markers: list[str]
    quote: str | None = None
    anchor: str | None = None
    excerpt_line: str | None = None
    source_identifier: str | None = None


class EvidencePacket(BaseModel):
    facts: list[EvidenceFact]
    sources: list[SourceBinding]
    slots: list[EvidenceRequirement]

    def check(self):
        by_marker = {s.marker: s for s in self.sources}
        slots = {s.slot_id: s for s in self.slots}
        if (len(by_marker) != len(self.sources) or len(slots) != len(self.slots)
                or len({f.fact_id for f in self.facts}) != len(self.facts)):
            raise ValueError("duplicate reference")
        for slot in self.slots:
            if slot.status == "satisfied" and (not slot.markers or set(slot.markers) - set(by_marker)):
                raise ValueError("missing source for satisfied slot")
        for f in self.facts:
            if (not Decimal(f.value).is_finite() or f.marker not in by_marker
                    or f.model_dump(include=set(SourceBinding.model_fields)) != by_marker[f.marker].model_dump()
                    or f.slot_id not in slots or slots[f.slot_id].status != "satisfied"
                    or f.marker not in slots[f.slot_id].markers):
                raise ValueError("unbound fact")


class EvidenceCoverage(BaseModel):
    budget: int
    cost: int
    count_mode: str
    fact_ids: list[str]
    missing: list[str]
    lost: list[str]
    omitted: list[str]
    delivered_requirements: list[str]
    mandatory_fact_count: int
    mandatory_qualification_count: int
    delivered_qualification_count: int
    complete: bool
    source_markers: list[str] | None = None


@dataclass
class PackingAudit:
    """Private accounting for two packings of the very same authorized packet."""
    budget_omitted: set[str] = field(default_factory=set)
    mandatory: set[tuple] = field(default_factory=set)
    safeguards: set[tuple] = field(default_factory=set)


@dataclass(frozen=True)
class RequiredPassages:
    fragments: tuple[tuple[str, ...], ...]
    grounded: bool


def _identity(record):
    """Canonical identity of an already validated, request-local record."""
    return json.dumps(record, ensure_ascii=False, sort_keys=True)


def _passages(text):
    # Keep line order, punctuation, and gaps. Only NFC and horizontal whitespace can vary.
    chunks = re.split(r"\n[ \t]*…[ \t]*\n", text.replace("\r\n", "\n"))
    passages = []
    for chunk in chunks:
        lines = tuple(re.sub(r"[ \t]+", " ", normalize("NFC", line)).strip(" ") for line in chunk.split("\n"))
        if any(line.strip(" …") for line in lines):
            passages.append(tuple(line for line in lines if line))
    return tuple(dict.fromkeys(passages))


def _contains(chunks, required):
    size = len(required)
    return any(chunk[index:index + size] == required
               for chunk in chunks for index in range(len(chunk) - size + 1))


def _source_passages(source, chunks, explanations):
    """Resolve required passages in the frozen authorized excerpt before checking delivery."""
    report = next((item for item in explanations if item["marker"] == source.marker
                   and item["document_id"] == source.document_id), None)
    if report is None:
        # Generic named-source selection supplies no verifier for a narrower choice.
        return RequiredPassages(chunks, bool(chunks))
    passages = set()
    grounded = bool(report["reason"])
    for quote in (report["reason"], report.get("condition")):
        if not quote:
            continue
        normalized = _passages(quote)
        if len(normalized) != 1 or len(normalized[0]) != 1:
            grounded = False
            continue
        text = normalized[0][0]
        matches = {(line,) for chunk in chunks for line in chunk
                   if text in re.split(r"(?<=[.!?。．])\s+", line)}
        if not matches:
            grounded = False
        passages.update(matches)
    return RequiredPassages(tuple(sorted(passages)), grounded)


def missing_qualification(metric_id: str, marker: str, qualifier: str | None) -> str | None:
    spec = registry.metrics()[metric_id]["reader"]
    expected = spec.get("scope_phrase")
    prefix = spec.get("scope_note_prefix")
    if ((expected and qualifier != expected) or (prefix and not (qualifier or "").startswith(prefix))
            or (spec["type"] == "sidecar" and not qualifier)):
        return f"qualification:{metric_id}:{marker}"
    return None


def pack(packet, *, limit=2048, counter=None, audit=None):
    """Budget the exact evidence suffix. Byte fallback upper-bounds Qwen byte BPE."""
    if not 0 <= limit <= 2048:
        raise ValueError("invalid evidence limit")
    count = counter or (lambda text: len(text.encode("utf8")))
    if "operations" in packet:
        from .structured_evidence import pack_native
        return pack_native(packet, limit, count, audit, "tokens" if counter else "utf8_upper")
    parsed = EvidencePacket.model_validate(packet)
    parsed.check()
    blocks, ids = [], []
    required = [s for s in parsed.slots if s.requirement == "AND"]
    missing = [s.slot_id for s in required if s.status != "satisfied"]
    missing.extend("calc:"+r["reason"] for r in packet["calculation_refusals"])
    lost, omitted, delivered = [], [], []
    by_slot = {}
    groups = {}
    qualifications = set()
    bindings = {s.marker: s for s in parsed.sources}
    source_excerpts = {s["marker"]: s["excerpt"] for s in packet["sources"]}
    explanations = packet.get("explanations", ())
    source_slots = [s for s in required if s.kind == "source" and not s.quote and s.status == "satisfied"]
    authorized_passages = {marker: _passages(source_excerpts[marker])
                           for marker in dict.fromkeys(m for slot in source_slots for m in slot.markers)}
    required_passages = {marker: _source_passages(bindings[marker], chunks, explanations)
                         for marker, chunks in authorized_passages.items()}
    binding_ids = {s.marker: _identity(s.model_dump()) for s in parsed.sources} if audit is not None else {}
    for f in parsed.facts:
        groups.setdefault(f.metric_id, []).append(f)
        by_slot.setdefault(f.slot_id, []).append(f.fact_id)
        if problem := missing_qualification(f.metric_id, f.marker, f.qualifier):
            missing.append(problem)
            qualifications.add((f.metric_id, f.marker, None))
        elif f.qualifier:
            qualifications.add((f.metric_id, f.marker, f.qualifier))

    def add(text):
        if count("\n".join([*blocks, text])) > limit:
            return False
        blocks.append(text)
        return True

    labels = {s["marker"]: s["label"] for s in packet["sources"]}
    locations = [f"[{s.marker}] {labels[s.marker]} · {s.locator['kind']} {s.locator['number']}"
                 for s in parsed.sources]
    has_locations = bool(locations and add("근거:\n" + "\n".join(locations)))
    if packet["conflicts"] or packet["limitations"] or missing:
        if has_locations or not locations:
            kept = add("한계: " + " / ".join(l["note"] for l in packet["limitations"]) +
                       (" 충돌로 확정 금지" if packet["conflicts"] else ""))
            if kept and audit is not None:
                audit.safeguards.add(("limitations",))
    quotes, identifiers, vintages, excerpts, calculations = set(), {}, {}, {}, {}
    packed_qualifications = set()
    if has_locations:
        for mid, facts in groups.items():
            metric = registry.metrics()[mid]
            rows = ["확인된 값: " + metric["label_ko"] + " · " + metric["aggregation_basis"]]
            conditions = {}
            for f in facts:
                fields = dict.fromkeys(x for x in (f.entity, f.label, f.scenario, f.period, f.status)
                                       if x and x != metric["label_ko"])
                scope = conditions.setdefault((mid, f.marker, f.qualifier), len(conditions) + 1) if f.qualifier else None
                rows.append(f"{f.fact_id} {' · '.join(fields)}: {f.value} {f.unit} [{f.marker}]"
                            + (f" (단위 배율 {f.scale})" if f.scale != "1" else "")
                            + (f" (조건 {scope})" if scope else ""))
            for (_, marker, qualifier), scope in conditions.items():
                rows.append(f"조건 [{marker}] {scope}. {qualifier}")
            if add("\n".join(rows)):
                ids.extend(f.fact_id for f in facts)
                packed_qualifications.update(conditions)
        for slot in parsed.slots:
            if slot.quote and add(f"원문 [{', '.join(slot.markers)}] {slot.quote}"):
                quotes.add(slot.slot_id)
            if (slot.kind == "anchor" and slot.status == "satisfied" and len(slot.markers) == 1
                    and slot.anchor and slot.source_identifier
                    and source_identifier(slot.source_identifier, slot.anchor) == slot.source_identifier
                    and add(f"원문 식별자 [{slot.markers[0]}] {slot.source_identifier}")):
                identifiers[slot.slot_id] = slot.source_identifier
        for v in packet["vintages"]:
            marker = v["marker"]
            if v["statements"] and add(f"발행·기준 시점 — {v['label']}: {'; '.join(v['statements'])} [{marker}]"):
                vintages[marker] = v
        for line in packet["summary"]:
            if line.startswith("계산 "):
                # Calculations must keep the full set of bound operands. Do not recover an omitted fact from an excerpt.
                valid_bindings = not any(s.kind == "metric" and not s.quote
                                         and s.status == "satisfied" and s.slot_id not in by_slot for s in required)
                calc_id = line.split()[1]
                if valid_bindings and len(ids) == len(parsed.facts) and add(line):
                    calculations[calc_id] = line
                elif valid_bindings and audit is not None and any(c["id"] == calc_id for c in packet["calculations"]):
                    audit.budget_omitted.add(f"calc:{calc_id}")
            elif line.startswith(("충돌 ", "차이 ")):
                if add(line) and audit is not None:
                    audit.safeguards.add(("summary", line))
        for note in packet.get("source_notes", []):
            if not any(marker == note["marker"] and qualifier == note["text"]
                       for _, marker, qualifier in packed_qualifications):
                if add(f"주석 [{note['marker']}] {note['text']}") and audit is not None:
                    audit.safeguards.add(("note", note["marker"], note["text"]))
        for source in packet["sources"]:
            if groups and len(ids) != len(parsed.facts):
                break
            marker = source["marker"]
            for text in [source["excerpt"], *sorted(source["excerpt"].split("\n…\n"), key=len, reverse=True)]:
                if text.strip(" \n…") and add(f"[{marker}] {text}"):
                    excerpts[marker] = text
                    break
    delivered_ids = set(ids)
    packed_passages = {marker: _passages(excerpts.get(marker, ""))
                       for marker in required_passages}
    required_ids = {s.slot_id for s in required}
    for s in required:
        if s.status != "satisfied":
            continue
        support = {m: None for m in s.markers}
        if s.quote:
            target = delivered if s.slot_id in quotes else omitted
            support = dict.fromkeys(s.markers, s.quote)
        elif s.kind == "metric":
            fact_ids = by_slot.get(s.slot_id)
            target = lost if not fact_ids else delivered if set(fact_ids) <= delivered_ids else omitted
        elif s.kind == "vintage":
            found = any(v["marker"] in s.markers and v["statements"] for v in packet["vintages"])
            support = {m: _identity(vintages[m]) for m in s.markers if m in vintages}
            target = lost if not found else delivered if support else omitted
        elif s.kind == "anchor":
            found = s.anchor and s.excerpt_line and identifier_pattern(s.anchor).search(s.excerpt_line) and any(
                src["marker"] in s.markers and s.excerpt_line in src["excerpt"].splitlines()
                for src in packet["sources"])
            support = {m: s.excerpt_line for m in s.markers if s.excerpt_line in excerpts.get(m, "").splitlines()}
            if s.slot_id in identifiers:
                found = True
                support[s.markers[0]] = identifiers[s.slot_id]
            elif (s.source_identifier and s.anchor and len(s.markers) == 1
                  and source_identifier(s.source_identifier, s.anchor) == s.source_identifier):
                found = True
            target = lost if not found else delivered if support else omitted
        elif s.kind == "source":
            found = all(required_passages[m].grounded for m in s.markers)
            carried = {(m, passage) for m in s.markers for passage in required_passages[m].fragments
                       if _contains(packed_passages[m], passage)}
            wanted_count = sum(len(required_passages[m].fragments) for m in set(s.markers))
            target = lost if not found else delivered if len(carried) == wanted_count else omitted
            if audit is not None:
                # Partial source coverage still carries obligations that a retry must not discard.
                audit.safeguards.update(("source_passage", s.slot_id, binding_ids[m], passage)
                                        for m, passage in carried)
            support = {}
        else:
            target = lost
        target.append(s.slot_id)
        if audit is not None:
            if target is delivered:
                audit.mandatory.add(("requirement", s.slot_id))
                audit.safeguards.update(("support", s.slot_id, s.kind, binding_ids[marker], proof)
                                        for marker, proof in support.items())
            elif target is omitted:
                audit.budget_omitted.add(s.slot_id)
    omitted.extend(f"calc:{c['id']}" for c in packet["calculations"] if c["id"] not in calculations)
    for mid, marker, qualifier in sorted(qualifications, key=lambda item: (item[0], item[1], item[2] or "")):
        if qualifier and (mid, marker, qualifier) not in packed_qualifications:
            omitted.append(f"qualification:{mid}:{marker}")
            if audit is not None:
                audit.budget_omitted.add(f"qualification:{mid}:{marker}")
    if audit is not None:
        audit.mandatory.update(("fact", f.fact_id, _identity(f.model_dump())) for f in parsed.facts if f.fact_id in delivered_ids
                               and (f.slot_id in required_ids or calculations))
        audit.mandatory.update(("qualification", mid, binding_ids[marker], qualifier)
                               for mid, marker, qualifier in packed_qualifications)
        audit.mandatory.update(("calculation", _identity(c), calculations[c["id"]])
                               for c in packet["calculations"] if c["id"] in calculations)
    body = "\n".join(blocks)
    return body, EvidenceCoverage(budget=limit, cost=count(body), count_mode="tokens" if counter else "utf8_upper",
                                  fact_ids=ids, missing=list(dict.fromkeys(missing)), lost=lost,
                                  omitted=list(dict.fromkeys(omitted)), delivered_requirements=delivered,
                                  mandatory_fact_count=sum(len(by_slot.get(s.slot_id, ())) for s in required),
                                  mandatory_qualification_count=len(qualifications),
                                  delivered_qualification_count=len(packed_qualifications & qualifications),
                                  complete=bool(required and packet["status"] == "answered"
                                                and not missing and not lost and not omitted))
