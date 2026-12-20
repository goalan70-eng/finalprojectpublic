import { $, el, status } from "./dom.js";
import { selectedContextTurns } from "./chat-context.js";

export function setupChatConsent({
  chatTabs, targetScope, session, chatApprovals, chatRecipients, questionScope,
  canShare, focusQuestion, startRequest,
}) {
  function chatScope(ids = questionScope()) {
    if (!ids.length && chatTabs.current().needsScope) return [];
    return ids.length || targetScope.filtered() ? [...ids] : targetScope.offered.map(source => source.id)
      .filter(id => session.provider === "ollama" || canShare(id));
  }

  function chatKey(ids) {
    return JSON.stringify([session.provider, session.externalPolicy?.block_from, [...ids].sort()]);
  }

  function syncChatApproval() {
    const revoke = $("chat-revoke");
    revoke.hidden = true;
    if (!session.provider) return;
    const tab = chatTabs.current();
    if (!chatApprovals.has(tab)) return;
    if (chatApprovals.get(tab) !== chatKey(chatScope())) chatApprovals.delete(tab);
    else revoke.hidden = false;
  }

  $("chat-revoke").addEventListener("click", () => {
    chatApprovals.delete(chatTabs.current());
    syncChatApproval();
    focusQuestion();
  });

  // Freeze the document set before permission is requested. Never expand it after a refresh.
  async function askGuest(request, local) {
    const tab = chatTabs.current();
    const ids = request.sharedIds ?? chatScope(request.scope);
    if ((request.shareWith && request.shareWith !== session.provider) || ids.some(id => !targetScope.names.has(id))) {
      status($("search-status"), "이전 질문의 문서나 연결을 사용할 수 없습니다. 질문 대상을 다시 선택하세요.", true);
      return;
    }
    if (!ids.length) return local();
    if (session.provider !== "ollama" && ids.some(id => !canShare(id))) {
      status($("search-status"), "외부 전송이 차단된 문서가 포함되어 있어 원문 검색으로 진행합니다.");
      return local();
    }
    if (ids.length > targetScope.limit) {
      targetScope.error = `AI에게 질문할 보고서를 ${targetScope.limit}개 이하로 좁혀 주세요.`;
      status($("search-status"), targetScope.error, true);
      focusQuestion(request.question);
      return;
    }
    const key = chatKey(ids);
    if (session.provider !== "ollama" && chatApprovals.get(tab) !== key) {
      // Result actions show their own IDs without changing the composer before consent.
      const originalScope = request.sharedIds || request.resultSummary || request.pinResults ? chatKey(chatScope()) : key;
      const dialog = $("chat-consent");
      if (dialog.open) return;
      $("chat-consent-title").textContent = `문서 ${ids.length}개에서 답변 찾기`;
      const turns = selectedContextTurns();
      const history = turns === "all" ? "현재 대화의 이전 질문과 답변 요약 전체, "
        : turns ? `이전 질문과 답변 요약(최대 ${turns}회), ` : "";
      $("chat-transfer").textContent = `질문, ${history}아래 문서의 제목·태그를 ${chatRecipients.get(session.provider)}에 보냅니다. `
        + "이 범위에서 찾은 본문을 보내 답변을 받습니다. 그림과 그래프는 이 기기에서 찾아 보여줍니다."
        + " API 사용료가 발생할 수 있습니다.";
      $("chat-docs").replaceChildren(...ids.map(id => el("li", {}, targetScope.names.get(id))));
      $("chat-remember").checked = false;
      dialog.returnValue = "cancel";
      const closed = new Promise(resolve => dialog.addEventListener("close", resolve, { once: true }));
      dialog.showModal();
      await closed;
      if (tab !== chatTabs.current()) return;
      if (!["accept", "local"].includes(dialog.returnValue) || chatKey(chatScope()) !== originalScope || ids.some(id => !targetScope.names.has(id))) {
        if (!request.fromButton && !request.sharedIds) focusQuestion(request.question);
        return;
      }
      if (dialog.returnValue === "local") return local();
      if ($("chat-remember").checked) chatApprovals.set(tab, key);
      if (!request.pinResults) syncChatApproval();
    }
    return startRequest({ ...request, sharedIds: ids, shareWith: session.provider, readerMode: true,
      limit: request.limit ?? Number($("limit").value) });
  }

  return { chatScope, chatKey, syncChatApproval, askGuest };
}
