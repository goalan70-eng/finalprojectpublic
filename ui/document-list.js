import { $, el, locationLabel } from "./dom.js";
import { formatLabel, registrationPhase, reportedTopics } from "./document-filters.js";

const STATE_LABEL = {
  ready: "등록됨 · 검색 가능",
  pending: "등록 처리 중",
  empty: "현재 조회 불가 (미등록 또는 접근 권한 없음)",
  denied: "접근 불가 · 검색·열람할 수 없음",
  unknown: "상태를 확인하지 못함",
};
const stateLabel = (state) => STATE_LABEL[state] || "사용할 수 없음";
export const titleGraphemes = new Intl.Segmenter("ko", { granularity: "grapheme" });

// Adjacent sorted names share the longest prefixes. Keep the differing text visible
// even when a title search temporarily hides its nearest neighbour.
export function titleDifferences(sources) {
  const names = [...new Set(sources.map(source => source.label).filter(name => name.length > 16))].sort();
  const differences = new Map();
  if (names.length < 2) return differences;
  let previous;
  for (const name of names) {
    const parts = Array.from(titleGraphemes.segment(name), item => item.segment);
    if (previous) {
      const other = previous.parts;
      const limit = Math.min(parts.length, other.length);
      let start = 0, tail = 0;
      while (start < limit && parts[start] === other[start]) start++;
      while (tail < limit - start && parts.at(-1 - tail) === other.at(-1 - tail)) tail++;
      // Never put a shared part of a number on a different line from the digit that changed.
      const splitsNumber = (chars, at) => /[0-9]/.test(chars[at - 1]) && /[0-9]/.test(chars[at]);
      while (start && (splitsNumber(parts, start) || splitsNumber(other, start))) start--;
      while (tail && (splitsNumber(parts, parts.length - tail) || splitsNumber(other, other.length - tail))) tail--;
      if (start >= 5 && tail >= 4) {
        for (const [label, chars] of [[name, parts], [previous.name, other]]) {
          const old = differences.get(label);
          if (!old || start + tail > old.score) {
            const end = chars.length - tail;
            const from = start === end ? Math.max(0, start - 3) : start;
            differences.set(label, {score: start + tail, prefix: chars.slice(0, from).join(""),
              key: chars.slice(from, Math.max(end, start + 1)).join(""),
              suffix: chars.slice(Math.max(end, start + 1)).join("")});
          }
        }
      }
    }
    previous = { name, parts };
  }
  return differences;
}

function sourceTitle(tag, label, difference, attributes = {}, ranges = []) {
  const edition = / · (?:대표 판본|이전 판본 \d+)$/u.exec(label);
  if (edition && label.length > 18) {
    const start = [...label.slice(0, edition.index)].length;
    const key = label.lastIndexOf("_", edition.index);
    const split = key > 0 && edition.index - key < 16 ? [...label.slice(0, key + 1)].length : start;
    const display = el("span", { class: "source-title-pair" },
      el("span", {}, ...markedText(label, ranges, 0, split)),
      el("span", { class: "source-edition-line" },
        el("span", {}, ...markedText(label, ranges, split, start)),
        el("strong", {}, ...markedText(label, ranges, start))));
    return el(tag, { title: label, class: "source-title", ...attributes }, display);
  }
  // Keep a short edition suffix on the second line without changing suggested questions or scope labels.
  if (!difference && label.length > 18) {
    const last = label.lastIndexOf("_");
    const prior = label.lastIndexOf("_", last - 1);
    if (last > 0 && last + 1 < label.length && label.length - last <= 12) {
      const split = prior > 0 && label.length - prior <= 14 ? prior : last;
      difference = { prefix: label.slice(0, split + 1), key: label.slice(split + 1) };
    }
  }
  const start = difference ? [...difference.prefix].length : 0;
  const end = difference ? start + [...difference.key].length : 0;
  const display = difference
    ? el("span", { class: "source-title-pair" },
        el("span", {}, ...markedText(label, ranges, 0, start)),
        el("span", {}, el("strong", {}, ...markedText(label, ranges, start, end)), ...markedText(label, ranges, end)))
    : el("span", { class: "source-title-display" }, ...markedText(label, ranges));
  return el(tag, { title: label, class: "source-title", ...attributes }, display);
}

// Server ranges use Unicode code points. Never parse document content as HTML.
function markedText(text, ranges = [], from = 0, to = Infinity) {
  const chars = [...text];
  const parts = [];
  let cursor = from;
  for (const [start, end] of ranges) {
    if (end <= from || start >= to) continue;
    if (cursor < start) parts.push(chars.slice(cursor, start).join(""));
    cursor = Math.min(end, to);
    parts.push(el("mark", {}, chars.slice(Math.max(from, start), cursor).join("")));
  }
  parts.push(chars.slice(cursor, to).join(""));
  return parts;
}

// Registration and embedding can overlap. A searchable document stays interactive during indexing.
function sourceProgress(source) {
  const phase = registrationPhase(source);
  if (!phase) return null;
  const { indexing, semantic } = source;
  let label, done, total;
  if (phase === "pending") {
    label = "등록 중";
  } else if (phase === "text") {
    label = "본문 추출 중";
    done = indexing.processed_pages;
    total = indexing.page_count;
  } else {
    label = semantic.cancel_requested ? "임베딩 중단 요청 중"
      : semantic.state === "indexing" ? "임베딩 중" : "임베딩 대기 중";
    // Embedding only counts searchable pages. A partial text index is not a final total.
    done = semantic.indexed_pages;
    if (indexing?.state === "complete") total = indexing.searchable_pages;
  }
  const measured = Number.isSafeInteger(done) && Number.isSafeInteger(total)
    && total > 0 && done >= 0 && done <= total;
  const description = measured ? `${label} · ${done}/${total}쪽` : label;
  const ring = el("span", {
    class: "source-progress", role: "progressbar", title: description,
    "aria-label": `${source.label} · ${label}`,
  });
  if (measured) {
    ring.setAttribute("aria-valuemax", total);
    ring.setAttribute("aria-valuenow", done);
    ring.setAttribute("aria-valuetext", description);
    ring.style.setProperty("--processed", `${done / total * 100}%`);
  }
  return ring;
}

export function setupDocumentList({
  sources, permissions, selection, filterTopics, onTopic, sourceSearchPage, moveSourceMatch,
  openListedReport, openMatch, opens, setCurrent, openTopicRecommendations, closeTopicRecommendations,
}) {
  const { documentsToDelete, canDeleteSource, setBulkSelection, syncDeleteSelection } = selection;

  // ---- Library: the approved list shelved by work category --------------------------------------------------------
  // The rows are the server's approved list as it is. The shelves come from each report's first content tag (the
  // same tags as the scope chips). The library's checkboxes are reserved for deletion.

  const UNSHELVED = "분류 없음";
  const shelfOpened = new Map(); // shelf name -> opened or closed by the person, for this visit only
  const rowOwners = new WeakMap();

  // A background refresh between pointerdown and pointerup must not detach an unchanged document.
  function updateFlatList(list, next) {
    const current = list.querySelector(":scope > ul.registrations:only-child");
    if (!current || current.childElementCount !== next.childElementCount) {
      list.replaceChildren(next);
      return;
    }
    for (const [index, row] of Array.from(next.children).entries()) {
      const previous = current.children[index];
      const owner = rowOwners.get(previous);
      const fresh = rowOwners.get(row);
      if (owner && fresh && owner.source === fresh.source && owner.version === fresh.version && previous.isEqualNode(row)) continue;
      previous.replaceWith(row);
    }
  }

  function renderLibrary(listed, { isHistorical, differences, sorted, filtering }) {
    const list = $("register-list");
    hideTopicPreview();
    // Restore keyboard focus if a row or shelf has to be replaced.
    const focusKey = list.contains(document.activeElement) ? document.activeElement.dataset.focusKey : "";
    // Partition the filtered, sorted rows before shelving so a closed topic never hides a job.
    const failed = [], working = [], ordinary = [];
    const rings = new Map();
    for (const source of listed) {
      const ring = sourceProgress(source);
      if (source.state === "failed") failed.push(source);
      else if (ring) {
        working.push(source);
        rings.set(source, ring);
      } else ordinary.push(source);
    }
    const priority = [...failed, ...working];
    const previews = selection.active ? [] : listed.map(sourceSearchPage).filter(match => match?.match_count);
    const sharedNotice = previews.length > 1 && previews.every(match => match.notice && match.notice === previews[0].notice);
    $("preview-notice").hidden = !sharedNotice;
    const rows = items => el("ul", { class: "registrations" },
      ...items.map(source => sourceRow(source, isHistorical, differences.get(source.label), rings.get(source), sharedNotice)));
    if (sorted || !ordinary.some(source => reportedTopics(source).length)) {
      updateFlatList(list, rows([...priority, ...ordinary]));
    } else {
      const shelves = new Map();
      for (const source of ordinary) {
        const name = reportedTopics(source)[0] || UNSHELVED;
        shelves.set(name, [...(shelves.get(name) || []), source]);
      }
      const names = [...shelves.keys()].sort((a, b) => (a === UNSHELVED) - (b === UNSHELVED) || a.localeCompare(b, "ko"));
      const finding = selection.active || filtering;
      list.replaceChildren(...(priority.length ? [rows(priority)] : []), ...names.map(name => {
        const items = shelves.get(name);
        const summary = el("summary", { "data-focus-key": `shelf:${name}` },
          el("span", { class: "shelf-name", title: name }, name), el("span", { class: "shelf-count" }, `${items.length}건`));
        const documents = rows(items);
        const shelf = el("details", { class: "shelf", "data-shelf": name }, summary, documents);
        // A short list, or a title being looked for, shows its rows; a long one starts as shelves only.
        shelf.open = finding || (shelfOpened.get(name) ?? ordinary.length <= 30);
        summary.addEventListener("click", () => { if (!finding) shelfOpened.set(name, !shelf.open); });
        if (!selection.active || !documents.querySelector(".source-delete-pick")) return el("div", { class: "shelf-row" }, shelf);
        shelf.addEventListener("toggle", () => { if (shelf.isConnected) syncDeleteSelection(); });
        const label = `${name} 삭제 대상 문서 전체 선택`;
        const select = el("input", { type: "checkbox", class: "shelf-select", "aria-label": label, title: label,
          "data-focus-key": `shelf-select:${name}` });
        select.addEventListener("change", () => {
          setBulkSelection(documents.querySelectorAll(".source-delete-pick"), documentsToDelete, select.checked);
          syncDeleteSelection();
        });
        return el("div", { class: "shelf-row" }, shelf,
          el("label", { class: "delete-target shelf-target", title: label }, select));
      }));
    }
    if (focusKey) {
      [...list.querySelectorAll("[data-focus-key]")].find(node => node.dataset.focusKey === focusKey)
        ?.focus({ preventScroll: true });
    }
  }

  let pickSerial = 0;
  let openLibraryDocument = null;
  let openingSourceId = null;

  function applyViewerState(row, source) {
    setCurrent(row, Boolean(openLibraryDocument && source?.documentId === openLibraryDocument));
    if (openingSourceId && source?.id === openingSourceId) row.setAttribute("aria-busy", "true");
    else row.removeAttribute("aria-busy");
  }

  function sourceRow(source, isHistorical, difference, ring, sharedNotice) {
    const state = isHistorical(source) ? "historical" : source.state;
    const needsAi = state === "ready" && source.needsAiAnalysis === true && !source.aiAnalysis;
    const hasAiAnalysis = state === "ready" && Boolean(source.aiAnalysis);
    const rowAttrs = { "data-source": source.id, "data-state": state,
      "data-format": String(source.format || "").toLowerCase() };
    if (source.edition) rowAttrs["data-edition"] = source.edition;
    if (needsAi) rowAttrs["data-needs-ai"] = "true";
    if (hasAiAnalysis) rowAttrs["data-ai-analyzed"] = "true";
    if (state === "failed") {
      const action = selection.failureAction(source);
      const title = action === "hide" ? "등록 실패 항목 이 화면에서만 숨기기" : "등록 실패 항목 제거";
      return el("li", rowAttrs,
        sourceTitle("span", source.label, difference),
        el("span", { class: "source-state" }, `등록 실패 · ${formatLabel(source.format)}`,
          el("button", { type: "button", class: "link failure-details", "aria-haspopup": "dialog",
            "aria-label": `${source.label} 등록 창 열기`, "data-focus-key": `failed:${source.id}` }, "등록 창 열기"),
          action === "grade" ? el("span", {}, "이 항목은 5등급에서 제거할 수 있습니다.") : null),
        action === "remove" || action === "hide"
          ? el("button", { type: "button", class: "secondary icon-button dismiss-failed", "data-icon": "x",
            "data-focus-key": `dismiss:${source.id}`, "aria-label": `${source.label} ${title}`, title,
            onclick: event => selection.dismissFailure(source, event.currentTarget) }) : null);
    }
    const row = el("li", rowAttrs,
      el("span", { class: "source-format" }, ring, formatLabel(source.format)), " ");
    applyViewerState(row, source);
    const progress = source.indexing;
    const lexical = { indexing: progress?.searchable_pages ? "기본 검색 가능" : "텍스트 추출 중",
      complete: "기본 검색 가능", cancelled: "색인 중단", failed: "확인 필요" }[progress?.state];
    const meaning = source.semantic;
    const semantic = meaning?.cancel_requested ? "의미 색인 중단 요청됨"
      : meaning?.error === "vector_capacity" ? "색인 공간 부족 · 공간 확보 후 다시 시도하세요"
      : meaning?.storage_warning && ["indexing", "queued"].includes(meaning.state) ? "색인 공간이 부족할 수 있습니다"
      : { queued: "의미 색인 대기", waiting_for_text: "의미 색인 대기", indexing: "의미 색인 중",
      completed: "완료", failed: "의미 색인 확인 필요", cancelled: "의미 색인 중단" }[meaning?.state];
    const phases = [
      lexical && `${lexical} · ${progress.processed_pages}/${progress.page_count}쪽`,
      semantic && `${meaning.profile === "kure_e" ? "KURE " : ""}${semantic} · ${meaning.indexed_pages}쪽`,
    ].filter(Boolean);
    const interrupted = [progress, meaning].some(job => ["cancelled", "failed"].includes(job?.state));
    const basic = lexical === "기본 검색 가능" && !needsAi ? "기본 검색 가능 · " : "";
    const working = ring && basic + ring.title;
    const stateText = el("span", { class: "source-state" + (working || interrupted ? " show-phase" : "") },
      state === "historical" ? "이전 판본 · 질문 가능" : working || phases.join(" · ") || stateLabel(source.state));
    if (selection.active && canDeleteSource(source)) {
      const id = `source-delete-pick-${pickSerial += 1}`;
      const box = el("input", { type: "checkbox", id, value: source.id, class: "source-delete-pick", "data-focus-key": `delete:${source.id}`,
        "aria-label": `삭제 대상으로 선택: ${source.label}` });
      box.checked = documentsToDelete.has(source.id);
      box.disabled = selection.busy;
      box.addEventListener("change", () => {
        if (box.checked) documentsToDelete.add(source.id);
        else documentsToDelete.delete(source.id);
        syncDeleteSelection();
      });
      row.append(sourceTitle("label", source.label, difference, { for: id }), " ", stateText,
        el("label", { class: "delete-target row-target" }, box));
      return row;
    }
    if (selection.active || source.state !== "ready") {
      row.append(sourceTitle("span", source.label, difference), " ", stateText);
      return row;
    }
    const match = sourceSearchPage(source);
    const title = sourceTitle("button", source.label, difference, {
      type: "button", class: "link source-title", "data-focus-key": `open:${source.id}`,
      "aria-label": `${source.label} 원문 열기`, "aria-controls": "viewer-panel",
    }, match?.label === source.label ? match.title_highlights : []);
    row.append(title, " ", stateText);
    if (needsAi) {
      const largeSuffix = source.largeDocumentWarning && source.pageCount ? ` (${source.pageCount}쪽 · 대용량)` : "";
      row.append(el("span", { class: "source-ai-badge needs-ai" }, `스캔 문서 · 원본 열람 가능${largeSuffix}`));
    } else if (hasAiAnalysis) {
      const pagesNote = source.aiAnalysis.analyzed_pages && source.aiAnalysis.page_count
        ? ` (${source.aiAnalysis.analyzed_pages}/${source.aiAnalysis.page_count}쪽)` : "";
      row.append(el("span", { class: "source-ai-badge analyzed" }, `AI 분석 보존됨${pagesNote}`));
    }
    if (progress && permissions.sourceNavigation) row.append(el("a", {class: "source-match-link", href: `/source-nav/?document=${encodeURIComponent(source.id)}`}, "원문 페이지"));
    if (permissions.canEditTopics || source.own || reportedTopics(source).length) row.append(topicButton(source));
    if (match?.match_count) {
      const label = (match.observation_kind === "ocr" ? "OCR · " : "") + `${locationLabel(match.locator)} 원문 열기`;
      const link = opens(el("button", {
        type: "button", class: "link source-match-link", "data-focus-key": `match:${source.id}`,
        onclick: () => openMatch(match),
      }, label), match);
      // The excerpt and its location are one target. The title still opens the report.
      if (match.preview) row.append(el("span", { class: "source-preview", title: label,
        onclick: event => {
          event.stopPropagation();
          if (event.detail <= 1) link.click();
        } }, ...markedText(match.preview, match.highlights)));
      if (match.notice && !sharedNotice) row.append(el("span", { class: "source-preview note" }, "생략된 수치는 원문에서 확인하세요."));
      const controls = el("div", { class: "source-match-controls" }, link);
      if (match.match_count > 1) {
        const steps = el("span", { class: "source-match-steps" }, `${match.match_index + 1} / ${match.match_count}`);
        for (const [step, label] of [[-1, "이전"], [1, "다음"]]) {
          steps.append(el("button", { type: "button", class: "link", "aria-label": `${source.label} ${label} 일치 위치`,
            "data-focus-key": `match:${source.id}:${step}`, onclick: () => moveSourceMatch(source, match, step) }, label));
        }
        controls.append(steps);
      }
      row.append(controls);
    }
    // Search matches capture a particular result. Always replace them along with selection and status controls.
    if (!match) rowOwners.set(row, { source, version: source.registrationVersion });
    // Route title activation (including the keyboard) and clicks on the rest of the row through one opening.
    row.draggable = true;
    row.title = "문서를 누르거나 원문 확인 칸으로 끌어다 놓으면 원문이 열립니다.";
    row.addEventListener("click", event => {
      if (event.defaultPrevented || event.detail > 1) return;
      const control = event.target.closest("button, a, input, label, [popover], .source-match-controls");
      if (control && control !== title) return;
      hideTopicPreview();
      void openListedReport(source.id, source.label, title);
    });
    row.addEventListener("dragstart", (event) => {
      hideTopicPreview();
      event.dataTransfer.setData(REPORT_DRAG, source.id);
      event.dataTransfer.setData("text/plain", source.label);
      event.dataTransfer.effectAllowed = "copy";
      document.documentElement.setAttribute("data-dragging-report", "");
    });
    row.addEventListener("dragend", () => document.documentElement.removeAttribute("data-dragging-report"));
    return row;
  }

  // 원문 확인 takes a report dragged from the 저장소 list (its preview frame lets the drag through meanwhile).
  const REPORT_DRAG = "application/x-akasha-report";
  const viewerPanel = document.querySelector(".panel.viewer");
  viewerPanel.addEventListener("dragover", (event) => {
    if (!event.dataTransfer.types.includes(REPORT_DRAG)) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "copy";
    viewerPanel.setAttribute("data-drop", "");
  });
  viewerPanel.addEventListener("dragleave", (event) => {
    if (!viewerPanel.contains(event.relatedTarget)) viewerPanel.removeAttribute("data-drop");
  });
  viewerPanel.addEventListener("drop", (event) => {
    const id = event.dataTransfer.getData(REPORT_DRAG);
    viewerPanel.removeAttribute("data-drop");
    document.documentElement.removeAttribute("data-dragging-report");
    if (!id) return;
    event.preventDefault();
    // Only the library's own label may be shown before the opening request resolves.
    void openListedReport(id, sources.get(id)?.label ?? "", null);
  });

  // One transient preview for the entire library. It only reads the already visible catalog.
  const topicPreview = el("div", { id: "source-topic-preview", class: "topic-links", popover: "manual",
    role: "group", "aria-label": "문서 태그", title: "" });
  let previewAnchor = null;
  let previewTimer;

  function hideTopicPreview() {
    clearTimeout(previewTimer);
    previewAnchor = null;
    if (!topicPreview.isConnected) return;
    topicPreview.hidePopover();
    topicPreview.remove();
    topicPreview.replaceChildren();
  }

  function leaveTopicPreview() {
    clearTimeout(previewTimer);
    previewTimer = setTimeout(() => {
      if (!previewAnchor?.matches(":hover, :focus-visible") && !topicPreview.matches(":hover, :focus-within")) {
        hideTopicPreview();
      }
    }, 160);
  }

  function filterByTopic(key) {
    hideTopicPreview();
    onTopic(key);
    $("source-active-tags").querySelector("button")?.focus({ preventScroll: true });
  }

  function topicLinks(source, inPanel = false) {
    const tags = reportedTopics(source);
    const usable = new Set(filterTopics(source));
    return (tags.length ? tags : [null]).map(tag => {
      const name = tag ?? "태그 없음";
      if (tag && !usable.has(tag)) return el("span", { class: "tag" }, name);
      const key = tag ? "tag:" + tag : "none";
      const label = tag ? name + " 태그로 문서 찾기" : "태그 없는 문서 찾기";
      return el("button", { type: "button", class: "secondary topic-link", "aria-label": label,
        title: label, onclick: () => {
          if (inPanel) closeTopicRecommendations();
          filterByTopic(key);
        } }, name);
    });
  }

  function showTopicPreview(button, source) {
    clearTimeout(previewTimer);
    if (previewAnchor === button || !button.isConnected || !button.getClientRects().length) return;
    hideTopicPreview();
    previewAnchor = button;
    topicPreview.replaceChildren(...topicLinks(source));
    // The next Tab enters the preview. Its top-layer position adds no grid cells to the document row.
    button.after(topicPreview);
    topicPreview.showPopover();
    const anchor = button.getBoundingClientRect();
    const { width, height } = topicPreview.getBoundingClientRect();
    const left = Math.min(anchor.left, document.documentElement.clientWidth - width - 8);
    const top = anchor.top >= height + 12 ? anchor.top - height - 4 : anchor.bottom + 4;
    topicPreview.style.left = Math.max(8, left) + "px";
    topicPreview.style.top = Math.max(8, Math.min(top, innerHeight - height - 8)) + "px";
  }

  function topicButton(source) {
    const editable = permissions.canEditTopics || source.own;
    const label = editable ? "태그 관리" : "태그 보기";
    const button = el("button", { type: "button", class: "secondary source-topic-suggest",
      "data-icon": editable ? "ak-topic" : "tag", title: "", "aria-label": label + ": " + source.label,
      "aria-description": reportedTopics(source).join(", ") || "태그 없음",
      ...(editable ? { "aria-controls": "topic-recommendation-panel" } : {}),
      "data-focus-key": "recommendation:" + source.id,
      onclick: () => {
        if (!editable) return showTopicPreview(button, source);
        hideTopicPreview();
        openTopicRecommendations(source, button);
      },
    }, el("span", {}, label));
    button.addEventListener("pointerenter", event => {
      if (event.pointerType !== "mouse") return;
      clearTimeout(previewTimer);
      previewTimer = setTimeout(() => showTopicPreview(button, source), 180);
    });
    button.addEventListener("focus", () => {
      if (button.matches(":focus-visible")) showTopicPreview(button, source);
    });
    button.addEventListener("pointerleave", leaveTopicPreview);
    button.addEventListener("blur", leaveTopicPreview);
    return button;
  }

  topicPreview.addEventListener("pointerenter", () => clearTimeout(previewTimer));
  topicPreview.addEventListener("pointerleave", leaveTopicPreview);
  topicPreview.addEventListener("focusout", leaveTopicPreview);
  document.addEventListener("pointerdown", event => {
    if (!topicPreview.contains(event.target)) hideTopicPreview();
  }, true);
  document.addEventListener("keydown", event => {
    if (event.key !== "Escape" || !previewAnchor) return;
    if (topicPreview.contains(document.activeElement)) previewAnchor.focus({ preventScroll: true });
    hideTopicPreview();
  });
  document.addEventListener("scroll", event => {
    if (event.target !== topicPreview && previewAnchor) hideTopicPreview();
  }, true);
  window.addEventListener("resize", hideTopicPreview);

  function markLibraryDocument(documentId, sourceId = null) {
    if (documentId === openLibraryDocument && sourceId === openingSourceId) return;
    openLibraryDocument = documentId;
    openingSourceId = sourceId;
    for (const row of $("register-list").querySelectorAll("[data-source]")) {
      applyViewerState(row, sources.get(row.dataset.source));
    }
  }

  document.addEventListener("akasha:viewer-opening", event => {
    const { sourceId, documentId } = event.detail || {};
    const id = sourceId || (documentId && [...sources.values()].find(source => source.documentId === documentId)?.id);
    if (id) markLibraryDocument(null, id);
  });
  document.addEventListener("akasha:viewer-document", event => markLibraryDocument(event.detail.documentId));

  return { renderLibrary, markLibraryDocument, topicLinks };
}
