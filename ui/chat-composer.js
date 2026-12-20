import { $, el, status } from "./dom.js";
import { makeFilters } from "./document-filters.js";
import { selectedContextTurns } from "./chat-context.js";
import { passageTurn } from "./chat-thread.js";

// Count the submitted text in Unicode code points, as the Python reader does.
export function questionLength(value) {
  let length = 0;
  for (const _ of value.trim()) length++;
  return length;
}

export function setupChatComposer({
  chatTabs, chatView, targetScope, session, consent, questionSelection, setQuestion,
  renderChatHistory, discoveryResult, documentSelectionIds, filteredReports, clearScopeError,
  syncClarification,
}) {
  const { chatScope, chatKey } = consent;

  function captureDraft(text, selection) {
    const tab = chatTabs.current();
    return { text, selection, ids: [...targetScope.chosen], filters: targetScope.filters(), needsScope: tab.needsScope, scopeLoss: tab.scopeLoss,
      comparing: tab.comparing, context: tab.draftContext ?? { turn: tab.viewed, reuse: chatTabs.current().reuse } };
  }

  function saveDraft() {
    const tab = chatTabs.current();
    const text = $("question").value;
    if (!text.trim() || tab.example === text) return;
    const draft = captureDraft(text, questionSelection());
    tab.savedDrafts.push(draft);
    $("restore-draft").hidden = false;
    return draft;
  }

  function focusQuestion(text = "") {
    const field = $("question");
    if (text && field.value.trim() !== text) {
      saveDraft();
      chatTabs.current().comparing = false;
      setQuestion(text);
    }
    field.focus();
  }

  function editTurn(turn) {
    const tab = chatTabs.current();
    if (!tab.turns.includes(turn)) return;
    const ids = turn.documentRoute?.picked ? [turn.documentRoute.picked.source_id] : turn.sharedIds ?? turn.scope;
    const missing = ids.some(id => !targetScope.names.has(id));
    const parent = turn.parentId && tab.turns.find(entry => entry.result?.turn_id === turn.parentId);
    // Even an empty box has a selection and a conversation to return to.
    const before = saveDraft() ?? captureDraft($("question").value, questionSelection());
    tab.comparing = false;
    tab.resend = null;
    tab.draftContext = { turn: parent || null, reuse: Boolean(parent), editing: true, before };
    const filtered = turn.byFilter && !missing && chatKey(ids) === chatKey(filteredReports(makeFilters(turn.filters)).map(r => r.id));
    targetScope.restore(missing || filtered || restoresAll(turn, ids) ? [] : ids, missing ? {} : turn.filters, missing);
    setQuestion(turn.question);
    renderChatHistory();
    focusQuestion();
  }

  function restoreDraft(manual = false) {
    const tab = chatTabs.current();
    const draft = tab.savedDrafts.pop();
    if (!draft) return;
    if (manual && tab.editedDraft) saveDraft();
    applyDraft(tab, draft);
  }

  function applyDraft(tab, draft) {
    tab.example = null;
    tab.editedDraft = false;
    tab.comparing = draft.comparing;
    tab.draftContext = draft.context?.turn && !tab.turns.includes(draft.context.turn)
      ? { turn: null, reuse: false } : draft.context;
    targetScope.restore(draft.ids, draft.filters, draft.needsScope, draft.scopeLoss);
    setQuestion(draft.text, draft.selection);
    $("restore-draft").hidden = !tab.savedDrafts.length;
    renderChatHistory();
  }

  function cancelEdit() {
    const tab = chatTabs.current();
    const before = tab.draftContext?.before;
    if (!before) return;
    // Cancel only this edit. Older drafts and drafts on other tabs stay untouched.
    if (tab.savedDrafts.at(-1) === before) tab.savedDrafts.pop();
    tab.resend = null;
    applyDraft(tab, before);
    focusQuestion();
  }
  $("cancel-question-edit").addEventListener("click", cancelEdit);
  $("question").addEventListener("keydown", event => {
    if (event.key !== "Escape" || event.isComposing || event.keyCode === 229 || event.defaultPrevented
      || !chatTabs.current().draftContext?.editing || document.querySelector(":popover-open, dialog[open]")) return;
    event.preventDefault();
    event.stopPropagation();
    cancelEdit();
  });

  $("restore-draft").addEventListener("click", () => {
    restoreDraft(true);
    focusQuestion();
  });

  // Offer a follow-up only for one passage or answer. Selecting text never submits a request.
  const selectionAction = el("button", { type: "button", id: "ask-selection", hidden: "",
    "data-icon": "ak-follow-up", "aria-label": "선택한 내용으로 질문", title: "선택한 내용으로 질문" });
  document.body.append(selectionAction);
  const chatBody = $("chat-body");
  let trackedRange = null;
  let placementFrame = 0;

  function hideSelectionAction() {
    trackedRange = null;
    selectionAction.hidden = true;
  }

  function selectedPassage() {
    const selection = window.getSelection();
    if (!selection || selection.isCollapsed || selection.rangeCount !== 1) return null;
    const range = selection.getRangeAt(0);
    const node = range.commonAncestorContainer;
    const area = (node.nodeType === Node.ELEMENT_NODE ? node : node.parentElement)
      ?.closest(".reading-summary, .reading-quotes blockquote, .extract-text, .document-pages .excerpt, .evidence .excerpt, #answer-text, .thread-answer");
    if (!area || !chatBody.contains(area) || !area.getClientRects().length) return null;
    const text = selection.toString().trim();
    return text ? { range, text, area } : null;
  }

  function describeTarget(list, parent) {
    const names = list.slice(0, 2).map(id => targetScope.names.get(id)).join(", ") || "전체 문서";
    const label = names + (list.length > 2 ? " 외 " + (list.length - 2) + "개" : "");
    return label + (parent ? "\n" + parent.question.slice(0, 100) : "");
  }

  function referencesParent(tab, context) {
    const parent = context.turn;
    return context.reuse && parent && !parent.contextExpired && targetScope.matches(parent.scope)
      && parent.contextTurns !== 0 && selectedContextTurns() && parent !== tab.documentRouteReset;
  }

  // A passage in the transcript can belong to a different question from the one
  // currently driving the composer. Resolve that choice before replacing a draft.
  function quotePassage(area, text) {
    const tab = chatTabs.current();
    const turn = passageTurn(area, chatView.displayedChatTurn);
    const current = tab.draftContext ?? { turn: tab.viewed, reuse: tab.reuse };
    const documentId = area.closest("[data-document]")?.dataset.document;
    const source = documentId && targetScope.offered.find(item => item.documentId === documentId);
    const ids = turn?.documentRoute?.picked ? [turn.documentRoute.picked.source_id] : turn?.sharedIds ?? turn?.scope ?? [];
    const activeIds = chatScope();
    const active = chatKey(activeIds);
    const sameScope = turn ? targetScope.matches(turn.scope) && (!turn.sharedIds || chatKey(ids) === active)
      : !source || activeIds.includes(source.id);
    const differentTurn = turn && turn !== current.turn && selectedContextTurns();
    if (sameScope && !differentTurn && !tab.draftContext?.editing) return focusQuestion(text);

    const origin = !ids.length && source && !sameScope ? [source.id] : ids;
    const dialog = $("quote-target");
    const available = () => tab === chatTabs.current() && (turn ? tab.turns.includes(turn) : area.isConnected)
      && origin.every(id => targetScope.names.has(id));
    if (!available()) return status($("search-status"), "인용한 자료를 더 이상 사용할 수 없습니다.", true);
    $("quote-origin").textContent = describeTarget(origin, turn);
    $("quote-current").textContent = tab.needsScope ? "문서를 다시 선택해야 합니다."
      : !activeIds.length && targetScope.filtered() ? "검색 조건에 맞는 문서가 없습니다."
      : describeTarget(activeIds, referencesParent(tab, current) ? current.turn : null);
    dialog.returnValue = "cancel";
    dialog.addEventListener("close", () => {
      $("quote-origin").textContent = $("quote-current").textContent = "";
      if (!["origin", "current"].includes(dialog.returnValue) || !available() || active !== chatKey(chatScope())) return;
      const useOrigin = dialog.returnValue === "origin";
      const before = saveDraft() ?? captureDraft($("question").value, questionSelection());
      tab.comparing = false;
      tab.resend = null;
      const parent = useOrigin ? turn : current.turn;
      const reuse = useOrigin ? Boolean(turn?.canContinue && turn.result?.turn_id) : current.reuse;
      tab.draftContext = { turn: parent, reuse, editing: true, quoting: true, before };
      if (useOrigin && !sameScope) {
        targetScope.restore(turn && restoresAll(turn, origin) ? [] : origin, {});
        clearScopeError();
      }
      setQuestion(text);
      renderChatHistory();
      focusQuestion();
    }, { once: true });
    dialog.showModal();
  }

  // Keep the range while it is scrolled out of view. Escape and closing the
  // result dismiss it even if another scroll or resize is already queued.
  function placeSelectionAction() {
    placementFrame = 0;
    if (!trackedRange) return;
    if (trackedRange.collapsed || !chatBody.contains(trackedRange.commonAncestorContainer)
        || document.querySelector("dialog[open]")) return hideSelectionAction();
    const rect = trackedRange.getBoundingClientRect();
    const bounds = chatBody.getBoundingClientRect();
    const viewport = window.visualViewport;
    const top = Math.max(bounds.top, viewport?.offsetTop ?? 0);
    const bottom = Math.min(bounds.bottom, viewport ? viewport.offsetTop + viewport.height : innerHeight);
    const left = Math.max(bounds.left, viewport?.offsetLeft ?? 0);
    const right = Math.min(bounds.right, viewport ? viewport.offsetLeft + viewport.width : innerWidth);
    if (!rect.width || rect.bottom <= top || rect.top >= bottom || rect.right <= left || rect.left >= right) {
      selectionAction.hidden = true;
      return;
    }
    selectionAction.hidden = false;
    const { offsetWidth: w, offsetHeight: h } = selectionAction;
    const above = rect.top - h - 6;
    const y = above >= top + 4 ? above : Math.min(bottom - h - 4, rect.bottom + 6);
    selectionAction.style.left = Math.max(left + 8, Math.min(right - w - 8, rect.right - w)) + "px";
    selectionAction.style.top = Math.max(top + 4, y) + "px";
  }

  function queueSelectionPlacement() {
    if (trackedRange && !placementFrame) placementFrame = requestAnimationFrame(placeSelectionAction);
  }
  document.addEventListener("selectionchange", () => {
    const selected = selectedPassage();
    if (!selected) return hideSelectionAction();
    trackedRange = selected.range;
    queueSelectionPlacement();
  });
  selectionAction.addEventListener("pointerdown", event => event.preventDefault());
  selectionAction.addEventListener("click", () => {
    const selected = selectedPassage();
    hideSelectionAction();
    if (!selected) return;
    const draft = "“" + selected.text + "”\n";
    const message = $("search-status");
    const tooLong = "선택한 내용이 너무 깁니다. 질문할 부분을 조금 줄여 주세요.";
    if (questionLength(draft) > Number($("question").dataset.limit)) {
      return status(message, tooLong, true);
    }
    if (message.textContent === tooLong) status(message, "");
    window.getSelection().removeAllRanges();
    quotePassage(selected.area, draft);
  });
  document.addEventListener("keydown", event => {
    if (event.key === "Escape") hideSelectionAction();
  });
  chatBody.addEventListener("scroll", queueSelectionPlacement, true);
  new ResizeObserver(queueSelectionPlacement).observe(chatBody);
  window.visualViewport?.addEventListener("resize", queueSelectionPlacement);
  window.visualViewport?.addEventListener("scroll", queueSelectionPlacement);

  // A stop and a network failure both return the original operation to the composer.
  // Keep this independent from the error card, which has its own history controls.
  function rememberResend(request) {
    // A summary started from a results list deliberately has its own document set.
    chatTabs.current().resend = { request, summaryTarget: request.resultSummary ? chatKey(chatScope()) : null };
    renderTargetDifference();
  }

  function pendingResend() {
    const { resend, needsScope } = chatTabs.current();
    if (needsScope || !resend || $("question").value.trim() !== resend.request.question) return null;
    if (resend.summaryTarget && resend.summaryTarget !== chatKey(chatScope())) return null;
    return resend.request;
  }

  // Replaying a stopped request is safe on normal submit only for the original scope.
  function sameResendScope(request) {
    if (request.sharedIds) return chatKey(request.sharedIds) === chatKey(chatScope());
    return targetScope.matches(request.scope);
  }

  function renderTargetDifference() {
    syncClarification();
    const panel = $("target-difference");
    const tab = chatTabs.current();
    const retry = pendingResend();
    const turn = chatView.displayedChatTurn;
    const target = retry ?? (tab.draftContext || !discoveryResult(turn) ? turn : null);
    panel.hidden = true;
    $("retry-original").hidden = true;
    $("cancel-question-edit").hidden = !tab.draftContext?.before;
    if (tab.draftContext?.editing && (!retry || sameResendScope(retry))) {
      const parent = tab.draftContext.turn;
      const usable = referencesParent(tab, tab.draftContext);
      const message = panel.querySelector("span");
      message.removeAttribute("title");
      const quoting = tab.draftContext.quoting;
      $("cancel-question-edit").textContent = quoting ? "인용 취소" : "수정 취소";
      message.textContent = (quoting ? "인용 중 · " : "수정 중 · ") + (usable ? "참조 질문 · " + parent.question : "이전 대화 참조 안 함");
      $("use-answer-target").hidden = true;
      panel.hidden = false;
      return;
    }
    if (!session.guest || !target || tab.needsScope) return;
    // Resolving an ordinal for one answer does not change the next question's selection.
    if (!retry && target.historySelection && chatKey(target.historySelection) === chatKey([...targetScope.chosen])
        && JSON.stringify(target.filters) === JSON.stringify(targetScope.filters())) return;
    const ids = target.sharedIds ?? target.scope;
    if (ids.some(id => !targetScope.names.has(id))) return;
    const sameScope = retry ? sameResendScope(retry)
      : ids.length ? chatKey(ids) === chatKey(chatScope()) : targetScope.matches(ids);
    const original = tab.draftContext?.turn;
    const otherResults = !retry && !targetScope.chosen.size && original?.finder && turn.finder && original !== turn
      && targetScope.matches(original.scope) && targetScope.matches(turn.scope)
      && chatKey(documentSelectionIds(original.result.documents)) !== chatKey(documentSelectionIds(turn.result.documents));
    if (sameScope && !otherResults) return;
    const message = panel.querySelector("span");
    const button = $("use-answer-target");
    button.hidden = Boolean(retry);
    button.removeAttribute("aria-label");
    message.removeAttribute("title");
    if (retry) {
      const name = ids.length ? targetScope.scopeTitle(ids[0]) + (ids.length > 1 ? ` 외 ${ids.length - 1}개` : "") : "전체 문서";
      message.textContent = retry.resultSummary
        ? `재시도 대상 · 문서 ${ids.length}개 (${name})` : `이전 요청 · ${name}`;
      message.title = ids.map(id => targetScope.names.get(id)).join("\n") || name;
      const retryButton = $("retry-original");
      retryButton.hidden = Boolean(retry.resultSummary);
      retryButton.title = `원래 범위로 재시도 · ${name}`;
    } else if (otherResults) {
      message.textContent = "이전 검색 결과 기준";
      button.textContent = "현재 결과로 변경";
    } else {
      const all = restoresAll(turn, ids);
      const name = !all && ids.length === 1 && targetScope.names.get(ids[0]);
      message.textContent = name ? `이전 범위 · ${targetScope.scopeTitle(ids[0])}` : "이전 검색 범위";
      if (name) {
        message.title = name;
        button.setAttribute("aria-label", `${name} 검색 범위로 복원`);
      }
      button.textContent = all ? `전체 ${targetScope.offered.length}개로 복원`
        : name ? "복원" : turn.byFilter ? `필터 결과 ${ids.length}개로 복원` : `문서 ${ids.length}개로 복원`;
    }
    panel.hidden = false;
  }

  // Restoring an unrestricted search includes every currently available document.
  function restoresAll(turn, ids) {
    return !turn.scope.length && (!ids.length || chatKey(ids) === chatKey(targetScope.offered.map(source => source.id)));
  }

  $("use-answer-target").addEventListener("click", () => {
    const turn = chatView.displayedChatTurn;
    if (!turn) return;
    const ids = turn.sharedIds ?? turn.scope;
    if (ids.some(id => !targetScope.names.has(id))) return;
    chatTabs.current().draftContext = null;
    const implicit = restoresAll(turn, ids);
    const sameFilter = turn.byFilter && chatKey(ids) === chatKey(filteredReports(makeFilters(turn.filters)).map(item => item.id));
    targetScope.restore(implicit || sameFilter ? [] : ids, turn.filters);
    clearScopeError();
    chatTabs.current().reuse = Boolean(!turn.contextExpired && turn.canContinue && turn.result?.turn_id);
    renderChatHistory();
    focusQuestion();
  });

  return {
    captureDraft, saveDraft, focusQuestion, editTurn, restoreDraft, hideSelectionAction,
    rememberResend, pendingResend, sameResendScope, renderTargetDifference,
  };
}
