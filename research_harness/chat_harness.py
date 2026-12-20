"""Chat Harness. Answer questions, compare sources and validate claims on authorized evidence.

Registration and tag generation have separate owners. AccessScope and the
caller's explicit document selection bound both model and local queries.
"""

from collections import OrderedDict
from contextlib import nullcontext
from dataclasses import asdict, dataclass, field, replace
import secrets
from threading import Lock
from time import perf_counter

from . import ai_doc_analysis, dense, embedding_search, kure_search, pdf_reading, reading, source_media, workspace_memory
from .authorization import AccessScope
from .clarifications import Pending as PendingClarification
from .contracts import Failure
from .domain import (adjudication, answer, deterministic_query, displayed_value, narrative_contract,
                     regional_sales, source_lookup, structured_query)
from .domain.evidence_search import EXPANDED_DEPTH, include_sources
from .domain.selection import RANKED_DEPTH
from .generation import public_generation
from .guest_plan import GuestPlan
from .office_render import docx_section_picture, docx_section_sketch, slide_picture, slide_sketch
from .public_excerpt import evidence_excerpt
from .retrieval import lexical, tokens
from .storage import Catalog
from .validation import check_results


@dataclass(frozen=True)
class SalesContext:
    region: str
    evidence_id: str
    document_id: str
    version: str


@dataclass(frozen=True)
class ComparisonContext:
    dataset: dict
    facts: tuple
    sources: tuple


@dataclass(frozen=True)
class QuestionTurn:
    selected: frozenset[str] | None
    sales: SalesContext | None
    comparison: ComparisonContext | None
    reading: tuple
    reading_versions: tuple
    pending: PendingClarification | None = None
    index: int = 0


@dataclass
class QuestionSession:
    topic_setup_done: bool = False
    shortcut_hint_shown: bool = False
    sales: SalesContext | None = None
    comparison: ComparisonContext | None = None
    reading: tuple = ()   # Immutable exchanges on this branch. The request selects how many to send.
    selected: frozenset[str] | None = None
    turns: OrderedDict[str, QuestionTurn] = field(default_factory=OrderedDict)
    # Monotonic within this session, including after reset. No other turn tokens leave the server.
    turn_index: int = 0
    feedback: OrderedDict = field(default_factory=OrderedDict, repr=False)
    lock: Lock = field(default_factory=Lock)

    def clear_active(self):
        self.sales = self.comparison = None
        self.reading = ()
        self.selected = None

    def reset(self):
        """A grade change must also invalidate every inactive tab."""
        self.clear_active()
        self.turns.clear()
        self.feedback.clear()

    def forget_documents(self, removed):
        """Discard dependent contexts, even if an identical file is later uploaded again."""
        def affected(context):
            if context.selected and not removed.isdisjoint(context.selected):
                return True
            if context.sales and context.sales.document_id in removed:
                return True
            if context.comparison and any(row.get("document_id") in removed
                                          for row in (*context.comparison.facts, *context.comparison.sources)):
                return True
            return any(not removed.isdisjoint(ids) for item in context.reading
                       for ids in (item.documents, item.cited, item.listed))

        for key, receipt in list(self.feedback.items()):
            if any(doc in removed for doc, _ in receipt.dependencies):
                self.feedback.pop(key, None)
        if affected(self):
            self.clear_active()
        for token, turn in list(self.turns.items()):
            if affected(turn):
                del self.turns[token]

    def remember(self, versions, pending, *, limit):
        # Retain only the context needed for a follow-up, never a client-supplied answer.
        docs = {doc for item in self.reading for doc in item.documents}
        if pending:
            docs.update(pending.scope)
        token = secrets.token_hex(16)
        self.turn_index += 1
        self.turns[token] = QuestionTurn(self.selected, self.sales, self.comparison, self.reading,
                                        tuple((doc, versions.get(doc)) for doc in docs), pending, self.turn_index)
        if len(self.turns) > limit:
            self.turns.popitem(last=False)
        return token

    def restore(self, token, selected, versions):
        turn = self.turns.get(token)
        # A missing/expired handle must never fall back to another tab's last answer.
        if turn is None or turn.selected != selected:
            return
        self.sales, self.comparison = turn.sales, turn.comparison
        if all(saved and saved[1] and versions.get(doc) == saved for doc, saved in turn.reading_versions):
            self.reading = turn.reading

    def plan_guest(self, text, documents, order, *, provider, previous, reply, versions):
        """Plan only within the consented document mapping supplied by the access layer."""
        plan = GuestPlan.for_essential_chat(tuple(documents.values()), tuple(documents.get(key) for key in order))
        if not reply:
            return text, plan
        turn = self.turns.get(previous)
        pending = turn.pending if turn else None
        if (not pending or not versions or pending.original != text or pending.provider != provider
                or turn.selected != frozenset(plan.scope) or set(pending.scope) != set(plan.scope)
                or any(not saved or not saved[1] or versions.get(doc) != saved
                       for doc, saved in turn.reading_versions)):
            raise Failure("clarification", "clarification_expired")
        # Restore the checked order. A later result list cannot redirect an ordinal answer.
        plan.scope, plan.results = pending.scope, pending.results
        choice = pending.prompt.resolve(reply.strip())
        if pending.selected and not choice.documents:
            choice = replace(choice, documents=pending.selected)
        plan.reply = choice
        return f"{pending.original}\n(보충: {choice.reply or choice.label})", plan

    def record_answer(self, text, answer, read, earlier, plan, *, provider, local_guest):
        """Retain only the checked context needed by this session's next turn."""
        if read and read.get("status") == "candidates":
            # Browsing is local. Neither the lookup text nor unconfirmed choices enter a later prompt.
            self.reading = earlier
            return None
        # A new batch changes what can be concluded without changing the file digest.
        # Retain the question, never reuse provisional facts, rankings or answer text.
        if answer and any(item.get("status") == "partial_index" for item in answer.get("limitations", ())):
            answer = None
        provisional = read and (read.get("review_hint") in {"choose_issue", "edition", "requested_page",
                                                           "requested_section", "aggregate_scope"}
                                or any(item.get("kind") in ("partial_index", "table_scope", "comparison_order")
                                       for item in read.get("checks", ())))
        comparisons = {f["status"] for f in (answer or read or {}).get("cross_check", ())}
        if comparisons & {"conflict", "uncertain", "corrected"}:
            self.comparison = self.sales = None
            # A report on conflicting values can be complete. Do not replay it as a verified number.
            if read and (getattr(plan, "luna_assist", False)
                         or (read.get("status") == "answer" and "conflict" in comparisons)):
                provisional = True
        if answer is not None and answer.get("comparison"):
            dataset = answer["comparison"]
            ids = {row["fact_id"] for row in dataset["rows"]}
            marks = {marker for row in dataset["rows"] for marker in row["support_markers"]}
            self.comparison = ComparisonContext(dataset, tuple(row for row in answer["facts"] if row["fact_id"] in ids),
                                                 tuple(row for row in answer["sources"] if row["marker"] in marks))
        if answer is not None and answer["status"] == "answered" and len(answer["facts"]) == 1:
            fact = answer["facts"][0]
            if fact["metric_id"] == regional_sales.METRIC:
                self.sales = SalesContext(fact["entity"], fact["evidence_id"], fact["document_id"], fact["version"])
        # Follow-up questions: this question, and the AI answer's summary with the documents it was given and quoted.
        # The next request hands the summary over only while those documents are on its own shelf.
        # A document list hands over its documents in order (`listed`), without reasons or excerpts.
        answered = (read and (read["status"] in reading.STATUSES or read["status"] == reading.DOCUMENTS_STATUS)
                    and (read.get("written_by") != "program"
                         or (read["status"] in ("answer", "partial") and read.get("quotes"))))
        if read and read["status"] == "hold":
            # Even a refusal may mention an unverified figure. Keep the question scoped
            # to its original sources, without carrying any answer or suggested locator.
            this = reading.Earlier(text, documents=frozenset(read.get("served_documents", ())))
        elif answered and read["status"] == reading.DOCUMENTS_STATUS:
            this = reading.Earlier(text, "" if provisional else read["summary"], frozenset(read["served_documents"]), (),
                                   tuple(item["document_id"] for item in read["documents"]))
        elif answered and not provisional:
            cited_docs = tuple(dict.fromkeys(
                item["document_id"]
                for item in (*(read.get("quotes") or ()), *(read.get("looked_sources") or ()))
                if item.get("document_id")
            ))
            served = frozenset(read["served_documents"])
            automatic = (read.get("visual_read") or {}).get("automatic")
            # Preserve the page as a follow-up location, never as a verified text quotation.
            references = read.get("looked_sources") if automatic else read.get("quotes")
            pages = tuple(dict.fromkeys(
                (q["document_id"], q["locator"]["number"], q["version"])
                for q in references or ()
                if read["status"] in ("answer", "partial") and (automatic or q.get("match") in ("exact", "spacing"))
                and q.get("document_id") in served and q.get("version")
                and isinstance((q.get("locator") or {}).get("number"), int)
            ))
            # Keep the authorized location for follow-ups, not the unconfirmed value.
            pending_review = (automatic and read.get("review_candidates")) or any(
                check.get("kind") in {"value_review", "column_review"} for check in read.get("checks", ()))
            this = reading.Earlier(text, "" if pending_review else read["summary"], served, cited_docs, cited_pages=pages)
        else:
            this = reading.Earlier(text)
        # Local-only guest questions must never enter a later external prompt.
        pending = None
        if plan and read and read.get("clarification") and plan.prompt:
            pending = PendingClarification(text, plan.prompt, plan.scope, plan.results, provider,
                                           plan.selected if plan.prompt.kind != "document" else ())
            # Do not displace the preceding answer with an unanswered question.
            self.reading = earlier
        else:
            self.reading = () if local_guest else (*earlier, this)
        return pending


def selection_record(packet) -> dict:
    """What the selection stage logs: identifiers, fixed tags and counts, no text of a document or of the question.

    2026-12-08: a source's locator was logged whole, and for a displayed value it carries the `observation` (raw cell
    value, row and column labels, unit, note text) or a `cell` with its labels; slot ids carry question terms
    ("anchor:VW"). The log is kept after a later deny or revoke, so it holds none of these.
    """
    slots = {}
    for slot in packet["slots"]:
        slots[slot["kind"], slot["status"]] = slots.get((slot["kind"], slot["status"]), 0) + 1
    selected = []
    for source in packet["sources"]:
        locator = source["locator"]
        entry = {"marker": source["marker"], "evidence_id": source["evidence_id"], "found_by": source["found_by"],
                 "locator": {key: locator.get(key) for key in ("kind", "number", "printed_label")}}
        cell = source.get("source_cell_id") or (locator.get("observation") or {}).get("source_cell_id")
        if cell:
            entry["source_cell_id"] = cell
        selected.append(entry)
    return {"contract": packet["question_contract"], "answer_status": packet["status"],
            "slots": [{"kind": kind, "status": status, "count": count} for (kind, status), count in slots.items()],
            "missing": sum(slot["status"] != "satisfied" for slot in packet["slots"]),
            "selected": selected, "targeted_queries": packet["targeted_queries"]}


def _coverage_note(progress):
    partial = [state for state in progress.values() if state["state"] != "complete"]
    if not partial:
        return None
    if len(partial) == 1:
        state = partial[0]
        return (f"보고서 {state['page_count']:,}쪽 중 {state['processed_pages']:,}쪽까지만 검색했습니다. "
                "나머지 쪽을 처리하면 결과가 달라질 수 있습니다.")
    return f"보고서 {len(partial)}개의 일부 페이지가 아직 검색에 포함되지 않았습니다. 결과가 달라질 수 있습니다."


def _limit_answer(final, progress):
    if note := _coverage_note(progress):
        if final["status"] == "answered":
            final["status"] = "partial"
        final["limitations"].append({"status": "partial_index", "note": note})


def scoped_search(catalog: Catalog, args, events, scope: AccessScope, labels: dict[str, str],
                  *, document_ids=None, generation_probe=None, exact_tokenizer=None, narrative_publication=False,
                  guest_lookup=False):
    """Return the response and its source dependencies for the HTTP delivery check."""
    if not tokens(args.question):
        raise Failure("retrieval", "empty_question")
    dependencies = {}

    def track(rows):
        rows = tuple(rows)
        scope.require_current(catalog, rows)
        dependencies.update((row.evidence_id, row) for row in rows)

    def refresh(requested=None):
        ids = document_ids
        if requested is not None:
            ids = requested if ids is None else ids & requested
        return [adjudication.visible_evidence(row) for row in scope.candidates(catalog, ids)]

    def read_context(row):
        source = scope.source(catalog, row.evidence_id, include_original=False)
        if source is None or (source["document_id"], source["version"], source["kind"], source["number"],
                              source["printed_label"]) != (row.document_id, row.version, row.locator.kind,
                                                          row.locator.number, row.locator.printed_label):
            raise Failure("authorization", "not_found_or_denied")
        track((row,))
        return row

    with events.stage("authorization") as meta:
        with catalog.evidence_snapshot():
            progress = scope.pdf_progress(catalog, document_ids)
            allowed = refresh()
        visible_documents = {row.document_id for row in allowed}
        labels = {doc: label for doc, label in labels.items() if doc in visible_documents}
        meta.update(authorized_documents=len(visible_documents), authorized_spans=len(allowed))
    kure_model = embedding_search.kure_model()
    lexical_backup = []
    with events.stage("retrieval") as meta:
        ranking_status = {}
        limit = max(args.limit, EXPANDED_DEPTH)
        if kure_model:
            # KURE supplies the ranking only. Keep access, selection, calculations and
            # citation checks identical to the other retrieval profiles.
            depth, ranking_status, previews = kure_search.search(
                catalog, allowed, args.question, limit, kure_model, scope, labels,
                previews=guest_lookup, lexical_backup=lexical_backup)
            if previews:
                track(previews)
                ranking_status["preview_documents"] = [
                    {"document_id": row.document_id, "version": row.version,
                     "label": labels.get(row.document_id, row.document_id)}
                    for row in previews]
            meta.update({key: value for key, value in ranking_status.items() if key != "preview_documents"})
        else:
            depth = lexical(allowed, args.question, limit, labels=labels, status=ranking_status)
        from .feedback_ranking import reorder_hits
        if ranking_status.get("mode") != "kure_partial":
            depth = reorder_hits(depth, args.limit, lexical_backup)
        candidates = depth
        depth = candidates[:max(RANKED_DEPTH, args.limit)]
        ranked = depth[:args.limit]
        track(row for row, _ in ranked)
        meta.update(matches=[{"evidence_id": row.evidence_id, "document_id": row.document_id,
                              "locator": asdict(row.locator), "rank": rank}
                             for rank, (row, _) in enumerate(ranked, 1)])
    with events.stage("validation"):
        check_results([row for row, _ in candidates], allowed)
    with events.stage("selection") as meta:
        from .domain.bound_sources import approved_tables
        tables = approved_tables() if scope.collection == 'synthetic' else ()
        routed = displayed_value.prepare(args.question, allowed, labels, track)
        structured = None
        if routed is not None and [item["note"] for item in routed["limitations"]] == [displayed_value._INSTRUCTIONS]:
            # An original-value request without page, row and column names: a structured reading of the same
            # question, over the same authorized rows, goes first; the display instructions remain otherwise.
            structured = structured_query.prepare(args.question, allowed, labels, track, selected=document_ids)
            if structured is not None:
                routed = None
        if routed is None and structured is None:
            routed = answer.prepare_discovery(args.question, [row for row, _ in depth], labels, track)
        packet = routed if structured is None else structured
        briefing = packet is None and answer.requests_briefing(args.question)
        if packet is None and not briefing:
            # One report chosen in the report selector is the question's source (2026-12-08).
            packet = structured_query.prepare(args.question, allowed, labels, track, selected=document_ids)
        if packet is None:
            packet = answer.prepare(args.question, allowed, [row for row, _ in candidates], labels,
                                    refresh=refresh, read_context=read_context, recheck=track, tables=tables)
            if briefing:
                from .domain import evidence_context

                answer.preserve_briefing_context(packet, allowed, track)
                evidence_context.preserve(packet, args.question, allowed, read_context, max_sources=answer.MAX_SOURCES)
        elif routed is None:
            answer.preserve_context(packet, args.question, allowed, [row for row, _ in depth], labels, track)
        answer.final_notes(packet, args.question, allowed, labels, selected=document_ids,
                           shown=[row for row, _ in ranked])
        if guest_lookup and generation_probe is None and not briefing:
            # Only fill otherwise unanswered lookups. Never overwrite a structured
            # refusal, a conflict or a verified calculation.
            packet = source_lookup.complete(packet, args.question, allowed, labels, track)
        selected = include_sources(candidates, packet, args.limit)
        if selected != ranked:
            track(row for row, _ in selected)
            ranked = selected
            meta["source_ranks"] = [row.evidence_id for row, _ in ranked]
        meta.update(selection_record(packet))
    with events.stage("generation") as meta:
        draft, delivery, table, decision = None, None, None, None
        # Only a generator that declares the contract gets the ID-table delivery; others keep the legacy path.
        contract = generation_probe is not None and getattr(generation_probe, "structured_output", False) is True
        conditions = answer.narrative_conditions(args.question, allowed, labels) if contract else None
        # Revision 7: a contract generator either selects quote IDs or composes connecting text.
        mode = getattr(generation_probe, "narrative_mode", "compose") if contract else None
        call_allowed = (narrative_contract.selection_allowed if mode == "select"
                        else narrative_contract.model_call_allowed)

        def current(references):
            # Every reference must be a tracked dependency that is still authorized and current.
            rows = [dependencies.get(evidence_id) for evidence_id, _, _ in references]
            if any(row is None or (row.version, row.document_id) != (version, document_id)
                   for row, (_, version, document_id) in zip(rows, references)):
                return False
            scope.require_current(catalog, rows)
            return True
        if routed is None and ("operations" in packet or (generation_probe is not None and packet["sources"])):
            scope.require_current(catalog, dependencies.values())
            session = (lambda: exact_tokenizer.session(generation_probe)) if (
                exact_tokenizer is not None and generation_probe is not None) else None
            delivery, accounting = answer.conditional_delivery(args.question, packet, exact_session=session)
            scope.require_current(catalog, dependencies.values())
            if "operations" in packet:
                packet["delivery_plan"] = delivery.coverage
            meta["delivery_coverage"] = delivery.coverage
            meta["token_accounting"] = accounting
            if generation_probe is not None and delivery.markers and contract:
                # Explanatory answer contract: the ID table holds only delivered, currently authorized entries.
                # Revision 7: column readings of the delivered, authorized PDF pages, for quotes only.
                table = answer.narrative_table(args.question, packet, dependencies, delivery.markers,
                                               allowed=current, conditions=conditions,
                                               readings=pdf_reading.Readings(catalog.original, kept=catalog))
                if call_allowed(table, packet["status"]):
                    narrative_delivery = answer.narrative_delivery(args.question, table, delivery, mode=mode)
                    model_input = [replace(dependencies[eid], text="", native=None)
                                   for eid in narrative_delivery.source_evidence]
                    draft = generation_probe.generate(args.question, model_input, narrative_delivery)
            elif generation_probe is not None and delivery.markers:
                source_ids = dict.fromkeys(source["evidence_id"] for source in packet["sources"]
                                           if source["marker"] in delivery.markers)
                model_input = [replace(dependencies[eid], text="", native=None) for eid in source_ids]
                draft = generation_probe.generate(args.question, model_input, delivery)
        scope.require_current(catalog, dependencies.values())
        if table is not None:
            output = draft.output if draft is not None and draft.status == "generated" else None
            if mode == "select" and output is not None:
                output = narrative_contract.assemble(output, table, conditions)
            decision = narrative_contract.decide(output, table, packet_status=packet["status"], recheck=current,
                                                 enabled=narrative_publication is True, question=args.question,
                                                 conditions=conditions)
            if decision.status == "denied":
                raise Failure("authorization", "not_found_or_denied")
            meta["narrative"] = decision.log()
        final, result = (answer.finish(packet, draft, decision) if decision is not None
                         else answer.finish(packet) if draft is None else answer.finish(packet, draft))
        meta.update(model_status=result.status, calls=result.calls, reason=result.reason,
                    probe=generation_probe is not None and delivery is not None,
                    delivered_sources=len(delivery.markers) if delivery else 0)
    with events.stage("answer_validation") as meta:
        _limit_answer(final, progress)
        from .cross_check_evidence import check_answer
        check_answer(args.question, final, dependencies, partial=bool(_coverage_note(progress)),
                     ranked=ranked, reopen=read_context, labels=labels)
        meta.update(narrative_status=final["narrative_status"],
                    errors=list(decision.reasons) if decision is not None else [])
    hits = public_hits(ranked, scope)
    extra = {}
    if progress:
        extra["search_coverage"] = list(progress.values())
    if ranking_status.get("mode") == "kure_e":
        # Only the local results panel gets these links. Keep them out of the
        # primary ranking, generated answer and the reader's tool results.
        lexical_backup = lexical(allowed, args.question, min(5, args.limit), labels=labels, bm25_only=True)
    if lexical_backup:
        shown = {r.evidence_id for r, _ in ranked}
        backup = lexical_backup[:args.limit]
        check_results([r for r, _ in backup], allowed)
        track(r for r, _ in backup)
        others = [hit for hit in public_hits(backup, scope) if hit["evidence_id"] not in shown]
        if others:
            extra["lexical_evidence"] = others
    return {"status": "evidence_only", "evidence": hits, "generation": public_generation(result), "answer": final,
            "retrieval": ranking_status, **extra}, tuple(dependencies.values())


def _attach_dense_meaning(shelf, fusion, *, rated_question=None):
    """Connect the loaded BGE-M3 fusion to a shelf's meaning search (no model call).

    Candidates are only pages already on the authorized shelf, so no document outside
    the caller's scope can be ranked. Vectors come from the existing cache (lookup)
    and the query embedding is memoized by ``Fusion.query``; document vectors are
    never rebuilt here. Any embedding failure degrades to an empty ranking, leaving
    the BM25 paths to answer. Returns a stats dict for the request trace.
    """
    stats = {"calls": 0, "embedding_ms": 0.0, "waited_ms": 0.0}

    def meaning(text, doc):
        ids = {doc} if doc is not None else set(shelf.tag_of)
        rows = [row for did in ids for row in shelf.pages.get(did, {}).values() if row.text.strip()]
        if not rows:
            return []
        stats["calls"] += 1
        try:
            ranked = fusion.dense_ranking(rows, text)
        except Exception:  # noqa: BLE001 - embedding failure leaves the word search
            return []
        timing = fusion.query_timing() if hasattr(fusion, "query_timing") else None
        if timing:
            stats["waited_ms"] += timing[0]
            stats["embedding_ms"] += timing[1]
        if text == rated_question:
            from .feedback_ranking import reorder_hits
            ranked = reorder_hits(ranked, 5)
        return [(row.document_id, row.locator.number) for row, _ in ranked]

    shelf.meaning = meaning
    return stats


def _reader_search(catalog, scope, shelf, initial, question, model_dir):
    """Share the local ranking with an explicitly enabled reader. Send only page addresses initially."""
    def readable(candidates):
        visible = (adjudication.visible_evidence(row) for row in candidates if row.text.strip())
        return [row for row in visible if row.text.strip()
                and shelf.pages.get(row.document_id, {}).get(row.locator.number) == row]

    def semantic_only(text):
        # GuestPlan ranks all accessible text with BM25 separately, including unindexed pages.
        allowed = readable(scope.candidates(catalog, set(shelf.tag_of)))
        if not allowed:
            return []
        hits, _, _ = kure_search.semantic_hits(catalog, allowed, text, EXPANDED_DEPTH, model_dir, scope)
        if not hits:
            return []
        check_results([row for row, _ in hits], allowed)
        return [(row.document_id, row.locator.number) for row, _ in hits]

    def rank(text, candidates, backup=None):
        allowed = readable(candidates)
        if not allowed:
            return []
        ranked, status, _ = kure_search.search(catalog, allowed, text, EXPANDED_DEPTH, model_dir,
                                               scope, shelf.labels, lexical_backup=backup)
        check_results([row for row, _ in ranked], allowed)
        if initial is not None and text == question and (status or {}).get("mode") in ("kure_e", "bm25"):
            from .feedback_ranking import reorder_hits
            return reorder_hits(ranked, 5)
        return ranked

    def meaning(text, doc):
        ids = {doc} if doc is not None else set(shelf.tag_of)
        current = scope.candidates(catalog, ids & set(shelf.tag_of))
        backup = []
        ranked = rank(text, current, backup)
        # find_meaning shows at most ten locations. Keep both top fives
        # available before filling the rest from the combined ranking.
        return list(dict.fromkeys((row.document_id, row.locator.number)
                                  for row, _ in [*ranked[:5], *backup, *ranked[5:]]))

    shelf.meaning = meaning
    shelf.semantic_only = semantic_only
    if initial is None:
        return  # Guest questions wait for the model's search terms and authorized subset.
    backup = []
    ranked = rank(question, initial, backup)
    shelf.suggest(ranked[:5], backup)


def scoped_reading(catalog: Catalog, question: str, events, scope: AccessScope, labels: dict[str, str], model,
                   *, budget=None, document_ids=None, earlier=(), cancel=None, facets=None, finder=None,
                   digest=False, plan=None, ai_analysis_dir=None, text_only=False):
    """Tool-reading answer (reading.py) over the scope's authorized pages; returns the response and its dependencies.

    A model counts as external unless it declares `external = False`; the shelf is the same for both (the scope's
    documents, narrowed to `document_ids`), since every report the user may see can go to the attached model.
    `budget` (reading.Budget) refuses the request without a model call once its total is used up and stops a
    request that passes the per-request cap; the stage record carries what was sent and the reported token counts,
    never text.

    `document_ids` (the report selector) narrows the shelf to those documents within the scope; None means all.

    `facets` maps document ids to their content tag line (content_tags.facet_line) for the report list; the shelf
    keeps only the lines of documents on it. Tags are hints and never take a document off the shelf.

    `finder` ((document_finder.Conditions, document ids) -> document_finder.Found) offers the chatbot's
    find_documents; the shelf gives it only its own document ids. None: the tool is not offered.

    `digest`: the key-point summary of the chosen report (reading.DIGEST_RULE) instead of an answer to a question.

    A model that declares `images = True` may ask for the picture of a PDF page on its shelf. The original is
    fetched through the scope for that request (so a page the scope may no longer read gives no picture).
    """
    if not tokens(question):
        raise Failure("retrieval", "empty_question")
    started = perf_counter()
    external = getattr(model, "external", True) is not False
    seeing = not text_only and getattr(model, "images", False) is True
    if plan is not None:
        consented = frozenset(plan.scope)
        if not consented or (document_ids is not None and consented != frozenset(document_ids)):
            raise Failure("authorization", "not_found_or_denied")
        document_ids = consented

    def remaining():
        if budget is not None and budget.seconds is not None:
            return budget.seconds - (perf_counter() - started)
        return None

    def refusal():
        if cancel and cancel():
            return "cancelled"
        if budget is not None and budget.exhausted():
            return "token_budget_exhausted"
        if (seconds := remaining()) is not None and seconds <= 0:
            return "time_limit"
        return None

    # Reserve before materializing any pages. Recheck both the shared budget and
    # live authorization after waiting, and include loading time in the deadline.
    reserve = getattr(model, "question_slot", None) if plan is not None else None
    reason = refusal()
    slot = reserve(cancel, remaining()) if reserve and not reason else nullcontext(model)
    with slot as driver:
        reason = reason or refusal() or ("model_busy" if driver is None else None)
        if reason:
            result = reading.Reading("failed", reason=reason, model=getattr(model, "name", None))
            with events.stage("reading") as meta:
                meta.update(answer_status=result.status, reason=reason, model=result.model, model_calls=0,
                            external_model=external, documents_sent=0, pages_sent=0, chars_sent=0)
            return {"status": "reading", "reading": result.public()}, ()
        hybrid_capable = bool(
            not text_only and not seeing
            and plan is not None
            and getattr(plan, "essential_only", False)
            and callable(getattr(driver, "supports_hybrid_images", None))
            and driver.supports_hybrid_images()
        )
        shelf, rows, progress = _open_shelf(catalog, scope, document_ids, labels, seeing, external,
                                            facets, finder, events, hybrid_images=hybrid_capable,
                                            ai_analysis_dir=ai_analysis_dir,
                                            image_anchors={t.image_anchor for t in earlier if t.image_anchor})
        with events.stage("reading") as meta:
            if reserve:
                scope.require_current(catalog, rows)
            if budget is not None and budget.chars is not None:
                shelf.max_chars = budget.chars
            folder = embedding_search.kure_model()
            semantic_stats = None
            if folder and not digest and not refusal():
                _reader_search(catalog, scope, shelf, rows if plan is None else None, question, folder)
            elif not digest and not refusal():
                # BGE-M3 dense connected to the guest chatbot: the essential-direct
                # delivery fuses this ranking with BM25 itself (single RRF), and
                # find_meaning becomes available during reading. KURE stays as-is above.
                try:
                    fusion = embedding_search.fusion()
                except Exception:  # noqa: BLE001 - a loading failure leaves the word search
                    fusion = None
                if isinstance(fusion, dense.Fusion):
                    semantic_stats = _attach_dense_meaning(
                        shelf, fusion, rated_question=question if plan is None else None)
                    if plan is None:
                        pairs = shelf.meaning(question, None)
                        ranked_rows = [(shelf.pages[did][num], 1.0 / (1 + idx))
                                       for idx, (did, num) in enumerate(pairs[:5])
                                       if num in shelf.pages.get(did, {})]
                        if ranked_rows:
                            shelf.suggest(ranked_rows, [])
            result = reading.run(question, shelf, driver, token_cap=budget.request if budget is not None else None,
                                 earlier=earlier, budget=budget, cancel=cancel, plan=plan,
                                 seconds=remaining(), digest=digest)
            result.earlier = len(earlier)
            if budget is not None:
                budget.finish_request()
            note = _coverage_note(progress)
            if note and result.status not in ("failed", "clarify"):
                if result.status == "answer":
                    result.status = "partial"
                result.checks.append({"kind": "partial_index", "note": note})
            if not digest:
                from .cross_check_evidence import check_reading
                check_reading(question, result.__dict__, shelf, rows, plan=plan, partial=bool(note))
            meta.update(answer_status=result.status, reason=result.reason, model=result.model, model_calls=result.model_calls,
                        tool_calls=result.tool_calls, pages_read=result.pages_read, returned=result.returned,
                        returns=result.returns, no_search_returns=result.no_search_returns,
                        alone_returns=result.alone_returns,
                        pictures_sent=len(result.looked), sheets_sent=len(result.sheets),
                        notices=result.notices, earlier=result.earlier,
                        checks=[flag["kind"] for flag in result.checks], quote_matches=[q["match"] for q in result.quotes],
                        external_model=external, documents_sent=len({row.document_id for row in shelf.served.values()}),
                        pages_sent=len(shelf.served), chars_sent=result.chars_sent,
                        usage={key: value for key, value in result.usage.items() if isinstance(value, (int, float))},
                        dense_search=(dict(semantic_stats) if semantic_stats else None),
                        budget_used=budget.used if budget is not None else None)
            if plan is not None:
                # Never record prompts, filenames, source IDs or excerpts in the guest trace.
                meta.update(operation=plan.action or result.status, target_count=len(plan.selected),
                            cited_count=len({q["document_id"] for q in result.quotes if q.get("document_id")}),
                            recommended_count=len(result.documents), calculated=result.calculated,
                            retry_reason=result.retry_reason, reading_chars=shelf.read_chars,
                            search_timing=getattr(plan, "search_timing", None))
    with events.stage("answer_validation"):
        dependencies = tuple(shelf.served.values()) + tuple(shelf.depends.values())
        scope.require_current(catalog, dependencies)
    response = {"status": "reading", "reading": result.public()}
    if progress:
        response["search_coverage"] = list(progress.values())
    return response, dependencies


def _apply_preserved_ai_analyses(rows, ai_analysis_dir):
    """Overlay preserved AI visual analyses onto empty/text-free PDF pages in memory (never mutating SQLite)."""
    if ai_analysis_dir is None or not rows:
        return rows
    by_doc = {}
    for row in rows:
        by_doc.setdefault((row.document_id, row.version), []).append(row)
    loaded = {}
    for (doc_id, version), doc_rows in by_doc.items():
        if any(r.locator.kind == "page" and len((r.text or "").strip()) < ai_doc_analysis.MIN_TEXT_CHARS for r in doc_rows):
            record = ai_doc_analysis.load(ai_analysis_dir, doc_id, version)
            if record is not None:
                loaded[(doc_id, version)] = {
                    int(p["page_number"]): p for p in record.get("pages") or []
                    if isinstance(p, dict) and isinstance(p.get("page_number"), int)
                }
    if not loaded:
        return rows
    # Track which analyzed pages exist as stored evidence rows so no preserved page is dropped.
    stored_nums = {key: {r.locator.number for r in doc_rows if r.locator.kind == "page"}
                   for key, doc_rows in by_doc.items() if key in loaded}
    first_page_seen = set()
    updated = []
    for row in rows:
        key = (row.document_id, row.version)
        page_map = loaded.get(key)
        if (page_map and row.locator.kind == "page"
                and len((row.text or "").strip()) < ai_doc_analysis.MIN_TEXT_CHARS):
            parts = []
            entry = page_map.get(row.locator.number)
            if entry is not None:
                parts.append(ai_doc_analysis.page_text_for_qa(entry))
            if key not in first_page_seen:
                first_page_seen.add(key)
                extra_nums = sorted(n for n in page_map if n not in stored_nums[key])
                for num in extra_nums:
                    parts.append(f"[{num}쪽]\n" + ai_doc_analysis.page_text_for_qa(page_map[num]))
            if parts:
                row = replace(row, text="\n\n".join(parts))
        updated.append(row)
    return updated


def _open_shelf(catalog, scope, document_ids, labels, seeing, external, facets, finder, events,
                *, hybrid_images=False, ai_analysis_dir=None, image_anchors=()):
    with events.stage("authorization") as meta:
        # A scan may have no searchable text. Keep its authorized location available
        # for the previous AI summary without inserting that summary into the evidence.
        with catalog.evidence_snapshot():
            progress = scope.pdf_progress(catalog, document_ids)
            include_empty = seeing or hybrid_images or ai_analysis_dir is not None or bool(image_anchors)
            rows = scope.candidates(catalog, document_ids, empty=include_empty)
        raw_pages = {r.evidence_id:r.text for r in rows} if ai_analysis_dir is not None else {}
        if ai_analysis_dir is not None:
            rows = _apply_preserved_ai_analyses(rows, ai_analysis_dir)
        if include_empty and not (seeing or hybrid_images):
            rows = [r for r in rows if (r.text or "").strip()
                    or (r.document_id, r.version, r.evidence_id) in image_anchors]
        visible = {row.document_id for row in rows}
        formats_by_version = {
            row.version: {"page": "pdf", "slide": "pptx", "section": "docx", "sheet": "xlsx"}.get(row.locator.kind, "pdf")
            for row in rows
        }

        def sketch_method(version: str) -> str:
            fmt = formats_by_version.get(version, "pdf")
            if fmt == "pptx":
                return source_media.PPTX_SKETCH_METHOD
            if fmt == "docx":
                return source_media.DOCX_SKETCH_METHOD
            return source_media.SKETCH_METHOD

        def original(row):
            # An added empty page (reading.blank_page) is drawn after the access check of the stored page it names.
            source = scope.source(catalog, (row.native or {}).get(reading.BLANK, row.evidence_id))
            if source is None or (source["document_id"], source["version"]) != (row.document_id, row.version):
                return None
            if (source["format"], row.locator.kind) not in {("pdf", "page"), ("pptx", "slide"), ("docx", "section")}:
                return None
            return source["format"], source["original"]

        def picture(row, side=source_media.PICTURE_SIDE):
            found = original(row)
            if found is None:
                return None
            fmt, data = found
            if fmt == "pdf":
                return source_media.page_picture(data, row.locator.number, side)
            if fmt == "pptx":
                return slide_picture(data, row.locator.number, side)
            return docx_section_picture(data, row.locator.number, side)

        def sketch(row):
            if row.locator.kind == "section" and row.native is not None and not row.native.get("office_image_parts"):
                return None
            found = original(row)
            if found is None:
                return None
            fmt, data = found
            if fmt == "pdf":
                return source_media.page_sketch(data, row.locator.number)
            if fmt == "pptx":
                return slide_sketch(data, row.locator.number, source_media.SKETCH_SIDE)
            return docx_section_sketch(data, row.locator.number, source_media.SKETCH_SIDE)

        def extent(row):
            if row.document_id in progress:
                return progress[row.document_id]["processed_pages"]
            if row.locator.kind == "page":
                return source_media.kept_page_count(catalog, row.version, lambda: (found := original(row)) and found[1])
            if row.locator.kind == "slide":
                return source_media.kept_slide_count(catalog, row.version, lambda: (found := original(row)) and found[1])
            return None

        def columns(offset_rows):
            # Column reading order of an authorized PDF page, for checking quotes only (the original is fetched
            # through the scope, and only when no reading of this version and page is kept).
            return lambda row: pdf_reading.Readings(lambda document_id, version: (found := original(row)) and found[1],
                                                    offset_rows=offset_rows, kept=catalog)(row)

        verdicts = workspace_memory.store("picture_verdicts", source_media.PICTURE_VERDICTS, dict)
        with source_media.MEASURE_LOCK:
            if len(verdicts) >= source_media.MAX_KEPT:
                verdicts.clear()
        shelf = reading.Shelf(rows, {doc: label for doc, label in labels.items() if doc in visible},
                              lambda served: scope.require_current(catalog, served),
                              picture if seeing else None, sketch if seeing else None,
                              extent,
                              source_media.KeptMeasures(catalog, verdicts, sketch_method) if seeing else None,
                              facets=facets, finder=finder, progress=progress,
                              readings=(columns(False), columns(True)),
                              pdf_original=lambda row: (found := original(row)) and found[1],
                              hybrid_picture=(lambda row: picture(row, side=source_media.HYBRID_PICTURE_SIDE))
                              if (hybrid_images and not seeing) else None)
        meta.update(authorized_documents=len(visible), authorized_spans=len(rows), external_model=external)
        shelf.derived_text = {r.evidence_id for r in rows
                              if r.evidence_id in raw_pages and raw_pages[r.evidence_id] != r.text}
    return shelf, rows, progress


def public_hits(ranked, scope):
    hits = []
    for rank,(row,score) in enumerate(ranked,1):
        hit = {key:value for key,value in asdict(row).items() if key!="native"}
        text, notice = evidence_excerpt(row)
        hit.update(rank=rank, score=score, text=text)
        if notice:
            hit["excerpt_notice"] = notice
        if scope.document_ids is not None:
            hit["has_artifacts"] = bool(row.native and (row.native.get("items") or row.native.get("pptx_artifacts")))
            if row.locator.kind == "section" and row.native and row.native.get("heading"):
                hit["locator"]["heading"] = row.native["heading"]
        hits.append(hit)
    return hits


def scoped_research(catalog, request, events, scope, labels):
    """Evaluate explicit conditions using current authorized records."""
    # Narrow the fact/lexical inputs only after resolving current revisions
    # within the full authorized scope.
    with catalog.evidence_snapshot():
        progress = scope.pdf_progress(catalog, request.evidence_documents)
        allowed = scope.candidates(catalog)
    dependencies = {}

    def track(rows):
        current = {row.evidence_id: row for row in rows}
        scope.require_current(catalog, current.values())
        dependencies.update(current)

    with events.stage("deterministic_research") as meta:
        packet = deterministic_query.execute(request, allowed, labels, track)
        if request.evidence_query:
            documents = request.evidence_documents
            sources = [adjudication.visible_evidence(row) for row in allowed
                       if documents is None or row.document_id in documents]
            ranked = lexical(sources, request.evidence_query, 5)
            check_results([row for row, _ in ranked], sources)
            track(row for row, _ in ranked)
        else:
            ranked = []
        final, result = answer.finish(packet)
        _limit_answer(final, progress)
        from .cross_check_evidence import check_answer
        check_answer("", final, dependencies, partial=bool(_coverage_note(progress)))
        meta.update(operations=len(request.operations), answer_status=final["status"], model_calls=result.calls)
    return {"status": "ready", "evidence": public_hits(ranked, scope), "generation": public_generation(result),
            "answer": final}, tuple(dependencies.values())
