import { $ } from "./dom.js";
import { previousContext, renderHistory } from "./chat-context.js";
import { setupPanelPopover } from "./panel-popover.js";
import { viewerBookmark, viewerSource, resumeViewer } from "./viewer.js";

export function setupChatHistory({
  chatTabs, chatEngine, chatView, taskStatus, targetScope, session,
  setMode, setQuestion, questionSelection, checkSources, currentSource, withdraw,
  cancelSearch, displayRequest, showFailedRequest, showAsked, clearResults,
  presentTurn, revealResults, renderTargetDifference, renderThread,
}) {
  let awaitingSources = false;
  const hasDraftText = () => Boolean($("question").value.trim());
  let drafting = false;
  for (const type of ["input", "filled"]) {
    $("question").addEventListener(type, () => {
      if (drafting !== hasDraftText()) renderChatHistory();
    });
  }
  // Keep only positions and disclosure flags. Content is always rendered from rechecked turns.
  const positions = new WeakMap();
  function rememberTranscript(tab) {
    const body = $("chat-body");
    if (!body.clientHeight || !tab.viewed || tab.viewed !== chatView.displayedChatTurn || tab.pending) return;
    const expanded = button => button?.getAttribute("aria-expanded") === "true";
    positions.set(tab, {
      top: body.scrollTop, atEnd: body.scrollTop > 0 && body.scrollHeight - body.clientHeight - body.scrollTop < 2,
      method: $("answer-method").open, results: expanded($("answer-summary-counts")), more: expanded($("other-hits")),
      sources: [...body.querySelectorAll(".thread-sources")].map(panel => panel.open && ({
        method: panel.querySelector(".search-method")?.open, more: expanded(panel.querySelector(".other-hits")),
      })),
      questions: [...body.querySelectorAll(".question-expand")].map(expanded),
    });
  }

  function resumeTranscript(tab, signal) {
    const saved = positions.get(tab);
    if (!saved) return false;
    positions.delete(tab);
    const body = $("chat-body");
    const scroll = () => {
      if (signal.aborted || tab !== chatTabs.current()) return;
      body.scrollTop = saved.atEnd ? body.scrollHeight : saved.top;
    };
    const expand = button => {
      if (!button || button.hidden || button.getAttribute("aria-expanded") === "true") return;
      button.dataset.restoring = "";
      button.click();
      delete button.dataset.restoring;
    };
    if (saved.results) expand($("answer-summary-counts"));
    if (saved.more) expand($("other-hits"));
    $("answer-method").open = saved.method;
    body.querySelectorAll(".question-expand").forEach((button, index) => {
      if (saved.questions[index]) expand(button);
    });
    body.querySelectorAll(".thread-sources").forEach((panel, index) => {
      const state = saved.sources[index];
      if (!state) return;
      // Archived sources create their cards lazily on the first toggle.
      panel.dataset.restoring = "";
      panel.addEventListener("toggle", () => {
        delete panel.dataset.restoring;
        if (signal.aborted || !panel.open || !panel.isConnected) return;
        if (state.more) expand(panel.querySelector(".other-hits"));
        const method = panel.querySelector(".search-method");
        if (method) method.open = Boolean(state.method);
        scroll();
      }, { once: true });
      panel.open = true;
    });
    scroll();
    return true;
  }
  setupPanelPopover($("history-toggle"), $("history-panel"));

  // A source check can finish after a manual opening or close, while viewerSource() is still null.
  function cancelBookmarkRestore() {
    chatTabs.current().restoringViewer = null;
  }
  document.addEventListener("akasha:viewer-opening", event => {
    if (!event.detail?.restoring) cancelBookmarkRestore();
  });
  $("viewer-close").addEventListener("click", cancelBookmarkRestore);

  function activateChat(tab, previous) {
    if (!awaitingSources) rememberTranscript(previous);
    awaitingSources = Boolean(tab.turns.length);
    previous.draft = $("question").value;
    previous.selection = questionSelection();
    // cancelSearch clears the selected tab while the previous request is detached.
    const resume = tab.reuse;
    previous.filters = targetScope.filters();
    if (previous.pending) taskStatus.endVisual(previous.pending.controller.signal);
    // A fast second switch can arrive while the first tab's source check is still pending.
    if (!previous.restoringViewer || viewerSource()) previous.viewer = viewerBookmark();
    if ($("search-form").hidden) setMode("natural");
    else cancelSearch();
    chatEngine?.activateConversation?.(tab.id);
    targetScope.restore(tab.scope, tab.filters, tab.needsScope, tab.scopeLoss);
    tab.reuse = resume;
    setQuestion(tab.draft, tab.selection);
    $("restore-draft").hidden = !tab.savedDrafts.length;
    $("chat-body").scrollTop = 0;
    if ($("history-panel").matches(":popover-open")) $("history-panel").hidePopover();
    if (tab.pending) void displayRequest(tab, tab.pending);
    else if (tab.failure?.visible) showFailedRequest(tab);
    else if (tab.viewed || tab.viewer || tab.turns.length) void restoreChatTurn(tab.viewed, false, { returning: true });
    else renderChatHistory();
    if (tab.viewer && ((tab.pending && !tab.pending.reviewing) || tab.failure?.visible)) {
      void restoreBookmark(tab, chatView.searching);
    }
  }

  function renderChatHistory() {
    const tab = chatTabs.current();
    renderTargetDifference();
    if (awaitingSources) {
      $("chat-history").hidden = true;
      $("chat-history-list").replaceChildren();
      renderThread([], null, targetScope.names);
      return;
    }
    const { parent, priorContext } = previousContext(tab, {
      matchesScope: targetScope.matches, canResume: Boolean(chatEngine?.activateConversation || chatView.serverContextTab === tab),
    });
    drafting = hasDraftText();
    renderThread(tab.turns, chatView.displayedChatTurn, targetScope.names, priorContext ? parent : null,
      turn => (turn.result?.turn_id || chatEngine?.restoreTurn)
        && (!session.guest || !drafting || targetScope.matches(turn.scope)));
    renderHistory(tab, {
      displayedChatTurn: chatView.displayedChatTurn, scopeNames: targetScope.names,
      matchesScope: targetScope.matches, restoreChatTurn,
      showFailure() {
        cancelSearch(true);
        showFailedRequest(tab);
        revealResults(true);
      },
    });
  }

  function sourcesChecked() {
    if (!awaitingSources) return;
    awaitingSources = false;
    renderChatHistory();
    if (!$("asked-question").hidden && !chatView.displayedChatTurn) $("chat-body").scrollTop = $("chat-body").scrollHeight;
  }

  async function restoreChatTurn(turn, moveFocus = false, { returning = false, follow = false } = {}) {
    const tab = chatTabs.current();
    if (turn && !tab.turns.includes(turn)) return;
    if (moveFocus && turn === chatView.displayedChatTurn && !chatView.requesting && targetScope.matches(turn.scope) && !turn.finder
        && JSON.stringify(turn.filters) === JSON.stringify(targetScope.filters())) {
      revealResults(true);
      return;
    }
    const bookmark = moveFocus ? null : tab.viewer;
    if (moveFocus) {
      // Browsing preserves an empty edit. Explicit continuation with an empty
      // box adopts the chosen turn's scope and parent together.
      const hasDraft = session.guest && (hasDraftText() || (!follow && tab.draftContext?.editing));
      if (follow) tab.resend = null;
      if (hasDraft && !follow) {
        tab.draftContext ??= { turn: tab.viewed, reuse: tab.reuse };
      } else tab.draftContext = null;
      if (tab.pending) {
        // Keep the in-flight request alive while the user reads a different answer.
        tab.pending.reviewing = true;
        clearResults(true);
      } else if ($("search-form").hidden) setMode("natural");
      else cancelSearch();
      if (tab.failure) tab.failure.visible = false;
      if (turn === tab.unread) tab.unread = null;
      if (!hasDraft) targetScope.restore(turn.historySelection ?? (turn.byFilter ? [] : turn.scope), turn.filters);
      tab.documentRouteReset = null;
      tab.reuse = Boolean(!turn.contextExpired && turn.canContinue && targetScope.matches(turn.scope)
        && (turn.result?.turn_id || chatEngine?.restoreTurn?.(turn)));
    }
    tab.viewed = turn;
    renderChatHistory();
    const controller = new AbortController();
    if (tab.pending?.reviewing) chatView.historyView = controller;
    else chatView.searching = controller;
    const validation = checkSources(controller.signal).catch(() => null);
    if (bookmark) void restoreBookmark(tab, controller, validation);
    const versions = await validation;
    if (controller.signal.aborted || chatTabs.current() !== tab || tab.viewed !== turn) return;
    if (!versions) return;
    if (turn && tab.turns.includes(turn) && turn.references.every(item => currentSource(versions, item))) {
      chatView.displayedChatTurn = turn;
      chatView.readingQuestion = turn.question;
      showAsked(turn.question);
      presentTurn(turn, controller.signal);
      renderChatHistory();
      if (!returning || !resumeTranscript(tab, controller.signal)) revealResults(moveFocus);
      return true;
    }
  }

  async function restoreBookmark(tab, controller, validation = checkSources(controller.signal).catch(() => null)) {
    const bookmark = tab.viewer;
    tab.restoringViewer = controller;
    const versions = await validation;
    if (tab.restoringViewer !== controller) return;
    tab.restoringViewer = null;
    if (versions && !controller.signal.aborted && tab === chatTabs.current() && tab.viewer === bookmark && !viewerSource()) {
      const result = await resumeViewer(bookmark);
      if (result?.outcome === "denied" && !controller.signal.aborted) void withdraw(result.item.document_id);
    }
  }

  function pruneChatTurns(keep) {
    let changed = false;
    for (const tab of chatTabs.list()) {
      const remaining = tab.turns.filter(keep);
      if (remaining.length === tab.turns.length) continue;
      positions.delete(tab);
      changed = true;
      tab.turns = remaining;
      if (!remaining.length && !tab.renamed && !tab.pending && !tab.failure) tab.title = "";
      for (const draft of tab.savedDrafts) {
        if (draft.context && !remaining.includes(draft.context.turn)) draft.context = { turn: null, reuse: false };
      }
      if (tab.draftContext && !remaining.includes(tab.draftContext.turn)) tab.draftContext = { turn: null, reuse: false };
      if (!remaining.includes(tab.unread)) tab.unread = null;
      // Removing an old answer must not silently switch to another question or its scope.
      if (!remaining.includes(tab.viewed)) {
        tab.viewed = null;
        tab.reuse = false;
      }
      if (tab === chatTabs.current() && !remaining.includes(chatView.displayedChatTurn)) chatView.displayedChatTurn = null;
    }
    if (changed) {
      chatTabs.refresh();
      renderChatHistory();
    }
  }

  return { activateChat, renderChatHistory, restoreChatTurn, pruneChatTurns, sourcesChecked };
}
