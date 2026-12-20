import { el } from "./dom.js";

export function setupChatTabPopup(returnFocus) {
  const popup = el("div", { class: "chat-tab-popup", popover: "manual" });
  let renameAnchor = null;
  document.body.append(popup);

  function dismiss(restoreFocus = false) {
    if (!popup.matches(":popover-open")) return;
    popup.hidePopover();
    popup.replaceChildren();
    renameAnchor = null;
    if (restoreFocus) returnFocus();
  }

  function show(content, point) {
    popup.replaceChildren(content);
    if (!popup.matches(":popover-open")) popup.showPopover();
    position(point);
  }

  function position({ x, y }) {
    const { width, height } = popup.getBoundingClientRect();
    popup.style.left = `${Math.max(6, Math.min(x, window.innerWidth - width - 6))}px`;
    popup.style.top = `${Math.max(6, Math.min(y, window.innerHeight - height - 6))}px`;
  }

  function menu(actions, point) {
    const entries = actions.map(({ label, run, disabled, shortcut }) => {
      const entry = el("button", { type: "button", role: "menuitem", tabindex: "-1", class: "secondary",
        onclick: () => { dismiss(); run(); } }, label, shortcut ? el("kbd", { "aria-hidden": "true" }, shortcut) : null);
      if (shortcut) entry.setAttribute("aria-keyshortcuts", shortcut);
      entry.disabled = Boolean(disabled);
      return entry;
    });
    show(el("div", { role: "menu", "aria-label": "대화 탭 메뉴" }, ...entries), point);
    entries[0].focus({ preventScroll: true });
  }

  function rename(title, point, save) {
    const input = el("input", {
      id: "chat-tab-name", type: "text", maxlength: "2000", required: "", value: title, autocomplete: "off",
    });
    const form = el("form", { class: "chat-tab-rename" },
      el("label", { for: input.id }, "대화 이름"),
      input,
      el("div", { class: "chat-tab-rename-actions" },
        el("button", { type: "button", class: "secondary", onclick: () => dismiss(true) }, "취소"),
        el("button", { type: "submit" }, "저장"),
      ),
    );
    form.addEventListener("submit", event => {
      event.preventDefault();
      const value = input.value.trim();
      if (!value) {
        input.value = "";
        input.reportValidity();
        return;
      }
      dismiss();
      save(value);
    });
    renameAnchor = point;
    show(form, point());
    input.focus({ preventScroll: true });
    input.select();
  }

  popup.addEventListener("keydown", event => {
    if (event.isComposing || event.keyCode === 229 || event.defaultPrevented) return;
    if (event.key === "Escape") {
      event.preventDefault();
      dismiss(true);
      return;
    }
    const menu = popup.querySelector('[role="menu"]');
    if (!menu) return;
    const entries = [...menu.querySelectorAll("button:enabled")];
    const shortcut = entries.find(item => item.getAttribute("aria-keyshortcuts") === event.key);
    if (shortcut && !event.altKey && !event.ctrlKey && !event.metaKey && !event.shiftKey) {
      event.preventDefault();
      shortcut.click();
      return;
    }
    if (event.key === "Tab") {
      event.preventDefault();
      dismiss(true);
      return;
    }
    const current = entries.indexOf(document.activeElement);
    const positions = { ArrowDown: (current + 1) % entries.length,
      ArrowUp: (current + entries.length - 1) % entries.length, Home: 0, End: entries.length - 1 };
    if (!Object.hasOwn(positions, event.key)) return;
    event.preventDefault();
    entries[positions[event.key]].focus({ preventScroll: true });
  });
  popup.addEventListener("focusout", event => {
    if (event.relatedTarget && !popup.contains(event.relatedTarget)) dismiss();
  });
  document.addEventListener("pointerdown", event => {
    if (!popup.contains(event.target)) dismiss();
  }, { capture: true });
  window.addEventListener("resize", () => {
    if (renameAnchor) position(renameAnchor());
    else dismiss();
  });

  return { menu, rename, dismiss };
}
