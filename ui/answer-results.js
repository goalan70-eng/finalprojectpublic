import { renderCrossCheck } from "./cross-check.js";
import { amountView } from "./amount-format.js";
import { $, el, locationLabel, shortLocation, status } from "./dom.js";
import { structuredDatasetView } from "./comparison.js";
import { CLASS_NAMES } from "./research-form.js";
import { originalValue, researchResult } from "./research-result.js";
import {
  cardMarkers, contractText, factCard, singleFactView, isHold, limitationBlock, limitationLines, limitationText,
  NEXT_STEP, needsQuestionHint, otherSummaryLines, questionHint, formatAnswerAmounts,
} from "./answer-view.js";

// Keep source precision. Apply amount formatting only to the displayed summary.
const displayLines = (lines) => lines.map(line => formatAnswerAmounts(line).replace(/\b\d{1,3}(?: \d{3})+(?= USD\b)/g,
  amount => amount.replaceAll(" ", ",")));

// Keep the stored turn intact when its more specific hold replaces the generic question hint.
export function displayAnswer(answer) {
  if (!answer?.limitations?.some(item => item.status === "value_not_verified")) return answer;
  return { ...answer, limitations: answer.limitations.filter(item => item.status !== "no_contract_slots") };
}

export function setupAnswerResults({ session, viewer, searchAction, askWithButton, exploreOriginal, focusLines }) {
  const { openEvidence, opens } = viewer;

  function headingInfo(answer, question, result, applied) {
    const { evidence } = result;
    const originalMode = applied && $("original-mode").getAttribute("aria-pressed") === "true";
    const headings = { answered: "답변", partial: "확인된 항목", insufficient: "답을 보류했습니다" };
    const title = answer.status !== "insufficient" && {
      document_discovery: "찾은 자료",
      displayed_value: "원문 표시값",
      source_quote: "원문에서 확인한 내용",
      source_comparison: "원문 수치 비교",
      chart_series: "차트에 저장된 값",
    }[answer.question_contract];
    // A partial answer with nothing verified must not be titled as confirmed items.
    const nothingVerified = !applied && answer.status === "partial" && answer.narrative_status !== "published"
      && ["facts", "calculations", "explanations", "conflicts", "observations"].every(key => !answer[key]?.length);
    const keywordResults = nothingVerified && evidence.length && !result.original_value_lookup
      && !answer.comparison && !answer.summary?.length && needsQuestionHint(question, answer)
      && answer.limitations?.some(item => item.status === "no_contract_slots")
      && answer.limitations.every(item => ["no_contract_slots", "semantic_support_unverified"].includes(item.status));
    const related = nothingVerified && evidence.length > 0 && !result.original_value_lookup
      && !title && !answer.comparison && !keywordResults;
    const documents = related ? new Set(evidence.map(item => item.document_id)).size : 0;
    const label = related ? `관련 문서 ${documents}개` : keywordResults ? `검색 결과 ${evidence.length}건` : originalMode || result.original_value_lookup
      ? (answer.status === "answered" ? "원문 값 확인 결과" : "원문 표시값을 확인하지 못했습니다")
      : title || (nothingVerified ? "관련 원문 위치 (확인된 값 없음)" : headings[answer.status]) || "검색 근거";
    return { originalMode, keywordResults, nothingVerified, related, title: label };
  }

  function renderResearch(answer, applied) {
    $("research-result").hidden = false;
    const showOriginalAction = $("structured-mode").getAttribute("aria-pressed") === "true"
      && session.hasCurrentPdf()
      && answer.operations?.some(operation => operation.status === "withheld");
    const pdfPages = answer.sources.filter(item => item.locator?.kind === "page");
    const commonPage = pdfPages.length && pdfPages.every(item =>
      item.document_id === pdfPages[0].document_id && item.version === pdfPages[0].version
      && item.locator.number === pdfPages[0].locator.number) ? pdfPages[0] : null;
    const action = showOriginalAction
      ? el("button", { type: "button", class: "secondary", onclick: () => exploreOriginal(commonPage) }, "PDF 원문 값 탐색")
      : null;
    $("research-result").replaceChildren(researchResult(answer, applied, sourceButton, action));
  }

  function citationMarkers(answer, applied, explanations, references, originalMode) {
    const inlineMarkers = new Set([...explanations, ...(originalMode || !applied ? answer.observations ?? [] : [])]
      .map(item => item.marker));
    // Value cards carry their own source buttons (answerBody). Those sources stay in the list below, in the
    // server's order, but are not shown a second time.
    const inCards = !applied && !explanations.length
      ? cardMarkers((answer.facts || []).filter(fact => references.has(fact.marker)), references) : new Set();
    return { inlineMarkers, inCards };
  }

  // Only markers that are actually attached to a fact, observation or explanation count as citations.
  function citedSources(answer, keywordResults, inlineMarkers, inCards) {
    if (answer.status === "insufficient" || keywordResults) return [];
    return answer.sources.filter(item => inCards.has(item.marker) || inlineMarkers.has(item.marker));
  }

  function renderCitations(answer, applied, explanations, references, originalMode, keywordResults) {
    const { inlineMarkers, inCards } = citationMarkers(answer, applied, explanations, references, originalMode);
    if (keywordResults) {
      $("answer-method").hidden = false;
      $("answer-method").querySelector("summary").textContent = "출처와 확인 방식";
      $("answer-method").append($("answer-citations"));
    }
    $("answer-citations").replaceChildren(...answer.sources.filter(item => !inlineMarkers.has(item.marker))
      .map(item => {
        const row = citationButton(item.marker, item);
        row.hidden = inCards.has(item.marker);
        return row;
      }));
    return citedSources(answer, keywordResults, inlineMarkers, inCards);
  }

  function answerContent(body, { question }, answer, { needsRecovery, missingComparison },
    { keywordResults, nothingVerified, related }, archived, applied) {
    const references = new Map(answer.sources.map(source => [source.marker, source]));
    const explanations = (answer.explanations || []).filter(item =>
      references.get(item.marker)?.document_id === item.document_id);
    const notes = (answer.limitations || []).map(limitationText);
    const excerptNotices = new Set(answer.sources.map(item => item.excerpt_notice).filter(Boolean));
    const message = () => [...displayLines(answer.summary || []), ...notes,
      ...(explanations.length ? [] : excerptNotices)].filter(Boolean).join("\n");
    if (applied) {
      renderResearch(answer, applied);
    } else if (explanations.length) {
      const items = explanations.map(item => explanationItem(item, references.get(item.marker)));
      if (message()) items.push(amountView(() => el("p", { class: "note" }, message())));
      body.replaceChildren(...items);
    } else if (related && !answer.summary?.length && answer.limitations?.some(item => item.status === "no_contract_slots")
        && answer.limitations.every(item => !item.description
          && ["no_contract_slots", "semantic_support_unverified"].includes(item.status))) {
      body.replaceChildren(el("p", { class: "related-note" }, "관련 구절만 찾았습니다."));
    } else if (keywordResults) {
      body.replaceChildren(el("p", { class: "keyword-limit" },
        "수치는 확인되지 않았습니다. 원문에서 관련 내용을 확인하세요."));
    } else {
      body.replaceChildren(...answerBody(answer, question, references,
        nothingVerified ? [] : [...excerptNotices], needsRecovery, archived));
      if (!archived && missingComparison && session.hasPriorComparison()) {
        body.append(searchAction("이전 비교 질문 찾기", () => {
          if (!$("history-panel").matches(":popover-open")) $("history-toggle").click();
          $("chat-history-list").querySelector("button")?.focus();
        }));
      }
    }
    const panel = renderCrossCheck(answer.cross_check, answer.sources, openEvidence, opens);
    if (panel) body.append(panel);
    const narrative = narrativeView(answer);
    if (narrative) body.prepend(narrative);
    if (!archived && !applied && answer.question_contract === "document_discovery" && answer.sources.length) {
      body.append(askWithButton(answer.sources));
    }
    const hold = body.querySelector(":scope > .answer-hold");
    if (hold) body.prepend(hold);
    return { references, explanations };
  }

  function renderAnswer(turn, answer, applied, recovery) {
    const heading = headingInfo(answer, turn.question, turn.result, applied);
    const { originalMode, keywordResults, nothingVerified, title } = heading;
    $("answer-section").hidden = false;
    $("answer-section").toggleAttribute("data-related", heading.related);
    $("answer-title").textContent = title;
    $("answer-title").classList.toggle("visually-hidden", title === "답변" && !applied);
    $("answer-citation-hint").hidden = Boolean(originalMode) || !answer.sources.length || nothingVerified;
    const body = $("answer-text");
    const { references, explanations } = answerContent(body, turn, answer, recovery, heading, false, applied);
    const period = body.querySelector(".fact-sentence .fact-period")?.title;
    $("answer-meta").textContent = applied || explanations.length ? "" : [period, contractText(answer)].filter(Boolean).join(" · ");
    $("answer-method").hidden = !$("answer-meta").textContent;
    if (recovery.needsRecovery && !body.childElementCount) $("answer-section").hidden = true;
    return renderCitations(answer, applied, explanations, references, originalMode, keywordResults);
  }

  function previousAnswer(turn, answer, recovery) {
    const heading = headingInfo(answer, turn.question, turn.result);
    const body = el("div", { class: "thread-answer" });
    const { references, explanations } = answerContent(body, turn, answer, recovery, heading, true);
    if (!body.childElementCount && recovery.needsRecovery) return null;
    if (heading.title !== "답변") body.prepend(el("h3", {}, heading.title));
    if (answer.comparison) body.append(switchableComparison(answer.comparison, answer.sources));
    const { inlineMarkers, inCards } = citationMarkers(answer, false, explanations, references);
    const extra = answer.sources.filter(item => !inlineMarkers.has(item.marker) && !inCards.has(item.marker));
    const citations = citedSources(answer, heading.keywordResults, inlineMarkers, inCards);
    return { body, citations, extra, related: heading.related, method: explanations.length ? "" : contractText(answer) };
  }

  function renderComparison(answer, applied) {
    if (!answer?.comparison) return false;
    $("comparison-body").replaceChildren(switchableComparison(answer.comparison, answer.sources,
      applied ? answer.facts : []));
    $("comparison-section").hidden = false;
    if (!applied && answer.comparison.view === "chart") {
      const details = $("answer-text").querySelector(".fact-list, .research-data, .answer-gaps, .excerpt-notice");
      if (details) details.before($("comparison-section"));
      else if (!$("answer-section").hidden) $("answer-text").append($("comparison-section"));
      status($("search-status"), "직전 비교 값으로 그린 그래프입니다.");
      return true;
    }
    return false;
  }

  function renderGeneration(generation, evidence) {
    const answered = generation.status === "generated" && typeof generation.text === "string" && generation.text.trim() !== "";
    if (answered) {
      $("answer-section").hidden = false;
      $("answer-title").textContent = "생성한 답";
      $("answer-title").classList.add("visually-hidden");
      $("answer-model").textContent = generation.model ? `로컬 모델: ${generation.model}` : "";
      $("answer-model").hidden = !generation.model;
      $("answer-text").replaceChildren(amountView(() => el("span", {}, formatAnswerAmounts(generation.text))));
      showAnswerCitations(generation.citations || [], evidence);
    } else {
      $("generation-notice").hidden = false;
      $("generation-notice").textContent = generation.status === "failed"
        ? "답 생성에 실패했습니다. 현재는 검색 근거만 볼 수 있습니다."
        : "현재는 검색 근거만 볼 수 있습니다.";
    }
  }

  // Keep hold reasons first. A comparison can then lead with the summary already supplied by the answer.
  function answerBody(answer, question, references, excerptNotices, hasSearchHelp, archived) {
    const facts = (answer.facts || []).filter(fact => references.has(fact.marker));
    const observations = (answer.observations ?? []).filter(item => item.locator?.observation && references.has(item.marker));
    const limits = answer.limitations || [];
    const holds = limitationLines(answer, limits.filter(item => isHold(answer, item)));
    const gaps = limitationLines(answer, limits.filter(item => !isHold(answer, item)));
    const lines = otherSummaryLines(answer, facts);
    const lead = Boolean(lines.length && (answer.comparison?.view === "chart" || answer.question_contract === "source_comparison"
      || (answer.comparison && answer.calculations?.length)));
    const summary = lines.length ? amountView(() => el("p", {
      class: lead ? "prewrap answer-summary comparison-lead" : "prewrap answer-summary",
    }, displayLines(lines).join("\n"))) : null;
    return [
      limitationBlock(answer.status === "insufficient" ? "보류한 이유" : "질문에서 정해야 할 점", holds, "answer-hold",
        hasSearchHelp ? null : session.guestWorkspace
          ? "검색 범위에 필요한 보고서가 있는지 확인하고, 원문에 쓰인 항목과 기간으로 다시 질문하세요." : NEXT_STEP),
      !archived && !hasSearchHelp && needsQuestionHint(question, answer) ? questionHint() : null,
      lead ? summary : null,
      facts.length ? singleFactView(answer, references, sourceButton) || el("ul", {
        class: "fact-list", "aria-label": "확인된 값",
      }, ...facts.map(fact => factCard(fact, references, sourceButton))) : null,
      observations.length ? el("ul", { class: "research-data", "aria-label": "확인한 원문 표시값" },
        ...observations.map(item => originalValue(item, references, sourceButton))) : null,
      lead ? null : summary,
      limitationBlock("확인하지 못한 점", gaps, "answer-gaps"),
      ...excerptNotices.map(text => el("p", { class: "note excerpt-notice" }, text)),
    ].filter(Boolean);
  }

  function switchableComparison(dataset, references, facts = []) {
    const controls = el("div", { class: "query-modes", role: "group", "aria-label": "비교 결과 보기" });
    const body = el("div", {});
    const buttons = ["table", "chart"].map((view, index) => el("button", {
      class: "secondary", type: "button", onclick: () => render(view),
    }, index ? "그래프로 보기" : "표로 보기"));
    const matchedFacts = new Map(facts.map(fact => [fact.fact_id, fact]));
    const rows = dataset.rows.map(row => {
      const fact = matchedFacts.get(row.fact_id);
      return CLASS_NAMES[fact?.status] ? {
        ...row, scenario: [CLASS_NAMES[fact.status], fact.scenario].filter(Boolean).join(" · "),
      } : row;
    });
    function render(view) {
      buttons[0].setAttribute("aria-pressed", String(view === "table"));
      buttons[1].setAttribute("aria-pressed", String(view === "chart"));
      body.replaceChildren(structuredDatasetView({ ...dataset, rows, view }, references, openEvidence));
    }
    controls.append(...buttons);
    render(dataset.view);
    return el("div", { "data-kind": "structured-comparison" }, controls, body);
  }

  // A citation is only a link to retrieved evidence; it does not verify the sentence that carries it.
  function showAnswerCitations(citations, evidence) {
    $("answer-citations").replaceChildren(...citations.map((cited) => {
      const item = evidence.find((hit) => hit.evidence_id === cited.evidence_id && hit.version === cited.version);
      return item && citationButton(cited.marker, item);
    }).filter(Boolean));
  }

  // Explanatory answer contract: program-filled values and quotes are shown apart from AI connecting text.
  function narrativeView(answer) {
    const narrative = answer.narrative;
    if (answer.narrative_status === "published" && narrative?.paragraphs?.length) {
      const labels = narrative.segment_labels || {};
      const sentence = segment => el("span", {
        class: `narrative-segment segment-${segment.source}`, title: labels[segment.source] || "",
      }, segment.source === "quote" ? segment.text : formatAnswerAmounts(segment.text));
      const paragraphs = narrative.paragraphs.map(paragraph =>
        amountView(() => el("p", { class: "narrative-paragraph" }, ...paragraph.segments.map(sentence))));
      const legend = el("p", { class: "note narrative-legend" },
        `${labels.verified || "확인된 값"}·${labels.quote || "원문 인용"}은 프로그램이 채웠습니다. `
        + `기울인 글은 ${labels.ai || "AI 정리"}입니다. 기울인 글의 뜻이 원문과 맞는지는 프로그램이 확인하지 않았습니다.`);
      return el("section", { class: "narrative", "aria-label": "서술 답" }, ...paragraphs, legend);
    }
    if (answer.narrative_notice && ["withheld", "held"].includes(answer.narrative_status)) {
      return el("p", { class: "note narrative-notice" }, answer.narrative_notice);
    }
    return null;
  }

  function explanationItem(item, source) {
    return el("article", { class: "report-explanation", "data-document": item.document_id },
      el("h3", {}, item.label),
      el("dl", {},
        el("dt", {}, "보고서가 제시한 이유"),
        el("dd", { class: "explanation-reason" }, item.reason),
        el("dt", {}, "적용 조건"),
        el("dd", { class: "explanation-condition" }, item.condition ?? item.condition_note)),
      sourceButton(item.marker, source));
  }

  function sourceButton(marker, item, compact = false) {
    const location = locationLabel(item.locator);
    const open = () => openEvidence(item, focusLines.get(item));
    if (compact) {
      const short = shortLocation(item.locator);
      const text = el("span");
      const button = el("button", { type: "button", class: "link fact-link", "data-icon": "file-text",
        "aria-controls": "viewer-panel", onclick: open }, text, " · " + short);
      viewer.bindCaption(button, item, label => {
        text.textContent = label;
        button.title = `${label} · ${location} 원문 열기`;
        button.setAttribute("aria-label", button.title);
      });
      return opens(button, item);
    }
    const button = el("button", { type: "button", class: "link", onclick: open });
    viewer.bindCaption(button, item, label => { button.textContent = `[${marker}] ${label} · ${location} 원문 열기`; });
    return opens(button, item);
  }

  function citationButton(marker, item) {
    return el("li", {}, sourceButton(marker, item));
  }

  return { renderAnswer, renderComparison, renderGeneration, previousAnswer, citationButton };
}
