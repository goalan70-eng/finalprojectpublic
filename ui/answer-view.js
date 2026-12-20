// Natural-language answers use a sentence for one simple value and labelled fields for complex facts.
// The server's sentences are shown unchanged whenever a state is not known here; nothing is hidden.
// Values are the server's original notation (raw) and unit, never rounded or recomputed.
import { el, withTableCopy } from "./dom.js";
import { CLASS_NAMES, periodName } from "./research-form.js";
import {
  amountText as displayAmount, amountView, formatAnswerAmounts as formatAmounts,
  koreanAmount as readAmount, PLAIN_NUMBER,
} from "./amount-format.js";

// Keep the existing public helpers available in both ES modules and the standalone HTML bundle.
export const amountText = displayAmount;
export const formatAnswerAmounts = formatAmounts;
export const koreanAmount = readAmount;

// Render a small set of answer conventions. Model output never becomes HTML, a URL, or an attribute.
function emphasis(text) {
  return text.split(/\*\*([^*\n]+)\*\*/g).map((part, index) => index % 2 ? el("strong", {}, part) : part);
}

// Split dense Korean prose only at completed sentences, never within a value or its unit.
function paragraphs(line) {
  if (line.length < 130 || line.includes("**")) return [line];
  const parts = [];
  let start = 0;
  for (const end of line.matchAll(/[다요][.!?](?=\s)/gu)) {
    const cut = end.index + end[0].length;
    if (cut - start < (parts.length ? 95 : 45) || line.length - cut < 32) continue;
    parts.push(line.slice(start, cut));
    start = cut;
  }
  return [...parts, line.slice(start)];
}

function tableCells(line) {
  if (!line?.startsWith("|") || !line.endsWith("|") || line.includes("\\|")) return null;
  const cells = line.slice(1, -1).split("|").map(cell => cell.trim());
  return cells.length > 1 ? cells : null;
}

function summaryTable(lines, start) {
  const columns = tableCells(lines[start]);
  if (!columns) return null;
  const rule = tableCells(lines[start + 1]);
  if (rule?.length !== columns.length || !rule.every(cell => /^:?-{3,}:?$/.test(cell))) return null;
  const rows = [];
  for (let i = start + 2; i < lines.length && lines[i].startsWith("|"); i++) {
    const cells = tableCells(lines[i]);
    if (cells?.length !== columns.length) return null;
    rows.push(cells);
  }
  if (!rows.length) return null;
  const row = (cells, header) => el("tr", {}, ...cells.map((cell, index) => {
    const align = rule[index].endsWith(":") ? rule[index].startsWith(":") ? "center" : "right" : "left";
    return el(header ? "th" : "td", { ...(header ? { scope: "col" } : {}), class: align }, ...emphasis(cell));
  }));
  const node = el("div", { class: "table-wrap", role: "region", "aria-label": "답변 표", tabindex: "0" },
    el("table", {}, el("thead", {}, row(columns, true)), el("tbody", {}, ...rows.map(cells => row(cells, false)))));
  return { node: withTableCopy(node), length: rows.length + 2 };
}

export function readingSummary(text, digest = false) {
  return amountView(() => summaryBody(text, digest));
}

function summaryBody(text, digest) {
  const body = el("div", { class: digest ? "reading-summary digest-summary" : "reading-summary" });
  const lines = formatAnswerAmounts(text || "").split(/\r?\n/).map(line => line.trim());
  let list = null;
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    const item = line.match(/^(?:[-*•]|(\d{1,2})[.)])\s+(.+)$/u);
    if (item) {
      const tag = item[1] ? "ol" : "ul";
      if (list?.localName !== tag) {
        list = el(tag);
        body.append(list);
      }
      list.append(el("li", item[1] ? { value: item[1] } : {}, ...emphasis(item[2])));
      continue;
    }
    list = null;
    if (!line) continue;
    const heading = line.match(/^#{1,4}\s+(.+)$/u);
    const table = summaryTable(lines, i);
    if (heading) body.append(el(digest ? "h4" : "h3", {}, ...emphasis(heading[1])));
    else if (table) {
      body.append(table.node);
      i += table.length - 1;
    } else {
      for (const part of paragraphs(line)) body.append(el("p", {}, ...emphasis(part.trim())));
    }
  }
  return body;
}

// How the answer was checked, keyed by answer.question_contract.
export const CONTRACT_TEXT = {
  numeric_lookup: "질문한 지표의 값을 원문 표에서 찾아 단위·기간·원문 위치와 함께 보여 줍니다. "
    + "질문에서 요청한 값을 모두 찾았을 때만 ‘답’으로 표시합니다.",
  numeric_change: "비교할 두 값을 모두 원문에서 찾고, 두 값의 정의·단위·기간 기준이 같을 때만 프로그램이 계산합니다.",
  structured_comparison: "비교 대상마다 원문 근거를 따로 찾습니다. 출처가 다른 값은 하나로 합치지 않고, "
    + "출처마다 발행 시점을 함께 보여 줍니다.",
  explanatory_synthesis: "질문에 나온 보고서와 핵심 표현(연도·이름 등)이 들어 있는 원문 위치를 찾아 보여 줍니다. "
    + "같은 내용이 여러 곳에 있으면 그중 한 곳을 근거로 씁니다.",
};

// Limitations whose server sentence is a fixed internal phrase. Others carry their own specific sentence.
export const LIMITATION_TEXT = {
  semantic_support_unverified: "질문과 관련된 내용인지는 원문에서 확인하세요.",
  no_contract_slots: "기업·기간·지표를 특정할 수 없어 원문 위치만 표시합니다.",
};

// Statuses that mean the server held the answer or needs the question narrowed.
// selected_report_other_company: one report is chosen and the question asks about another company (2026-12-08).
const HOLD_STATUSES = new Set(["clarification", "clarification_needed", "missing_condition", "unsupported",
  "selected_report_other_company"]);

const PERIOD_CODES = {
  h1_cumulative: "상반기 누계", q1: "1분기", q2: "2분기", q3: "3분기", q4: "4분기", q2_standalone: "2분기 단독",
};

// Only known internal phrases are rewritten; anything else stays as the server wrote it.
export function plainDescription(text) {
  if (typeof text !== "string") return "";
  return text
    .replace(/^질문 고유 식별어 '(.+)'를 포함한 근거$/, "질문의 핵심 표현 ‘$1’이 들어 있는 원문")
    .replace(/^질문이 지정한 원본 '(.+)'의 근거$/, "질문에 적힌 보고서 ‘$1’의 원문")
    .replace(/ · (h1_cumulative|q[1-4]|q2_standalone)$/, (_, code) => ` · ${PERIOD_CODES[code]}`);
}

export function limitationText(item) {
  const note = item.status === "unconfirmed_lookup"
    && item.note === "두 기업의 기간·지표·단위가 일치하는 원문 값을 각각 하나씩 확인하지 못했습니다."
    ? "두 대상의 값을 같은 기간·지표·단위로 비교할 수 있는지 확인하지 못했습니다."
    : LIMITATION_TEXT[item.status] ?? item.note;
  return [plainDescription(item.description), note].filter(Boolean).join(" · ");
}

// A change question names its two values in order: the first is the base, the second the comparison.
const OPERANDS = { 1: "기준 값", 2: "비교 값" };
export function limitationLines(answer, items) {
  const lines = items.map(item => {
    const operand = answer.question_contract === "numeric_change" && /^op\d+:([12])$/.exec(item.slot_id ?? "");
    const text = limitationText(item);
    return operand && text ? `${OPERANDS[operand[1]]}: ${text}` : text;
  }).filter(Boolean);
  return [...new Set(lines)];
}

export const NEXT_STEP = "다음에 할 일: 질문의 기업·기간·지표를 원문 표기에 맞춰 다시 질문하거나, "
  + "‘조건 선택 검색’에서 등록된 표의 항목을 직접 골라 보세요.";

export const isHold =(answer, item) => answer.status === "insufficient" || HOLD_STATUSES.has(item.status);

export const contractText = (answer) => {
  const known = CONTRACT_TEXT[answer.question_contract];
  return known ? `확인 방식: ${known}` : answer.contract_description || "";
};

// A summary line that only restates a fact shown as a card: ends with that fact's single marker
// and carries its original notation.
function restates(line, fact) {
  const raw = fact.raw ?? fact.value;
  return typeof line === "string" && raw != null && line.trimEnd().endsWith(`[${fact.marker}]`)
    && line.includes(String(raw));
}

export function otherSummaryLines(answer, facts) {
  return (answer.summary || []).filter(line => !facts.some(fact => restates(line, fact)));
}

function factUnit(fact) {
  return fact.raw_unit || fact.display_unit || fact.unit || "";
}

function factValue(raw, unit, simple = false) {
  return amountView(() => {
    const amount = amountText(raw, unit);
    const tag = simple ? "strong" : "dd";
    if (!amount.original) {
      return el(tag, { class: "fact-value" }, el("span", { class: "fact-number" }, raw), simple ? "" : " ",
        el("span", { class: "fact-unit" }, unit || "단위 표기 없음"));
    }
    const original = "원문 표기 " + amount.original;
    return el(tag, { class: "fact-value", title: original }, el("span", { class: "fact-number" }, amount.main),
      simple ? null : el("span", { class: "fact-reading" }, original));
  });
}

function factPeriod(fact) {
  if (!fact.period) return "기간 표기 없음";
  const named = periodName(String(fact.period), fact.period_class, fact.fiscal_year_end);
  const code = PERIOD_CODES[fact.period_class];
  return code && named === fact.period ? `${fact.period} (${code})` : named;
}

function subject(fact, source) {
  if (fact.entity) return el("dd", { class: "fact-entity" }, fact.entity);
  // The answer names no company. Point at the cited document rather than guessing a name.
  return el("dd", { class: "fact-entity fact-entity-missing" },
    "응답에 기업명 없음 · 출처 보고서 ", el("cite", {}, source?.label || "제목 미확인"));
}

export function factCard(fact, sources, sourceButton) {
  const source = sources.get(fact.marker);
  const classification = fact.status === "unknown" ? "실적·전망 구분 표기 없음" : CLASS_NAMES[fact.status];
  const metric = [fact.label || fact.metric_id, fact.region].filter(Boolean).join(" · ");
  const markers = factMarkers(fact, sources);
  const raw = String(fact.raw ?? fact.value);
  const unit = factUnit(fact);
  return el("li", { class: "fact-card", "data-fact": fact.fact_id ?? "" },
    el("dl", { class: "fact-fields" },
      el("dt", {}, "대상"), subject(fact, source),
      el("dt", {}, "지표"), el("dd", { class: "fact-metric" }, metric,
        fact.qualifier ? el("span", { class: "fact-qualifier" }, ` (원문 구분: ${fact.qualifier})`) : null),
      el("dt", {}, "기간"), el("dd", { class: "fact-period" }, factPeriod(fact),
        classification ? ` · ${classification}` : "", fact.scenario ? ` · ${fact.scenario}` : ""),
      el("dt", {}, "값"), factValue(raw, unit),
      el("dt", {}, "출처"), el("dd", { class: "fact-source" },
        ...markers.map(marker => sourceButton(marker, sources.get(marker))))));
}

// Use a sentence only for an unambiguous published value. Comparisons, estimates,
// conversions and qualified values keep their explicit fields.
export function singleFactView(answer, sources, sourceButton) {
  if (answer.status !== "answered" || answer.question_contract !== "numeric_lookup"
      || answer.facts?.length !== 1 || answer.sources.length !== 1 || answer.comparison
      || answer.conflicts?.length || answer.calculations?.length || answer.observations?.length
      || answer.cross_check?.length || answer.limitations?.length || answer.narrative_status === "published") return null;
  const fact = answer.facts[0];
  const unit = factUnit(fact);
  const raw = String(fact.raw ?? fact.value ?? "");
  if (!fact.entity || !fact.label || !fact.period || !unit || !PLAIN_NUMBER.test(raw)
      || !["reported", "actual"].includes(fact.status) || fact.scenario || fact.qualifier
      || fact.region || (fact.scale && String(fact.scale) !== "1") || koreanAmount(raw, unit, "korean")
      || factMarkers(fact, sources).length !== 1 || !sources.has(fact.marker)) return null;
  const period = factPeriod(fact);
  const when = period.replace(/ \(달력연도\)$/, "");
  const metric = fact.label + (fact.status === "actual" ? " 실적" : "");
  const last = metric.charCodeAt(metric.length - 1);
  const particle = last < 0xac00 || last > 0xd7a3 ? " 값은 " : (last - 0xac00) % 28 ? "은 " : "는 ";
  return el("div", { class: "fact-sentence", "data-fact": fact.fact_id ?? "" },
    el("p", {}, el("span", { class: "fact-period", title: period }, when), " ",
      el("span", { class: "fact-entity" }, fact.entity), " ", el("span", { class: "fact-metric" }, metric), particle,
      factValue(raw, unit, true), "입니다."),
    el("div", { class: "fact-source" }, sourceButton(fact.marker, sources.get(fact.marker), true)));
}

// Source markers a value card shows as its own "출처" buttons.
function factMarkers(fact, sources) {
  return [...new Set(fact.support_markers ?? [fact.marker])].filter(marker => sources.has(marker));
}

// Every marker already shown inside the value cards, so the list under the answer need not repeat it.
export function cardMarkers(facts, sources) {
  return new Set(facts.flatMap(fact => factMarkers(fact, sources)));
}

// The server replaces a number it cannot tie to a table cell with "…". True when such marks make up
// most of the text (a table page read as flat text), which the evidence card then folds.
// A line that is only "…" is the card's own clipping mark, not a hidden number.
export function mostlyMasked(text) {
  const tokens = String(text ?? "").split("\n").filter(line => line.trim() !== "…").join(" ").split(/\s+/).filter(Boolean);
  const masked = tokens.filter(token => token.includes("…")).length;
  return masked >= 6 && masked * 5 >= tokens.length * 2;
}

// The note under an AI answer that looked at a page picture. The server names the summary numbers that no page
// shown as text holds (unmatched_numbers): read off the picture or worked out by the model, so not compared.
export function pictureNote(reading) {
  if (!reading?.looked?.length) return "";
  const numbers = reading.unmatched_numbers;
  if (!Array.isArray(numbers)) {
    return "그림에서 읽은 값은 원문 텍스트와 대조하지 못했습니다.";
  }
  if (numbers.length) {
    return `${numbers.join(", ")} — 그림에서 읽었거나 AI가 계산한 값일 수 있어 원문 텍스트와 대조하지 못했습니다.`;
  }
  return "";
}

// Very short question (one or two words) with nothing verified: say what to add.
export function needsQuestionHint(question, answer) {
  const words = String(question || "").trim().split(/\s+/).filter(Boolean);
  return answer.status !== "answered" && !(answer.facts || []).length && !(answer.calculations || []).length
    && words.length <= 2 && words.join("").length <= 12;
}

export function questionHint() {
  return el("div", { class: "question-hint", id: "question-hint" },
    el("p", {}, "수치를 찾으려면 기업이나 기관, 기간, 항목을 함께 입력하세요."));
}

export function limitationBlock(title, notes, className, next = "") {
  return notes.length ? el("section", { class: `answer-limits ${className}` },
    el("h3", {}, title), el("ul", {}, ...notes.map(text => el("li", {}, text))),
    next ? el("p", { class: "answer-next" }, next) : null) : null;
}
