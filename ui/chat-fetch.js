import { ask, askResearch, findDocuments, listVisualEvidence, reportExtracts } from "./api.js";
import { selectedPresentation } from "./answer-presentation.js";
import {
  isDocumentFollowUp, metadataCandidateIds, rankDocumentCandidates, refineDocumentCandidates, summaryOptions,
} from "./document-routing.js";

export function setupTurnFetcher({
  chatTabs, chatView, targetScope, showPending, documentItems, groupFound,
  visualSearchEnabled, isCurrent, renderChatHistory,
}) {
  // All tabs share the server's rolling window of restorable answers.
  // Responses from another tab may arrive out of order.
  let oldestTurnIndex = 0;
  // Keep detector output separate from verified answer citations and any external reader payload.
  async function searchWithVisuals(question, documents, limit, signal, answer) {
    if (!visualSearchEnabled()) return answer();
    const candidates = listVisualEvidence(documents, Math.min(5, limit), signal, question, false, true)
      .then(({evidence, visual_results: info}) => ({items:[...evidence, ...(info.uncertain || [])], info}))
      .catch(() => {
        signal.throwIfAborted();
        return {items:[], info:{summary:"시각 자료를 검색하지 못했습니다. PDF 시각 근거에서 다시 시도하세요.", failed:true}};
      });
    const [result, relatedVisuals] = await Promise.all([answer(), candidates]);
    return {...result, relatedVisuals};
  }

  // Keep one request pair per submission across tab switches.
  async function fetchTurn(tab, job) {
    const { request, controller: { signal } } = job;
    const { question, scope, structured, visualMode, deepMode, automatic, previousRoute, context,
      readerMode, limit, finder } = request;
    if (request.extract) {
      const result = await reportExtracts(scope, request.focus, signal, summaryOptions(question));
      const references = documentItems(result.documents).flatMap(item => item.pages);
      return { question, scope, result, references, extract: true };
    }
    if (finder) {
      const result = await findDocuments(finder.body, signal);
      // Keep references, history and subsequent questions tied to the displayed results.
      if (finder.limit && result.documents.length > finder.limit) {
        const { direct, similar } = groupFound(result.documents, request);
        result.documents = [...direct, ...similar].slice(0, finder.limit);
      }
      const references = [...documentItems(result.documents), ...documentItems(result.excluded)].flatMap(item => item.pages);
      return { question, scope, finder, result, references };
    }
    const documentRoute = automatic
      ? request.route ?? await routeDocuments(question, previousRoute, signal, context) : null;
    signal.throwIfAborted();
    if (documentRoute?.picked) {
      job.request = { ...request, route: documentRoute };
      if (!job.reviewing && chatTabs.current() === tab) showPending("근거 검색 중");
    }
    const suggesting = documentRoute && !documentRoute.picked;
    const continueChat = previousRoute?.picked?.source_id === documentRoute?.picked?.source_id && context;
    if (!structured && !suggesting && !visualMode) chatView.serverContextTab = tab;
    const targets = documentRoute?.picked ? [documentRoute.picked.source_id] : request.sharedIds ?? scope;
    const offered = !targets.length && !targetScope.filtered?.() ? targetScope.offered : null;
    let result;
    if (visualMode) {
      result = await listVisualEvidence(scope, deepMode ? 5 : limit, signal,
        question === "PDF 시각 근거" ? "" : question, deepMode);
    } else if (suggesting) {
      result = null;
    } else if (structured) {
      result = await askResearch(structured.request, signal);
    } else if (request.textOnly) {
      result = await ask({ question, limit, signal, context: continueChat, reader: readerMode, documents: targets,
        contextTurns: request.contextTurns, presentation: selectedPresentation(), textOnly: true,
        shareWith: request.shareWith, resultOrder: request.resultOrder, clarification: request.clarification });
    } else if (request.capture) {
      result = await ask({ question, limit, signal, context: continueChat, reader: false, documents: targets,
        contextTurns: request.contextTurns, presentation: selectedPresentation() });
    } else if (request.visualRead) {
      result = await ask({ question, limit, signal, context: false, reader: true, documents: targets, presentation: selectedPresentation(),
        contextTurns: request.contextTurns, shareWith: request.shareWith, visualRead: request.visualRead });
    } else {
      result = await searchWithVisuals(question, targets, limit, signal, () => ask({
        question, limit, signal, context: continueChat, reader: readerMode, documents: targets, presentation: selectedPresentation(),
        shareWith: request.shareWith, resultOrder: request.resultOrder, clarification: request.clarification,
        contextTurns: request.contextTurns,
      }));
    }
    if (result?.oldest_turn_index > oldestTurnIndex) {
      oldestTurnIndex = result.oldest_turn_index;
      if (tab !== chatTabs.current()) renderChatHistory();
    }
    const index = result?.turn_index;
    const references = [
      ...(result?.evidence || []),
      ...(result?.lexical_evidence || []),
      ...(result?.ocr_evidence || []),
      ...(result?.related_evidence || []),
      ...(result?.relatedVisuals?.items || []),
      ...(result?.visual_results?.uncertain || []),
      ...(result?.answer?.sources || []),
      ...(result?.retrieval?.preview_documents || []),
      ...(result?.reading?.quotes || []).filter(item => item.document_id && item.version),
      ...(result?.reading?.looked_sources || []).filter(item => item.document_id && item.version),
      ...(result?.reading?.review_candidates || []).filter(item => item.document_id && item.version),
      ...(result?.reading?.visual_read?.observations || []).filter(item => item.document_id && item.version),
      ...(result?.reading?.status === "documents" ? documentItems(result.reading.documents).flatMap(item => item.pages) : []),
      ...(documentRoute?.candidates.flatMap(item => item.pages) || []),
      ...(structured?.dependencies || []),
    ];
    // Capture the original input, including the parent turn rather than the newly generated reply.
    const repeat = result?.reading && !structured && !visualMode && !request.visualRead ? {
      question, limit, readerMode, textOnly: request.textOnly, capture: request.capture, context: typeof continueChat === "string" ? continueChat : false,
      scope: documentRoute?.picked ? [documentRoute.picked.source_id] : [...(request.sharedIds ?? scope)],
      shareWith: request.shareWith, resultOrder: request.resultOrder, focusedId: request.focusedId, summary: request.summary,
      clarification: request.clarification,
      filters: request.filters, byFilter: request.byFilter, explicitSelection: request.explicitSelection,
    } : null;
    // A zero-hit search has no served documents. Keep the original choices
    // separate from the scope used for follow-ups and retries.
    if (repeat && offered && !result.reading.served_documents?.length && !result.reading.review_candidates?.length
        && ["hold", "failed", "candidates"].includes(result.reading.status)) {
      repeat.reviewIds = offered.map(source => source.id);
    }
    return { question, scope, result, references, documentRoute, repeat,
      get contextExpired() { return index < oldestTurnIndex; },
      parentId: typeof continueChat === "string" ? continueChat : null,
      canContinue: !structured && !suggesting && !visualMode && (!request.visualRead || Boolean(result?.turn_id)) };
  }

  const MAX_DOCUMENT_SUGGESTIONS = 6;

  async function routeDocuments(question, previous, signal, context) {
    const catalogue = new Map(targetScope.offered.filter(source => source.documentId).map(source => [source.id, source]));
    const prior = previous?.candidates.filter(item => catalogue.has(item.source_id)
      && isCurrent(item.pages)) ?? [];
    if (previous?.picked && prior.length && context && isDocumentFollowUp(question)) {
      return { question, picked: prior[0], candidates: prior };
    }
    const metadataIds = metadataCandidateIds(question, [...catalogue.values()]);
    const lookup = async ids => {
      const body = { question, ...(ids.length && ids.length <= targetScope.limit ? { sources: ids } : {}) };
      const result = await findDocuments(body, signal);
      return rankDocumentCandidates(question, documentItems(result.documents), catalogue);
    };
    if (prior.length && (!metadataIds.length || prior.some(item => metadataIds.includes(item.source_id)))) {
      const ranked = await lookup(prior.map(item => item.source_id));
      const picked = refineDocumentCandidates(ranked, previous.question);
      if (picked) return { question, picked, candidates: [picked] };
      if (ranked.length) return { question, candidates: ranked.map(hit => hit.item).slice(0, MAX_DOCUMENT_SUGGESTIONS) };
    }
    const ranked = await lookup(metadataIds);
    const tagged = ranked.filter(hit => hit.fullTitle || hit.item.matched.length);
    const candidates = (tagged.length ? tagged : ranked).map(hit => hit.item).slice(0, MAX_DOCUMENT_SUGGESTIONS);
    if (candidates.length) return { question, candidates };
    return prior.length ? { question: previous.question, candidates: prior } : null;
  }

  return fetchTurn;
}
