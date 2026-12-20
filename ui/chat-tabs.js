import { $, el, onWorkspaceKeydown } from "./dom.js";
import { setupChatTabPopup } from "./chat-tab-popup.js";

const TAB_TITLE_LIMIT = 24;
const titleSegments = new Intl.Segmenter("ko", { granularity: "grapheme" });

function tabTitle(tab) {
  return tab.title || (tab.draftPreview ? "초안 · " + tab.draftPreview : "새 대화");
}

function displayTitle(title) {
  const characters = [];
  for (const { segment } of titleSegments.segment(title.replace(/\s+/gu, " ").trim())) {
    if (characters.length === TAB_TITLE_LIMIT) {
      characters[TAB_TITLE_LIMIT - 1] = "…";
      break;
    }
    characters.push(segment);
  }
  return characters.join("");
}

// When several questions share a long prefix, lead with the words that differ.
function distinguishTitles(group, captions) {
  const words = group.map(tab => tabTitle(tab).trim().split(/\s+/u));
  const first = words[0];
  let offset = 0;
  while (offset < first.length && words.every(parts => parts[offset] === first[offset])) offset++;
  if (!offset || words.every(parts => parts.length === offset)) return;
  group.forEach((tab, index) => {
    const suffix = words[index].slice(offset).join(" ");
    if (suffix) captions.set(tab, displayTitle(suffix + " · " + first.slice(0, offset).join(" ")));
  });
}

export function setupChatTabs({ activate, discard, focusInput, hasDraft, canReopen }) {
  const rail = $("chat-tabs");
  const toggle = $("chat-tabs-toggle");
  const mobile = window.matchMedia("(max-width: 760px)");
  const header = rail.closest("header");
  const nav = header.querySelector(".workspace-nav");
  const links = header.querySelector(".header-links");
  const identity = header.querySelector(".session-controls");
  const workspace = document.querySelector("main");
  const chat = workspace.querySelector(".chat");
  const leftDivider = workspace.querySelector('[data-resize="sources"]');
  const rightDivider = workspace.querySelector('[data-resize="viewer"]');
  let nextId = 1;
  const tabs = [];
  const views = new WeakMap();
  let current;
  const popup = setupChatTabPopup(() => views.get(current).label.focus({ preventScroll: true }));
  const drag = setupDrag(rail, moveBefore, popup.dismiss);

  function append() {
    const tab = { id: nextId++, title: "", draft: "", savedDrafts: [], pending: null, turns: [], reuse: false,
      scope: [], needsScope: false, viewer: null };
    tabs.push(tab);
    return tab;
  }

  function createTabView(tab) {
    const label = el("button", {
      id: `chat-tab-${tab.id}`, type: "button", class: "secondary chat-tab-label", role: "tab",
      "aria-controls": "chat-body",
      "aria-keyshortcuts": "F2 Alt+ArrowLeft Alt+ArrowRight Alt+Shift+ArrowLeft Alt+Shift+ArrowRight",
      draggable: "true", onclick: () => {
        select(tab, true);
        if (rail.matches(":popover-open")) {
          rail.hidePopover();
          toggle.focus({ preventScroll: true });
        }
      },
    });
    const close = el("button", {
      type: "button", class: "secondary icon-button chat-tab-close", "data-icon": "x", title: "대화 닫기",
      onclick: () => closeTab(tab),
    });
    const item = el("div", { class: "chat-tab", role: "presentation" }, label, close);
    label.addEventListener("dblclick", () => renameTab(tab));
    label.addEventListener("dragstart", event => drag.start(event, tab, item));
    item.addEventListener("contextmenu", event => {
      event.preventDefault();
      openMenu(tab, { x: event.clientX, y: event.clientY });
    });
    const view = { item, label, close };
    views.set(tab, view);
    return view;
  }

  function updateActivity(tab) {
    const { item, label } = views.get(tab);
    const state = tab !== current && tab.pending ? tab.pending.received || "검색 중" : "";
    if (state) {
      item.dataset.activity = state === "검색 중" ? "waiting" : state === "검색 실패" ? "failed" : "received";
      label.setAttribute("aria-description", state);
    } else {
      delete item.dataset.activity;
      label.removeAttribute("aria-description");
    }
    const title = tabTitle(tab);
    label.title = state ? `${title} · ${state}` : title;
  }

  function refresh(focus = false) {
    // Number only matching captions, in creation order. Reordering never changes their identity.
    const captions = new Map();
    const groups = new Map();
    for (const tab of tabs) {
      const caption = displayTitle(tabTitle(tab));
      captions.set(tab, caption);
      if (!groups.has(caption)) groups.set(caption, []);
      groups.get(caption).push(tab);
    }
    for (const group of groups.values()) {
      if (group.length > 1) distinguishTitles(group, captions);
    }
    const matching = new Map();
    for (const [tab, caption] of captions) {
      if (!matching.has(caption)) matching.set(caption, []);
      matching.get(caption).push(tab.id);
    }
    for (const group of matching.values()) group.sort((a, b) => a - b);
    tabs.forEach((tab, index) => {
      const { item, label, close } = views.get(tab) || createTabView(tab);
      if (rail.children[index] !== item) rail.insertBefore(item, rail.children[index] || null);
      const title = tabTitle(tab);
      const shortTitle = captions.get(tab);
      const group = matching.get(shortTitle);
      const number = group.length > 1 ? group.indexOf(tab.id) + 1 : null;
      const name = number ? `${title} (대화 ${number})` : title;
      updateActivity(tab);
      if (number) label.dataset.number = number;
      else delete label.dataset.number;
      if (label.textContent !== shortTitle) label.textContent = shortTitle;
      label.setAttribute("aria-label", name);
      label.setAttribute("aria-selected", String(tab === current));
      label.tabIndex = close.tabIndex = tab === current ? 0 : -1;
      close.setAttribute("aria-label", `${name} 닫기`);
    });
    const button = views.get(current).label;
    const caption = $("chat-tabs-title");
    caption.textContent = button.textContent;
    if (button.dataset.number) caption.dataset.number = button.dataset.number;
    else delete caption.dataset.number;
    toggle.title = button.title;
    toggle.toggleAttribute("data-update", Boolean(rail.querySelector("[data-activity]")));
    toggle.setAttribute("aria-label", `대화 목록, 현재 대화 ${button.getAttribute("aria-label")}, 총 ${tabs.length}개`);
    $("chat-body").setAttribute("aria-labelledby", mobile.matches ? toggle.id : button.id);
    if (focus) button.focus({ preventScroll: true });
    keepTabInView();
  }

  function keepTabInView() {
    if (mobile.matches) {
      if (rail.matches(":popover-open")) views.get(current).item.scrollIntoView({ block: "nearest" });
      return;
    }
    const railBounds = rail.getBoundingClientRect();
    const bounds = views.get(current).item.getBoundingClientRect();
    if (bounds.left < railBounds.left) rail.scrollLeft += bounds.left - railBounds.left;
    if (bounds.right > railBounds.right) rail.scrollLeft += bounds.right - railBounds.right;
  }

  // Reuse the same tabs, names and close controls when the header has room for just one title.
  function setTabLayout() {
    const focused = rail.contains(document.activeElement) || document.activeElement === toggle;
    if (rail.matches(":popover-open")) rail.hidePopover();
    toggle.hidden = !mobile.matches;
    if (mobile.matches) rail.setAttribute("popover", "auto");
    else rail.removeAttribute("popover");
    rail.setAttribute("aria-orientation", mobile.matches ? "vertical" : "horizontal");
    refresh();
    if (focused) (mobile.matches ? toggle : views.get(current).label).focus({ preventScroll: true });
  }
  mobile.addEventListener("change", setTabLayout);
  rail.addEventListener("beforetoggle", event => {
    toggle.setAttribute("aria-expanded", String(event.newState === "open"));
  });
  rail.addEventListener("toggle", () => {
    if (rail.matches(":popover-open")) refresh(true);
  });

  function alignDock() {
    const bar = header.getBoundingClientRect();
    const column = chat.getBoundingClientRect();
    const left = leftDivider.offsetWidth ? leftDivider.getBoundingClientRect().left : column.left;
    const right = rightDivider.offsetWidth ? rightDivider.getBoundingClientRect().right : column.right;
    const firstRightControl = identity.offsetWidth ? identity : links;
    header.style.setProperty("--chat-left", `${left - bar.left}px`);
    header.style.setProperty("--chat-right", `${bar.right - right}px`);
    header.style.setProperty("--header-nav-end", `${nav.getBoundingClientRect().right - bar.left}px`);
    header.style.setProperty("--header-links-width", `${bar.right - firstRightControl.getBoundingClientRect().left}px`);
    keepTabInView();
  }

  function select(tab, focus = false) {
    if (tab === current) return;
    const previous = current;
    current = tab;
    refresh(focus);
    activate(tab, previous);
  }

  $("chat-new").addEventListener("click", () => {
    select(append());
    focusInput();
  });

  function tabPoint(tab) {
    const { left, bottom } = views.get(tab).item.getBoundingClientRect();
    return { x: Math.max(left, rail.getBoundingClientRect().left), y: bottom + 4 };
  }

  function renameTab(tab) {
    popup.rename(tab.title, () => tabPoint(tab), name => {
      tab.title = name;
      tab.renamed = Boolean(name);
      refresh(true);
    });
  }

  function openMenu(tab, point = tabPoint(tab)) {
    const index = tabs.indexOf(tab);
    popup.menu([
      { label: "이름 변경", shortcut: "F2", run: () => renameTab(tab) },
      { label: "이 탭 닫기", run: () => closeTab(tab) },
      { label: "오른쪽 탭 모두 닫기", disabled: index === tabs.length - 1, run: () => closeTabs(tabs.slice(index + 1), tab) },
      { label: "이 탭 제외 모두 닫기", disabled: tabs.length === 1, run: () => closeTabs(tabs.filter(other => other !== tab), tab) },
    ], point);
  }

  function closeTab(tab) {
    const index = tabs.indexOf(tab);
    closeTabs([tab], tabs[index + 1] || tabs[index - 1]);
  }

  // Retain at most one completed conversation in memory. Never display its
  // title, transcript or viewer again until the sources have been checked.
  const undo = el("button", { id: "undo-close-chat", type: "button", hidden: "" }, "닫은 대화 복원");
  chat.append(undo);
  let closed;
  function forgetClosed() {
    if (!closed) return;
    clearTimeout(closed.timer);
    discard(closed.tab);
    closed = null;
    undo.hidden = true;
  }

  undo.addEventListener("click", async () => {
    if (!closed || undo.disabled) return;
    const entry = closed;
    undo.disabled = true;
    clearTimeout(entry.timer);
    const allowed = await canReopen(entry.tab).catch(() => false);
    if (closed !== entry) return;
    if (!allowed) return forgetClosed();
    closed = null;
    undo.hidden = true;
    const { tab, index, placeholder } = entry;
    const empty = placeholder === current && !current.title && !current.pending && !current.turns.length
      && !hasDraft(current) && !current.scope.length && !current.failure && !current.viewer;
    if (empty) {
      tabs.splice(tabs.indexOf(current), 1);
      views.get(current).item.remove();
    }
    tabs.splice(Math.min(index, tabs.length), 0, tab);
    select(tab, true);
    if (empty) discard(placeholder);
  });

  function closeTabs(closing, next, focus = true, resetting = false) {
    const pending = !resetting && closing.some(tab => tab.pending && !tab.pending.received);
    const draft = !resetting && closing.some(hasDraft);
    const results = !resetting && closing.some(tab => tab.pending?.received || (closing.length > 1 && tab.turns.length));
    if (pending || draft || results) {
      const target = closing.length === 1 ? "대화를" : "대화 " + closing.length + "개를";
      const loss = pending && draft ? "진행 중인 요청이 중단되고 작성 중인 질문이 사라집니다."
        : pending ? "진행 중인 요청이 중단됩니다." : draft ? "작성 중인 질문이 사라집니다." : "대화 기록이 사라집니다.";
      if (!window.confirm(target + " 닫으면 " + loss + " 닫을까요?")) return;
    }
    const recoverable = !resetting && closing.length === 1 && !draft && !closing[0].pending && closing[0].turns.length;
    if (resetting || recoverable) forgetClosed();
    const index = tabs.indexOf(closing[0]);
    const removed = new Set(closing);
    const remaining = tabs.filter(tab => !removed.has(tab));
    tabs.splice(0, tabs.length, ...remaining);
    for (const tab of removed) views.get(tab).item.remove();
    const placeholder = remaining.length ? null : append();
    if (removed.has(current)) select(next || placeholder, focus);
    else refresh(focus);
    if (recoverable) {
      closed = { tab: closing[0], index, placeholder, timer: setTimeout(forgetClosed, 10000) };
      undo.disabled = undo.hidden = false;
    } else {
      for (const tab of removed) discard(tab);
    }
  }

  function moveBefore(tab, position, focus = false) {
    const from = tabs.indexOf(tab);
    if (from === -1) return;
    const to = position > from ? position - 1 : position;
    if (to === from) return;
    tabs.splice(from, 1);
    tabs.splice(to, 0, tab);
    const scroll = rail.scrollLeft;
    refresh(focus);
    if (tab !== current) rail.scrollLeft = scroll;
  }
  rail.addEventListener("wheel", event => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || rail.scrollWidth <= rail.clientWidth) return;
    const mode = event.deltaMode;
    if (Math.abs(event.deltaY) <= Math.abs(event.deltaX)) return;
    const unit = mode === WheelEvent.DOM_DELTA_PAGE ? rail.clientWidth : mode === WheelEvent.DOM_DELTA_LINE ? 16 : 1;
    const before = rail.scrollLeft;
    rail.scrollLeft += event.deltaY * unit;
    if (rail.scrollLeft !== before) event.preventDefault();
  }, { passive: false });
  onWorkspaceKeydown(event => {
    if (!event.altKey || event.ctrlKey || event.metaKey || event.defaultPrevented || tabs.length < 2) return;
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    if (event.isComposing || event.keyCode === 229 || document.querySelector("dialog[open], .chat-tab-popup:popover-open")) return;
    // Cancel browser history navigation before activation can detach a focused preview.
    event.preventDefault();
    const index = tabs.indexOf(current);
    const step = event.key === "ArrowLeft" ? -1 : 1;
    if (event.shiftKey) {
      const target = step < 0 ? Math.max(0, index - 1) : Math.min(tabs.length, index + 2);
      moveBefore(current, target, rail.contains(document.activeElement));
      return;
    }
    select(tabs[(index + step + tabs.length) % tabs.length]);
    focusInput();
  });
  rail.addEventListener("keydown", event => {
    if (!event.target.matches('[role="tab"]') || event.altKey || event.ctrlKey || event.metaKey
        || event.isComposing || event.keyCode === 229 || event.defaultPrevented) return;
    if (event.key === "F2") {
      event.preventDefault();
      renameTab(current);
      return;
    }
    if (event.key === "ContextMenu" || (event.shiftKey && event.key === "F10")) {
      event.preventDefault();
      openMenu(current);
      return;
    }
    if (event.key === "Delete") {
      event.preventDefault();
      closeTab(current);
      return;
    }
    const index = tabs.indexOf(current);
    const positions = { ArrowLeft: (index + tabs.length - 1) % tabs.length,
      ArrowRight: (index + 1) % tabs.length, Home: 0, End: tabs.length - 1 };
    if (mobile.matches) {
      positions.ArrowUp = positions.ArrowLeft;
      positions.ArrowDown = positions.ArrowRight;
    }
    if (!Object.hasOwn(positions, event.key)) return;
    event.preventDefault();
    select(tabs[positions[event.key]], true);
  });

  current = append();
  // Preview only the first line. It never becomes the saved or manually assigned name.
  function previewDraft() {
    const firstLine = $("question").value.trim().split("\n", 1)[0];
    if (current.draftPreview === firstLine) return;
    current.draftPreview = firstLine;
    if (!current.title) refresh();
  }
  for (const type of ["input", "filled"]) $("question").addEventListener(type, previewDraft);
  setTabLayout();
  alignDock();
  const layoutWatcher = new ResizeObserver(alignDock);
  for (const element of [header, nav, links, identity, workspace, ...workspace.querySelectorAll(":scope > .panel")]) {
    layoutWatcher.observe(element);
  }
  return {
    current: () => current,
    list: () => tabs,
    refresh, updateActivity, forgetClosed,
    reset() {
      const focus = rail.contains(document.activeElement);
      popup.dismiss();
      drag.finish();
      closeTabs(tabs, null, focus, true);
    },
  };
}

function setupDrag(rail, moveBefore, dismissPopup) {
  const mime = "application/x-akasha-chat-tab";
  let dragged = null;
  let marker = null;
  let pointerX = null;
  let frame = 0;

  function dropPosition(x) {
    const items = [...rail.children];
    const position = items.findIndex(item => {
      const { left, width } = item.getBoundingClientRect();
      return x < left + width / 2;
    });
    return position === -1 ? items.length : position;
  }

  function updateDropHint() {
    frame = 0;
    if (pointerX === null) return;
    const { left, right } = rail.getBoundingClientRect();
    const scroll = rail.scrollLeft;
    if (pointerX < left + 22) rail.scrollLeft -= 6;
    else if (pointerX > right - 22) rail.scrollLeft += 6;
    const position = dropPosition(pointerX);
    if (marker) marker.removeAttribute("data-drop");
    marker = rail.children[position] || rail.lastElementChild;
    if (marker) marker.dataset.drop = position === rail.children.length ? "after" : "before";
    if (rail.scrollLeft !== scroll) frame = requestAnimationFrame(updateDropHint);
  }

  function clearHint() {
    cancelAnimationFrame(frame);
    frame = 0;
    pointerX = null;
    if (marker) marker.removeAttribute("data-drop");
    marker = null;
  }

  function finish() {
    clearHint();
    if (dragged) dragged.item.removeAttribute("data-dragging");
    rail.removeAttribute("data-reordering");
    dragged = null;
  }

  function acceptDrag(event) {
    if (!dragged || !event.dataTransfer.types.includes(mime)) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "move";
    pointerX = event.clientX;
    if (!frame) frame = requestAnimationFrame(updateDropHint);
  }

  rail.addEventListener("dragenter", acceptDrag);
  rail.addEventListener("dragover", acceptDrag);
  rail.addEventListener("dragleave", event => {
    if (!rail.contains(event.relatedTarget)) clearHint();
  });
  rail.addEventListener("drop", event => {
    if (!dragged || !event.dataTransfer.types.includes(mime)) return;
    event.preventDefault();
    const { tab } = dragged;
    const position = dropPosition(event.clientX);
    finish();
    moveBefore(tab, position);
  });
  rail.addEventListener("dragend", finish);

  return {
    start(event, tab, item) {
      dismissPopup();
      dragged = { tab, item };
      event.dataTransfer.setData(mime, String(tab.id));
      event.dataTransfer.effectAllowed = "move";
      item.dataset.dragging = "";
      rail.dataset.reordering = "";
    },
    finish,
  };
}
