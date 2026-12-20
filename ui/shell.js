// Page chrome around the research screen: folding the sources panel, dragging panel widths, workspace actions,
// a question box that grows with its text, and a tooltip for chart points.
// It only presses the controls app.js already offers and reads what is on the page; it makes no request
// and keeps nothing between visits (no browser storage).
import { $, el, onWorkspaceKeydown } from "./dom.js";
import { moving } from "./motion.js";
import { closeBook } from "./book-layer.js";

const main = document.querySelector("main");
const desktop = matchMedia("(min-width: 1181px)");
const wide = () => desktop.matches;

// The three-column header uses the same controls as the stacked panels. Keep the
// search value, selection, document title and their event listeners across resizes.
function placePanelHeaders() {
  const search = $("source-search");
  const heading = $("viewer-heading");
  const focus = document.activeElement;
  const restore = search.contains(focus) || heading.contains(focus);
  if (desktop.matches) {
    $("sources-toggle").after(search);
    $("viewer-toggle").before(heading);
  } else {
    $("source-search-status").before(search);
    $("viewer-panel").prepend(heading);
  }
  if (restore && focus.isConnected) focus.focus({ preventScroll: true });
}
desktop.addEventListener("change", placePanelHeaders);
placePanelHeaders();

// ---- Sources panel: fold and unfold (Ctrl+B) ---------------------------------------------------------------

// The panels move to their new places (motion.js). `folded` is what was asked for last; the page follows it,
// a frame later while a move is being prepared, so two quick presses still end where two presses should.
let folded = false;
let viewerNeedsSpace = false;
const compactSplit = matchMedia("(min-width: 761px) and (max-width: 1180px) and (max-height: 840px)");
const sourcesToggle = $("sources-toggle");
const sourcesFolded = () => folded || viewerNeedsSpace;
function showFold() {
  const hidden = sourcesFolded();
  const focus = document.activeElement;
  const returnFocus = hidden && ($("sources-panel").contains(focus) || $("source-search").contains(focus));
  main.toggleAttribute("data-sources-folded", hidden);
  $("settings-show-library").checked = !hidden;
  const label = hidden ? "문서 목록 표시" : "문서 목록 숨기기";
  sourcesToggle.setAttribute("aria-expanded", String(!hidden));
  sourcesToggle.setAttribute("aria-label", label);
  sourcesToggle.title = label + " (Ctrl+B)";
  if (returnFocus && sourcesToggle.getClientRects().length) sourcesToggle.focus({ preventScroll: true });
  if (!hidden) fitPanelWidths();
}
function foldSources(next, atOnce = false) {
  folded = next;
  if (!next && viewerNeedsSpace) {
    setViewerExpanded(false);
    showPane("sources");
  }
  if (atOnce) showFold();
  else void moving("panels", showFold);
}
sourcesToggle.addEventListener("click", () => foldSources(!sourcesFolded()));

const viewerToggle = $("viewer-toggle");
let viewerExpanded = true;
function setViewerExpanded(expanded) {
  viewerExpanded = expanded;
  if (main.hasAttribute("data-viewer-folded") === !expanded) return;
  main.toggleAttribute("data-viewer-folded", !expanded);
  viewerToggle.setAttribute("aria-expanded", String(expanded));
  const label = expanded ? "원문 접기" : "원문 펼치기";
  viewerToggle.setAttribute("aria-label", label);
  viewerToggle.title = label;
  syncViewerSpace();
  if (expanded) fitPanelWidths();
}
// A short split screen can fit one usable right pane. Keep the user's fold preference
// separate so closing a document or widening the window restores the previous layout.
function syncViewerSpace() {
  const needed = compactSplit.matches && !main.hasAttribute("data-viewer-folded")
    && (Boolean($("viewer-body").childElementCount) || !$("viewer-close").hidden);
  if (needed === viewerNeedsSpace) return;
  viewerNeedsSpace = needed;
  showFold();
}
const viewerLayout = new MutationObserver(syncViewerSpace);
viewerLayout.observe($("viewer-body"), { childList: true });
viewerLayout.observe($("viewer-close"), { attributes: true, attributeFilter: ["hidden"] });
compactSplit.addEventListener("change", syncViewerSpace);
syncViewerSpace();
viewerToggle.addEventListener("click", () => {
  viewerExpanded = !viewerExpanded;
  void moving("panels", () => {
    setViewerExpanded(viewerExpanded);
    if (viewerNeedsSpace) showPane("viewer");
    else if (!viewerExpanded && currentPane === "viewer") showPane(folded ? "chat" : viewerOrigin);
  });
});
// Narrow screens keep all three panels mounted so drafts, selections and previews survive navigation.
const phone = matchMedia("(max-width: 760px)");
const mobileNav = $("mobile-nav");
let currentPane = "chat";
let viewerOrigin = "chat";
function showPane(pane) {
  if (pane === "viewer" && currentPane !== "viewer") viewerOrigin = currentPane;
  currentPane = pane;
  if (!phone.matches) return;
  main.dataset.pane = pane;
  for (const button of mobileNav.children) {
    if (button.dataset.pane === pane) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  }
}
function syncPanes() {
  if (phone.matches) showPane(currentPane);
  else delete main.dataset.pane;
}
syncPanes();
phone.addEventListener("change", syncPanes);
mobileNav.addEventListener("click", event => {
  const button = event.target.closest("button");
  if (button) showPane(button.dataset.pane);
});
document.addEventListener("akasha:viewer-opening", event => {
  // Restoring a bookmark must not take the user away from the chat they just selected.
  if (phone.matches && event.detail?.restoring) return;
  setViewerExpanded(true);
  showPane("viewer");
});
$("viewer-close").addEventListener("click", () => {
  if (currentPane === "viewer") showPane(viewerOrigin);
}, true);
$("source-search").addEventListener("focusin", () => showPane("sources"));
$("viewer-heading").addEventListener("focusin", () => showPane("viewer"));
main.addEventListener("focusin", event => {
  if (phone.matches) return;
  const panel = event.target.closest("main > .panel");
  if (panel) showPane(panel.id.replace("-panel", ""));
});
document.addEventListener("akasha:ask", () => showPane("chat"));
function focusChat() {
  showPane("chat");
  const rail = $("chat-tabs");
  if (rail.matches(":popover-open")) rail.hidePopover();
  const target = $("question").getClientRects().length && !$("question").disabled
    ? $("question") : phone.matches ? $("chat-tabs-toggle") : rail.querySelector('[aria-selected="true"]');
  target.focus({ preventScroll: true });
}
document.addEventListener("akasha:focus-chat", focusChat);
document.querySelector(".chat-dock").addEventListener("click", () => showPane("chat"), true);
$("current-open").addEventListener("click", () => showPane("chat"));

// The native close event can arrive after the next click or shortcut.
// Only restore the default focus if the user hasn't moved elsewhere.
function trackDialogFocus(dialog) {
  let previous;
  dialog.addEventListener("beforetoggle", event => {
    if (event.newState === "open") previous = document.activeElement;
  });
  return () => !previous || document.activeElement === previous || document.activeElement === document.body
    || dialog.contains(document.activeElement);
}

const settings = $("settings-panel");
const restoreSettingsFocus = trackDialogFocus(settings);
const settingsTabs = [...settings.querySelectorAll('[role="tab"]')];
const settingsContent = settings.querySelector(".settings-content");
const compactTabs = matchMedia("(max-width: 620px)");
let settingsOpener;

function syncSettingsNavigation() {
  settings.querySelector(".settings-tabs").setAttribute("aria-orientation", compactTabs.matches ? "horizontal" : "vertical");
  if (settings.open) {
    settingsTabs.find(tab => tab.getAttribute("aria-selected") === "true")
      ?.scrollIntoView({ block: "nearest", inline: "nearest" });
  }
}
compactTabs.addEventListener("change", syncSettingsNavigation);

function showSettingsTab(tab) {
  if (tab.hidden) tab = $("settings-tab-general");
  for (const item of settingsTabs) {
    const selected = item === tab;
    item.setAttribute("aria-selected", String(selected));
    item.tabIndex = selected ? 0 : -1;
    $(item.getAttribute("aria-controls")).hidden = !selected;
  }
  settingsContent.scrollTop = 0;
  tab.focus({ preventScroll: true });
  syncSettingsNavigation();
  if (tab.id === "settings-tab-topics") document.dispatchEvent(new Event("akasha:settings-topics"));
  if (tab.id === "settings-tab-ai") document.dispatchEvent(new Event("akasha:settings-ai"));
}

async function openSettings(tab, opener) {
  if ($("book-layer").open) {
    await closeBook();
    opener = $("book-open");
  }
  if (!settings.open) {
    settingsOpener = opener;
    settings.showModal();
  }
  showSettingsTab(tab);
}

for (const tab of settingsTabs) {
  tab.addEventListener("click", () => showSettingsTab(tab));
  tab.addEventListener("keydown", event => {
    const visible = settingsTabs.filter(item => !item.hidden);
    const index = visible.indexOf(tab);
    const last = visible.length - 1;
    const next = {
      [compactTabs.matches ? "ArrowLeft" : "ArrowUp"]: index === 0 ? last : index - 1,
      [compactTabs.matches ? "ArrowRight" : "ArrowDown"]: index === last ? 0 : index + 1,
      Home: 0,
      End: last,
    }[event.key];
    if (!Number.isInteger(next)) return;
    event.preventDefault();
    showSettingsTab(visible[next]);
  });
}

$("settings-open").addEventListener("click", event => {
  void openSettings($("settings-tab-general"), event.currentTarget);
});
$("settings-close").addEventListener("click", () => settings.close());
$("settings-shortcuts").addEventListener("toggle", event => {
  if (event.target.open && settings.open) event.target.scrollIntoView({ block: "nearest" });
});
$("shortcut-hint-all").addEventListener("click", async () => {
  const opener = $("register-first-open").getClientRects().length ? $("register-first-open") : $("question");
  await openSettings($("settings-tab-general"), opener);
  const shortcuts = $("settings-shortcuts");
  shortcuts.open = true;
  shortcuts.querySelector("summary").focus({ preventScroll: true });
  shortcuts.scrollIntoView({ block: "nearest" });
});
$("settings-show-library").addEventListener("change", event => foldSources(!event.currentTarget.checked, true));
settings.addEventListener("close", () => {
  if (settings.open) return;
  $("key-value").value = "";
  $("key-value").dispatchEvent(new Event("input"));
  if (restoreSettingsFocus()) settingsOpener?.focus({ preventScroll: true });
});
document.addEventListener("click", event => {
  const trigger = event.target.closest('a[href="#connect"], [data-open-ai]');
  if (!trigger || event.defaultPrevented || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  void openSettings($("settings-tab-ai"), trigger);
});

function openConnectionLink() {
  if (location.hash !== "#connect") return;
  history.replaceState(history.state, "", location.pathname + location.search + "#ask");
  void openSettings($("settings-tab-ai"), $("book-open"));
}
addEventListener("hashchange", openConnectionLink);
openConnectionLink();

$("current-open").addEventListener("click", () => {
  settings.close();
  $("kind-ai").click();
  requestAnimationFrame(() => $("question").focus());
});

function showLibrary() {
  for (const id of ["source-facets", "active-scope-panel"]) {
    const panel = $(id);
    if (panel.matches(":popover-open")) panel.hidePopover();
  }
  showPane("sources");
  foldSources(false, true);
}
function focusSourceSearch(selectText = true) {
  if ($("chat-tabs").matches(":popover-open")) $("chat-tabs").hidePopover();
  showLibrary();
  $("source-filter").focus();
  if (selectText) $("source-filter").select();
}
document.addEventListener("akasha:focus-library-search", focusSourceSearch);
document.addEventListener("akasha:show-library", () => {
  showLibrary();
  const list = $("register-list");
  if (!list.contains(document.activeElement)) {
    (list.querySelector("button.source-title") || $("source-register")).focus({ preventScroll: true });
  }
});

const sourceRegister = $("source-register");
const registerPanel = $("register-panel");
const restoreRegisterFocus = trackDialogFocus(registerPanel);
let registerOpener;
function openRegister(opener = document.activeElement) {
  if (registerPanel.open) return;
  registerOpener = opener;
  delete registerPanel.dataset.registered;
  registerPanel.showModal();
  registerPanel.querySelector(".register-dialog-body").scrollTop = 0;
  $("upload-grade-list").scrollTop = 0;
  const field = [$("source"), $("upload-file")].find(input => !input.disabled && input.getClientRects().length);
  field?.focus({ preventScroll: true });
}
for (const button of [sourceRegister, $("register-first-open")]) {
  button.addEventListener("click", event => openRegister(event.currentTarget));
}
$("register-list").addEventListener("click", event => {
  const trigger = event.target.closest(".failure-details");
  if (trigger && !sourceRegister.disabled) openRegister(trigger);
});
$("register-dismiss").addEventListener("click", () => registerPanel.close());
$("register-close").addEventListener("click", () => registerPanel.close());
registerPanel.addEventListener("close", () => {
  if (registerPanel.open || !restoreRegisterFocus()) return;
  if (registerPanel.dataset.registered && $("question").getClientRects().length) {
    $("question").focus({ preventScroll: true });
    return;
  }
  // A registration poll may replace the row while its dialog is still open.
  const key = registerOpener?.dataset.focusKey;
  const target = key ? $("register-list").querySelector(`[data-focus-key="${CSS.escape(key)}"]`) : registerOpener;
  const opener = target !== document.body && target?.getClientRects().length
    ? target : sourceRegister.getClientRects().length ? sourceRegister : $("question");
  opener.focus({ preventScroll: true });
});

// ---- Panel widths: drag the separators, or use the arrow keys on them --------------------------------------
// Widths live in two custom properties on <main>; styles.css uses them only in the three-column layout.

const LIMITS = { sources: [200, 520], viewer: [280, 900] };

function panelWidth(which) {
  return document.querySelector(which === "sources" ? ".sources" : ".viewer").getBoundingClientRect().width;
}

function setWidth(which, pixels) {
  const [least, most] = LIMITS[which];
  // The question panel keeps at least 360px whatever the other two take.
  const other = which === "sources" ? panelWidth("viewer") : sourcesFolded() ? 0 : panelWidth("sources");
  const controls = [...main.querySelectorAll(".resizer")]
    .reduce((total, control) => total + control.offsetWidth, 0);
  const room = main.clientWidth - controls - other - 360;
  const width = Math.round(Math.max(least, Math.min(most, room, pixels)));
  main.style.setProperty(`--w-${which}`, `${width}px`);
  return width;
}

for (const handle of document.querySelectorAll(".resizer")) {
  const which = handle.dataset.resize;
  const sign = which === "sources" ? 1 : -1; // dragging right widens the sources panel and narrows the viewer
  const announce = (width) => handle.setAttribute("aria-valuenow", String(width));
  handle.setAttribute("aria-valuemin", String(LIMITS[which][0]));
  handle.setAttribute("aria-valuemax", String(LIMITS[which][1]));
  handle.addEventListener("focus", () => announce(Math.round(panelWidth(which))));

  handle.addEventListener("pointerdown", (event) => {
    if (event.button !== 0 || !wide()) return;
    event.preventDefault();
    const startX = event.clientX;
    const startWidth = panelWidth(which);
    handle.setPointerCapture(event.pointerId);
    handle.classList.add("dragging");
    const move = (moved) => announce(setWidth(which, startWidth + sign * (moved.clientX - startX)));
    const stop = () => {
      handle.classList.remove("dragging");
      handle.removeEventListener("pointermove", move);
      handle.removeEventListener("pointerup", stop);
      handle.removeEventListener("pointercancel", stop);
    };
    handle.addEventListener("pointermove", move);
    handle.addEventListener("pointerup", stop);
    handle.addEventListener("pointercancel", stop);
  });
  handle.addEventListener("keydown", (event) => {
    if (event.altKey || !wide() || (event.key !== "ArrowLeft" && event.key !== "ArrowRight")) return;
    event.preventDefault();
    announce(setWidth(which, panelWidth(which) + sign * (event.key === "ArrowRight" ? 24 : -24)));
  });
  handle.addEventListener("dblclick", () => {
    main.style.removeProperty(`--w-${which}`);
    announce(Math.round(panelWidth(which)));
  });
}
// A width set by hand must still leave room for the question panel after the window gets smaller.
function fitPanelWidths() {
  if (!wide()) return;
  for (const which of ["sources", "viewer"]) {
    if (!main.style.getPropertyValue(`--w-${which}`)) continue;
    const width = panelWidth(which);
    if (width > 0) setWidth(which, width);
  }
}
window.addEventListener("resize", fitPanelWidths);

// ---- Search modes: one menu in place of three tabs ---------------------------------------------------------
// Asking in a sentence is the default and needs no choice. The menu holds app.js's own three mode buttons;
// this part only opens and closes it and writes the mode in use on the menu button. While closed the list is
// inert (out of the tab order and the accessibility tree) but its buttons stay in the page for app.js.

const modeToggle = $("mode-toggle");
const scopeTrigger = $("active-scope-more");
const scopePopover = $("active-scope-panel");
function positionComposerPopup(trigger, popup) {
  const anchor = trigger.getBoundingClientRect();
  const { clientWidth, clientHeight } = document.documentElement;
  const gap = 8, inset = 12;
  const above = anchor.top - gap - inset;
  const below = clientHeight - anchor.bottom - gap - inset;
  const openUp = above >= below;
  popup.style.top = openUp ? "auto" : `${anchor.bottom + gap}px`;
  popup.style.bottom = openUp ? `${clientHeight - anchor.top + gap}px` : "auto";
  const left = anchor.left;
  popup.style.left = `${Math.max(inset, Math.min(left, clientWidth - 330 - inset))}px`;
  popup.style.setProperty("--mode-list-room", `${Math.max(0, openUp ? above : below)}px`);
}

function positionComposerPopups() {
  if (scopePopover.matches(":popover-open")) positionComposerPopup(scopeTrigger, scopePopover);
}

scopePopover.addEventListener("beforetoggle", event => {
  const open = event.newState === "open";
  scopeTrigger.setAttribute("aria-expanded", String(open));
  if (open) positionComposerPopup(scopeTrigger, scopePopover);
});

function showMode() {
  const natural = !$("search-form").hidden;
  $("mode-toggle-label").textContent = modeToggle.hasAttribute("data-scope-pending") ? "범위 미적용" : "검색 범위";
  modeToggle.hidden = !natural;
  $("natural-mode").hidden = natural;
  positionComposerPopups();
}

$("search-form").addEventListener("submit", () => scopePopover.hidePopover(), { capture: true });
document.addEventListener("focusin", (event) => {
  if (scopePopover.matches(":popover-open") && !$("active-scope-preview").contains(event.target)) scopePopover.hidePopover();
});
window.addEventListener("resize", positionComposerPopups);
document.addEventListener("scroll", positionComposerPopups, true);
const popupObserver = new ResizeObserver(positionComposerPopups);
popupObserver.observe(scopeTrigger);
popupObserver.observe(modeToggle.closest(".ask-box"));
const anchorVisibility = new IntersectionObserver(entries => {
  for (const entry of entries) {
    if (entry.isIntersecting) continue;
    if (entry.target === scopeTrigger && scopePopover.matches(":popover-open")) scopePopover.hidePopover();
  }
});
anchorVisibility.observe(scopeTrigger);
new MutationObserver(showMode).observe($("search-form"), { attributes: true, attributeFilter: ["hidden"] });
new MutationObserver(showMode).observe(modeToggle, { attributes: true, attributeFilter: ["data-scope-pending"] });
showMode();

const deepAnalysis = $("deep-analysis-toggle");
deepAnalysis.addEventListener("click", () => {
  const enabled = deepAnalysis.getAttribute("aria-pressed") !== "true";
  deepAnalysis.setAttribute("aria-pressed", String(enabled));
  deepAnalysis.title = enabled ? "심층 분석 끄기" : "심층 분석 켜기 · AI 질문에 적용";
});

// ---- Question box grows with its text ----------------------------------------------------------------------

const question = $("question");
const askBox = question.closest(".ask-box");
function keepComposerVisible() {
  if (document.activeElement !== question || !window.matchMedia("(max-width: 760px)").matches) return;
  askBox.scrollIntoView({ block: "nearest", behavior: "instant" });
}
question.addEventListener("focus", keepComposerVisible);
const composerObserver = new ResizeObserver(keepComposerVisible);
composerObserver.observe(askBox);
// A reply can move the focused composer without changing its size.
composerObserver.observe($("chat-body"));
window.visualViewport?.addEventListener("resize", keepComposerVisible);
if (!CSS.supports("field-sizing", "content")) {
  function fitQuestion() {
    question.style.height = "";
    if (question.scrollHeight > question.clientHeight + 1) question.style.height = `${Math.min(question.scrollHeight, 180)}px`;
  }
  question.addEventListener("input", fitQuestion);
  question.addEventListener("filled", fitQuestion);
}

// ---- Keyboard shortcuts ----------------------------------------------------------------------------------

function workspaceShortcut(event) {
  if (event.defaultPrevented || event.isComposing || event.keyCode === 229 || document.querySelector("dialog[open]")) return;
  if (!(event.ctrlKey || event.metaKey) || event.altKey || event.shiftKey) return;
  const key = event.key.toLowerCase();
  if (key !== "k" && key !== "b") return;
  event.preventDefault();
  // Moving focus outside the rename form would discard the unfinished name.
  if ($("chat-tab-name")) return;
  if (key === "k") {
    focusSourceSearch();
  } else if (phone.matches) {
    if (main.dataset.pane === "sources") focusChat();
    else focusSourceSearch(false);
  } else {
    foldSources(!sourcesFolded());
  }
}
onWorkspaceKeydown(workspaceShortcut);

// Wait for a deliberate hover. Keyboard focus can show the full title immediately.
let titleTimer;
function requestFullTitle(event) {
  const label = event.target.closest(".source-title, .chat-tab-label");
  if (!label?.title || label.querySelector(".full-title-tip")) return;
  if (event.type === "focusin") {
    // Closing a picker can synchronously restore focus while its popover is still closing.
    hideFullTitle();
    if (label.matches(":focus-visible")) {
      titleTimer = setTimeout(() => {
        if (label.isConnected && label.matches(":focus-visible")) showFullTitle(label);
      }, 0);
    }
    return;
  }
  if (event.pointerType === "touch" || event.buttons || label.contains(event.relatedTarget)) return;
  hideFullTitle();
  titleTimer = setTimeout(() => {
    if (label.isConnected && label.matches(":hover")) showFullTitle(label);
  }, 400);
}
function showFullTitle(label) {
  const clipped = label.querySelector(".source-title-display") || label;
  const chatTab = label.classList.contains("chat-tab-label");
  if (!chatTab && !label.querySelector(".source-title-pair") && label.title === label.textContent
      && clipped.scrollWidth <= clipped.clientWidth && clipped.scrollHeight <= clipped.clientHeight + 1) return;
  const tip = el("span", { class: "full-title-tip", popover: "manual", "aria-hidden": "true", "data-text": label.title });
  if (chatTab) tip.dataset.shortcut = $("chat-tabs").childElementCount > 1
    ? "이전·다음 대화　Alt + ← / →" : "탭이 2개 이상이면 Alt + ← / →로 이동";
  hideFullTitle();
  label.append(tip);
  tip.showPopover();
  const rect = label.getBoundingClientRect();
  const side = label.closest("#sources-panel")?.getBoundingClientRect().right;
  const beside = side && innerWidth - side >= 256;
  if (beside) tip.style.maxWidth = `min(460px, ${innerWidth - side - 16}px)`;
  const left = beside ? side + 8 : Math.max(8, Math.min(rect.left, innerWidth - tip.offsetWidth - 8));
  const top = beside ? Math.min(rect.top, innerHeight - tip.offsetHeight - 8)
    : rect.bottom + tip.offsetHeight + 12 < innerHeight ? rect.bottom + 4 : rect.top - tip.offsetHeight - 4;
  tip.style.left = left + "px";
  tip.style.top = Math.max(8, top) + "px";
}
function hideFullTitle() {
  clearTimeout(titleTimer);
  document.querySelectorAll(".full-title-tip").forEach(tip => tip.remove());
}
for (const region of [$("register-list"), $("chat-tabs")]) {
  region.addEventListener("pointerover", requestFullTitle);
  region.addEventListener("focusin", requestFullTitle);
  region.addEventListener("pointerout", event => {
    if (!event.target.closest(".source-title, .chat-tab-label")?.contains(event.relatedTarget)) hideFullTitle();
  });
  region.addEventListener("focusout", hideFullTitle);
}
document.addEventListener("pointerdown", hideFullTitle, true);
document.addEventListener("click", hideFullTitle, true);
document.addEventListener("keydown", hideFullTitle, true);
document.addEventListener("scroll", hideFullTitle, true);
window.addEventListener("resize", () => {
  hideFullTitle();
  const full = $("viewer-full-title");
  if (full.matches(":popover-open")) full.hidePopover();
});

// ---- Chart tooltip -----------------------------------------------------------------------------------------
// Shows the point's own description (the <title> comparison.js writes: name, exact value, unit, place) right at
// the pointer or the focused point. While it is up, the <title> is set aside so the browser does not show a
// second, delayed tooltip; it is put back the moment the pointer leaves.

const tip = $("chart-tip");
let tipped = null; // { point, title }

function showTip(point, x, y) {
  const title = point.querySelector("title") ?? (tipped?.point === point ? tipped.title : null);
  if (!title) return;
  if (tipped?.point !== point) hideTip();
  if (!tipped && title.isConnected) { tipped = { point, title }; title.remove(); }
  const [head, ...rest] = title.textContent.split(" — ");
  tip.replaceChildren(el("strong", {}, head), ...(rest.length ? [el("span", {}, rest.join(" — "))] : []));
  tip.hidden = false;
  const box = tip.getBoundingClientRect();
  tip.style.left = `${Math.max(8, Math.min(x + 14, innerWidth - box.width - 8))}px`;
  tip.style.top = `${Math.max(8, y - box.height - 12 < 8 ? y + 18 : y - box.height - 12)}px`;
}

function hideTip() {
  if (tipped) { tipped.point.prepend(tipped.title); tipped = null; }
  tip.hidden = true;
}

const pointOf = (target) => target instanceof Element ? target.closest(".chart .point") : null;
document.addEventListener("pointermove", (event) => {
  const point = pointOf(event.target);
  if (point) showTip(point, event.clientX, event.clientY);
  else if (!tip.hidden && !pointOf(document.activeElement)) hideTip();
});
document.addEventListener("focusin", (event) => {
  const point = pointOf(event.target);
  if (!point) return;
  const box = point.getBoundingClientRect();
  showTip(point, box.left + box.width / 2, box.top);
});
document.addEventListener("focusout", (event) => { if (pointOf(event.target)) hideTip(); });
document.addEventListener("scroll", hideTip, { capture: true, passive: true });
