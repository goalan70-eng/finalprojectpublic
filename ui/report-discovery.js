import { AXES } from "./document-filters.js";
import { documentSearch } from "./document-routing.js";
import { $, el, locationLabel, status } from "./dom.js";
import { groupPassages, passageCopy, passageNodes } from "./reading-view.js";

// ---- Document lists (design 2026-12-09 document finder §7) ------------------------------------------------------
// The chatbot's document-list answer and the model-free 자료 찾기 share one card: title, the document's tags as chips,
// then why it is listed (the AI's reason, the matched tags, or the tags it was left out for) and its pages. Every
// server string goes in as text.

const strings = (values) => (Array.isArray(values) ? values.filter(value => typeof value === "string") : []);

// Well-formed entries only; each page carries its document's id and title so it opens and is checked like a quote.
export function normalizeDocumentItems(raw, titleOf) {
  return (Array.isArray(raw) ? raw : []).filter(item => item && typeof item.document_id === "string").map(item => {
    const label = typeof item.label === "string" && item.label ? item.label : titleOf(item);
    const pages = (Array.isArray(item.pages) ? item.pages : []).filter(page => page && typeof page.citation_url === "string"
      && typeof page.version === "string" && typeof page.evidence_id === "string")
      .map(page => ({ ...page, document_id: item.document_id, label }));
    return { document_id: item.document_id, source_id: typeof item.source_id === "string" ? item.source_id : null,
      label, reason: typeof item.reason === "string" ? item.reason : "", tags: item.tags, pages,
      matched: strings(item.matched), names: strings(item.names) };
  });
}

export function setupReportDiscovery({
  session, selection, composer, viewer, digest, references, startRequest, askGuest, showNoSearchMatch, MAX_DIGEST, summaryLimit,
}) {
  const { chatTabs } = session;
  const { titleOf, openReadingQuote, opens, excerptView } = viewer;
  const { digestHeading, digestButton } = digest;
  const { filterIds, restoreScope, clearScopeError, checkedScope, questionScope, finderFilters } = selection;
  const { saveDraft, setQuestion, focusQuestion, renderChatHistory } = composer;
  const documentItems = raw => normalizeDocumentItems(raw, titleOf);

  // The server's chips: axis -> [name, ...], shown in the scope chips' axis order.
  function documentChips(tags) {
    const axes = tags && typeof tags === "object" ? tags : {};
    return AXES.flatMap(([axis]) => strings(axes[axis]).map(name => el("span", { class: "tag" }, name)));
  }

  function documentCard(item, detail, { excerpts = false, doubtful = false } = {}) {
    const chips = documentChips(item.tags);
    return el("li", { class: "document-card", "data-document": item.document_id },
      el("h3", {}, item.label,
        session.guestWorkspace && excerpts && item.source_id && selection.names.has(item.source_id)
          ? el("button", { type: "button", class: "secondary icon-button chat-action ask-one-document",
            "data-icon": "ak-follow-up", "aria-label": item.label + " 문서로 추가 질문", title: "이 문서로 추가 질문",
            onclick: () => useQuestionDocuments([item.source_id]) }) : null,
        doubtful ? el("span", { class: "doubtful", title: "빼기로 한 태그가 붙어 있지만 내용이 달라 남겼습니다. 원문을 확인하세요." },
          "확인 필요") : null),
      chips.length ? el("p", { class: "document-tags" }, ...chips) : null,
      detail,
      item.pages.length ? el("ul", { class: "document-pages" }, ...item.pages.map(page => el("li", {},
        excerpts && typeof page.excerpt === "string" && page.excerpt ? excerptView(page.excerpt) : null,
        el("span", { class: "document-page-tools" },
          opens(el("button", { type: "button", class: "link document-page", "aria-controls": "viewer-panel",
            onclick: () => openReadingQuote(page) }, `${locationLabel(page.locator)} 원문 보기`), page),
          excerpts && page.excerpt ? passageCopy(page, item.label, locationLabel(page.locator), page.excerpt) : null)))) : null);
  }

  // "'연료전지' 태그로 뺀 자료 N건 · 뺀 자료 보기": the counts are the server's true counts; the cards (ten at most)
  // unfold below with the tags they were left out for.
  function excludedBlock(left, counts, options = {}) {
    const named = Object.entries(counts && typeof counts === "object" ? counts : {})
      .filter(([, number]) => Number.isInteger(number) && number > 0);
    if (!named.length && !left.length) return null;
    const line = named.map(([name, number]) => `'${name}' 태그로 뺀 자료 ${number}건`).join(" · ") || `뺀 자료 ${left.length}건`;
    if (!left.length) return el("p", { class: "note excluded-line" }, line);
    // The largest single count: a document left out for two tags is counted under both, so the sum overstates.
    const most = Math.max(0, ...named.map(([, number]) => number));
    const list = el("ul", { class: "excluded-list", hidden: "" }, ...left.map(item => documentCard(item,
      el("p", { class: "document-excluded" }, `뺀 태그: ${item.names.join(", ") || "이름 없음"}`), options)));
    const toggle = el("button", { type: "button", class: "link", "aria-expanded": "false" }, "뺀 자료 보기");
    toggle.addEventListener("click", () => {
      list.hidden = !list.hidden;
      toggle.setAttribute("aria-expanded", String(!list.hidden));
      toggle.textContent = list.hidden ? "뺀 자료 보기" : "뺀 자료 접기";
    });
    return el("div", { class: "excluded" }, el("p", { class: "note excluded-line" }, `${line} · `, toggle),
      // The server sends ten at most.
      most > left.length ? el("p", { class: "note excluded-cut" }, `뺀 자료는 ${left.length}건까지만 보입니다.`) : null,
      list);
  }

  // Pin precisely the offered documents, preserving the draft and waiting for the user's next question.
  function useQuestionDocuments(ids, action = null) {
    const unique = filterIds([...new Set(ids)]);
    if (!unique.length || unique.length > selection.limit || unique.some(id => !selection.names.has(id))) {
      status($("search-status"), "질문할 문서를 ‘검색 범위’에서 다시 선택하세요.", true);
      return;
    }
    if (action && editingComparison()) return focusQuestion();
    if (action) {
      saveDraft();
      setQuestion("");
    }
    chatTabs.current().draftContext = null;
    restoreScope(unique);
    clearScopeError();
    renderChatHistory();
    if (action) action(unique);
    else focusQuestion();
  }

  function documentSelectionIds(items) {
    // Local discovery returns citation document IDs, while the finder also supplies selection IDs.
    const available = new Map(selection.offered.map(source => [source.documentId, source.id]));
    return [...new Set(items.map(item => item.source_id ?? available.get(item.document_id)))];
  }

  function askWithButton(items) {
    const ids = documentSelectionIds(items);
    const label = ids.length === 1 ? "이 문서로 추가 질문" : ids.length + "개 문서로 추가 질문";
    return el("button", { type: "button", class: "secondary ask-with-documents", "data-icon": "ak-follow-up",
      onclick: () => useQuestionDocuments(ids) }, label);
  }

  function documentAnswer(listing, left, counts) {
    return el("div", { class: "document-answer" },
      listing.length ? el("ul", { class: "document-list", "aria-label": "추천 자료" }, ...listing.map(item =>
        documentCard(item, el("p", { class: "document-reason" }, item.reason)))) : null,
      excludedBlock(left, counts),
      listing.length ? askWithButton(listing) : null,
      listing.length ? digestButton(listing) : null);
  }

  // ---- 자료 찾기 (보고서 검색, no model) ----------------------------------------------------------------------------

  // Keep the full question for history, but don't rank documents for "찾아주세요" or "보고서".
  function documentFinderRequest(question, scope, discovery = documentSearch(question), filters = finderFilters()) {
    const body = { question: discovery?.subject || question };
    if (scope.length) body.sources = scope;
    return { body, limit: discovery?.limit, ...filters };
  }

  function clearFound() {
    references.found = [];
    $("documents-section").hidden = true;
    $("documents-body").replaceChildren();
  }

  // An emptied box means the question whose answer is on screen.
  function runFind(question = $("question").value.trim() || ($("asked-question").querySelector(".question-text")?.textContent || ""), finder = null) {
    if (!question) {
      focusQuestion();
      return status($("search-status"), "찾을 용어나 질문을 입력하세요.", true);
    }
    if (!finder) {
      const scope = checkedScope();
      if (!scope) return;
      finder = documentFinderRequest(question, scope, session.guestWorkspace ? documentSearch(question) : null);
    }
    if ($("question").value.trim() === question) setQuestion("");
    return startRequest({ question, scope: finder.body.sources ?? [], finder });
  }

  // Keep the default follow-up scope identical to the primary results shown on screen.
  function groupFound(listing, turn) {
    const direct = [], similar = [];
    for (const item of listing) {
      const candidate = session.guestWorkspace && turn.finder && item.reason === "의미 유사";
      (candidate ? similar : direct).push(item);
    }
    return { direct, similar };
  }

  function discoveryResult(turn) {
    if (turn?.finder) return turn.result;
    return turn?.result?.reading?.status === "documents" ? turn.result.reading : null;
  }

  function filteredResults(items) {
    if (!session.guestWorkspace || !selection.hasFilters()) return items;
    const allowed = new Set(selection.filtered().map(source => source.documentId));
    return items.filter(item => allowed.has(item.document_id));
  }

  // Keep history intact. Rebuild the visible cards and all their actions together
  // when a filter or a tag edit changes which of these results can still be used.
  function refreshFound() {
    const turn = session.displayedTurn;
    const result = session.guestWorkspace && discoveryResult(turn);
    if (!result) return;
    showFound(result, documentItems(result.documents), documentItems(result.excluded), turn, true);
  }

  function documentSelection(items) {
    const ids = documentSelectionIds(items);
    return el("div", { class: "document-selection" },
      askWithButton(items),
      el("button", { type: "button", class: "secondary digest-documents", "data-icon": "ak-summary",
        ...(ids.length > MAX_DIGEST ? { disabled: "", title: summaryLimit } : {}),
        onclick: () => void runExtracts(ids, { resultSummary: true }) },
        ids.length > MAX_DIGEST ? `전체 요약 (최대 ${MAX_DIGEST}개)` : ids.length === 1 ? "이 문서 요약" : `${ids.length}개 전체 요약`),
      ids.length > 1 ? el("button", { type: "button", class: "secondary icon-button chat-action compare-documents",
        "aria-label": "찾은 보고서 비교", "data-icon": "ak-compare",
        onclick: () => useQuestionDocuments(ids, compareDocuments) }) : null);
  }

  function showFound(result, listing, left, turn, refreshing = false) {
    const total = listing.length;
    listing = filteredResults(listing);
    left = filteredResults(left);
    const unapplied = strings(result.unknown);
    const key = JSON.stringify([listing.map(item => item.document_id), left.map(item => item.document_id), unapplied]);
    const body = $("documents-body");
    if (refreshing && body.dataset.shown === key) return;
    body.dataset.shown = key;
    const filteredOut = total - listing.length;
    const { direct, similar } = groupFound(listing, turn);
    $("documents-title").textContent = filteredOut && !listing.length ? "현재 필터에 맞는 검색 결과가 없습니다"
      : !session.guestWorkspace || !listing.length ? "찾은 자료"
      : direct.length ? `찾은 보고서 ${direct.length}개` : "검색어와 일치하는 보고서가 없습니다";
    const doubtful = new Map((Array.isArray(result.doubtful) ? result.doubtful : [])
      .filter(entry => entry && typeof entry.document_id === "string").map(entry => [entry.document_id, strings(entry.names)]));
    const unsure = new Map();
    for (const names of doubtful.values()) for (const name of new Set(names)) unsure.set(name, (unsure.get(name) || 0) + 1);
    const count = (value) => (Number.isInteger(value) && value > 0 ? value : 0);
    const notes = [
      filteredOut ? `현재 필터로 보고서 ${filteredOut}개를 제외했습니다.` : "",
      count(result.removed) ? `조건으로 뺀 자료 ${result.removed}건` : "",
      count(result.kept_untagged) ? `태그가 없어 남긴 자료 ${result.kept_untagged}건` : "",
      ...[...unsure].map(([name, number]) => `'${name}' 태그가 있지만 내용이 달라 남긴 자료 ${number}건`),
      unapplied.length ? `‘${unapplied.join("’, ‘")}’ 조건을 적용하지 못했습니다. 문서에 쓰인 표현이나 등록한 별칭으로 다시 찾아보세요.` : "",
      !session.guestWorkspace && result.meaning === false ? "뜻으로 찾기가 꺼져 있어 낱말과 태그로만 찾았습니다." : "",
    ].filter(Boolean);
    // The sentence about hidden numbers is the same on every masked excerpt: said once.
    const notices = [...new Set([...listing, ...left].flatMap(item => item.pages)
      .map(page => page.excerpt_notice).filter(text => typeof text === "string" && text))];
    const cards = (items, label) => el("ul", { class: "document-list", "aria-label": label }, ...items.map(item =>
      documentCard(item, el("p", { class: "document-matched" },
        session.guestWorkspace ? [item.reason, ...item.matched].filter(Boolean).join(" · ")
          : item.matched.length ? `맞은 태그: ${item.matched.join(", ")}` : "맞은 태그 없음 (내용으로 찾음)"),
      { excerpts: true, doubtful: doubtful.has(item.document_id) })));
    $("documents-body").replaceChildren(...[
      direct.length && session.guestWorkspace ? documentSelection(direct) : null,
      notes.length ? el("p", { class: "note finder-notes" }, notes.join(" · ")) : null,
      ...notices.map(text => el("p", { class: "note excerpt-notice" }, text)),
      direct.length ? cards(direct, "찾은 자료") : null,
      similar.length ? el("details", { class: "similar-documents", ...(!direct.length ? { open: "" } : {}) },
        el("summary", {}, `의미가 비슷한 보고서 ${similar.length}개`),
        el("p", { class: "note" }, "아래 문서는 직접 선택할 때만 질문에 포함됩니다."),
        cards(similar, "의미가 비슷한 보고서")) : null,
      excludedBlock(left, result.excluded_counts, { excerpts: !session.guestWorkspace }),
      listing.length && !session.guestWorkspace ? askWithButton(listing) : null,
      listing.length && !session.guestWorkspace ? digestButton(listing) : null,
      listing.length ? el("p", { class: "note" }, "근거 쪽을 열어 내용을 확인하세요.") : null,
    ].filter(Boolean));
    $("documents-section").hidden = !$("documents-body").childElementCount;
    if (!total) showNoSearchMatch(turn);
    status($("search-status"), similar.length ? `일치 ${direct.length}개 · 의미 유사 ${similar.length}개`
      : listing.length ? `자료 ${listing.length}건을 찾았습니다.` : "");
  }

  const summaryAction = "선택한 문서 요약";
  function runExtracts(scope, { question = summaryAction, focus = "", localOnly = false,
    resultSummary = false, target = {} } = {}) {
    const ids = filterIds(scope.length ? scope : selection.offered.length === 1 ? [selection.offered[0].id] : []);
    if (ids.some(id => !selection.names.has(id))) {
      status($("search-status"), "요약할 문서를 ‘검색 범위’에서 다시 선택하세요.", true);
      return;
    }
    if (!ids.length || ids.length > MAX_DIGEST) {
      const error = ids.length ? summaryLimit : "요약할 문서를 ‘검색 범위’에서 선택하세요.";
      selection.setError(error);
      status($("search-status"), error, true);
      if (!$("question").value && question !== summaryAction) focusQuestion(question);
      return;
    }
    const selected = { ...target, scope: ids, resultSummary, resultOrder: resultSummary ? ids : target.resultOrder };
    const local = () => startRequest({ question, ...selected, extract: true, focus });
    if (!session.guestChat || localOnly) return local();
    const fromButton = question === summaryAction;
    return askGuest({ question: fromButton ? "선택한 보고서를 각각 근거와 함께 요약해 줘." : question,
      ...selected, summary: { focus }, context: false, fromButton }, local);
  }

  function showExtracts(turn) {
    const items = documentItems(turn.result.documents);
    references.digest = turn.references;
    $("digest-title").textContent = `문서 ${items.length}개 요약 · 원문 발췌`;
    $("digest-list").replaceChildren(...items.map(item => {
      const notes = new Set(item.pages.map(page => page.excerpt_notice).filter(Boolean));
      return el("li", { class: "digest-card", "data-document": item.document_id },
        digestHeading(item),
        item.pages.length ? el("ul", { class: "extract-passages" }, ...groupPassages(item.pages).map(page =>
          el("li", {}, el("span", { class: "extract-text" }, ...passageNodes(page, page.excerpt)), " ",
            el("span", { class: "document-page-tools" },
              opens(el("button", { type: "button", class: "link", "aria-controls": "viewer-panel",
                onclick: () => openReadingQuote(page) }, `${locationLabel(page.locator)} 원문 보기`), page),
              passageCopy(page, item.label, locationLabel(page.locator), page.excerpt)))))
          : el("p", { class: "note" }, "요청에 맞는 문장을 찾지 못했습니다. 검색 범위와 원문을 확인하세요."),
        ...[...notes].map(note => el("p", { class: "note" }, note)));
    }));
    $("digest-section").hidden = false;
    const hits = items.filter(item => item.pages.length).length;
    status($("search-status"), hits === items.length ? "" : `문서 ${items.length}개 중 ${hits}개에서 문장을 발췌했습니다.`);
  }

  function summarizeSelection() {
    const ids = checkedScope();
    if (!ids) return;
    if (!ids.length && selection.offered.length !== 1) return;
    const targets = ids.length ? ids : [selection.offered[0].id];
    if (session.guestWorkspace) void runExtracts(targets);
    else void digest.runDigest(targets);
  }
  $("scope-extract").addEventListener("click", () => {
    selection.panel.hidePopover();
    const ids = checkedScope();
    if (ids?.length) void runExtracts(ids);
  });

  function editingComparison() {
    return chatTabs.current().comparing && $("question").value.trim();
  }

  function compareDocuments(ids) {
    if (ids.length < 2) return;
    selection.panel.hidePopover();
    if (editingComparison()) return focusQuestion();
    focusQuestion("선택한 보고서의 공통점과 차이점을 항목별로 표로 비교해 줘. 각 항목에 출처와 단위도 표시해 줘.");
    chatTabs.current().comparing = true;
  }

  $("scope-compare").addEventListener("click", () => compareDocuments(questionScope()));

  return {
    askWithButton, clearFound, discoveryResult, documentAnswer, documentFinderRequest, documentItems,
    documentSelectionIds, filteredResults, groupFound, refreshFound, runExtracts, runFind, showExtracts,
    showFound, useQuestionDocuments, summarizeSelection,
  };
}
