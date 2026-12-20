import { el, locationLabel } from "./dom.js";
import { CLASS_NAMES, periodName, unitName } from "./research-form.js";
import { amountText, amountView } from "./amount-format.js";

const signedString = (value) => String(value).replace(/^(-?)(\d+)(\..*)?$/, (_, sign, integer, fraction) =>
  sign + integer.replace(/\B(?=(\d{3})+(?!\d))/g, ",") + (fraction ?? ""));

// unitName adds the currency code, e.g. "십억 원 (KRW)"; the 조·억 reading needs the unit without it.
const amountOf = (value, unit) => amountText(signedString(value), String(unit ?? "").replace(/\s*\([A-Z]{3}\)$/, ""));

function magnitude(value, unit) {
  return amountView(() => renderMagnitude(value, unit));
}

function renderMagnitude(value, unit) {
  const amount = amountOf(value, unit);
  if (!amount.original) {
    return el("span", { class: "research-value", "data-value": String(value) }, `${signedString(value)} ${unit}`.trim());
  }
  return el("span", { class: "research-value", "data-value": String(value), title: `원문 표기 ${amount.original}` },
    amount.main, el("small", { class: "research-original" }, ` (원문 ${signedString(value)} ${unit})`));
}

const cites = (markers, sources, sourceButton) => el("div", { class: "research-source-links" },
  ...[...new Set(markers)].filter(marker => sources.has(marker)).map(marker => sourceButton(marker, sources.get(marker))));

function namedSection(title, children, className = "") {
  return children.length ? el("section", { class: `research-output ${className}` }, el("h3", {}, title), ...children) : null;
}

function exactFact(fact, sources, sourceButton) {
  const details = [fact.entity, fact.region, periodName(fact.period, fact.period_class, fact.fiscal_year_end),
    CLASS_NAMES[fact.status], fact.scenario].filter(Boolean);
  const footnotes = Array.isArray(fact.footnotes)
    ? fact.footnotes.map(note => typeof note === "string" ? note : note?.text).filter(Boolean) : [];
  return el("li", { "data-fact": fact.fact_id, "data-source-cell": fact.source_cell_id ?? "" },
    el("div", { class: "research-fact-heading" }, el("strong", {}, fact.label || fact.metric_id),
      magnitude(fact.value, unitName(fact.unit, fact.scale))),
    el("p", { class: "note" }, details.join(" · ")),
    fact.qualifier ? el("p", { class: "note scope" }, fact.qualifier) : null,
    ...footnotes.map(text => el("p", { class: "note" }, text)),
    cites(fact.support_markers ?? [fact.marker], sources, sourceButton));
}

const ORDER = { higher: "비교값이 더 큽니다.", lower: "비교값이 더 작습니다.", equal: "두 값이 같습니다." };

function calculation(item, sources, sourceButton) {
  const isDecrease = item.orientation === "decrease_magnitude";
  let title, value, details;
  if (item.relative) {
    title = isDecrease ? "감소율" : "상대 변화율";
    value = magnitude(item.relative.value, item.relative.unit);
    if (item.relative.denominator !== undefined) {
      const unit = item.unit ? unitName(item.unit, item.scale) : item.display_unit ?? "";
      details = amountView(() => {
        const base = item.relative.denominator;
        const amount = amountOf(base, unit);
        const raw = signedString(base) + " " + unit;
        return el("p", { class: "note" }, "분모 " + (amount.original ? amount.main + " (원문 " + raw + ")" : raw));
      });
    }
  } else if (item.absolute) {
    const points = item.absolute.unit === "%p";
    title = points ? "퍼센트포인트 차이" : isDecrease ? "감소량" : "차이";
    value = magnitude(item.absolute.value, points ? "%p" : item.unit
      ? unitName(item.unit, item.absolute.scale) : item.absolute.unit);
  } else {
    title = "크기 비교";
    value = el("strong", {}, ORDER[item.comparison] ?? "두 원본 값을 비교했습니다.");
  }
  const marks = item.source_markers ?? [...sources.values()]
    .filter(source => item.operand_fact_ids?.includes(source.fact_id)).map(source => source.marker);
  return el("li", { "data-calculation": item.id, "data-operands": (item.operand_fact_ids ?? []).join(" ") },
    el("div", { class: "research-fact-heading" }, el("strong", {}, title), value), details,
    cites(marks, sources, sourceButton));
}

export function originalValue(item, sources, sourceButton) {
  const cell = item.locator.observation;
  const notes = Array.isArray(cell.notes) ? cell.notes : [];
  const units = new Set([cell.raw_unit, ...notes.filter(note => note?.label === "unit").map(note => note.text)]
    .filter(value => typeof value === "string" && value.trim()));
  const conditions = new Set([cell.qualification,
    ...notes.filter(note => note?.label !== "unit").map(note => note?.raw || note?.text)]
    .filter(value => typeof value === "string" && value.trim()));
  return el("li", { "data-observation": cell.source_cell_id },
    el("div", { class: "research-fact-heading" }, el("strong", {}, cell.row_label),
      el("span", { class: "research-value" }, cell.raw)),
    el("dl", { class: "original-value-context" },
      el("dt", {}, "열 제목"), el("dd", {}, cell.header),
      el("dt", {}, "원문 위치"), el("dd", {}, locationLabel(item.locator)),
      units.size ? el("dt", {}, "원문 단위 표기") : null,
      units.size ? el("dd", {}, [...units].join(" / ")) : null),
    conditions.size ? el("details", { class: "original-value-notes" }, el("summary", {}, "원문 주석·조건"),
      el("ul", {}, ...[...conditions].map(text => el("li", {}, text)))) : null,
    cites([item.marker], sources, sourceButton));
}

export function researchResult(answer, applied, sourceButton, originalAction = null) {
  const sources = new Map(answer.sources.map(item => [item.marker, item]));
  const related = (item) => sources.has(item.marker);
  const facts = (answer.facts ?? []).filter(related);
  const calculated = (answer.calculations ?? []).map(item => calculation(item, sources, sourceButton));
  const converted = (answer.operations ?? []).filter(item => item.status === "ok" && item.conversion).map(item =>
    el("li", { "data-calculation": item.id }, el("div", { class: "research-fact-heading" }, el("strong", {}, "단위 환산"),
      magnitude(item.conversion.value, unitName(item.conversion.unit, item.conversion.scale))),
    cites(facts.filter(fact => item.fact_ids.includes(fact.fact_id)).flatMap(fact => fact.support_markers ?? [fact.marker]),
      sources, sourceButton)));
  const observations = (answer.observations ?? []).filter(item => related(item) && item.locator?.observation)
    .map(item => originalValue(item, sources, sourceButton));
  const compared = new Set((answer.cross_check || []).flatMap(row =>
    row.sides.flatMap(s => s.source_refs.map(i => answer.sources[i - 1]?.marker))));
  const conflicts = (answer.conflicts ?? []).filter(item => !item.values?.length
    || !item.values.every(value => compared.has(value.marker))).map(item => {
    const values = (item.values ?? []).filter(related).map(fact => el("li", {},
      magnitude(fact.value, unitName(fact.unit, fact.scale)),
      fact.qualifier ? el("p", { class: "note" }, fact.qualifier) : null,
      cites([fact.marker], sources, sourceButton)));
    return el("li", {}, el("p", {}, item.note), el("ul", {}, ...values));
  });
  const operations = new Map((answer.operations ?? []).map(op => [op.id, op]));
  const statement = (item, index) => {
    const id = `op${index+1}`;
    const op = operations.get(id);
    const labels = item.conditions.map((parts, i) => el("li", {},
      item.conditions.length === 2 ? `${i === 0 ? "기준" : "비교"} · ${parts.join(" · ")}` : parts.join(" · ")));
    const notes = (answer.limitations ?? []).filter(note => (note.operation_id ?? note.slot_id?.split(":")[0]) === id)
      .map(note => el("p", { class: "note research-reason" }, note.note));
    return el("li", { "data-operation": id, "data-status": op?.status ?? "" },
      el("strong", {}, item.kind), op ? el("span", { class: "research-outcome" }, op.status === "ok" ? "완료" : "보류") : null,
      el("ul", { class: "research-applied-conditions" }, ...labels),
      item.settings?.length ? el("p", { class: "note" }, item.settings.join(" · ")) : null,
      op?.status === "withheld" && notes.length ? el("strong", { class: "research-check-label" }, "추가 확인 필요") : null,
      ...notes);
  };
  return el("div", {},
    namedSection("검증된 업무 사실", facts.length ? [el("ul", { class: "research-data" },
      ...facts.map(fact => exactFact(fact, sources, sourceButton)))] : []),
    namedSection("계산 결과", calculated.length || converted.length
      ? [el("ul", { class: "research-data" }, ...calculated, ...converted)] : []),
    namedSection("원문 표시값", observations.length
      ? [el("p", { class: "note" }, "원문에서 확인한 값입니다. 계산에는 사용하지 않습니다."),
         el("ul", { class: "research-data" }, ...observations)] : [], "research-observations"),
    namedSection("상충하는 근거", conflicts.length ? [el("ul", { class: "research-data" }, ...conflicts)] : [],
      "research-conflicts"),
    el("details", { class: "research-applied", open: "" },
      el("summary", {}, "적용한 조건과 처리 결과"),
      el("ol", {}, ...applied.map(statement))),
    originalAction);
}
