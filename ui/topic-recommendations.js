import { confirmTopicRecommendation, gradeEra, reviewPendingTopics, topicRecommendations } from "./api.js";
import { reportedTopics } from "./document-filters.js";
import { $, el, locationLabel, status } from "./dom.js";

export function setupTopicRecommendations({
  session, syncApprovedSources, openDocumentTopics, closeDocument, renderTopicTools, opens, openEvidence,
}) {
  let topicRecommendationView = null;
  const isCurrent = view => topicRecommendationView === view && view.era === gradeEra.value;

  function closeTopicRecommendations(restoreFocus = false) {
    const view = topicRecommendationView;
    if (!view) return;
    topicRecommendationView = null;
    closeDocument();
    $("topic-document-editor").replaceChildren();
    $("topic-applied-tags").replaceChildren();
    status($("document-tag-status"), "");
    view.request.abort();
    clearTimeout(view.timer);
    $("topic-recommendation-panel").hidden = true;
    $("topic-recommendation-heading").textContent = "";
    status($("topic-recommendation-status"), "");
    $("review-pending-topics").hidden = true;
    $("review-pending-topics").onclick = null;
    $("topic-recommendation-list").replaceChildren();
    if (restoreFocus) {
      const opener = [...document.querySelectorAll("[data-focus-key]")].find(node =>
        node.dataset.focusKey === `recommendation:${view.id}`);
      (opener || view.opener).focus();
    }
  }

  $("topic-recommendation-close").addEventListener("click", () => closeTopicRecommendations(true));

  function openTopicRecommendations(source, opener) {
    closeTopicRecommendations();
    const recommend = session.recommendations && source.own && ["pdf", "pptx", "docx"].includes(source.format);
    const view = { id: source.id, era: gradeEra.value, documentId: source.documentId, opener, recommend, request: new AbortController() };
    topicRecommendationView = view;
    const heading = $("topic-recommendation-heading");
    heading.textContent = `태그 관리 · ${source.label}`;
    $("topic-recommendation-panel").hidden = false;
    renderTopicTools();
    if (!isCurrent(view)) return;
    heading.focus();
    // Existing tags are ready to edit on click. Touch users can also select a tag in the panel.
    const tagged = reportedTopics(source).length > 0;
    if (tagged ? matchMedia("(hover: hover) and (pointer: fine)").matches : !recommend) {
      void openDocumentTopics(source);
    }
    if (!recommend) return;
    status($("topic-recommendation-status"), "추천을 확인하는 중입니다.");
    void renderTopicRecommendations(view);
  }

  async function renderTopicRecommendations(view, saved = false) {
    if (!isCurrent(view)) return;
    clearTimeout(view.timer);
    const turn = view.turn = (view.turn || 0) + 1;
    const message = $("topic-recommendation-status");
    const list = $("topic-recommendation-list");
    try {
      const result = await topicRecommendations(view.id, view.request.signal);
      if (!isCurrent(view) || turn !== view.turn) return;
      const partial = result.status === "partial";
      const pending = result.status === "pending";
      const unavailable = result.status === "unavailable";
      const suggestions = result.suggestions || [];
      const deciding = result.primary_status === "pending";
      const text = partial ? "일부 페이지 기반 추천" : pending ? "추천을 준비하고 있습니다."
        : unavailable ? "추천을 불러오지 못했습니다. 창을 다시 열어 시도하세요."
        : deciding ? "대표 태그를 고르고 있습니다."
        : result.primary_status === "unavailable" ? "자동 태그를 붙이지 못했습니다. 직접 태그를 선택할 수 있습니다."
        : result.primary_status === "suggestions_only" && suggestions.length
          ? "대표 주제를 하나로 정하기 어려워 추천만 표시합니다. 원하는 태그를 선택하세요."
        : result.primary_status === "applied" && !suggestions.length ? "대표 태그를 붙였습니다. 추가 추천은 없습니다."
        : suggestions.length ? (result.can_confirm ? "" : "주제는 문서마다 최대 3개까지 붙일 수 있습니다.")
        : "추천할 주제가 없습니다.";
      const notice = result.manual_preserved && result.primary_status === "suggestions_only"
        ? "대표 태그를 정하지 못했습니다. 직접 지정한 태그는 유지됩니다."
        : text;
      const review = {
        waiting: "추천 검토 대기 중입니다. 지금 요청하면 API 비용이 들 수 있습니다.",
        pending: "AI가 태그를 검토하고 있습니다. 직접 선택해도 됩니다.",
        approved: "AI 검토를 마친 대표 태그를 붙였습니다.",
        rejected: "AI가 추천 태그를 승인하지 않았습니다. 직접 선택하세요.",
        unsure: "대표 태그를 정하기 어렵습니다. 직접 선택하세요.",
        blocked: "전송 동의 또는 권한이 없어 자동 태그를 보류했습니다.",
        limited: "검토 한도에 도달했습니다. 태그를 직접 선택하세요.",
        fallback: "AI 검토를 마치지 못했습니다. 직접 선택하세요.",
        ranked: "AI 검토를 거친 추천 순서입니다. 태그를 직접 선택하세요.",
      }[result.topic_review];
      status(message, [saved && "주제를 저장했습니다.", review || notice,
        review && result.manual_preserved && "직접 지정한 태그는 유지됩니다."].filter(Boolean).join(" "), unavailable);
      const flush = $("review-pending-topics");
      flush.hidden = result.topic_review !== "waiting";
      flush.disabled = false;
      flush.onclick = async () => {
        flush.disabled = true;
        try {
          await reviewPendingTopics(view.id, result.revision, view.request.signal);
        } catch (error) {
          if (!isCurrent(view)) return;
          if (error.code !== "topic_recommendation_changed") {
            status(message, "검토를 시작하지 못했습니다. 로컬 추천을 이용할 수 있습니다.", true);
            flush.disabled = false;
            return;
          }
        }
        if (isCurrent(view)) await renderTopicRecommendations(view);
      };
      list.replaceChildren(...suggestions.map(item => {
        const confirm = async (existingId, remember) => {
          clearTimeout(view.timer);
          list.querySelectorAll("button.topic-confirm").forEach(button => { button.disabled = true; });
          try {
            await confirmTopicRecommendation(view.id, item.tag_id, result.revision, view.request.signal, existingId, remember);
            if (!isCurrent(view)) return;
            void syncApprovedSources();
            await renderTopicRecommendations(view, true);
          } catch (error) {
            if (!isCurrent(view)) return;
            if (error.code === "topic_recommendation_changed") {
              await renderTopicRecommendations(view);
              if (!isCurrent(view)) return;
              status(message, "주제 또는 근거가 갱신되었습니다. 추천을 다시 확인하세요.", true);
            } else {
              status(message, "주제를 저장하지 못했습니다. 다시 시도하세요.", true);
              list.querySelectorAll("button.topic-confirm").forEach(button => { button.disabled = false; });
            }
          }
        };
        const choose = (label, id, remember = false) => {
          const button = el("button", { type: "button", class: "secondary topic-confirm",
            onclick: () => void confirm(id, remember) }, label);
          button.disabled = !result.can_confirm;
          return button;
        };
        const alternatives = item.alternatives || [];
        const actions = alternatives.map(option => choose(`기존 ‘${option.name}’ 사용`, option.tag_id));
        if (!item.choose_existing && alternatives.length) {
          actions.push(choose(`‘${alternatives[0].name}’의 별칭으로 등록하고 사용`, alternatives[0].tag_id, true));
        }
        if (!item.choose_existing) actions.push(choose(item.discovered
          ? (alternatives.length ? "별도 주제로 추가" : "새 주제로 추가") : "주제 붙이기"));
        const reasons = [];
        if (item.choose_existing) reasons.push("같은 뜻으로 등록된 주제 중 하나를 선택하세요.");
        else if (alternatives.length) reasons.push("비슷한 주제가 있습니다. 같은 뜻일 때만 기존 주제를 선택하세요.");
        if (item.reused) reasons.push("기존 주제");
        if (item.shared) reasons.push(`다른 자료 ${item.shared}건에도 등장`);
        if (item.mentions) reasons.push(`본문 ${item.mentions}곳`);
        if (item.form && item.form !== item.name) reasons.push(`원문 ‘${item.form}’`);
        return el("li", {}, el("strong", {}, item.name),
          ...(reasons.length ? [el("div", { class: "note" }, reasons.join(" · "))] : []),
          el("blockquote", {}, item.excerpt),
          el("div", { class: "row" },
            opens(el("button", { type: "button", class: "link", onclick: () => openEvidence(item) },
              `근거 보기 · ${locationLabel(item.locator)}`), item), ...actions));
      }));
      if (partial || pending || deciding || result.topic_review === "pending") {
        view.timer = setTimeout(() => void renderTopicRecommendations(view, saved), 1200);
      }
    } catch {
      if (isCurrent(view) && turn === view.turn) {
        list.replaceChildren();
        status(message, "추천을 불러오지 못했습니다. 창을 다시 열어 시도하세요.", true);
      }
    }
  }

  return {
    get view() { return topicRecommendationView; },
    open: openTopicRecommendations, close: closeTopicRecommendations, render: renderTopicRecommendations,
  };
}
