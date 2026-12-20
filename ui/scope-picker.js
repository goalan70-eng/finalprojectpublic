import { $, el } from "./dom.js";
import { gradeEra, topicChoicesList } from "./api.js";
import {
  AUTO_TITLE, EXCLUDABLE, MAX_EXCLUDED, activeFilters, appliedTopic, chipAxis, filterCount, formatLabel,
  makeFilters, matchesClassification, registrationPhase, reportedTopics, scopeGroups, tagName,
} from "./document-filters.js";
import { setupScopeFolders } from "./scope-folders.js";
import { tagSearchKey } from "./topic-fields.js";

export const MAX_DIGEST = 10;
export const summaryLimit = `요약은 한 번에 ${MAX_DIGEST}개까지 가능합니다.`;

export function setupScopePicker({
  catalog, session, scope, scopeChosen, library, chatTabs, filteredReports, filterTopics,
  syncBulkSelection, setBulkSelection, apply,
}) {
  const {
    fillFilterFields, renderLibraryView, sourceFacetPopover, sourceFacetTrigger, sourceStateFilter, sourceTopicFilter,
  } = library;
  let filterDraft = null;
  let draftOwner = null;
  let summarizePicked = null;
  const suspended = new WeakMap();
  let librarySummary = "목록 0개";
  const questionFacetTrigger = $("mode-toggle");

  function unapplied() {
    if (!filterDraft) return false;
    const same = (a, b) => a.size === b.size && [...a].every(value => b.has(value));
    return !same(filterDraft.checked, scopeChosen)
      || ["topics", "excluded"].some(key => !same(filterDraft[key], scope.filters[key]))
      || ["tag", "type", "format"].some(key => filterDraft[key] !== scope.filters[key]);
  }

  // A light dismissal can precede typing, submitting, or changing tabs. Never apply it implicitly.
  function syncDraftLabel() {
    $("mode-toggle").toggleAttribute("data-scope-pending", suspended.has(chatTabs.current()));
  }

  function closePicker() {
    draftOwner = null;
    sourceFacetPopover.hidePopover();
  }

  function guardSubmit() {
    const pending = suspended.get(chatTabs.current());
    if (pending) openFilterPicker(true);
    else if (!unapplied()) return false;
    const done = $("search-tags-done");
    const note = $("question-filter-note");
    if (!done.disabled || note.hidden) {
      note.hidden = false;
      note.textContent = "변경한 범위를 적용하거나 취소한 뒤 질문을 보내세요.";
    }
    (done.disabled ? $("question-filter-cancel") : done).focus();
    return true;
  }

  function positionSourceFacets() {
    if (!sourceFacetPopover.matches(":popover-open")) return;
    const anchor = (filterDraft ? $("mode-toggle") : sourceFacetTrigger).getBoundingClientRect();
    if (!anchor.width || !anchor.height) {
      sourceFacetPopover.hidePopover();
      return;
    }
    const { clientWidth, clientHeight } = document.documentElement;
    const viewport = window.visualViewport;
    const room = Math.min(clientHeight, viewport?.height ?? clientHeight);
    const topEdge = viewport?.offsetTop ?? 0;
    const inset = 12;
    sourceFacetPopover.toggleAttribute("data-compact", room <= 540);
    sourceFacetPopover.style.setProperty("--picker-room", `${Math.max(0, room - 2 * inset)}px`);
    const { offsetWidth: width, offsetHeight: height } = sourceFacetPopover;
    const gap = 10;
    const fit = (value, max) => Math.max(inset, Math.min(value, max - inset));
    const right = !filterDraft && anchor.right + gap + width + inset <= clientWidth;
    const above = !right && anchor.bottom + gap + height + inset > clientHeight && anchor.top > clientHeight - anchor.bottom;
    const idealTop = right ? anchor.top - 8 : above ? anchor.top - height - gap : anchor.bottom + gap;
    const top = topEdge + fit(idealTop - topEdge, room - height);
    const left = fit(right ? anchor.right + gap : anchor.right - width, clientWidth - width);
    const tip = right ? anchor.top + anchor.height / 2 - top : anchor.left + anchor.width / 2 - left;
    sourceFacetPopover.dataset.side = right ? "right" : above ? "above" : "below";
    sourceFacetPopover.style.top = `${top}px`;
    sourceFacetPopover.style.left = `${left}px`;
    sourceFacetPopover.style.setProperty("--facet-tip", `${Math.max(10, Math.min(tip, (right ? height : width) - 10))}px`);
  }
  function openFilterPicker(question, { query = "", summarize = null } = {}) {
    if (question) {
      summarizePicked = summarize;
      draftOwner = chatTabs.current();
      filterDraft = suspended.get(draftOwner) ?? {
        ...makeFilters(scope.filters), checked: new Set(scopeChosen), more: false,
      };
      // Reopen with a compact folder list, even when restoring a pending selection.
      filterDraft.selectedOnly = false;
      filterDraft.folderOpen = new Map();
      suspended.delete(draftOwner);
      syncDraftLabel();
      $("question-document-query").value = query;
      if (query) filterDraft.checked.clear();
      $("tag-query").value = "";
      renderFilterFields(scopeGroups(catalog.offered));
    }
    sourceFacetPopover.showPopover({ source: question ? questionFacetTrigger : sourceFacetTrigger });
    positionSourceFacets();
    focusPicker();
  }
  function focusPicker() {
    const target = filterDraft
      ? (filterDraft.selectedOnly ? $("picker-selected") : $("question-document-query"))
      : ($("search-tags-panel").hidden ? sourceTopicFilter : $("tag-query"));
    target.focus({ preventScroll: true });
  }
  function togglePicker(event, question) {
    event.preventDefault();
    const same = sourceFacetPopover.matches(":popover-open") && Boolean(filterDraft) === question;
    sourceFacetPopover.hidePopover();
    if (!same) openFilterPicker(question);
  }
  questionFacetTrigger.addEventListener("click", event => togglePicker(event, true));
  sourceFacetTrigger.addEventListener("click", event => togglePicker(event, false));
  $("scope-group-by").addEventListener("change", () => {
    renderDocumentPicker(filterDraft);
    positionSourceFacets();
  });
  $("pick-filters").addEventListener("click", () => {
    filterDraft.more = !filterDraft.more;
    refreshFilterPicker();
    sourceFacetPopover.querySelector(".facet-content").scrollTop = 0;
  });
  $("source-classification").addEventListener("toggle", ({ target }) => {
    if (!target.open || !sourceFacetPopover.matches(":popover-open")) return;
    const scroller = sourceFacetPopover.querySelector(".facet-content");
    const bounds = scroller.getBoundingClientRect();
    const panel = target.getBoundingClientRect();
    if (panel.bottom > bounds.bottom) {
      scroller.scrollTop += Math.min(panel.top - bounds.top, panel.bottom - bounds.bottom) + 1;
    }
  });
  sourceFacetPopover.addEventListener("beforetoggle", event => {
    const open = event.newState === "open";
    sourceFacetTrigger.setAttribute("aria-expanded", String(open && !filterDraft));
    questionFacetTrigger.setAttribute("aria-expanded", String(open && Boolean(filterDraft)));
    if (!open && filterDraft) {
      if (draftOwner && !summarizePicked && unapplied()) suspended.set(draftOwner, filterDraft);
      summarizePicked = null;
      draftOwner = null;
      filterDraft = null;
      syncDraftLabel();
      $("question-document-list").replaceChildren();
      delete $("question-document-list").dataset.entries;
      $("question-document-query").value = "";
      fillFilterFields(catalog.visible(), scope.libraryFilters);
      renderFilterFields(scopeGroups(catalog.offered));
    }
  });
  sourceFacetPopover.addEventListener("keydown", event => {
    if (event.key !== "Escape" || event.isComposing) return;
    event.preventDefault();
    event.stopPropagation();
    if (event.target.matches("#question-document-query, #tag-query") && event.target.value) {
      event.target.value = "";
      event.target.dispatchEvent(new Event("input", { bubbles: true }));
      return;
    }
    const trigger = filterDraft ? $("mode-toggle") : sourceFacetTrigger;
    closePicker();
    trigger.focus({ preventScroll: true });
  });
  sourceFacetPopover.addEventListener("toggle", event => {
    if (event.newState === "open") {
      sourceFacetPopover.querySelector(".facet-content").scrollTop = 0;
      if (session.guest || filterDraft) void loadFilterAliases();
    } else {
      filterAliasRequest?.abort();
      $("tag-query").value = "";
      filterTagRows();
    }
  });
  const facetPositionObserver = new ResizeObserver(positionSourceFacets);
  facetPositionObserver.observe(sourceFacetPopover);
  facetPositionObserver.observe(sourceFacetTrigger);
  facetPositionObserver.observe($("mode-toggle"));
  window.addEventListener("resize", positionSourceFacets);
  window.visualViewport?.addEventListener("resize", positionSourceFacets);
  window.visualViewport?.addEventListener("scroll", positionSourceFacets);
  document.addEventListener("scroll", positionSourceFacets, true);
  $("source-facet-reset").addEventListener("click", () => {
    if (filterDraft) {
      filterDraft.checked.clear();
      Object.assign(filterDraft, makeFilters(), { selectedOnly: false });
    } else {
      sourceStateFilter.value = "";
      scope.libraryFilters = makeFilters();
    }
    refreshFilterPicker();
    $("tag-query").value = "";
    filterTagRows();
    focusPicker();
  });

  // Filter names locally. Resolving an alias must never apply a tag or send the typed text.
  let filterAliasRequest;
  let filterAliases = new Map();

  async function loadFilterAliases() {
    filterAliases.clear();
    if (!session.topicMatches) return;
    filterAliasRequest?.abort();
    const era = gradeEra.value;
    const request = new AbortController();
    filterAliasRequest = request;
    try {
      const choices = await topicChoicesList(request.signal);
      if (request.signal.aborted || era !== gradeEra.value) return;
      const used = new Map(catalog.offered.flatMap(source => (source.autoTags?.topic || [])
        .filter(appliedTopic).map(tag => [tag.value, tag.name])));
      for (const { id, aliases } of choices) {
        if (!used.has(id) || !Array.isArray(aliases)) continue;
        filterAliases.set("tag:" + used.get(id), aliases.filter(value => typeof value === "string"));
      }
      filterTagRows();
      if (filterDraft && $("question-document-query").value) renderDocumentPicker(filterDraft);
    } catch {
      if (!request.signal.aborted && era === gradeEra.value) $("tag-query").placeholder = "태그 이름 검색";
    }
  }

  function filterTagRows() {
    const query = tagSearchKey($("tag-query").value);
    const rows = $("search-tags-items").children;
    let hits = 0;
    for (const row of rows) {
      const key = row.querySelector("input").value;
      const direct = tagSearchKey(tagName(key)).includes(query);
      const alias = !direct && filterAliases.get(key)?.find(text => tagSearchKey(text).includes(query));
      row.hidden = !direct && !alias;
      row.querySelector(".tag-alias").textContent = alias ? " · " + alias : "";
      if (!row.hidden) hits++;
    }
    const empty = $("tag-query-empty");
    empty.hidden = Boolean(hits);
    empty.textContent = rows.length ? "일치하는 태그가 없습니다." : "사용할 수 있는 태그가 없습니다.";
  }
  $("tag-query").addEventListener("input", () => {
    $("search-tags-items").scrollTop = 0;
    filterTagRows();
  });

  function renderActiveTags(groups) {
    const bar = $("source-active-tags");
    const filters = activeFilters(scope.libraryFilters, groups);
    bar.hidden = !filters.length;
    const controls = filters.slice(0, 2).map(({ name, remove }, index) => el("button", {
      type: "button", class: "secondary active-topic", "aria-label": name + " 필터 해제", title: name + " 필터 해제",
      onclick: () => {
        remove();
        renderLibraryView();
        (bar.children[index] || bar.lastElementChild || sourceFacetTrigger).focus({ preventScroll: true });
      },
    }, el("span", {}, name), el("span", { "data-icon": "x", "aria-hidden": "true" })));
    if (filters.length > 1) controls.push(el("button", {
      type: "button", class: "secondary active-topic-more", "aria-label": "적용한 필터 전체 보기",
      title: filters.map(item => item.name).join(" · "), onclick: () => sourceFacetTrigger.click(),
    }, el("span", { class: "count-narrow" }, "+" + (filters.length - 1)),
    filters.length > 2 ? el("span", { class: "count-wide" }, "+" + (filters.length - 2)) : null));
    bar.replaceChildren(...controls);
  }

  function refreshFilterPicker() {
    if (filterDraft) renderFilterFields(scopeGroups(catalog.offered));
    else renderLibraryView();
  }

  function renderFilterFields(groups) {
    const draft = filterDraft;
    const filters = draft ?? scope.libraryFilters;
    const multi = session.guest || Boolean(draft);
    sourceFacetPopover.toggleAttribute("data-question", Boolean(draft));
    sourceFacetPopover.toggleAttribute("data-direct", Boolean(draft && !draft.more));
    $("source-facet-title").textContent = summarizePicked ? "어떤 문서를 요약해 드릴까요?" : draft ? "검색 범위" : "목록 필터";
    $("ask-options").hidden = $("question-documents").hidden = !draft;
    $("scope-conditions").hidden = Boolean(draft && !draft.more);
    $("pick-filters").setAttribute("aria-expanded", String(Boolean(draft?.more)));
    $("question-filter-cancel").hidden = !draft;
    $("source-state-field").hidden = Boolean(draft);
    $("source-topic-field").hidden = multi;
    $("search-tags-panel").hidden = !multi;
    $("source-classification").hidden = !groups.length;
    const reset = $("source-facet-reset");
    reset.textContent = "모두 해제";
    reset.hidden = !filterCount(filters) && (draft ? !draft.checked.size : !sourceStateFilter.value);
    const done = $("search-tags-done");
    done.textContent = draft ? "적용" : "완료";
    done.disabled = false;
    const note = $("question-filter-note");
    note.textContent = "";
    note.hidden = true;
    const status = $("search-tags-status");
    status.hidden = false;
    $("picker-selected").hidden = true;
    $("picker-direct-info").hidden = !draft?.checked.size;
    if (draft) {
      const labels = activeFilters(draft, groups).map(filter => filter.name).join(" · ");
      const summary = $("picker-filter-info").querySelector("span");
      summary.title = summary.textContent = labels;
      $("picker-filter-info").hidden = !labels;
      renderDocumentPicker(draft);
      if (!draft.more) return;
      fillFilterFields(catalog.offered, filters);
    } else status.textContent = librarySummary;
    renderClassification(groups, filters);
    if (!multi) return;
    $("tag-query").placeholder = session.topicMatches ? "태그·별칭 검색" : "태그 이름 검색";

    // Count distinct available reports by tag before applying OR across the checked boxes.
    const counts = new Map();
    for (const source of catalog.offered) {
      if (!matchesClassification(source, filters)) continue;
      const tags = new Set(filterTopics(source));
      for (const key of tags.size ? [...tags].map(name => "tag:" + name) : ["none"]) {
        counts.set(key, (counts.get(key) || 0) + 1);
      }
    }
    const options = [...sourceTopicFilter.options].filter(item => item.value && item.value !== "multi");
    const children = $("search-tags-items");
    const stable = JSON.stringify(options.map(item => item.value));
    if (children.dataset.options !== stable) {
      const focused = children.contains(document.activeElement) ? document.activeElement.value : null;
      children.dataset.options = stable;
      children.replaceChildren(...options.map(({ value, text }) => el("label", {},
        el("input", { type: "checkbox", value }),
        el("span", {}, text, el("small", { class: "tag-alias" })),
        el("span", { class: "tag-count" }))));
      if (focused) [...children.querySelectorAll("input")].find(input => input.value === focused)?.focus({ preventScroll: true });
    }
    for (const row of children.children) {
      const box = row.querySelector("input");
      box.checked = filters.topics.has(box.value);
      row.querySelector(".tag-count").textContent = String(counts.get(box.value) || 0);
    }
    filterTagRows();
  }

  // A filter defines the eligible documents. A title/tag search only changes which rows are visible.
  function pickerSelection(draft, eligible = filteredReports(draft)) {
    const allowed = new Set(eligible.map(source => source.id));
    return new Set([...draft.checked].filter(id => allowed.has(id)));
  }

  // Filtering the list must never silently broaden the applied target.
  function renderPickerTarget(draft, total, selected, hiddenByQuery = 0) {
    const filtered = filterCount(draft) > 0;
    const outside = draft.checked.size - selected;
    const unavailable = [...draft.checked].some(id => !catalog.names.has(id));
    const searching = !draft.selectedOnly && Boolean($("question-document-query").value.trim());
    const allowFilter = filtered && !(summarizePicked && searching);
    const count = draft.checked.size ? selected : allowFilter ? total : null;
    const tooMany = count > scope.limit;
    const note = $("question-filter-note");
    note.textContent = unavailable ? "사용할 수 없는 문서가 있습니다. 선택을 해제하고 다시 고르세요."
      : outside && !selected ? `선택한 문서 ${outside}개가 필터로 숨겨졌습니다. 필터를 해제하면 다시 선택됩니다.`
      : outside ? `${selected}개만 적용합니다. 적용 전에 필터를 해제하면 숨긴 ${outside}개도 다시 선택됩니다.`
      : filtered && !total ? "조건에 맞는 문서가 없습니다. 필터를 변경하세요."
      : tooMany ? `질문할 문서를 ${scope.limit}개 이하로 좁혀 주세요.`
      : summarizePicked && count > MAX_DIGEST ? summaryLimit : "";
    if (hiddenByQuery && !unavailable) {
      const hint = hiddenByQuery === selected
        ? `선택한 문서 ${selected}개는 검색 결과 밖에 있습니다.`
        : `선택한 ${selected}개 중 ${hiddenByQuery}개가 검색 결과 밖에 있습니다.`;
      note.textContent = [hint, note.textContent].filter(Boolean).join(" ");
    }
    note.hidden = !note.textContent;
    $("search-tags-status").hidden = Boolean(selected);
    $("search-tags-status").textContent = count === null
      ? (searching ? `전체 ${total}개 대상` : "전체 문서") : `질문 대상 ${count}개`;
    const done = $("search-tags-done");
    if (summarizePicked) {
      $("search-tags-status").textContent = count ? `요약 대상 ${count}개` : "요약할 문서를 선택하세요.";
      done.textContent = count ? `문서 ${count}개 요약` : "요약할 문서 선택";
      done.disabled = unavailable || tooMany || !count || count > MAX_DIGEST;
      return;
    }
    const keepAll = searching && !scopeChosen.size && !filterCount(scope.filters);
    done.textContent = count === null ? (keepAll ? "전체 문서 유지" : `전체 ${total}개 적용`)
      : draft.checked.size ? `선택한 ${selected}개 적용` : `필터 결과 ${total}개 적용`;
    done.disabled = unavailable || tooMany || count === 0;
  }

  const list = $("question-document-list");
  const folders = setupScopeFolders(list, filterTopics, syncBulkSelection, setBulkSelection, () => filterDraft,
    () => renderDocumentPicker(filterDraft), positionSourceFacets);

  function renderDocumentPicker(draft) {
    const search = $("question-document-query");
    if (!draft) return;
    const query = tagSearchKey(search.value);
    const eligible = filteredReports(draft);
    const selected = pickerSelection(draft, eligible);
    const filtered = filterCount(draft) > 0;
    if (!selected.size) draft.selectedOnly = false;
    search.parentElement.hidden = $("scope-group-by").hidden = draft.selectedOnly;
    const entries = eligible.filter(source => {
      if (draft.selectedOnly) return selected.has(source.id);
      if (!query) return true;
      const aliases = filterTopics(source).flatMap(tag => filterAliases.get("tag:" + tag) ?? []);
      return [catalog.names.get(source.id), ...reportedTopics(source), ...aliases]
        .some(name => tagSearchKey(name).includes(query));
    });
    const indexingLabel = source => registrationPhase(source) === "embedding"
      ? (source.semantic?.state === "indexing" ? "기본 검색 가능 · 임베딩 중" : "기본 검색 가능 · 임베딩 대기 중") : "";
    folders.render(entries, selected, scope.limit, source => [
      catalog.names.get(source.id), source.format, source.needsAiAnalysis === true, Boolean(source.aiAnalysis), indexingLabel(source),
    ], source => {
      const name = catalog.names.get(source.id);
      const needsAi = source.needsAiAnalysis === true && !source.aiAnalysis;
      const phase = indexingLabel(source);
      const attrs = { title: needsAi ? `${name} (스캔 문서 · 원본 열람 가능)` : name };
      if (needsAi) attrs["data-needs-ai"] = "true";
      return el("label", attrs,
        el("input", { type: "checkbox", class: "source-pick", tabindex: "-1", value: source.id, "aria-label": name,
          ...(phase ? { "aria-description": phase } : {}) }),
        el("span", {}, needsAi ? `${name} [스캔 문서]` : name,
          phase ? el("span", { class: "picker-phase" }, phase) : null), el("small", {}, formatLabel(source.format)));
    });
    // Multi-tag documents can appear in several folders. Count each document once.
    const boxes = entries.map(source => ({ value: source.id }));
    const bulk = $("scope-select-shown");
    const over = syncBulkSelection(bulk, boxes, selected, false, scope.limit);
    const hint = over ? `전체 선택 시 ${scope.limit}개를 초과합니다. 목록을 좁혀 주세요.` : "";
    bulk.closest("label").title = hint;
    if (over) bulk.setAttribute("aria-description", hint);
    else bulk.removeAttribute("aria-description");
    const searching = query && !draft.selectedOnly;
    $("pick-shown-label").textContent = searching ? "검색 결과 전체 선택"
      : (draft.selectedOnly ? "선택한 문서" : "전체 선택") + " (" + boxes.length + ")";
    $("picker-counts").hidden = !searching;
    $("picker-counts").textContent = searching ? `검색 ${boxes.length}개 · 선택 ${selected.size}개` : "";
    $("question-document-empty").hidden = Boolean(boxes.length);
    $("question-document-empty").textContent = filtered && !eligible.length ? "필터에 맞는 문서가 없습니다."
      : query ? "일치하는 문서가 없습니다." : "질문할 수 있는 문서가 없습니다.";
    $("source-facet-reset").hidden = !draft.checked.size && !filtered;
    $("picker-direct-info").hidden = !draft.checked.size;
    $("picker-direct-info").querySelector("span").textContent = `직접 선택 ${draft.checked.size}개`;
    const review = $("picker-selected");
    review.hidden = !selected.size;
    review.textContent = draft.selectedOnly ? "목록으로" : "선택 보기";
    review.setAttribute("aria-pressed", String(draft.selectedOnly));
    review.setAttribute("aria-label", draft.selectedOnly ? "문서 목록으로 돌아가기" : `선택한 문서 ${selected.size}개만 보기`);
    // The query narrows the picker, not the checked set or the applied question scope.
    const hiddenByQuery = selected.size - entries.filter(source => selected.has(source.id)).length;
    renderPickerTarget(draft, eligible.length, selected.size, hiddenByQuery);
  }

  $("picker-clear-selection").addEventListener("click", () => {
    filterDraft.checked.clear();
    filterDraft.selectedOnly = false;
    refreshFilterPicker();
    focusPicker();
  });
  $("picker-selected").addEventListener("click", () => {
    filterDraft.selectedOnly = !filterDraft.selectedOnly;
    renderDocumentPicker(filterDraft);
    // Keep the footer anchored for the next tap before ResizeObserver runs.
    positionSourceFacets();
    if (!filterDraft.selectedOnly) focusPicker();
  });
  $("picker-clear-filters").addEventListener("click", () => {
    Object.assign(filterDraft, makeFilters(), { selectedOnly: false });
    refreshFilterPicker();
    focusPicker();
  });
  $("question-document-query").addEventListener("input", () => renderDocumentPicker(filterDraft));
  $("scope-select-shown").addEventListener("change", ({ target }) => {
    setBulkSelection(list.querySelectorAll(".source-pick"), filterDraft.checked, target.checked);
    renderDocumentPicker(filterDraft);
  });
  $("search-tags-items").addEventListener("change", ({ target }) => {
    const { topics } = filterDraft ?? scope.libraryFilters;
    if (target.checked) topics.add(target.value);
    else topics.delete(target.value);
    refreshFilterPicker();
  });
  $("question-filter-cancel").addEventListener("click", () => {
    closePicker();
    $("mode-toggle").focus({ preventScroll: true });
  });
  $("search-tags-done").addEventListener("click", () => {
    const draft = filterDraft;
    if (!draft) {
      sourceFacetPopover.hidePopover();
      sourceFacetTrigger.focus({ preventScroll: true });
      return;
    }
    const selected = pickerSelection(draft);
    if (selected.size > scope.limit || (draft.checked.size && !selected.size) || [...draft.checked].some(id => !catalog.names.has(id))) return refreshFilterPicker();
    const summarize = summarizePicked;
    closePicker();
    apply(makeFilters(draft), selected);
    summarize?.();
  });

  function renderClassification(groups, filters) {
    $("scope-chips").hidden = groups.length === 0;
    const target = filterDraft ? "질문 대상" : "목록";
    // A chip goes: off -> pressed (only its reports) -> 빼기 (its reports left out; topic and type chips only)
    // -> off. 전체 분류 clears both.
    const chipButton = (key, label, count, auto) => {
      const excluded = filters.excluded.has(key);
      const pressed = key ? (excluded ? "mixed" : String(key === filters.tag)) : String(!filters.tag && !filters.excluded.size);
      const chip = el("button", { type: "button", class: "secondary chip", "aria-pressed": pressed, "data-classification": key,
        ...(excluded ? { title: `이 태그가 있는 보고서를 ${target}에서 제외했습니다. 한 번 더 누르면 해제됩니다.` } : {}) },
        count === null ? label : `${label} (${count})`,
        excluded ? el("span", { class: "exclude-mark" }, "빼기") : null,
        auto ? el("span", { class: "auto", title: AUTO_TITLE }, "자동") : null);
      chip.addEventListener("click", () => {
        if (!key) {
          filters.tag = "";
          filters.excluded.clear();
        } else if (excluded) {
          filters.excluded.delete(key);
        } else if (key === filters.tag) {
          filters.tag = "";
          const axis = chipAxis(key);
          if (EXCLUDABLE.has(axis) && [...filters.excluded].filter(other => chipAxis(other) === axis).length < MAX_EXCLUDED) {
            filters.excluded.add(key);
          }
        } else {
          filters.tag = key;
        }
        refreshFilterPicker();
        [...$("scope-chips").querySelectorAll("button")].find(item => item.dataset.classification === key)
          ?.focus({ preventScroll: true });
      });
      return chip;
    };
    $("scope-chips").replaceChildren(el("div", { class: "chip-group" }, chipButton("", "전체 분류", null, false)),
      ...groups.map(group => el("div", { class: "chip-group", "data-axis": group.axis },
        el("span", { class: "chip-axis" }, group.label),
        ...group.chips.map(chip => chipButton(chip.key, chip.name, chip.count, chip.auto)))),
      el("p", { class: "note chip-hint" }, `주제·유형을 한 번 더 누르면 ${target}에서 제외합니다.`));
  }

  function onLibraryRendered(summary) {
    librarySummary = summary;
    const groups = scopeGroups(catalog.offered);
    renderActiveTags(groups);
    if (!filterDraft) renderFilterFields(groups);
  }

  function resetAliases() {
    filterAliasRequest?.abort();
    filterAliases.clear();
  }

  return {
    get draft() { return filterDraft; },
    openFilterPicker, guardSubmit, syncDraftLabel, onLibraryRendered, refreshFilterPicker, renderFilterFields, resetAliases,
  };
}
