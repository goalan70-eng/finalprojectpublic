import { el, locationLabel } from "./dom.js";

// Only re-open sources already authorized for this answer. A missing side invalidates the panel.
export function comparisonRows(findings, citations) {
  const groups = [];
  for (const item of findings || []) {
    const sides = item.sides.map(side => ({ ...side,
      sources: side.source_refs.map(i => citations[i - 1]) }));
    if (!sides.length || sides.some(s => !s.sources.length || s.sources.some(src => !src?.citation_url))) continue;
    const expanded = !["agree", "single_origin", "common_view"].includes(item.status);
    const independent = item.status === "agree" && item.independent_count > 1 ? item.independent_count : 0;
    groups.push({ ...item, expanded, independent, sides });
  }
  return groups;
}

export function renderCrossCheck(findings, citations, openSource, opens) {
  const rows = comparisonRows(findings, citations);
  if (!rows.length) return null;
  const panel = el("section", { class: "cross-check", "aria-label": "근거 비교" }, el("h3", {}, "근거 비교"));
  for (const group of rows) {
    const list = el("ul", {});
    for (const side of group.sides) {
      const links = side.sources.map(ref => {
        const title = [ref.label, locationLabel(ref.locator)].filter(Boolean).join(" · ");
        return opens(el("button", { type: "button", class: "link", "aria-label": title + " 원문 열기",
          onclick: () => void openSource(ref) }, title), ref);
      });
      const detail = [side.basis, side.published_at,
        side.sources.some(ref => ref.source === "program" || ref.found_by === "cross_check")
          ? "프로그램이 원문에서 추가 확인" : ""].filter(Boolean).join(" · ");
      list.append(el("li", {}, el("div", {}, ...links,
        detail ? el("div", { class: "note" }, detail) : null), el("strong", {}, side.display)));
    }
    const extra = group.independent ? " · 출처 " + group.independent + "곳" : "";
    panel.append(el("details", { ...(group.expanded ? { open: "" } : {}), "data-decision": group.status },
      el("summary", {}, el("strong", {}, group.topic), el("span", {}, group.label + extra)),
      el("p", { class: "note" }, group.reason), list));
  }
  return panel;
}
