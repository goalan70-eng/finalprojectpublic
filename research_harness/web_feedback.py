"""Issue session-bound answer receipts and accept only votes on the server's own results."""
from secrets import token_hex
import sqlite3

from .answer_feedback import REASONS, Receipt, affects_ranking
from .feedback_ranking import page_key

MAX_RECEIPTS = 64


def issue_receipt(app, session, result, dependencies, current, signature, external, withdrawals):
    reading = result.get("reading")
    answer = reading or result.get("answer") or {}
    status = answer.get("status")
    if (status not in {"answer", "answered", "partial", "hold", "insufficient"}
            or answer.get("visual_read") or answer.get("clarification") or result.get("status") == "empty"):
        return
    rows = {row.evidence_id: row for row in dependencies}
    docs = {row.document_id for row in dependencies} | set(answer.get("served_documents", ()))
    if any(not current.get(doc, (None, False))[1] for doc in docs):
        return
    links = tuple(sorted((doc, current[doc][0]) for doc in docs))
    targets = {}
    seen = set()
    citations = answer.get("quotes" if reading else "sources") or ()
    warnings = ("checks", "unmatched_numbers", "conflicts", "calculation_refusals")
    # The local search tab can show verified source locations without a synthesized answer.
    # A preference for those locations does not validate the ungenerated narrative.
    locations_only = (not reading and status == "partial"
                      and answer.get("question_contract") == "explanatory_synthesis"
                      and not answer.get("facts") and not answer.get("calculations")
                      and all(lim.get("status") in ("no_contract_slots", "semantic_support_unverified")
                              for lim in answer.get("limitations", ())))
    complete = status in ("answer", "answered") and not answer.get("limitations")
    eligible = ((complete or locations_only) and not any(answer.get(k) for k in warnings)
                and not any(p.get("state") != "complete" for p in result.get("search_coverage", ())))
    if any(f.get("status") not in ("agree", "single_origin", "common_view")
           for f in answer.get("cross_check", ())):
        eligible = False
    choices = []
    for index, item in enumerate(citations, 1):
        row = rows.get(item.get("evidence_id"))
        if (not row or row.document_id != item.get("document_id") or row.version != item.get("version")
                or (reading and item.get("match") not in ("exact", "spacing"))):
            eligible = False
            continue
        key = page_key(row)
        if key in seen:
            continue
        seen.add(key)
        claim_id = token_hex(8)
        targets[claim_id] = key
        choices.append({"claim_id": claim_id, "citation": index})
    token = token_hex(16)
    receipt = Receipt(app.grade_epoch, app.reader_epoch, app.feedback.generation, withdrawals, links,
                      tuple((r.evidence_id, r.version, r.document_id) for r in rows.values()),
                      targets, signature, eligible, external, status)
    session.feedback[token] = receipt
    while len(session.feedback) > MAX_RECEIPTS:
        session.feedback.popitem(last=False)
    result["feedback"] = {"feedback_id": token, "revision": 0, "vote": None,
                          "choices": choices, "can_prioritize": bool(signature and eligible and choices)}


def _current(handler, catalog, receipt):
    app = handler.app
    if (not receipt or receipt.grade_epoch != app.grade_epoch or receipt.reader_epoch != app.reader_epoch
            or receipt.generation != app.feedback.generation):
        return False
    scope = app.external_scope() if receipt.external else app.scope
    current = catalog.visible_versions(scope.identity, scope.collection, scope.document_ids)
    if any(current.get(doc) != (version, True) for doc, version in receipt.dependencies):
        return False
    now = catalog.withdrawals()
    if receipt.withdrawals != now:
        if receipt.withdrawals > now or not receipt.dependencies:
            return False
        registered = catalog.registration_epochs(doc for doc, _ in receipt.dependencies)
        if any(registered.get(doc, now) > receipt.withdrawals for doc, _ in receipt.dependencies):
            return False
    return catalog.evidence_set_allowed(scope.identity, receipt.evidence, scope.document_ids,
                                        collection=scope.collection)


def feedback_route(handler, catalog, path, query):
    if query:
        raise ValueError("Unexpected feedback parameters")
    store = handler.app.feedback
    try:
        if path == ["feedback", "settings"]:
            if handler.command == "POST":
                state = store.configure(handler.body({"enabled"}).get("enabled"))
            elif handler.command == "GET":
                state = store.settings()
            else:
                return handler.denied()
            return handler.json(200, {"status": "ready", **state})
        if handler.command != "POST":
            return handler.denied()
        session = handler.question_session
        if path == ["feedback", "clear"]:
            if handler.body({"confirm"}).get("confirm") is not True:
                raise ValueError("Confirm feedback removal")
            with session.lock:
                store.clear()
                session.feedback.clear()
            return handler.json(200, {"status": "ready", **store.settings()})
        if path != ["feedback"]:
            return handler.denied()
        data = handler.body({"feedback_id", "expected_revision", "vote", "reason", "claim_id"})
        token, vote = data.get("feedback_id"), data.get("vote")
        reason, claim = data.get("reason"), data.get("claim_id")
        expected = data.get("expected_revision")
        if (not isinstance(token, str) or vote not in ("up", "down", "clear")
                or type(expected) is not int or expected < 0
                or (reason is not None and (vote != "down" or not isinstance(reason, str) or reason not in REASONS))
                or (claim is not None and (vote == "clear" or not isinstance(claim, str)))):
            raise ValueError("Invalid vote")
        applied_target = False
        with session.lock, handler.app.lock:
            receipt = session.feedback.get(token)
            revision = None
            if _current(handler, catalog, receipt):
                if claim is not None and claim not in receipt.targets:
                    raise ValueError("Unknown citation")
                target = receipt.targets[claim] if claim is not None else tuple(receipt.targets.values())
                revision = store.record(token, receipt, vote, reason, target, expected)
                applied_target = bool(receipt.query and receipt.eligible and target
                                      and affects_ranking(vote, reason))
            else:
                session.feedback.pop(token, None)
        if revision is None:
            return handler.denied()
        if revision < 0:
            return handler.json(409, {"status": "failed", "error": "feedback_changed"})
        return handler.json(200, {"status": "ready", "revision": revision, "claim_id": claim,
                                  "vote": None if vote == "clear" else vote, "reason": reason,
                                  "source_preference": applied_target, "mode": store.mode})
    except (OSError, sqlite3.Error):
        return handler.json(503, {"status": "failed", "error": "feedback_unavailable"})
