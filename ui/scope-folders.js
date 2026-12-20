import { $, el } from "./dom.js";
import { formatLabel, sourceOrder } from "./document-filters.js";

// Each occurrence points to the same document ID. Folder names never become search terms.
function groupsFor(source, axis, topics) {
  if (axis === "selection") return ["선택한 문서"];
  if (axis === "format") return [formatLabel(source.format)];
  if (axis === "topic") return topics(source);
  return (source.autoTags?.[axis] ?? []).map(tag => tag.name);
}

export function setupScopeFolders(list, topics, syncBulkSelection, setBulkSelection, current, refresh, reposition) {
  const search = $("question-document-query");
  const controls = () => [...list.querySelectorAll("input:enabled, .folder-select:disabled + button")]
    .filter(node => !node.closest("[hidden]"));

  function stopAt(node) {
    const previous = list.querySelector('[tabindex="0"]');
    if (previous) previous.tabIndex = -1;
    if (node) node.tabIndex = 0;
  }

  function expand(folder, open) {
    const button = folder.querySelector("button");
    // Hold the list height when folding so the control stays under the pointer.
    if (!open && !list.style.height) list.style.height = list.offsetHeight + "px";
    current().folderOpen.set(folder.dataset.key, open);
    button.setAttribute("aria-expanded", String(open));
    folder.lastElementChild.hidden = !open;
    if (!open && folder.lastElementChild.querySelector('[tabindex="0"]')) stopAt(button);
    // Anchor the resized popover before the next touch can target a document.
    reposition();
  }

  list.addEventListener("click", event => {
    const button = event.target.closest(".folder-toggle");
    if (button) expand(button.closest(".scope-folder"), button.getAttribute("aria-expanded") !== "true");
  });
  list.addEventListener("change", ({ target }) => {
    const rows = target.matches(".folder-select")
      ? target.closest(".scope-folder").querySelectorAll(".source-pick") : [target];
    setBulkSelection(rows, current().checked, target.checked);
    refresh();
  });
  list.addEventListener("focusin", ({ target }) => {
    if (target.matches("input,button")) stopAt(target);
  });
  list.addEventListener("keydown", event => {
    if (event.isComposing || event.ctrlKey || event.altKey || event.metaKey || event.shiftKey) return;
    const folder = event.target.closest(".scope-folder");
    if (!folder) return;
    if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
      event.preventDefault();
      const open = event.key === "ArrowRight";
      if (!open) folder.querySelector(".folder-toggle").focus();
      expand(folder, open);
      return;
    }
    if (!["ArrowUp", "ArrowDown", "Home", "End"].includes(event.key)) return;
    const enabled = controls();
    const index = enabled.indexOf(event.target.matches(".folder-select:enabled + button")
      ? event.target.previousElementSibling : event.target);
    if (index < 0) return;
    event.preventDefault();
    const next = { ArrowDown: index + 1, ArrowUp: index - 1, Home: 0, End: enabled.length - 1 };
    enabled[next[event.key]]?.focus();
  });

  function render(entries, selected, limit, identity, documentRow) {
    // Selection review shows each document once even if it has multiple tags.
    const axis = current().selectedOnly ? "selection" : $("scope-group-by").value;
    const searching = !current().selectedOnly && Boolean(search.value.trim());
    const groups = new Map();
    const key = JSON.stringify([axis, searching, entries.map(source => {
      const names = new Set(groupsFor(source, axis, topics).filter(Boolean));
      if (!names.size) names.add(null);
      for (const name of names) {
        if (!groups.has(name)) groups.set(name, []);
        groups.get(name).push(source);
      }
      return [source.id, ...identity(source), [...names]];
    })]);
    const focused = list.contains(document.activeElement) ? controls().indexOf(document.activeElement) : -1;
    if (list.dataset.entries !== key) {
      list.style.removeProperty("height");
      list.dataset.entries = key;
      const sorted = [...groups].sort(([a], [b]) => a === null ? 1 : b === null ? -1 : sourceOrder(a, b));
      list.replaceChildren(...sorted.map(([name, sources], i) => {
        const id = "scope-folder-" + i;
        const label = name ?? (axis === "topic" ? "태그 없음" : "미분류");
        const group = JSON.stringify([axis, name, searching]);
        // Searches and selection review should show the matching documents immediately.
        const open = current().folderOpen.get(group) ?? (searching || axis === "selection");
        return el("div", { class: "scope-folder", "data-key": group },
          el("div", { class: "folder-heading" },
            el("input", { type: "checkbox", class: "folder-select", tabindex: "-1", "aria-controls": id,
              "aria-label": label + " 전체 선택" }),
            el("button", { type: "button", class: "link folder-toggle", tabindex: "-1", "aria-controls": id,
              "aria-expanded": String(open), "data-icon": "chevron-right" },
              el("span", { class: "folder-name" }, label), el("small", {}))),
          el("div", { id, class: "folder-items", role: "group", "aria-label": label, ...(open ? {} : { hidden: "" }) },
            ...sources.map(documentRow)));
      }));
      list.scrollTop = 0;
    }
    for (const folder of list.children) {
      const rows = [...folder.querySelectorAll(".source-pick")];
      let count = 0;
      for (const box of rows) {
        box.checked = selected.has(box.value);
        if (box.checked) count++;
        box.disabled = !box.checked && selected.size >= limit;
      }
      const checkbox = folder.querySelector(".folder-select");
      const over = syncBulkSelection(checkbox, rows, selected, false, limit);
      const heading = folder.firstElementChild;
      heading.title = over ? `최대 ${limit}개까지 선택할 수 있습니다. 문서를 개별로 선택하세요.` : "";
      if (over) checkbox.setAttribute("aria-description", heading.title);
      else checkbox.removeAttribute("aria-description");
      heading.querySelector("small").textContent = count ? `${count} / ${rows.length}개` : `${rows.length}개`;
    }
    const stop = list.querySelector('[tabindex="0"]');
    if (!stop || stop.disabled || stop.closest("[hidden]")) stopAt(controls()[0]);
    if (focused >= 0 && !list.contains(document.activeElement)) {
      const nodes = controls();
      (nodes[Math.min(focused, nodes.length - 1)] ?? search).focus();
    }
  }
  return { render };
}
