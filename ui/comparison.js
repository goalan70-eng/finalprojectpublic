// Table and chart are drawn from one row list taken from one artifact of one source.
// Values arrive as precision-preserving strings and are shown exactly as received.
// Nothing is parsed out of prose, and different sources are never merged into one scale.
import { el, locationLabel, withTableCopy } from "./dom.js";
import { sameLocation } from "./viewer.js";
import { amountText, amountView, watchAmounts } from "./amount-format.js";

const SVG = "http://www.w3.org/2000/svg";
const NUMBER = /^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$/;
const LARGE = 12;       // beyond this, one bar per row stops being readable
const SERIES_LIMIT = 4; // validated categorical slots used by the line chart
const filled = (value) => typeof value === "string" && value.trim() !== "";

export function checkItem(item, locator) {
  if (!filled(item.unit) || !filled(item.definition)) return "단위 또는 지표 정의가 없습니다.";
  if (!sameLocation(item.locator, locator)) return "수치의 원문 위치가 연결된 근거와 일치하지 않습니다.";
  if (!Array.isArray(item.rows) || item.rows.length === 0) return "수치 행이 없습니다.";
  for (const row of item.rows) {
    if (typeof row.value !== "string" || !NUMBER.test(row.value) || !Number.isFinite(Number(row.value))) {
      return "숫자로 확인할 수 없는 값이 있습니다.";
    }
    if (!filled(row.period)) return "기간이 없는 값이 있습니다.";
    if (row.unit && row.unit !== item.unit) return "행마다 단위가 달라 직접 비교할 수 없습니다.";
  }
  return null;
}

// A table item and a chart item carrying the same data are one dataset with two views.
export function uniqueItems(items) {
  const seen = new Map();
  for (const item of items) {
    const key = JSON.stringify([item.unit, item.definition, item.scope, item.locator, item.native_source?.shape_id,
      item.rows?.map((row) => [row.period, row.scenario, row.value, row.native_locator])]);
    if (!seen.has(key)) seen.set(key, item);
  }
  return [...seen.values()];
}

const seriesLabel = (row) => row.scenario || row.series_label || "";
const rowName = (row) => [row.period_label || row.period, seriesLabel(row)].filter(Boolean).join(" · ");
const distinct = (values) => [...new Set(values)];
// Chart labels may be shortened; the table and the tooltip keep the value exactly as received.
// Two decimals, except that a value below 0.01 keeps two significant digits: two different small
// values must not both read "≈0.00" (T2 label fault). A value that is exactly zero stays as received.
export function shortValue(text) {
  const match = /^([+-]?)(\d*)\.(\d{5,})$/.exec(text);
  if (!match) return text;
  const [, sign, whole, fraction] = match;
  const first = fraction.search(/[1-9]/);
  if (/^0*$/.test(whole) && first < 0) return text;
  const places = /^0*$/.test(whole) && first >= 2 ? first + 2 : 2;
  if (places >= fraction.length) return text;
  const scaled = BigInt((whole || "0") + fraction.slice(0, places)) + (fraction[places] >= "5" ? 1n : 0n);
  const digits = String(scaled).padStart(places + 1, "0");
  return `≈${sign === "-" ? "-" : ""}${digits.slice(0, -places)}.${digits.slice(-places)}`;
}
// A money value reads in 조·억·만 (exact or not at all); the received value stays beside it.
const valueText = (row, item) => {
  const amount = amountText(row.value, item.unit);
  return amount.original ? `${amount.main} (원문 ${amount.original})` : `${row.value} ${item.unit}`;
};
const shortText = (value, item) => amountText(value, item.unit).original ? amountText(value, item.unit).main
  : `${shortValue(value)} ${item.unit}`;
const tooltip = (row, item) => `${rowName(row)}: ${valueText(row, item)} — ${locationLabel(row.locator || item.locator)}`;

export function datasetView(item, { index, sourceLabel, openSource }) {
  const where = `${sourceLabel} · ${locationLabel(item.locator)}`;
  const problem = checkItem(item, item.expectedLocator);
  const heading = el("h3", {}, item.title || item.definition);
  const source = el("button", { type: "button", class: "link dataset-source", onclick: openSource }, `원문 확인: ${where}`);
  if (problem) {
    return el("article", { class: "dataset" }, heading,
      el("p", { class: "notice limitation" }, `${problem} 표와 그래프를 표시하지 않습니다.`), source);
  }
  const large = item.rows.length > LARGE;
  const views = el("div", { class: "views" });
  const draw = (period) => {
    const rows = period ? item.rows.filter((row) => row.period === period) : item.rows;
    views.replaceChildren(table(item, rows, openSource, large));
    if (item.plot !== false) {
      views.append(large && !period ? lineChart(item, openSource) : barChart(item, rows, openSource));
    } else if (item.missing_values?.length) {
      views.append(el("p", { class: "notice limitation" }, "원본에서 값이 비어 있는 위치가 있어 표만 표시합니다."));
    }
  };
  let selector = null;
  if (large && item.plot !== false) {
    const select = el("select", { class: "period" }, el("option", { value: "" }, "전체 (추이)"),
      ...distinct(item.rows.map((row) => row.period)).map((period) => el("option", { value: period }, period)));
    select.addEventListener("change", () => draw(select.value));
    selector = el("label", { class: "period-label" }, "기간을 골라 시나리오 비교", select);
  }
  draw("");
  watchAmounts(views, () => draw(selector?.querySelector("select").value || ""));
  const article = el("article", { class: "dataset", "data-dataset": String(index) }, heading,
    el("p", { class: "note" }, `지표 정의: ${item.definition}`),
    filled(item.scope)
      ? el("p", { class: "note scope" }, `적용 범위: ${item.scope}`)
      : el("p", { class: "notice scope" }, "적용 범위가 원문에서 확인되지 않았습니다. 다른 자료와 비교하지 마세요."),
    el("p", { class: "note" }, (item.period_note
      ? `원문 시점 표기: ${item.period_note}. 행별 실적·전망 구분은 원문에서 확인하세요. `
      : "실적·전망 구분은 원문에서 확인하세요. ")
      + "그래프의 ≈ 값은 소수 둘째 자리(0.01보다 작은 값은 유효숫자 두 자리) 반올림이며, 표는 받은 값 그대로입니다."));
  const conditions = distinct(item.rows.map((row) => row.qualification));
  if (conditions.length === 1 && filled(conditions[0])) {
    article.append(el("p", { class: "note" }, `집계 조건: ${conditions[0]}`));
  }
  if (selector) article.append(selector);
  article.append(views, source);
  return article;
}

export function structuredDatasetView(item, sources, openSource) {
  const refs = new Map(sources.map(source => [source.marker, source]));
  const referencesMatch = item.rows.every(row => {
    const ref = refs.get(row.marker);
    return ref && ref.fact_id === row.fact_id && ref.version === row.version
      && (!row.source_cell_id || ref.source_cell_id === row.source_cell_id)
      && (!row.document_id || ref.document_id === row.document_id)
      && sameLocation(ref.locator, row.locator) && row.unit === item.unit
      && typeof row.value === "string" && NUMBER.test(row.value) && Number.isFinite(Number(row.value));
  });
  if (!referencesMatch) return el("p", { class: "notice" }, "비교 값과 원본 위치가 일치하지 않아 표시할 수 없습니다.");
  const locate = row => openSource(refs.get(row.marker));
  return el("article", { class: "dataset", "data-kind": "structured-comparison",
    "data-documents": distinct(sources.map(source => source.document_id)).join(" ") },
    el("h3", {}, item.title),
    item.scope ? el("p", { class: "note scope" }, `집계 조건: ${item.scope}`) : null,
    amountView(() => el("div", { class: "views" },
      item.view === "chart" ? barChart(item, item.rows, locate) : null,
      table(item, item.rows, locate, false))));
}

function table(item, rows, openSource, large) {
  const withConditions = item.native_source && item.rows.some((row) => filled(row.qualification))
    && distinct(item.rows.map((row) => row.qualification)).length > 1;
  const body = el("tbody", {}, ...rows.map((row) => el("tr", {
    ...(row.fact_id ? { "data-fact": row.fact_id } : {}),
    ...(row.source_cell_id ? { "data-source-cell": row.source_cell_id } : {}),
  },
    el("th", { scope: "row" }, row.period_label || row.period),
    el("td", {}, seriesLabel(row) || "—"),
    el("td", { class: "number" }, ...(amountText(row.value, item.unit).original
      ? [amountText(row.value, item.unit).main, el("small", { class: "value-original" }, row.value)] : [row.value])),
    el("td", {}, item.unit),
    ...(withConditions ? [el("td", {}, row.qualification || "—")] : []),
    el("td", {}, el("button", { type: "button", class: "link row-source", onclick: () => openSource(row) },
      locationLabel(row.locator || item.locator))))));
  const head = el("thead", {}, el("tr", {},
    ...["기간", item.native_source ? "계열" : "시나리오", "값", "단위",
      ...(withConditions ? ["집계 조건"] : []), "원문"]
      .map((name) => el("th", { scope: "col" }, name))));
  return withTableCopy(el("div", { class: large ? "table-wrap tall" : "table-wrap", tabindex: "0" },
    el("table", {}, el("caption", {}, `단위: ${item.unit} · ${rows.length}행`), head, body)));
}

function svg(tag, attributes = {}, ...children) {
  const node = document.createElementNS(SVG, tag);
  for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
  node.append(...children);
  return node;
}

const canvas = (item, height, shape) => svg("svg", {
  class: "chart", viewBox: `0 0 560 ${height}`, role: "group",
  "aria-label": `${item.title || item.definition} ${shape}, 단위 ${item.unit}. 같은 값이 위 표에 있습니다.`,
});

// Round scale marks (1, 2 or 5 times a power of ten) between low and high, at most about five of them.
// They only help the eye compare bar lengths; every value is written out on its bar and in the table.
function scaleMarks(low, high) {
  const rough = (high - low) / 4;
  if (!(rough > 0) || !Number.isFinite(rough)) return [];
  const power = 10 ** Math.floor(Math.log10(rough));
  const step = [1, 2, 5, 10].map((factor) => factor * power).find((size) => size >= rough);
  const marks = [];
  for (let mark = Math.ceil(low / step) * step; mark <= high + step / 1e6; mark += step) {
    marks.push(Number(mark.toPrecision(12)));
  }
  return marks;
}

// One series, one axis: horizontal bars from a zero baseline.
function barChart(item, rows, openSource) {
  const width = 560, band = 58, inset = 8, foot = 18;
  const numbers = rows.map((row) => Number(row.value));
  const low = Math.min(0, ...numbers);
  const high = Math.max(0, ...numbers);
  const span = high - low || 1;
  const x = (value) => inset + ((value - low) / span) * (width - 2 * inset);
  const root = canvas(item, rows.length * band + 4 + foot, "막대그래프");
  // Scale marks go straight into the chart (no group), so the only groups in it are the value points.
  for (const mark of scaleMarks(low, high)) {
    const at = x(mark);
    root.append(svg("line", { class: "grid", "aria-hidden": "true", x1: at, x2: at, y1: 4, y2: rows.length * band }),
      svg("text", { class: "tick", "aria-hidden": "true", x: at, y: rows.length * band + 14,
        "text-anchor": at < 70 ? "start" : at > width - 70 ? "end" : "middle" },
      mark.toLocaleString("ko-KR", { maximumFractionDigits: 6 })));
  }
  rows.forEach((row, index) => {
    const value = numbers[index];
    const top = index * band;
    const zero = x(0), end = x(value);
    const radius = Math.min(4, Math.abs(end - zero));
    const way = value < 0 ? -1 : 1;
    const path = `M${zero},${top + 37}H${end - way * radius}q${way * radius},0 ${way * radius},4`
      + `v8q0,4 ${-way * radius},4H${zero}Z`;
    const caption = (text, attributes) => svg("text", {
      ...attributes, ...(text.length > 58 ? { textLength: width - 2 * inset, lengthAdjust: "spacingAndGlyphs" } : {}),
    }, text);
    const point = svg("g", {
      class: "point", "data-value": row.value, tabindex: 0, role: "button",
      ...(row.fact_id ? { "data-fact": row.fact_id } : {}),
      ...(row.source_cell_id ? { "data-source-cell": row.source_cell_id } : {}),
      "aria-label": `${tooltip(row, item)}, 원문 열기`,
    },
    svg("title", {}, tooltip(row, item)),
    svg("rect", { class: "hit", x: 0, y: top, width, height: band }),
    caption(rowName(row), { x: inset, y: top + 13 }),
    caption(shortText(row.value, item), { x: width - inset, y: top + 30, "text-anchor": "end" }),
    svg("path", { class: "bar", d: path }));
    point.addEventListener("click", () => openSource(row));
    point.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") { event.preventDefault(); openSource(row); }
    });
    root.append(point);
  });
  root.append(svg("line", { class: "axis", x1: x(0), x2: x(0), y1: 4, y2: rows.length * band }));
  return root;
}

// Change over time: one line per scenario on one axis. Keyboard access is through the table.
function lineChart(item, openSource) {
  const series = distinct(item.rows.map(seriesLabel));
  const periods = distinct(item.rows.map((row) => row.period));
  if (series.length > SERIES_LIMIT || !periods.every((period) => NUMBER.test(period))) {
    return el("p", { class: "notice limitation" },
      "이 데이터는 추이 그래프로 그리지 않습니다. 위에서 기간을 골라 비교하세요.");
  }
  const width = 560, height = 280, left = 44, right = 20, top = 10, bottom = 24;
  const years = periods.map(Number);
  const values = item.rows.map((row) => Number(row.value));
  const low = Math.min(0, ...values);
  const high = Math.max(0, ...values);
  const first = Math.min(...years);
  const x = (year) => left + ((year - first) / (Math.max(...years) - first || 1)) * (width - left - right);
  const y = (value) => height - bottom - ((value - low) / (high - low || 1)) * (height - top - bottom);
  const root = canvas(item, height, "선그래프");
  for (let step = 0; step <= 4; step += 1) {
    const value = low + ((high - low) * step) / 4;
    root.append(svg("line", { class: "grid", x1: left, x2: width - right, y1: y(value), y2: y(value) }),
      svg("text", { x: left - 6, y: y(value) + 4, "text-anchor": "end" }, String(Number(value.toFixed(1)))));
  }
  const ordered = [...years].sort((a, b) => a - b);
  for (const year of distinct([ordered[0], ordered[Math.floor(ordered.length / 2)], ordered.at(-1)])) {
    root.append(svg("text", { x: x(year), y: height - 6, "text-anchor": "middle" }, String(year)));
  }
  const ofSeries = (name) => item.rows.filter((row) => seriesLabel(row) === name)
    .sort((a, b) => Number(a.period) - Number(b.period));
  series.forEach((name, slot) => {
    const points = ofSeries(name).map((row) => `${x(Number(row.period))},${y(Number(row.value))}`);
    root.append(svg("polyline", { class: `line series-${slot + 1}`, points: points.join(" ") }));
  });
  // Points follow row order so they correspond one-to-one with the table rows.
  for (const row of item.rows) {
    const point = svg("circle", {
      class: "point dot", "data-value": row.value, r: 5, cx: x(Number(row.period)), cy: y(Number(row.value)),
    }, svg("title", {}, tooltip(row, item)));
    point.addEventListener("click", openSource);
    root.append(point);
  }
  const legend = el("ul", { class: "legend" }, ...series.map((name, slot) => {
    const last = ofSeries(name).at(-1);
    return el("li", {}, el("span", { class: `swatch series-${slot + 1}` }),
      `${name || "값"} · ${last.period}: ${shortText(last.value, item)}`);
  }));
  return el("div", { class: "trend" }, legend, root);
}
