import { errorMessage, findNavigation, gradeEra } from "./api.js";
import { $, el, status } from "./dom.js";
import { chipValue, filterCount, formatLabel, matchesFilters, registrationPhase, sourceOrder, tagName } from "./document-filters.js";
import { setupDocumentList } from "./document-list.js";

export function setupDocumentLibrary({
  catalog, filters, selection, permissions, viewer, filterTopics, refreshFilterPicker, onRendered,
}) {
  const { sources, isAvailable, isHistorical, checkSources, currentSource, titles } = catalog;
  const { updateDeleteTools, syncDeleteSelection } = selection;
  let lastUploadId = null;
  const list = setupDocumentList({
    sources, permissions, selection, filterTopics, sourceSearchPage, moveSourceMatch, ...viewer,
    onTopic(key) {
      filters.library.topics = new Set([key]);
      renderLibraryView();
    },
  });

  function refresh(visible) {
    // Only repeat an active library search when its searchable inputs change.
    const revision = sourceFilter.value.trim() ? libraryRevision() : "";
    if (revision !== searchedRevision) updateSourceSearch(120);
    else renderLibraryView(visible);
  }

  function prune(versions) {
    for (const [id, page] of sourceSearchPages) {
      if (!currentSource(versions, page)) sourceSearchPages.delete(id);
    }
  }

  // Browsing the library must not refresh chat results or alter a pending question.
  function renderLibraryView(visible = isAvailable() ? [...sources.values()] : []) {
    const available = isAvailable();
    if (available) visible = selection.libraryRows(visible);
    const counted = visible.filter(source => source.state !== "failed");
    updateDeleteTools(counted);
    updateSourceFacets(visible, isHistorical);
    const listed = listedSources(visible, isHistorical);
    const failuresOnly = sourceStateFilter.value === "failed";
    if (available && (!sources.has(lastUploadId) || listed.some(source => source.id === lastUploadId))) lastUploadId = null;
    const hiddenUpload = $("hidden-upload");
    hiddenUpload.hidden = !available || !lastUploadId || Boolean(sourceSearchRequest)
      || sourceSearchStatus.classList.contains("error") || sources.get(lastUploadId)?.indexing?.state === "indexing";
    hiddenUpload.textContent = hiddenUpload.hidden ? "" : "등록한 문서가 현재 목록 조건에 맞지 않습니다.";
    list.renderLibrary(listed, {
      isHistorical, differences: titles(), sorted: Boolean(sourceSort.key),
      filtering: Boolean(sourceFilter.value.trim() || sourceStateFilter.value || filterCount(filters.library)),
    });
    if (visible.length && !listed.length && !sourceSearchRequest && !sourceSearchStatus.classList.contains("error")) {
      $("register-list").append(el("p", { class: "note list-note" },
        failuresOnly ? "일치하는 항목이 없습니다." : "일치하는 문서가 없습니다."));
    }
    syncDeleteSelection();
    // The line under the list explains the state marks: shown only while a row has one (2026-12-10).
    $("state-note").hidden = !listed.some(source => source.state !== "ready" && source.state !== "failed");
    const listedCount = failuresOnly ? listed.length : listed.filter(source => source.state !== "failed").length;
    const failureSummary = failuresOnly ? `등록 실패 ${listedCount}건` : "";
    summarizeRegistrations(counted, listedCount, available, failureSummary);
    onRendered(failureSummary || `목록 ${listedCount}개`);
  }

  // The source list shows the registration state, and the search card offers registration when nothing is searchable.
  function summarizeRegistrations(visible, listedCount, available, failureSummary) {
    const total = visible.length;
    const ready = visible.filter(source => source.state === "ready").length;
    const pending = visible.some(registrationPhase);
    const empty = available && ready === 0 && !pending;
    const summary = $("register-summary");
    summary.textContent = !available ? "상태 확인 실패"
      : failureSummary ? failureSummary
      : listedCount === total || sourceSearchRequest || sourceSearchStatus.classList.contains("error") ? `전체 ${total}건`
      : sourceFilter.value.trim() ? `검색 ${listedCount}건` : `${total}건 중 ${listedCount}건`;
    summary.title = !available ? "등록 상태를 확인하지 못했습니다. ‘문서 추가’에서 안내를 확인하세요."
      : ready < total || pending ? `${ready}건 검색 가능${pending ? " · 등록 중" : ""}` : "";
    summary.classList.toggle("attention", !available);
    // What to do is said once, where the answers would be (in place of the invitation and its example questions).
    $("register-first").hidden = !empty;
    $("preparing-documents").hidden = !available || ready > 0 || !pending;
    $("chat-invite").hidden = !ready;
    $("composer").toggleAttribute("data-no-documents", !ready);
  }

  // ---- Search the library and sort its rows ----------------------------------------------------------------------

  const SOURCE_FILTER_STATES = {
    ready: "검색 가능", pending: "등록 중", historical: "이전 판본", empty: "미등록·조회 불가",
    unknown: "상태 확인 필요", failed: "등록 실패", denied: "접근 불가",
  };
  const STATE_ORDER = Object.keys(SOURCE_FILTER_STATES);
  let sourceSort = { key: "", direction: "" };
  const sortSelect = $("source-sort");
  const sourceFilter = $("source-filter");
  const sourceFacets = [$("source-topic-filter"), $("source-type-filter"), $("source-format-filter"), $("source-state-filter")];
  const [sourceTopicFilter, sourceTypeFilter, sourceFormatFilter, sourceStateFilter] = sourceFacets;
  const sourceFacetPopover = $("source-facets");
  const sourceFacetTrigger = $("source-filter-open");
  // The same popover is available even when the library is collapsed.
  document.body.append(sourceFacetPopover);
  const sourceSearchStatus = $("source-search-status");
  const sourceSearchPages = new Map();
  let sourceSearchRequest = null;
  let sourceSearchTimer;
  let composingSourceFilter = false;
  let searchedRevision = "";
  let searchedQuestion = "";

  function searchStatus(message, error = false) {
    const busy = Boolean(message && !error && sourceSearchRequest);
    if (busy) $("source-search").setAttribute("aria-busy", "true");
    else $("source-search").removeAttribute("aria-busy");
    sourceSearchStatus.classList.toggle("visually-hidden", busy);
    status(sourceSearchStatus, message, error);
  }

  // Only defer the search result redraw. Revocations and source changes still render immediately.
  let rowPointer = null;
  let redrawAfterPress = false;
  $("register-list").addEventListener("pointerdown", event => {
    if (event.isPrimary && event.button === 0 && event.target.closest("li[data-source]")) rowPointer = event.pointerId;
  }, true);
  function finishRowPress(event) {
    if (rowPointer === null || (event.pointerId != null && event.pointerId !== rowPointer)) return;
    rowPointer = null;
    if (!redrawAfterPress) return;
    // Let the native click reach the pressed row before replacing it with the highlighted result.
    requestAnimationFrame(() => {
      if (rowPointer !== null || !redrawAfterPress) return;
      redrawAfterPress = false;
      renderLibraryView();
    });
  }
  for (const type of ["pointerup", "pointercancel", "dragend", "blur"]) {
    window.addEventListener(type, finishRowPress);
  }

  function libraryRevision() {
    if (!isAvailable()) return "";
    return JSON.stringify([...sources.values()].filter(source => source.state === "ready").map(source => {
      const version = catalog.versions?.get(source.documentId);
      return [source.id, source.documentId, version?.version, version?.current,
        source.indexing?.state, source.indexing?.searchable_pages, source.semantic?.state];
    }));
  }

  function sourceSearchPage(source) {
    const hit = sourceSearchPages.get(source.documentId);
    return hit && source.state === "ready" && catalog.versions && currentSource(catalog.versions, hit) ? hit : null;
  }

  const librarySourceState = (source, isHistorical) => isHistorical(source) ? "historical" : source.state;

  function setSourceFacet(field, label, options) {
    const entries = [["", label], ...options];
    if (entries.length === field.options.length && entries.every(([value, text], index) =>
      field.options[index].value === value && field.options[index].text === text)) return;
    const previous = field.value;
    field.replaceChildren(...entries.map(([value, text]) => new Option(text, value)));
    field.value = entries.some(([value]) => value === previous) ? previous : "";
  }

  function fillFilterFields(visible, filters) {
    const formats = [...new Set(visible.map(source => formatLabel(source.format)).filter(Boolean))].sort(sourceOrder);
    const topics = visible.map(filterTopics);
    const topicNames = [...new Set(topics.flat())].sort(sourceOrder);
    const types = new Map(visible.flatMap(source => (source.autoTags?.doc_type ?? []).map(({ value, name }) => [value, name])));
    // Keep an applied condition after its last matching report disappears. It must continue to match zero.
    if (filters.format && !formats.includes(filters.format)) formats.push(filters.format);
    if (filters.type && !types.has(filters.type)) types.set(filters.type, filters.type);
    setSourceFacet(sourceFormatFilter, "모든 형식", formats.map(name => [name, name]));
    sourceFormatFilter.value = filters.format;
    setSourceFacet(sourceTopicFilter, "모든 태그", [
      ...topicNames.map(name => [`tag:${name}`, name]), ...(topics.some(names => !names.length) ? [["none", "태그 없음"]] : []),
      ...[...filters.topics].filter(key => key === "none" ? !topics.some(names => !names.length) : !topicNames.includes(chipValue(key)))
        .map(key => [key, tagName(key)]),
      ...(filters.topics.size > 1 ? [["multi", `선택한 태그 ${filters.topics.size}개`]] : []),
    ]);
    sourceTopicFilter.value = filters.topics.size > 1 ? "multi" : [...filters.topics][0] || "";
    $("source-type-field").hidden = !types.size;
    setSourceFacet(sourceTypeFilter, "모든 종류", [...types].sort((a, b) => sourceOrder(a[1], b[1])));
    sourceTypeFilter.value = filters.type;
  }

  function updateSourceFacets(visible, isHistorical) {
    const states = new Set(visible.map(source => librarySourceState(source, isHistorical)));
    if (states.has("historical")) states.add("ready");
    if (visible.some(registrationPhase)) states.add("pending");
    if (!filters.draft) fillFilterFields(visible, filters.library);
    setSourceFacet(sourceStateFilter, "모든 상태", STATE_ORDER.filter(state => states.has(state))
      .map(state => [state, SOURCE_FILTER_STATES[state]]));
    const active = filterCount(filters.library) + Number(Boolean(sourceStateFilter.value));
    $("source-list-tools").hidden = !visible.length;
    if (!visible.length && !filters.draft && sourceFacetPopover.matches(":popover-open")) sourceFacetPopover.hidePopover();
    $("source-facet-count").hidden = !active;
    $("source-facet-count").textContent = active ? `${active}개` : "";
    if (!filters.draft) $("source-facet-reset").hidden = !active;
  }

  function listedSources(visible, isHistorical) {
    const words = sourceFilter.value.normalize("NFKC").trim().toLowerCase();
    const state = sourceStateFilter.value;
    const rows = visible.filter(source => {
      if (!matchesFilters(source, filters.library, filterTopics)) return false;
      if (state === "pending") {
        if (!registrationPhase(source)) return false;
      } else if (state === "ready") {
        if (source.state !== "ready") return false;
      } else if (state && librarySourceState(source, isHistorical) !== state) return false;
      if (!words || sourceSearchPage(source)) return true;
      // Let the library matcher enforce numeric boundaries even for titles (419 vs 1419).
      if (/^[+\-−]?\d/u.test(words) && source.state === "ready") return false;
      return String(source.label).normalize("NFKC").toLowerCase().includes(words);
    });
    const registrationOrder = (a, b) => a.catalogOrder - b.catalogOrder;
    const ordering = {
      recent: registrationOrder,
      references: (a, b) => (a.referenceCount ?? 0) - (b.referenceCount ?? 0),
      title: (a, b) => sourceOrder(a.label, b.label),
    };
    const compare = ordering[sourceSort.key];
    const direction = sourceSort.direction === "desc" ? -1 : 1;
    if (compare) rows.sort((a, b) => direction * compare(a, b) || registrationOrder(b, a));
    return rows;
  }

  function clearSourceSearch(nextQuestion = "") {
    composingSourceFilter = false;
    clearTimeout(sourceSearchTimer);
    sourceSearchRequest?.abort();
    sourceSearchRequest = null;
    // Keep the current rows checked while refreshing the same query. Deletion stays disabled until it settles.
    if (!nextQuestion || nextQuestion !== searchedQuestion) sourceSearchPages.clear();
    searchedQuestion = nextQuestion;
    searchedRevision = "";
    redrawAfterPress = false;
    searchStatus("");
  }

  function moveSourceMatch(source, match, step) {
    if (sourceSearchRequest || sourceSearchPage(source) !== match) return;
    const offset = (match.match_index + step + match.match_count) % match.match_count;
    sourceSearchRequest = new AbortController();
    searchStatus("일치 위치를 찾는 중…");
    const reading = viewer.viewerSource() === match ? match : null;
    void searchSourcePages(searchedQuestion, sourceSearchRequest, gradeEra.value, source, offset, reading);
  }

  async function searchSourcePages(question, controller, era, source, offset, reading = null) {
    const { signal } = controller;
    try {
      const { pages } = await findNavigation(question, signal, source ? [source.id] : [], { library: true, offset });
      const versions = await checkSources(signal);
      if (signal.aborted || era !== gradeEra.value) return;
      if (!versions) {
        searchStatus("원본 상태를 확인하지 못했습니다. 다시 검색하세요.", true);
        return;
      }
      if (source) sourceSearchPages.delete(source.documentId);
      else sourceSearchPages.clear();
      for (const page of pages) {
        if (currentSource(versions, page) && (!source || source.documentId === page.document_id)) {
          sourceSearchPages.set(page.document_id, page);
        }
      }
      // Follow only the match the user explicitly opened. A new page, tab or
      // document chosen while the search was running always takes precedence.
      if (reading && viewer.viewerSource() === reading && !$("viewer-panel").closest("[data-viewer-folded]")) {
        const next = sourceSearchPage(source);
        if (next && next.version === reading.version) void viewer.openMatch(next);
      }
      searchStatus("");
    } catch (error) {
      if (!signal.aborted && era === gradeEra.value) {
        searchStatus(`본문 검색 실패: ${errorMessage(error)}`, true);
      }
    } finally {
      if (sourceSearchRequest === controller) {
        if (era !== gradeEra.value || sourceSearchStatus.classList.contains("error")) sourceSearchPages.clear();
        if (era !== gradeEra.value) searchStatus("");
        sourceSearchRequest = null;
        if (rowPointer !== null && era === gradeEra.value && !signal.aborted) redrawAfterPress = true;
        else renderLibraryView();
      }
    }
  }

  function updateSourceSearch(delay = 0) {
    if (composingSourceFilter) return;
    const question = sourceFilter.value.normalize("NFKC").trim();
    clearSourceSearch(question);
    searchedRevision = question ? libraryRevision() : "";
    if (/[\p{L}\p{N}]/u.test(question) && isAvailable()
      && [...sources.values()].some(source => source.state === "ready")) {
      const controller = new AbortController();
      const era = gradeEra.value;
      sourceSearchRequest = controller;
      searchStatus("본문을 찾는 중…");
      if (delay) sourceSearchTimer = setTimeout(() => void searchSourcePages(question, controller, era), delay);
      else void searchSourcePages(question, controller, era);
    } else if (question && isAvailable() && !sources.size) {
      searchStatus("등록된 보고서가 없습니다.");
    }
    renderLibraryView();
  }

  // Some input methods commit the last syllable without a separate non-composing input event.
  sourceFilter.addEventListener("compositionstart", () => {
    clearSourceSearch(searchedQuestion);
    composingSourceFilter = true;
    syncDeleteSelection();
  });
  sourceFilter.addEventListener("compositionend", () => {
    if (!composingSourceFilter) return;
    composingSourceFilter = false;
    updateSourceSearch(220);
  });
  sourceFilter.addEventListener("input", event => {
    if (!event.isComposing) updateSourceSearch(220);
  });
  $("source-search").addEventListener("submit", event => {
    event.preventDefault();
    updateSourceSearch();
  });
  for (const field of sourceFacets) field.addEventListener("change", () => {
    const target = filters.draft ?? filters.library;
    if (field === sourceTopicFilter && field.value !== "multi") target.topics = new Set(field.value ? [field.value] : []);
    if (field === sourceTypeFilter) target.type = field.value;
    if (field === sourceFormatFilter) target.format = field.value;
    refreshFilterPicker();
  });

  sortSelect.addEventListener("change", () => {
    const [key, direction = ""] = sortSelect.value.split(":");
    sourceSort = { key, direction };
    sortSelect.title = key === "references" ? "이 창에서 원문을 연 횟수" : sortSelect.selectedOptions[0].text;
    renderLibraryView();
  });

  return {
    renderLibraryView, refresh, prune, clearSourceSearch, updateSourceSearch, fillFilterFields,
    sourceFilter, sourceTopicFilter, sourceStateFilter, sourceFacetPopover, sourceFacetTrigger,
    markLibraryDocument: list.markLibraryDocument, topicLinks: list.topicLinks,
    get pending() { return composingSourceFilter || Boolean(sourceSearchRequest); },
    get sortKey() { return sourceSort.key; },
    noteUpload(id) { lastUploadId = id; },
  };
}
