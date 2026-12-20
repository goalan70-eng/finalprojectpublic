"""Preserve verified results across repair turns and recheck access before reuse."""
from copy import deepcopy
import re

from . import essential_checks, fact_answers, guest_plan, value_checks
from .reading_quotes import checked_quote

STOPPED = {"token_limit": "한 질문의 AI 사용량 한도에 닿아", "token_budget_exhausted": "AI 사용량 상한에 닿아",
           "cancelled": "요청이 취소되어", "time_limit": "한 질문에 쓸 수 있는 시간이 지나"}

_ESSENTIAL_MISSING_RE = re.compile(
    r"(?:제공된|열람한|읽은|전달된)\s*(?:본문|원문|페이지|쪽|자료)[^\n]{0,28}(?:없|확인(?:되지|할\s*수\s*없)|포함되어\s*있지)"
    r"|(?:확인되지\s*않|확인할\s*수\s*없|찾을\s*수\s*없|포함되어\s*있지\s*않|기재되어\s*있지\s*않|누락되어)",
    re.I,
)


def reported_gap(summary):
    """A model can acknowledge a gap even when its status is 'answer'."""
    return bool(_ESSENTIAL_MISSING_RE.search(summary or ""))


def _stopped(reason: str) -> dict:
    """The line left on an answer taken because the reading stopped before the model could go on (plain words:
    the reason code itself stays in `Reading.reason`)."""
    why = STOPPED.get(reason, "AI 모델 호출이 실패해")
    return {"kind": "stopped", "note": f"{why} 읽기를 일찍 멈췄습니다. 프로그램 점검에서 나온 문제를 AI가 고치지 못한 답입니다."}



def _filter_values(result, flags, output, resolved_slots):
    """Remove only unsupported clauses. Empty results cannot seed later questions."""
    unverified = [f for f in flags if f.get("kind") == "unverified_value"]
    if unverified and result.status in ("answer", "partial"):
        # Values bound to requested years but absent from every cited quote are
        # removed clause by clause; the verified remainder stays as partial.
        pairs = [dict(u) for f in unverified for u in f.get("unverified", ())]
        req_years = sorted(resolved_slots.periods.years) or sorted({u["year"] for u in pairs if u["year"]})
        cleaned = essential_checks.remove_unverified_clauses(result.summary, pairs, req_years)
        if any(f.get("direct_literals") for f in unverified):
            usable = value_checks.has_retained_literal(cleaned, pairs)
        else:
            usable = cleaned.strip() and ("|" not in result.summary or not req_years
                                          or essential_checks.year_value_bindings(cleaned, set(req_years)))
        if not usable:
            result.status, result.written_by = "hold", "program"
            result.reason = "evidence_unverified"
            result.summary = "답변을 보류했습니다. 인용 원문에서 확인되는 핵심 수치가 없습니다."
            result.checks = unverified + list(output["limits"])
            result.quotes = []
            return
        result.summary = cleaned
        result.status = "partial"
        excl_note = "원문에서 확인하지 못한 수치는 제외했습니다."
        if excl_note not in result.summary:
            result.summary = f"{result.summary}\n{excl_note}"
    return unverified


def _complete_periods(result, flags, resolved_slots, period_preserved, shelf, unverified):
    merged_quotes = []
    incomplete = [f for f in flags if f.get("kind") == "period_incomplete"]
    if incomplete and result.status in ("answer", "partial"):
        # Multi-period completeness: the ordinary flag-return path already granted the
        # single supplement turn. Merge back verbatim clauses verified in the first
        # submission (rechecked for authorization/version) when the supplement dropped
        # them; a verified subset otherwise stays partial naming the missing periods.
        requested = sorted({str(y) for f in incomplete for y in f.get("requested", ())})
        if not requested:
            requested = sorted(resolved_slots.periods.years)
        bound_now = essential_checks.answered_years(result.summary, set(requested)) if requested else set()
        preserved = period_preserved
        if preserved is not None and requested:
            rows = tuple(row for q in preserved["quotes"]
                         if (row := shelf.row(q.get("ref", ""))) is not None)
            try:
                if rows:
                    shelf.recheck(rows)
            except Exception:
                preserved = None
        if preserved is not None and requested:
            clauses = essential_checks.year_binding_clauses(preserved["summary"], set(requested))
            added = False
            for year in sorted(set(requested) - bound_now):
                clause = clauses.get(year)
                if clause and clause not in result.summary:
                    result.summary = f"{result.summary}\n{clause}" if result.summary else clause
                    added = True
            if added:
                merged_quotes = [dict(q) for q in preserved["quotes"]]
                bound_now = essential_checks.answered_years(result.summary, set(requested))
        if requested:
            missing_years = sorted(set(requested) - bound_now)
        else:
            missing_years = sorted({str(y) for f in incomplete for y in f.get("missing", ())})
        if missing_years:
            result.status = "partial"
            missing_note = "확인하지 못한 기간: " + ", ".join(f"{y}년" for y in missing_years)
            if missing_note not in result.summary:
                result.summary = f"{result.summary}\n{missing_note}" if result.summary else missing_note
        elif merged_quotes and not unverified:
            result.status = "answer"
    return merged_quotes


class AnswerRecovery:
    """Per-question recovery state, shared by validation and the tool loop."""

    def __init__(self, question, shelf, plan, result, slots):
        self.question = question
        self.shelf = shelf
        self.plan = plan
        self.result = result
        self.slots = slots
        self.preserved_state = None   # server-verified observations/excerpts carried across repair turns
        self.preserved_output = None  # matching server-composed partial output for safe fallback if repair fails
        self.prev_progress = None     # (verified_count, failed_count, error_sig) from prior validation return
        self.prev_payload = None      # last submitted arguments to detect stalled retries
        self.item_repairs = 0         # extra targeted repair turns granted on strictly positive progress (max 1)
        self.preserved_essential = None  # server-verified essential_only partial saved before a 1-shot follow-up search
        self.period_preserved = None     # first verified submission before a period_incomplete supplement, for merging
        self.essential_followup_done = False
        self.last_error_sig = None           # identical validation error signature to halt repeated failed retries

    def preserve(self, output, flags):
        if (self.period_preserved is None and output["status"] in ("answer", "partial")
                and any(f.get("kind") == "period_incomplete" for f in flags)
                and {f.get("kind") for f in flags} <= {"period_incomplete"}):
            # Only a submission whose sole issue is missing periods counts as
            # verified enough to merge back after the supplement turn.
            self.period_preserved = {
                "status": output["status"],
                "summary": output["summary"],
                "quotes": [dict(q) for q in output["quotes"]],
            }
        if (not flags and output.get("verified_state") is not None
                and output["verified_state"].count > 0
                and (self.preserved_state is None or output["verified_state"].count >= self.preserved_state.count)):
            self.preserved_state = output["verified_state"]
            self.preserved_output = {
                "status": output["status"],
                "summary": output["summary"],
                "quotes": list(output["quotes"]),
                "limits": list(output["limits"]),
                "program_summary": True,
            }

    def _fallback(self):
        shelf, question = self.shelf, self.question
        if self.preserved_output is not None and self.preserved_state is not None and self.preserved_state.count > 0:
            eids = list(dict.fromkeys(
                q["evidence_id"] for q in (*self.preserved_state.row_quotes, *self.preserved_state.uncertain_quotes)
                if q.get("evidence_id")
            ))
            rows_to_check = tuple(shelf.read[eid] for eid in eids if eid in shelf.read)
            if len(rows_to_check) != len(eids):
                return None
            if rows_to_check:
                shelf.recheck(rows_to_check)
            rows, _, unc, _ = fact_answers.revalidate_preserved(shelf, question, self.preserved_state)
            if len(rows) != len(self.preserved_state.rows) or len(unc) != len(self.preserved_state.uncertain):
                return None
            return self.preserved_output
        if self.preserved_essential is not None:
            rows_to_check = tuple(
                row for q in self.preserved_essential["quotes"]
                if (row := shelf.row(q.get("ref", ""))) is not None
            )
            if rows_to_check:
                shelf.recheck(rows_to_check)
            return self.preserved_essential
        return None

    def restore(self, stopped=None):
        saved = self._fallback()
        if saved is None:
            return False
        result = self.result
        result.status, result.summary = saved["status"], saved["summary"]
        result.written_by = "program" if saved.get("program_summary", True) else "model"
        result.calculated = False
        result.checks = list(saved["limits"])
        if stopped is not None:
            result.checks.insert(0, _stopped(stopped))
            result.reason = stopped
        result.quotes = self._quotes(saved["quotes"])
        return True

    def _quotes(self, quotes):
        essential = bool(getattr(self.plan, "essential_only", False) and not self.plan.luna_assist)
        return [checked_quote(self.shelf, q, self.result.summary, essential_only=essential) for q in quotes]

    def take(self, output, flags, stopped=None):
        result, plan, shelf = self.result, self.plan, self.shelf
        if (plan is not None or output.get("claim_rejected")) and (problems := guest_plan.hold_checks(flags)):
            # Preserve an earlier verified partial if the subsequent repair attempt failed.
            if self.restore(stopped):
                return
            # This also covers a rejected answer held over a timeout or the final turn.
            result.status, result.written_by = "hold", "program"
            result.reason = "comparison_unverified" if plan and plan.review else "evidence_unverified"
            specific = " ".join(dict.fromkeys(p["note"] for p in problems[:2]))
            if plan and plan.review:
                result.summary = f"비교 결론을 보류했습니다. {specific}" if specific else "비교에 필요한 원문을 모두 확인하지 못해 결론을 보류했습니다."
            else:
                result.summary = f"답변을 보류했습니다. {specific}" if specific else "답변에 필요한 원문을 모두 확인하지 못했습니다. 문서와 질문 범위를 확인해 주세요."
            result.checks = problems
            return
        if output["status"] == "hold" and self.restore(stopped):
            return
        pictures = [flag for flag in shelf.picture_flags(output)
                    if not any(old["kind"] == "picture" and old["ref"] == flag["ref"] for old in flags)]
        result.status, result.summary = output["status"], output["summary"]
        unverified = _filter_values(result, flags, output, self.slots)
        if unverified is None:
            return
        merged_quotes = _complete_periods(result, flags, self.slots, self.period_preserved, shelf, unverified)
        if output.get("program_summary"):
            result.written_by = "program"
        result.checks = flags + pictures + output["limits"]
        result.calculated = bool(output.get("calculated"))
        if stopped is not None and (flags or pictures):
            result.checks.append(_stopped(stopped))
            result.reason = stopped
        quote_dicts = list(output["quotes"])
        for q in merged_quotes:
            if q not in quote_dicts:
                quote_dicts.append(q)
        result.quotes = self._quotes(quote_dicts)

    def repairs(self, output, flags, arguments, *, typed, last):
        result, shelf, plan = self.result, self.shelf, self.plan
        if getattr(plan, "luna_assist", False) and not output.get("facts"):
            # A mechanical citation or arithmetic error may be retried once. Never ask a model
            # to choose a period, issuer, population or comparison for the person reading it.
            if (last or result.returns or output["status"] != "answer"
                    or not output["summary"].strip() or reported_gap(output["summary"])):
                return []
            mechanical = {"mismatch", "figures", "unverified_value", "calculation"}
            return flags if flags and all(f["kind"] in mechanical for f in flags) else []
        cur_progress = output.get("verification_progress")
        made_progress = (
            typed and self.prev_progress is not None and cur_progress is not None
            and arguments != self.prev_payload
            and (cur_progress[0] > self.prev_progress[0]
                 or (cur_progress[0] >= self.prev_progress[0] and cur_progress[1] < self.prev_progress[1]))
        )
        repair_kind = output.get("coverage_repair_kind", "coverage")
        if repair_kind not in ("unit", "period", "source", "quote", "coverage", "revision",
                               "calculation", "mismatch", "figures", "meaning", "empty", "recommendation",
                               "subject", "basis", "direction"):
            repair_kind = "coverage"
        if last:
            ask = []     # the last reply: an answer is taken with its flags rather than lost to the limit
        elif not result.returns:
            ask = flags + shelf.picture_flags(output)
            if not ask and output.get("coverage_repair"):
                # The cited portion is valid. Give the reader its ordinary single
                # repair turn, then publish only the verified partial if still incomplete.
                ask = [dict(kind=repair_kind, ref="", note=output["coverage_repair"])]
            elif (
                not ask
                and plan is not None
                and getattr(plan, "essential_only", False)
                and not plan.luna_assist
                and not self.essential_followup_done
                and result.model_calls == 1
                and output["status"] in ("answer", "partial")
                and (output["status"] == "partial" or reported_gap(output["summary"]))
                and shelf.read_chars < shelf.max_chars
                and (shelf.continuations or len(shelf.read) < sum(len(p) for p in shelf.pages.values()))
            ):
                # Preserve the already-verified turn-1 partial before granting 1 bounded follow-up search.
                self.preserved_essential = {
                    "status": output["status"],
                    "summary": output["summary"],
                    "quotes": list(output["quotes"]),
                    "limits": list(output["limits"]),
                    "program_summary": False,
                }
                self.essential_followup_done = True
                hint_text = plan.unread_hint_text(shelf, limit=6) if hasattr(plan, "unread_hint_text") else ""
                hint_clause = f" 아직 안 읽은 관련 후보 쪽: {hint_text}." if hint_text else ""
                ask = [dict(
                    kind="followup_search",
                    ref="",
                    note=(
                        "확인된 항목은 잘 정리되었습니다. 다만 아직 읽지 않은 쪽이 남아 있으므로 "
                        "누락된 항목이 다른 쪽이나 다른 발행판 보고서에 있는지 한 번만 더 확인해 주세요."
                        + hint_clause
                        + " find·find_meaning·read_pages로 확인한 뒤 최종 submit_answer를 제출하고, "
                        "추가 확인 후에도 없으면 기존에 확인된 부분 답변을 그대로 제출하세요."
                    ),
                )]
        elif len(result.returns) == 1 and set(result.returns[0]) in ({"picture"}, {"chart_visual"}):
            ask = flags  # the unit, period, source and quote checks have not had their one return yet
        elif len(result.returns) == 1 and made_progress and self.item_repairs < 1:
            ask = flags
            if not ask and output.get("coverage_repair"):
                ask = [dict(kind=repair_kind, ref="", note=output["coverage_repair"])]
            if ask:
                self.item_repairs += 1
        else:
            ask = []
        return ask

    def remember_request(self, ask, output, arguments):
        """Stop on identical validation errors without dropping one-off visual checks."""
        if not any(f.get("kind") in ("chart_visual", "followup_search") for f in ask):
            signature = tuple(sorted((f.get("kind", ""), f.get("ref", ""),
                                      (f.get("detail") or f.get("note") or "")[:60]) for f in ask))
            if signature == self.last_error_sig:
                return False
            self.last_error_sig = signature
        self.prev_progress = output.get("verification_progress")
        self.prev_payload = deepcopy(arguments)
        return True
