// Text from documents and the server is only ever inserted as text nodes.
export const $ = (id) => document.getElementById(id);

// Key events in a focused preview do not bubble to the surrounding workspace.
export function onWorkspaceKeydown(listener) {
  document.addEventListener("keydown", listener);
  document.addEventListener("akasha:viewer-document", () => {
    $("viewer-frame")?.contentDocument?.addEventListener("keydown", listener);
  });
}

export function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (key === "class") node.className = value;
    else if (key === "onclick") node.addEventListener("click", value);
    else node.setAttribute(key, value);
  }
  node.append(...children.filter((child) => child !== null && child !== undefined));
  return node;
}

export function status(node, message, isError = false) {
  node.textContent = message;
  node.classList.toggle("error", isError);
}

// Only the most recent copy action can open a manual selection.
let copyRequest = 0;
export function copyAction(name, label, getText, icon = "copy") {
  const button = el("button", { type: "button", class: "secondary icon-button chat-action " + name,
    "data-icon": icon, "aria-label": label });
  const done = el("span", { class: "visually-hidden", role: "status" });
  const control = el("span", { class: "copy-action" }, button, done);
  let resetTimer;
  function reset() {
    button.dataset.icon = icon;
    done.textContent = "";
  }
  button.addEventListener("click", async () => {
    const text = getText();
    const request = ++copyRequest;
    document.querySelector(".copy-manual")?.remove();
    clearTimeout(resetTimer);
    reset();
    try {
      await navigator.clipboard.writeText(text);
      button.dataset.icon = "check";
      done.textContent = "복사했습니다.";
      resetTimer = setTimeout(reset, 1800);
    } catch {
      if (!button.isConnected || request !== copyRequest) return;
      const area = el("textarea", { class: "copy-fallback", rows: "4", readonly: "", "aria-label": label });
      area.value = text;
      function close() {
        fallback.remove();
        button.focus({ preventScroll: true });
      }
      const fallback = el("span", { class: "copy-manual" },
        el("span", { class: "note", role: "status" }, "자동 복사가 막혀 있습니다. 선택한 내용을 직접 복사하세요."),
        el("button", { type: "button", class: "link", "aria-label": "수동 복사 닫기", onclick: close }, "닫기"), area);
      fallback.addEventListener("keydown", event => {
        if (event.key !== "Escape" || event.isComposing) return;
        event.preventDefault();
        event.stopPropagation();
        close();
      });
      (button.closest(".copy-row, .table-tools, li") || control).append(fallback);
      area.focus();
      area.select();
    }
  });
  return control;
}

function spreadsheetCell(cell) {
  const raw = (cell.querySelector(".value-original") || cell).textContent.replace(/[\t\r\n]+/g, " ").trim();
  // Keep signed numbers numeric, but don't paste document or model text as a spreadsheet formula.
  if (/^[+-](?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?%?$/.test(raw)) return raw;
  return /^[=+\-@＝＋－＠]/u.test(raw) ? "'" + raw : raw;
}

export function withTableCopy(view) {
  const table = view.querySelector("table");
  const copy = copyAction("copy-table", "표 복사", () =>
    [...table.rows].map(row => [...row.cells].map(spreadsheetCell).join("\t")).join("\n"), "ak-copy-table");
  return el("div", { class: "copyable-table" }, view, el("div", { class: "table-tools" }, copy));
}

// Keep printed page labels and precise table or chart coordinates in the visible link.
export function shortLocation(locator) {
  const unit = { page: "쪽", section: "절", slide: "슬라이드" }[locator?.kind];
  return unit && Number.isInteger(locator.number) && !locator.printed_label
    && !locator.cell && !locator.observation && !locator.native
    ? locator.number + unit : locationLabel(locator);
}

export function locationLabel(locator) {
  if (!locator || !Number.isInteger(locator.number)) return "위치 정보 없음";
  const printed = locator.printed_label;
  if (locator.kind === "page") {
    const cell = locator.cell || locator.observation;
    const page = `PDF ${locator.number}쪽` + (printed ? ` (인쇄 쪽번호 ${printed})` : "");
    return cell ? `${page} · 표 ${cell.table}, ${cell.row}행 ${cell.column}열` : page;
  }
  if (locator.kind === "slide") {
    const native = locator.native;
    const slide = `슬라이드 ${locator.number}`;
    if (!native) return slide;
    const position = native.structure === "table" ? `표 ${native.row}행 ${native.column}열`
      : `차트 계열 ${native.series_index}, 범주 ${native.category_index}`;
    return `${slide} · 도형 ${native.shape_id} · ${position}`;
  }
  if (locator.kind === "section") {
    const heading = locator.heading || printed;
    const section = heading ? `DOCX 절 「${heading}」 (${locator.number}번째 구간)` : `DOCX ${locator.number}번째 절`;
    const cell = locator.cell;
    return cell ? `${section} · 표 ${cell.table}, ${cell.row}행 ${cell.column}열` : section;
  }
  if (locator.kind === "sheet") {
    const range = printed || `시트 구간 ${locator.number}`;
    const address = cellAddress(locator.cell || locator.observation);
    return address ? `${range} · ${address}` : range;
  }
  return "위치 정보 없음";
}

// A cited sheet cell's address ("F2"): the one the server gave, else built from its row and column.
function cellAddress(cell) {
  if (!cell) return null;
  if (typeof cell.address === "string" && cell.address) return cell.address;
  if (!Number.isInteger(cell.row) || !Number.isInteger(cell.column) || cell.row < 1 || cell.column < 1) return null;
  let letters = "";
  for (let n = cell.column; n > 0; n = Math.floor((n - 1) / 26)) letters = String.fromCharCode(65 + ((n - 1) % 26)) + letters;
  return `${letters}${cell.row}`;
}
