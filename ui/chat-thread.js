import { $, copyAction, el, locationLabel } from "./dom.js";
import { formatAnswerAmounts, watchAmounts } from "./amount-format.js";
import { historyScope, selectedContextTurns } from "./chat-context.js";
import { groupPassages, passageNodes } from "./reading-view.js";

const archivedTurns = new WeakMap();

export function passageTurn(area, displayed) {
  const article = area.closest(".thread-turn");
  return article ? archivedTurns.get(article) : displayed;
}

export function questionParts(question, edit) {
  const bubble = el("span", { class: "question-text" }, question);
  if (question.length > 100 || question.split("\n").length > 4) {
    bubble.className = "question-bubble";
    const content = el("span", { class: "question-content question-text" }, question);
    const expand = el("button", { type: "button", class: "link question-expand", "aria-expanded": "false" }, "질문 펼치기");
    expand.addEventListener("click", () => {
      const open = expand.getAttribute("aria-expanded") !== "true";
      expand.setAttribute("aria-expanded", String(open));
      expand.textContent = open ? "질문 접기" : "질문 펼치기";
      if (!expand.hasAttribute("data-restoring")) scrollToQuestion(bubble.closest(".asked"));
    });
    bubble.replaceChildren(content, expand);
  }
  return [
    bubble,
    el("span", { class: "copy-row question-tools" },
      copyAction("copy-question", "질문 복사", () => question),
      el("button", { type: "button", class: "secondary icon-button chat-action edit-question",
        "data-icon": "ak-edit", "aria-label": "질문 수정", onclick: () => edit(question) })),
  ];
}

// Scrolling the transcript must not move the page, the document list or the viewer.
export function scrollToQuestion(target) {
  const body = $("chat-body");
  if (!target) {
    body.scrollTop = body.scrollHeight;
    return;
  }
  body.scrollTop += target.getBoundingClientRect().top - body.getBoundingClientRect().top - 16;
}

export function answerCopy(body, references = [], titleOf = item => item.label || "", related = null) {
  if (related) return copyAction("copy-answer", "구절과 출처 복사", () => {
    const notes = [...body.children].filter(node => !node.matches("h3, .related-note") && !node.hidden)
      .map(node => node.innerText.trim()).filter(Boolean);
    return [...notes, related()].join("\n\n");
  });
  return copyAction("copy-answer", "답변 복사", () => {
    const shortcut = body.querySelector(".fact-sentence .fact-link");
    const text = shortcut ? body.innerText.replace(shortcut.innerText, "").trim() : body.innerText.trim();
    const sources = references.map(item =>
      `[${item.marker}] ${titleOf(item)} · ${locationLabel(item.locator)}`);
    return [text, ...sources.filter(line => !text.includes(line))].join("\n");
  });
}

// Only the selected turn owns the live forms, feedback receipt, pending state and unique IDs.
// The rest shares the safe text, table and citation renderers, without replaying any request.
export function setupThread({ focusQuestion, editTurn, restoreChatTurn, viewer, documentItems,
  archivedAnswer, readingContent, readingText }) {
  const { opens, openEvidence, openReadingQuote, titleOf } = viewer;
  const before = $("thread-before");
  const after = $("thread-after");
  const position = $("thread-position");
  const nodes = new WeakMap();
  const body = $("chat-body");
  const jump = $("jump-latest");
  const keepFailureVisible = () => {
    const notice = $("search-help");
    if (!body.clientHeight || !notice.hasAttribute("data-follow-error") || notice.hidden) return;
    const bounds = body.getBoundingClientRect();
    const error = notice.getBoundingClientRect();
    if (error.bottom > bounds.bottom || error.top < bounds.top) {
      const target = error.height > bounds.height ? $("search-help-actions") : notice;
      body.scrollTop += target.getBoundingClientRect().top - bounds.top - 4;
    }
  };
  const stopFollowing = () => {
    $("search-help").removeAttribute("data-follow-error");
    $("comparison-note")?.removeAttribute("data-follow-question");
  };
  for (const event of ["wheel", "touchstart", "pointerdown", "keydown"]) {
    body.addEventListener(event, stopFollowing, { passive: true });
  }
  $("question").addEventListener("input", stopFollowing);
  const syncJump = () => {
    jump.hidden = !body.clientHeight || $("search-form").hidden
      || body.scrollHeight - body.clientHeight - body.scrollTop < 64;
  };
  body.addEventListener("scroll", syncJump, { passive: true });
  const watcher = new ResizeObserver(() => {
    for (const content of body.querySelectorAll(".question-content")) {
      const button = content.nextElementSibling;
      if (content.clientHeight && button.getAttribute("aria-expanded") !== "true") {
        button.hidden = content.scrollHeight <= content.clientHeight + 1;
      }
    }
    const note = $("comparison-note");
    if (note?.hasAttribute("data-follow-question") && $("comparison-body").querySelector(".dataset")) {
      note.removeAttribute("data-follow-question");
      const asked = $("asked-question");
      if (body.clientHeight && !asked.hidden && !$("comparison-section").hidden) scrollToQuestion(asked);
    }
    keepFailureVisible();
    syncJump();
  });
  watcher.observe(body);
  for (const section of body.children) watcher.observe(section);
  jump.addEventListener("click", () => {
    stopFollowing();
    body.focus({ preventScroll: true });
    scrollToQuestion();
  });

  function source(item, label, open = openEvidence) {
    if (!item?.citation_url) return el("span", {}, label);
    return opens(el("button", { class: "link thread-source", type: "button", "aria-controls": "viewer-panel",
      onclick: () => void open(item) }, label), item);
  }

  function reports(items, extract) {
    return el("ul", { class: "thread-reports" }, ...items.map(item => el("li", { "data-document": item.document_id || "" },
      source(item.pages[0], item.label),
      item.reason ? el("small", {}, item.reason) : null,
      extract && !item.pages.length ? el("p", { class: "note" }, "발췌문 없음") : null,
      ...(extract ? groupPassages(item.pages).map(page => el("p", {},
        el("span", { class: "extract-text" }, ...passageNodes(page, page.excerpt)), " ",
        source(page, locationLabel(page.locator), openReadingQuote),
        page.excerpt_notice ? el("small", {}, page.excerpt_notice) : null)) : []))));
  }

  function previous(turn, scope) {
    const { question, result, documentRoute, extract, finder } = turn;
    const reply = el("div", { class: "thread-reply" });
    const reading = result?.reading;
    let copy;
    let searchDetails;
    if (reading) {
      reply.append(...readingContent(turn));
      if (reading.status !== "failed") {
        copy = copyAction("copy-reading", "답과 출처 복사", () => readingText(reading, question));
      }
    }
    if (finder || extract || reading?.status === "documents" || (documentRoute && !documentRoute.picked)) {
      const items = documentRoute && !documentRoute.picked ? documentRoute.candidates
        : documentItems((finder || extract ? result : reading).documents);
      if (items.length) reply.append(reports(items, extract));
      else if (!reading) reply.append(el("p", {}, "조건에 맞는 자료가 없습니다."));
    } else if (result?.answer) {
      const answer = archivedAnswer(turn);
      if (answer) {
        reply.append(answer.body);
        searchDetails = answer.sources?.(scope);
        copy ??= answerCopy(answer.body, result.answer.sources, titleOf, answer.relatedText);
      }
    } else if (result?.generation?.status === "generated" && result.generation.text) {
      const text = el("p", { class: "prewrap answer-summary" }, formatAnswerAmounts(result.generation.text));
      watchAmounts(text, () => { text.textContent = formatAnswerAmounts(result.generation.text); });
      reply.append(text);
      copy = answerCopy(text);
    }
    const hits = result?.evidence || [];
    if (result?.visual_results?.summary) reply.append(el("p", {}, result.visual_results.summary));
    if (result?.search_coverage?.some(item => item.state !== "complete")) {
      reply.append(el("p", { class: "note" }, "처리된 페이지까지만 검색했습니다."));
    }
    if (hits.length && !searchDetails) {
      const when = reply.querySelector(".fact-sentence .fact-period")?.title;
      searchDetails = el("details", { class: "thread-sources" },
        el("summary", {}, `검색 결과 ${hits.length}개`),
        el("p", { class: "note" }, scope, when ? " · " + when : ""),
        el("ul", {}, ...hits.map(item => {
          const markers = (result.generation?.citations || [])
            .filter(ref => item.evidence_id === ref.evidence_id && item.version === ref.version)
            .map(ref => `[${ref.marker}] `).join("");
          return el("li", {}, source(item, `${markers}${titleOf(item)} · ${locationLabel(item.locator)}`));
        })));
    }
    if (!reply.childElementCount && !searchDetails) reply.append(el("p", {}, "검색 결과가 없습니다."));
    return el("article", { class: "thread-turn", "aria-label": question },
      el("p", { class: "asked" }, ...questionParts(question, () => editTurn(turn))), reply,
      el("div", { class: "copy-row thread-tools" }, copy,
        el("button", { type: "button", class: "link thread-restore",
          onclick: async () => {
            const follow = nodes.get(turn).canContinue;
            const restored = await restoreChatTurn(turn, true, { follow });
            if (restored && follow) focusQuestion();
          } }),
        searchDetails || scope));
  }

  // Keep focus and open disclosures on unrelated updates. Finder withdrawals replace references.
  function sync(container, turns, names, compatible) {
    let cursor = container.firstChild;
    for (const turn of turns) {
      const scope = historyScope(turn, names);
      const canContinue = Boolean(!turn.contextExpired && selectedContextTurns() && turn.canContinue && turn.contextTurns !== 0 && compatible(turn));
      let cached = nodes.get(turn);
      if (!cached?.node.isConnected || cached.references !== turn.references || cached.scope !== scope.title + scope.textContent) {
        cached = { node: previous(turn, scope), references: turn.references, scope: scope.title + scope.textContent };
        nodes.set(turn, cached);
        archivedTurns.set(cached.node, turn);
      }
      // Starting a draft can disable follow-up without invalidating the open evidence cards.
      if (cached.canContinue !== canContinue) {
        cached.canContinue = canContinue;
        cached.node.querySelector(".thread-restore").textContent = canContinue ? "이어서 질문" : "결과 보기";
      }
      if (cached.node !== cursor) container.insertBefore(cached.node, cursor);
      cursor = cached.node.nextSibling;
    }
    while (cursor) {
      const next = cursor.nextSibling;
      cursor.remove();
      cursor = next;
    }
  }

  return function renderThread(turns, active, names, parent, compatible) {
    const index = turns.indexOf(active);
    sync(before, index < 0 ? turns : turns.slice(0, index), names, compatible);
    sync(after, index < 0 ? [] : turns.slice(index + 1), names, compatible);
    const notice = active?.contextExpired ? "이 답변은 대화 참조가 만료되어 결과만 볼 수 있습니다."
      : active?.result?.context_expired ? "이전 대화 참조가 만료되어 새 질문으로 처리했습니다." : "";
    position.hidden = !notice && !after.childElementCount && !(active && parent && parent !== active);
    const latest = turns.at(-1);
    const label = position.querySelector("span");
    label.textContent = position.hidden ? "" : notice && (!parent || parent === active) ? notice
      : parent === active ? `참조 질문 · ${active.question}`
      : `${parent ? "참조 · " + parent.question : "이전 대화 참조 안 함"} / 열람 · ${active.question}`;
    label.title = label.textContent;
    const back = position.querySelector("button");
    back.hidden = !after.childElementCount;
    back.onclick = back.hidden ? null : () => void restoreChatTurn(latest, true);
  };
}
