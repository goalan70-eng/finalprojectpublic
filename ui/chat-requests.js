import { $, status } from "./dom.js";
import { questionParts, scrollToQuestion } from "./chat-thread.js";
import { prepareContext } from "./chat-context.js";
import { readingLibraryPage } from "./viewer.js";
import { focusResearch } from "./search-help.js";

export function setupChatRequests({
  chatTabs, chatView, targetScope, composer, history, research, taskStatus, fetchTurn,
  restoreScope, summarizeScope, setQuestion, syncQuestionButtons, clearResults,
  checkSources, currentSource, syncApprovedSources, stateNotice, sourceUnavailable,
  presentTurn, revealResults, openFirstVisual, includeDependencies, reloadResearch,
  retryQuestion, showSearchProblem,
}) {
  const { captureDraft, restoreDraft, focusQuestion, pendingResend, rememberResend } = composer;
  const { restoreChatTurn, renderChatHistory } = history;

  // The question just asked, shown above its answer. Condition searches have no sentence to show.
  function showAsked(question = "") {
    const asked = $("asked-question");
    asked.hidden = !question;
    asked.replaceChildren();
    if (question) asked.append(...questionParts(question, text => {
      const turn = chatView.displayedChatTurn;
      if (turn && turn.question === text && !chatView.requesting) composer.editTurn(turn);
      else focusQuestion(text);
    }));
  }

  // Only announce stage changes. Keep elapsed time tied to the job across tab switches.
  let elapsedTimer;
  function showPending(message = "", job = chatTabs.current().pending) {
    clearInterval(elapsedTimer);
    const elapsed = $("chat-elapsed");
    elapsed.textContent = "";
    if (message && job) {
      const update = () => {
        const seconds = Math.floor((performance.now() - job.startedAt) / 1000);
        elapsed.textContent = seconds > 0 ? seconds + "초" : "";
      };
      update();
      elapsedTimer = setInterval(update, 1000);
    }
    $("chat-pending-text").textContent = message;
    $("chat-pending").hidden = !message;
    const stopping = Boolean(chatView.requesting && chatTabs.current().pending);
    $("search-button").hidden = stopping;
    $("stop-answer").hidden = !stopping;
    const regenerate = $("reading-body").querySelector(".regenerate");
    if (regenerate) regenerate.disabled = stopping;
  }

  $("stop-answer").addEventListener("click", () => {
    const tab = chatTabs.current();
    const job = tab.pending;
    if (!job || !chatView.requesting) return;
    const previous = tab.viewed;
    const continuing = chatTabs.current().reuse;
    const draftText = $("question").value.trim();
    const returned = !job.reviewing && !draftText && chatView.awaited === job.request.question;
    const interrupted = !job.reviewing && job.draft && draftText && draftText !== job.draft.text;
    cancelSearch(true);
    if (job.request.visualRead || job.request.shareWith) {
      status($("search-status"), "요청을 중단했습니다. 이후 요청은 전송되지 않으며, 이미 전송된 데이터는 회수할 수 없습니다.");
    }
    if (returned && !job.request.visualRead) rememberResend(job.request);
    if (interrupted) {
      tab.savedDrafts.push(job.draft);
      $("restore-draft").hidden = false;
    }
    if (!tab.turns.length && !tab.renamed) {
      tab.title = "";
      chatTabs.refresh();
    }
    if (previous && tab.turns.includes(previous)) {
      chatTabs.current().reuse = continuing && targetScope.matches(previous.scope);
      void restoreChatTurn(previous);
    }
    focusQuestion();
  });

  function cancelSearch(keepViewer = false) {
    const job = chatTabs.current().pending;
    clearInterval(elapsedTimer);
    chatView.searching?.abort();
    chatView.searching = null;
    chatView.requesting = false;
    syncQuestionButtons();
    research.busy(false);
    chatTabs.current().reuse = false;
    clearResults(keepViewer);
    // Called off before its answer came (the search mode was changed): the question returns to the box,
    // unless something else has been typed there since.
    if (chatView.awaited && !$("question").value.trim()) {
      if (job?.controller.signal.aborted) restoreEdit(job);
      setQuestion(chatView.awaited);
    }
    chatView.awaited = "";
    status($("search-status"), "");
    if (!sourceUnavailable()) stateNotice();
  }

  function restoreEdit(job) {
    const tab = chatTabs.current();
    const context = job.draft?.context;
    if (context?.editing && !tab.draftContext && (!context.turn || tab.turns.includes(context.turn))) {
      tab.draftContext = context;
    }
  }

  function startRequest(request) {
    const tab = chatTabs.current();
    prepareContext(request);
    if (request.typedReply && $("question").value.trim() === request.clarification?.reply) setQuestion("");
    if (request.pinResults) restoreScope(request.scope);
    if (!request.structured && !request.filters) {
      request.filters = targetScope.filters();
      request.byFilter = !request.resultSummary && targetScope.filtered() && !targetScope.chosen.size && targetScope.matches(request.scope);
    }
    if (request.retry && pendingResend()?.question === request.question) setQuestion("");
    chatView.searching?.abort();
    const job = { request, controller: new AbortController(), scopeLoss: tab.scopeLoss, startedAt: performance.now() };
    tab.failure = null;
    tab.resend = null;
    tab.viewer = null;
    if (!request.structured) {
      if (!$("question").value) {
        if (!request.fromButton) {
          // The sent edit belongs to this request, not the next draft typed while it runs.
          job.draft = captureDraft(request.question);
          tab.draftContext = null;
        }
        tab.comparing = false;
        if (job.draft && tab.savedDrafts.length) restoreDraft();
      }
      tab.pending = job;
      if (!tab.title) {
        tab.title = request.question;
        chatTabs.refresh();
      }
    }
    return displayRequest(tab, job);
  }

  async function displayRequest(tab, job) {
    const { question, scope, structured, visualMode, visualQuestion, deepMode, automatic, readerMode, finder } = job.request;
    const note = $("search-status");
    const controller = new AbortController();
    const { signal } = controller;
    chatView.searching = controller;
    chatView.requesting = true;
    // Leaving a tab cancels its view, not its request. Replacing the request or closing the tab cancels both.
    signal.addEventListener("abort", () => {
      if (structured || (tab.pending === job && tab === chatTabs.current())) {
        job.controller.abort();
        if (tab.pending === job) tab.pending = null;
      }
    }, { once: true });
    clearResults(readingLibraryPage());
    if (!structured && !job.reviewing) showAsked(question);
    chatView.awaited = structured ? "" : question;
    syncQuestionButtons();
    research.busy(true);
    chatView.readingQuestion = question;
    if (visualQuestion) taskStatus.startVisual(job.controller.signal);
    status(note, "");
    showPending(visualQuestion ? "" : structured ? "조건 검색 중"
      : job.request.extract ? "주요 문장 추출 중"
      : finder || (automatic && !job.request.route?.picked) ? "문서 검색 중"
      : job.request.shareWith ? "답변 준비 중"
      : readerMode ? "원문 읽는 중" : "근거 검색 중", job);
    if (job.reviewing) {
      showPending();
      void restoreChatTurn(tab.viewed);
    }
    if (!structured && !job.reviewing) scrollToQuestion();
    let answered = false;
    let draftTop = null;
    try {
      job.response ??= fetchTurn(tab, job);
      const turn = await job.response;
      if (tab.pending === job && !job.controller.signal.aborted) {
        job.received = "응답 도착 · 원문 확인 대기";
        if (tab !== chatTabs.current()) chatTabs.updateActivity(tab);
      }
      turn.filters = job.request.filters;
      turn.byFilter = job.request.byFilter;
      turn.sharedIds = job.request.sharedIds;
      turn.resultOrder = job.request.resultOrder;
      turn.contextTurns = job.request.contextTurns;
      turn.historySelection = job.request.historySelection;
      if (signal.aborted) return;
      if (visualQuestion) taskStatus.endVisual(job.controller.signal);
      // Validate responses again on return, including responses completed while the tab was hidden.
      // Avoid flashing a second status for short verification requests.
      const checking = setTimeout(() => {
        if (!signal.aborted && !job.reviewing && !visualQuestion && chatView.searching === controller) {
          showPending("원문 확인 중", job);
        }
      }, 400);
      let versions;
      try {
        await syncApprovedSources(signal);
        if (signal.aborted) return;
        versions = await checkSources(signal);
      } finally {
        clearTimeout(checking);
      }
      if (!versions || signal.aborted) return;
      if (scope.some(id => !targetScope.names.has(id)) || turn.references.some(item => !currentSource(versions, item))) {
        chatTabs.current().reuse = false;
        stateNotice("검색 중 원본 판본이나 접근 권한이 변경되었습니다. 다시 질문하세요.");
        return;
      }
      if (!structured && job.scopeLoss && job.scopeLoss === tab.scopeLoss && targetScope.matches(scope)) {
        tab.scopeLoss = null;
        summarizeScope();
      }
      if (job.reviewing) {
        tab.turns.push(turn);
        tab.unread = turn;
        answered = true;
        return;
      }
      const { result } = turn;
      chatTabs.current().reuse = Boolean(turn.canContinue && !turn.contextExpired);
      const field = $("question");
      if (document.activeElement === field && field.value && window.matchMedia("(max-width: 760px)").matches) {
        const { top, bottom } = field.getBoundingClientRect();
        if (top >= 0 && bottom <= innerHeight) draftTop = top;
      }
      stateNotice();
      answered = true;
      const readingEarlier = !structured && $("chat-body").scrollTop + $("chat-body").clientHeight
        < $("chat-body").scrollHeight - 48;
      presentTurn(turn, signal, structured?.applied);
      if (!structured) {
        tab.turns.push(turn);
        tab.viewed = turn;
        if (!$("question").value.trim() && !tab.draftContext?.editing) tab.draftContext = null;
        tab.documentRouteReset = null;
        chatView.displayedChatTurn = turn;
        renderChatHistory();
      }
      if (visualMode && !deepMode) openFirstVisual(result);
      if (structured) includeDependencies(structured.dependencies);
      if (!readingEarlier) revealResults(!structured, true);
    } catch (error) {
      if (tab !== chatTabs.current() && tab.pending === job && !job.controller.signal.aborted) {
        job.received = "검색 실패";
        chatTabs.updateActivity(tab);
      }
      if (!signal.aborted) {
        status(note, "");
        if (structured) {
          showSearchProblem(error, { edit: focusResearch, retry: () => $("research-form").requestSubmit(),
            question, structured: true });
        } else {
          tab.failure = { request: job.request, error, visible: !job.reviewing };
          if (!job.reviewing) {
            // A failed document search has replaced the prior answer on screen.
            if (finder) chatTabs.current().reuse = false;
            showFailedRequest(tab);
          }
        }
        if (!job.reviewing) revealResults(!structured && !$("question").value);
        if (structured && (error.httpStatus === 409 || error.httpStatus === 404)) {
          void reloadResearch();
        } else if (structured && error.httpStatus === 403) {
          research.suspend("세션이나 접근 권한을 확인할 수 없습니다. 화면을 새로고침하세요.");
        } else if (finder && (error.code === "not_found_or_denied" || error.httpStatus === 409)) {
          void syncApprovedSources(undefined, true);
        }
      }
    } finally {
      if (chatView.searching === controller) {
        if (tab.pending === job) tab.pending = null;
        if (job.reviewing) renderChatHistory();
        if (visualQuestion) taskStatus.endVisual(job.controller.signal);
        chatView.requesting = false;
        chatView.awaited = "";
        if (!answered && !structured && !job.reviewing && !$("question").value.trim()) {
          restoreEdit(job);
          setQuestion(question);
          if (tab.failure?.request === job.request) rememberResend(job.request);
        }
        showPending();
        syncQuestionButtons();
        research.busy(false);
        if (sourceUnavailable() && !note.classList.contains("error")) status(note, "");
        if (draftTop !== null && document.activeElement === $("question")) {
          window.scrollBy({ top: $("question").getBoundingClientRect().top - draftTop, behavior: "instant" });
        }
      }
    }
  }

  function showFailedRequest(tab) {
    const { request, error } = tab.failure;
    tab.failure.visible = true;
    chatView.searching ??= new AbortController();
    chatView.displayedChatTurn = null;
    showAsked(request.question);
    renderChatHistory();
    showSearchProblem(error, { question: request.question, edit: () => focusQuestion(request.question),
      retry: () => retryQuestion(request), structured: false });
    $("search-help").setAttribute("data-follow-error", "");
  }

  return { startRequest, displayRequest, cancelSearch, showFailedRequest, showAsked, showPending };
}
