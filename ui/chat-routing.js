import { $, status } from "./dom.js";
import { previousContext } from "./chat-context.js";
import {
  documentPositions, documentSearch, isDocumentFollowUp, refersToResults,
  refersToSingleDocument, requestedDocumentCount, summaryFocus,
} from "./document-routing.js";

// This shortcut can only turn sharing off. The server enforces the same local route for API requests.
const newGraphic = /(?:그래프|그림|도표|차트|표|이미지)(?:으?로|를|을)?\s*(?:다시\s*)?(?:만들|그려|작성|생성|변환|시각화)|\b(?:draw|create|generate|plot|without)\b/iu;
const skipGraphic = /(?:그래프|차트|그림|도표|이미지)으?로\s*(?:보여|나타내|정리|표시)|(?:그래프|차트|그림|도표|사진|이미지|캡[처쳐]|(?<![가-힣])표)(?:들)?[은는을를도]?\s*(?:말고|없이|제외|빼고|(?:보여\s*주|그리|넣|포함하)지\s*말)/u;
const illustration = /그래프|차트|도표|도판|인포그래픽|다이어그램|도해|삽화|흐름도|구성도|막대그림|꺾은선|도면|구조도|캡[처쳐]|스크린\s*샷|잘라\s*(?:서\s*)?보여/u;
const visualNoun = /(?<![가-힣])(?:그림(?!자)|사진|이미지|도식|지도(?=\s|[의를가에상]|$)|수식|멀티모달)|\b(?:fig\.?|figures?|charts?|graphs?|photos?|illustrations?|diagrams?|images?|maps?|equations?|screenshot)\b/iu;
// Keep the navigation verbs and their endings in sync with review_candidates.py.
const tableNumber = String.raw`(?:제|#)?\s*[a-z]?\d+(?:[.-]\d+)*[a-z]?`;
const numberedTable = new RegExp(String.raw`^(?:표|table)\s*` + tableNumber + "$", "iu");
const tableTarget = String.raw`(?:(?<![가-힣])표|\btables?)\s*(?:` + tableNumber + String.raw`\s*)?(?:들)?`;
const requestEnd = String.raw`\s*(?:줘요?|주세요|줄래요?|주실래요?|주시겠(?:어요|습니까)|(?:줄|주실)\s*수\s*있(?:나|어|을까|으신가)요?)?[.?!\s]*$`;
const showTable = new RegExp(tableTarget + String.raw`[만을를도]?\s*(?:좀\s*)?(?:찾아\s*(?:서\s*)?)?(?:보여|찾아|띄워|열어)` + requestEnd, "iu");
const locateTable = new RegExp(tableTarget + String.raw`의?\s*위치[만를도]?\s*(?:좀\s*)?(?:알려|보여|찾아)` + requestEnd, "iu");

const directVisual = /^\s*(?:(?:제|#)?\s*[a-z]?\d|(?:들)?(?:만|을|를|도|의|에서)?\s*(?:좀\s*)?(?:보여|찾아|띄워|열어|위치|요약|설명|읽어|비교|분석|[.?!]*$))/iu;

const quotedTitle = /「[^」]+」|『[^』]+』|《[^》]+》|〈[^〉]+〉|“[^”]+”|‘[^’]+’|"[^"]+"/gu;
const compoundTable = /(?<=[가-힣]{2})(?<![목지발대투공좌상])표/gu;
const familiarTable = /(?:가격|비교|요약|요금|일정|시간|현황|통계|집계|분류|순위|규격|단가|대조|환산)표/u;

export function questionRoute(original) {
  // Only classify the surrounding request. The complete question goes to search.
  const intent = original.replace(quotedTitle, quoted => {
    const label = quoted.slice(1, -1).trim();
    return numberedTable.test(label) ? label : "·";
  });
  const question = intent.replace(compoundTable, " 표");
  if (newGraphic.test(question) || skipGraphic.test(question)) return "text";
  if (illustration.test(question)) return "capture";
  const tableRoute = question === intent || familiarTable.test(intent) ? "capture" : "choose";
  if (locateTable.test(question)) return tableRoute;
  const noun = visualNoun.exec(question);
  if (noun) {
    // The same noun can describe a topic or an object in the document.
    const rest = question.slice(noun.index + noun[0].length);
    return directVisual.test(rest) || /^(?:please\s+)?(?:show|display|find|open)\b/iu.test(question)
      ? "capture" : "choose";
  }
  if (/설명|알려|요약(?!\s*표)|비교하|비교해|분석해|분석하|계산해/iu.test(question)) return "text";
  if (showTable.test(question)) return tableRoute;
  return /^(?:please\s+)?(?:show|display|find|open)\s+.*\btables?\b/iu.test(question) ? "capture" : "text";
}

export function setupChatRouting({
  chatTabs, chatEngine, chatView, targetScope, session, consent,
  checkedScope, filterIds, resetQuestionFilters, restoreScope, focusQuestion, renderChatHistory,
  discoveryResult, groupFound, filteredResults, documentItems, documentSelectionIds,
  documentFinderRequest, startRequest, runExtracts,
}) {
  const { chatScope, chatKey, askGuest } = consent;

  function checkDocumentCount(question, ids) {
    const count = requestedDocumentCount(question);
    const actual = ids.length || targetScope.offered.length;
    if (!count || !actual || actual === count) return true;
    targetScope.error = `질문에 나온 보고서는 ${count}개이고 현재 대상은 ${actual}개입니다. ‘검색 범위’에서 질문 대상을 확인해 주세요.`;
    status($("search-status"), targetScope.error, true);
    focusQuestion(question);
    return false;
  }

  function resultSelection(request, positions, single) {
    const { question, scope, resultOrder: order, explicitSelection, focusedId } = request;
    const found = refersToResults(question);
    const picked = /(?:선택한|선택된|고른|체크한)/u.test(question);
    const choices = order ?? (found ? [] : scope);
    const allowed = new Set(chatScope(scope));
    let ids;
    if (positions.length) {
      ids = positions.map(index => choices[index - 1]);
    } else if (single && scope.length === 1 && explicitSelection) {
      return scope;
    } else if (single && focusedId) {
      ids = [focusedId];
    } else if (single && (explicitSelection ? scope.length : (order?.length ?? allowed.size)) > 1) {
      ids = [];
    } else if (!found && (!order || explicitSelection || (picked && scope.length))) {
      return checkDocumentCount(question, scope) ? scope : null;
    } else ids = choices;
    if (!ids.length || ids.some(id => !id || !allowed.has(id) || !targetScope.names.has(id))) {
      targetScope.error = positions.length ? "해당 순서의 문서를 읽을 수 없습니다. 검색 결과와 질문 대상을 확인하세요."
        : single ? "어떤 문서인지 순번을 알려 주거나 ‘검색 범위’에서 한 문서를 선택하세요."
        : "검색 결과에서 ‘추가 질문’을 누르거나 ‘검색 범위’에서 문서를 선택하세요.";
      status($("search-status"), targetScope.error, true);
      focusQuestion(question);
      return null;
    }
    if (!positions.length && !checkDocumentCount(question, ids)) return null;
    if (ids.length > targetScope.limit) {
      status($("search-status"), "‘검색 범위’에서 질문할 보고서를 선택하세요.", true);
      focusQuestion(question);
      return null;
    }
    return ids;
  }

  // Retain the original order in this tab only. The network boundary masks IDs
  // outside the frozen consent, and local selection checks them again per request.
  function guestResultOrder(turn) {
    const result = discoveryResult(turn);
    if (result) {
      const { direct } = groupFound(filteredResults(documentItems(result.documents)), turn);
      return documentSelectionIds(direct);
    }
    return turn?.resultOrder ?? turn?.result?.reading?.target_sources;
  }

  function lastDocument(turn) {
    if (!turn || discoveryResult(turn)) return undefined;
    const ids = turn.result?.reading?.target_sources ?? turn.scope;
    return ids.length === 1 ? ids[0] : undefined;
  }

  // Both "local only" and an AI failure use the original document set and result order.
  function runLocalGuest(request, replay = false) {
    const { question, scope, resultOrder, explicitSelection, filters, summary } = request;
    const positions = summary ? [] : documentPositions(question);
    const single = !positions.length && refersToSingleDocument(question);
    const discovery = !request.capture && !request.textOnly && !summary && !positions.length && !single
      && documentSearch(question);
    if (discovery) {
      const finder = documentFinderRequest(question, scope, discovery, filters);
      return startRequest({ ...request, finder });
    }
    // An explicit image request must reach the local preview even if it ends in "요약해 줘".
    const focus = request.capture ? null : summary ? summary.focus : summaryFocus(question);
    const referencesDocuments = positions.length || single || refersToResults(question) || requestedDocumentCount(question)
      || /(?:이|그|위|해당)\s*(?:문서|보고서|자료|파일)|이\s*중에서/u.test(question);
    const ids = !summary && (focus !== null || referencesDocuments)
      ? resultSelection(request, positions, single) : scope;
    if (!ids) return;
    const narrowed = ids !== scope;
    const transient = narrowed && Boolean(positions.length || (single && request.focusedId));
    const target = { ...request, scope: ids, context: !narrowed && request.context,
      pinResults: narrowed && !replay && !transient,
      historySelection: transient ? (explicitSelection ? scope : []) : undefined,
      resultOrder: resultOrder ?? (positions.length ? scope : undefined) };
    if (narrowed) target.byFilter = false;
    if (focus !== null) {
      // A retry may carry every document as a frozen list, even without a user selection.
      const unselected = !narrowed && !summary && !explicitSelection && !request.byFilter && scope.length > 1;
      return runExtracts(unselected ? [] : ids, { question, focus, localOnly: true, target });
    }
    return startRequest(target);
  }

  async function runSearch(question, { structured = null, visualMode = false, deepMode = false, allDocuments = false,
    localOnly = false, supplement = false } = {}) {
    const tab = chatTabs.current();
    const scope = allDocuments || structured ? [] : checkedScope();
    if (!scope) {
      if (!visualMode && !supplement) focusQuestion(question);
      return;
    }
    const route = structured || visualMode || supplement || allDocuments || globalThis.AkashaStatic
      ? "text" : questionRoute(question);
    let capture = route === "capture";
    let textOnly = false;
    if (route === "choose") {
      const dialog = $("question-route");
      if (dialog.open) return;
      const key = chatKey(chatScope(scope));
      dialog.returnValue = "cancel";
      const closed = new Promise(resolve => dialog.addEventListener("close", resolve, { once: true }));
      dialog.showModal();
      await closed;
      if (tab !== chatTabs.current()) return;
      if (!["text", "capture"].includes(dialog.returnValue) || !targetScope.matches(scope)
          || key !== chatKey(chatScope(scope)) || chatView.requesting) {
        if (!$("question").value) focusQuestion(question);
        return;
      }
      capture = dialog.returnValue === "capture";
      textOnly = dialog.returnValue === "text";
    }
    const { parent, draft, previousRoute, priorContext, reuse } = previousContext(tab, {
      supplement, allDocuments, structured, matchesScope: targetScope.matches,
      canResume: Boolean(chatEngine?.activateConversation || chatView.serverContextTab === tab),
    });
    if (session.guest && !visualMode && !structured && !allDocuments) {
      const origin = !parent || parent === tab.documentRouteReset ? null : draft ? parent : chatView.displayedChatTurn;
      const request = { question, scope, context: priorContext, fromButton: supplement, textOnly,
        resultOrder: guestResultOrder(origin), focusedId: lastDocument(origin), explicitSelection: Boolean(targetScope.chosen.size),
        byFilter: targetScope.filtered() && !targetScope.chosen.size, limit: Number($("limit").value) };
      const local = () => runLocalGuest({ ...request, readerMode: false });
      if (capture) {
        return runLocalGuest({ ...request, readerMode: false, capture: true });
      }
      // Send the original question before applying document-discovery, count or summary rules.
      return session.provider && !localOnly ? askGuest(request, local) : local();
    }
    if (capture) {
      return startRequest({ question, scope, readerMode: false, capture: true, context: priorContext,
        previousRoute, limit: Number($("limit").value) });
    }
    const withReader = !session.guest && !visualMode && !structured && session.reader.attached && session.answerKind === "ai";
    const continuingDocument = previousRoute?.picked && reuse && isDocumentFollowUp(question);
    const visualQuestion = visualMode || (!textOnly && !structured && !continuingDocument && chatEngine?.visualIntent?.(question));
    const discovery = documentSearch(question);
    const automatic = !session.guest && !structured && !textOnly && !visualQuestion && !scope.length && targetScope.offered.length > 1
      && Boolean(chatEngine || withReader || previousRoute || discovery);
    return startRequest({ question, scope, structured, visualMode, deepMode, visualQuestion, automatic, textOnly,
      previousRoute, context: priorContext, readerMode: session.reader.attached ? withReader : null, limit: Number($("limit").value) });
  }

  function retryQuestion(request, { retrying = true, localOnly = false } = {}) {
    // Replay the original operation, without reparsing the text against a newer result or selection.
    const ids = request.sharedIds ?? request.scope;
    if (session.guest && (ids.some(id => !targetScope.names.has(id)) ||
        (targetScope.filtered() && (!ids.length || filterIds(ids).length !== ids.length)))) {
      targetScope.error = "이전 질문의 문서를 모두 사용할 수 없습니다. ‘검색 범위’에서 문서와 조건을 확인하세요.";
      return status($("search-status"), targetScope.error, true);
    }
    const retry = { ...request, retry: retrying, pinResults: false };
    if (!request.shareWith) return void startRequest(retry);
    if (!request.scope.length && chatKey(ids) !== chatKey(chatScope())) retry.scope = ids;
    const local = () => runLocalGuest({
      question: request.question, scope: ids, limit: request.limit, filters: request.filters,
      byFilter: request.byFilter, retry: retrying, readerMode: false, context: false,
      summary: request.summary, explicitSelection: request.explicitSelection, resultOrder: request.resultOrder,
      focusedId: request.focusedId, textOnly: request.textOnly,
    }, true);
    return localOnly ? local() : askGuest(retry, local);
  }

  function regenerateAnswer(repeat) {
    if (chatView.requesting) return;
    const { scope, shareWith } = repeat;
    if (scope.some(id => !targetScope.names.has(id)) || (shareWith && shareWith !== session.provider)) {
      status($("search-status"), "이전 질문의 문서나 연결을 사용할 수 없습니다. 검색 대상을 확인해 주세요.", true);
      return;
    }
    if (shareWith) {
      // The consent dialog and local fallback use the same frozen documents. Neither
      // changes a separate draft or its selection, including on Escape.
      const allShared = !targetScope.chosen.size && !targetScope.filtered() && chatKey(scope) === chatKey(chatScope());
      return retryQuestion({ ...repeat, scope: allShared ? [] : scope, sharedIds: scope, fromButton: true }, { retrying: false });
    }
    if (!targetScope.matches(scope)) {
      if (!scope.length && targetScope.filtered()) resetQuestionFilters();
      restoreScope(scope);
      renderChatHistory();
    }
    return startRequest({ ...repeat });
  }

  function readText(repeat, { localOnly }) {
    if (chatView.requesting || !checkedScope()) return;
    if (!targetScope.matches(repeat.scope)) {
      return status($("search-status"), "질문 당시의 검색 범위를 다시 선택하세요.", true);
    }
    // Keep a local retry local even if a provider was connected after the button appeared.
    if (localOnly) {
      const { question, scope, limit, context } = repeat;
      return startRequest({ question, scope, limit, context, fromButton: true, textOnly: true, readerMode: false });
    }
    // An explicit second request uses the original wording, without splitting or sending the capture.
    const request = { ...repeat, fromButton: true, capture: false, textOnly: true, readerMode: true };
    if (!session.guest) return startRequest(request);
    if (session.provider) return askGuest(request, () =>
      status($("search-status"), "그림은 이 기기에서 확인할 수 있습니다. 본문 답변은 요청하지 않았습니다."));
  }

  return { runSearch, runLocalGuest, retryQuestion, regenerateAnswer, readText };
}
