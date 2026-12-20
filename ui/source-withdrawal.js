import { $, el, status } from "./dom.js";
import { closeViewer, pruneViewerHistory, viewerSource } from "./viewer.js";

export function setupSourceWithdrawal({
  sources, withdrawnDocuments, refresh, renderSources, research, reloadResearch,
  chatTabs, noteScopeLoss, pruneChatTurns, isGuest, isDisplayed, redrawDiscovery, renderChatHistory, readingDependencies,
  invalidatePendingHistory,
  closePanels, discardResults, clearUploadNotices,
}) {
  // Access was refused: drop everything shown from that document, then update the list.
  function withdraw(documentId) {
    drop(documentId);
    if (research.active()) {
      research.suspend("원본의 접근 권한이 변경되었습니다. 조건을 다시 확인하고 있습니다.", false);
      void reloadResearch();
    }
    return reconcile();
  }

  // A finder lists independent reports. Rebuild the actions as well as the cards so their
  // handlers never close over a withdrawn ID. An AI answer still loses its whole context.
  function removeFromDiscovery(turn, documentId, sourceId) {
    const result = turn.finder ? turn.result : turn.result?.reading;
    if (!isGuest() || (!turn.finder && result?.status !== "documents")) return true;
    const keep = item => item.document_id !== documentId;
    const documents = (result.documents || []).filter(keep);
    const excluded = (result.excluded || []).filter(keep);
    const changed = documents.length !== result.documents?.length || excluded.length !== (result.excluded?.length || 0);
    if (turn.finder && sourceId && turn.scope.includes(sourceId)) {
      turn.scope = turn.scope.filter(id => id !== sourceId);
      turn.finder.body.sources = turn.scope;
    }
    if (!changed) return true;
    if (turn.finder) {
      turn.references = turn.references.filter(keep);
      Object.assign(result, { documents, excluded, excluded_counts: {}, doubtful: (result.doubtful || []).filter(keep) });
    }
    if (isDisplayed(turn)) redrawDiscovery(turn, result, documents, excluded);
    return Boolean(turn.finder && documents.length);
  }

  function drop(documentId, revised = false, sourceId = [...sources.values()].find(source => source.documentId === documentId)?.id) {
    invalidatePendingHistory();
    closePanels(documentId, sourceId);
    if (withdrawnDocuments.has(documentId)) return;
    withdrawnDocuments.add(documentId);
    pruneViewerHistory(item => item.document_id !== documentId, chatTabs.list().map(tab => tab.viewer));
    for (const tab of chatTabs.list()) {
      if (revised || tab === chatTabs.current() || !tab.scope.includes(sourceId)) continue;
      noteScopeLoss(tab, sourceId);
      tab.scope = tab.scope.filter(id => id !== sourceId);
      tab.needsScope = !tab.scope.length;
    }
    pruneChatTurns(turn => removeFromDiscovery(turn, documentId, sourceId)
      && !turn.references.some(item => item.document_id === documentId)
      && !turn.result?.reading?.served_documents?.includes(documentId)
      && !readingDependencies.get(turn)?.some(item => item.document_id === documentId));
    const message = revised ? "새 판본이 등록되어 이전 판본의 결과를 지웠습니다."
      : "접근할 수 없는 근거입니다. 표시했던 내용을 지웠습니다.";
    discardResults(documentId, message);
    // A retained finder can lose a document without changing the number of turns.
    renderChatHistory();
    const selector = `[data-document="${CSS.escape(documentId)}"]`;
    for (const card of document.querySelectorAll(`.evidence-group ${selector}, #evidence-notices ${selector}, #visual-uncertain ${selector}`)) {
      card.removeAttribute("aria-current");
      card.replaceChildren(el("p", { class: "error" }, message));
    }
    for (const card of $("digest-list").querySelectorAll(`.digest-card${selector}`)) {
      card.replaceChildren(el("p", { class: "error" }, message));
    }
    for (const card of $("documents-body").querySelectorAll(`.document-card${selector}`)) {
      card.replaceChildren(el("p", { class: "error" }, message));
    }
    for (const node of $("comparison-body").querySelectorAll(
      `${selector}, [data-documents~="${CSS.escape(documentId)}"]`)) node.remove();
    const note = $("comparison-note");
    if (note && !$("comparison-body").querySelector(".dataset")) note.textContent = "표시할 표·그래프가 없습니다.";
    if (viewerSource()?.document_id === documentId) closeViewer(message);
    clearUploadNotices(documentId);
  }

  // Re-reads every approved source once. A revocation can cover more than the refused
  // document (for example a document family), so anything no longer readable is cleared.
  async function reconcile() {
    await Promise.all([...sources.values()].filter((source) => source.state !== "pending").map(async (source) => {
      await refresh(source);
      if (source.state === "denied" && source.documentId) drop(source.documentId);
    }));
    renderSources();
  }

  return { withdraw, drop, reconcile };
}
