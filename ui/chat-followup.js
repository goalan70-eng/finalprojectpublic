import { $, el, status, locationLabel } from "./dom.js";
import {
  READING_STATUS, quoteWarning, groupPassages, passageText, extraLookedSources,
} from "./reading-view.js";
import { formatAnswerAmounts, pictureNote } from "./answer-view.js";
import { sourceReview } from "./source-review.js";

export function setupFollowUp({
  chatTabs, chatView, targetScope, session, consent, composer, routing,
  updateGuestExamples, setQuestion, documentItems, titleOf, readableNote,
}) {
  const { chatScope, chatKey, askGuest } = consent;
  const { focusQuestion, renderTargetDifference } = composer;
  const { runSearch, runLocalGuest } = routing;

  // A follow-up question was read with the earlier questions of this page; the next one can start afresh.
  function resetQuestionContext() {
    chatTabs.current().reuse = false;
    const tab = chatTabs.current();
    tab.draftContext = null;
    tab.documentRouteReset = tab.viewed;
    renderTargetDifference();
  }

  function startFreshButton() {
    const button = el("button", { type: "button", class: "secondary start-fresh", "data-icon": "ak-new-chat" }, "이전 질문 없이 묻기");
    button.addEventListener("click", () => {
      resetQuestionContext();
      button.disabled = true;
      focusQuestion();
    });
    return button;
  }

  function pendingClarification() {
    const turn = chatView.displayedChatTurn;
    if (!session.provider || turn?.contextExpired || !turn?.result?.reading?.clarification || !turn.result.turn_id) return null;
    const tab = chatTabs.current();
    if (turn !== tab.viewed || tab.documentRouteReset === turn || !turn.repeat?.shareWith
        || (tab.draftContext && tab.draftContext.turn !== turn)) return null;
    return turn;
  }

  function sameClarificationScope(turn) {
    return !chatTabs.current().needsScope && turn.repeat.shareWith === session.provider
      && chatKey(turn.sharedIds ?? turn.scope) === chatKey(chatScope())
      && JSON.stringify(turn.filters) === JSON.stringify(targetScope.filters());
  }

  function syncClarification() {
    const field = $("question");
    const panel = $("clarification-options");
    const turn = panel && pendingClarification();
    if (panel) {
      panel.hidden = !turn;
      if (turn) {
        const current = sameClarificationScope(turn);
        for (const button of panel.querySelectorAll(".clarification-choice")) button.disabled = !current;
        panel.querySelector(".clarification-hint").textContent = current
          ? "아래 입력창에 직접 답해도 됩니다." : "문서나 필터가 바뀌었습니다. 이전 범위로 돌아가거나 새 질문을 시작하세요.";
      }
    }
    if (turn) {
      field.dataset.clarifying = "true";
      field.placeholder = "여기에 답을 입력하세요.";
    } else if (field.hasAttribute("data-clarifying")) {
      delete field.dataset.clarifying;
      updateGuestExamples();
    }
  }

  function clarificationOptions(prompt) {
    const buttons = (prompt.choices ?? []).slice(0, 4).map(label => el("button", {
      type: "button", class: "clarification-choice", onclick: () => void replyToClarification(label),
    }, label));
    const fresh = el("button", { type: "button", class: "link clarification-new", onclick: () => {
      resetQuestionContext();
      focusQuestion();
    } }, "새 질문하기");
    return el("div", { id: "clarification-options", role: "group", "aria-label": "질문에 답하기" },
      ...buttons, el("div", { class: "clarification-footer" },
        el("span", { class: "clarification-hint", "aria-live": "polite" }), fresh));
  }

  function replyToClarification(reply, typed = false) {
    const turn = pendingClarification();
    if (!turn || chatView.requesting || $("search-button").disabled) return;
    if (!sameClarificationScope(turn)) {
      syncClarification();
      return status($("search-status"), "질문할 문서나 필터가 바뀌었습니다. 범위를 확인해 주세요.", true);
    }
    if (reply.length > 300 || turn.question.length + reply.length + 7 > 4000) {
      return status($("search-status"), "답은 300자까지, 원래 질문과 합쳐 4,000자까지 입력할 수 있습니다.", true);
    }
    const request = { ...turn.repeat, question: turn.question + "\n" + reply, scope: [...turn.scope],
      sharedIds: [...(turn.sharedIds ?? turn.scope)], context: turn.result.turn_id,
      clarification: { original: turn.question, reply }, fromButton: true, typedReply: typed };
    return askGuest(request, () => {
      if (typed && $("question").value.trim() === reply) setQuestion("");
      return runLocalGuest({ ...request, scope: request.sharedIds, readerMode: false, shareWith: null,
        sharedIds: undefined, clarification: null, context: false }, true);
    });
  }

  // Compatible with local readers and older servers without a structured clarification turn.
  function supplementForm() {
    const input = el("input", { type: "text", id: "supplement", maxlength: "300", autocomplete: "off",
      placeholder: "예: 토요타, 2026년 2분기 실적 발표 기준" });
    const notice = el("p", { class: "note error", role: "alert", hidden: "" });
    const form = el("form", { class: "supplement" },
      el("label", { for: "supplement" }, "AI가 되물은 내용을 보충해 다시 묻기"),
      input,
      el("button", { type: "submit" }, "보충해서 묻기"), notice);
    input.addEventListener("input", () => { notice.hidden = true; });
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      const extra = input.value.trim();
      if (!extra || !chatView.readingQuestion) return input.focus();
      if ($("search-button").disabled) return;
      // The questions API accepts 4,000 characters. Keep the draft and its history context separate.
      const combined = `${chatView.readingQuestion}\n(보충: ${extra})`;
      if (combined.length > 4000) {
        notice.textContent = "원래 질문과 보충 내용을 합쳐 4,000자까지 보낼 수 있습니다. 질문을 줄여 주세요.";
        notice.hidden = false;
        return input.focus();
      }
      void runSearch(combined, { supplement: true });
    });
    return form;
  }

  // Include the basis for a computed answer or a program hold when copying.
  function readingText(reading, question = chatView.readingQuestion) {
    if (reading.status === "candidates") {
      return [question, "관련 자료", reading.summary,
        ...(reading.review_candidates || []).map(page =>
          [page.label || titleOf(page), page.section, locationLabel(page.locator)].filter(Boolean).join(" · ")),
      ].join("\n");
    }
    const lines = [reading.calculated
        ? "[AI 근거 인용 · 프로그램 계산]"
        : reading.written_by === "program" && ["answer", "partial"].includes(reading.status)
        ? "[확인된 원문 발췌]"
        : reading.written_by === "program" && reading.status === "clarify"
        ? "[질문 범위 확인]"
        : reading.written_by === "program"
        ? "[프로그램 작성] 답변을 확정하지 못했습니다. 보고서에 값이 없다는 뜻은 아닙니다."
        : "[AI 작성]",
      `질문: ${question}`, `답의 상태: ${READING_STATUS[reading.status] || reading.status}`,
      `답: ${formatAnswerAmounts(reading.summary || "")}`];
    const review = sourceReview(reading);
    if (review && !review.search) lines.push("[원문 확인 필요] " + review.message);
    for (const item of reading.cross_check || []) {
      lines.push(item.topic + " · " + item.label, item.reason);
      for (const side of item.sides) {
        const origins = side.source_refs.map(i => reading.quotes[i - 1])
          .filter(ref => ref?.citation_url).map(ref => ref.label + " " + locationLabel(ref.locator));
        lines.push([...origins, side.basis, side.published_at, side.display].filter(Boolean).join(" · "));
      }
    }
    const quotes = reading.quotes || [];
    const lookedSources = reading.looked_sources || [];
    const extraLooked = extraLookedSources(quotes, lookedSources);
    const listing = reading.status === "documents" ? documentItems(reading.documents) : [];
    if (listing.length) {
      lines.push("", "추천 자료:");
      listing.forEach((item, index) => lines.push(`${index + 1}. ${item.label} — ${item.reason}`
        + (item.pages.length ? ` (${item.pages.map(page => locationLabel(page.locator)).join(", ")})` : "")));
    }
    if (quotes.length) {
      lines.push("", "출처(원문 인용):");
      groupPassages(quotes).forEach((quote, index) => {
        const where = quote.locator ? locationLabel(quote.locator) : quote.ref;
        const warning = quoteWarning(quote);
        const passage = warning ? quote.text : passageText(quote, quote.text);
        lines.push(`${index + 1}. ${quote.label || titleOf(quote) || quote.ref}, ${where} — “${passage}”`
          + (warning ? ` (${warning})` : ""));
      });
    }
    if (extraLooked.length) {
      lines.push("", "출처(그림으로 확인한 쪽):");
      extraLooked.forEach((source, index) => {
        const where = source.locator ? locationLabel(source.locator) : source.ref;
        const note = source.locator?.kind === "slide" ? "슬라이드 그림 확인"
          : source.locator?.kind === "section" ? "차트·그림 확인" : "쪽 그림 확인";
        lines.push(`${index + 1}. ${source.label || titleOf(source) || source.ref}, ${where} — ${note}`);
      });
    }
    const checks = reading.checks || [];
    if (checks.length) {
      const allRefs = [...quotes, ...lookedSources];
      lines.push("", "프로그램 점검에서 남은 문제:", ...checks.map(flag => `- ${readableNote(flag.note, allRefs)}`));
    }
    if (!review?.picture && pictureNote(reading)) lines.push("", `그림으로 본 쪽: ${pictureNote(reading)}`);
    return lines.join("\n");
  }

  return {
    resetQuestionContext, startFreshButton, pendingClarification, syncClarification,
    clarificationOptions, replyToClarification, supplementForm, readingText,
  };
}
