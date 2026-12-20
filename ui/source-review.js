import { el, locationLabel } from "./dom.js";
import { localUrl } from "./api.js";
import { quoteWarning } from "./reading-view.js";
import { pictureNote } from "./answer-view.js";
import { comparisonRows } from "./cross-check.js";

const checkTips = new Map([
  ["unit", "수치와 단위를 원문에서 대조해 주세요."],
  ["period", "원문의 기준 기간을 확인해 주세요."],
  ["period_incomplete", "원문의 기준 기간을 확인해 주세요."],
  ["subject", "원문에서 수치가 어느 대상의 값인지 확인해 주세요."],
  ["basis", "수치를 비교하기 전에 집계 기준을 확인해 주세요."],
  ["revision", "자료의 발행일과 판본을 확인해 주세요."],
  ["unverified_value", "원문에서 수치와 해당 항목을 대조해 주세요."],
  ["comparison_order", "비교 결론을 확인하기 어려워 두 값만 표시했습니다. 표에서 직접 비교해 주세요."],
  ["quote", "인용한 문장과 앞뒤 내용을 원문에서 확인해 주세요."],
]);

// Surface an existing finding. Neither the ranking score nor a partial answer
// alone tells us that a particular source or claim is wrong.
export function sourceReview(reading) {
  if (!["answer", "partial", "hold"].includes(reading.status)) return null;
  const quotes = reading.quotes || [];
  if (reading.review_hint === "aggregate_scope") {
    return { aggregate: true, message: "앞 답변과 다른 쪽의 합계입니다. 집계 대상과 단위가 같은지 확인하세요.",
      sources: quotes };
  }
  if (reading.review_hint === "requested_section") {
    return { message: "초록에서 직접 확인할 수 있는 인용이 없습니다. 해당 쪽을 확인해 주세요.",
      visual: true, sources: (reading.review_candidates || []).slice(0, 1) };
  }
  if (reading.review_hint === "requested_page") {
    return { message: "답변의 출처가 요청한 쪽과 다릅니다. 해당 쪽을 직접 확인해 주세요.",
      visual: true, sources: reading.review_candidates || [] };
  }
  const groups = comparisonRows(reading.cross_check, quotes);
  const comparison = groups.find(g => g.status === "conflict") || groups.find(g => g.status === "uncertain");
  if (comparison) {
    return { decision: comparison.status, hold: reading.status === "hold", message: comparison.status === "conflict"
      ? "각 원문에서 수치와 집계 기준을 비교해 주세요."
      : "두 값의 비교 기준이 같은지 원문에서 확인해 주세요." };
  }

  const interpretations = (reading.visual_read?.interpretations || []).filter(item => item.needs_review);
  if (interpretations.length) {
    return { message: "정확한 값은 읽기 어렵습니다. 그래프에서 범례와 두 지점의 위치를 확인해 주세요.",
      visual: true, sources: interpretations.flatMap(item => item.citations || []) };
  }
  const observations = (reading.visual_read?.observations || []).filter(item =>
    ["conflict", "ai_unverified", "unreadable", "invalid_source"].includes(item.verification_status));
  if (observations.length) {
    return { message: "판독이 불확실한 항목은 원본 이미지의 범례와 표시값을 확인해 주세요.",
      visual: true, sources: observations.filter(item => item.verification_status !== "invalid_source") };
  }
  const unchecked = quotes.filter(q => q.text && quoteWarning(q));
  if (unchecked.length) {
    return { message: "원문과 대조되지 않은 인용이 있습니다. 해당 문장을 직접 확인해 주세요.",
      sources: unchecked.filter(q => q.match !== "not_read") };
  }
  const scope = (reading.checks || []).find(flag => ["table_scope", "column_review", "value_review"].includes(flag.kind));
  if (scope) {
    return { message: scope.note, sources: quotes.filter(item => !scope.ref || item.ref === scope.ref) };
  }
  const flags = (reading.checks || []).filter(flag => checkTips.has(flag.kind));
  if (flags.length) {
    const kind = flags[0].kind;
    const refs = new Set(flags.filter(flag => flag.kind === kind && flag.ref).map(flag => flag.ref));
    const available = [...quotes, ...(reading.looked_sources || [])];
    return { message: checkTips.get(kind), sources: refs.size ? available.filter(q => refs.has(q.ref)) : available };
  }
  const picture = pictureNote(reading);
  if (reading.review_hint === "choose_issue") {
    return { message: "같은 달에 발행된 보고서가 여러 개입니다. 질문에 사용할 판본을 선택해 주세요.",
      sources: [...quotes, ...(reading.looked_sources || [])] };
  }
  const sourceHint = reading.review_hint === "edition"
    ? "다른 발행본도 참조했습니다. 요청한 판본의 원문을 확인해 주세요."
    : reading.review_hint === "image_page" ? "인용한 쪽과 이미지로 본 쪽이 다릅니다. 도표가 있는 쪽을 확인해 주세요." : "";
  if (sourceHint) {
    return { message: [sourceHint, picture].filter(Boolean).join(" "), picture: !!picture,
      sources: [...quotes, ...(reading.looked_sources || [])] };
  }
  if (picture && reading.unmatched_numbers?.length) {
    return { message: picture, picture: true, sources: reading.looked_sources || [] };
  }
  if (reading.status === "hold" && !reading.clarification && !reading.visual_read && !reading.review_candidates?.length) {
    return { search: true, message: "필요한 보고서를 직접 찾아 질문 범위를 좁혀 보세요." };
  }
  return null;
}

// Opening a candidate never sends it to a model. Capture summaries have their own consent flow.
export function reviewChoices(reading, { openEvidence, opens, titleOf, captureSummaryButton, compact = false }, choose, searchPage) {
  const pages = (reading.review_candidates || []).filter(page => page.citation_url && page.locator);
  if (!pages.length) return null;
  const multiple = new Set(pages.map(page => page.document_id)).size > 1;
  const browsing = reading.status === "candidates";
  const rejected = reading.status === "hold" ? pages.filter(page => page.unverified) : [];
  const title = rejected.length ? "인용을 확인하지 못한 위치" : browsing ? "관련 자료" : "직접 확인할 후보";
  function displayPages(page) {
    const locations = (page.display_pages || []).filter(item => item.citation_url);
    if (!locations.length) return null;
    const links = locations.map(({ number, citation_url }) => {
      const locator = { kind: page.locator.kind, number, display_only: true };
      const item = { document_id: page.document_id, version: page.version, evidence_id: page.evidence_id,
        label: page.label, citation_url, locator };
      const label = locationLabel(locator);
      return opens(el("button", { type: "button", class: "link", "aria-controls": "viewer-panel",
        "data-number": number, "aria-label": (page.label || titleOf(page)) + " " + label + " 열기",
        onclick: () => void openEvidence(item) }, label), item);
    });
    return el("details", { class: "review-more review-display-pages" },
      el("summary", {}, `텍스트가 없는 위치 ${locations.length}곳 직접 보기`),
      el("div", { class: "review-actions" }, ...links));
  }
  function card(page, crop, index) {
    const label = page.label || titleOf(page);
    const item = crop ? { ...page, capture_token: undefined, citation_url: crop.citation_url,
      locator: { ...page.locator, capture: crop.location } } : page;
    const area = crop ? (page.captures.length > 1 ? `영역 ${page.captures.indexOf(crop) + 1}` : "캡처")
      : (browsing || page.table_review) && page.locator.kind === "page" ? "전체 쪽" : "";
    const where = [page.section, locationLabel(page.locator), area, page.unverified && "인용 미확인"]
      .filter(Boolean).join(" · ");
    const caption = compact && !page.unverified ? area : where;
    const thumbnail = crop?.thumbnail_url || page.thumbnail_url;
    const preview = thumbnail ? el("img", {
      alt: "", loading: "lazy", decoding: "async", src: localUrl(thumbnail),
    }) : null;
    preview?.addEventListener("error", () => {
      preview.replaceWith(el("span", {}, "미리보기를 열 수 없습니다."));
    }, { once: true });
    const open = opens(el("button", { type: "button", class: compact ? "review-open open-source" : "review-open",
      "aria-controls": "viewer-panel",
      "aria-label": label + " " + where + " 해당 위치로 이동", title: label,
      onclick: () => void openEvidence(item) },
      preview, caption ? el("strong", {}, caption) : null,
      compact ? null : el("span", {}, label),
      page.excerpt ? el("span", {}, page.excerpt) : null,
      page.excerpt_notice ? el("small", {}, page.excerpt_notice) : null,
      el("span", { class: "review-jump", "data-icon": "chevron-right" }, "해당 위치로 이동")), item);
    const whole = crop && index === 0 && !page.table_review && !page.unverified;
    const find = page.unverified && !crop ? searchPage?.(page) : null;
    const wholeLabel = ({ slide: "슬라이드 전체 보기", section: "절 전체 보기" })[page.locator.kind] || "페이지 전체 보기";
    const narrow = multiple && choose && page.source_id;
    return el("li", { "data-document": page.document_id, "data-capture": crop ? "region" : "page" },
      index === 0 ? displayPages(page) : null, open,
      preview ? captureSummaryButton?.(item, label + " " + where) : null,
      whole || narrow || find ? el("div", { class: "review-actions" },
        find ? el("button", { type: "button", class: "link review-find-source",
          "aria-label": label + " 문서에서 직접 찾기", onclick: find }, "이 문서에서 찾기") : null,
        whole ? opens(el("button", { type: "button", class: "link review-whole", "aria-controls": "viewer-panel",
          "aria-label": [label, locationLabel(page.locator), wholeLabel].join(" "),
          onclick: () => void openEvidence(page) }, wholeLabel), page) : null,
        narrow ? el("button", { type: "button", class: "link",
          "aria-label": label + " 문서로 질문", onclick: () => choose([page.source_id]) }, "이 문서로 질문") : null) : null);
  }
  // Show each document or page before filling the remaining space with other regions of the same page.
  const ordered = rejected.length ? [...rejected, ...pages.filter(page => !page.unverified)] : pages;
  const groups = ordered.map(page => {
    const regions = page.captures || [];
    const options = page.unverified || page.table_review || !regions.length ? [null, ...regions] : regions;
    return options.map((crop, i) => card(page, crop, i));
  });
  const first = groups.map(group => group[0]);
  const later = groups.flatMap(group => group.slice(1));
  const cards = [...first, ...later];
  const visible = rejected.length || (multiple && !browsing ? Math.min(first.length, 3) : 3);
  const extraLabel = rejected.length ? "다른 후보" : "다른 캡처";
  const list = (items, name) => el("ul", { class: "review-pages", "aria-label": name }, ...items);
  const compare = reading.review_hint === "compare_layout";
  const options = el("div", { class: "review-options" },
    browsing || compare ? null : el("p", { class: "reading-counts" }, title),
    !compact && pages.some(page => page.table_review)
      ? el("p", { class: "note" }, "전체 쪽을 열면 표에서 확인할 열을 직접 표시할 수 있습니다.") : null,
    list(cards.slice(0, visible), title),
    cards.length > visible ? el("details", { class: "review-more" },
      el("summary", {}, `${extraLabel} ${cards.length - visible}개`), list(cards.slice(visible), extraLabel)) : null);
  return compare ? el("details", { class: "review-more compare-layout" },
    el("summary", {}, "표·그래프에서 항목과 수치 확인"), options) : options;
}

// A changed page is not proof the populations differ. Let the reader choose which
// cited locations to ask about. Never assign a country, business unit or metric.
export function aggregateLocations(previous, current) {
  const active = current.filter(q => q.document_id && q.version && q.locator?.number && !quoteWarning(q));
  const prior = previous.filter(q => active.some(now => q.document_id === now.document_id
    && q.version === now.version) && q.locator?.number && !quoteWarning(q));
  const places = rows => [...new Set(rows.map(({ locator: { kind, number } }) => locationLabel({ kind, number })))].join(", ");
  return [places(prior), places(active)];
}

export function reviewPrompt(review, comparison, { openReadingQuote, openEvidence, opens, titleOf, chooseReports }) {
  if (!review) return null;
  const group = review.decision && comparison?.querySelector('details[data-decision="' + review.decision + '"]');
  const button = (text, onclick) => el("button", { class: "link", type: "button", onclick }, text);
  const sources = new Map();
  for (const item of review.sources || []) {
    if (item.citation_url && !sources.has(item.citation_url)) sources.set(item.citation_url, item);
  }
  const links = [...sources.values()].map(item => {
    const title = [item.label || titleOf(item), item.locator && locationLabel(item.locator)].filter(Boolean).join(" · ");
    const open = review.visual ? openEvidence : openReadingQuote;
    return opens(el("button", { type: "button", class: "link", "aria-controls": "viewer-panel",
      "aria-label": (title ? title + " " : "") + "원문 확인", onclick: () => void open(item) },
      sources.size === 1 ? "원문 확인" : title || item.citation_label || "원문 확인"), item);
  });
  const action = group ? button("근거 비교", () => {
    group.open = true;
    group.querySelector("summary").focus({ preventScroll: true });
    group.scrollIntoView({ block: "nearest" });
  }) : links.length > 1 ? el("details", {}, el("summary", {}, "확인할 원문 " + links.length + "곳"), ...links)
    : links[0] || button("문서 직접 찾기", () => document.dispatchEvent(new Event("akasha:focus-library-search")));
  const style = review.picture ? " picture-note unmatched" : "";
  return el("div", { class: "source-review note" + style },
    review.search ? null : el("strong", {}, review.aggregate ? "집계 기준 확인" : review.hold ? "수치 확정 보류" : "원문 확인 필요"),
    el("span", {}, review.message), action,
    chooseReports ? button("질문할 문서 선택", chooseReports) : null);
}
