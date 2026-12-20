import { $, el } from "./dom.js";

// The session supplies the same limits to the server UI and the standalone HTML build.
export function setupContextLimits(limits, onChange) {
  const { defaultTurns, maxTurns } = limits ?? { defaultTurns: 2, maxTurns: 15 };
  const field = $("settings-context-turns");
  const unlimited = $("settings-context-unlimited");
  const note = $("context-turns-note");
  const original = note.textContent;
  field.replaceChildren();
  for (let n = 0; n <= maxTurns; n++) {
    field.add(new Option(n + "회", String(n), n === defaultTurns, n === defaultTurns));
  }
  // Only the preference follows a reload of this history entry. Never store chat text or IDs.
  const saved = history.state?.akashaContext;
  if (Number.isInteger(saved?.turns) && saved.turns >= 0 && saved.turns <= maxTurns
      && typeof saved.unlimited === "boolean") {
    field.value = String(saved.turns);
    unlimited.checked = saved.unlimited;
  }
  function sync() {
    field.disabled = unlimited.checked;
    note.textContent = unlimited.checked ? "무제한 참조를 끄면 " + field.value + "회 설정으로 돌아갑니다." : original;
  }
  function changed() {
    sync();
    try {
      const akashaContext = { turns: Number(field.value), unlimited: unlimited.checked };
      history.replaceState({ ...history.state, akashaContext }, "");
    } catch { /* Restricted history access must not prevent changing the current session. */ }
    onChange();
  }
  sync();
  field.addEventListener("change", changed);
  unlimited.addEventListener("change", changed);
}

export function selectedContextTurns() {
  return $("settings-context-unlimited").checked ? "all" : Number($("settings-context-turns").value);
}

export function prepareContext(request) {
  request.contextTurns = selectedContextTurns();
  if (!request.contextTurns) {
    if (!request.clarification) request.context = false;
    request.previousRoute = request.resultOrder = request.focusedId = undefined;
  }
}

export function previousContext(tab, { supplement, allDocuments, structured, matchesScope, canResume }) {
  const draft = supplement ? null : tab.draftContext;
  const candidate = draft ? draft.turn : tab.viewed;
  const parent = selectedContextTurns() && !candidate?.contextExpired && candidate?.contextTurns !== 0 ? candidate : null;
  const previous = !allDocuments && !structured && parent && matchesScope(parent.scope)
    && parent !== tab.documentRouteReset ? parent : null;
  const previousRoute = previous?.documentRoute;
  const reuse = Boolean(previous && (draft?.reuse ?? tab.reuse));
  const priorContext = reuse && (previous.result?.turn_id || canResume);
  return { parent, draft, previousRoute, priorContext, reuse };
}

export function historyScope(turn, scopeNames) {
  const ids = turn.documentRoute?.picked ? [turn.documentRoute.picked.source_id] : turn.sharedIds ?? turn.scope;
  const prefix = turn.finder ? "자료 찾기 · " : turn.extract ? "요약 · " : "";
  if (!ids.length) return el("small", {}, prefix + "전체 문서");
  const names = ids.map(id => scopeNames.get(id) ?? "사용할 수 없는 문서");
  const summary = names.slice(0, 2).join(", ") + (names.length > 2 ? ` 외 ${names.length - 2}개` : "");
  return el("small", { title: names.join("\n") }, prefix + summary);
}

// Disambiguate repeated prompts using only subjects or labels present in that turn.
export function historySubject(turn) {
  const { answer, reading } = turn.result ?? {};
  const sources = answer?.sources ?? reading?.quotes ?? [];
  const entities = new Set((answer?.facts || []).filter(fact =>
    fact.entity && sources.some(source => source.marker === fact.marker && source.document_id === fact.document_id))
    .map(fact => fact.entity));
  if (answer?.status === "answered" && entities.size === 1) return [...entities][0];
  const labels = new Set(sources.map(source => source.label).filter(Boolean));
  return labels.size === 1 ? [...labels][0] : "";
}

export function renderHistory(tab, { displayedChatTurn, scopeNames, matchesScope, restoreChatTurn, showFailure }) {
  const history = $("chat-history");
  const pending = tab.pending?.reviewing && tab.pending.request;
  const failed = tab.failure && !tab.failure.visible;
  const update = pending ? "검색 중" : failed ? "검색 실패" : tab.unread ? "새 결과" : "";
  const title = "질문 기록" + (update ? " · " + update : "");
  $("history-caption").textContent = title;
  $("history-toggle").title = title;
  $("history-toggle").setAttribute("aria-label", title);
  $("history-toggle").toggleAttribute("data-update", Boolean(update));
  history.hidden = !update && (!tab.turns.length || (tab.turns.length === 1 && tab.turns[0] === displayedChatTurn
    && matchesScope(displayedChatTurn.scope)));
  if (history.hidden && $("history-panel").matches(":popover-open")) $("history-panel").hidePopover();
  const list = $("chat-history-list");
  const counts = new Map();
  for (const { question } of tab.turns) counts.set(question, (counts.get(question) || 0) + 1);
  list.replaceChildren(...tab.turns.map(turn => {
    const scope = historyScope(turn, scopeNames);
    const subject = counts.get(turn.question) > 1 ? historySubject(turn) : "";
    const hint = subject && subject !== scope.textContent && !turn.question.includes(subject)
      ? el("span", { class: "history-subject" }, " · ", subject) : null;
    return el("li", {}, el("button", {
      type: "button", class: "link", "aria-current": String(turn === displayedChatTurn),
      onclick: () => { void restoreChatTurn(turn, true); },
    }, turn === tab.unread ? "새 결과 · " : "", turn.question, hint, scope));
  }));
  if (pending) list.append(el("li", { class: "note" }, "검색 중 · ", pending.question));
  if (failed) list.append(el("li", {}, el("button", {
    type: "button", class: "link", onclick: showFailure,
  }, "검색 실패 · ", tab.failure.request.question)));
}
