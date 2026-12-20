"""Pack admitted native observations without serializing unverified excerpts."""
import json

from .packet import EvidenceCoverage, EvidencePacket, _identity


def _line(key, record):
    return f"{key} " + json.dumps(record, ensure_ascii=False, separators=(",", ":"))


def _locator(locator):
    position = {key: locator[key] for key in ("kind", "number", "printed_label") if locator.get(key) is not None}
    cell = locator.get("cell", {})
    if cell:
        position["cell"] = [cell[key] for key in ("table", "row", "column")]
    native = locator.get("native", {})
    if native:
        position["native"] = {key: native[key] for key in ("shape_id", "structure", "row", "column",
                              "series_index", "category_index", "source_part") if key in native}
    return position


def _observation(fact):
    keys = ("fact_id", "source_cell_id", "entity", "region", "metric_id", "period", "period_class",
            "status", "scenario", "raw", "raw_unit", "scale", "unit", "value", "canonical_value",
            "qualifier", "source_period", "conversion")
    record = {key: fact[key] for key in keys if fact.get(key) is not None}
    if fact.get("numeric_encoding") not in (None, "source_unit"):
        record["numeric_encoding"] = fact["numeric_encoding"]
    for key, original in (("source_period", "period"), ("value", "raw"), ("canonical_value", "value")):
        if record.get(key) == fact[original]:
            record.pop(key, None)
    return record


def _calculation(result, refs):
    operands = result["operand_fact_ids"]
    if len(operands) != 2 or any(item not in refs for item in operands):
        return None
    before, after = (refs[item] for item in operands)
    if before["source_cell_id"] == after["source_cell_id"]:
        return None
    record = {key: result[key] for key in ("kind", "orientation", "before", "after", "unit", "scale",
                                           "display_unit", "comparison", "absolute", "relative") if key in result}
    for key, operand in zip(("before", "after"), (before, after), strict=True):
        record[key] = {"fact": operand["alias"], "value": record[key]["value"]}
    if "relative" in record:
        relative = record["relative"]
        denominator = relative["denominator_fact_id"]
        if denominator not in operands:
            return None
        record["relative"] = {key: value for key, value in relative.items() if key != "denominator_fact_id"}
        record["relative"]["denominator_fact"] = refs[denominator]["alias"]
    return record


def pack_native(packet, limit, counter, audit, count_mode):
    """Use the same budget and obligations as text evidence, with atomic native rows."""
    slots = [dict(slot, requirement="AND") for slot in packet["slots"]]
    parsed = EvidencePacket.model_validate(dict(packet, slots=slots))
    parsed.check()
    sources = {source["marker"]: source for source in packet["sources"]}
    facts = {fact["fact_id"]: fact for fact in packet["facts"]}
    if any(not fact.source_cell_id or fact.source_cell_id != sources[fact.marker]["source_cell_id"]
           for fact in parsed.facts):
        raise ValueError("native fact requires its original source cell")

    blocks = []
    documents, refs, delivered_markers, seen_cells = {}, {}, [], set()
    by_marker = {fact.marker: fact.fact_id for fact in parsed.facts}
    required = [slot for slot in parsed.slots if slot.status == "satisfied"]
    missing = [slot.slot_id for slot in parsed.slots if slot.status != "satisfied"]
    missing.extend("operation:" + op["id"] for op in packet["operations"] if op["status"] != "ok")
    delivered, lost, omitted = [], [], []
    qualified = {fact.fact_id for fact in parsed.facts if fact.qualifier}

    def add(*lines):
        body = "\n".join([*blocks, *lines])
        if counter(body) > limit:
            return False
        blocks.extend(lines)
        return True

    def add_source(marker, alias, fields):
        source = sources[marker]
        identity = source["document_id"], source["version"]
        doc = documents.get(identity, f"D{len(documents)+1}")
        prefix = []
        if not blocks:
            prefix.append("확인된 값 및 원본 (JSON)")
        if identity not in documents:
            prefix.append(_line(doc, {"document_id": identity[0], "version": identity[1], "label": source["label"]}))
        binding = dict(source=doc, locator=_locator(source["locator"]), **fields)
        if not add(*prefix, _line(f"{alias} [{marker}]", binding)):
            return False
        documents[identity] = doc
        delivered_markers.append(marker)
        seen_cells.add(source["source_cell_id"])
        return True

    for index, fact in enumerate(parsed.facts, 1):
        row = facts[fact.fact_id]
        alias = f"F{index}"
        if fact.source_cell_id in seen_cells:
            raise ValueError("native fact refers to an already admitted source cell")
        if add_source(fact.marker, alias, _observation(row)):
            refs[fact.fact_id] = {"alias": alias, "source_cell_id": fact.source_cell_id}
            if audit is not None:
                audit.mandatory.add(("fact", fact.fact_id, _identity(row)))
                if fact.qualifier:
                    audit.mandatory.add(("qualification", fact.fact_id, fact.qualifier))

    for slot in required:
        candidates = {by_marker[marker] for marker in slot.markers if marker in by_marker}
        if not candidates:
            lost.append(slot.slot_id)
        elif not candidates <= refs.keys():
            omitted.append(slot.slot_id)
            if audit is not None:
                audit.budget_omitted.add(slot.slot_id)
        else:
            delivered.append(slot.slot_id)
            if audit is not None:
                audit.mandatory.add(("requirement", slot.slot_id))

    for result in packet["calculations"]:
        identifier = "calc:" + result["id"]
        record = _calculation(result, refs)
        if record and add(_line("계산 결과 " + result["id"], record)):
            if audit is not None:
                audit.mandatory.add(("calculation", identifier, _identity(record)))
        else:
            operands = set(result["operand_fact_ids"])
            if record or operands <= facts.keys() and not operands <= refs.keys():
                omitted.append(identifier)
                if audit is not None:
                    audit.budget_omitted.add(identifier)
            else:
                lost.append(identifier)

    for fact_id in sorted(qualified - refs.keys()):
        omitted.append("qualification:" + fact_id)
    limitations = list(dict.fromkeys(item["note"] for item in packet["limitations"]
                                    if item["status"] != "source_context"))
    if limitations and add(_line("한계", limitations)):
        if audit is not None:
            audit.safeguards.add(("native_limitations",))

    # Corroborating observations share the confirmed interpretation, with distinct physical citations.
    for fact_id, reference in refs.items():
        row = facts[fact_id]
        for marker in row["support_markers"]:
            source = sources[marker]
            cell = source["source_cell_id"]
            if cell in seen_cells:
                continue
            provenance = {key: source[key] for key in ("source_cell_id", "raw", "raw_unit")
                          if source.get(key) is not None}
            if cell and add_source(marker, "독립 원본", dict(fact=reference["alias"], **provenance)):
                if audit is not None:
                    audit.safeguards.add(("source_cell", cell))

    body = "\n".join(blocks)
    return body, EvidenceCoverage(budget=limit, cost=counter(body), count_mode=count_mode,
                                  fact_ids=list(refs), missing=missing, lost=lost, omitted=omitted,
                                  delivered_requirements=delivered, mandatory_fact_count=len(facts),
                                  mandatory_qualification_count=len(qualified),
                                  delivered_qualification_count=len(qualified & refs.keys()),
                                  complete=bool(required and packet["status"] == "answered"
                                                and not missing and not lost and not omitted),
                                  source_markers=delivered_markers)
