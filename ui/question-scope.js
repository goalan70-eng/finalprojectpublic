import { $, el, status } from "./dom.js";
import { activeFilters, filterCount, makeFilters, matchesFilters, scopeGroups } from "./document-filters.js";
import { titleGraphemes } from "./document-list.js";
import { MAX_DIGEST, setupScopePicker } from "./scope-picker.js";

// ---- Report selector and work-category chips ---------------------------------------------------------------------
// The person may narrow a natural-language question to some reports. Only searchable reports of this principal's
// approved list are offered, and the server checks the choice again. The chips come from the approved list's content
// tags and only filter this list (personalization); what the person may read is decided by the server alone.
export function setupQuestionScope({
  catalog, session, scope, library, chatTabs, filterTopics, syncBulkSelection, setBulkSelection,
  syncQuestionButtons, chatScope, syncChatApproval, finderFilters, renderTargetDifference,
  cancelSearch, renderChatHistory, refreshFound, showNoSearchMatch, focusQuestion, renderTopicTools,
}) {
  const { sources } = catalog;
  const scopeChosen = new Set();
  const scopePanel = $("active-scope-panel");
  let scopeRowsKey = "";
  const hasQuestionFilters = () => filterCount(scope.filters) > 0;

  // The applied question filters bound both direct picks and actions on older search results.
  // Title/body search, sorting and processing status only affect the library.
  const filteredReports = filters => catalog.offered.filter(source => matchesFilters(source, filters, filterTopics));

  const picker = setupScopePicker({
    catalog, session, scope, scopeChosen, library, chatTabs, filteredReports, filterTopics,
    syncBulkSelection, setBulkSelection, apply,
  });

  function filterIds(ids) {
    if (!hasQuestionFilters()) return ids;
    return ids.filter(id => sources.has(id) && matchesFilters(sources.get(id), scope.filters, filterTopics));
  }

  function questionScope() {
    if (chatTabs.current().needsScope) return [];
    if (scopeChosen.size || !hasQuestionFilters()) return filterIds([...scopeChosen]);
    return filteredReports(scope.filters).map(source => source.id);
  }

  function checkedScope() {
    if (picker.guardSubmit()) return null;
    if (chatTabs.current().needsScope) {
      $("choose-again").focus();
      return null;
    }
    const ids = questionScope();
    if ((!ids.length && hasQuestionFilters()) || ids.length > scope.limit) {
      scope.error = !ids.length ? (scopeChosen.size ? "선택한 문서 중 조건에 맞는 문서가 없습니다. ‘검색 범위’를 확인하세요."
        : "검색 범위에 맞는 문서가 없습니다. 조건을 변경하거나 해제하세요.")
        : `필터에 맞는 보고서가 ${ids.length}개입니다. ${scope.limit}개 이하로 좁혀 주세요.`;
      status($("search-status"), scope.error, true);
      return null;
    }
    return ids;
  }

  function updateGuestExamples(total = filteredReports(scope.filters).length) {
    const selected = scopeChosen.size > 0;
    $("question").placeholder = !total && hasQuestionFilters() && !chatTabs.current().needsScope
      ? "조건에 맞는 문서가 없습니다. 검색 범위를 확인하세요." : "검색어나 질문을 입력하세요. /로 메뉴 열기";
    const examples = document.querySelectorAll('#question-examples [data-kind="search"]');
    const count = selected ? questionScope().length : total;
    const canSummarize = count === 1 || (count > 1 && count <= MAX_DIGEST && (selected || hasQuestionFilters()));
    // Only suggest terms present in the active target's tags or filenames.
    const suggestions = [];
    if (canSummarize) suggestions.push(count === 1 ? "주요 내용을 요약해 줘." : "문서별로 주요 내용을 요약해 줘.");
    const terms = new Set();
    for (const id of chatScope()) {
      const source = sources.get(id);
      if (!source) continue;
      const term = [...filterTopics(source), catalog.differences.get(source.label)?.key.trim()]
        .find(value => value && /^[가-힣A-Za-z0-9]{2,14}$/u.test(value));
      if (term) terms.add(term);
      if (terms.size + suggestions.length >= examples.length) break;
    }
    for (const term of terms) suggestions.push(count === 1 ? `${term} 관련 내용을 찾아 줘.` : `${term} 관련 문서를 찾아 줘.`);
    if (count > 1 && !suggestions.length) suggestions.push("주요 결과를 다룬 문서를 찾아 줘.", "결론이 나오는 부분을 찾아 줘.");
    examples.forEach((example, index) => {
      example.hidden = !suggestions[index];
      example.textContent = suggestions[index] ?? "";
    });
    $("question-examples").hidden = !count || chatTabs.current().needsScope || !suggestions.length;
  }

  // Reflect the applied target without changing the library filter, scroll position or deletion picks.
  function renderLibraryScope() {
    const summary = $("library-scope");
    const list = $("register-list");
    const unavailable = !catalog.offered.length || $("sources-panel").hasAttribute("data-deleting");
    const missing = chatTabs.current().needsScope;
    const limited = scopeChosen.size > 0 || hasQuestionFilters();
    const targets = !unavailable && !missing && limited ? new Set(questionScope()) : null;
    const rows = list.querySelectorAll("li[data-source]");
    let listed = 0;
    for (const row of rows) {
      const included = Boolean(targets?.has(row.dataset.source));
      if (included) listed++;
      if (included === row.hasAttribute("data-question-target")) continue;
      row.toggleAttribute("data-question-target", included);
      const title = row.querySelector("button.source-title");
      if (title) {
        if (included) title.setAttribute("aria-description", "현재 대화의 질문 대상");
        else title.removeAttribute("aria-description");
      }
    }
    const outside = Boolean(targets && !library.pending && listed < targets.size);
    summary.toggleAttribute("data-outside", outside);
    let label = "";
    let detail = "";
    if (!unavailable) {
      if (missing) label = "질문 대상 다시 선택 필요";
      else if (targets) {
        label = `질문 대상 ${targets.size}개`;
        if (outside) {
          const where = library.sourceFilter.value.trim() ? "검색 결과" : "현재 목록";
          label += listed ? " 중" : "는";
          detail = listed ? `${listed}개만 표시` : `${where}에 없음`;
        }
      } else if (library.sourceFilter.value.trim() || library.sourceStateFilter.value || filterCount(scope.libraryFilters)) {
        label = `질문 대상 ${catalog.offered.length}개`;
      }
    }
    summary.hidden = !label;
    if (detail) {
      if (summary.textContent !== `${label} ${detail}`) summary.replaceChildren(label + " ", el("span", {}, detail));
    } else if (summary.textContent !== label) summary.textContent = label;
  }

  function renderScopeTools() {
    picker.syncDraftLabel();
    const selected = scopeChosen.size;
    const eligible = selected ? questionScope().length : 0;
    const missing = chatTabs.current().needsScope;
    const filtered = !missing && !selected && hasQuestionFilters();
    const total = filteredReports(scope.filters).length;
    $("scope-extract").hidden = !session.guest || !eligible;
    $("scope-compare").hidden = !session.guest || eligible < 2;
    const active = JSON.stringify(finderFilters());
    const panel = $("ask-options");
    if (panel.dataset.filters !== active) {
      panel.dataset.filters = active;
      clearScopeError();
    }
    if (session.guest) updateGuestExamples(total);
    const summary = $("scope-summary-label");
    summary.hidden = missing || Boolean(selected);
    const conditions = filtered ? activeFilters(scope.filters, scopeGroups(catalog.offered)).map(item => item.name) : [];
    const description = conditions.length ? conditions.join(" · ") : "전체 문서";
    summary.firstElementChild.textContent = description + " ";
    summary.lastElementChild.textContent = total + "개";
    summary.title = `검색 범위: ${description} · ${total}개`;
    $("question-filter-summary").textContent = missing ? "다시 선택 필요" : selected ? "직접 선택 " + eligible + "개"
      : filtered ? "필터 적용 " + total + "개" : "전체 문서";
    $("question-filter-count").hidden = !filtered;
    $("question-filter-count").textContent = filtered ? total + "개" : "";
    $("question-filter-count").setAttribute("aria-label", "필터에 맞는 문서 " + total + "개");
    const needsSelection = missing || (filtered && !total);
    $("question-guide").hidden = !needsSelection
      || (session.guest && total > 0 && Boolean(chatTabs.current().scopeLoss?.unconfirmed));
    renderLibraryScope();
    if (picker.draft) picker.renderFilterFields(scopeGroups(catalog.offered));
  }

  function resetQuestionFilters() {
    scope.filters = makeFilters();
    renderScope();
  }

  function apply(filters, selected) {
    scope.filters = filters;
    chatTabs.current().needsScope = false;
    chatTabs.current().scopeLoss = null;
    scopeChosen.clear();
    for (const id of selected) scopeChosen.add(id);
    renderScope();
    focusQuestion();
  }

  function restoreScope(selection, loss = null) {
    chatTabs.current().scopeLoss = loss;
    scopePanel.hidePopover();
    library.sourceFacetPopover.hidePopover();
    scopeChosen.clear();
    for (const id of selection) scopeChosen.add(id);
    renderScope({ restoring: true });
  }

  function matchesScope(ids) {
    if (chatTabs.current().needsScope) return false;
    const current = new Set(questionScope());
    return !(hasQuestionFilters() && !current.size) && ids.length === current.size && ids.every(id => current.has(id));
  }

  // Store counts only. An inaccessible document must not leave a name in the warning.
  function noteScopeLoss(tab, id) {
    const prior = tab.scopeLoss;
    tab.scopeLoss = {
      count: (prior?.count ?? 0) + 1,
      deleted: (prior?.deleted ?? true) && catalog.isRemoved(id),
      unconfirmed: catalog.unavailable || prior?.unconfirmed,
    };
  }

  function renderScope({ restoring = false, availabilityChanged = false } = {}) {
    const previousSize = scopeChosen.size;
    const tab = chatTabs.current();
    for (const id of scopeChosen) {
      if (catalog.names.has(id)) continue;
      noteScopeLoss(tab, id);
      scopeChosen.delete(id);
    }
    if (scopeChosen.size) tab.needsScope = false;
    else if (previousSize) tab.needsScope = true;
    const changed = tab.scope.length !== scopeChosen.size || tab.scope.some(id => !scopeChosen.has(id));
    tab.scope = [...scopeChosen];
    syncQuestionButtons();
    if (changed && !restoring) {
      // Scope is checked at submission. A round trip to another selection keeps the displayed turn intact.
      if (previousSize !== scopeChosen.size && !tab.viewed?.finder) {
        tab.viewed = null;
        cancelSearch(true);
      }
      if (session.displayedTurn) renderChatHistory();
    }
    renderScopeTools();
    renderTopicTools();
    summarizeScope();
    refreshFound();
    if (availabilityChanged && session.displayedTurn?.waitingForDocuments && !$("search-help").hidden) {
      showNoSearchMatch(session.displayedTurn);
    }
  }

  function summarizeScope() {
    const count = questionScope().length;
    const over = count > MAX_DIGEST;
    $("scope-digest").disabled = !catalog.offered.length || over;
    $("scope-digest").title = over ? `문서는 한 번에 ${MAX_DIGEST}개까지 요약할 수 있습니다.`
      : !count && catalog.offered.length > 1 ? "문서 요약 · 요약할 문서를 선택하세요." : "문서 요약";
    $("scope-extract").disabled = over;
    $("scope-extract").textContent = over ? `문서 요약 (최대 ${MAX_DIGEST}개)` : "선택한 문서 요약";
    renderScopePreview();
  }

  // Lead with the distinguishing part in both the current chip and the previous-scope notice.
  // The full catalog name stays on the control and in the document picker.
  function scopeTitle(id) {
    const name = catalog.names.get(id);
    const source = sources.get(id);
    if (name && source?.edition) {
      const base = source.originalLabel || name;
      const tail = base.split("_").slice(-2).join(" ");
      return `${source.edition} · ${tail.length <= 18 ? tail : base}`;
    }
    if (!name || name.length <= 18) return name;
    const label = source?.label;
    const difference = catalog.differences.get(label);
    if (difference) {
      const key = difference.key.trim();
      const end = key + difference.suffix + name.slice(label.length);
      if (key && end.length <= 18) return end.replaceAll("_", " ");
      if (key) return key + " · " + name;
    }
    const tail = name.split("_").slice(-2).join("_");
    if (tail.length <= 18 && !catalog.offered.some(other => other.id !== id && catalog.names.get(other.id)?.endsWith(tail))) {
      return tail.replaceAll("_", " ");
    }
    return name;
  }

  function renderScopePreview() {
    const selected = catalog.offered.filter(source => scopeChosen.has(source.id));
    const excluded = selected.length - filterIds([...scopeChosen]).length;
    const warning = $("scope-warning");
    const { needsScope: missing, scopeLoss } = chatTabs.current();
    warning.hidden = !missing && !excluded && !scopeLoss;
    const again = $("choose-again");
    again.hidden = !missing && !scopeLoss;
    again.textContent = missing ? "다시 선택" : "검색 범위 확인";
    $("release-selection").hidden = !missing && Boolean(scopeLoss);
    $("release-selection").textContent = missing ? "전체 문서로 전환" : "선택 해제";
    const remaining = selected.length - excluded;
    const loss = scopeLoss?.unconfirmed ? (missing ? "질문할 문서를 다시 선택해 주세요." : "이전 선택을 확인하지 못했습니다.")
      : scopeLoss?.deleted ? `선택한 문서 ${scopeLoss.count}개가 삭제됐습니다.`
      : scopeLoss ? `선택한 문서 ${scopeLoss.count}개를 더 이상 사용할 수 없습니다.` : "";
    warning.querySelector("span").textContent = missing ? loss || "이전에 선택한 문서를 사용할 수 없습니다."
      : !remaining && excluded ? loss + " 선택한 문서 중 조건에 맞는 문서가 없습니다."
      : loss ? `${loss} 남은 ${remaining}개에서 검색합니다.`
      : excluded ? `조건에 맞지 않는 ${excluded}개를 제외하고 ${remaining}개에서 검색합니다.` : "";
    syncChatApproval();
    renderTargetDifference();
    if (!hasQuestionFilters() || questionScope().length) clearScopeError();
    const preview = $("active-scope-preview");
    const more = $("active-scope-more");
    const remove = $("active-scope-remove");
    const list = $("active-scope-list");
    const single = selected.length === 1;
    const label = single && !excluded ? catalog.names.get(selected[0].id) : `선택 문서 ${remaining}개`;
    const hint = excluded ? `검색 범위에서 제외된 문서 ${excluded}개` : "";
    if (!selected.length) scopePanel.hidePopover();
    preview.hidden = !selected.length;
    preview.toggleAttribute("data-single", single);
    const scopeLabel = $("active-scope-label");
    const caption = single && !excluded ? scopeTitle(selected[0].id) : label;
    scopeLabel.textContent = selected.length ? caption : "";
    if (single && !excluded && caption === label && label.length > 18) {
      const parts = Array.from(titleGraphemes.segment(label), item => item.segment);
      scopeLabel.replaceChildren(el("span", {}, parts.slice(0, -8).join("")), el("span", {}, parts.slice(-8).join("")));
    }
    $("active-scope-count").textContent = String(selected.length - excluded);
    more.title = [single ? label : "선택한 문서 보기", hint].filter(Boolean).join(" · ");
    more.setAttribute("aria-label", [`검색 대상 확인, ${label}`, hint].filter(Boolean).join(", "));
    remove.hidden = !single;
    remove.title = single ? `${label} 선택 해제` : "";
    remove.setAttribute("aria-label", remove.title);
    $("active-scope-clear").hidden = single;

    // Keep keyboard focus and scroll position when the server refreshes the source list.
    const rows = selected.map(source => ({
      id: source.id, name: catalog.names.get(source.id),
      excluded: Boolean(excluded && !matchesFilters(source, scope.filters, filterTopics)),
    }));
    const key = JSON.stringify(rows);
    if (key === scopeRowsKey) return;
    scopeRowsKey = key;
    const index = [...list.querySelectorAll("button")].indexOf(document.activeElement);
    const scroll = list.scrollTop;
    list.replaceChildren(...rows.map(({ id, name, excluded }) =>
      el("li", {}, el("span", {}, name, excluded ? el("small", {}, "질문에서 제외") : null), el("button", {
        type: "button", class: "link", "data-icon": "x", value: id,
        "aria-label": `${name} 선택 해제`, title: "선택 해제",
      }))));
    list.scrollTop = scroll;
    if (index >= 0 && selected.length) {
      const remaining = list.querySelectorAll("button");
      remaining[Math.min(index, remaining.length - 1)].focus();
    }
  }

  $("active-scope-list").addEventListener("click", event => {
    const button = event.target.closest("button");
    if (!button) return;
    chatTabs.current().scopeLoss = null;
    scopeChosen.delete(button.value);
    renderScope();
    if (!scopeChosen.size) $("question").focus({ preventScroll: true });
  });

  function clearScopeError() {
    if (scope.error && $("search-status").textContent === scope.error) status($("search-status"), "");
    scope.error = "";
  }

  function clearSelectedSources() {
    chatTabs.current().scopeLoss = null;
    scopeChosen.clear();
    renderScope();
    $("question").focus({ preventScroll: true });
  }
  $("active-scope-clear").addEventListener("click", clearSelectedSources);
  $("active-scope-remove").addEventListener("click", clearSelectedSources);
  $("choose-again").addEventListener("click", () => picker.openFilterPicker(true));
  $("release-selection").addEventListener("click", () => {
    if (chatTabs.current().needsScope) {
      chatTabs.current().needsScope = false;
      chatTabs.current().scopeLoss = null;
      resetQuestionFilters();
      focusQuestion();
    } else clearSelectedSources();
  });

  return {
    scopeChosen, scopePanel, picker, renderScope, renderLibraryScope, hasQuestionFilters, filteredReports, filterIds, questionScope,
    checkedScope, updateGuestExamples, resetQuestionFilters, restoreScope, matchesScope, noteScopeLoss,
    summarizeScope, scopeTitle, clearScopeError, clearSelectedSources,
  };
}
