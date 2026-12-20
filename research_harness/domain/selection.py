"""Fill contract slots from authorized evidence only, with bounded targeted retrieval."""

from dataclasses import replace
import re

from ..retrieval import lexical
from ..storage import Evidence
from . import bound_sources, adjudication, calc, readers, regional_sales, registry
from .contracts import Plan, Slot, eligible_status, identifier_pattern, note_exclusion
from .evidence_search import RANKED_DEPTH, expand

TARGETED_PER_METRIC = 2      # targeted queries per metric
TARGETED_TOP = 5
TARGETED_TOTAL = 12


def metric_queries(metric: dict, slots: list[Slot]) -> list[str]:
    spec = metric["reader"]
    english = [t for group in metric["question_terms"] for t in group if re.fullmatch(r"[A-Za-z0-9 ().·/-]+", t)]
    if spec["type"] == "regional_share":
        return [spec["caption"]]
    if spec["type"] == "table_rows":
        rows = sorted({s.want["label"] for s in slots})
        return [" ".join([spec["block_start"], *rows]), " ".join([*rows, *spec["notes_required"]])]
    if spec["type"] in ("period_table", "forecast_table"):
        supplemental = [spec["row"], *english]
        if spec.get("standalone_caption") and any(s.want.get("period_class") == "q2_standalone" for s in slots):
            supplemental = [spec["standalone_caption"], spec["row"], "7-9"]
        return [" ".join([*spec["page_terms"], spec["row"]]), " ".join(supplemental)]
    if spec["type"] == "native_chart":
        return [" ".join(spec["title_terms"]), " ".join(english)]
    if spec["type"] == "text_statement":
        words = [re.sub(r"\(\?P<\w+>[^)]*\)|\\[a-z]|[\\()?*+]", " ", p["regex"]) for p in spec["patterns"]]
        return [" ".join(w.split()[:14]) for w in words]
    if spec["type"] == "year_table":
        rows = sorted({s.want["label"] for s in slots})
        return [" ".join([spec["block_start"], *rows]), " ".join(rows + [spec["rows"][r]["body_label"] for r in rows])]
    if spec["type"] == "pdf_chart_text":
        codes = sorted({s.want["code"] for s in slots})
        return [" ".join(codes + ["Presentation Number"]), " ".join(codes)]
    return []


def read(metric: dict, row: Evidence, slots: list[Slot]) -> readers.Reading:
    spec = metric["reader"]
    kind = spec["type"]
    if kind == "regional_share":
        return bound_sources.regional_share(metric, row)
    if kind == "table_rows":
        return readers.read_table_rows(metric, row, sorted({s.want["label"] for s in slots}, key=list(spec["rows"]).index))
    if kind == "period_table":
        return readers.read_period_table(metric, row)
    if kind == "forecast_table":
        return readers.read_forecast_table(metric, row)
    if kind == "native_chart":
        return readers.read_native_chart(metric, row)
    if kind == "text_statement":
        return readers.read_text_statement(metric, row)
    if kind == "year_table":
        return readers.read_year_table(metric, row, sorted({s.want["label"] for s in slots}))
    if kind == "pdf_chart_text":
        slot = slots[0]
        return readers.read_pdf_chart_text(metric, row, slot.want["code"], slot.want["criterion"])
    return readers.Reading("no_match")


class Selector:
    def __init__(self, allowed: list[Evidence], log: list, labels: dict[str, str] | None = None,
                 *, refresh=None, read_context=None):
        self.allowed = allowed
        self.labels = labels or {}
        self.by_id = {row.evidence_id: row for row in allowed}
        self.log = log
        self.refresh = refresh
        self.read_context = read_context
        self.targeted = 0
        self.vintages: dict[str, dict | None] = {}
        self.readings: dict[str, readers.Reading] = {}
        self.issuers: dict[tuple[str, str], Evidence | None] = {}

    def issuer(self, document_id: str, name: str) -> Evidence | None:
        key = (document_id, name)
        if key not in self.issuers:
            cover = next((row for row in self.pool({document_id}) if row.locator.number == 1
                          and name in {readers.norm(line) for line in row.text.splitlines()}), None)
            self.issuers[key] = self.context(cover) if cover is not None else None
        return self.issuers[key]

    def pool(self, documents: set[str] | None = None) -> list[Evidence]:
        if self.refresh is not None:
            return [row for row in self.refresh(documents) if row.evidence_id in self.by_id]
        return [row for row in self.allowed if documents is None or row.document_id in documents]

    def context(self, row: Evidence) -> Evidence:
        return self.read_context(row) if self.read_context is not None else row

    def reviewed_page(self, version: str, number: int) -> Evidence | None:
        documents = {row.document_id for row in self.allowed if row.version == version}
        found = adjudication.reviewed_page(self.pool(documents), version, number)
        return self.context(found) if found is not None else None

    def query(self, text: str, purpose: str, documents: set[str] | None = None) -> list[Evidence]:
        if self.targeted >= TARGETED_TOTAL:
            self.log.append({"purpose": purpose, "query": text, "skipped": "targeted_budget_exhausted"})
            return []
        self.targeted += 1
        pool = self.pool(documents)
        hits = [row for row, _ in lexical(pool, text, TARGETED_TOP)] if pool else []
        self.log.append({"purpose": purpose, "query": text,
                         "results": [{"evidence_id": h.evidence_id, "locator": readers.locator_of(h)} for h in hits]})
        return hits

    def source_documents(self, metric: dict) -> set[str] | None:
        """Approved documents whose label names a source of this metric; None when the metric is source-agnostic."""
        terms = metric.get("source_terms")
        if not terms:
            return None
        present = {row.document_id for row in self.allowed}
        return {doc for doc, label in self.labels.items() if doc in present and registry.any_term(label, terms)}

    def chart_lookup(self, metric: dict, documents: set[str] | None) -> list[Evidence]:
        """Structured lookup of native charts by the verified title (no ranking involved)."""
        if self.targeted >= TARGETED_TOTAL:
            return []
        self.targeted += 1
        terms = metric["reader"]["title_terms"]
        hits = [row for row in self.pool(documents)
                if any(item.get("kind") == "chart" and all(t in item.get("title", "") for t in terms)
                        for item in (row.native or {}).get("items") or [])][:TARGETED_TOP]
        self.log.append({"purpose": f"chart_title:{metric['metric_id']}", "query": " ".join(terms),
                         "results": [{"evidence_id": h.evidence_id, "locator": readers.locator_of(h)} for h in hits]})
        return hits

    def vintage(self, document_id: str) -> dict | None:
        if document_id not in self.vintages:
            rows = sorted(self.pool({document_id}), key=lambda row: row.locator.number)
            found = next((v for row in rows[:3] if (v := readers.read_vintage(self.context(row)))), None)
            if found is None:
                for r in self.query("Revised version Financial Results Typeset", f"vintage:{document_id}", {document_id}):
                    if (found := readers.read_vintage(self.context(r))):
                        break
            self.vintages[document_id] = found
        return self.vintages[document_id]


def _assign(metric: dict, slots: list[Slot], row: Evidence, reading: readers.Reading, how: str, sel: Selector):
    kind = metric["reader"]["type"]
    for slot in slots:
        if slot.status not in ("missing", "unbound", "condition_excluded"):
            continue
        want = slot.want
        if reading.status == "unbound":
            if slot.status == "missing":
                slot.status, slot.note, slot.found_by = "unbound", reading.note, how
                slot.evidence_ids = [row.evidence_id]
            continue
        facts = []
        if kind == "regional_share":
            if want.get("reason"):
                if (reading.reason and {"China", "Europe"} <= set(want["regions"])
                        and want["years"] and reading.reason.startswith("By " + want["years"][-1] + " ")):
                    candidates = [f for f in reading.facts if f.period == want["years"][-1]]
                    if candidates and all(eligible_status(slot, f.status) for f in candidates):
                        slot.quote = reading.reason
                        slot.status, slot.evidence_ids, slot.found_by = "satisfied", [row.evidence_id], how
                    else:
                        note_exclusion(slot)
                continue
            facts = [f for f in reading.facts if (f.entity, f.period) == (want["entity"], want["period"])]
        elif kind == "table_rows":
            facts = [f for f in reading.facts if (f.label, f.entity, f.period) == (want["label"], want["entity"], want["period"])]
        elif kind in ("native_chart", "text_statement"):
            facts = [f for f in reading.facts if f.period == want["period"]]
            if kind == "native_chart" and facts:
                expected = metric["scenario"].split(" / ")
                if sorted(f.scenario for f in facts) != sorted(expected):
                    slot.status, slot.note = "unbound", "시나리오 누락·중복 또는 범위 불일치"
                    continue
        elif kind == "period_table":
            facts = [f for f in reading.facts if f.column == want["column"] and f.period_class == want["period_class"]
                     and (want["fiscal_year"] is None
                          or readers.period_class(f.period)["fiscal_year"] == want["fiscal_year"])]
        elif kind == "forecast_table":
            vintage = sel.vintage(row.document_id)
            order = vintage.get("release_order") if vintage else None
            target = want["release"]
            if target is None or order == target:
                facts = [f for f in reading.facts if f.column == "new_forecast"]
            if want.get("fiscal_year") and facts and readers.period_class(facts[0].period)["fiscal_year"] != want["fiscal_year"]:
                facts = []
            if facts:
                slot.vintage = vintage
        elif kind == "year_table":
            facts = [f for f in reading.facts if f.label == want["label"] and f.period == want["period"]]
            clash = [c for c in reading.conflicts if c["label"] == want["label"] and c["period"] == want["period"]]
            if facts and clash and all(eligible_status(slot, f.status) for f in facts):
                slot.status, slot.facts, slot.conflicts = "conflict", facts, clash
                slot.evidence_ids, slot.found_by = [row.evidence_id], how
                slot.note = "같은 원문 안에서 본문과 표 값이 다름. 어느 값도 확정하지 않음"
                continue
        if facts:
            if not all(eligible_status(slot, f.status) for f in facts):
                note_exclusion(slot)
                continue
            slot.status, slot.facts, slot.evidence_ids, slot.found_by = "satisfied", facts, [row.evidence_id], how
            if kind == "period_table" and (issuer := metric["reader"].get("issuer")):
                cover = sel.issuer(row.document_id, issuer)
                if cover.evidence_id != row.evidence_id:
                    slot.evidence_ids.append(cover.evidence_id)
            if slot.vintage and slot.vintage["evidence_id"] != row.evidence_id:
                slot.evidence_ids.append(slot.vintage["evidence_id"])
            slot.note = None


def _reviewed_forecast_alternative(metric: dict, slots: list[Slot], sel: Selector):
    missing = [s for s in slots if s.status in ("missing", "unbound", "condition_excluded") and s.want["release"] == 1
               and s.want["fiscal_year"] in (None, 2027)]
    if not missing:
        return
    # The reviewed TOY1 table takes precedence even if ranking missed it.
    first = sel.reviewed_page(adjudication.TOY1, 12)
    if first is not None:
        _assign(metric, missing, first, read(metric, first, missing), "document_scan", sel)
    cover = sel.reviewed_page(adjudication.TOY1, 1)
    alternative = sel.reviewed_page(adjudication.TOY2, 12)
    if cover is None or alternative is None or all(slot.status == "satisfied" for slot in missing):
        return
    equivalent = read(metric, alternative, missing)
    fact = next((f for f in equivalent.facts if f.column == "previous_forecast"
                 and f.period == adjudication.TOYOTA_REVIEWED_PERIOD), None)
    if fact is not None:
        for slot in missing:
            if slot.status == "satisfied":
                continue
            if not eligible_status(slot, fact.status):
                note_exclusion(slot)
                continue
            slot.status, slot.found_by = "satisfied", "document_scan"
            slot.facts = [replace(fact, binding="reviewed_previous_forecast_equivalent")]
            slot.evidence_ids = [alternative.evidence_id, cover.evidence_id]
            slot.note = "검토된 FY2027 수치 등가. 2분기 자료 p.12 Previous Forecast 열 사용"


def _fill_regional_sales(slot: Slot, sel: Selector):
    chosen = None
    for row in sel.pool():
        for fact in regional_sales.facts(row, slot.want["entity"], slot.want["period"]):
            if not eligible_status(slot, fact.status):
                note_exclusion(slot)
                continue
            if chosen is None:
                chosen = fact
            elif fact.value != chosen.value:
                slot.status = "conflict"
                slot.note = "같은 지역과 연도의 판매량이 출처에서 서로 다릅니다."
                slot.evidence_ids = list(dict.fromkeys((chosen.evidence_id, fact.evidence_id)))
                slot.found_by = "document_scan"
                return
    if chosen is not None:
        slot.status, slot.facts = "satisfied", [chosen]
        slot.evidence_ids, slot.found_by = [chosen.evidence_id], "document_scan"
        slot.note = None


def fill(plan: Plan, allowed: list[Evidence], ranked: list[Evidence], question: str,
         labels: dict[str, str] | None = None, *, refresh=None, read_context=None, tables=()) -> tuple[Selector, list[dict]]:
    log: list[dict] = []
    sel = Selector(allowed, log, labels, refresh=refresh, read_context=read_context)
    groups: dict[str, list[Slot]] = {}
    for slot in plan.slots:
        if slot.kind == "metric" and slot.status == "missing":
            groups.setdefault(slot.metric_id, []).append(slot)
    for mid, slots in groups.items():
        if mid == regional_sales.METRIC:
            _fill_regional_sales(slots[0], sel)
            continue
        metric = registry.metrics()[mid]
        if metric["reader"]["type"] == "sidecar":
            bound_sources.fill_tables(metric, slots, sel.pool(), tables, question)
            continue
        seen = set()

        def attempt(rows, how, *, fill_slots=slots):
            for row in rows:
                if row.evidence_id in seen:
                    continue
                seen.add(row.evidence_id)
                issuer = metric["reader"].get("issuer")
                if issuer and not sel.issuer(row.document_id, issuer):
                    continue
                reading = read(metric, row, slots)
                if reading.status != "no_match":
                    sel.readings[row.evidence_id + "|" + mid] = reading
                    _assign(metric, fill_slots, row, reading, how, sel)
                if all(s.status in ("satisfied", "conflict") for s in fill_slots):
                    return True
            return False

        documents = sel.source_documents(metric)
        if documents is not None and not documents:
            log.append({"purpose": f"metric:{mid}", "skipped": "named_source_not_approved_or_not_registered"})
            continue
        if attempt([r for r in ranked[:RANKED_DEPTH] if documents is None or r.document_id in documents], "ranked"):
            continue
        if metric["reader"]["type"] == "native_chart" and attempt(sel.chart_lookup(metric, documents), "targeted"):
            continue
        for query in metric_queries(metric, slots)[:TARGETED_PER_METRIC]:
            if attempt(sel.query(query, f"metric:{mid}", documents), "targeted"):
                break
        if metric["reader"].get("reviewed_previous_forecast"):
            _reviewed_forecast_alternative(metric, slots, sel)
        # Keep existing named-source, targeted and reviewed decisions first.
        # Every extra page must pass the same reader, issuer and slot checks.
        missing = [s for s in slots if s.status == "missing"]
        if missing and not plan.holds:
            pool = sel.pool(documents)
            for stage, rows in expand(ranked, pool):
                if attempt(rows, stage, fill_slots=missing):
                    break
                missing = [s for s in missing if s.status == "missing"]
                if not missing:
                    break
    for slot in plan.slots:
        if slot.kind == "anchor":
            token = slot.want["token"]
            pattern = identifier_pattern(token)
            documents = set(plan.named_documents) or None
            chosen = [eid for s in plan.slots for eid in s.evidence_ids]
            pool = [sel.by_id[e] for e in chosen] + ranked[:RANKED_DEPTH]
            hit = next((r for r in pool if (documents is None or r.document_id in documents)
                        and pattern.search(r.text)), None)
            how = "selected" if hit is not None and hit.evidence_id in chosen else "ranked"
            if hit is None:
                hit = next((r for r in sel.query(token, f"anchor:{token}", documents) if pattern.search(r.text)), None)
                how = "targeted"
            if hit is None and not plan.holds:
                for stage, rows in expand(ranked, sel.pool(documents)):
                    hit = next((r for r in rows if pattern.search(r.text)), None)
                    if hit is not None:
                        how = stage
                        break
            if hit is not None:
                slot.status, slot.evidence_ids, slot.found_by = "satisfied", [hit.evidence_id], how
        elif slot.kind == "source":
            doc = slot.want["document_id"]
            hit = next((r for r in ranked[:RANKED_DEPTH] if r.document_id == doc), None)
            how = "ranked"
            if hit is None:
                pool = sel.query(question, f"source:{doc}", {doc})
                hit, how = (pool[0], "targeted") if pool else (None, None)
            if hit is not None:
                slot.status, slot.evidence_ids, slot.found_by = "satisfied", [hit.evidence_id], how
        elif slot.kind == "vintage" and slot.want.get("release") and slot.want["fiscal_year"] in (None, 2027):
            release = slot.want["release"]
            version = {1: adjudication.TOY1, 2: adjudication.TOY2}[release]
            cover = sel.reviewed_page(version, 1)
            vintage = readers.read_vintage(cover) if cover else None
            if vintage and vintage.get("release_order") == release and vintage.get("date"):
                slot.status, slot.evidence_ids, slot.found_by, slot.vintage = (
                    "satisfied", [cover.evidence_id], "document_scan", vintage)
    if plan.contract == "structured_comparison":
        docs = []
        for slot in plan.slots:
            if slot.kind == "metric":
                for eid in slot.evidence_ids:
                    doc = sel.by_id[eid].document_id
                    if doc not in docs:
                        docs.append(doc)
        for doc in docs:
            vintage = sel.vintage(doc)
            slot = Slot(f"vintage:{doc}", "vintage", "출처별 발행·기준 시점", want={"document_id": doc},
                        alternatives=["표지·판권·발행 표기 위치(OR)"])
            if vintage:
                slot.status, slot.evidence_ids, slot.found_by, slot.vintage = "satisfied", [vintage["evidence_id"]], "document_scan", vintage
            plan.slots.append(slot)
    return sel, log


def calculations(plan: Plan, source_of: dict[str, str]) -> tuple[list[dict], list[dict]]:
    """Run requested calculations on bound facts. Returns (results, refusals)."""
    results, refusals = [], []
    by_metric: dict[str, list] = {}
    for slot in plan.slots:
        if (slot.kind == "metric" and slot.status == "satisfied"
                and all(eid in source_of for eid in slot.evidence_ids)):
            by_metric.setdefault(slot.metric_id, []).extend((slot, f) for f in slot.facts if eligible_status(slot, f.status))
    for spec in plan.calcs:
        pairs = by_metric.get(spec["metric_id"], [])
        calc_id = f"C{len(results) + 1}"
        try:
            if spec["kind"] == "scenario_gap":
                choice = [[f for _, f in pairs if f.period == spec["year"] and f.scenario == name]
                          for name in spec["pair"]]
                if len(choice) != 2 or any(len(g) != 1 for g in choice):
                    raise calc.NotComparable("ambiguous_scenario")
                after, before = (group[0] for group in choice)
                results.append(calc.scenario_gap(calc_id, before, after, source_of))
            elif spec["kind"] == "consensus":
                required = [s for s in plan.slots if s.metric_id == spec["metric_id"]]
                if len(pairs) != len(required) or len({f.qualifier for _, f in pairs}) != 1:
                    raise calc.NotComparable("incomplete_table_consensus")
                before = next(f for _, f in pairs if f.period == spec["before"])
                after = next(f for _, f in pairs if f.period == spec["after"])
                if not before.value:
                    raise calc.NotComparable("zero_baseline")
                results.append(calc.change(calc_id, before, after,
                               source_ids=sorted({source_of[f.evidence_id] for _, f in pairs})))
            elif spec["kind"] == "change":
                before = next(f for _, f in pairs if f.label == spec["label"] and f.entity == spec["entity"] and f.period == spec["before"])
                after = next(f for _, f in pairs if f.label == spec["label"] and f.entity == spec["entity"] and f.period == spec["after"])
                sources = sorted({source_of[before.evidence_id], source_of[after.evidence_id]})
                results.append(calc.change(calc_id, before, after, source_ids=sources))
            elif spec["kind"] == "revision":
                first = next(f for s, f in pairs if s.want.get("release") == spec["before_release"])
                last = next(f for s, f in pairs if s.want.get("release") == spec["after_release"])
                sources = sorted({source_of[first.evidence_id], source_of[last.evidence_id]})
                results.append(calc.change(calc_id, first, last, kind="revision", source_ids=sources))
            elif spec["kind"] == "standalone_quarter":
                q1 = next(f for s, f in pairs if s.want.get("period_class") == "q1")
                h1 = next(f for s, f in pairs if s.want.get("period_class") == "h1_cumulative")
                sources = sorted({source_of[q1.evidence_id], source_of[h1.evidence_id]})
                results.append(calc.standalone_quarter(calc_id, h1, q1, source_ids=sources))
        except StopIteration:
            refusals.append({"calculation": spec, "reason": "operand_missing"})
        except calc.NotComparable as error:
            refusals.append({"calculation": spec, "reason": error.reason})
    return results, refusals
