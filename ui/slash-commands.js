import { $, status } from "./dom.js";

// Keep the command in the draft itself. Switching tabs, undoing an edit or restoring
// a draft must never leave an invisible command attached to the next question.
export function setupSlashCommands({ setQuestion, guard, execute }) {
  const input = $("question");
  const list = $("command-list");
  const hint = $("command-hint");
  const buttons = [...list.querySelectorAll("[data-command]")];
  let selected = null;
  const prompts = {
    찾기: "어떤 문서를 찾으시나요? 제목이나 주제를 입력하세요.",
    위치: "문서에서 찾을 문장이나 키워드를 입력하세요.",
    질문: "검색할 질문을 입력하세요.",
  };

  function parse() {
    const value = input.value.trimStart();
    if (!value.startsWith("/")) return null;
    const text = value.slice(1);
    for (const button of buttons) {
      for (const name of [button.textContent.trim(), button.dataset.command]) {
        if (text === name || (text.startsWith(name) && /\s/u.test(text[name.length]))) {
          return { button, query: text.slice(name.length).trim(), editing: text.length > name.length };
        }
      }
    }
    return { filter: text.trim() };
  }

  function close() {
    if (list.matches(":popover-open")) list.hidePopover();
    input.removeAttribute("aria-activedescendant");
    selected = null;
  }

  function position() {
    if (!list.matches(":popover-open")) return;
    const box = input.closest(".ask-box").getBoundingClientRect();
    const top = window.visualViewport?.offsetTop ?? 0;
    const bottom = top + (window.visualViewport?.height ?? innerHeight);
    const above = box.top - top, below = bottom - box.bottom;
    list.style.maxHeight = Math.max(52, Math.max(above, below) - 20) + "px";
    list.style.left = Math.max(12, Math.min(box.left, innerWidth - list.offsetWidth - 12)) + "px";
    list.style.top = (above >= below ? Math.max(top + 4, box.top - list.offsetHeight - 8) : box.bottom + 8) + "px";
  }

  function highlight(button) {
    selected = button;
    for (const item of buttons) item.setAttribute("aria-selected", String(item === selected));
    input.setAttribute("aria-activedescendant", selected.id);
    selected.scrollIntoView({ block: "nearest" });
  }

  function matches(button, parsed) {
    if (button === $("command-structured") && $("structured-mode").hidden) return false;
    return parsed.button ? button === parsed.button
      : [button.dataset.command, button.textContent].some(name => name.includes(parsed.filter));
  }

  function update() {
    const parsed = parse();
    const prompt = parsed?.editing && !parsed.query && prompts[parsed.button.dataset.command];
    hint.hidden = !prompt;
    hint.textContent = prompt || "";
    if (!parsed || parsed.editing || document.activeElement !== input || $("search-button").disabled) return close();
    for (const button of buttons) button.hidden = !matches(button, parsed);
    const first = buttons.find(item => !item.hidden && !item.disabled);
    if (!first) return close();
    if (!list.matches(":popover-open")) list.showPopover({ source: input });
    position();
    highlight(first);
  }

  function choose(button, query = "") {
    close();
    if (guard() || $("search-button").disabled) return;
    if (button.disabled || (button === $("command-structured") && $("structured-mode").hidden)) {
      return status($("search-status"), button.title || "지금은 이 명령을 사용할 수 없습니다.", true);
    }
    const command = button.dataset.command;
    input.focus({ preventScroll: true });
    if (prompts[command] && !query) {
      setQuestion("/" + command + " ");
      return;
    }
    setQuestion(["표", "조건", "근거"].includes(command) ? query : "");
    execute(command, query);
  }

  function submit() {
    const parsed = parse();
    if (!parsed) return false;
    if (parsed.button) choose(parsed.button, parsed.query);
    else if (selected) choose(selected);
    else if (buttons.some(button => matches(button, parsed))) {
      // Tapping Send can dismiss the menu before the form receives the submit event.
      input.focus({ preventScroll: true });
      update();
    }
    else return false;
    return true;
  }

  input.addEventListener("keydown", event => {
    if (event.isComposing || event.keyCode === 229 || event.shiftKey || event.altKey
        || event.ctrlKey || event.metaKey || event.defaultPrevented) return;
    if (!selected && event.key === "Escape" && parse()?.editing) {
      event.preventDefault();
      event.stopImmediatePropagation();
      setQuestion(parse().query);
      return;
    }
    if (!selected) return;
    if (!["ArrowDown", "ArrowUp", "Enter", "Escape"].includes(event.key)) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    if (event.key === "Escape") {
      close();
      if (input.value.trim() === "/") setQuestion("");
    } else if (event.key === "Enter") choose(selected);
    else {
      const active = buttons.filter(button => !button.hidden && !button.disabled);
      const step = event.key === "ArrowDown" ? 1 : -1;
      if (active.length) highlight(active[(active.indexOf(selected) + step + active.length) % active.length]);
    }
  }, true);
  for (const type of ["input", "filled", "focus", "compositionend"]) input.addEventListener(type, update);
  list.addEventListener("mousedown", event => event.preventDefault());
  for (const button of buttons) {
    button.addEventListener("pointerenter", () => {
      if (!button.disabled && list.matches(":popover-open")) highlight(button);
    });
    button.addEventListener("click", () => choose(button, parse()?.query ?? ""));
  }
  for (const type of ["pointerdown", "focusin"]) document.addEventListener(type, event => {
    if (selected && event.target !== input && !list.contains(event.target)) close();
  });
  window.addEventListener("resize", position);
  window.visualViewport?.addEventListener("resize", position);
  new ResizeObserver(position).observe(input);
  return { submit };
}
