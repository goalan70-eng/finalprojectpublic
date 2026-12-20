import { gradeEra, setDocumentTopics, topicChoicesList, topicsList } from "./api.js";
import { indexedTopic, reportedTopics, sourceOrder } from "./document-filters.js";
import { $, el, status } from "./dom.js";
import { topicAuditPanel, topicNames } from "./topic-audit.js";
import { MAX_DOCUMENT_TOPICS, tagChoices, topicError, topicLabel } from "./topic-fields.js";
import { setupTopicRecommendations } from "./topic-recommendations.js";

export function setupDocumentTopics({
  catalog, session, renderScope, syncApprovedSources, refreshTopics, opens, openEvidence,
  topicLinks, topicHints, separateChoices,
}) {
  let topicDoc = null;
  const recommendations = setupTopicRecommendations({
    session, syncApprovedSources, openDocumentTopics, closeDocument, renderTopicTools, opens, openEvidence,
  });

  function closeDocument() {
    topicDoc?.request.abort();
    topicDoc = null;
  }

  function isCurrent(doc) {
    const view = recommendations.view;
    return topicDoc === doc && doc.era === gradeEra.value && doc.editor === session.canEdit
      && view?.id === doc.id && view.documentId === doc.documentId
      && catalog.offered.some(source => source.id === doc.id && source.documentId === doc.documentId
        && (session.canEdit || source.own));
  }

  function renderTopicTools() {
    const offered = catalog.offered;
    const editable = offered.filter(source => session.canEdit || source.own);
    const view = recommendations.view;
    if (view && !editable.some(source => source.id === view.id && source.documentId === view.documentId)) {
      recommendations.close();
    }
    if (topicDoc && !isCurrent(topicDoc)) closeDocument();
    const selected = editable.find(source => source.id === topicDoc?.id);
    const open = $("topic-editor-open");
    open.hidden = !session.canEdit;
    open.setAttribute("aria-expanded", String(!$("topic-editor").hidden));
    $("topic-tools").hidden = !session.canEdit && !session.topicMatches;
    $("settings-tab-topics").hidden = $("topic-tools").hidden && $("topic-setup-open").hidden;
    $("topic-alias-tools").hidden = !session.topicMatches && !session.canEdit;
    $("topic-document-edit").setAttribute("aria-expanded", String(Boolean(selected)));
    $("topic-document-edit").hidden = Boolean(selected);
    const applied = $("topic-applied-tags");
    const current = editable.find(source => source.id === recommendations.view?.id);
    applied.hidden = !current || !reportedTopics(current).length || Boolean(selected);
    const appliedTags = applied.hidden ? [] : topicLinks(current, true);
    if (!applied.hidden && indexedTopic(current)) appliedTags.unshift(el("span", { class: "note" }, "자동 태그"));
    applied.replaceChildren(...appliedTags);
    $("topic-suggestions").hidden = !recommendations.view?.recommend || Boolean(selected);
    $("topic-document-editor").replaceChildren(...(selected ? [documentTopicsForm(selected)] : []));
  }

  $("topic-document-edit").addEventListener("click", () => {
    const source = catalog.offered.find(item => item.id === recommendations.view?.id && (session.canEdit || item.own));
    if (source && !topicDoc) void openDocumentTopics(source);
  });

  async function openDocumentTopics(source) {
    status($("document-tag-status"), "");
    const current = ((source.autoTags || {}).topic || []).map(tag => tag.value);
    // start: the checked set the form opened with; 저장 stays off until the choice differs from it.
    closeDocument();
    const doc = {
      id: source.id, documentId: source.documentId, era: gradeEra.value, editor: session.canEdit,
      request: new AbortController(), choices: [], chosen: new Set(current), start: new Set(current),
      busy: true, loading: true, error: false, message: "주제 목록을 불러오는 중입니다.", names: "", separate: new Map(),
    };
    topicDoc = doc;
    renderScope();
    if (!isCurrent(doc)) return;
    try {
      // Keep editor-only descriptions out of uploader choices, even when the two requests overlap.
      const choices = await (doc.editor ? topicsList : topicChoicesList)(doc.request.signal);
      if (!isCurrent(doc)) return;
      doc.choices = choices.filter(topic => !topic.hidden);
    } catch (error) {
      if (!isCurrent(doc)) return;
      Object.assign(doc, { busy: false, loading: false, message: topicError(error), error: true });
      renderScope();
      return;
    }
    const choosable = new Set(doc.choices.map(topic => topic.id));
    doc.chosen = new Set([...doc.chosen].filter(id => choosable.has(id)).slice(0, MAX_DOCUMENT_TOPICS));
    Object.assign(doc, { start: new Set(doc.chosen), busy: false, loading: false, message: "" });
    renderScope();
  }

  // The checkbox list of one document: at most three topics; with three chosen the others cannot be checked.
  // 저장 is on only when the checked set differs from the one the form opened with, so opening the form and pressing
  // 저장 cannot pin the automatic topics as an editor's choice.
  function documentTopicsForm(source) {
    const doc = topicDoc;
    // While GET topics is on its way no choice is offered, so a click cannot land on a list about to be replaced.
    const choosable = doc.choices.slice()
      .sort((a, b) => Number(doc.chosen.has(b.id)) - Number(doc.chosen.has(a.id)) || sourceOrder(a.name, b.name));
    const boxes = [];
    const action = (label, run, secondary = true) => {
      const button = el("button", { type: "button", class: secondary ? "secondary" : "", onclick: run }, label);
      button.disabled = doc.busy;
      return button;
    };
    const save = action("저장", () => void saveDocumentTopics(doc, [...doc.chosen], topicNames(doc.names)), false);
    // A new topic written here counts toward the three (2026-12-09: "본인이 적어 낼 수도").
    const names = el("input", { type: "text", maxlength: "394", autocomplete: "off", value: doc.names,
      placeholder: "예: 전기차, 배터리", "aria-label": "새 태그 이름 (쉼표로 나눔)" });
    const settle = () => {
      const room = MAX_DOCUMENT_TOPICS - topicNames(doc.names).length;
      const full = doc.chosen.size >= room;
      for (const box of boxes) box.disabled = doc.busy || (!box.checked && full);
      const unchanged = doc.chosen.size === doc.start.size && [...doc.chosen].every(id => doc.start.has(id))
        && !topicNames(doc.names).length;
      // Only the server can count distinct IDs after resolving aliases.
      save.disabled = doc.busy || unchanged || topicNames(doc.names).length > 6;
    };
    names.disabled = doc.busy || doc.loading;
    names.addEventListener("input", () => { doc.names = names.value; settle(); });
    const hints = topicHints(names, (match, typed) => {
      if (doc.busy || !isCurrent(doc) || !choosable.some(topic => topic.id === match.tag_id)) return;
      if (!doc.chosen.has(match.tag_id) && doc.chosen.size >= MAX_DOCUMENT_TOPICS) {
        status(note, "다른 주제를 하나 해제한 뒤 선택하세요.", true);
        return;
      }
      doc.chosen.add(match.tag_id);
      doc.names = topicNames(names.value).filter(name => name !== typed).join(", ");
      renderScope();
    }, () => true, doc.separate);
    const options = choosable.map(topic => {
      const box = el("input", { type: "checkbox", value: topic.id });
      box.checked = doc.chosen.has(topic.id);
      box.addEventListener("change", () => {
        if (box.checked && doc.chosen.size >= MAX_DOCUMENT_TOPICS) box.checked = false;
        else if (box.checked) doc.chosen.add(topic.id);
        else doc.chosen.delete(topic.id);
        settle();
      });
      boxes.push(box);
      return el("label", {}, box, " ", ...topicLabel(topic));
    });
    settle();
    const note = el("p", { class: doc.error ? "status error" : "status", role: "status" }, doc.message);
    const automatic = indexedTopic(source);
    const review = session.review;
    const allowed = review?.connection && session.canReview(source);
    return el("fieldset", { class: "doc-topics" },
      el("legend", {}, `태그 선택 · 최대 ${MAX_DOCUMENT_TOPICS}개`),
      automatic ? el("p", { class: "note" }, `자동 태그 · ${automatic.name}`) : null,
      options.length ? tagChoices(options, choosable) : null,
      el("label", { class: "doc-topic-names" }, "새 태그 또는 별칭", names,
        el("small", {}, "쉼표로 구분 · 새 이름 15자, 별칭 64자 이내")),
      hints,
      allowed && !doc.loading && !doc.busy ? topicAuditPanel(doc, names,
        () => isCurrent(doc) && session.review?.connection === review.connection, review) : null,
      review?.enabled ? el("p", { class: "note" }, allowed
        ? review.model + "에 도입부 최대 720자와 태그 후보를 보냅니다. 승인될 때만 교체되며 비용이 들 수 있습니다."
        : "이 문서에는 AI 자동 검토를 사용할 수 없습니다. 태그를 직접 선택하세요.") : null,
      el("div", { class: "doc-topics-actions" },
        save,
        review?.enabled ? (allowed ? action("AI 검토에 동의하고 자동 분류",
          () => void saveDocumentTopics(doc, null, [], review.connection)) : null)
          : action("자동으로 되돌리기", () => void saveDocumentTopics(doc, null)),
        action("취소", () => { closeDocument(); renderScope(); $("topic-document-edit").focus(); })),
      note);
  }

  // topics: the chosen ids ([] = no topic), or null to go back to the automatic topics. names: new topics written.
  async function saveDocumentTopics(doc, topics, names = [], connection = null) {
    if (doc.busy || !isCurrent(doc)) return;
    Object.assign(doc, { busy: true, message: "저장하는 중입니다.", error: false });
    renderScope();
    try {
      await setDocumentTopics(doc.id, topics, undefined, topics === null ? [] : names, separateChoices(names, doc.separate), connection);
    } catch (error) {
      Object.assign(doc, { busy: false, message: topicError(error), error: true });
      if (isCurrent(doc)) renderScope();
      return;
    }
    if (isCurrent(doc)) {
      closeDocument();
      status($("document-tag-status"), connection ? "AI 검토를 요청했습니다." : topics === null ? "자동 분류로 되돌렸습니다." : "태그를 저장했습니다.");
    }
    if (doc.era !== gradeEra.value) return;
    const view = recommendations.view;
    await refreshTopics();
    if (view?.id === doc.id && view === recommendations.view && !topicDoc) {
      renderTopicTools();
      if (view.recommend) {
        clearTimeout(view.timer);
        void recommendations.render(view);
      }
    }
  }

  function reset() {
    closeDocument();
    recommendations.close();
  }

  return {
    get view() { return recommendations.view; },
    get editing() { return Boolean(topicDoc); },
    reset, renderTopicTools,
    open: recommendations.open, close: recommendations.close, render: recommendations.render,
  };
}
