"""Document reading tools, scoped evidence delivery and answer validation."""

from copy import deepcopy
from dataclasses import dataclass
import re
import sys
from time import monotonic
import traceback
from typing import Callable

# Keep the historical import surface for clients that read limits from reading.
from .chat_context import CONTEXT_LIMITS as CONTEXT_LIMITS, DEFAULT_EARLIER as DEFAULT_EARLIER, MAX_EARLIER as MAX_EARLIER
from .contracts import Failure, Locator
from .reading_text import MAX_SUMMARY, MIN_QUOTE, flat, fold, squash
from .reading_numbers import declared, korean_amount, numbers_not_in, period_flags, scale_of, unit_flags
from .reading_quotes import _essential_quote_match, checked_quote as _quote, quote_context, quote_context_fields
from .page_detail import FINE_TILE, LIGHT_LETTERS, fine_detail, page_letters
from .source_observations import NATIVE_KEY
from .storage import Evidence

# Keep the original reading.* names usable by model drivers, source viewers and existing evaluations.
from .reading_arguments import (
    ABSENT, LOOSE_REF, LOOSE_TAG, document_argument, needle as _needle, option_argument,
    parse_answer as _parse, parse_documents as _parse_documents, parse_submission as _parse_submission,
    ref_argument, text_argument, values_argument, year_argument,
)
from .reading_discovery import (
    check_documents as _listed, _clean_entity_candidate, _doc_matches_discovery_constraints,
    _extract_required_discovery_constraints, _is_meaningful_entity_term,
)
from .reading_pages import (
    BLANK, CHART_CHARS, CHART_HEAD, CHART_LINE, MAX_HYBRID_IMAGES, MAX_HYBRID_TOTAL_LOOKED,
    MONTHS, NUMBER_ONLY, ORDINALS, PERIOD_WORDS, SHEET_BANNER, SHEET_CELL_H, SHEET_CELL_W, UNSURE,
    attach_hybrid_images as _attach_hybrid_images, blank_page, chart_values, compact_pages, compose_sheet,
    cut_chart, is_tabular_or_visual_page, is_unverified_chart_citation as _is_unverified_chart_citation,
    loose_numbers, series_words, when,
)
from .reading_prompts import (
    DIGEST_QUESTION, DIGEST_RULE, DOCUMENT_EXCERPT, DOCUMENT_PAGES, DOCUMENTS_MALFORMED, DOCUMENTS_STATUS,
    EXCLUDES, EXCLUDE_VALUES, FIND_DOCUMENTS_TOOL, FINDER_RULE, LOOK_TOOL, MAX_DOCUMENTS, MAX_DOCUMENT_PAGES,
    MAX_FIND_DOCUMENTS, MAX_PAGES_PER_READ, MAX_PICTURES, MAX_QUOTES, MAX_REASON, MAX_SHEETS, MAX_SHEET_PAGES,
    MEANING_CHARS, MEANING_PAGES, MEANING_TOOL, PICTURE_RULE, SHEET_TOOL, STATUSES, SUBMIT_DOCUMENTS_TOOL,
    SYSTEM, TAG_RULE, TOOLS,
)
from .reading_protocol import (
    EARLIER_CHARS, Budget, Earlier, ModelError, ReaderModel, Reading, Reply, ToolCall, _cut, carried, earlier_block, spent,
)
from .reading_submissions import Submissions, _documents_hold, _unread_chart_check
from .reading_shelf import (
    AuthorizedShelf, FINE_SHARE, ImageLimits, LIMIT_REACHED, MAX_FILLED, MAX_LISTED, MAX_PICTURE_CHECKS,
    MAX_READ_CHARS, MAX_REPORT_SKETCHES, MAX_SIBLINGS, MAX_SKETCHES, PAGE_CHARS, _MISSING,
)

MAX_TURNS = 16            # model replies in one request
WRAP_UP_TURNS = 3         # replies left when the program asks the model to stop searching and submit
REQUEST_TOKENS = None     # usage is always tracked, only an explicit cap stops a question
MAX_REPEAT_TURNS = 2      # repeated tool results before one submission-only turn
REQUEST_SECONDS = 600     # no real model latency has been measured; 16 replies of 37 seconds fit


_TAG = re.compile(r"(?<![A-Za-z0-9])D0*(\d{1,4})\s*:\s*p\s*(\d+)(?:[-–~]p?(\d+))?")
_REPORT_REF = re.compile(_TAG.pattern + r"|(?<![A-Za-z0-9_-])D\d{3,4}(?![A-Za-z0-9_-])")


def named_pages(text: str, shelf: "Shelf", *, report_refs=False, literals=()) -> str:
    """Request tags in an answer's summary ("D012:p7", "D012:p7-9") replaced by the report's title and page.

    A tag means nothing outside its request: the person cannot read it, and in a follow-up question the same tag
    can stand for another report once the report selector changes the listing (2026-12-08). A tag that names no
    report of this shelf keeps only its page."""
    def name(found):
        if found[0] in literals:
            return found[0]
        if found[1] is None:
            tag = found[0]
            return f"‘{shelf.title(tag)}’" if tag in shelf.tags else tag
        tag, pages = f"D{int(found[1]):03d}", found[2] + (f"-{found[3]}" if found[3] else "")
        if tag not in shelf.tags:
            return f"보고서 {pages}쪽"
        kind = next(iter(shelf.pages[shelf.tags[tag]].values())).locator.kind
        where = {"slide": f"슬라이드 {pages}", "section": f"{pages}번째 절",
                 "sheet": f"시트 구간 {pages}"}.get(kind, f"{pages}쪽")
        return f"‘{shelf.title(tag)}’ {where}"
    return (_REPORT_REF if report_refs else _TAG).sub(name, text)


class Shelf(AuthorizedShelf):
    """The public reader shelf honors runtime overrides even after construction."""

    @property
    def image_limits(self) -> ImageLimits:
        return ImageLimits(MAX_PICTURES, MAX_SHEETS, MAX_SKETCHES, MAX_REPORT_SKETCHES)


# ---- the request loop ---------------------------------------------------------------------------------------------

def _looked_source(shelf: Shelf, evidence_id: str, ref: str) -> dict:
    """Metadata for a page shown via look_page, so UI links and access clearing work even with no text quote."""
    row = shelf.row(ref)
    if row is None:
        return {"ref": ref}
    tag = shelf.tag_of[row.document_id]
    item = {
        "ref": ref,
        "document_id": row.document_id,
        "version": row.version,
        "label": shelf.title(tag),
        "locator": {"kind": row.locator.kind, "number": row.locator.number,
                    "printed_label": row.locator.printed_label},
    }
    if evidence_id not in shelf.anchors:
        item["evidence_id"] = row.evidence_id
    return item


def _program_hold(result: Reading, shelf: Shelf) -> None:
    """A hold written by the program when the model gave no answer.

    Round 18 (2026-12-07) left one reading that searched to the last reply without submitting; the person got no
    answer at all. The program states only what it knows — that no value was confirmed within the replies, and how
    much was read — and nothing about what the reports hold. No quote, no value; `written_by` tells it apart.
    """
    if result.reason == "no_progress":
        why = "새 근거 없이 같은 결과가 반복되어 추가 요청을 멈췄습니다. 문서나 질문 범위를 좁혀 다시 시도해 주세요."
    elif result.reason == "turn_limit":
        why = f"AI가 정해진 응답 {MAX_TURNS}번 안에 답을 제출하지 않았습니다."
    else:
        why = "AI가 도구로 답을 제출하지 않았습니다."
    result.status, result.written_by = "hold", "program"
    result.summary = (f"{why} 질문의 값을 확인하지 못한 것으로 보고 프로그램이 보류로 적습니다"
                      f"(AI가 읽은 쪽 {len(shelf.read)}개, 그림으로 본 쪽 {len(shelf.looked)}개). "
                      "보고서에 그 값이 없다는 뜻은 아닙니다. 아래 근거와 AI가 본 쪽을 직접 확인하세요.")
    result.checks = [{"kind": "no_answer", "note": why + " 이 답은 AI가 쓴 것이 아니라 프로그램이 적은 보류입니다."}]


FAILURE_GUIDANCE = {
    "token_limit": "한 질문의 AI 사용량 한도를 넘어 읽기를 중단했습니다. 문서 범위를 줄이거나 확인한 원문을 열어 다시 시도해 주세요.",
    "token_budget_exhausted": "AI 누적 사용량 상한에 도달해 읽기를 중단했습니다. 관리자에게 한도를 확인하거나 로컬 검색을 이용해 주세요.",
    "time_limit": "한 질문에 허용된 시간이 지나 읽기를 중단했습니다. 문서 범위를 줄이거나 확인한 원문을 열어 다시 시도해 주세요.",
    "model_timeout": "AI 모델 응답 시간이 초과되었습니다. 문서 범위를 줄이거나 잠시 후 다시 시도해 주세요.",
    "cancelled": "요청이 취소되어 읽기를 중단했습니다.",
    "no_progress": "새 근거 없이 같은 결과가 반복되어 읽기를 중단했습니다. 문서나 질문 범위를 좁혀 다시 시도해 주세요.",
    "model_subscription": "AI 연결 로그인 상태를 확인한 뒤 다시 시도해 주세요.",
    "model_opencode_limit": "OpenCode 무료 사용 한도에 도달했습니다. 잠시 후 다시 시도하거나 설정에서 AI 연결을 Luna로 바꿔 주세요.",
    "model_opencode_unavailable": "OpenCode 무료 모델을 사용할 수 없습니다. OpenCode 설치 상태와 무료 모델 제공 여부를 확인해 주세요.",
    "model_busy": "다른 AI 요청을 처리 중입니다. 잠시 후 다시 시도해 주세요.",
    "model_rate_limited": "AI 모델 서버가 요청을 일시 제한했습니다. 잠시 후 다시 시도해 주세요.",
    "model_invalid_response": "AI 응답 형식을 확인할 수 없어 중단했습니다. 질문을 조금 더 구체적으로 적어 다시 시도해 주세요.",
    "model_connection_failed": "AI 모델 서버에 연결하지 못했습니다. 네트워크나 서버 설정을 확인해 주세요.",
    "model_driver_fault": "AI 연결 처리 중 오류가 발생했습니다. 잠시 후 다시 시도하거나 운영자에게 알려 주세요.",
}


def format_failure_notice(reason: str | None, *, pages_read: int = 0) -> str:
    base = FAILURE_GUIDANCE.get(reason or "", "AI 답변 생성을 완료하지 못했습니다. 문서 범위를 줄이거나 확인한 원문을 직접 열어 보세요.")
    if pages_read > 0 and reason not in ("cancelled",):
        return f"{base} (열람한 쪽: {pages_read}쪽)"
    return base


ALONE = ("프로그램 점검 — 답(submit_answer)을 다른 도구 호출과 한 응답에 함께 보냈습니다. 그 도구들의 결과를 받기 전에 쓴 답이라 "
         "받지 않았습니다. 이번에 돌아온 결과를 확인한 뒤, 다음 응답에서 submit_answer 하나만 보내세요.")
ONE_ONLY = ("프로그램 점검 — 한 응답에 submit_answer를 여러 개 보냈습니다. 어느 것도 받지 않았습니다. 답은 한 응답에 "
            "submit_answer 하나만 보내세요.")
NOT_SEEN = "한 응답에 답은 하나만 받습니다. 이 {this}는 보지 않았습니다. 같은 응답의 앞 {first}에 돌아온 결과를 따르세요."
# One reply held both answer calls: neither is taken, and the message names both (ONE_ONLY names one kind).
BOTH = ("프로그램 점검 — 한 응답에 submit_answer와 submit_documents를 함께 보냈습니다. 어느 것도 받지 않았습니다. "
        "답은 한 응답에 submit_answer나 submit_documents 중 하나만 보내세요.")


def _console(line: str) -> None:
    """A line for the operator's console (stderr) only: it goes to no event, no result and no HTTP reply."""
    print(line, file=sys.stderr, flush=True)


def support_flags(result: Reading, shelf: Shelf, texts: list[str]) -> list[dict]:
    """Lines for an accepted answer whose numbers have nothing to be held against. The answer is not sent back for
    them (a quote that is not found is often a two-column page read out of order): they are for the person.

    `unquoted`: a partial or clarify answer states numbers and gives no quote (no picture was looked at either).
    `no_match`: none of the quotes is in the stored text and at least one was looked for there.
    `weak_quote`: every quote that is in the stored text is shorter than MIN_QUOTE characters.
    Each names the summary numbers that no page handed over as text holds (`texts`), when there are any."""
    if result.status not in ("answer", "partial", "clarify"):
        return []
    missing = numbers_not_in(result.summary, texts)
    if not result.quotes:
        stated = numbers_not_in(result.summary, [])   # every number the summary states, dates and short counts aside
        if result.status == "answer" or shelf.looked or not stated:
            return []   # an answer without a quote has the `quote` check; a picture value cannot be quoted
        return [{"kind": "unquoted", "note": (
            f"인용 없이 숫자를 적은 답입니다({', '.join(stated)}). 근거 문장이 없어 어느 쪽의 값인지 프로그램이 보여 주지 못합니다."
            + (f" 이 가운데 {', '.join(missing)} 은(는) AI가 받은 쪽의 글에도 없습니다." if missing else "")
            + " 보고서에서 직접 확인하세요.")}]
    tail = f" 요약의 숫자 가운데 {', '.join(missing)} 은(는) AI가 받은 쪽의 글에도 없습니다." if missing else ""
    matched = [quote for quote in result.quotes if quote["match"] in ("exact", "spacing")]
    if not matched and any(quote["match"] == "not_found" for quote in result.quotes):
        return [{"kind": "no_match", "note": "AI가 인용한 문장이 저장된 원문에서 하나도 확인되지 않았습니다. 요약의 내용은 "
                                             f"프로그램이 원문과 견주지 못했습니다.{tail} 보고서에서 직접 확인하세요."}]
    if matched and all(len(squash(quote["text"])) < MIN_QUOTE for quote in matched):
        return [{"kind": "weak_quote", "note": f"원문과 맞는 인용이 모두 {MIN_QUOTE}자 미만으로 짧아 답의 근거로 보기 어렵습니다."
                                               f"{tail} 보고서에서 직접 확인하세요."}]
    return []


def _initial_prompt(shelf, plan, earlier, *, digest):
    """Select the tools and instructions for the visible evidence."""
    finding = shelf.finder is not None
    system = (SYSTEM + (PICTURE_RULE if shelf.picture is not None else "") + (TAG_RULE if shelf.facets else "")
              + (DIGEST_RULE if digest else ""))
    if any(state["state"] != "complete" for state in shelf.progress.values()):
        system += ("\n일부만 검색 가능한 문서는 처리된 쪽의 내용만 인용하세요. 전체 요약, 최종값, 순위나 자료의 부재를 "
                   "확정하지 말고 확인한 범위에서만 partial로 답하세요.")
    if shelf.meaning is not None:
        system += ("\n검색 후보는 읽어 볼 위치입니다. 후보만으로 답하거나 인용하지 마세요. "
                   "read_pages로 원문을 확인하고 필요하면 find 또는 find_meaning으로 더 찾으세요. "
                   "비교할 때는 각 대상과 기간에 해당하는 근거를 따로 확인하고 표의 행, 열, 단위도 대조하세요.")
    tools = (TOOLS[:1] + ((MEANING_TOOL,) if shelf.meaning is not None else ()) + ((FIND_DOCUMENTS_TOOL,) if finding else ())
             + TOOLS[1:] + ((SUBMIT_DOCUMENTS_TOOL,) if finding else ())
             + ((LOOK_TOOL, SHEET_TOOL) if shelf.picture is not None else ()))
    answers = ("submit_answer", "submit_documents") if finding else ("submit_answer",)   # the calls that end a reading
    order = ""
    if plan is not None:
        order = plan.listing(shelf, earlier)
        system += ("\n[질문 작업] plan_question 결과는 프로그램이 실행한 첫 작업입니다. 그 범위 안에서만 근거를 확인하세요. "
                   "결과에 [D번호:p쪽]으로 제공된 본문은 이미 read_pages로 열었습니다. 생략 표시가 있는 쪽의 나머지는 read_pages로 요청하세요. "
                   "요약·비교는 문서별로 인용하고 전망이 다르면 양쪽을 보여 주세요. 문장에서 수치의 주체를 확인해 자회사·타사 실적을 "
                   "발행사 실적으로 쓰지 마세요. 정정 범위를 확인하고, 한쪽 근거로 순위나 차이를 단정하지 마세요. "
                   "원문에 맞춰 사용자가 요청한 분량, 문서별 정리, 비교 형식을 우선합니다. "
                   "답변 본문과 추천 이유에는 D001 같은 도구용 번호 대신 문서 제목을 쓰세요. "
                   "단, 원문에 나온 제품 코드 등 실제 식별자는 그대로 보존하세요. "
                   "요약과 비교는 submit_answer로 냅니다. 여러 문서를 정리할 때는 문서마다 별도 항목으로 작성하세요. "
                   "검색 후보 줄만 보고 수치를 인용하지 말고 해당 쪽의 본문을 확인하세요. "
                   "원문 부호와 단위(%와 %p 포함)를 유지하고, 확인할 수 없는 수치나 순위를 만들지 마세요. "
                   "순위는 같은 지표와 시점으로 비교하고, 문서별로 요청한 모든 항목을 적으세요. "
                   "일정과 의사결정은 예정·검토·확정·완료를 구분하세요. 원인을 묻는 경우 원인과 결과가 "
                   "함께 드러나는 문장을 인용하세요. 추측하거나 단순 동시 발생을 원인으로 쓰지 마세요. "
                   "첫 문장에 답을 쓰고 필요한 경우 근거와 한계를 짧게 구분하세요.")
    return system, tools, answers, order


def _answer_tools(tools, plan, *, system, quote_limit, shelf, digest):
    """Configure a private schema for this question without mutating shared tools."""
    from . import answer_claims, essential_checks, fact_inputs

    tools = tuple(t for t in tools if t["name"] not in ("submit_documents", "find_documents"))
    tools = tuple(deepcopy(t) if t["name"] == "submit_answer" else t for t in tools)
    answer_tool = next(t for t in tools if t["name"] == "submit_answer")
    if getattr(plan, "essential_only", False):
        quotes = answer_tool["input_schema"]["properties"]["quotes"]
        quotes["maxItems"] = quote_limit
        if plan.action == "summarize" and plan.ready_to_submit(shelf):
            # Only a fully read shelf has a closed set of page references.
            refs = [f"{shelf.tag_of[row.document_id]}:p{row.locator.number}" for row in shelf.read.values()]
            quotes["items"]["properties"]["ref"]["enum"] = refs
            system += "\n요약 인용의 ref는 다음 중 하나로 쓰세요. " + ", ".join(refs)
        system += (essential_checks.LUNA_READING_RULE if plan.luna_assist
                   else essential_checks.ESSENTIAL_READING_RULE)
    else:
        contract = fact_inputs if plan.require_operands else answer_claims
        contract.configure(answer_tool["input_schema"], quote_limit)
        if plan.require_operands and shelf.picture is None and not digest:
            # An extraction request must not also ask the model to write a conclusion.
            system = fact_inputs.READING_RULE + (TAG_RULE if shelf.facets else "")
        system += contract.RULE
    return system, tools


def _direct_evidence(shelf, plan, question, earlier):
    """Prepare the first message from the pages opened by automatic search."""
    first = plan.execute_essential_direct(shelf, question, earlier=earlier)
    content = (
        f"[보고서 목록]\n{shelf.listing() or '(읽을 수 있는 보고서 없음)'}\n\n"
        f"[안내 표시] {shelf.mark}\n\n"
        f"{shelf.suggestions}{earlier_block(earlier, shelf, question)}"
        f"[질문] {question}\n\n"
        f"{shelf.mark} 자동 검색으로 열람한 상위 관련 페이지 (생략된 본문은 추가 열람 가능)\n{first}\n\n"
        f"{shelf.mark} 위 본문으로 질문의 모든 항목에 답할 수 있으면 추가 도구 호출 없이 바로 submit_answer로 답하세요. "
    )
    if plan.luna_assist:
        content += "추가 근거가 필요할 때만 관련 쪽을 찾아 읽으세요."
        if shelf.quote_rows:
            content += (
                " 표에서 @R로 시작하는 행은 quotes에 해당 쪽의 ref와 text에 행 번호만 쓰세요"
                ' (예: "@R3"). 프로그램이 그 행 원문을 넣습니다. 떨어진 행은 각각 인용하세요.'
                " 표의 대상 기간과 발표 시점, 단위와 부호를 구별하세요."
            )
    else:
        content += (
            "질문에서 요구한 항목·기업·발행판·수치 중 하나라도 위 본문에 보이지 않으면 바로 부분 답변으로 끝내지 말고, "
            "먼저 find·find_meaning 또는 read_pages로 다른 쪽이나 다른 발행판 보고서를 한 번 더 확인한 뒤 submit_answer하세요."
        )
    # Selective hybrid mode: attach up to 2 rendered PNG page images ONLY for tabular/chart/figure/scanned pages
    # so the model visually sees exact column alignment, legends, and graphics alongside verbatim text!
    cand_keys = getattr(plan, "essential_read_keys", ()) or tuple(
        (r.document_id, r.locator.number) for r in shelf.read.values()
    )
    # Prefer the requested table/figure and edition, without attaching unread pages.
    cand_keys = plan.initial_images(cand_keys)
    cand_rows = [shelf.pages[doc][num] for doc, num in cand_keys]
    from . import report_locators
    if plan.visual_page is not None:
        # A user-specified location outranks visual heuristics. Never attach an unopened page.
        cand_rows = [r for r in cand_rows if r.locator.number == plan.visual_page]
    elif plan.luna_assist:
        cand_rows = report_locators.prioritize_charts(
            question, cand_rows, plan.requested_reports or plan.preferred_issues)
    attached_refs, hybrid_blocks = _attach_hybrid_images(shelf, cand_rows, requested_page=plan.visual_page)
    if hybrid_blocks:
        content += (
            f"\n\n{shelf.mark} 시각 확인용 페이지 이미지 첨부({', '.join(attached_refs)}): "
            "차트의 추출 숫자는 높이 순으로 섞일 수 있습니다. 각 막대의 바로 아래 기간이나 범례 색을 따라 "
            "해당 값·부호·단위를 원본 이미지로 확인하세요. quotes에는 본문에 있는 근거만 인용하세요."
        )
        if report_locators.requests_layout(question):
            content += " 판독한 쪽의 표 행이나 도표 제목을 같은 ref로 인용하세요."
        messages = [{"role": "user", "content": [{"type": "text", "text": content}, *hybrid_blocks]}]
    else:
        messages = [{"role": "user", "content": content}]
    return messages, len(content)


def _read_tool(call, arguments, shelf, plan, *, searched, finding):
    """Return the delivered content and whether any search so far supplied evidence."""
    if call.name == "find":
        wanted = text_argument(arguments.get("text"))
        text = shelf.find(wanted, document_argument(arguments.get("document")))
        searched = searched or any(len(_needle(part)) >= 2 for part in wanted.split("|"))
    elif call.name == "find_meaning" and shelf.meaning is not None:
        wanted = text_argument(arguments.get("text"))
        text = shelf.find_meaning(wanted, document_argument(arguments.get("document")))
        searched = searched or len(_needle(wanted)) >= 2
    elif call.name == "read_pages":
        ref_str = ref_argument(arguments.get("ref"))
        where = shelf.span(ref_str)
        text = shelf.read_pages(ref_str, skip_read=plan is not None)
        if plan and plan.luna_assist and (gaps := shelf.display_gaps(where)):
            plan.display_pages = tuple(dict.fromkeys((*plan.display_pages, *gaps)))
            tag, first, last = where
            if not any(first <= n <= last for n in shelf.pages[shelf.tags[tag]]):
                text = f"{shelf.mark} 이 위치에는 읽을 수 있는 본문이 없습니다. 수치를 추측하지 마세요."
        searched = searched or where is not None
        if shelf.hybrid_picture is not None and where is not None and isinstance(text, str):
            tag, first_p, last_p = where
            doc_id = shelf.tags.get(tag)
            read_rows = [
                r for num, r in sorted((shelf.pages.get(doc_id) or {}).items())
                if first_p <= num <= last_p and r.evidence_id in shelf.read
            ]
            attached_refs, hybrid_blocks = _attach_hybrid_images(shelf, read_rows)
            if hybrid_blocks:
                note = (
                    f"\n\n{shelf.mark} 시각 확인용 페이지 이미지 첨부({', '.join(attached_refs)}): "
                    "표·차트·그래프의 값, 범례, 열 정렬, 부호, 단위는 첨부된 원본 페이지 이미지를 기준으로 확인하세요."
                )
                text = [{"type": "text", "text": text + note}, *hybrid_blocks]
    elif call.name == "look_page" and shelf.picture is not None:
        text = shelf.look(ref_argument(arguments.get("ref")))
        searched = searched or shelf.row(ref_argument(arguments.get("ref"))) is not None
    elif call.name == "look_sheet" and shelf.picture is not None:
        raw_ref = text_argument(arguments.get("ref"))
        text = shelf.look_sheet(raw_ref)
        searched = searched or shelf.sheet_refs(raw_ref) is not None
    elif call.name == "find_documents" and finding:
        answered = shelf.finder_answers
        text = shelf.find_documents(arguments)
        # a search only when the finder's candidates were handed over: not when it failed or was refused
        searched = searched or shelf.finder_answers > answered
    else:
        return None
    return text, searched


def _finish_reading(result, shelf, plan, question):
    from . import clarifications

    if result.status == "failed":
        result.failure_notice = format_failure_notice(result.reason, pages_read=result.pages_read)
        if not result.summary and result.reason != "model_rate_limited":
            result.summary = result.failure_notice
    result.looked = list(shelf.looked.values())
    result.looked_sources = [_looked_source(shelf, eid, ref) for eid, ref in shelf.looked.items()]
    if result.written_by == "model" and result.status != "failed":
        pages = list(shelf.served.values()) + [row for ref in shelf.looked.values() if (row := shelf.row(ref)) is not None]
        texts = [part for row in pages for part in shelf.citation_texts(row)]
        if shelf.looked:
            # A picture was sent: name the numbers that no page shown as text (read, or found by find) holds.
            result.unmatched_numbers = numbers_not_in(result.summary, texts)
        result.checks = result.checks + support_flags(result, shelf, texts)
        if plan is not None and plan.luna_assist and result.status in ("answer", "partial") and result.quotes:
            from . import claim_review, table_scope
            issue = table_scope.review(question, result, shelf, plan)
            if not issue and not result.calculated:
                issue = claim_review.review(question, result.summary, result.quotes)
            if issue:
                result.checks.append(issue)
                if issue["kind"] != "column_review":
                    result.status = "partial"
        # Last, so that every check above read the summary as the model wrote it (a title may hold numbers).
        # A real identifier in the question, title or original may look like a temporary shelf tag.
        literals = set()
        if plan is not None:
            for raw in (question, *shelf.labels.values(), *texts):
                literals.update(match[0] for match in _REPORT_REF.finditer(raw or ""))
        result.summary = named_pages(result.summary, shelf, report_refs=plan is not None, literals=literals)
        for item in result.documents:
            item["reason"] = named_pages(item["reason"], shelf, report_refs=plan is not None, literals=literals)
    if plan is not None and plan.essential_only:
        _offer_document_review(result, shelf, plan)
    if plan is not None and plan.skipped and plan.selected:
        result.checks.append({"kind": "unreadable", "note": f"읽을 수 있는 본문이 없는 문서 {plan.skipped}개를 제외했습니다."})
    result.excluded, result.excluded_counts = list(shelf.excluded), dict(shelf.excluded_counts)
    if plan is not None and (plan.require_operands or plan.essential_only):
        clarifications.finish(plan, shelf, result)
    result.sheets, result.notices = list(shelf.sheets), dict(shelf.notices)
    return result


def _offer_document_review(result, shelf, plan):
    """Let the user inspect already served pages without another model turn or a new citation."""
    if (plan.action == "discover" and result.status == "hold" and shelf.finder_answers
            and not result.similar_documents and shelf.served):
        plan.review_pool = tuple(shelf.served.values())
        if result.written_by == "model":
            result.written_by = "program"
            result.summary = "일치하는 문서를 확정하지 못했습니다. 아래 후보에서 직접 확인해 주세요."
    elif plan.action == "summarize" and result.status in ("answer", "partial") and len(plan.selected) > 1:
        cited = {q["document_id"] for q in result.quotes if q["match"] in ("exact", "spacing")}
        missing = [doc for doc in plan.selected if doc not in cited]
        if missing:
            result.status = "partial"
            plan.review_pool = tuple(row for row in shelf.read.values() if row.document_id in missing)
            names = ", ".join(shelf.title(shelf.tag_of[doc]) for doc in missing)
            result.checks.append(dict(kind="coverage", ref="", note="인용을 확인하지 못한 문서 · " + names))


@dataclass(frozen=True)
class _ReaderPrompt:
    """The instructions, available tools and submission limits travel together after planning."""
    system: str
    tools: tuple[dict, ...]
    answers: tuple[str, ...]
    quote_limit: int

    @property
    def finding(self):
        return "submit_documents" in self.answers

    def for_answer(self, plan, shelf, *, quote_limit, digest):
        system, tools = _answer_tools(self.tools, plan, system=self.system, quote_limit=quote_limit,
                                      shelf=shelf, digest=digest)
        return _ReaderPrompt(system, tools, ("submit_answer",), quote_limit)


@dataclass(frozen=True)
class _CallOutcome:
    # A paid reply may still contain a usable answer even when it crosses a limit.
    reply: Reply | None = None
    stop: str | None = None
    retry: bool = False


@dataclass
class _ModelCalls:
    """One question's call limits, accounting and single shared retry."""
    model: ReaderModel
    result: Reading
    budget: Budget | None
    token_cap: int | None
    cancel: Callable[[], bool] | None
    seconds: float | None
    clock: Callable[[], float]
    started: float
    retried: bool = False

    def _late(self):
        return self.seconds is not None and self.clock() - self.started > self.seconds

    def before_call(self):
        if self.cancel is not None and self.cancel():
            return "cancelled"
        if self.budget is not None and self.budget.exhausted():
            return "token_budget_exhausted"
        if self._late():
            return "time_limit"
        return None

    def after_reply(self):
        # Equality is allowed on a successful reply. The next call checks the shared budget again.
        if self.token_cap is not None and spent(self.result.usage) > self.token_cap:
            return "token_limit"
        if self.budget is not None and self.budget.total is not None and self.budget.used > self.budget.total:
            return "token_budget_exhausted"
        if self.cancel is not None and self.cancel():
            return "cancelled"
        if self._late():
            return "time_limit"
        return None

    def _record(self, usage):
        result, budget = self.result, self.budget
        result.model_calls += 1
        for key, value in (usage or {}).items():
            if isinstance(value, (int, float)):
                result.usage[key] = result.usage.get(key, 0) + value
        if budget is not None:
            budget.record_turn(usage)

    def _failure(self, failure, messages, *, plan, left, finish_only):
        if failure.usage is not None:
            self._record(failure.usage)
            if self.token_cap is not None and spent(self.result.usage) >= self.token_cap:
                return _CallOutcome(stop="token_limit")
            if self.budget is not None and self.budget.exhausted():
                return _CallOutcome(stop="token_budget_exhausted")
        if finish_only and failure.code in ("malformed_call", "invalid_response"):
            return _CallOutcome(stop="no_progress")
        if left and not finish_only and not self.retried:
            # Retries return to the loop so that access, cancellation and budget are checked again.
            if (plan is not None and failure.retry_seconds and self.seconds is not None
                    and self.clock() - self.started + failure.retry_seconds <= self.seconds):
                self.result.retry_reason = failure.code
                self.retried = True
                return _CallOutcome(retry=True)
            if failure.code == "malformed_call":
                self.retried = True
                messages += [{"role": "assistant", "content": "(형식이 잘못된 도구 호출)"},
                             {"role": "user", "content": "방금 보낸 도구 호출은 형식이 잘못되어 받지 못했습니다. 도구 이름과 인자를 "
                                                         "정해진 형식대로 다시 보내세요."}]
                return _CallOutcome(retry=True)
        return _CallOutcome(stop=failure.code if failure.code.startswith("model_") else f"model_{failure.code}")

    def request(self, prompt: _ReaderPrompt, messages, *, plan, planning, shelf, left, finish_only) -> _CallOutcome:
        from . import guest_plan

        try:
            if planning:
                reply = self.model.respond(guest_plan.INSTRUCTIONS, (guest_plan.TOOL,), messages)
            else:
                rules = prompt.system + (FINDER_RULE if prompt.finding else "")
                if plan is not None:
                    rules += f"\n인용은 한 답에 최대 {prompt.quote_limit}개입니다."
                offered = prompt.tools
                if finish_only:
                    offered = tuple(t for t in prompt.tools if t["name"] in prompt.answers)
                    rules += ("\n새 근거 없이 같은 결과가 반복되었습니다. 더 검색하지 말고 이미 받은 근거로 답을 제출하세요. "
                              "일부만 확인했으면 partial로, 근거가 없으면 hold로 답하세요.")
                elif plan is not None and plan.ready_to_submit(shelf):
                    offered = tuple(t for t in prompt.tools if t["name"] == "submit_answer")
                    rules += "\n대상 문서의 본문을 모두 받았습니다. 추가 열람 없이 답변을 제출하세요. 근거가 부족하면 보류하세요."
                reply = self.model.respond(rules, offered, messages)
        except ModelError as failure:
            return self._failure(failure, messages, plan=plan, left=left, finish_only=finish_only)
        except Exception as fault:  # noqa: BLE001 - a driver fault (say, a reply of an unexpected shape) fails the reading
            # only; the rest of the response does not depend on the model. The console gets the kind of fault and where
            # it was raised, not its message (which could hold text of the reply).
            where = traceback.extract_tb(fault.__traceback__)[-1]
            _console(f"[읽기 모델] 드라이버 오류: {type(fault).__name__} "
                     f"({where.filename.replace(chr(92), '/').rsplit('/', 1)[-1]}:{where.lineno})")
            return _CallOutcome(stop="model_driver_fault")
        self._record(reply.usage)
        return _CallOutcome(reply=reply, stop=self.after_reply())


class _Conversation:
    """Messages, planning and ordered tool execution for one question."""

    def __init__(self, question, shelf, model, plan, earlier, digest, result):
        from . import essential_checks
        from .reading_recovery import AnswerRecovery
        from .reading_turns import ToolHistory

        self.question = question
        self.shelf = shelf
        self.plan = plan
        self.model = model
        self.earlier = earlier
        self.digest = digest
        self.result = result
        system, tools, answers, order = _initial_prompt(shelf, plan, earlier, digest=digest)
        self.prompt = _ReaderPrompt(system, tools, answers, MAX_QUOTES)
        slots = essential_checks.resolve_conversation_slots(question, earlier)
        self.messages = [self._user_message(order)]
        self.history = ToolHistory(shelf, result, model, plan, repeat_limit=MAX_REPEAT_TURNS)
        self.recovery = AnswerRecovery(question, shelf, plan, result, slots)
        self.submissions = Submissions(question, shelf, plan, result, slots, self.recovery, digest=digest)
        self.searched = False
        self.local_limit = None

    def _user_message(self, order):
        question, shelf, earlier = self.question, self.shelf, self.earlier
        # Classify the request before exposing the catalog. Titles can bias the model toward a single edition.
        planning = order and self.plan.essential_only and not shelf.picture and not self.digest
        catalog = "" if planning else f"[보고서 목록]\n{shelf.listing() or '(읽을 수 있는 보고서 없음)'}\n\n"
        return {"role": "user", "content": f"{order}{catalog}"
                f"[안내 표시] {shelf.mark}\n\n{shelf.suggestions}{earlier_block(earlier, shelf, question)}[질문] {question}"}

    def direct_evidence(self):
        self.messages, self.result.chars_sent = _direct_evidence(
            self.shelf, self.plan, self.question, self.earlier,
        )
        self.prompt = self.prompt.for_answer(
            self.plan, self.shelf, quote_limit=max(MAX_QUOTES, 8), digest=self.digest,
        )
        self.searched = bool(self.shelf.read)

    def plan_evidence(self, reply, local_lookup):
        """Return a tool result, or defer a self-contained answer to the next checked turn."""
        from . import evidence_limits

        shelf, plan, model = self.shelf, self.plan, self.model
        question, earlier, digest = self.question, self.earlier, self.digest
        if local_lookup:
            arguments = dict(action="answer", target="scope", positions=[], query="", count=0)
        elif len(reply.calls) == 1 and reply.calls[0].name == "plan_question":
            arguments = reply.calls[0].input
        else:
            raise ValueError("model_invalid_response")
        compact_evidence = (plan.require_operands and getattr(model, "compact_evidence", False) is True
                            and shelf.picture is None and not digest)
        if compact_evidence:
            shelf.shared_bodies = {}
        first = plan.execute(shelf, arguments, question=question, local_lookup=local_lookup)
        if plan.action == "discover":
            return first

        if ((plan.require_operands or getattr(plan, "essential_only", False)) and earlier
                and set(plan.selected) != set(plan.scope)):
            # Keep stable D numbers without resending answers from unselected reports.
            self.messages = [self._user_message(""), *self.messages[1:]]
        limit = max(MAX_QUOTES, 2 * len(plan.selected)) if plan.needs_each_document else self.prompt.quote_limit
        self.prompt = self.prompt.for_answer(plan, shelf, quote_limit=limit, digest=digest)
        if not (local_lookup or (compact_evidence and not earlier and plan.self_contained(shelf))):
            return first
        if not plan.ready_to_submit(shelf):
            raise ValueError("model_invalid_response")

        result = self.result
        self.searched = True
        self.local_limit = evidence_limits.resolved_limit(shelf, plan)
        # Recheck access, cancellation and budget at the loop boundary
        # before sending any evidence or publishing a local result.
        content = f"[질문] {question}\n\n{shelf.mark} 본문\n{first}"
        if local_lookup:
            result.chars_sent = 0
        else:
            result.tool_calls += 1
            content = f"[안내 표시] {shelf.mark}\n{shelf.mark} 작업 {plan.action}\n{content}"
        self.messages = [{"role": "user", "content": content}]
        if not self.local_limit:
            result.chars_sent += len(content)
        return None

    def execute_tools(self, reply, submits, *, planning, first, last, answer_only):
        """Stop executing as soon as a submission can be committed."""
        from . import evidence_limits
        from .reading_turns import ordered_calls

        shelf, plan, result = self.shelf, self.plan, self.result
        prompt, submissions = self.prompt, self.submissions
        order, send_back = ordered_calls(reply.calls, submits, result, last=last, answer_only=answer_only)
        texts, accepted, repair_facts = {}, None, False
        for index in order:
            call = reply.calls[index]
            result.tool_calls += 1
            arguments = call.input if isinstance(call.input, dict) else {}
            if planning:
                text = f"{shelf.mark} 작업 {plan.action} · 대상 {', '.join(shelf.tags)}\n{first}"
                self.searched = bool(shelf.served or shelf.finder_answers or shelf.read_chars or LIMIT_REACHED in first)
                if plan.require_operands and not self.earlier and not self.digest and plan.ready_to_submit(shelf):
                    self.local_limit = evidence_limits.resolved_limit(shelf, plan)
                    if self.local_limit is not None:
                        text = ""  # This evidence stays local and is not counted as a model input.
            elif delivered := _read_tool(call, arguments, shelf, plan, searched=self.searched, finding=prompt.finding):
                text, self.searched = delivered
            elif call.name in prompt.answers and send_back:
                if len(submits) < len(reply.calls):
                    text = ALONE.replace("submit_answer", call.name)
                elif len({reply.calls[other].name for other in submits}) > 1:
                    text = BOTH
                else:
                    text = ONE_ONLY.replace("submit_answer", call.name)
            elif call.name in prompt.answers and index != submits[0]:
                text = NOT_SEEN.format(this=call.name, first=reply.calls[submits[0]].name)
            elif call.name == "submit_documents" and prompt.finding:
                accepted, text = submissions.documents(arguments, last=last, searched=self.searched)
            elif call.name == "submit_answer":
                accepted, text, repair_facts = submissions.answer(
                    arguments, last=last, searched=self.searched, quote_limit=prompt.quote_limit,
                )
            else:
                text = f"없는 도구입니다 ({', '.join(tool['name'] for tool in prompt.tools)})"
            texts[index] = text
            if accepted is not None:
                break   # the other calls of this reply are not run: nobody would see what they return
        return texts, accepted, repair_facts

    def no_answer(self):
        """Recover only verified material or return an explicit hold."""
        result, shelf, submissions = self.result, self.shelf, self.submissions
        if self.recovery.restore():
            return
        if submissions.dropped is not None:
            _documents_hold(result, shelf, submissions.dropped, similar=submissions.dropped_similar)
        else:
            _program_hold(result, shelf)


def run(question: str, shelf: Shelf, model: ReaderModel, *, token_cap: int | None = None, earlier=(),
        budget: Budget | None = None, cancel: Callable[[], bool] | None = None, seconds: float | None = None,
        clock: Callable[[], float] = monotonic, digest: bool = False, plan=None) -> Reading:
    """Let the model work through the tools until it submits an answer the program accepts.

    `seconds` is the time one question may take; it is looked at before each model call and after each reply, so a
    call that is under way is not cut short (it ends by the driver's own timeout).

    `digest`: the request is the key-point summary of the one report on the shelf (DIGEST_RULE), not a question."""
    earlier = earlier or ()
    result = Reading("failed", model=getattr(model, "name", None))
    result.carried = carried(earlier, shelf)
    from . import guest_plan

    if isinstance(plan, guest_plan.GuestPlan):
        plan.luna_assist = (plan.essential_only and not digest
                            and getattr(model, "luna_assist", False) is True)
    conversation = _Conversation(question, shelf, model, plan, earlier, digest, result)
    history, submissions = conversation.history, conversation.submissions
    nudged = False
    stop = None        # why the reading ends before the reply limit: a failed call, a cap, the time, a cancelled request
    done = False       # an answer was accepted, or the program wrote a hold
    wall_started = clock()
    calls = _ModelCalls(model, result, budget, token_cap, cancel, seconds, clock, wall_started)
    result.chars_sent = len(conversation.messages[0]["content"])

    for turn in range(MAX_TURNS):
        stop = calls.before_call()
        if stop is not None:
            break
        left = MAX_TURNS - turn - 1   # replies the model still has after this one
        finish_only = history.finish_only()
        planning = plan is not None and not plan.action
        if plan is not None or shelf.suggestions or shelf.meaning is not None:
            shelf.recheck(tuple(shelf.depends.values()) + tuple(shelf.served.values()))
        if conversation.local_limit is not None:
            # The normal inter-turn budget, cancellation and access checks still apply.
            conversation.recovery.take(conversation.local_limit, [])
            done = True
            break
        local_lookup = (planning and not earlier and not digest and getattr(model, "local_lookup", False) is True
                        and plan.local_lookup(shelf, question))
        essential_direct = (planning and not local_lookup and not digest
                            and getattr(plan, "essential_only", False)
                            and plan.essential_direct(shelf, question))
        if local_lookup or essential_direct:
            reply, stop = None, calls.after_reply()
        else:
            outcome = calls.request(
                conversation.prompt, conversation.messages, plan=plan, planning=planning,
                shelf=shelf, left=left, finish_only=finish_only,
            )
            if outcome.retry:
                continue
            reply, stop = outcome.reply, outcome.stop
            if reply is None:
                break
        # No further reply can come after this one: an answer in it is judged and taken with its flags, never sent
        # back (2026-12-08: an answer in the reply that crossed a cap was submissions.dropped, its tokens already paid).
        last = stop is not None or not left or finish_only
        first = None
        if planning:
            if stop is not None:
                break
            if essential_direct:
                conversation.direct_evidence()
                continue
            try:
                first = conversation.plan_evidence(reply, local_lookup)
                if first is None:
                    continue
            except guest_plan.Clarify as clarification:
                result.status, result.summary, result.written_by = "clarify", str(clarification), "program"
                done = True
                break
            except ValueError:
                stop = "model_invalid_response"
                break
        prompt = conversation.prompt
        submits = [index for index, call in enumerate(reply.calls) if call.name in prompt.answers]
        if stop is not None and not submits:
            break
        if finish_only and not submits:
            stop = "no_progress"
            break
        if not reply.calls:
            if nudged:
                done = True
                if submissions.held is not None:
                    submissions.take_held()
                else:
                    result.reason = "no_answer_submitted"
                    conversation.no_answer()
                break
            nudged = True
            conversation.messages += [{"role": "assistant", "content": reply.content or "(도구 호출 없음)"},
                         {"role": "user", "content": "답은 submit_answer 도구로 냅니다."
                                                     + (" 자료 목록은 submit_documents로 냅니다." if prompt.finding else "")}]
            continue
        before = history.evidence_counts()
        texts, accepted, repair_facts = conversation.execute_tools(
            reply, submits, planning=planning, first=first, last=last, answer_only=stop is not None or finish_only,
        )
        if accepted is not None:
            accepted(stopped=stop)
            stop, done = None, True
            break
        if stop is not None:
            break       # the answer of this reply could not be read; an answer the checks returned earlier is taken below
        if finish_only:
            stop = "no_progress"
            break
        if not planning:
            history.observe(reply, texts, prompt.answers, submits=submits, before=before)
        conversation.messages += history.messages(
            reply, texts, wrap_up=left if left in (WRAP_UP_TURNS, 1) else None,
            finding=prompt.finding, repair_facts=repair_facts,
        )
    else:
        if submissions.held is None:
            result.reason = "turn_limit"
            conversation.no_answer()
        else:
            # The replies ran out after the checks returned an answer (round 18: a returned answer was lost this way).
            # It is taken as it was, with the flags it was returned for still standing.
            submissions.take_held()
        done = True
    if not done:
        # Stopped early (2026-12-08: an answer the checks had sent back was thrown away here, whatever the reason).
        # Prefer verified preserved partial evidence (rechecked for auth) over empty failures; never leave stop causes unexplained.
        if stop == "no_progress":
            # A rejected draft is not a final submission. Recheck only preserved, verified evidence.
            result.reason = stop
            conversation.no_answer()
        elif submissions.held is not None:
            submissions.take_held(stopped=stop)
        elif stop != "cancelled":
            conversation.recovery.restore(stop)
        result.reason = stop
    result.pages_read = len(shelf.read)
    result.elapsed_s = round(max(0.0, clock() - wall_started), 3)
    return _finish_reading(result, shelf, plan, question)
