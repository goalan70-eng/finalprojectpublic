import { changeTopicAlias, errorMessage, gradeEra, matchTopics } from "./api.js";
import { $, el, status } from "./dom.js";
import { topicNames } from "./topic-audit.js";

export const MAX_DOCUMENT_TOPICS = 3;
export const tagSearchKey = text => text.normalize("NFKC").toLowerCase().replace(/\s+/g, "");

export function topicError(error) {
  return error?.code === "not_found_or_denied"
    ? "이 주제나 보고서를 고칠 수 없습니다. 담당자 권한이 없거나 더 이상 없는 항목입니다. (코드: not_found_or_denied)"
    : errorMessage(error);
}

export function announceTopics(message, isError = false) {
  status($("topic-status"), message, isError);
  $("topic-status").hidden = !message;
}

export function topicLabel(topic) {
  return [el("span", { class: "topic-name" }, topic.name),
    topic.kind === "ai" ? el("span", { class: "topic-kind", title: "AI가 만든 주제입니다." }, " (AI)") : null];
}

// The same search works before and after upload. A checked tag stays visible even while finding another one.
export function tagChoices(labels, choices) {
  const list = el("div", { class: "doc-tag-choices" }, ...labels);
  if (labels.length <= 6) return list;
  const search = el("input", { type: "search", class: "topic-choice-search", placeholder: "기존 태그 검색",
    "aria-label": "기존 태그 검색", autocomplete: "off" });
  const empty = el("p", { class: "note", role: "status", hidden: "" }, "일치하는 태그가 없습니다.");
  const keywords = choices.map(item => [item.name, ...(Array.isArray(item.aliases) ? item.aliases : [])]
    .filter(text => typeof text === "string").map(tagSearchKey));
  const filter = () => {
    const query = tagSearchKey(search.value);
    let found = false;
    labels.forEach((label, i) => {
      const match = keywords[i].some(name => name.includes(query));
      label.hidden = !match && !label.querySelector("input").checked;
      if (match) found = true;
    });
    empty.hidden = found;
  };
  search.addEventListener("input", () => { list.scrollTop = 0; filter(); });
  search.addEventListener("keydown", event => {
    if (event.key === "Enter" && !event.isComposing) event.preventDefault();
  });
  list.addEventListener("change", filter);
  return el("div", { class: "tag-choices" }, search, list, empty);
}

export function setupTopicHints(session, refreshAliases) {
  // Compare locally after typing stops. Late replies cannot change the current selection.
  function topicHints(input, use, available, decisions, onDecision) {
    const line = el("div", { class: "row topic-matches", "aria-live": "polite", hidden: true });
    let timer, pending;
    const refresh = () => {
      clearTimeout(timer);
      pending?.abort();
      line.replaceChildren();
      line.hidden = true;
      const raw = input.value;
      const separate = typeof decisions === "function" ? decisions() : decisions;
      const typedNames = topicNames(raw);
      const names = typedNames.filter(available);
      for (const name of separate.keys()) if (!typedNames.includes(name)) separate.delete(name);
      if (!session.topicMatches || input.disabled || !names.length || names.length > 6
          || names.some(name => name.length > 64 || name.includes("|"))) return;
      const era = gradeEra.value;
      const controller = new AbortController();
      pending = controller;
      timer = setTimeout(async () => {
        if (era !== gradeEra.value || !input.isConnected || input.value !== raw) return;
        try {
          const { matches } = await matchTopics(names, controller.signal);
          if (controller.signal.aborted || era !== gradeEra.value || !input.isConnected || input.value !== raw || !names.every(available)) return;
          for (const match of matches) {
            const typed = names[match.index];
            if (!typed) continue;
            if (match.reason === "similar" && separate.get(typed) === match.tag_id) {
              line.append(el("button", { type: "button", class: "link", onclick: () => {
                separate.delete(typed);
                onDecision?.();
                refresh();
              } }, `‘${typed}’ 별도 추가 취소`));
              continue;
            }
            const label = match.reason === "equivalent" ? "기존 주제" : "비슷한 주제";
            line.append(el("button", { type: "button", class: "secondary", onclick: () => {
              if (input.value === raw && !input.disabled) use(match, typed);
            } }, `‘${typed}’ → ${label} ‘${match.name}’ 선택`));
            if (match.reason === "similar") {
              line.append(el("button", { type: "button", class: "secondary", onclick: async event => {
                if (input.value !== raw || input.disabled) return;
                event.currentTarget.disabled = true;
                try {
                  await changeTopicAlias(match.tag_id, typed);
                  if (era !== gradeEra.value) return;
                  refreshAliases();
                  if (!controller.signal.aborted && input.isConnected && input.value === raw && !input.disabled) use(match, typed);
                } catch (error) {
                  if (!controller.signal.aborted && input.value === raw) line.append(el("span", { role: "alert" }, topicError(error)));
                }
              } }, `‘${typed}’ → ‘${match.name}’의 별칭으로 등록`));
              if (typed.length <= 15) line.append(el("button", { type: "button", class: "link", onclick: () => {
                if (input.value !== raw || input.disabled) return;
                separate.set(typed, match.tag_id);
                onDecision?.();
                refresh();
              } }, `‘${typed}’ 별도 주제로 추가`));
            }
          }
          line.hidden = !line.childElementCount;
        } catch { /* Saving still resolves exact matches on the server. */ }
      }, 450);
    };
    input.addEventListener("input", refresh);
    refresh();
    return line;
  }

  return topicHints;
}
