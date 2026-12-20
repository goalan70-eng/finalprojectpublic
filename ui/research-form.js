import { researchFilters } from "./api.js";
import { $, el, status } from "./dom.js";

export const CLASS_NAMES = {
  actual: "실적", estimate: "추정", preliminary: "잠정", forecast: "전망", unknown: "분류 미기재",
};

const PERIOD_CLASSES = {
  calendar_year: "달력연도", fiscal_year: "회계연도", calendar_quarter: "달력 분기",
  fiscal_quarter: "회계 분기", calendar_half: "달력 반기", fiscal_half: "회계 반기",
  explicit_month_range: "월 범위",
};
const CURRENCIES = { JPY: "엔", KRW: "원", USD: "미국 달러", EUR: "유로" };
const SCALES = { "1": "", "1000": "천 ", "10000": "만 ", "1000000": "백만 ", "100000000": "억 ", "1000000000": "십억 " };

export function unitName(unit, scale) {
  if (!unit) return "단위 미기재";
  const prefix = SCALES[scale || "1"] ?? (`×${scale} `);
  return prefix + (CURRENCIES[unit] ? `${CURRENCIES[unit]} (${unit})` : unit);
}

// A value read from a table whose header gives only the period ("Q3 2026") has a class "unstated_*": the period is
// still written in words, with the missing calendar/fiscal basis said instead of the raw code (2026-12-08).
export function periodName(period, basis, close) {
  const name = PERIOD_CLASSES[basis] ?? (/^unstated_(year|quarter|half)$/.test(basis ?? "") && /^\d{4}(-[QH]\d)?$/.test(period ?? "")
    ? "달력·회계 기준 표기 없음" : null);
  if (!name) return period ?? "";
  const [year, part] = period.split("-");
  const key = basis === "explicit_month_range" ? period.replace("/", " ~ ")
    : part?.startsWith("Q") ? `${year}년 ${part.slice(1)}분기`
    : part?.startsWith("H") ? `${year}년 ${part.endsWith("1") ? "상반기" : "하반기"}` : `${year}년`;
  return `${key} (${name}${close ? `, ${close} 마감` : ""})`;
}

const kindOptions = {
  lookup: "수치 조회", comparison: "두 조건 비교", convert: "단위 환산", displayed_value: "원문 표시값 확인",
};
const comparisonOptions = {
  compare: "크기 비교", absolute_change: "차이", relative_change: "상대 변화율 (%)",
  percentage_points: "퍼센트포인트 차이 (%p)",
};
const ALL = "*";
const FIELDS = [
  ["metric", "지표", row => row.metric, value => value],
  ["entity", "기업", row => row.entity, value => value ?? "기업 미기재"],
  ["region", "국가·지역", row => row.region, value => value ?? "지역 미기재"],
  ["period", "기간", row => [row.period, row.period_class, row.fiscal_year_end], args => periodName(...args)],
  ["status", "자료 분류", row => row.status, value => CLASS_NAMES[value] ?? value],
  ["unit", "단위·통화", row => [row.unit, row.scale], args => unitName(...args)],
  ["scope", "집계 범위", row => row.aggregation_scope, value => value ?? "범위 미지정"],
  ["scenario", "시나리오", row => row.scenario, value => value ?? "시나리오 미지정"],
];

function options(node, values, placeholder, auto = false) {
  const previous = node.value;
  const next = values.some(([key]) => key === previous) ? previous : auto && values.length === 1 ? values[0][0] : "";
  // Retain the same focused select across metadata refreshes.
  node.replaceChildren(el("option", { value: "" }, placeholder),
    ...values.map(([value, label]) => el("option", { value }, label)));
  node.value = next;
  return next;
}

function select(field, entries = []) {
  return el("select", { "data-field": field }, ...entries.map(([value, label]) => el("option", { value }, label)));
}
const label = (text, control) => el("label", {}, text, control);

function displayedFields() {
  const cellDocument = select("cell-document");
  const page = el("input", { type: "number", min: "1", step: "1", "data-field": "page" });
  const table = el("input", { type: "number", min: "1", step: "1", "data-field": "table-number" });
  const rowLabel = el("input", { maxlength: "256", "data-field": "row-label" });
  const columnHeader = el("input", { maxlength: "256", "data-field": "column-header" });
  const grid = el("div", { class: "research-grid" }, label("보고서", cellDocument), label("물리 페이지", page),
    label("행 이름", rowLabel), label("열 제목", columnHeader), label("표 번호 (선택)", table));
  return { cellDocument, page, table, rowLabel, columnHeader, grid };
}

function displayedOperation(fields) {
  const cell = { document_id: fields.cellDocument.value, page: Number(fields.page.value),
    row_label: fields.rowLabel.value.trim(), column_header: fields.columnHeader.value.trim() };
  if (!cell.document_id || !Number.isSafeInteger(cell.page) || cell.page < 1 || !cell.row_label || !cell.column_header) {
    return null;
  }
  if (fields.table.validity.badInput) return null;
  if (fields.table.value) {
    const table = Number(fields.table.value);
    if (!Number.isSafeInteger(table) || table < 1) return null;
    cell.table = table;
  }
  return { operation: { kind: "displayed_value", cell },
    applied: { kind: kindOptions.displayed_value, conditions: [[fields.cellDocument.selectedOptions[0].textContent,
      `${cell.page}쪽`, cell.row_label, cell.column_header, ...(cell.table ? [`표 ${cell.table}`] : [])]] } };
}

function makeTarget(title) {
  const fields = new Map(["document", ...FIELDS.map(([key]) => key)].map(key => [key, select(key)]));
  const primary = FIELDS.slice(0, 5);
  const optional = FIELDS.slice(5);
  const advanced = el("details", { class: "research-advanced" },
    el("summary", {}, "단위·집계 범위·시나리오"),
    el("div", { class: "research-grid" }, ...optional.map(([field, name]) => label(name, fields.get(field)))));
  const node = el("fieldset", { class: "research-target" }, el("legend", {}, title),
    el("div", { class: "research-grid" }, label("보고서", fields.get("document")),
      ...primary.map(([field, name]) => label(name, fields.get(field)))), advanced);
  return { node, fields, advanced, advancedFields: new Set(optional.map(([field]) => field)) };
}

function active() {
  return !$("research-form").hidden;
}

export function initResearch({ submit, edit, reload, isPdf, coverage }) {
  const list = $("research-operations");
  const fieldset = $("research-fields");
  const button = $("research-submit");
  const notices = $("research-filters-status");
  const inputNotice = $("research-input-status");
  const originalFields = $("research-original-fields");
  const original = displayedFields();
  const originalStatus = el("p", { class: "note", role: "status" });
  originalFields.append(
    el("p", { class: "note" }, "PDF에서 물리 쪽과 행·열 이름을 확인해 입력하세요. 인쇄 쪽번호와 다를 수 있습니다."),
    original.grid, originalStatus);
  const cards = [];
  let documents = [];
  let rows = [];
  let load = null;
  let ready = false;
  let busy = false;
  let originalMode = false;
  let originalSource = null;
  let originalVersion = null;
  let copiedLabels = false;

  function eligibleReports() {
    return new Set(rows.map(row => row.document_id)).size;
  }

  // Conditions exist only for reports with a verified table value. When that is some of the registered
  // reports, say how many and where to look for the rest (not in 원문 값 탐색, which lists every PDF).
  function coverageNote() {
    const eligible = eligibleReports();
    if (originalMode || !eligible || eligible >= documents.length) return "";
    return `조건을 고를 수 있는 것은 표의 값이 확인된 보고서입니다: 등록된 ${documents.length}건 중 ${eligible}건. `
      + "다른 보고서는 ‘자연어 검색’이나 ‘원문 값 탐색’을 이용하세요.";
  }

  function originalDocuments() {
    return documents.filter(isPdf);
  }

  function updateOriginal() {
    const pdfs = originalDocuments();
    const selected = options(original.cellDocument, pdfs.map(doc => [doc.document_id, doc.label]), "등록된 PDF를 선택하세요");
    const current = pdfs.find(doc => doc.document_id === selected);
    if (originalVersion && current?.version !== originalVersion) {
      original.rowLabel.value = "";
      original.columnHeader.value = "";
      original.page.value = "";
      original.table.value = "";
      copiedLabels = false;
    }
    originalVersion = current?.version ?? null;
    if (originalSource && pdfs.some(doc => doc.document_id === originalSource.document_id && doc.version === originalSource.version)) {
      original.cellDocument.value = originalSource.document_id;
      originalVersion = originalSource.version;
      original.page.value = originalSource.locator.number;
      const cell = originalSource.locator.observation || originalSource.locator.cell;
      original.rowLabel.value = cell?.row_label ?? "";
      original.columnHeader.value = cell?.header ?? "";
      original.table.value = originalSource.locator.observation?.table ?? "";
      copiedLabels = Boolean(cell?.row_label && cell?.header);
      originalSource = null;
    }
    status(originalStatus, copiedLabels && original.cellDocument.value
      ? "열어 본 원문 셀에서 행과 열 이름을 가져왔습니다."
      : "");
  }

  function controls() {
    fieldset.disabled = !ready;
    originalFields.disabled = !ready || originalDocuments().length === 0;
    button.disabled = (originalMode ? originalFields.disabled : !ready) || busy;
    $("research-add").disabled = !ready || cards.length === 16;
    cards.forEach((card, index) => {
      card.legend.textContent = `작업 ${index + 1}`;
      card.remove.setAttribute("aria-label", `작업 ${index + 1} 삭제`);
      card.remove.disabled = cards.length === 1;
    });
  }

  function updateTarget(target) {
    const fields = target.fields;
    const doc = fields.get("document");
    const eligible = new Set(rows.map(row => row.document_id));
    const reportOptions = documents.filter(item => eligible.has(item.document_id))
      .map(item => [item.document_id, item.label]);
    const anyReport = rows.some(row => row.status !== "unknown");
    const selected = options(doc, [...(anyReport ? [[ALL, "모든 승인 등록 자료"]] : []), ...reportOptions], "보고서를 선택하세요");
    let candidates = rows.filter(row => selected === ALL ? row.status !== "unknown" : row.document_id === selected);
    let complete = Boolean(selected);
    for (const [field, name, read, format] of FIELDS) {
      const node = fields.get(field);
      const unique = new Map(candidates.map(row => {
        const value = read(row) ?? null;
        return [JSON.stringify(value), format(value)];
      }));
      node.disabled = unique.size === 0;
      const choice = options(node, [...unique], `${name} 선택`, true);
      if (!choice && unique.size > 1 && target.advancedFields.has(field)) target.advanced.open = true;
      if (choice) candidates = candidates.filter(row => JSON.stringify(read(row) ?? null) === choice);
      else candidates = [];
      complete &&= Boolean(choice);
    }
    target.selection = complete ? candidates[0] : null;
    target.document = selected;
  }

  function updateCard(card) {
    card.targets.forEach(updateTarget);
    if (card.cellDocument) {
      options(card.cellDocument, documents.map(item => [item.document_id, item.label]), "PDF 보고서를 선택하세요");
    }
    if (card.calculations) {
      const relative = card.calculations.find(choice => choice.value === "relative_change").checked;
      card.denominator.closest("label").hidden = !relative;
      const withDirection = card.calculations.some(choice =>
        choice.checked && (choice.value === "relative_change" || choice.value === "absolute_change"));
      card.orientation.closest("label").hidden = !withDirection;
    }
  }

  function updateCards() {
    cards.forEach(updateCard);
    updateOriginal();
    controls();
  }

  function renderFields(card) {
    const kind = card.kind.value;
    Object.assign(card, { targets: [], targetUnit: null, calculations: null, cellDocument: null });
    if (kind === "displayed_value") {
      Object.assign(card, displayedFields());
      card.body.replaceChildren(el("p", { class: "note" }, "PDF에 적힌 행과 열 이름으로 표시값을 확인합니다."),
        card.grid);
    } else if (kind === "comparison") {
      card.targets = [makeTarget("기준 조건"), makeTarget("비교 조건")];
      if (card.baseline) for (const [field, value] of card.baseline) {
        const node = card.targets[0].fields.get(field);
        node.append(el("option", { value }, value));
        node.value = value;
      }
      card.calculations = Object.keys(comparisonOptions).map(value => {
        const input = el("input", { type: "checkbox", value, "data-field": value });
        input.checked = value === "compare";
        return input;
      });
      card.denominator = select("denominator", [["", "분모를 선택하세요"], ["before", "기준 조건의 값"], ["after", "비교 조건의 값"]]);
      card.orientation = select("orientation", [["signed", "비교값 − 기준값"], ["decrease_magnitude", "감소량 (양수)"]]);
      card.normalize = el("input", { type: "checkbox", "data-field": "normalize" });
      card.body.replaceChildren(...card.targets.map(target => target.node),
        el("fieldset", { class: "research-calculations" }, el("legend", {}, "비교·계산 방식"),
          el("div", { class: "research-choices" }, ...card.calculations.map(option =>
            el("label", {}, option, comparisonOptions[option.value]))),
          el("div", { class: "research-grid" }, label("변화 방향", card.orientation), label("변화율 분모", card.denominator)),
          el("label", { class: "research-inline" }, card.normalize, "같은 기본 단위로 배율 맞추기")));
    } else {
      card.targets = [makeTarget("조회 조건")];
      if (card.baseline) for (const [field, value] of card.baseline) {
        const node = card.targets[0].fields.get(field);
        node.append(el("option", { value }, value));
        node.value = value;
      }
      card.body.replaceChildren(card.targets[0].node);
      if (kind === "convert") {
        card.targetUnit = el("input", { maxlength: "256", placeholder: "예: 대, 천 대, million JPY", "data-field": "target-unit" });
        card.body.append(label("환산할 단위", card.targetUnit));
      }
    }
    updateCard(card);
  }

  function notifyEdit() {
    status(inputNotice, "");
    edit();
  }

  function addCard(focus = false) {
    const legend = el("legend", {});
    const kind = select("kind", Object.entries(kindOptions));
    const remove = el("button", { class: "secondary", type: "button" }, "삭제");
    const body = el("div", { class: "research-operation-body" });
    const node = el("fieldset", { class: "research-operation" }, legend,
      el("div", { class: "research-operation-head" }, label("작업 유형", kind), remove), body);
    const card = { node, kind, legend, remove, body, targets: [] };
    cards.push(card);
    list.append(node);
    kind.addEventListener("change", () => {
      card.baseline = card.targets[0] && [...card.targets[0].fields].filter(([, field]) => field.value)
        .map(([key, field]) => [key, field.value]);
      renderFields(card);
    });
    node.addEventListener("change", () => {
      updateCard(card);
      notifyEdit();
    });
    remove.addEventListener("click", () => {
      const index = cards.indexOf(card);
      cards.splice(index, 1);
      node.remove();
      controls();
      (cards[index] ?? cards.at(-1)).kind.focus();
      notifyEdit();
    });
    renderFields(card);
    controls();
    if (focus) kind.focus();
  }

  function reset(focus = false) {
    cards.length = 0;
    list.replaceChildren();
    $("research-keywords").value = "";
    addCard(focus);
  }

  function freezeTarget(target) {
    const row = target.selection;
    if (!row) return null;
    const targetRequest = {
      metric: row.metric, period: row.period, period_class: row.period_class, unit: row.unit, scale: row.scale,
      ...Object.fromEntries(["entity", "region", "fiscal_year_end", "scenario", "aggregation_scope"]
        .filter(field => row[field] != null).map(field => [field, row[field]])),
      ...(row.status === "unknown" ? { allow_unclassified: true } : { include_statuses: [row.status] }),
      ...(target.document === ALL ? {} : { document_ids: [target.document] }),
    };
    const conditions = [...target.fields.values()].map(field => field.selectedOptions[0]?.textContent);
    return { targetRequest, conditions };
  }

  function requestOf() {
    const operations = [];
    const applied = [];
    const selectedDocs = new Set();
    for (const [index, card] of cards.entries()) {
      const error = (text, control) => ({ error: `작업 ${index + 1}: ${text}`, control });
      const kind = card.kind.value;
      if (kind === "displayed_value") {
        const query = displayedOperation(card);
        if (!query) {
          return error("보고서, 물리 페이지, 행 이름과 열 제목을 확인하세요.", card.cellDocument);
        }
        operations.push(query.operation);
        selectedDocs.add(query.operation.cell.document_id);
        applied.push(query.applied);
        continue;
      }
      const selections = card.targets.map(freezeTarget);
      if (selections.some(item => !item)) {
        const target = card.targets[selections.indexOf(null)];
        return error("보고서와 조회 조건을 선택하세요.", [...target.fields.values()].find(item => !item.value && !item.disabled));
      }
      const targets = selections.map(item => item.targetRequest);
      const conditions = selections.map(item => item.conditions);
      for (const target of targets) for (const id of target.document_ids ?? []) selectedDocs.add(id);
      if (kind === "comparison") {
        const selected = card.calculations.filter(choice => choice.checked);
        if (!selected.length) return error("비교 또는 계산 방식을 선택하세요.", card.calculations[0]);
        if (selected.some(choice => choice.value === "relative_change") && !card.denominator.value) {
          return error("상대 변화율의 분모를 선택하세요.", card.denominator);
        }
        for (const { value } of selected) {
          const operation = { kind: value, targets };
          const settings = [];
          if (value === "relative_change") {
            operation.denominator = card.denominator.value;
            settings.push(`분모 ${card.denominator.selectedOptions[0].textContent}`);
          }
          if (["relative_change", "absolute_change"].includes(value)) {
            if (card.orientation.value !== "signed") operation.orientation = card.orientation.value;
            settings.push(card.orientation.selectedOptions[0].textContent);
          }
          if (card.normalize.checked) {
            operation.normalize_scale = true;
            settings.push("기본 단위로 배율 맞춤");
          }
          operations.push(operation);
          applied.push({ kind: comparisonOptions[value], conditions, settings });
        }
      } else {
        const operation = { kind, targets };
        if (kind === "convert") {
          operation.target_unit = card.targetUnit.value.trim();
          if (!operation.target_unit) return error("환산할 단위를 입력하세요.", card.targetUnit);
        }
        operations.push(operation);
        applied.push({ kind: kindOptions[kind], conditions,
          settings: operation.target_unit ? [`요청 단위 ${operation.target_unit}`] : [] });
      }
    }
    if (operations.length > 16) return { error: "한 요청에서 계산을 포함해 최대 16개 작업을 실행할 수 있습니다." };
    const evidence = $("research-keywords").value.trim();
    return { request: { operations, presentation: "table", ...(evidence ? { evidence_query: evidence } : {}) },
      applied, dependencies: documents.filter(item => selectedDocs.has(item.document_id)) };
  }

  function suspend(message, error = true) {
    load?.abort();
    load = null;
    documents = [];
    rows = [];
    ready = false;
    originalSource = null;
    updateCards();
    status(notices, message, error);
  }

  async function refresh(versions) {
    if (!active() || !versions) return;
    load?.abort();
    const controller = new AbortController();
    load = controller;
    const latest = () => load === controller && !controller.signal.aborted && active();
    ready = false;
    const current = (doc) => {
      const state = versions.get(doc.document_id);
      return state?.current && state.version === doc.version;
    };
    documents = documents.filter(current);
    rows = rows.filter(current);
    if (originalSource && !current(originalSource)) originalSource = null;
    updateCards();
    status(notices, "등록된 원본의 조건을 확인하고 있습니다.");
    try {
      const result = await researchFilters(controller.signal);
      if (!latest()) return;
      documents = result.documents.filter(current);
      const byId = new Map(documents.map(doc => [doc.document_id, doc.version]));
      rows = result.filters.filter(row => byId.get(row.document_id) === row.version);
      ready = documents.length > 0;
      coverage?.(eligibleReports(), documents.length);
      status(notices, originalMode && !originalDocuments().length ? "원문 값을 확인할 승인 PDF를 먼저 등록하세요."
        : !ready ? "먼저 승인 원본을 등록하세요." : rows.length || originalMode
        ? coverageNote() : "수치 조회에 사용할 조건이 없습니다. PDF에 표시된 값을 직접 확인할 수 있습니다.");
      updateCards();
    } catch (error) {
      if (latest()) suspend(error.httpStatus === 404
        ? "조건 선택 API를 사용할 수 없습니다. D1 서버를 연결하거나 자연어 검색을 이용하세요."
        : "조건 목록을 확인하지 못했습니다. 조건 목록을 새로고침하세요.");
    }
  }

  $("research-form").addEventListener("submit", event => {
    event.preventDefault();
    if (!ready) return;
    if (originalMode) {
      const query = displayedOperation(original);
      const source = originalDocuments().find(doc => doc.document_id === query?.operation.cell.document_id);
      if (!source) {
        const incomplete = [original.cellDocument, original.page, original.rowLabel, original.columnHeader]
          .find(control => !control.value.trim() || !control.validity.valid);
        status(inputNotice, incomplete ? "PDF 보고서와 물리 쪽, 행 이름, 열 제목을 입력하세요."
          : "표 번호는 1 이상의 정수로 입력하세요.", true);
        (incomplete || original.table).focus();
        return;
      }
      status(inputNotice, "");
      submit({ request: { operations: [query.operation], presentation: "table" },
        applied: [query.applied], dependencies: [source] });
      return;
    }
    const plan = requestOf();
    if (plan.error) {
      notifyEdit();
      status(inputNotice, plan.error, true);
      plan.control?.focus();
      return;
    }
    status(inputNotice, "");
    submit(plan);
  });
  $("research-keywords").addEventListener("input", notifyEdit);
  list.addEventListener("input", event => {
    if (event.target instanceof HTMLInputElement && event.target.type !== "checkbox") notifyEdit();
  });
  original.cellDocument.addEventListener("change", () => {
    original.page.value = original.rowLabel.value = original.columnHeader.value = "";
    original.table.value = "";
    copiedLabels = false;
    updateOriginal();
    notifyEdit();
  });
  originalFields.addEventListener("input", event => {
    if (event.target === original.cellDocument) return;
    copiedLabels = false;
    status(originalStatus, "");
    notifyEdit();
  });
  $("research-add").addEventListener("click", () => { addCard(true); notifyEdit(); });
  $("research-reset").addEventListener("click", () => { reset(true); notifyEdit(); });
  $("research-refresh").addEventListener("click", reload);
  reset();
  return {
    refresh, suspend, active, busy(value) { busy = value; controls(); },
    setOriginal(enabled) {
      originalMode = enabled;
      fieldset.hidden = enabled;
      originalFields.hidden = !enabled;
      $("research-actions").hidden = enabled;
      button.textContent = enabled ? "원문 표시값 확인" : "선택한 조건으로 검색";
      status(inputNotice, "");
      if (ready) status(notices, enabled && !originalDocuments().length
        ? "원문 값을 확인할 승인 PDF를 먼저 등록하세요."
        : !enabled && !rows.length ? "수치 조회에 사용할 조건이 없습니다. 원문 값 탐색에서 PDF 표기를 확인할 수 있습니다."
        : coverageNote());
      controls();
    },
    useOriginalSource(source) {
      originalSource = source;
      updateOriginal();
      $("research-form").scrollIntoView({ block: "nearest" });
      original.rowLabel.focus({ preventScroll: true });
    },
    keepsPreview(source) {
      return originalMode && source?.locator?.kind === "page"
        && source.document_id === original.cellDocument.value && source.version === originalVersion
        && source.locator.number === Number(original.page.value);
    },
  };
}
