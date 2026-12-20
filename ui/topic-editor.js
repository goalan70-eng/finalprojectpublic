import { addTopic, changeTopicAlias, errorMessage, gradeEra, topicChoicesList, topicsList, updateTopic } from "./api.js";
import { sourceOrder } from "./document-filters.js";
import { $, el, status } from "./dom.js";
import { tagSearchKey, topicError, topicLabel } from "./topic-fields.js";
import { topicTone } from "./topic-setup.js";

// ---- Topic editing (design 2026-12-09 §9) -------------------------------------------------------------------------
// For a topic editor only. Topic names come from the server and are inserted as text; a description is shown only in
// the 주제 편집 panel (editor-written ones, as GET topics returns them), never on chips or the list.
export function setupTopicEditor({ sources, session, renderScope, syncApprovedSources }) {
  let topicBusy = false;
  let editorRead;

  // After a write the chips and the list are drawn again from approved-documents, and the open panel from GET topics.
  const settingsQuery = $("settings-topic-query");
  const settingsTopics = $("settings-topic-list");
  let settingsRequest;

  function filterSettingsTopics() {
    const query = tagSearchKey(settingsQuery.value);
    let count = 0;
    for (const row of settingsTopics.children) {
      row.hidden = !tagSearchKey(row.textContent).includes(query);
      if (!row.hidden) count++;
    }
    status($("settings-topic-total"), count ? (query ? "검색 결과 " : "전체 ") + count + "개"
      : query ? "일치하는 태그가 없습니다." : "등록한 태그가 없습니다.");
    settingsTopics.scrollTop = 0;
  }

  async function loadSettingsTopics() {
    if (!$("settings-panel").open || $("settings-view-topics").hidden) return;
    settingsRequest?.abort();
    const era = gradeEra.value;
    const request = settingsRequest = new AbortController();
    settingsTopics.replaceChildren();
    settingsQuery.disabled = true;
    status($("settings-topic-total"), "불러오는 중…");
    try {
      const choices = await topicChoicesList(request.signal);
      if (request.signal.aborted || era !== gradeEra.value) return;
      choices.sort((a, b) => sourceOrder(a.name, b.name));
      settingsTopics.replaceChildren(...choices.map(({ name }) => el("li", { class: "topic-bookmark", "data-tone": topicTone(name) }, name)));
      settingsQuery.disabled = false;
      filterSettingsTopics();
    } catch (error) {
      if (!request.signal.aborted && era === gradeEra.value) status($("settings-topic-total"), errorMessage(error), true);
    }
  }
  settingsQuery.addEventListener("input", filterSettingsTopics);
  document.addEventListener("akasha:settings-topics", () => {
    settingsQuery.value = "";
    void loadSettingsTopics();
    if (!$("topic-editor").hidden) void loadTopicEditor();
  });
  $("settings-panel").addEventListener("close", () => {
    settingsRequest?.abort();
    clearEditor();
    settingsTopics.replaceChildren();
    settingsQuery.value = "";
  });

  async function refreshTopics() {
    void loadSettingsTopics();
    if (!$("topic-editor").hidden) await loadTopicEditor(true);
    await syncApprovedSources();
  }

  async function toggleTopicEditor() {
    const panel = $("topic-editor");
    panel.hidden = !panel.hidden;
    if (panel.hidden) clearEditor();
    renderScope();
    if (!panel.hidden) {
      status($("topic-editor-status"), "");
      await loadTopicEditor();
    }
  }

  $("topic-editor-open").addEventListener("click", toggleTopicEditor);
  let aliasOptions = [], aliasRequest = 0;
  const aliasPanel = $("topic-alias-tools");
  const aliasTarget = $("topic-alias-target");
  const aliasName = $("topic-alias-name");
  function showAliases() {
    const current = aliasOptions.find(t => t.id === aliasTarget.value);
    $("topic-alias-list").replaceChildren(...(current?.aliases || []).map(name =>
      el("div", { class: "row" }, el("span", {}, name),
        el("button", { type: "button", class: "link", onclick: () => void editAlias(name, true) }, "별칭 해제"))));
    $("topic-alias-add").disabled = aliasName.disabled = !current;
  }
  async function loadAliases(message = "") {
    const era = gradeEra.value;
    const request = ++aliasRequest;
    const previous = aliasTarget.value;
    aliasTarget.disabled = true;
    $("topic-alias-add").disabled = true;
    try {
      const choices = await topicChoicesList();
      if (request !== aliasRequest || era !== gradeEra.value) return;
      const used = new Set([...sources.values()].flatMap(doc => (doc.autoTags?.topic || []).map(t => t.value)));
      aliasOptions = choices.filter(t => Array.isArray(t.aliases)).sort((a,b) => sourceOrder(a.name, b.name));
      aliasTarget.replaceChildren(...aliasOptions.map(t => el("option", { value: t.id },
        t.name + (used.has(t.id) ? "" : " (미사용)"))));
      if (aliasOptions.some(t => t.id === previous)) aliasTarget.value = previous;
      aliasTarget.disabled = !aliasOptions.length;
      showAliases();
      status($("topic-alias-status"), aliasOptions.length ? message : "직접 만들거나 확정한 주제에 별칭을 등록할 수 있습니다.");
    } catch (error) {
      if (request === aliasRequest && era === gradeEra.value) status($("topic-alias-status"), topicError(error), true);
    }
  }
  async function editAlias(name, remove = false) {
    if (!name || !aliasTarget.value || aliasTarget.disabled) return;
    const era = gradeEra.value;
    const request = ++aliasRequest;
    aliasTarget.disabled = true;
    $("topic-alias-add").disabled = true;
    try {
      await changeTopicAlias(aliasTarget.value, name, remove);
      if (request !== aliasRequest || era !== gradeEra.value) return;
      aliasName.value = "";
      await loadAliases(remove ? "별칭을 해제했습니다." : "이 표현은 앞으로 같은 주제로 처리합니다.");
    } catch (error) {
      if (request !== aliasRequest || era !== gradeEra.value) return;
      aliasTarget.disabled = false;
      showAliases();
      status($("topic-alias-status"), topicError(error), true);
    }
  }
  aliasPanel.addEventListener("toggle", () => { if (aliasPanel.open) void loadAliases(); });
  aliasTarget.addEventListener("change", () => { aliasName.value = ""; showAliases(); status($("topic-alias-status"), ""); });
  $("topic-alias-add").addEventListener("click", () => void editAlias(aliasName.value.trim()));

  function cancelEditorRead() {
    editorRead?.abort();
    editorRead = null;
  }

  function clearEditor() {
    cancelEditorRead();
    $("topic-rows").replaceChildren();
    $("topic-hidden-rows").replaceChildren();
    $("topic-hidden").hidden = true;
    status($("topic-editor-status"), "");
  }

  function reset() {
    clearEditor();
    settingsRequest?.abort();
    settingsTopics.replaceChildren();
    settingsQuery.value = "";
    status($("settings-topic-total"), "");
    aliasRequest++;
    aliasOptions = [];
    aliasTarget.replaceChildren();
    aliasName.value = "";
    showAliases();
    status($("topic-alias-status"), "");
  }

  async function loadTopicEditor(keepMessage = false) {
    cancelEditorRead();
    const panel = $("topic-editor");
    if (panel.hidden || !session.canEdit) return;
    const request = editorRead = new AbortController();
    const era = gradeEra.value;
    const current = () => request === editorRead && !panel.hidden && session.canEdit && era === gradeEra.value;
    if (!keepMessage) status($("topic-editor-status"), "주제 목록을 불러오는 중입니다.");
    try {
      const choices = await topicsList(request.signal);
      if (!current()) return;
      if (!keepMessage) status($("topic-editor-status"), "");
      renderTopicEditor(choices);
    } catch (error) {
      if (current()) status($("topic-editor-status"), topicError(error), true);
    } finally {
      if (editorRead === request) editorRead = null;
    }
  }

  function renderTopicEditor(topicChoices) {
    const row = (topic) => {
      const input = el("input", { type: "text", maxlength: "15", autocomplete: "off", "aria-label": `${topic.name} 새 이름` });
      input.value = topic.name;
      const rename = () => {
        const name = input.value.trim();
        if (!name || name === topic.name) {
          status($("topic-editor-status"), "바꿀 새 이름을 입력하세요.", true);
          return;
        }
        void topicWrite(() => updateTopic(topic.id, { name }), "주제 이름을 고쳤습니다.");
      };
      input.addEventListener("keydown", (event) => {
        if (event.key === "Enter") { event.preventDefault(); rename(); }
      });
      return el("li", {}, ...topicLabel(topic),
        topic.description ? el("span", { class: "topic-description" }, topic.description) : null,
        el("span", { class: "topic-actions" }, input,
          el("button", { type: "button", class: "secondary", onclick: rename }, "이름 고치기"),
          el("button", { type: "button", class: "secondary",
            onclick: () => void topicWrite(() => updateTopic(topic.id, { hidden: true }), "주제를 숨겼습니다.") }, "숨기기")));
    };
    const shown = topicChoices.filter(topic => !topic.hidden);
    const hidden = topicChoices.filter(topic => topic.hidden);
    $("topic-rows").replaceChildren(...(shown.length ? shown.map(row)
      : [el("li", { class: "note" }, "아직 주제가 없습니다. 아래에서 새 주제를 추가하세요.")]));
    $("topic-hidden-rows").replaceChildren(...hidden.map(topic => el("li", {}, ...topicLabel(topic),
      el("button", { type: "button", class: "secondary",
        onclick: () => void topicWrite(() => updateTopic(topic.id, { hidden: false }), "주제를 다시 보이게 했습니다.") },
      "다시 보이기"))));
    $("topic-hidden").hidden = hidden.length === 0;
  }

  function setTopicEditorBusy(busy) {
    for (const node of $("topic-editor").querySelectorAll("button, input")) {
      if (node.id !== "topic-editor-close") node.disabled = busy;
    }
  }

  // One write from the panel; the server's refusal is shown in the panel and nothing else changes.
  async function topicWrite(write, done, onSuccess = () => {}) {
    if (topicBusy || !session.canEdit) return;
    const era = gradeEra.value;
    topicBusy = true;
    setTopicEditorBusy(true);
    status($("topic-editor-status"), "저장하는 중입니다.");
    try {
      await write();
    } catch (error) {
      if (era === gradeEra.value && session.canEdit) status($("topic-editor-status"), topicError(error), true);
      topicBusy = false;
      setTopicEditorBusy(false);
      return;
    }
    try {
      if (era !== gradeEra.value || !session.canEdit) return;
      onSuccess();
      status($("topic-editor-status"), done);
      await refreshTopics();
    } finally {
      topicBusy = false;
      setTopicEditorBusy(false);
    }
  }

  function addNewTopic() {
    const name = $("topic-new-name").value.trim();
    const description = $("topic-new-description").value.trim();
    if (!name) {
      status($("topic-editor-status"), "새 주제 이름을 입력하세요.", true);
      $("topic-new-name").focus();
      return;
    }
    void topicWrite(() => addTopic(name, description), "새 주제를 추가했습니다. 문서의 ‘주제 고치기’에서 붙일 수 있습니다.",
      () => { $("topic-new-name").value = ""; $("topic-new-description").value = ""; });
  }

  $("topic-add").addEventListener("click", addNewTopic);
  for (const id of ["topic-new-name", "topic-new-description"]) {
    // The panel sits inside the question form: Enter adds the topic instead of sending a question.
    $(id).addEventListener("keydown", (event) => {
      if (event.key === "Enter") { event.preventDefault(); addNewTopic(); }
    });
  }
  $("topic-editor-close").addEventListener("click", () => {
    $("topic-editor").hidden = true;
    clearEditor();
    renderScope();
    $("topic-editor-open").focus();
  });

  function refreshAliases() {
    if (aliasPanel.open) void loadAliases();
  }

  function afterSetup() {
    settingsQuery.value = "";
    void loadSettingsTopics();
    refreshAliases();
    if (!$("topic-editor").hidden) void loadTopicEditor();
  }

  return { reset, afterSetup, loadSettingsTopics, loadTopicEditor, refreshTopics, refreshAliases };
}
