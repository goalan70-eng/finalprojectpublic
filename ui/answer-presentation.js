import { $, el } from "./dom.js";

const descriptions = {
  default: "답변과 인용문을 함께 표시합니다.",
  executive: "결론과 출처를 먼저 보여 줍니다. 인용문은 펼쳐서 볼 수 있습니다.",
  detailed: "인용문과 원문 대조 결과, 확인 가능한 검색 근거를 펼쳐 보여 줍니다.",
};

export function selectedPresentation() {
  return $("settings-presentation").value;
}

// A view change never reissues a question. Keep the complete answer, checks,
// source targets and limitations in the authorized turn, including in offline HTML.
export function setupAnswerPresentation() {
  const field = $("settings-presentation");
  const saved = history.state?.akashaPresentation;
  if (Object.hasOwn(descriptions, saved)) field.value = saved;
  const body = $("chat-body");

  function apply(changing = false) {
    const mode = selectedPresentation();
    body.dataset.presentation = mode;
    $("presentation-note").textContent = descriptions[mode];
    const active = changing ? body : $("reading-body");
    for (const button of active.querySelectorAll(".show-quotations")) {
      button.setAttribute("aria-expanded", "false");
      button.textContent = "인용문 펼치기";
    }
    for (const label of body.querySelectorAll(".presentation-label")) {
      label.hidden = mode === "default";
      label.textContent = label.dataset.mode === mode ? label.dataset.title
        : mode === "executive" ? "핵심 요약과 출처" : "답변과 상세 근거";
    }
    const detailed = mode === "detailed";
    const counts = $("answer-summary-counts");
    if (!counts.hidden && !$("evidence-section").hidden) {
      const expanded = detailed || (mode === "default" && !!$("evidence-group").querySelector('[aria-current="true"]'));
      counts.setAttribute("aria-expanded", String(expanded));
      $("evidence-group").hidden = !expanded;
    }
    $("answer-method").open = detailed;
    for (const panel of body.querySelectorAll(".cross-check details")) {
      if (!changing && panel.closest(".thread-turn")) continue;
      // Never collapse a conflict, uncertain value, or difference of basis.
      panel.open = detailed || !["agree", "single_origin", "common_view"].includes(panel.dataset.decision);
    }
  }

  field.addEventListener("change", () => {
    try { history.replaceState({ ...history.state, akashaPresentation: field.value }, ""); } catch {}
    apply(true);
  });
  apply();
  return result => {
    body.querySelector(".presentation-label")?.remove();
    const target = result.reading ? $("reading-body") : $("answer-section");
    if (result.reading?.quotes?.length || (result.answer?.sources?.length && !target.hidden)) {
      const view = result.presentation;
      target.prepend(el("p", { class: "note presentation-label", "data-mode": view?.mode || "",
        "data-title": view?.title || "" }));
    }
    apply();
  };
}
