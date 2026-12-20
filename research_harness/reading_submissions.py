"""Validate proposed answers and document lists before committing one per reply."""

from functools import partial

from .reading_arguments import parse_documents, parse_submission
from .reading_discovery import check_documents
from .reading_pages import MAX_HYBRID_IMAGES, attach_hybrid_images, is_unverified_chart_citation
from .reading_prompts import DOCUMENTS_MALFORMED, DOCUMENTS_STATUS, STATUSES
from .reading_protocol import Reading
from .reading_shelf import AuthorizedShelf


def _documents_hold(result: Reading, shelf: AuthorizedShelf, dropped: list[dict], stopped=None,
                    similar: list[dict] = ()) -> None:
    """A hold written by the program when no document of the model's list could be kept, after the one
    request to list again. It separates unconfirmed similar references so they never enter follow-up scope."""
    result.status, result.written_by, result.reason = "hold", "program", "no_documents_confirmed"
    extra = (" 유사 참고 자료는 별도로 분리해 표시했으며 다음 질문 범위에 자동 포함되지 않습니다."
             if similar else " 보고서를 직접 찾아 보세요.")
    result.summary = (f"현재 열람 가능한 자료에서 요청한 보고서를 확인하지 못했습니다(AI가 본 쪽 {len(shelf.served)}개).{extra}")
    result.quotes, result.documents = [], []
    result.similar_documents = list(similar)
    result.checks = dropped + [{"kind": "no_documents", "note": "이 답은 AI가 쓴 것이 아니라 프로그램이 적은 보류입니다."}]


def _unread_chart_check(shelf, output):
    """Ask for a single visual check of cited charts not already delivered."""
    if shelf.hybrid_picture is None or output["status"] not in ("answer", "partial"):
        return [], []
    rows = {}
    for q in output["quotes"]:
        row = shelf.row(q["ref"])
        if row and row.evidence_id not in shelf.looked and is_unverified_chart_citation(row):
            rows[row.evidence_id] = row
    if not rows:
        return [], []
    attached_refs, blocks = attach_hybrid_images(shelf, list(rows.values()), max_new=MAX_HYBRID_IMAGES)
    if not blocks:
        return [], []
    ask = [dict(
        kind="chart_visual",
        ref=", ".join(attached_refs),
        note=(
            f"인용한 차트·표 페이지({', '.join(attached_refs)})의 원본 이미지를 추가로 첨부했습니다(1회 시각 확인). "
            "첨부된 원본 이미지를 직접 보고 각 수치의 연도·분기·범례·계열·대상 대응 관계와 증가·감소 방향 및 부호가 "
            "정확한지 대조한 뒤 최종 submit_answer를 제출하세요. 이미지에서도 판독이 불확실한 항목은 추정하지 말고 "
            "해당 항목만 보류(partial/hold)하세요."
        ),
    )]
    return ask, blocks


class Submissions:
    """Per-question state for retries, deferred acceptance and recovery."""

    def __init__(self, question, shelf, plan, result, slots, recovery, *, digest):
        self.question = question
        self.shelf = shelf
        self.plan = plan
        self.result = result
        self.slots = slots
        self.recovery = recovery
        self.digest = digest
        self.held = None
        self.unread_chart_rechecked = False
        self.dropped = None
        self.dropped_similar = []

    def page_text(self, ref):
        shelf, plan = self.shelf, self.plan
        row = shelf.row(ref)
        if row is None or row.evidence_id not in shelf.served:
            return None
        if plan is not None:
            return shelf.delivered.get(row.evidence_id)
        return "\n".join(shelf.citation_texts(row))

    def take_documents(self, output, kept, flags, stopped=None):
        """Put a checked document list on the result (nothing was sent back for it, so `stopped` adds no line)."""
        from . import answer_evidence

        result, plan, shelf = self.result, self.plan, self.shelf
        result.status, result.summary, result.quotes = DOCUMENTS_STATUS, output["summary"], []
        if plan is not None:
            result.summary = answer_evidence.check_cards(shelf, kept, result.summary)
        if plan is not None and plan.limit and len(kept) < plan.limit:
            result.summary = f"요청한 보고서 {plan.limit}개 중 관련 근거를 확인한 {len(kept)}개를 보여 드립니다."
        elif len(kept) != len(output["documents"]) or not output["summary"].strip():
            # A removed candidate can still be named in the model's summary.
            # Use the confirmed list on both the guest and account paths.
            result.summary = f"근거를 확인한 보고서 {len(kept)}개를 보여 드립니다."
        result.documents, result.checks = kept, flags + output["limits"]

    def take_held(self, stopped=None):
        shelf = self.shelf
        # Access or the document version can change during the final model call.
        shelf.recheck(tuple(shelf.depends.values()) + tuple(shelf.served.values()))
        self.recovery.take(*self.held, stopped=stopped)

    def documents(self, arguments, *, last, searched):
        """Return a deferred commit and the tool result sent back if the list needs repair."""
        result, plan, shelf = self.result, self.plan, self.shelf
        accepted = None
        output = parse_documents(arguments, cut=last)
        if output is None:
            text = DOCUMENTS_MALFORMED
        elif not searched and shelf.tags and not result.no_search_returns and not last:
            # Guard 1, as for submit_answer: a list of documents given without looking at any.
            result.no_search_returns += 1
            text = ("프로그램 점검 — 보고서를 찾거나 읽지 않고 답했습니다. 먼저 find_documents로 자료를 찾아 보고, "
                    "본 쪽을 근거로 다시 submit_documents 하세요.")
        else:
            kept, flags, similar = check_documents(shelf, output, question=self.question)
            if plan is not None and plan.limit:
                kept = kept[:plan.limit]
            if kept:
                if not searched and shelf.tags:
                    flags.append({"kind": "no_search", "note": "보고서를 찾거나 읽지 않고 낸 답입니다."})
                accepted, text = partial(self.take_documents, output, kept, flags), "접수됨"
            elif self.dropped is None and not last:
                # Nothing could be kept: asked for once more (the return of the checks), then a program hold.
                self.dropped = flags
                self.dropped_similar = similar
                result.returned = True
                result.returns.append(["documents"])
                text = ("프로그램 점검 — 낸 자료 가운데 받을 수 있는 것이 없습니다("
                        + ", ".join(flag["ref"] for flag in flags) + "). 요청한 기업·제품·주제가 실제 제목이나 "
                        "열람 본문에서 확인되는 자료만 추천하고, 해당 보고서가 없으면 submit_answer(status='hold')로 "
                        "자료가 없다고 답하세요.")
            else:
                accepted, text = partial(_documents_hold, result, shelf, flags, similar=similar or self.dropped_similar), "접수됨"
        return accepted, text

    def answer(self, arguments, *, last, searched, quote_limit):
        """Check a draft against delivered pages. Keep the latest returned draft until superseded."""
        from .reading_validation import validate_submission

        result, plan, shelf = self.result, self.plan, self.shelf
        recovery = self.recovery
        accepted, repair_facts = None, False
        output, typed = parse_submission(arguments, plan, quote_limit, last=last)
        if output is None:
            fields = ("claims(kind·sources·text 목록, sources는 1부터 시작하는 인용 순번)"
                      if plan is not None and plan.action != "discover" else "summary")
            text = (f"형식 오류: status({'|'.join(STATUSES)}), quotes(ref·text 목록, 최대 {quote_limit}개), "
                    f"{fields}을 채워 다시 submit_answer 하세요.")
        elif not searched and shelf.tags and not result.no_search_returns and not last:
            # Guard 1: the model said what the reports hold (or that they hold nothing) without looking.
            result.no_search_returns += 1
            text = ("프로그램 점검 — 보고서를 찾거나 읽지 않고 답했습니다. 자료에 없다고 답할 때도 먼저 find로 찾아 보고, "
                    "찾은 쪽을 read_pages로 읽은 뒤 다시 submit_answer 하세요.")
        else:
            flags = validate_submission(
                self.question, output, shelf, plan, page_text=self.page_text, slots=self.slots,
                final=last or bool(result.returns), preserved=recovery.preserved_state, digest=self.digest,
            )
            recovery.preserve(output, flags)
            ask = recovery.repairs(output, flags, arguments, typed=typed, last=last)
            chart_recheck_blocks = []
            if (not ask and not last and not self.unread_chart_rechecked
                    and getattr(plan, "essential_only", False) and not plan.luna_assist):
                ask, chart_recheck_blocks = _unread_chart_check(shelf, output)
                self.unread_chart_rechecked = bool(chart_recheck_blocks)
            if ask and recovery.remember_request(ask, output, arguments):
                text = self._request_repair(ask, output, chart_recheck_blocks)
                repair_facts = typed and bool(output.get("facts"))
            else:
                if not searched and shelf.tags:
                    flags = flags + [{"kind": "no_search", "note": "보고서를 찾거나 읽지 않고 낸 답입니다."}]
                accepted, text = partial(recovery.take, output, flags), "접수됨"
        return accepted, text, repair_facts

    def _request_repair(self, ask, output, chart_recheck_blocks):
        result, plan = self.result, self.plan
        kinds = {"unit": "단위", "period": "시점", "source": "출처", "quote": "인용",
                 "coverage": "대상", "revision": "정정", "calculation": "계산", "mismatch": "원문",
                 "figures": "수치", "meaning": "의미", "empty": "본문", "recommendation": "자료 목록",
                 "subject": "기업·지역·대상", "basis": "연결·별도 기준", "direction": "증감 방향",
                 "period_incomplete": "누락 기간", "unverified_value": "미확인 수치",
                 "followup_search": "추가 탐색", "chart_visual": "미판독 차트 시각 확인"}
        submit = "submit_documents" if plan is not None and plan.action == "discover" else "submit_answer"
        head = (f"프로그램 점검 — 아래를 반영해 한 번 더 {submit} 하세요(이번 한 번만)." if not result.returns
                else f"프로그램 점검({'·'.join(dict.fromkeys(kinds[flag['kind']] for flag in ask))})"
                     f" — 아래를 반영해 다시 {submit} 하세요.")
        result.returned = True
        result.returns.append([flag["kind"] for flag in ask])
        self.held = (output, [] if len(ask) == 1 and ask[0]["kind"] == "followup_search" else ask)
        prompt_text = "\n".join([head] + [f"- {flag['note']}" for flag in ask])
        text = ([{"type": "text", "text": prompt_text}, *chart_recheck_blocks]
                if chart_recheck_blocks else prompt_text)
        return text
