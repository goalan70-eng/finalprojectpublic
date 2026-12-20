"""Match visual observations to native evidence and perform grounded arithmetic."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import re

from . import essential_checks, measurements
from .domain import displayed_value
from .visual_read_preview import BoundRegion


_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9.,])[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?")
_YEAR_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")
_QUARTER_RE = re.compile(r"(?:([1-4])\s*분기|\bQ([1-4])\b)", re.I)
_COMPARE_INTENT_RE = re.compile(
    r"(?:달라졌|차이|차액|격차|증감(?:액|폭|량)|변화(?:량|폭|율)?|비교|"
    r"(?:증가율|감소율|증감률|성장률|비율|합계|평균)[^\n]{0,10}계산|계산해|몇\s*(?:%|퍼센트|%p)\s*(?:증가|감소|늘|줄|상승|하락)|"
    r"얼마나\s*(?:늘|줄|오르|내리|증가|감소|높아|낮아|커|작아|더|덜)|"
    r"\bvs\.?\b|\bcompare\b|\bchange\b|\bdifference\b|\bcalculate\b)",
    re.I,
)


# ---- Native fact cross-checking and deterministic arithmetic ----------------

@dataclass(frozen=True)
class NativeFact:
    document_id: str
    version: str
    evidence_id: str
    doc_label: str
    page: int
    printed_label: str | None
    row_label: str
    column_header: str
    raw_value: str
    unit_text: str
    quantity: measurements.Quantity | None
    citation_url: str
    source_kind: str  # "table_cell" | "native_text"
    excerpt: str
    accounting_basis: str = ""


def _norm_text(text: str | None) -> str:
    if not text:
        return ""
    return " ".join(str(text).casefold().split())


def _compact(text: str | None) -> str:
    return re.sub(r"[\s·•\-_/()\[\],.:;]+", "", _norm_text(text))


def _periods_in(text: str | None) -> set[str]:
    if not text:
        return set()
    return essential_checks.extract_periods(text).all_tokens


def _parse_quantity(value_text: str | None, unit_text: str | None) -> measurements.Quantity | None:
    if not value_text or not isinstance(value_text, str):
        return None
    raw = value_text.strip()
    if not raw or not _NUMBER_RE.search(raw):
        return None
    unit = (unit_text or "").strip()
    m = _NUMBER_RE.search(raw)
    if not m:
        return None
    num = m.group(0).replace(",", "")
    rest = (raw[:m.start()] + " " + raw[m.end():]).strip()
    effective_unit = unit or rest
    if not effective_unit:
        return None
    qty = measurements.normalize_quantity(num, default_unit=effective_unit)
    if qty is not None:
        return qty
    # Handle cases where raw already has an inline % or %p (e.g. "12.5%")
    if rest and rest != effective_unit:
        qty = measurements.normalize_quantity(num + rest)
        if qty is not None:
            return qty
    return measurements.normalize_quantity(raw.replace(",", ""))


def _parse_plain_decimal(value_text: str | None) -> Decimal | None:
    if not value_text or not isinstance(value_text, str):
        return None
    m = _NUMBER_RE.search(value_text.strip())
    if not m:
        return None
    try:
        return Decimal(m.group(0).replace(",", ""))
    except Exception:
        return None


def _unit_from_declarations(cell: dict) -> str:
    for note in cell.get("notes") or ():
        if isinstance(note, dict) and note.get("label") == "unit" and note.get("text"):
            return str(note["text"]).strip()
    for item in cell.get("unit") or ():
        if isinstance(item, dict) and item.get("text"):
            return str(item["text"]).strip()
    return ""


def _text_unit_hint(text: str) -> str:
    m = re.search(
        r"(?:단위\s*[:：]\s*([^\n,.)\]]{1,24}))|"
        r"((?:trillion|billion|million|thousand)\s+(?:KRW|USD|EUR|JPY|units|vehicles|tonnes|barrels))|"
        r"((?:KRW|USD|EUR|JPY)\s+(?:trillion|billion|million|thousand))|"
        r"(조\s*원|억\s*원|백만\s*원|천\s*원|만\s*원|원|"
        r"억\s*미\s*달러|백만\s*미\s*달러|만\s*대|천\s*대|대|%|%p|USD|KRW|EUR|JPY|TWh|GWh|MWh|kWh)",
        text,
        re.I,
    )
    if not m:
        return ""
    return next((g.strip() for g in m.groups() if g), "")


def collect_native_facts(
    catalog,
    scope,
    labels: dict[str, str],
    document_ids: set[str],
    citation_builder,
) -> list[NativeFact]:
    """Collect independently verified native table cells and native text sentences.

    Strictly uses stored native catalog rows (`scope.candidates`), NEVER OCR-only strings.
    """
    facts: list[NativeFact] = []
    rows = scope.candidates(catalog, document_ids)
    for row in rows:
        doc_label = labels.get(row.document_id, row.document_id)
        native = row.native or {}
        page_basis = essential_checks.single_accounting_basis(row.text or "")
        for cell in displayed_value.observations(row.document_id, row.version, row.locator, native):
            raw = str(cell.get("raw") or "").strip()
            if not raw or not _NUMBER_RE.search(raw):
                continue
            unit_text = _unit_from_declarations(cell) or _text_unit_hint(row.text or "")
            qty = _parse_quantity(raw, unit_text)
            cell_url = citation_builder(row.evidence_id, row.version, observation=cell, current=True)
            cell_basis = essential_checks.single_accounting_basis(
                f"{cell.get('row_label', '')} {cell.get('header', '')}"
            ) or page_basis
            facts.append(NativeFact(
                document_id=row.document_id,
                version=row.version,
                evidence_id=row.evidence_id,
                doc_label=doc_label,
                page=row.locator.number,
                printed_label=row.locator.printed_label,
                row_label=str(cell.get("row_label") or ""),
                column_header=str(cell.get("header") or ""),
                raw_value=raw,
                unit_text=unit_text,
                quantity=qty,
                citation_url=cell_url,
                source_kind="table_cell",
                excerpt=f"{cell.get('row_label', '')} · {cell.get('header', '')}: {raw}" + (f" ({unit_text})" if unit_text else ""),
                accounting_basis=cell_basis,
            ))
        # Also collect structured native text sentences (non-OCR stored PDF text)
        text_body = row.text or ""
        if text_body.strip():
            page_unit_hint = _text_unit_hint(text_body)
            page_url = citation_builder(row.evidence_id, row.version, current=True)
            for line in re.split(r"[\r\n]+|(?<=[.!?。])\s+", text_body):
                line = line.strip()
                if not line or len(line) > 300 or not _NUMBER_RE.search(line):
                    continue
                line_basis = essential_checks.single_accounting_basis(line) or page_basis
                facts.append(NativeFact(
                    document_id=row.document_id,
                    version=row.version,
                    evidence_id=row.evidence_id,
                    doc_label=doc_label,
                    page=row.locator.number,
                    printed_label=row.locator.printed_label,
                    row_label=line,
                    column_header="",
                    raw_value=line,
                    unit_text=_text_unit_hint(line) or page_unit_hint,
                    quantity=None,
                    citation_url=page_url,
                    source_kind="native_text",
                    excerpt=line,
                    accounting_basis=line_basis,
                ))
    return facts


def _tokens_match(needle: str | None, haystack: str) -> bool:
    if not needle:
        return True
    comp_n = _compact(needle)
    comp_h = _compact(haystack)
    if not comp_n or comp_n in ("전체", "total", "all"):
        return True
    if comp_n in comp_h:
        return True
    words = [w for w in re.findall(r"[가-힣A-Za-z0-9]{2,}", _norm_text(needle)) if w not in ("전체", "합계")]
    return bool(words) and all(w in _norm_text(haystack) for w in words)


def _match_native_fact(obs: dict, region: BoundRegion, native_facts: list[NativeFact]) -> tuple[str, NativeFact | None, str | None]:
    """Cross-check one visual observation against independently stored native facts.

    Returns `(outcome, matched_fact, conflict_note)` where outcome is:
    - `"verified"`: exact numeric + compatible unit + matching period + matching field/subject/series
    - `"conflict"`: same document/field/period/unit exists in native table with a DIFFERENT value
    - `"unmatched"`: no independent native corroboration found
    """
    obs_qty = _parse_quantity(obs.get("value_text"), obs.get("unit"))
    obs_dec = obs_qty.amount if obs_qty is not None else _parse_plain_decimal(obs.get("value_text"))
    if obs_dec is None:
        return "unmatched", None, None

    obs_periods = _periods_in(obs.get("period"))
    obs_basis = obs.get("accounting_basis") or ""
    field_terms = [t for t in (obs.get("field"), obs.get("series")) if t]
    subject = obs.get("subject")
    subj_entities = essential_checks.extract_known_entities(subject)

    # Prioritize facts from the exact selected page first, then other pages of the same document.
    doc_facts = [f for f in native_facts if f.document_id == region.document_id]
    ordered_table_facts = [
        *[f for f in doc_facts if f.source_kind == "table_cell" and f.page == region.physical_page],
        *[f for f in doc_facts if f.source_kind == "table_cell" and f.page != region.physical_page],
    ]
    same_page_matches = []
    same_page_conflicts = []
    other_page_matches = []
    other_page_conflicts = []
    basis_conflicts = []
    for fact in ordered_table_facts:
        combined_labels = f"{fact.row_label} {fact.column_header}"
        if obs_periods:
            fact_periods = _periods_in(combined_labels)
            if not fact_periods or not obs_periods.issubset(fact_periods):
                continue
        if field_terms and not any(_tokens_match(t, combined_labels) for t in field_terms):
            continue
        if fact.page != region.physical_page:
            # Cross-page corroboration must match a real metric/field label, not merely a company/entity name.
            non_entity_fields = [
                t for t in field_terms
                if not (essential_checks.extract_known_entities(t) and _compact(t) == _compact(subject))
            ]
            if not non_entity_fields or not any(_tokens_match(t, combined_labels) for t in non_entity_fields):
                continue
        if subject and _compact(subject) not in ("", "전체", "total", "all"):
            fact_entities = essential_checks.extract_known_entities(f"{combined_labels} {fact.doc_label}")
            if subj_entities and fact_entities:
                if not any(essential_checks._entities_compatible(se, fe) for se in subj_entities for fe in fact_entities):
                    continue
            elif not _tokens_match(subject, f"{combined_labels} {fact.doc_label}"):
                continue
        # Rule 4: strictly prevent matching Consolidated against Separate
        if essential_checks.check_basis_conflict(obs_basis, fact.accounting_basis):
            basis_conflicts.append(fact)
            continue
        # Check unit compatibility when both sides have units
        if obs_qty is not None and fact.quantity is not None:
            if obs_qty.unit != fact.quantity.unit:
                continue
            is_same_page = fact.page == region.physical_page
            if obs_qty.amount == fact.quantity.amount:
                (same_page_matches if is_same_page else other_page_matches).append(fact)
            else:
                (same_page_conflicts if is_same_page else other_page_conflicts).append(fact)
        elif obs_qty is None and fact.quantity is None:
            # Missing unit on observation: cannot confirm without compatible unit!
            continue
        else:
            # One side lacks normalized unit: cannot safely verify numeric equivalence
            continue

    table_matches = same_page_matches if (same_page_matches or same_page_conflicts) else other_page_matches
    table_conflicts = same_page_conflicts if (same_page_matches or same_page_conflicts) else other_page_conflicts

    if table_matches and not table_conflicts:
        return "verified", table_matches[0], None
    if table_conflicts and not table_matches:
        other = table_conflicts[0]
        return "conflict", other, (
            f"원문 {other.page}쪽 표의 확인값({other.raw_value}"
            + (f" {other.unit_text}" if other.unit_text else "")
            + f")과 이미지 판독값({obs.get('value_text')})이 서로 다릅니다."
        )
    if table_matches and table_conflicts:
        other = table_conflicts[0]
        return "conflict", other, "같은 항목에 서로 다른 원문 수치가 존재해 확인이 필요합니다."
    if basis_conflicts:
        other = basis_conflicts[0]
        return "conflict", other, (
            f"회계 기준이 충돌합니다({obs_basis} 기준 vs 원문 {other.page}쪽 {other.accounting_basis} 기준)."
        )

    # Check verified native text passages (exact signed number + unit + local period binding + field)
    if obs_qty is not None:
        raw_num = _NUMBER_RE.search(str(obs.get("value_text") or ""))
        num_str = raw_num.group(0) if raw_num else None
        mag_str = num_str.lstrip("+-") if num_str else None
        is_obs_neg = obs_qty.amount < 0
        text_matches: list[NativeFact] = []
        text_conflicts: list[tuple[NativeFact, str]] = []
        for fact in doc_facts:
            if fact.source_kind != "native_text":
                continue
            line = fact.excerpt
            line_periods = _periods_in(line)
            if obs_periods and not obs_periods.issubset(line_periods):
                continue
            if field_terms and not any(_tokens_match(t, line) for t in field_terms):
                continue
            if subject and _compact(subject) not in ("", "전체", "total", "all"):
                line_entities = essential_checks.extract_known_entities(f"{line} {fact.doc_label}")
                if subj_entities and line_entities:
                    if not any(essential_checks._entities_compatible(se, le) for se in subj_entities for le in line_entities):
                        continue
                elif not _tokens_match(subject, f"{line} {fact.doc_label}"):
                    continue
            if essential_checks.check_basis_conflict(obs_basis, fact.accounting_basis):
                continue
            if not mag_str:
                continue
            # Scan all signed occurrences of `mag_str` in `line` (preserving -, −, △, ▲, and accounting parens)
            occ_re = re.compile(
                rf"(?<![\d.,])(?:(?P<sign>[-−△▲+])\s*|(?P<lp>\())?(?P<mag>{re.escape(mag_str)})(?P<rp>\))?(?![\d.,])"
            )
            hits = list(occ_re.finditer(line))
            if not hits:
                continue
            # Check sign agreement and local period-to-number clause binding
            clauses = re.split(r"[,;|/·]|\s+(?:및|반면|whereas|while)\s+", line)
            sign_matched = False
            opposite_sign_seen = False
            period_mismatch_seen = False
            matched_clause_periods: list[set[str]] = []
            for m in hits:
                raw_sign = m.group("sign") or ""
                is_paren_neg = bool(m.group("lp") and m.group("rp"))
                hit_neg = raw_sign in ("-", "−", "△", "▲") or is_paren_neg
                if hit_neg != is_obs_neg:
                    opposite_sign_seen = True
                    continue
                # Find the specific clause owning this match to prevent year-number swap false-verifies
                pos = m.start()
                owner_clause = line
                cursor = 0
                for cl in clauses:
                    idx = line.find(cl, cursor)
                    if idx >= 0:
                        if idx <= pos < idx + len(cl) + 2:
                            owner_clause = cl
                            break
                        cursor = idx + len(cl)
                cl_periods = _periods_in(owner_clause)
                if not cl_periods and len(line_periods) >= 2:
                    # Fallback: check nearest period within 48 chars immediately preceding this number
                    cl_periods = _periods_in(line[max(0, pos - 48):pos])
                if obs_periods and cl_periods and not (obs_periods & cl_periods):
                    period_mismatch_seen = True
                    continue
                if len(line_periods) >= 2 and not cl_periods:
                    # Ambiguous multi-period sentence where number cannot be bound to its period
                    continue
                matched_clause_periods.append(cl_periods)
                sign_matched = True

            if sign_matched:
                # Reject if the same number appears ambiguously across conflicting periods on the line
                distinct_cl_p = {tuple(sorted(p)) for p in matched_clause_periods if p}
                if len(distinct_cl_p) > 1:
                    continue
                signed_raw = ("-" if is_obs_neg else "") + mag_str
                line_qty = _parse_quantity(signed_raw, fact.unit_text or _text_unit_hint(line))
                if line_qty is not None and line_qty.unit == obs_qty.unit and line_qty.amount == obs_qty.amount:
                    text_matches.append(fact)
            elif opposite_sign_seen:
                text_conflicts.append((fact, f"원문 {fact.page}쪽 수치의 부호가 판독값({obs.get('value_text')})과 반대입니다."))
            elif period_mismatch_seen:
                text_conflicts.append((fact, f"원문 {fact.page}쪽에서 {obs.get('value_text')}은 다른 기간의 수치입니다."))

        if text_matches and not text_conflicts:
            return "verified", text_matches[0], None
        if text_conflicts and not text_matches:
            c_fact, c_note = text_conflicts[0]
            return "conflict", c_fact, c_note

    return "unmatched", None, None


def _supplement_native_facts_for_question(
    question: str,
    existing_observations: list[dict],
    native_facts: list[NativeFact],
    regions: tuple[BoundRegion, ...],
) -> list[dict]:
    """Supplement ONLY missing periods from native tables on the EXACT selected page(s).

    Strictly prevents B3 cross-page / unrelated-metric injection:
    - Never pulls facts from pages the user did not select.
    - Never matches purely on a company/region entity name in `row_label`; requires an actual
      non-entity metric match with BOTH the question and an existing observation's metric/unit.
    - Never appends a fact for a period already covered in `existing_observations`.
    """
    q_periods = _periods_in(question)
    if not q_periods or not existing_observations:
        return []
    covered_periods_by_doc: dict[str, set[str]] = {}
    obs_fields_by_doc: dict[str, set[str]] = {}
    obs_units_by_doc: dict[str, set[str]] = {}
    seen_periods = set()
    for obs in existing_observations:
        did = obs.get("document_id")
        per = _periods_in(obs.get("period"))
        fld = _compact(obs.get("field"))
        seen_periods.add((did, frozenset(per), fld))
        if did:
            covered_periods_by_doc.setdefault(did, set()).update(per)
            if obs.get("field"):
                obs_fields_by_doc.setdefault(did, set()).add(obs["field"])
            if obs.get("series"):
                obs_fields_by_doc.setdefault(did, set()).add(obs["series"])
            qty = obs.get("_quantity") or _parse_quantity(obs.get("value_text"), obs.get("unit"))
            obs_units_by_doc.setdefault(did, set()).add(qty.unit if qty is not None else "")

    selected_pages = {(r.document_id, r.physical_page) for r in regions}
    invalid_docs = {
        r.document_id
        for r in regions
        if essential_checks.classify_source_validity(
            [r.excerpt] + [f.excerpt for f in native_facts if f.document_id == r.document_id],
            question=question,
        )[0]
    }
    q_bases = essential_checks.extract_accounting_basis(question)
    extra = []
    seen_cell_urls = set()
    for fact in native_facts:
        # Strict page scope: NEVER inject facts from unselected pages!
        if (
            fact.source_kind != "table_cell"
            or (fact.document_id, fact.page) not in selected_pages
            or fact.document_id in invalid_docs
            or fact.quantity is None
        ):
            continue
        if essential_checks.check_basis_conflict(q_bases, fact.accounting_basis):
            continue
        combined = f"{fact.row_label} {fact.column_header}"
        fact_periods = _periods_in(combined)
        # Only supplement a period explicitly asked in the question that is MISSING from existing observations!
        missing_periods = (q_periods & fact_periods) - covered_periods_by_doc.get(fact.document_id, set())
        if not missing_periods:
            continue
        # Unit must be compatible with the already-read observations on this document (never inject USD onto scores!)
        doc_units = obs_units_by_doc.get(fact.document_id, set())
        if doc_units and fact.quantity.unit not in doc_units:
            continue
        # Row label must match a genuine metric (NOT just an entity/company name!) present in both question & observations
        if essential_checks.extract_known_entities(fact.row_label):
            non_ent = re.sub(r"\s+", " ", fact.row_label)
            for _canon, pat in essential_checks._COMPILED_ENTITIES:
                non_ent = pat.sub(" ", non_ent)
        else:
            non_ent = fact.row_label
        metric_tokens = [
            w for w in re.findall(r"[가-힣A-Za-z]{2,}", _norm_text(non_ent))
            if w not in ("전체", "합계", "구분", "항목", "연도", "단위", "total", "all", "group")
        ]
        if not metric_tokens or not any(tok in _norm_text(question) for tok in metric_tokens):
            continue
        doc_fields = obs_fields_by_doc.get(fact.document_id, set())
        if not doc_fields or not any(_tokens_match(f, combined) for f in doc_fields):
            continue
        period_str = sorted(missing_periods)[0] + ("년" if re.fullmatch(r"\d{4}", sorted(missing_periods)[0]) else "")
        key = (fact.document_id, frozenset(missing_periods), _compact(fact.row_label))
        if key in seen_periods or fact.citation_url in seen_cell_urls:
            continue
        seen_periods.add(key)
        seen_cell_urls.add(fact.citation_url)
        extra.append({
            "ref": None,
            "field": fact.row_label,
            "subject": fact.doc_label,
            "series": fact.row_label,
            "period": period_str,
            "unit": fact.unit_text or fact.quantity.unit,
            "value_text": fact.raw_value,
            "basis": "native_table",
            "accounting_basis": fact.accounting_basis,
            "visible_text": fact.raw_value,
            "uncertainty": None,
            "verification_status": "verified",
            "verification_label": "원문 확인",
            "verification_note": f"{fact.page}쪽 원문 표에서 대상·기간·단위가 확인되었습니다.",
            "document_id": fact.document_id,
            "version": fact.version,
            "evidence_id": fact.evidence_id,
            "label": fact.doc_label,
            "locator": {"kind": "page", "number": fact.page, "printed_label": fact.printed_label},
            "citation_url": fact.citation_url,
            "native_citation_url": fact.citation_url,
            "geometry_stale": False,
            "citation_label": f"{fact.page}쪽 원문 표 보기",
            "_quantity": fact.quantity,
        })
    return extra


def _format_decimal(value: Decimal) -> str:
    q = value.normalize()
    text = format(q, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    # Insert thousands separators on integer part
    neg = text.startswith("-")
    body = text[1:] if neg else text
    if "." in body:
        whole, frac = body.split(".", 1)
        return ("-" if neg else "") + f"{int(whole):,}.{frac}"
    return ("-" if neg else "") + f"{int(body):,}"


def compute_verified_calculations(
    question: str,
    observations: list[dict],
    *,
    calculation_requested: bool | None = None,
) -> tuple[list[dict], list[dict]]:
    """Deterministically calculate comparisons ONLY on compatible verified observations.

    When `calculation_requested` is explicitly supplied by the AI model, honor that intent
    directly instead of guessing from surface keywords (fixes B4). Falls back to the tightened
    `_COMPARE_INTENT_RE` only when omitted (e.g. direct unit calls without an AI reply).
    Never uses `ai_unverified`, `unreadable`, or `conflict` numbers in confirmed calculations.
    Returns `(calculations, calculation_refusals)`.
    """
    calculations: list[dict] = []
    refusals: list[dict] = []
    q_periods = essential_checks.extract_periods(question)
    has_multi_period = (
        len(q_periods.years) >= 2
        or len(q_periods.quarters) >= 2
        or len(q_periods.halves) >= 2
    )
    wants_comparison = (
        calculation_requested
        if isinstance(calculation_requested, bool)
        else bool(_COMPARE_INTENT_RE.search(question))
    )
    if not wants_comparison:
        return calculations, refusals

    # Group observations by comparable metric/field across periods or documents
    groups: dict[str, list[dict]] = {}
    for obs in observations:
        key = _compact(obs.get("field") or obs.get("series") or "metric")
        groups.setdefault(key, []).append(obs)

    for _key, items in groups.items():
        if len(items) < 2:
            # Check if question explicitly asked for comparison across 2+ periods/docs
            if has_multi_period and items:
                refusals.append({
                    "metric": items[0].get("field") or items[0].get("series") or "비교 항목",
                    "status": "withheld",
                    "code": "missing_operand",
                    "reason": "비교에 필요한 두 기간·대상의 검증된 값이 모두 확보되지 않아 계산을 보류했습니다.",
                    "sources": [i["citation_url"] for i in items if i.get("citation_url")],
                })
            continue

        # Sort chronologically by detected year/quarter if available, else preserve order
        def sort_key(item):
            years = sorted(p for p in _periods_in(item.get("period")) if re.fullmatch(r"\d{4}", p))
            qs = sorted(p for p in _periods_in(item.get("period")) if p.startswith("Q"))
            return (years[0] if years else "9999", qs[0] if qs else "Q9", item.get("document_id") or "")

        ordered = sorted(items, key=sort_key)
        # Check for conflicts or unverified items in the pair
        verified = [i for i in ordered if i.get("verification_status") == "verified" and i.get("_quantity") is not None]
        unverified = [i for i in ordered if i.get("verification_status") != "verified"]

        if len(verified) < 2:
            metric = ordered[0].get("field") or ordered[0].get("series") or "항목"
            if any(i.get("verification_status") == "invalid_source" for i in ordered):
                code, reason = "invalid_source", "폐기·철회·무효 표시가 있는 자료는 계산에 사용할 수 없어 보류했습니다."
            elif any(i.get("verification_status") == "conflict" for i in ordered):
                code, reason = "conflicting_values", "상충하는 수치가 있어 증감액·증감률 계산을 보류했습니다."
            elif any(i.get("verification_status") == "unreadable" for i in ordered):
                code, reason = "unreadable_operand", "읽을 수 없는 항목이 있어 증감액·증감률 계산을 보류했습니다."
            elif unverified:
                periods = [i.get("period") or i.get("label") or "항목" for i in unverified if i.get("verification_status") == "ai_unverified"]
                who = ", ".join(periods[:2]) if periods else "일부 값"
                code = "unverified_operand"
                reason = f"{who} 값이 아직 원문으로 독립 확인되지 않아 증감액·증감률 계산을 보류했습니다. 원문 영역을 확인하세요."
            else:
                code, reason = "missing_unit", "단위가 확인되지 않아 계산을 보류했습니다."
            refusals.append({
                "metric": metric,
                "status": "withheld",
                "code": code,
                "reason": reason,
                "sources": [i["citation_url"] for i in ordered if i.get("citation_url")],
            })
            continue

        # Take the first and last verified observations with distinct period or document
        a, b = verified[0], verified[-1]
        # Rule 2: strictly block mixing different companies/regions/subjects across different periods
        subj_a = essential_checks.canonical_entity(a.get("subject"))
        subj_b = essential_checks.canonical_entity(b.get("subject"))
        if subj_a and subj_b and not essential_checks._entities_compatible(subj_a, subj_b):
            if _periods_in(a.get("period")) != _periods_in(b.get("period")):
                refusals.append({
                    "metric": a.get("field") or "항목",
                    "status": "withheld",
                    "code": "subject_mismatch",
                    "reason": f"서로 다른 기업·지역·대상({a.get('subject')} vs {b.get('subject')})의 다른 시점 수치는 혼용해 계산할 수 없어 보류했습니다.",
                    "sources": [x["citation_url"] for x in (a, b) if x.get("citation_url")],
                })
                continue
        # Rule 3: strictly block mixing incompatible period granularities (e.g. Q2/H1 vs full-year)
        pa_set = essential_checks.extract_periods(a.get("period"))
        pb_set = essential_checks.extract_periods(b.get("period"))
        if (bool(pa_set.quarters) != bool(pb_set.quarters)) or (bool(pa_set.halves) != bool(pb_set.halves)):
            refusals.append({
                "metric": a.get("field") or "항목",
                "status": "withheld",
                "code": "period_mismatch",
                "reason": f"비교 기간 단위가 서로 달라({a.get('period') or '연간'} vs {b.get('period') or '연간'}) 계산을 보류했습니다.",
                "sources": [x["citation_url"] for x in (a, b) if x.get("citation_url")],
            })
            continue
        # Rule 4: strictly block mixing Consolidated vs Separate accounting bases
        if basis_err := essential_checks.check_basis_conflict(a.get("accounting_basis"), b.get("accounting_basis")):
            refusals.append({
                "metric": a.get("field") or "항목",
                "status": "withheld",
                "code": "basis_mismatch",
                "reason": basis_err,
                "sources": [x["citation_url"] for x in (a, b) if x.get("citation_url")],
            })
            continue
        if (a.get("period"), a.get("document_id")) == (b.get("period"), b.get("document_id")):
            if a["_quantity"].amount != b["_quantity"].amount:
                refusals.append({
                    "metric": a.get("field") or "항목",
                    "status": "withheld",
                    "code": "conflicting_editions",
                    "reason": "같은 대상·기간에 서로 다른 수치가 확인되어 계산을 보류했습니다.",
                    "sources": [x["citation_url"] for x in (a, b) if x.get("citation_url")],
                })
            continue

        qa: measurements.Quantity = a["_quantity"]
        qb: measurements.Quantity = b["_quantity"]
        metric = a.get("field") or b.get("field") or "항목"
        if qa.unit != qb.unit:
            refusals.append({
                "metric": metric,
                "status": "withheld",
                "code": "unit_mismatch",
                "reason": f"단위가 서로 달라({a.get('unit') or qa.unit} vs {b.get('unit') or qb.unit}) 계산을 보류했습니다.",
                "sources": [x["citation_url"] for x in (a, b) if x.get("citation_url")],
            })
            continue

        # Compute deterministic difference in display scale when scales match, else canonical base
        same_scale = qa.scale == qb.scale and (a.get("unit") or "").strip() == (b.get("unit") or "").strip()
        if same_scale:
            diff_val = qb.value - qa.value
            display_unit = (a.get("unit") or qa.unit).strip()
        else:
            diff_val = qb.amount - qa.amount
            display_unit = qa.unit

        is_percent = qa.unit == "%"
        diff_unit = "%p" if is_percent else display_unit
        direction = "증가" if diff_val > 0 else "감소" if diff_val < 0 else "동일"
        abs_diff = abs(diff_val)

        pct_change = None
        pct_note = None
        if not is_percent:
            if qa.amount == 0:
                pct_note = "기준값이 0이어서 증감률(%)은 계산하지 않았습니다."
            else:
                pct_change = ((qb.amount - qa.amount) / abs(qa.amount)) * Decimal(100)
                pct_change = pct_change.quantize(Decimal("0.1"))

        summary_parts = [f"{_format_decimal(abs_diff)}{(' ' + diff_unit) if diff_unit and not diff_unit.startswith('%') else diff_unit} {direction}"]
        if pct_change is not None:
            pct_dir = "증가" if pct_change > 0 else "감소" if pct_change < 0 else "변동 없음"
            summary_parts.append(f"{_format_decimal(abs(pct_change))}% {pct_dir}")

        calculations.append({
            "metric": metric,
            "from_label": f"{a.get('period') or a.get('label')} ({a.get('value_text')} {a.get('unit') or qa.unit})",
            "to_label": f"{b.get('period') or b.get('label')} ({b.get('value_text')} {b.get('unit') or qb.unit})",
            "difference_text": summary_parts[0],
            "percent_change_text": summary_parts[1] if len(summary_parts) > 1 else None,
            "summary": ", ".join(summary_parts),
            "note": pct_note,
            "operands": [
                {"period": a.get("period"), "value_text": a.get("value_text"), "unit": a.get("unit") or qa.unit,
                 "label": a.get("label"), "citation_url": a.get("citation_url")},
                {"period": b.get("period"), "value_text": b.get("value_text"), "unit": b.get("unit") or qb.unit,
                 "label": b.get("label"), "citation_url": b.get("citation_url")},
            ],
        })

    return calculations, refusals
