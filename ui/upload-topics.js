import { errorMessage, topicChoicesList } from "./api.js";
import { $, el } from "./dom.js";
import { topicNames } from "./topic-audit.js";

export class UploadChoiceError extends Error {}

// Rows without an override follow the common choice. Opening a row does not
// detach it. Copy all mutable decisions, including same-name alias resolution.
function draft(source) {
  return {
    mode: source?.mode ?? "ai", text: source?.text ?? "",
    chosen: new Map(source?.chosen), reused: new Map(source?.reused),
    separate: new Map(source?.separate),
  };
}

export function setupUploadTopics({ tagChoices, topicHints, separateChoices, maxTopics, onChange, syncButton }) {
  const names = $("upload-topic-names");
  const error = $("upload-topic-error");
  const choices = $("upload-topic-choices");
  const title = $("upload-tag-target");
  const commonButton = $("upload-tag-common");
  const reset = $("upload-tag-reset");
  const modes = [...document.querySelectorAll('input[name="upload-topic-mode"]')];
  const buttons = new Map();
  let common = draft();
  let active = null;
  let editing = common;
  let loading;
  let individual = 0;
  const choice = row => row?.tagDraft ?? common;

  function header() {
    const batch = buttons.size > 1;
    title.textContent = !batch ? "태그 붙이기" : active ? "태그 · " + active.label
      : `공통 태그 · ${buttons.size - individual}개 파일에 적용`;
    title.title = title.textContent;
    commonButton.hidden = !batch || !active || individual === buttons.size;
    reset.hidden = !batch || !active?.tagDraft;
  }

  function summary(state) {
    if (state.mode === "ai") return $("upload-topic-auto-label").textContent;
    return state.mode === "choose"
      ? [...state.chosen.values()].join(", ") || "태그 선택 필요"
      : topicNames(state.text).join(", ") || "입력 필요";
  }

  function showBadge(row, value = summary(choice(row))) {
    const button = buttons.get(row);
    if (!button) return;
    button.toggleAttribute("data-individual", !!row.tagDraft);
    button.setAttribute("aria-pressed", String(row === active));
    button.setAttribute("aria-label", row.label + " 태그 편집 · " + value);
    button.title = row.label + " · " + value;
    button.lastElementChild.textContent = value;
  }

  function changed(modeChanged = false) {
    if (active && !active.tagDraft) {
      active.tagDraft = editing;
      individual++;
      header();
    }
    if (active) showBadge(active);
    else {
      const value = summary(common);
      for (const row of buttons.keys()) if (!row.tagDraft) showBadge(row, value);
    }
    onChange(active, modeChanged);
  }

  names.addEventListener("keydown", event => {
    // Enter can finish a Korean IME composition, without submitting the form.
    if (event.key === "Enter" && !event.isComposing && event.keyCode !== 229) event.preventDefault();
  });
  names.addEventListener("input", () => {
    const typed = topicNames(names.value);
    if (editing.text !== names.value) {
      editing.text = names.value;
      for (const name of editing.reused.keys()) if (!typed.includes(name)) editing.reused.delete(name);
      changed();
    }
    const message = editing.mode === "write" && typed.length > maxTopics
      ? `태그는 최대 ${maxTopics}개까지 입력할 수 있습니다. 현재 ${typed.length}개입니다.` : "";
    if (error.textContent !== message) error.textContent = message;
    names.setCustomValidity(message);
    names.setAttribute("aria-invalid", String(Boolean(message)));
    syncButton();
  });
  const hints = topicHints(names, (match, typed) => {
    editing.reused.set(match.name, match.tag_id);
    editing.separate.delete(typed);
    names.value = topicNames(names.value).map(name => name === typed ? match.name : name).join(", ");
    changed();
    names.dispatchEvent(new Event("input"));
  }, name => editing.mode === "write" && !names.validity.customError && !editing.reused.has(name),
  () => editing.separate, () => changed());
  $("upload-topic-names-row").after(hints);

  async function renderEditor() {
    loading?.abort();
    for (const radio of modes) radio.checked = radio.value === editing.mode;
    $("upload-topic-note").hidden = editing.mode !== "ai" || !$("upload-review").hidden;
    $("upload-topic-names-row").hidden = editing.mode !== "write";
    names.value = editing.text;
    names.dispatchEvent(new Event("input"));
    choices.hidden = editing.mode !== "choose";
    if (choices.hidden) return;
    const request = new AbortController();
    loading = request;
    choices.replaceChildren(el("p", { class: "note" }, "태그 목록을 불러오는 중입니다."));
    let items;
    try {
      items = await topicChoicesList(request.signal);
    } catch (err) {
      if (!request.signal.aborted) choices.replaceChildren(el("p", { class: "status error" }, errorMessage(err)));
      return;
    }
    if (request.signal.aborted) return;
    const selected = editing.chosen;
    const boxes = items.map(item => el("input", { type: "checkbox", value: item.id }));
    const settle = () => {
      for (const box of boxes) box.disabled = !box.checked && selected.size >= maxTopics;
    };
    boxes.forEach((box, index) => {
      box.checked = selected.has(box.value);
      box.addEventListener("change", () => {
        if (box.checked) selected.set(box.value, items[index].name);
        else selected.delete(box.value);
        settle();
        changed();
      });
    });
    settle();
    choices.replaceChildren(boxes.length
      ? tagChoices(boxes.map((item, index) => el("label", {}, item, " ", items[index].name)), items)
      : el("p", { class: "note" }, "아직 태그가 없습니다. ‘직접 입력’에서 새 태그를 추가하세요."));
  }

  function edit(row) {
    const previous = active;
    active = row;
    editing = row ? row.tagDraft ?? draft(common) : common;
    if (previous) showBadge(previous);
    if (row) showBadge(row);
    header();
    void renderEditor();
  }

  for (const radio of modes) {
    // Explicitly choosing an inherited mode pins it for this file, even when
    // the radio was already checked and the browser fires no change event.
    radio.addEventListener("click", () => {
      if (active && !active.tagDraft && radio.value === editing.mode) changed();
    });
    radio.addEventListener("change", () => {
      if (!radio.checked) return;
      editing.mode = radio.value;
      void renderEditor();
      changed(true);
    });
  }
  commonButton.addEventListener("click", () => edit(null));
  reset.addEventListener("click", () => {
    if (!active?.tagDraft) return;
    delete active.tagDraft;
    individual--;
    edit(active);
    onChange(active, true);
  });

  function beginRows(rows) {
    buttons.clear();
    if (!rows.length) common = draft();
    individual = rows.filter(row => row.tagDraft).length;
  }

  function rowButton(row, filename) {
    const button = el("button", { type: "button", class: "upload-file-tag",
      "aria-controls": "upload-topics", onclick: () => edit(row) }, filename, el("b", {}));
    buttons.set(row, button);
    showBadge(row);
    return button;
  }

  function finishRows(rows) {
    if (rows.length === 1) edit(rows[0]);
    else if (buttons.has(active) && active.tagDraft) edit(active);
    else edit(individual && individual === buttons.size ? rows[0] : null);
  }

  function payload(row) {
    const state = choice(row);
    if (state.mode === "choose") {
      if (!state.chosen.size) throw new UploadChoiceError("태그를 하나 이상 고르거나 ‘직접 입력’을 선택하세요.");
      return { topics: [...state.chosen.keys()] };
    }
    if (state.mode !== "write") return null;
    const values = topicNames(state.text);
    if (!values.length) throw new UploadChoiceError("태그 이름을 입력하세요.");
    if (values.length > maxTopics || values.some(name => name.length > 64 || name.includes("|"))) {
      throw new UploadChoiceError(`태그는 최대 ${maxTopics}개입니다. 새 이름은 15자, 별칭은 64자 이내로 입력하세요.`);
    }
    const topics = [...new Set(values.filter(name => state.reused.has(name)).map(name => state.reused.get(name)))];
    const typed = values.filter(name => !state.reused.has(name));
    const separate = separateChoices(typed, state.separate);
    return { ...(topics.length ? { topics } : {}), names: typed, ...(separate.length ? { separate } : {}) };
  }

  function reveal(row) {
    edit(row.tagDraft || !buttons.size ? row : null);
    buttons.get(row)?.scrollIntoView({ block: "nearest" });
    if (editing.mode === "write") names.focus({ preventScroll: true });
    else modes.find(radio => radio.checked)?.focus({ preventScroll: true });
  }

  return { beginRows, rowButton, finishRows, payload, reveal, automatic: row => choice(row).mode === "ai" };
}
