// Opens an original by evidence ID and version through the server's citation URLs.
// The page keeps no copy of the source: the browser loads it straight from the server.
import { ApiError, citation, errorMessage, localUrl, sourceOpening } from "./api.js";
import { $, el, locationLabel, status } from "./dom.js";
import { canMove, moving } from "./motion.js";
import { titleGraphemes } from "./document-list.js";
import { setupPanelPopover } from "./panel-popover.js";
import { markTableColumn } from "./manual_viewer.js";

let pending = null;
let openingReportId = null;
let shownSource = null; // includes previews still loading
const watchers = new Set();
const emptyHistory = () => ({ entries: [null], index: 0 });
let originals = emptyHistory();

export const viewerSource = () => shownSource;
const libraryPages = new WeakSet();
export const readingLibraryPage = () => openingReportId !== null || libraryPages.has(shownSource);

export function keepReading(item) {
  if (item) libraryPages.add(item);
}

// Keep the location and navigation stack, never a copy of the preview or its DOM.
function saveReadingPosition() {
  const entry = originals.entries[originals.index];
  const frame = $("viewer-frame");
  if (entry && entry.item === shownSource && frame?.contentWindow && !frame.hasAttribute("data-loading")) {
    const { scrollX, scrollY } = frame.contentWindow;
    entry.position = { x: scrollX / entry.zoom.scale, y: scrollY / entry.zoom.scale };
  }
}

export function viewerBookmark() {
  saveReadingPosition();
  return originals.entries.some(Boolean) ? originals : null;
}

export function resumeViewer(bookmark) {
  originals = bookmark;
  updateOriginalNavigation();
  return openHistoryEntry(true);
}

export function pruneViewerHistory(keep, bookmarks) {
  for (const stack of new Set([originals, ...bookmarks])) {
    if (!stack) continue;
    for (let i = stack.entries.length - 1; i >= 0; i--) {
      const entry = stack.entries[i];
      if (!entry || keep(entry.item)) continue;
      // Forgetting a visible page must not select a neighbouring document.
      if (i === stack.index) stack.entries[i] = null;
      else {
        stack.entries.splice(i, 1);
        if (i < stack.index) stack.index--;
      }
    }
  }
  updateOriginalNavigation();
}

// Calls back whenever the shown source changes (null once nothing is shown), so the page can mark the
// citation the viewer is showing and clear the mark when the viewer closes or an opening fails.
export const watchViewer = (callback) => { watchers.add(callback); };

function show(source, fromHistory = false) {
  shownSource = source;
  for (const callback of watchers) callback(source, fromHistory);
}

function updateOriginalNavigation() {
  $("viewer-back").disabled = originals.index === 0;
  $("viewer-forward").disabled = originals.index === originals.entries.length - 1;
}

function resetOriginalHistory() {
  originals = emptyHistory();
  updateOriginalNavigation();
}

function recordOriginal(entry) {
  const previous = originals.entries[originals.index];
  if (!previous && !entry) return;
  if (previous && entry
    && previous.item.citation_url === entry.item.citation_url && previous.item.version === entry.item.version
    && previous.passage === entry.passage) {
    // Reopening the same location may supply a fresh citation object.
    originals.entries[originals.index] = entry;
    return;
  }
  originals.index++;
  originals.entries.splice(originals.index, originals.entries.length, entry);
  updateOriginalNavigation();
}

export function stepOriginalHistory(direction) {
  const next = originals.index + direction;
  if (next < 0 || next >= originals.entries.length) return null;
  saveReadingPosition();
  originals.index = next;
  updateOriginalNavigation();
  return openHistoryEntry();
}

async function openHistoryEntry(restoring = false) {
  const entry = originals.entries[originals.index];
  if (!entry) {
    clearPreview();
    return null;
  }
  const { item, title, position, passage } = entry;
  const outcome = await loadSource(item, title, beginOpening({ restoring, item, title }), { record: false, position, passage });
  if (outcome === "denied" || outcome === "refresh_required") resetOriginalHistory();
  return { item, outcome };
}

export function closeViewer(message = "") {
  resetOriginalHistory();
  clearPreview(message);
}

export function dismissViewer() {
  saveReadingPosition();
  clearPreview();
  recordOriginal(null);
}

let titleSize, refreshTitle;
let titleHints = new Map();
let catalogTitles = new Map();

export function setViewerTitleHints(hints, titles) {
  titleHints = hints;
  catalogTitles = titles;
  const current = shownSource && titles.get(shownSource.document_id);
  if (current && current !== $("viewer-full-title").textContent) {
    setViewerTitle(current);
    if ($("viewer-document")) $("viewer-document").textContent = current;
    const position = $("viewer-location")?.textContent;
    if ($("viewer-frame") && position) $("viewer-frame").title = `${current} ${position}`;
    return;
  }
  refreshTitle?.();
}

export function setViewerTitle(title) {
  titleSize?.disconnect();
  titleSize = null;
  refreshTitle = null;
  const heading = $("viewer-title");
  const full = $("viewer-full-title");
  if (full.matches(":popover-open")) full.hidePopover();
  heading.replaceChildren();
  full.textContent = title;
  if (!title) return;
  const parts = Array.from(titleGraphemes.segment(title), part => part.segment);
  const button = el("button", { type: "button", class: "secondary", popovertarget: full.id,
    "aria-label": `${title} 전체 제목 보기`, title }, el("span", {}, title));
  heading.append(button);
  // Keep the edition suffix and avoid cutting a distinguishing word at the split.
  let width = 0;
  let previousHint;
  refreshTitle = () => {
    const hint = titleHints.get(title);
    if (previousHint?.key === hint?.key && previousHint?.prefix === hint?.prefix) return;
    render();
  };
  function render() {
    if (!width) return;
    const hint = titleHints.get(title);
    previousHint = hint;
    const em = parseFloat(getComputedStyle(button).fontSize);
    const edition = /(?:대표 판본|이전 판본 \d+)$/u.exec(title);
    const tail = Math.min(12, Math.max(edition?.[0].length ?? 3, Math.floor((width / em - 1) / 2)));
    const start = Math.max(0, parts.length - tail);
    if (!start) return button.replaceChildren(el("span", {}, title));
    const boundary = parts.findIndex((part, i) => i >= start - 1 && i <= start + 2
      && i < parts.length - 3 && /[\s_·/-]/u.test(part));
    const split = boundary >= 0 ? boundary + 1 : start;
    const end = parts.slice(split).join("");
    // Keep the distinguishing text and edition visible while preserving the full accessible name.
    if (hint?.key && end.length < hint.key.length + hint.suffix.length) {
      const middle = hint.suffix.slice(0, Math.max(0, hint.suffix.length - end.length));
      const clipped = middle && width < 18 * em;
      const separator = clipped && /[_·/-]$/u.test(middle) ? middle.slice(-1) : "";
      button.replaceChildren(el("span", {}, hint.prefix), el("strong", {}, hint.key),
        ...(middle ? [el("span", { class: clipped ? "visually-hidden" : "viewer-middle" },
          middle.slice(0, middle.length - separator.length))] : []),
        el("span", { class: clipped && !separator ? "viewer-tail" : "" }, separator + hint.suffix.slice(middle.length)));
    } else {
      button.replaceChildren(el("span", {}, parts.slice(0, split).join("")), el("span", {}, end));
    }
  }
  titleSize = new ResizeObserver(([entry]) => {
    width = entry.contentRect.width;
    render();
  });
  titleSize.observe(heading);
  full.onbeforetoggle = event => {
    if (event.newState !== "open") return;
    const rect = (heading.closest(".header-links") || heading.closest(".panel-head")).getBoundingClientRect();
    full.style.left = `${rect.left + 8}px`;
    full.style.top = `${rect.bottom + 4}px`;
    full.style.width = `${rect.width - 16}px`;
    full.style.maxHeight = `${Math.max(0, innerHeight - rect.bottom - 16)}px`;
  };
}

function clearPreview(message = "") {
  pending?.abort();
  pending = null;
  openingReportId = null;
  show(null);
  setViewerTitle("");
  $("viewer-status").classList.remove("visually-hidden");
  // Keep a way back to a dismissed document when the toolbar is gone.
  $("original-mode").hidden = true;
  $("viewer-ocr").hidden = $("viewer-ocr").disabled = true;
  $("viewer-empty").append($("viewer-history"), $("original-mode"), $("viewer-ocr"));
  $("viewer-body").replaceChildren();
  $("viewer-close").hidden = true;
  status($("viewer-status"), message);
}

export const sameLocation = (a, b) => Boolean(a && b && a.kind === b.kind && a.number === b.number
  && (!b.capture || (a.capture && a.capture.group === b.capture.group && a.capture.index === b.capture.index
    && JSON.stringify(a.capture.bbox) === JSON.stringify(b.capture.bbox)))
  && (!b.cell || (a.cell && ["table", "row", "column", "header", "row_label"].every(key => a.cell[key] === b.cell[key])))
  && (!b.cell?.bbox || (a.cell?.coordinate_space === b.cell.coordinate_space
    && JSON.stringify(a.cell.bbox) === JSON.stringify(b.cell.bbox)
    && JSON.stringify(a.cell.glyph_bbox) === JSON.stringify(b.cell.glyph_bbox)))
  && (!b.observation || (a.observation &&
    ["source_cell_id", "table", "row", "column", "raw"].every(key => a.observation[key] === b.observation[key])
    && JSON.stringify(a.observation.bbox) === JSON.stringify(b.observation.bbox)))
  && (!b.native || (a.native &&
    ["structure", "slide_part", "shape_id", "row", "column", "chart_part", "series_index", "category_index"]
      .every(key => a.native[key] === b.native[key]))));

function samePdfPreviewBounds(selected, box) {
  try {
    return JSON.stringify(JSON.parse(selected?.dataset.bbox || "null")) === JSON.stringify(box);
  } catch {
    return false;
  }
}

// Confirms access and that the citation still points where the search result said.
export async function checkedCitation(item, signal) {
  const detail = await citation(item.citation_url, signal);
  if (detail.status !== "ready") throw new ApiError(detail.status || "invalid_response");
  if (detail.evidence_id !== item.evidence_id || detail.version !== item.version) {
    throw new ApiError("version_mismatch");
  }
  if (!sameLocation(detail.locator, item.locator)) throw new ApiError("invalid_response");
  if (item.navigation_cell && ["source_cell_id", "table", "row", "column", "shape", "series", "category"]
    .some(key => detail.locator.observation?.[key] !== item.navigation_cell[key])) {
    throw new ApiError("invalid_response");
  }
  return detail;
}

// The same citation without a cell, observation or native position: the page,
// section or slide text, which DEC-1 keeps while a reading awaits refresh.
function wholeLocation(item) {
  const url = new URL(localUrl(item.citation_url), "http://local");
  for (const key of [...url.searchParams.keys()]) {
    if (key !== "version" && key !== "current") url.searchParams.delete(key);
  }
  const { kind, number, printed_label } = item.locator;
  return { ...item, citation_url: url.pathname + url.search, locator: { kind, number, printed_label },
    navigation_cell: undefined };
}

// Returns "opened", "denied", "refresh_required", "failed" or "superseded".
// `origin` is the element that was pressed to get here, when it names the place (a citation button, or the
// place label of an evidence card): the preview arrives as a move in which that element travels to the place
// label of the viewer (styles.css, data-flying). The check and the preview are the same with or without it.
export function openSource(item, title, origin = null, passage = "", retry = null) {
  saveReadingPosition();
  return loadSource(item, title, beginOpening({ item, title }), { origin, passage, retry });
}

function beginOpening({ restoring = false, sourceId = null, item, title }) {
  const sameEdition = item && shownSource && shownSource.document_id === item.document_id && shownSource.version === item.version;
  const toolbar = sameEdition && $("viewer-body").querySelector(".viewer-tools");
  // Clear the previous selection before the library marks the next one as pending.
  clearPreview();
  const controller = new AbortController();
  pending = controller;
  openingReportId = sourceId;
  document.dispatchEvent(new CustomEvent("akasha:viewer-opening", {
    detail: { restoring, sourceId, documentId: item?.document_id },
  }));
  setViewerTitle(catalogTitles.get(item?.document_id) || title);
  $("viewer-close").hidden = false;
  $("viewer-status").append(el("span", { class: "viewer-opening" },
    el("span", { class: "task-spinner", "aria-hidden": "true" }), "원문 여는 중"));
  if (item) {
    // Keep page controls in place without carrying over the old preview or its download links.
    if (toolbar) {
      toolbar.querySelector("[popover]")?.remove();
      toolbar.inert = true;
      const page = toolbar.querySelector(".pager input");
      if (page) page.value = String(item.locator.number);
      for (const control of toolbar.querySelectorAll("button, input")) control.disabled = true;
      $("viewer-body").append(toolbar);
    }
    $("viewer-body").append(standIn(!toolbar));
  }
  return controller;
}

async function loadSource(item, title, controller, { origin = null, record = true, position = null, passage = "", retry } = {}) {
  show(item, !record);
  const from = canMove() ? origin : null;
  from?.setAttribute("data-flying", "");
  try {
    const detail = await checkedCitation(item, controller.signal);
    if (controller.signal.aborted) return "superseded";
    // Pages of the same document version share magnification, but keep their own scroll position.
    const zoom = originals.entries.find(entry => entry && entry.item.document_id === item.document_id
      && entry.item.version === item.version)?.zoom ?? { scale: 1 };
    let frame = null;
    const showPage = () => {
      from?.removeAttribute("data-flying");
      // A newer press may have taken the viewer over while this move was being prepared.
      if (!controller.signal.aborted) frame = render(detail, title, zoom, controller.signal);
    };
    // Without a visible citation to animate, a view transition would only block early taps.
    if (from) await moving("open", showPage);
    else showPage();
    if (!frame) return "superseded";
    const verified = await loaded(frame, detail, controller.signal, Boolean(item.navigation_cell));
    if (controller.signal.aborted) return "superseded";
    if (verified && item.table_review && detail.locator.kind === "page" && !detail.locator.capture) {
      const note = el("span", { class: "note", role: "status" });
      const mark = el("button", { type: "button", class: "link", id: "viewer-mark-column",
        "aria-controls": "viewer-frame", onclick: () => markTableColumn(frame, detail, mark, note) }, "열 직접 표시");
      frame.before(el("div", { class: "review-actions" }, mark, note));
    }
    const { cell, observation, native, visual_region } = detail.locator;
    const needsFocus = verified && passage && !cell && !observation && !native && !visual_region && !detail.locator.capture;
    const missingFocus = needsFocus && !highlightPassage(frame, passage);
    if (position && verified) frame.contentWindow.scrollTo(position.x * zoom.scale, position.y * zoom.scale);
    const where = locationLabel(detail.locator);
    status($("viewer-status"), verified
      ? `${where} 화면을 열었습니다. 미리보기의 판본·위치가 인용과 일치합니다.`
      : `${where} · 위치 확인 필요`);
    if (missingFocus) {
      const note = $("viewer-status");
      note.replaceChildren(el("span", { class: "visually-hidden" }, note.textContent + " "), "문장 위치 미확인");
    }
    // 2026-12-09 lead: a confirmed opening is not written on screen (screen readers still hear it); a place the
    // preview could not confirm stays visible.
    $("viewer-status").classList.toggle("visually-hidden", verified && !missingFocus);
    if (record) recordOriginal({ item, title, zoom, passage });
    openingReportId = null;
    document.dispatchEvent(new CustomEvent("akasha:viewer-document", { detail: { documentId: item.document_id } }));
    return "opened";
  } catch (error) {
    if (controller.signal.aborted) return "superseded";
    clearPreview();
    if (record) recordOriginal(null);
    status($("viewer-status"), errorMessage(error), true);
    if (error.code === "observation_revision_stale") {
      const whole = wholeLocation(item);
      $("viewer-body").append(el("button", { type: "button", class: "secondary", id: "viewer-whole",
        onclick: () => openSource(whole, title) }, `${locationLabel(whole.locator)} 원문 열기`));
      $("viewer-close").hidden = false;
      return "refresh_required";
    }
    showRecovery(error, retry ?? (() => openSource(item, title, null, passage)));
    return error.code === "not_found_or_denied" ? "denied" : "failed";
  } finally {
    from?.removeAttribute("data-flying");
  }
}

function showRecovery(error, retry) {
  const temporary = error.httpStatus >= 500 || ["server_unreachable", "invalid_response", "request_failed"].includes(error.code);
  const actions = el("div", { class: "viewer-recovery" });
  if (temporary && retry) {
    actions.append(el("button", { type: "button", id: "viewer-retry", onclick: retry }, "다시 시도"));
  }
  actions.append(el("button", { type: "button", class: "secondary", id: "viewer-library", onclick: () => {
    $("viewer-close").click();
    queueMicrotask(() => document.dispatchEvent(new Event("akasha:show-library")));
  } }, "문서 목록으로"));
  $("viewer-body").append(actions);
  $("viewer-close").hidden = false;
}

// Reserve the toolbar on the first opening, before its page count and zoom are known.
function standIn(needsTools) {
  return el("div", { class: "skeleton viewer-skeleton", "aria-hidden": "true" },
    needsTools ? el("i", { class: "tools" }) : null, el("i", { class: "paper" }));
}

// Previews are HTML derived from untrusted documents, so the frame never runs scripts.
function render(detail, title, zoom, signal) {
  title = catalogTitles.get(detail.document_id) || title;
  const where = locationLabel(detail.locator);
  const pageControls = pager(detail, title, signal);
  const location = el("p", { class: "location", id: "viewer-location" }, where);
  const preview = localUrl(detail.preview_url);
  const frame = el("iframe", { id: "viewer-frame", sandbox: "allow-same-origin", title: `${title} ${where}` });
  frame.dataset.src = preview;
  frame.dataset.loading = ""; // until its preview has loaded (styles.css)
  // The page turner shows the current number when a document has multiple positions.
  location.hidden = Boolean(pageControls && !(detail.locator.cell || detail.locator.observation || detail.locator.native));
  // Keep focus and the full-title popover if the list already supplied this heading.
  if ($("viewer-full-title").textContent !== title) setViewerTitle(title);
  const links = globalThis.AkashaStatic ? globalThis.AkashaStatic.links(detail) : el("p", { class: "links" },
    el("a", { id: "viewer-open", href: preview, target: "_blank", rel: "noopener", "data-icon": "external-link" },
      "새 탭에서 열기"),
    el("a", { id: "viewer-download", href: localUrl(detail.download_url), download: "", "data-icon": "download" }));
  const { controls, reset } = zoomTools(frame, zoom, detail.locator.capture);
  const more = el("button", { type: "button", class: "secondary icon-button", id: "viewer-more",
    "aria-controls": "viewer-options", "aria-expanded": "false", popovertarget: "viewer-options",
    "aria-label": "원문 도구 더보기", title: "원문 도구 더보기", "data-icon": "ak-more" });
  const menu = el("div", { class: "panel-popover", id: "viewer-options", popover: "auto",
    role: "group", "aria-label": "원문 도구" }, reset, $("viewer-history"));
  $("original-mode").hidden = detail.locator.kind !== "page";
  menu.append($("original-mode"), $("viewer-ocr"));
  // Move existing links so their original href, download guards and static-file handlers survive.
  for (const link of links.querySelectorAll("a")) {
    if (link.id === "viewer-download") link.textContent = "원본 파일 내려받기";
    menu.append(link);
  }
  setupPanelPopover(more, menu);
  $("viewer-body").replaceChildren(
    el("h3", { id: "viewer-document", class: "visually-hidden" }, title),
    location,
    el("div", { class: "viewer-tools" }, pageControls, controls, more, menu),
    ...(links.childElementCount ? [links] : []),
    el("p", { id: "viewer-page-error", class: "status error", role: "alert" }),
    // Nothing under the page (2026-12-10 lead: the page-number note and the version digest under 자세히 removed).
    frame);
  $("viewer-close").hidden = false;
  return frame;
}

// The page turner, as in a PDF reader (2026-12-09 user: 좌우 화살표, 현재 쪽과 끝 쪽, 쪽 번호를 넣어 넘어가기).
// The server lists the report's positions with the citation (`positions`) and answers citations/{id}/goto with
// the details of another position of the same report, under the same access and version checks; that position
// then opens like any citation, so the viewer never shows a page it has not checked.
const UNITS = { page: "쪽", slide: "슬라이드", section: "절", sheet: "구간" };

function pager(detail, title, previewSignal) {
  const positions = Array.isArray(detail.positions) ? detail.positions.filter(Number.isInteger) : [];
  const { number, kind } = detail.locator;
  const at = positions.indexOf(number);
  if (positions.length < 2 || at < 0) return null;
  const unit = UNITS[kind] || "쪽";
  const last = positions.at(-1);
  const input = el("input", { id: "viewer-page", type: "number", inputmode: "numeric", min: String(positions[0]),
    max: String(last), value: String(number), "aria-label": `${unit} 번호 (끝 ${last})`, "aria-describedby": "viewer-page-error" });
  let move = null;
  const progress = el("span", { class: "page-progress", role: "status" });
  function cancelMove() {
    if (move) {
      clearTimeout(move.timer);
      if (move.trigger !== input) move.trigger.removeAttribute("aria-disabled");
      progress.textContent = "";
    }
    move?.controller.abort();
    move = null;
    input.removeAttribute("aria-busy");
  }
  previewSignal.addEventListener("abort", cancelMove, { once: true });
  function pageError(message = "", invalid = Boolean(message)) {
    $("viewer-page-error").textContent = message;
    if (invalid) input.setAttribute("aria-invalid", "true");
    else input.removeAttribute("aria-invalid");
  }
  async function jump(target, trigger = input) {
    if (previewSignal.aborted || move?.target === target) return;
    cancelMove();
    pageError();
    if (!Number.isInteger(target) || target < positions[0] || target > last) {
      input.value = String(number);
      const rejected = Number.isFinite(target) ? `입력한 번호(${target})로 이동할 수 없습니다. ` : "";
      pageError(`${rejected}${unit} 번호는 ${positions[0]}~${last} 사이의 정수로 입력하세요. 현재 번호는 ${number}입니다.`, false);
      return;
    }
    if (target === number) return;
    const controller = new AbortController();
    if (trigger !== input) trigger.setAttribute("aria-disabled", "true");
    const timer = setTimeout(() => { progress.textContent = `${target}${unit} 이동 중`; }, 180);
    move = { target, controller, trigger, timer };
    const signal = AbortSignal.any([previewSignal, controller.signal]);
    input.setAttribute("aria-busy", "true");
    let item;
    try {
      item = await pageAt(detail, target, signal);
    } catch (error) {
      if (signal.aborted) return;
      cancelMove();
      input.value = String(number);
      if (error.code === "position_unavailable") pageError(`${target}${unit}에서 읽을 수 있는 내용을 찾지 못했습니다.`);
      else if (error.httpStatus >= 500) pageError(`${target}${unit} 이동에 실패했습니다. 잠시 후 다시 시도하세요.`);
      else pageError(errorMessage(error));
      return;
    }
    if (signal.aborted) return;
    const restoreFocus = document.activeElement === trigger && trigger.matches(":focus-visible");
    const icon = trigger.dataset.icon;
    if (readingLibraryPage()) libraryPages.add(item);
    const outcome = await openSource(item, title);
    if (restoreFocus && document.activeElement === document.body) {
      if (outcome === "opened") {
        const next = icon && $("viewer-body").querySelector(`.pager button[data-icon="${icon}"]:enabled`);
        (next || $("viewer-page"))?.focus({ preventScroll: true });
      } else if (outcome !== "superseded") {
        ($("viewer-retry") || $("viewer-library") || $("viewer-whole"))?.focus({ preventScroll: true });
      }
    }
  }
  const tool = (icon, label, target) => el("button", { type: "button", class: "secondary icon-button", "data-icon": icon,
    "aria-label": label, title: label, ...(target == null ? { disabled: "" } : {}), onclick: event => void jump(target, event.currentTarget) });
  input.addEventListener("keydown", event => {
    if (event.key === "Escape" && (move || input.value !== String(number) || $("viewer-page-error").textContent)) {
      event.preventDefault();
      cancelMove();
      input.value = String(number);
      pageError();
    } else if (event.key === "Enter") {
      event.preventDefault();
      void jump(input.valueAsNumber);
    }
  });
  input.addEventListener("input", () => { cancelMove(); pageError(); });
  input.addEventListener("change", () => void jump(input.valueAsNumber));
  return el("div", { class: "pager", role: "group", "aria-label": `${unit} 넘기기` },
    tool("chevron-left", `이전 ${unit}`, positions[at - 1]),
    input, el("span", { class: "pager-total", id: "viewer-page-total" }, `/ ${last}`),
    tool("chevron-right", `다음 ${unit}`, positions[at + 1]), progress);
}

// Library selections and drops open the first page unless the same edition is already on screen.
export async function openReport(sourceId, title, retry, resume = null) {
  if (sourceId === openingReportId) return "superseded";
  // Save the actual page before clearing the frame. Reuse it only after the server
  // confirms the same document and edition, then recheck its citation as usual.
  const previous = viewerBookmark()?.entries[originals.index];
  const current = resume && originals.entries.includes(resume) ? resume
    : previous && previous.item === shownSource ? previous : null;
  const tryAgain = retry && (() => retry(current));
  const controller = beginOpening({ sourceId, title });
  let first;
  try {
    first = await sourceOpening(sourceId, controller.signal);
    if (first?.status !== "ready") throw new ApiError(first?.status || "invalid_response");
    if (!first.locator) throw new ApiError("invalid_response");
  } catch (error) {
    if (controller.signal.aborted) return "superseded";
    clearPreview();
    recordOriginal(null);
    status($("viewer-status"), error.code === "position_unavailable"
      ? "이 보고서에는 글을 읽은 쪽이 없어 열 수 없습니다." : errorMessage(error), true);
    showRecovery(error, tryAgain);
    return "failed";
  }
  if (controller.signal.aborted) return "superseded";
  if (current && originals.entries.includes(current)
      && current.item.document_id === first.document_id && current.item.version === first.version) {
    const item = current.passage ? { ...current.item } : current.item;
    libraryPages.add(item);
    return loadSource(item, title, controller, { position: current.position, retry: tryAgain });
  }
  const item = { evidence_id: first.evidence_id, document_id: first.document_id, version: first.version,
    locator: first.locator, citation_url: first.citation_url };
  libraryPages.add(item);
  return loadSource(item, title, controller, { retry: tryAgain });
}

async function pageAt(detail, number, signal) {
  const preview = new URL(localUrl(detail.preview_url), "http://local");
  const query = new URLSearchParams({ version: detail.version });
  if (preview.searchParams.get("current") === "1") query.set("current", "1");
  const base = preview.pathname.replace(/\/preview$/, "");
  const next = await citation(`${base}/goto?${query}&number=${number}`, signal);
  if (next?.status !== "ready" || !next.evidence_id || next.locator?.number !== number || next.locator.kind !== detail.locator.kind
      || next.version !== detail.version || next.document_id !== detail.document_id) throw new ApiError("invalid_response");
  // The server binds an image-only position to a signed link. Reconstructing it
  // from the evidence ID alone would reopen the nearest indexed page.
  const link = next.locator.display_only ? next.citation_url : `${base.replace(/[^/]+$/, next.evidence_id)}?${query}`;
  if (!link) throw new ApiError("invalid_response");
  return { evidence_id: next.evidence_id, document_id: next.document_id, version: next.version,
    locator: next.locator, citation_url: link };
}

// Distance from the selected image region to the center of the current preview.
function captureOffset(frame, image, box) {
  const rect = image.getBoundingClientRect();
  const [left, top, right, bottom] = box ?? [0, 0, 1, 1];
  return [
    rect.left + rect.width * (left + right) / 2 - frame.clientWidth / 2,
    rect.top + rect.height * (top + bottom) / 2 - frame.clientHeight / 2,
  ];
}

// Enlarges or shrinks the preview inside its frame. Only the size on screen changes: the preview's content,
// its marked position and the version check are untouched.
function zoomTools(frame, zoom, capture) {
  const shown = el("output", { id: "viewer-zoom", class: "zoom-level", "aria-live": "polite" });
  const apply = (next) => {
    zoom.scale = Math.min(3, Math.max(0.5, Math.round(next * 4) / 4));
    const root = frame.contentDocument?.documentElement;
    if (root) {
      // Let readers pan away. Only follow a verified selection whose center was still visible.
      const image = capture && !frame.hasAttribute("data-loading") && root.querySelector("#cited-visual-region img");
      const [dx, dy] = image ? captureOffset(frame, image, capture.bbox) : [];
      root.style.zoom = String(zoom.scale);
      // Responsive images otherwise shrink to fit the zoomed viewport again.
      if (capture || root.querySelector('main[data-kind="page"] img')) root.style.width = `${zoom.scale * 100}%`;
      if (image && Math.abs(dx) <= frame.clientWidth / 2 && Math.abs(dy) <= frame.clientHeight / 2) {
        frame.contentWindow.scrollBy(...captureOffset(frame, image, capture.bbox));
      }
    }
    smaller.disabled = zoom.scale === 0.5;
    larger.disabled = zoom.scale === 3;
    shown.textContent = `${Math.round(zoom.scale * 100)}%`;
  };
  const tool = (icon, label, run) => el("button", { type: "button", class: "secondary icon-button", "data-icon": icon,
    "aria-label": label, title: label, onclick: run });
  const smaller = tool("zoom-out", "미리보기 축소", () => apply(zoom.scale - 0.25));
  const larger = tool("zoom-in", "미리보기 확대", () => apply(zoom.scale + 0.25));
  frame.addEventListener("load", () => apply(zoom.scale));
  apply(zoom.scale);
  return {
    controls: el("div", { class: "zoom-tools", role: "group", "aria-label": "미리보기 크기" }, smaller, shown, larger),
    reset: el("button", { type: "button", class: "link", "data-icon": "rotate-ccw",
      onclick: () => apply(1) }, "원래 크기 (100%)"),
  };
}

// The preview is a separate document. Escape inside it and on its toolbar uses the same close action.
export function closeViewerOnEscape(event) {
  if (event.key !== "Escape" || event.defaultPrevented || event.isComposing || $("viewer-close").hidden
      || document.querySelector("dialog[open], :popover-open")) return;
  event.preventDefault();
  $("viewer-close").click();
}

// Resolves true when the preview itself states the cited version and location, false when it states none.
function loaded(frame, detail, signal, navigationCell) {
  return new Promise((resolve, reject) => {
    signal.addEventListener("abort", () => resolve(false), { once: true });
    frame.addEventListener("load", () => {
      delete frame.dataset.loading;
      const inner = frame.contentDocument;
      if (!inner?.body) return reject(new ApiError("invalid_response"));
      const failure = failureBody(inner.body.textContent);
      if (failure) return reject(new ApiError(failure));
      inner.addEventListener("keydown", closeViewerOnEscape, { signal });
      fit(inner, signal);
      const mark = inner.querySelector("main[data-version]");
      // The page turner above already says which page this is: the preview's own page heading is not repeated.
      if (mark?.dataset.kind === "page") mark.querySelector(":scope > h1")?.setAttribute("hidden", "");
      if (!mark) return resolve(false);
      const { version, kind, number } = mark.dataset;
      const matches = version === detail.version && kind === detail.locator.kind
        && Number(number) === detail.locator.number;
      if (matches && detail.locator.capture) {
        const figure = inner.getElementById("cited-visual-region");
        const image = figure?.querySelector("img");
        const box = detail.locator.capture.bbox;
        if (!image?.naturalWidth || (kind === "page" && !samePdfPreviewBounds(figure, box))) {
          return reject(new ApiError("preview_mismatch"));
        }
        if (!box) figure.style.outline = "2px solid var(--scope-ink, #145ea8)";
        frame.contentWindow.scrollBy(...captureOffset(frame, image, box));
        return resolve(true);
      }
      const cell = detail.locator.cell || detail.locator.observation;
      if (matches && cell && navigationCell && kind !== "page") {
        const item = inner.getElementById("cited-observation");
        if (item?.dataset.sourceCell !== cell.source_cell_id) return reject(new ApiError("preview_mismatch"));
        item.scrollIntoView({ block: "center" });
        return resolve(true);
      }
      if (matches && cell) {
        const selected = inner.getElementById("cited-cell");
        const positionMatches = kind === "page"
          ? Number(selected?.dataset.row) === cell.row && Number(selected?.dataset.table) === cell.table
            && samePdfPreviewBounds(selected,cell.bbox)
          : Number(selected?.closest("tr")?.dataset.row) === cell.row
            && Number(selected?.dataset.table ?? selected?.closest("table")?.dataset.table) === cell.table;
        if (!positionMatches || Number(selected?.dataset.column) !== cell.column) {
          return reject(new ApiError("preview_mismatch"));
        }
        selected.scrollIntoView({ block: "center" });
      }
      const native = detail.locator.native;
      if (matches && native) {
        const selected = inner.getElementById("cited-native");
        const axes = native.structure === "table" ? { row: native.row, column: native.column }
          : { series: native.series_index, category: native.category_index };
        if (!selected || Number(selected.dataset.shape) !== native.shape_id
            || Object.entries(axes).some(([key, index]) => Number(selected.dataset[key]) !== index)) {
          return reject(new ApiError("preview_mismatch"));
        }
        selected.scrollIntoView({ block: "center" });
      }
      return matches ? resolve(true) : reject(new ApiError("preview_mismatch"));
    });
    // The HTML version (html/engine.js) has no server: it hands the preview over as the frame's own document.
    const local = globalThis.AkashaStatic?.preview;
    if (local) local(frame.dataset.src).then((html) => { frame.srcdoc = html; }, reject);
    else frame.setAttribute("src", frame.dataset.src);
  });
}

// Only mark a unique match in the verified preview's own text, never infer coordinates on a bitmap.
function highlightPassage(frame, passage) {
  const inner = frame.contentDocument;
  const needle = passage.replace(/\s/g, "");
  if (!needle) return;
  const root = inner.querySelector("main[data-version]");
  const blocks = root.dataset.kind === "section" ? "article[data-paragraph] > p:first-of-type, td, th" : ":scope > pre";
  let match;
  for (const block of root.querySelectorAll(blocks)) {
    const walker = inner.createTreeWalker(block, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      const text = node.data.replace(/\s/g, "");
      const index = text.indexOf(needle);
      if (index < 0) continue;
      if (match || text.indexOf(needle, index + 1) >= 0) return;
      match = { node, index };
    }
  }
  if (!match) return;
  const { node, index } = match;
  const range = inner.createRange();
  let count = 0;
  for (let offset = 0; offset < node.length; offset++) {
    if (/\s/.test(node.data[offset])) continue;
    if (count === index) range.setStart(node, offset);
    if (++count === index + needle.length) {
      range.setEnd(node, offset + 1);
      break;
    }
  }
  const mark = inner.createElement("mark");
  mark.className = "passage-focus";
  mark.style.backgroundColor = "var(--highlight)";
  mark.style.color = "var(--highlight-ink)";
  range.surroundContents(mark);
  const view = frame.contentWindow;
  const rect = mark.getBoundingClientRect();
  view.scrollBy(0, rect.top - Math.max(12, (view.innerHeight - rect.height) / 2));
  return true;
}

function failureBody(text) {
  try {
    const body = JSON.parse(text);
    return body.status === "denied" || body.status === "failed" ? body.error || body.status : null;
  } catch {
    return null;
  }
}

// Use the same bundled face for server and standalone previews, including an embedded data URL.
let previewFont;
function addPreviewFont(inner) {
  if (!previewFont) {
    for (const sheet of document.styleSheets) {
      let rules;
      try { rules = sheet.cssRules; } catch { continue; }
      const font = [...rules].find(rule => rule instanceof CSSFontFaceRule
        && rule.style.fontFamily.includes("Pretendard Variable"));
      if (!font) continue;
      previewFont = new FontFace("Pretendard Variable", font.style.getPropertyValue("src"), {
        weight: "45 920", display: "swap",
      });
      break;
    }
  }
  if (previewFont) inner.fonts.add(previewFont);
}

// The sandboxed preview has its own document. Only style extracted text and its surroundings.
function fit(inner, signal) {
  const root = inner.documentElement;
  function updateColors() {
    const theme = getComputedStyle(document.documentElement);
    for (const name of ["--surface", "--ink", "--ink-2", "--line", "--highlight", "--highlight-ink", "--text"]) {
      root.style.setProperty(name, theme.getPropertyValue(name));
    }
  }
  updateColors();
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", updateColors, { signal });
  addPreviewFont(inner);
  const style = inner.createElement("style");
  style.textContent = `
    :root { color-scheme: light dark; background: var(--surface); color: var(--ink); }
    body { margin: 0; font: 400 15px/1.75 var(--text); word-break: keep-all; overflow-wrap: anywhere; }
    main { padding: 16px; }
    main[data-kind="page"] { padding: 8px; }
    h1 { margin: 0 0 16px; font-size: 17px; line-height: 1.45; font-weight: 650;
      letter-spacing: -.02em; text-wrap: balance; }
    h2 { margin: 16px 0 4px; font-size: 13px; line-height: 1.5; font-weight: 550;
      color: var(--ink-2); font-variant-numeric: tabular-nums; }
    p { margin: 0 0 8px; }
    article[data-paragraph] + article[data-paragraph] { margin-top: 16px; }
    mark.passage-focus { border-radius: 2px; }
    img { display: block; max-width: 100%; height: auto; background-color: white; }
    figure { margin-inline: 0; }
    pre { white-space: pre-wrap; overflow-wrap: anywhere; font: inherit; color: inherit;
      margin: 16px 8px 8px; padding-top: 12px; border-top: 1px solid var(--line); }
    :is(td, th).cited, mark { background: var(--highlight); color: var(--highlight-ink); }
  `;
  inner.head.append(style);
}
