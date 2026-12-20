"""Question input, consent and access checks for the workspace HTTP routes."""

from dataclasses import dataclass
import re

from . import embedding_search, model_clients
from .chat_context import DEFAULT_EARLIER, history_window, parse_turns
from .contracts import Failure
from .domain import regional_sales
from .presentation import MODES
from .web_contract import choice_limit, valid_choice


QUESTION_FIELDS = frozenset({
    "question", "limit", "presentation", "reuse_context", "reader", "documents",
    "previous_turn", "visual_read", "context_turns", "text_only",
})
GUEST_FIELDS = QUESTION_FIELDS | {"share_with", "result_order", "clarification_reply"}


@dataclass(frozen=True)
class QuestionRequest:
    text: str
    limit: int
    mode: str | None
    reader: bool
    chosen: list[str] | None
    reuse: bool
    context_turns: int | str
    previous: str | None
    remember: bool
    reply: str | None
    order: list[str | None]
    visual: dict | None
    share_with: object
    guest_chat: bool
    text_only: bool

    @classmethod
    def parse(cls, body, capacity):
        """Validate the HTTP body before consulting the catalog or touching prior turns."""
        text, limit = body.get("question"), body.get("limit", 5)
        mode = body.get("presentation")
        if not isinstance(text, str) or not 1 <= len(text) <= 4000 or type(limit) is not int or not 1 <= limit <= 20:
            raise ValueError("Invalid question")
        if "presentation" in body and mode not in MODES:
            raise ValueError("Invalid presentation")
        reuse = body.get("reuse_context", True)
        if type(reuse) is not bool:
            raise ValueError("Invalid context option")
        context_turns = parse_turns(body.get("context_turns", DEFAULT_EARLIER))
        previous = body.get("previous_turn")
        if previous is not None and (not isinstance(previous, str) or not re.fullmatch(r"[0-9a-f]{32}", previous)):
            raise ValueError("Invalid previous turn")
        # The reading path runs only when the request asks for it (the page's "AI 챗봇" tab). Without the
        # field no model is called and nothing is sent out: a page that believes no reader is attached leaves
        # the field out and tells the user so.
        reader = body.get("reader", False)
        if type(reader) is not bool:
            raise ValueError("Invalid reader option")
        reply = body.get("clarification_reply")
        if "clarification_reply" in body and (
                not reader or not reuse or not previous or not isinstance(reply, str)
                or not 1 <= len(reply.strip()) <= 300 or not any(c.isalnum() for c in reply)):
            raise ValueError("Invalid clarification")
        # Report selector: approved-list ids the person chose; absent means every report the server allows.
        chosen = body.get("documents")
        if chosen is not None and not valid_choice(chosen, capacity):
            raise ValueError("Invalid document selection")
        order = body.get("result_order", [])
        if "result_order" in body:
            if not reader or not chosen or not isinstance(order, list) or len(order) > choice_limit(capacity):
                raise ValueError("Invalid result order")
            present = [key for key in order if key is not None]
            if any(key not in chosen for key in present) or len(set(present)) != len(present):
                raise ValueError("Invalid result order")
        text_only = body.get("text_only", False)
        if type(text_only) is not bool or (text_only and ("visual_read" in body or (not reader and "share_with" in body))):
            raise ValueError("Invalid reading mode")
        visual_req = body.get("visual_read")
        if "visual_read" in body:
            if (not isinstance(visual_req, dict) or set(visual_req) != {"preview_id", "confirmed"}
                    or not isinstance(visual_req.get("preview_id"), str)
                    or type(visual_req.get("confirmed")) is not bool
                    or "clarification_reply" in body):
                raise ValueError("Invalid visual read selection")
        if not any(mark.isalnum() for mark in text):
            raise Failure("retrieval", "empty_question")
        if not context_turns:
            # Keep the handle for an explicit clarification only, without restoring prior answers.
            reuse = False
            order = []
        # An explicit null starts a new branch. An omitted field uses the active conversation.
        return cls(text=text, limit=limit, mode=mode, reader=reader, chosen=chosen,
                   reuse=reuse, context_turns=context_turns, previous=previous,
                   remember="previous_turn" in body, reply=reply, order=order, visual=visual_req,
                   text_only=text_only, share_with=body.get("share_with"), guest_chat=reader or "share_with" in body)


class QuestionRoutes:
    def question(self, catalog):
        state = self.question_session
        with state.lock:
            try:
                fields = GUEST_FIELDS if self.app.guest and self.active_reader() else QUESTION_FIELDS
                request = QuestionRequest.parse(self.body(fields), self.app.capacity)
            except (ValueError, Failure):
                state.reset()
                raise
            if not request.reuse or request.remember:
                state.clear_active()
            text, chosen = request.text, request.chosen
            selected = None
            if chosen is not None:
                selected = self.chosen_documents(catalog, chosen)
                if selected is None:
                    return self.denied()
            if request.visual is not None:
                return self._visual_question(catalog, request, selected)
            plan = None
            if self.app.guest and request.guest_chat:
                chat = self.active_reader()
                if not chat:
                    return self.json(409, {"status": "failed", "error": "reader_unavailable"})
                if not request.reader or not chosen or request.share_with != chat.provider:
                    return self.json(403, {"status": "denied", "error": "chat_consent_required"})
                if not self.chat_documents_allowed(catalog, chosen, selected, chat, allow_editions=True):
                    return self.denied()
                docs = {key: self.app.sources[key].document_id for key in chosen}
                try:
                    text, plan = state.plan_guest(
                        text, docs, request.order, provider=chat.provider, previous=request.previous,
                        reply=request.reply, versions=self.version_snapshot(catalog) if request.reply else None)
                except Failure as error:
                    if error.code != "clarification_expired":
                        raise
                    return self.json(409, {"status": "failed", "error": error.code})
                if len(text) > 4000:
                    return self.json(400, {"status": "failed", "error": "clarification_too_long"})
                # A guest may carry only a named turn within the same explicit selection.
                if not request.previous:
                    state.clear_active()
            return self.answer_question(catalog, text, request.limit, request.mode, request.reader, selected,
                                        remember=request.remember, previous=request.previous if request.reuse else None,
                                        plan=plan, context_turns=request.context_turns, text_only=request.text_only)

    def _visual_question(self, catalog, request, selected):
        visual_req, chosen = request.visual, request.chosen
        if not visual_req["confirmed"] or not request.reader or not chosen:
            return self.json(403, {"status": "denied", "error": "visual_consent_required"})
        can_send, reader_model = self.visual_read_ready()
        if not can_send or reader_model is None:
            return self.json(409, {"status": "failed", "error": "visual_read_unavailable"})
        provider = (reader_model.provider.name
                    if isinstance(getattr(reader_model, "provider", None), model_clients.Provider)
                    else getattr(reader_model, "provider", None))
        if self.app.guest and request.share_with != provider:
            return self.json(403, {"status": "denied", "error": "visual_consent_required"})
        if not self.chat_documents_allowed(catalog, chosen, selected, reader_model):
            return self.denied()
        claim_code, preview = self.app.visual_previews.claim(
            visual_req["preview_id"],
            owner_session_id=id(self.session),
            workspace_generation=self.app.workspace_generation,
            principal=self.app.principal,
            grade_epoch=self.grade_epoch,
            provider=provider,
            model=getattr(reader_model, "name", None),
            external=getattr(reader_model, "external", True) is not False,
            question=request.text.strip(),
            source_ids=tuple(sorted(dict.fromkeys(chosen))),
            current_versions=self.app.current_versions(catalog),
        )
        if claim_code in ("denied", "not_found"):
            return self.denied()
        if claim_code == "invalid":
            raise ValueError("Invalid visual preview")
        if claim_code != "ok" or preview is None:
            return self.json(409, {"status": "failed", "error": claim_code})
        try:
            return self.answer_visual_read(catalog, preview, reader_model, chosen, selected, request.mode,
                                           context_turns=request.context_turns)
        finally:
            self.app.visual_previews.finish(preview.preview_id)

    def _question_context(self, catalog, state, selected, versions, previous, external, context_turns):
        """Consume the active branch once, restoring a named turn only within the same selection."""
        if state.selected != selected:
            state.sales = state.comparison = None
        state.selected = selected
        if previous:
            state.restore(previous, selected, versions)
        coverage = self._question_coverage(catalog, selected, versions)
        prior = state.sales
        if selected and (prioritize := getattr(self.app, "prioritize_index", None)):
            prioritize([item["document_id"] for item in coverage])
        state.sales = None
        comparison, state.comparison = state.comparison, None
        history, state.reading = state.reading, ()
        if external:
            history = tuple(turn for turn in history if turn.documents <= selected and set(turn.listed) <= selected)
        # Use the same window for search, slot resolution, evidence dependencies and the model prompt.
        earlier = history_window(history, context_turns)
        return coverage, prior, comparison, history, earlier

    def _question_coverage(self, catalog, selected, versions):
        coverage = []
        for document, (version, current) in versions.items():
            if current and (selected is None or document in selected):
                progress = catalog.pdf_progress(document)
                meaning = self.app.semantic_status(document) if embedding_search.enabled() and self.app.semantic_status else None
                if progress is not None or meaning is not None:
                    lexical = progress if progress is not None else {"state": "complete"}
                    coverage.append({"document_id": document, "version": version, **lexical, "semantic": meaning})
        return coverage

    def _resolve_sales(self, catalog, scope, text, selected, prior):
        clarify = regional_sales.ambiguous_region(text)
        if year := regional_sales.follow_up_year(text, prior_sales=prior is not None):
            versions = self.version_snapshot(catalog)
            if (prior and (selected is None or prior.document_id in selected)
                    and versions.get(prior.document_id) == (prior.version, True)
                    and scope.allows_evidence(catalog, prior.evidence_id, prior.version, prior.document_id)):
                text = f"{prior.region}의 {year}년 판매량은?"
                return text, prior, clarify
            clarify = True
        return text, None, clarify

    def _verified_versions(self, catalog, scope, dependencies):
        """Recheck authorization and latest revisions after formatting, before storing any answer."""
        scope.require_current(catalog, dependencies)
        current = self.version_snapshot(catalog)
        if any(not scope.accepts_version(current, row.document_id, row.version) for row in dependencies):
            return None
        return current
