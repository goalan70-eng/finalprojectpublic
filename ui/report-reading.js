import { renderCrossCheck } from "./cross-check.js";
import { aggregateLocations, sourceReview, reviewPrompt, reviewChoices } from "./source-review.js";
import { reviewSearch } from "./review-search.js";
import { pictureNote, readingSummary } from "./answer-view.js";
import { digestDocument, errorMessage } from "./api.js";
import { $, copyAction, el, locationLabel, status } from "./dom.js";
import { READING_FAILURE, extraLookedSources, quoteWarning, readingStatus, setupReadingView } from "./reading-view.js";

export function setupReportReading({
  session, sources, viewer, references, documents, actions, checkSources, syncApprovedSources,
  clearResults, cancelActiveSearch, revealResults, reasonLabel, MAX_DIGEST,
}) {
  const { chatTabs } = session;
  const { titleOf, openReadingQuote, opens, openEvidence, withdrawnDocuments } = viewer;
  const { documentAnswer, documentItems, useQuestionDocuments } = documents;
  const { clarificationOptions, supplementForm, startFreshButton, regenerateAnswer, readingText } = actions;

  // ---- 핵심 정리 (lead request 2026-12-09) --------------------------------------------------------------------------
  // The person picks reports and asks for no question: the AI reads each one in its own request and writes its key
  // points with quotes, which the server checks against the stored text as for an AI answer. Reports go one at a time,
  // so each card fills as it arrives and a new search stops the rest.

  let digesting = null;    // AbortController of the digest run under way

  function clearDigest() {
    digesting?.abort();
    digesting = null;
    references.digest = [];
    $("digest-section").hidden = true;
    $("digest-list").replaceChildren();
    status($("digest-status"), "");
  }

  const { readingEvidence, renderVisualReadResult } = setupReadingView({
    titleOf, openReadingQuote, opens, openEvidence,
  });

  function digestHeading(source) {
    return el("h3", {}, source.label);
  }

  function readingChecks(reading) {
    const flags = reading.checks || [];
    const coverage = flags.find(flag => flag.kind === "partial_index");
    const review = sourceReview(reading);
    return {
      review,
      coverageNote: coverage ? el("p", { class: "notice reading-coverage", role: "status" }, coverage.note) : null,
      checks: flags.filter(flag => flag.kind !== "partial_index" && !(review && flag.note === review.message)),
    };
  }

  function digestBody(source, reading) {
    const quotes = reading.quotes || [];
    const looked = extraLookedSources(quotes, reading.looked_sources || []);
    const refs = [...quotes, ...(reading.looked_sources || [])];
    const { checks, coverageNote, review } = readingChecks(reading);
    const comparison = renderCrossCheck(reading.cross_check, quotes, openReadingQuote, opens);
    return [
      digestHeading(source),
      coverageNote || (review?.hold ? null : readingStatus(reading.status)),
      reviewPrompt(review, comparison, viewer),
      reading.status === "failed"
        ? el("p", { class: "error" }, "정리하지 못했습니다. "
          + (READING_FAILURE[reading.reason] || (reading.reason ? `(사유: ${reasonLabel(reading.reason)})` : "")))
        : readingSummary(reading.summary, true),
      checks.length ? el("details", { class: "answer-gaps reading-checks" },
        el("summary", {}, `프로그램 점검에서 남은 문제 ${checks.length}건`),
        el("ul", {}, ...checks.map(flag => el("li", {}, readableNote(flag.note, refs))))) : null,
      comparison, readingEvidence(quotes, looked),
      !review?.picture && pictureNote(reading) ? el("p", { class: "note picture-note" }, pictureNote(reading)) : null,
    ].filter(Boolean);
  }

  async function runDigest(ids) {
    const note = $("search-status");
    if (!session.readerAttached) {
      return status(note, "핵심 정리를 하려면 AI를 연결하세요.", true);
    }
    const wanted = [...new Set(ids)].filter(id => sources.has(id));
    const chosen = wanted.slice(0, MAX_DIGEST);
    if (!chosen.length) return status(note, "정리할 보고서를 먼저 고르세요.", true);
    cancelActiveSearch();
    clearResults();
    const controller = new AbortController();
    digesting = controller;
    // Title and document as they were when pressed: the source list may be read again (and a report leave it) meanwhile.
    const picked = new Map(chosen.map(id => [id, { label: sources.get(id).label, documentId: sources.get(id).documentId }]));
    const cards = new Map(chosen.map(id => {
      const source = picked.get(id);
      const card = el("li", { class: "digest-card", "data-document": source.documentId || "" },
        digestHeading(source), el("p", { class: "note" }, "차례를 기다리는 중입니다."));
      return [id, card];
    }));
    $("digest-list").replaceChildren(...cards.values());
    $("digest-section").hidden = false;
    revealResults(true);
    const cut = wanted.length > chosen.length ? ` 한 번에 ${MAX_DIGEST}건까지라 ${wanted.length - chosen.length}건은 뺐습니다.` : "";
    status(note, `고른 보고서 ${chosen.length}건을 차례로 정리합니다.${cut}`);
    let done = 0;      // reports whose turn has passed (written, failed or skipped)
    let failed = 0;
    let skipped = 0;
    try {
      for (const id of chosen) {
        if (controller.signal.aborted) return;
        const source = picked.get(id);
        const card = cards.get(id);
        // A report withdrawn or no longer listed since the press keeps the notice drop() left on its card.
        if (!sources.has(id) || withdrawnDocuments.has(source.documentId)) {
          if (!card.querySelector(".error")) {
            card.replaceChildren(digestHeading(source), el("p", { class: "error" }, "지금은 읽을 수 없는 보고서라 정리하지 않았습니다."));
          }
          skipped += 1;
          done += 1;
          continue;
        }
        status($("digest-status"), `${done + 1}/${chosen.length}건째 정리 중입니다… 건마다 수십 초 걸릴 수 있습니다.`);
        card.replaceChildren(digestHeading(source), el("p", { class: "note" }, "원문을 읽고 있습니다…"));
        try {
          const result = await digestDocument(id, controller.signal);
          if (controller.signal.aborted) return;
          const read = result.reading;
          references.digest.push(...[...(read.quotes || []), ...(read.looked_sources || [])]
            .filter(item => item.document_id && item.version));
          card.replaceChildren(...digestBody(source, read));
          // A page that changed while the AI read is cleared by the check (drop), as for an AI answer.
          await checkSources(controller.signal);
        } catch (error) {
          if (controller.signal.aborted) return;
          card.replaceChildren(digestHeading(source), el("p", { class: "error" }, `정리하지 못했습니다: ${errorMessage(error)}`));
          failed += 1;
          if (error.code === "reader_unavailable") {
            status(note, "AI 연결이 끊겨 정리를 멈췄습니다. 다시 연결해 주세요.", true);
            return;
          }
          if (error.code === "not_found_or_denied" || error.httpStatus === 409) void syncApprovedSources(undefined, true);
        }
        done += 1;
      }
    } finally {
      if (digesting === controller) {
        digesting = null;
        const written = done - failed - skipped;
        const missed = [failed ? `${failed}건은 정리하지 못했습니다` : "", skipped ? `${skipped}건은 읽을 수 없어 건너뛰었습니다` : ""]
          .filter(Boolean).join(", ");
        const finished = (done === chosen.length ? `${chosen.length}건 중 ${written}건을 정리했습니다.`
          : `${chosen.length}건 중 ${written}건을 정리하고 멈췄습니다.`) + (missed ? ` (${missed}.)` : "");
        status($("digest-status"), finished);
        if (!note.classList.contains("error")) status(note, finished + cut);
      }
    }
  }

  // 이 자료들 핵심 정리: under a document list, for its reports that can be chosen now.
  function digestButton(items) {
    return el("button", { type: "button", class: "secondary digest-documents", onclick: () =>
      void runDigest(items.map(item => item.source_id).filter(Boolean)) }, "이 자료들 핵심 정리");
  }

  function showReading(reading, repeat, remembered = false) {
    references.quoted = [];
    references.served = [];
    references.review = [];
    $("reading-section").hidden = !reading;
    if (!reading) return $("reading-body").replaceChildren();
    const { quoted, served, listing, left, similarListing } = readingDetails(reading);
    references.quoted = quoted;
    references.served = served;
    $("reading-body").replaceChildren(...readingContent(reading, { repeat, listing, left, similarListing, remembered }));
  }

  function readingDetails(reading) {
    const quotes = reading.quotes || [];
    const lookedSources = reading.looked_sources || [];
    const visualObs = reading.visual_read?.observations || [];
    const listing = reading.status === "documents" ? documentItems(reading.documents) : [];
    const similarListing = reading.status === "hold" && Array.isArray(reading.similar_documents)
      ? documentItems(reading.similar_documents) : [];
    const left = reading.status === "documents" ? documentItems(reading.excluded) : [];
    const quoted = [...quotes, ...lookedSources, ...visualObs, ...(reading.review_candidates || []),
      ...listing.flatMap(item => item.pages), ...similarListing.flatMap(item => item.pages)]
      .filter(item => item.document_id && item.version);
    // The answer may rest on a report it read without quoting (2026-12-08): the server names every report whose text or
    // picture the AI was given, and the answer is cleared when one of them is withdrawn or revised. A document list also
    // names the reports it left out, so those count too.
    const served = [...new Set([...(reading.served_documents || []), ...left.map(item => item.document_id)])]
      .filter(id => !quoted.some(item => item.document_id === id))
      .map(id => ({ document_id: id, version: session.versions?.get(id)?.version }));
    return { quoted, served, listing, left, similarListing };
  }

  function scopePrompt(review, comparison, reading, repeat) {
    const note = reviewPrompt(review, comparison, viewer);
    if (!review?.aggregate || !repeat) return note;
    const prior = chatTabs.current().turns.find(t => t.result?.turn_id === repeat.context);
    const locations = aggregateLocations(prior?.result.reading?.quotes || [], reading.quotes || []);
    const controls = el("div", { class: "review-actions", role: "group", "aria-label": "집계 기준으로 질문 수정" });
    locations.forEach((pages, index) => {
      if (!pages) return;
      const label = index ? "이번 답변" : "앞 답변";
      const where = pages.length <= 18 ? " " + pages : "";
      controls.append(el("button", { type: "button", class: "link", "data-basis": index ? "current" : "previous",
        title: pages + "의 집계 기준으로 질문을 수정합니다.",
        onclick: () => actions.editBasis(reading, pages) }, label + where + " 기준으로 질문 수정"));
    });
    if (controls.childElementCount) note.append(controls);
    return note;
  }

  function readingContent(reading, { repeat, listing, left, similarListing = [], archived = false, remembered = false }) {
    const quotes = reading.quotes || [];
    const lookedSources = reading.looked_sources || [];
    const extraLooked = extraLookedSources(quotes, lookedSources);
    const allRefs = [...quotes, ...lookedSources];
    const { checks, coverageNote, review } = readingChecks(reading);
    const visualView = reading.status !== "failed" && reading.visual_read && Array.isArray(reading.visual_read.observations)
      ? renderVisualReadResult(reading.visual_read, lookedSources[0]) : null;
    const capture = visualView && reading.visual_read.mode === "capture_summary";
    const citations = capture ? null : readingEvidence(quotes, extraLooked);
    const search = archived ? null : reviewSearch(reading, repeat, session, viewer, checkSources, references);
    const choices = reviewChoices(reading, viewer, archived ? null : useQuestionDocuments, search?.forPage);
    const comparison = renderCrossCheck(reading.cross_check, quotes, openReadingQuote, opens);
    const localOnly = !(session.guestWorkspace ? session.guestChat : session.readerAttached);
    return [
      coverageNote || (capture || review?.hold || reading.clarification ? null : readingStatus(reading.status)),
      scopePrompt(review, comparison, reading, archived ? null : repeat),
      visualView ? choices : null,
      reading.status === "failed"
        ? el("p", { class: "error" },
          (reading.failure_notice || reading.summary
            || ("AI 답변을 만들지 못했습니다. " + (READING_FAILURE[reading.reason] || (reading.reason ? `(사유: ${reasonLabel(reading.reason)})` : ""))))
          + (session.guestChat ? "" : " ‘보고서 검색’ 탭으로 근거를 찾아볼 수 있습니다."))
        : visualView || readingSummary(reading.summary),
      !archived && reading.status === "candidates" && repeat && !repeat.textOnly && !(localOnly && globalThis.AkashaStatic)
        ? el("button", { type: "button", class: "link read-question-text",
          title: localOnly ? "AI에 보내지 않고 같은 질문으로 문서 본문을 검색합니다."
            : "같은 질문에 문서 본문으로 답합니다. 이미지는 보내지 않습니다.",
          onclick: () => void actions.readText(repeat, { localOnly }) },
          localOnly ? "본문에서 다시 검색" : "본문에서도 답 찾기") : null,
      !archived && capture && remembered && reading.visual_read.summary
        ? el("button", { type: "button", class: "link continue-summary",
          onclick: () => actions.continueSummary(reading) }, "이 요약으로 이어서 질문") : null,
      visualView ? null : choices,
      search?.details ?? null,
      reading.calculated && !visualView ? el("p", { class: "note" }, "AI가 인용한 원문 수치를 바탕으로 프로그램이 계산했습니다.") : null,
      !archived && reading.status === "documents" && !session.guestWorkspace ? documentAnswer(listing, left, reading.excluded_counts) : null,
      similarListing.length ? el("details", { class: "answer-gaps similar-documents" },
        el("summary", {}, `유사 참고 자료 ${similarListing.length}건 (자동 질문 범위에 포함되지 않음)`),
        documentAnswer(similarListing, [], {})) : null,
      !archived && reading.status === "clarify" ? (reading.clarification && repeat?.shareWith
        ? clarificationOptions(reading.clarification) : supplementForm()) : null,
      checks.length ? el("div", { class: "answer-gaps reading-checks" },
        el("h3", {}, "프로그램 점검에서 남은 문제"),
        el("ul", {}, ...checks.map(flag => el("li", {}, readableNote(flag.note, allRefs))))) : null,
      !review?.picture && pictureNote(reading) ? el("p", { class: reading.unmatched_numbers?.length ? "note picture-note unmatched" : "note picture-note" },
        pictureNote(reading)) : null,
      comparison,
      archived && citations ? el("details", { class: "thread-sources" },
        el("summary", {}, citations.querySelector(".reading-counts").textContent),
        citations.querySelector(".reading-evidence")) : citations,
      !archived && (reading.status !== "failed" || repeat) ? copyControls(reading, repeat) : null,
    ].filter(Boolean);
  }

  function citedIds(reading) {
    const ids = new Map(session.offered.map(source => [source.documentId, source.id]));
    const refs = [...(reading.quotes || []).filter(item => !quoteWarning(item)), ...(reading.looked_sources || [])];
    const documents = new Set(refs.filter(item => item.citation_url && item.document_id).map(item => item.document_id));
    return [...documents].map(id => ids.get(id));
  }

  function readingMenu(reading) {
    const menu = el("div", { class: "reading-menu", id: "reading-menu", popover: "auto", role: "group", "aria-label": "답변 작업" });
    if (reading.earlier) menu.append(startFreshButton());
    if (!menu.childElementCount) return [];
    const more = el("button", { type: "button", class: "secondary icon-button chat-action reading-more",
      "data-icon": "ak-more", "aria-label": "더보기", popovertarget: menu.id });
    menu.addEventListener("click", event => {
      if (event.target.closest("button")) menu.hidePopover();
    });
    return [more, menu];
  }

  function copyControls(reading, repeat) {
    const failed = reading.status === "failed";
    const regenerate = repeat ? el("button", { type: "button", class: "secondary icon-button chat-action regenerate",
      "data-icon": "rotate-ccw", "aria-label": "답변 다시 생성",
      onclick: () => void regenerateAnswer(repeat) }) : null;
    if (regenerate) regenerate.disabled = Boolean(chatTabs.current().pending?.reviewing);
    return el("div", { class: "copy-row" },
      failed ? null : copyAction("copy-reading", "답과 출처 복사", () => readingText(reading)),
      regenerate,
      !failed && reading.status !== "documents" && citedIds(reading).length
        ? el("button", { type: "button", class: "secondary icon-button chat-action use-citations",
          "data-icon": "ak-follow-up", "aria-label": "출처 문서로 추가 질문", title: "출처 문서로 추가 질문",
          onclick: () => useQuestionDocuments(citedIds(reading)) }) : null,
      ...(failed ? [] : readingMenu(reading)));
  }

  // Check notes name pages by the request's own tags (D009:p2), which mean nothing outside the request:
  // the report name and page of a quote replace its tag; any other tag keeps only its page.
  function readableNote(note, quotes) {
    let text = String(note ?? "");
    for (const quote of quotes) {
      if (quote.ref && quote.locator) {
        text = text.replaceAll(quote.ref, `‘${quote.label || titleOf(quote) || "보고서"}’ ${locationLabel(quote.locator)}`);
      }
    }
    return text.replace(/\bD\d{3}:p(\d+(?:-\d+)?)/g, "보고서 $1쪽");
  }

  return { clearDigest, runDigest, digestHeading, digestButton, showReading, readingDetails, readingContent, readableNote };
}
