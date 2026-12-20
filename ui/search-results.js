import { artifacts, errorMessage } from "./api.js";
import { datasetView, uniqueItems } from "./comparison.js";
import { $, el, locationLabel, status } from "./dom.js";
import { checkedCitation, sameLocation } from "./viewer.js";
import { displayAnswer, setupAnswerResults } from "./answer-results.js";

export function visualWarnings(info) {
  return [
    info.unavailable && el("p", {class:"note"}, "분석하지 못한 쪽 " + info.unavailable + "개"),
    info.ocr_missing && el("p", {class:"note"}, "이미지에서 글자를 읽지 못한 쪽 " + info.ocr_missing + "개"),
  ].filter(Boolean);
}

export function searchRecovery(result, applied) {
  const { answer, evidence } = result;
  const previews = result.retrieval?.preview_documents ?? [];
  const needsRecovery = !previews.length && !applied && !evidence.length && !result.original_value_lookup
    && (!answer || (answer.status === "insufficient" && !answer.sources.length));
  // Widening the search cannot recover a comparison and would discard the user's selection.
  const missingComparison = needsRecovery && answer?.question_contract === "comparison_visualization";
  return { needsRecovery, missingComparison };
}

function matchesHit(ref, hit) {
  return ref.evidence_id && ref.evidence_id === hit.evidence_id && ref.version != null && ref.version === hit.version
    && ref.document_id === hit.document_id && ref.citation_url && ref.citation_url === hit.citation_url;
}

// Only a single source line explicitly bound to the cited facts is a safe focus target.
// An answer excerpt can also contain a synthesized numeric summary and adjacent context.
export function citedLine(ref, hit, facts) {
  if (!matchesHit(ref, hit) || !sameLocation(hit.locator, ref.locator)
      || typeof hit.text !== "string" || typeof ref.excerpt !== "string") return "";
  const lines = new Set();
  for (const fact of facts) {
    if (fact.marker !== ref.marker || fact.document_id !== hit.document_id
        || fact.evidence_id !== hit.evidence_id || fact.version !== hit.version) continue;
    for (const index of fact.lines || []) lines.add(index);
  }
  if (lines.size !== 1) return "";
  const [index] = lines;
  if (!Number.isSafeInteger(index) || index < 0 || !ref.excerpt_lines?.includes(index)) return "";
  const line = hit.text.split("\n")[index]?.trim();
  if (!line || line.includes("…") || !ref.excerpt.split("\n").some(text => text.trim() === line)) return "";
  return line;
}

// Only scroll the transcript. Leave the toggle in view where possible and keep keyboard focus on it.
function revealEvidence(list, trigger) {
  if (trigger.closest("[data-restoring]")) return;
  requestAnimationFrame(() => {
    const card = list.firstElementChild;
    if (!card?.getClientRects().length) return;
    const body = $("chat-body");
    const bounds = body.getBoundingClientRect();
    const rect = card.getBoundingClientRect();
    const top = trigger.getBoundingClientRect().top;
    const more = list.nextElementSibling;
    // Include the next action if it fits below a single excerpt.
    const showMore = list.childElementCount === 1 && more?.matches(".other-hits:not([hidden])");
    const bottom = showMore ? more.getBoundingClientRect().bottom : rect.bottom;
    const space = bounds.height - 16;
    const end = bottom - top <= space ? bottom : rect.bottom;
    const keepTrigger = end - top <= space;
    const limit = Math.max(0, (keepTrigger ? top : rect.top) - bounds.top - 8);
    // The jump control may acquire its own row after this frame.
    const inset = $("jump-latest").hidden && end - top + 56 <= space ? 60 : 8;
    const needed = end - bounds.bottom + inset;
    if (needed > 0) body.scrollTop += Math.min(needed, limit);
  });
}

export function setupSearchResults({
  session, viewer, evidenceSources, setAnswerSources, showReading, evidenceCard, visualEvidenceCard,
  showSearchHelp, searchAction, showNoSearchMatch, askWithButton, exploreOriginal,
  retryQuestion, runSearch, useReportSearch, focusResearch, reasonLabel,
}) {
  const { titleOf, openEvidence, openReadingQuote, withdrawnDocuments, withdraw } = viewer;
  const focusLines = new WeakMap();
  const { renderAnswer, renderComparison, renderGeneration, previousAnswer, citationButton } = setupAnswerResults({
    session, viewer, searchAction, askWithButton, exploreOriginal, focusLines,
  });

  function showResults(turn, signal, applied) {
    const { result, repeat } = turn;
    const { evidence, generation } = result;
    setAnswerSources(result.answer?.sources || (generation?.citations?.length ? evidence.filter(item =>
      generation.citations.some(ref => ref.evidence_id === item.evidence_id && ref.version === item.version)) : []));
    for (const item of [...evidence, ...(result.lexical_evidence || []), ...(result.related_evidence || [])]) {
      evidenceSources.set(item.evidence_id, item);
    }
    showReading(result.reading, repeat, Boolean(result.turn_id && !turn.contextExpired));
    if (result.visual_results) return showVisualResults(result.visual_results, evidence);
    if (result.ocr_evidence?.length && result.reading) {
      $("reading-body").append(scanChoices(turn, !result.reading.quotes?.length));
    }
    if (!result.answer && result.reading) return showReadingExtras(turn, signal);

    showPreviews(result.retrieval?.preview_documents ?? []);
    if (result.ocr_evidence?.length && !evidence.length && !result.answer?.sources?.length) {
      $("evidence-section").hidden = false;
      $("evidence-group").hidden = false;
      $("evidence-notices").replaceChildren(scanChoices(turn, true));
      status($("search-status"), "");
      return;
    }
    const recovery = searchRecovery(result, applied);
    if (recovery.needsRecovery && !recovery.missingComparison && !result.relatedVisuals?.items.length
        && !result.answer?.cross_check?.length) showNoSearchMatch(turn);
    const answer = displayAnswer(result.answer);
    const citations = answer ? renderAnswer(turn, answer, applied, recovery) : [];
    if (renderComparison(answer, applied)) return;
    if (result.original_value_lookup) {
      status($("search-status"), answer.status === "answered" ? "원문 표의 값을 확인했습니다." : "표의 값을 확인할 조건을 다시 살펴봐 주세요.");
      return;
    }
    const coverage = result.search_coverage ?? [];
    const partialIndex = coverage.some(document => document.state !== "complete");
    const partialMeaning = coverage.some(document => document.semantic && document.semantic.state !== "completed");
    if (!evidence.length) return showEmptyResults(result, applied, partialIndex, partialMeaning);
    if (!answer) renderGeneration(generation, evidence);
    showEvidence(turn, answer, signal, partialIndex, partialMeaning, citations);
  }

  function showVisualResults(resultStatus, evidence) {
    const optional = resultStatus.uncertain || [];
    for (const item of optional) evidenceSources.set(item.evidence_id, item);
    setAnswerSources(evidence);
    $("evidence-section").hidden = false;
    $("evidence-notices").replaceChildren(el("p", {class:"note"}, resultStatus.summary),
      ...(resultStatus.deep_status === "cached_luna" ? [el("p",{class:"note"},"저장된 심층 분석 결과")] : []),
      ...visualWarnings(resultStatus));
    if (optional.length) {
      const appearance = optional.some(item => item.visual_match_source === "appearance");
      $("evidence-notices").append(el("details",{id:"visual-uncertain", ...(appearance ? {open:true} : {})},
        el("summary",{},appearance ? `확인 필요 · 시각 자료 후보 ${optional.length}개` : `확인 필요 · 후보 원문 ${optional.length}쪽`),
        el("ol",{},...optional.map(visualEvidenceCard))));
    }
    $("evidence-list").replaceChildren(...evidence.map(visualEvidenceCard));
    status($("search-status"), resultStatus.summary);
  }

  function scanChoices({ result, question }, expand = false) {
    const items = result.ocr_evidence;
    const group = el("details", { class: "review-more ocr-choices" },
      el("summary", {}, `문자 인식으로 찾은 원문 ${items.length}쪽 · OCR`),
      el("p", { class: "note" }, "인식한 글자가 다를 수 있습니다. 수치와 단위는 원문에서 확인하세요."),
      el("ol", { class: "evidence" }, ...items.map(item => evidenceCard(item, question))));
    group.open = expand;
    return group;
  }

  function keywordChoices(result, question, inline = false) {
    return el(inline ? "section" : "details", { class: "review-more keyword-choices" },
      el(inline ? "p" : "summary", {}, `낱말 검색에서 찾은 다른 원문 ${result.lexical_evidence.length}개`),
      el("ol", { class: "evidence" }, ...result.lexical_evidence.map(item => evidenceCard(item, question))));
  }

  function showReadingExtras({ result, question, repeat }, signal) {
    const related = result.related_evidence || [];
    if (related.length || (result.lexical_evidence?.length && result.reading.quotes?.length)) {
      const more = el("details", { class: "review-more related-choices" },
        el("summary", {}, "다른 관련 근거 보기"),
        el("p", { class: "note" }, "답변에 인용되지 않은 검색 결과입니다. 문서를 열어 직접 확인하세요."));
      if (related.length) more.append(el("ol", { class: "evidence" }, ...related.map(item => evidenceCard(item, question))));
      if (result.lexical_evidence?.length) more.append(keywordChoices(result, question, true));
      $("reading-body").append(more);
    } else if (result.lexical_evidence?.length) $("reading-body").append(keywordChoices(result, question));
    // "AI 챗봇" asks without the local search: tables and charts come from the pages the AI quoted.
    // The user has two verified passages to compare. A generic retry would hide the reason for abstention.
    if (result.reading.cross_check?.some(item => ["conflict", "uncertain", "different_basis"].includes(item.status))) {
      status($("search-status"), "");
      return;
    }
    const failed = ["failed", "hold"].includes(result.reading.status) && !result.reading.review_candidates?.length;
    if (failed) {
      if (session.guestChat) showSearchHelp("외부 전송 없이 같은 질문으로 다시 검색해 보세요.", "",
        searchAction("로컬로 다시 찾기", () => repeat?.shareWith
          ? retryQuestion(repeat, { retrying: false, localOnly: true })
          : runSearch(question, { localOnly: true }), true));
      else showSearchHelp("같은 질문으로 보고서에서 근거를 찾아보세요.", "",
        searchAction("보고서 검색으로 전환", () => useReportSearch(question), true));
    }
    status($("search-status"), "");
    const quoted = [...new Map([...(result.reading.quotes || []), ...(result.reading.looked_sources || [])]
      .filter(item => item.has_artifacts && item.citation_url).map(item => [item.evidence_id, item])).values()];
    if (quoted.length) {
      void showDatasets(quoted, signal, {
        label: item => item.label || titleOf(item),
        empty: "인용한 쪽에서 비교할 수 있는 수치를 찾지 못했습니다.",
        open: openReadingQuote,
      });
    }
  }

  function showPreviews(previews) {
    if (!previews.length) return;
    $("documents-title").textContent = "색인 중에 찾은 관련 문서";
    $("documents-body").replaceChildren(
      el("p", { class: "note" }, "문서 일부를 먼저 검색했습니다. 아래 제목은 답변의 근거로 사용하지 않았습니다."),
      el("ul", { class: "routing-documents" }, ...previews.map(item => el("li", {}, item.label))));
    $("documents-section").hidden = false;
  }

  function showEmptyResults(result, applied, partialIndex, partialMeaning) {
    const { answer } = result;
    // The recovery card already describes the next step, including partial coverage.
    if (!$("search-help").hidden) {
      status($("search-status"), "");
      return;
    }
    if (result.relatedVisuals?.items.length) {
      status($("search-status"), "본문 검색에서 놓친 시각 자료 후보가 있습니다. 원문을 확인하세요.");
      return;
    }
    if (partialIndex) {
      status($("search-status"), "일부 페이지만 검색했습니다. 문서 목록에서 처리 상태를 확인하세요.");
      return;
    }
    if (partialMeaning || result.retrieval?.fallback) {
      status($("search-status"), partialMeaning
        ? "일부 문서만 임베딩됐습니다. 핵심어로 다시 검색하세요."
        : "키워드 검색 결과가 없습니다. 다른 표현으로 검색하세요.");
      return;
    }
    if (result.retrieval?.profile === "kure_preindexed") {
      status($("search-status"), "근거를 찾지 못했습니다. 핵심어를 바꿔 보세요.");
      return;
    }
    if (applied) {
      const message = { answered: "선택한 조건의 결과를 확인했습니다.", partial: "일부 조건만 확인했습니다." };
      if (answer.status === "insufficient") {
        showSearchHelp("일치하는 결과가 없습니다. 지표나 기간을 바꿔 보세요.", "",
          searchAction("조건 수정", focusResearch, true));
      }
      status($("search-status"), message[answer.status] || "");
      return;
    }
    status($("search-status"), "");
  }

  const counts = $("answer-summary-counts");
  const group = $("evidence-group");
  counts.addEventListener("click", () => {
    const expand = counts.getAttribute("aria-expanded") !== "true";
    counts.setAttribute("aria-expanded", String(expand));
    group.hidden = !expand;
    if (expand) {
      group.append($("answer-method"));
      revealEvidence($("evidence-list"), counts);
    } else {
      if (!$("answer-text").querySelector(".fact-sentence")) $("answer-section").append($("answer-method"));
      setOtherHits(group, false);
    }
  });

  function setOtherHits(container, expand) {
    const more = container.querySelector(".other-hits");
    const others = more.nextElementSibling;
    const count = others.childElementCount;
    more.hidden = !count;
    more.setAttribute("aria-expanded", String(expand));
    more.textContent = expand ? "다른 검색 결과 접기" : `다른 검색 결과 ${count}개`;
    others.hidden = !expand;
  }

  function toggleMore(event) {
    const more = event.currentTarget;
    const expand = more.getAttribute("aria-expanded") !== "true";
    setOtherHits(more.parentElement, expand);
    if (expand) revealEvidence(more.nextElementSibling, more);
  }
  $("other-hits").addEventListener("click", toggleMore);

  // Use the same cards for saved turns and the selected answer. Only change display order.
  function fillEvidence(container, hits, compact) {
    const list = container.querySelector("ol");
    const others = container.querySelector(".other-hits").nextElementSibling;
    const count = hits.filter(hit => hit.cited).length;
    list.replaceChildren();
    others.replaceChildren();
    for (const { item, question, cited, line, markers } of hits) {
      const card = evidenceCard(item, question, line, count || markers ? { cited, compact, markers } : null);
      (count && !cited ? others : list).append(card);
    }
    setOtherHits(container, false);
    return count;
  }

  function evidenceRows(evidence, question, answer, citations) {
    return evidence.map(item => {
      const cited = citations.find(ref => matchesHit(ref, item));
      const line = cited ? citedLine(cited, item, answer.facts || []) : "";
      if (line) focusLines.set(cited, line);
      return { item, question, cited, line };
    });
  }

  // Related locations are not verified citations. Transfer only exact matches and keep unmatched links.
  function groupRelated(hits, sources, links = null) {
    for (const hit of hits) hit.markers = [];
    return sources.filter((ref, index) => {
      const hit = hits.find(({ item }) => matchesHit(ref, item) && sameLocation(item.locator, ref.locator));
      if (!hit || !ref.marker || (links && !links[index])) return true;
      hit.markers.push(ref.marker);
      if (links) links[index].hidden = true;
      return false;
    });
  }

  function showEvidence({ result, question, scope, documentRoute, sharedIds }, answer, signal, partialIndex, partialMeaning, citations) {
    const { evidence } = result;
    $("evidence-section").hidden = false;
    // The sentence about hidden numbers is the same on every masked page: said once for the list, and not again when
    // the answer above already says it (2026-12-08).
    const said = $("answer-section").hidden ? "" : $("answer-section").textContent;
    $("evidence-notices").replaceChildren(...[...new Set(evidence.map(item => item.excerpt_notice).filter(Boolean))]
      .filter(text => !said.includes(text)).map(text => el("p", { class: "note" }, text)));
    if (partialIndex) $("evidence-notices").prepend(el("p", {class: "note"}, "처리된 페이지까지만 검색했습니다."));
    if (result.retrieval?.mode === "kure_partial") {
      const { indexed_locations, total_locations } = result.retrieval;
      $("evidence-notices").prepend(el("p", { class: "note" },
        `전체 ${total_locations}곳에서 낱말을 검색하고, 색인이 끝난 ${indexed_locations}곳은 의미도 함께 검색했습니다.`));
    } else if (partialMeaning || result.retrieval?.fallback) $("evidence-notices").prepend(el("p", {class: "note"}, partialMeaning
      ? "의미 색인이 일부만 준비되어 있습니다." : "이번에는 기본 검색 결과를 표시합니다."));
    if (result.lexical_evidence?.length) {
      $("evidence-notices").append(keywordChoices(result, question));
    }
    if (result.ocr_evidence?.length) $("evidence-notices").append(scanChoices({ result, question }));
    const hits = evidenceRows(evidence, question, answer, $("answer-section").hidden ? [] : citations);
    const related = $("answer-section").hasAttribute("data-related");
    if (related) groupRelated(hits, answer.sources, $("answer-citations").children);
    const compact = Boolean($("answer-text").querySelector(".fact-sentence"));
    const count = fillEvidence(group, hits, compact);
    if (count) {
      const ids = sharedIds ?? scope;
      const range = documentRoute?.picked ? "자동 선택 1개" : ids?.length ? `문서 ${ids.length}개` : "전체 문서";
      counts.textContent = `검색 결과 ${hits.length}개`;
      counts.title = `${range} · 검색 ${hits.length}곳 · 인용 ${count}곳`;
      $("answer-citation-hint").textContent = counts.title;
      if (!$("answer-citation-hint").hidden) $("answer-method").hidden = false;
      counts.hidden = false;
      const current = group.querySelector('li[aria-current="true"]');
      group.hidden = !current;
      if (compact || current) group.append($("answer-method"));
      counts.setAttribute("aria-expanded", String(Boolean(current)));
      if (current?.parentElement === $("other-evidence")) setOtherHits(group, true);
    } else if (!$("answer-section").hidden) {
      // When the list itself is the result, keep its actions after the last passage.
      $("result-tools").append($("answer-actions"), $("answer-method"));
    }
    // Pages that hold none of the question's words were picked by closeness of meaning only: not said as "found".
    const line = $("search-status");
    if (answer?.limitations?.some(item => item.status === "no_question_word_in_evidence")) {
      status(line, `질문의 낱말이 들어 있는 쪽은 찾지 못했습니다. 뜻이 가까운 쪽 ${evidence.length}개를 보여 드립니다.`);
    } else {
      // Keep the live announcement when the header already shows the hit count.
      const message = `검색 결과 ${evidence.length}개를 찾았습니다.`;
      if (counts.hidden && !related) status(line, message);
      else line.replaceChildren(el("span", { class: "visually-hidden" }, message));
    }
    if (answer?.limitations?.some(item => item.status === "unconfirmed_lookup")) {
      status($("search-status"), "답을 확인하지 못했습니다. 관련성이 있는지 원문에서 확인하세요.");
      return;
    }
    if (result.retrieval?.profile === "kure_preindexed") {
      status($("search-status"), result.retrieval.mode === "kure_e"
        ? "미리 색인한 원문 후보 " + evidence.length + "개를 찾았습니다."
        : result.retrieval.mode === "kure_partial" ? `낱말·의미 검색으로 원문 후보 ${evidence.length}개를 찾았습니다.`
        : "BM25로 원문 후보 " + evidence.length + "개를 찾았습니다.");
      return;
    }
    const disputed = answer?.cross_check?.some(item => ["conflict", "uncertain", "different_basis"].includes(item.status));
    if (!disputed && !answer?.comparison && !Array.isArray(answer?.operations)) showDatasets(evidence, signal);
  }

  // `label` names an item in captions and reasons; `empty` is the notice when none of them has a verified table.
  async function showDatasets(evidence, signal, { label = item => `${item.rank}위 ${titleOf(item)}`,
    empty = "검색된 근거에 검증된 수치와 비교 가능한 정의가 없어 표·그래프를 표시하지 않습니다. 아래 검색 근거에서 원문을 확인하세요.",
    open = openEvidence } = {}) {
    const body = $("comparison-body");
    const note = el("p", { class: "note", id: "comparison-note" }, "검증된 표·그래프 데이터를 확인하는 중입니다…");
    body.replaceChildren(note);
    $("comparison-section").hidden = false;
    const reasons = [];
    let shown = 0;
    for (const item of evidence.filter((entry) => entry.has_artifacts)) {
      if (withdrawnDocuments.has(item.document_id)) continue;
      try {
        const detail = await checkedCitation(item, signal);
        const response = await artifacts(detail.artifacts_url, signal);
        if (signal.aborted) return;
        if (withdrawnDocuments.has(item.document_id)) continue;
        if (response.status !== "ready") {
          reasons.push(`${label(item)}: ${reasonLabel(response.reason)}`);
          continue;
        }
        for (const warning of response.warnings || []) reasons.push(`${label(item)}: ${reasonLabel(warning)}`);
        for (const dataset of uniqueItems(response.items || [])) {
          const view = datasetView({ ...dataset, expectedLocator: item.locator }, {
            index: shown++, sourceLabel: label(item), openSource: () => open(item),
          });
          view.setAttribute("data-document", item.document_id);
          view.setAttribute("data-owner", item.evidence_id);
          body.append(view);
        }
      } catch (error) {
        if (signal.aborted) return;
        if (error.code === "not_found_or_denied") withdraw(item.document_id);
        reasons.push(`${label(item)}: ${errorMessage(error)}`);
      }
    }
    if (shown > 0 && !body.querySelector(".dataset")) {
      note.textContent = "표시할 표·그래프가 없습니다.";
    } else if (shown === 0) {
      // Nothing to draw is ordinary for most questions: the section goes away (2026-12-10, it only said there was
      // nothing). A table that could not be shown is a warning and stays.
      note.className = reasons.length ? "notice" : "note";
      note.id = "comparison-limitation";
      note.textContent = empty + (reasons.length ? ` (${reasons.join(" / ")})` : "");
      if (!reasons.length) $("comparison-section").hidden = true;
    } else {
      note.textContent = "각 표와 그래프는 하나의 원문에서 온 값입니다. 서로 다른 자료의 값은 합치지 않습니다."
        + (reasons.length ? ` 표시하지 못한 근거: ${reasons.join(" / ")}` : "");
    }
  }

  // Format only the passages shown by the related-results renderer. Do not copy hidden
  // evidence text, or infer an association from page number or filename alone.
  function relatedText({ result, question }) {
    const hits = result.evidence.map(item => ({ item }));
    const other = groupRelated(hits, result.answer.sources);
    const label = item => `${viewer.titleOf(item)} · ${locationLabel(item.locator)}`;
    const passages = hits.map(({ item, markers }) => {
      const ref = markers.length ? markers.map(m => `[${m}]`).join(" ") : `검색 ${item.rank}위`;
      return [`${ref} ${label(item)}`, viewer.copyExcerpt(item, question), item.excerpt_notice].filter(Boolean).join("\n");
    });
    return [...passages, ...other.map(item => `[${item.marker}] ${label(item)}`)].join("\n\n");
  }

  function archivedAnswer(turn) {
    const { result } = turn;
    const answer = displayAnswer(result.answer);
    if (!answer) return null;
    const previous = previousAnswer(turn, answer, searchRecovery(result));
    if (!previous) return null;
    const { body, citations, method, extra } = previous;
    const hits = evidenceRows(result.evidence, turn.question, answer, citations);
    if (!hits.length && !extra.length) return { body };
    const period = body.querySelector(".fact-sentence .fact-period")?.title;
    // Long conversations do not need a second copy of every excerpt until expanded.
    function sources(scope) {
      const summary = el("summary", {}, hits.length ? `검색 결과 ${hits.length}개` : `출처 ${extra.length}개`);
      const panel = el("details", { class: "thread-sources cited-sources" }, summary);
      const list = el(hits.length ? "ol" : "ul", { class: hits.length ? "evidence" : "citations" });
      let loaded = false;
      panel.addEventListener("toggle", () => {
        if (!panel.isConnected) return;
        if (!loaded && panel.open) {
          const container = el("div", { class: "evidence-group" }, list);
          const unmatched = groupRelated(hits, extra);
          let counts = "";
          if (hits.length) {
            container.append(el("button", { type: "button", class: "link other-hits", onclick: toggleMore }),
              el("ol", { class: "evidence" }));
            const count = fillEvidence(container, hits, Boolean(period));
            counts = ` · 검색 ${hits.length}곳 · 인용 ${count}곳`;
          }
          if (unmatched.length) {
            const links = hits.length ? el("ul", { class: "citations" }) : list;
            links.append(...unmatched.map(item => citationButton(item.marker, item)));
            if (hits.length) container.append(links);
          }
          container.append(el("details", { class: "search-method" },
            el("summary", {}, "확인 방식"),
            el("p", { class: "note" }, [period, method].filter(Boolean).join(" · ")),
            el("p", { class: "note" }, scope, counts)));
          panel.append(container);
          loaded = true;
        }
        if (panel.open) revealEvidence(list, summary);
        else if (loaded && hits.length) setOtherHits(list.parentElement, false);
      });
      return panel;
    }
    return { body, sources, relatedText: previous.related ? () => relatedText(turn) : null };
  }

  return { showResults, archivedAnswer, relatedText };
}
