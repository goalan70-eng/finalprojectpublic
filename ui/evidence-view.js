import { mostlyMasked } from "./answer-view.js";
import { $, el, locationLabel, shortLocation } from "./dom.js";
import { quoteWarning } from "./reading-view.js";
import { reviewChoices } from "./source-review.js";
import { closeViewerOnEscape, dismissViewer, openReport, openSource, setViewerTitle, stepOriginalHistory, viewerSource, watchViewer } from "./viewer.js";

// Keep citation identity and focus restoration together, including history navigation.
export function setupEvidenceView({
  sources, titleOf, analysisPanel, library, visual, canInspectPlacement, withdraw,
}) {
  const { chooseVisualScope, sourceIdForItem, updateVisualLayoutControls, visualBlockReason } = visual;
  const captions = new WeakMap();
  function bindCaption(node, item, paint) {
    const update = () => paint(titleOf(item));
    node.setAttribute("data-document-caption", "");
    captions.set(node, update);
    update();
    return node;
  }
  function refreshCaptions() {
    for (const node of document.querySelectorAll("[data-document-caption]")) captions.get(node)?.();
  }

  function excerpt(text, question, cited = "") {
    const lines = String(text).trim().split("\n");
    const terms = question.toLowerCase().match(/[\p{L}\p{N}]{2,}/gu) || [];
    const found = cited ? lines.findIndex(line => line.trim() === cited) : -1;
    const anchor = found >= 0 ? found : Math.max(0, lines.findIndex(line => {
      const lower = line.toLowerCase();
      return terms.some(term => lower.includes(term));
    }));
    let first = anchor;
    let last = anchor + 1;
    let length = lines[anchor].length;
    let leading = 0;
    // Keep the matching line whole so a number never loses its subject at the edge of a card.
    while (first > 0 && leading + lines[first - 1].length + 1 <= 80 &&
           length + lines[first - 1].length + 1 <= 320) {
      const step = lines[--first].length + 1;
      leading += step;
      length += step;
    }
    while (last < lines.length && length + lines[last].length + 1 <= 320) {
      length += lines[last++].length + 1;
    }
    const visible = lines.slice(first, last);
    if (first > 0) visible.unshift("…");
    if (last < lines.length) visible.push("…");
    return visible.join("\n");
  }

  // In one column the "원문 확인" panel lies below the whole answer.
  const stacked = () => window.matchMedia("(max-width: 760px)").matches;

  function viewerToTop() {
    const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    $("viewer-panel").scrollIntoView({ block: "start", behavior: reduced ? "auto" : "smooth" });
  }

  // Brings the "원문 확인" panel into view for an opening and remembers what was pressed, so closing can go back
  // to it. Side by side the panel is already there. In one column it is brought to the top of the screen, and the
  // pressed place does not travel (it would fly off the screen).
  function towardViewer() {
    if (pressed?.isConnected && !pressed.closest(".viewer")) openedBy = pressed;
    if (stacked()) {
      viewerToTop();
      return null;
    }
    $("viewer-title").scrollIntoView({ block: "nearest" });
    return pressedPlace();
  }

  // Once the original is shown: in one column the panel has grown since it was brought up, and the preview moving
  // to the cited place can take the page with it, so the panel is put at the top again.
  function viewerOpened(outcome, countReference = false) {
    if (outcome !== "opened") return;
    if (stacked()) viewerToTop();
    if (!countReference) return;
    const documentId = viewerSource()?.document_id;
    const source = documentId && [...sources.values()].find(item => item.documentId === documentId);
    if (!source) return;
    source.referenceCount = (source.referenceCount ?? 0) + 1;
    if (library.sortKey === "references") library.render();
  }

  async function openListedReport(id, title, opener, resume = null) {
    openedFrom = null;
    openedBy = opener;
    const source = sources.get(id);
    const opening = openReport(id, title, bookmark => {
      const next = sources.get(id);
      if (next?.state === "ready") void openListedReport(id, next.label, viewerOpener(), bookmark);
      else $("viewer-library")?.click();
    }, resume);
    if (source && (source.needsAiAnalysis || source.aiAnalysis)) {
      void analysisPanel.sync(id);
    } else {
      analysisPanel.hide();
    }
    if (stacked()) viewerToTop();
    const outcome = await opening;
    if (outcome === "superseded") return;
    viewerOpened(outcome, true);
    if (source && (source.needsAiAnalysis || source.aiAnalysis)) {
      if ($("viewer-close")) $("viewer-close").hidden = false;
      if (!$("viewer-title").textContent) setViewerTitle(title || source.label || "");
    }
  }

  async function openReadingQuote(quote) {
    openedFrom = quote;
    const focus = quote.excerpt || !quoteWarning(quote) ? quote.context?.focus || quote.excerpt || quote.text : "";
    const outcome = await openSource(quote, quote.label || titleOf(quote), towardViewer(), focus, () => openReadingQuote(quote));
    viewerOpened(outcome, true);
    if (outcome === "denied") withdraw(quote.document_id);
  }

  // ---- The citation the viewer is showing ---------------------------------------

  // Buttons that open an original are kept here with the source they open. While the viewer shows a source,
  // every button for that citation and its evidence card carry aria-current="true" (styles.css draws it), so
  // the answer, the evidence and the original read as one thread. Closing the viewer, or an opening that
  // fails, clears the marks. `openedFrom` is what was pressed: the viewer may go on to show the same citation
  // without its cell (wholeLocation in viewer.js), and that is still the citation that was pressed.
  const opened = new WeakMap();
  let openedFrom = null;

  const sameCitation = (a, b) => Boolean(a && b) && (a === b
    || (a.evidence_id === b.evidence_id && a.version === b.version && a.citation_url === b.citation_url));

  function setCurrent(node, on) {
    if (on) node.setAttribute("aria-current", "true");
    else node.removeAttribute("aria-current");
  }

  const shownCitation = () => (viewerSource() ? openedFrom : null);

  // The button being pressed right now (cleared once the press has been handled), so an opening can start
  // from it: a citation button itself, or the place label of the evidence card whose "원문 열기" was pressed.
  let pressed = null;
  let openedBy = null;    // the button that opened the original now shown; the close button returns to it
  // Search and sorting can replace a row while the viewer is still opening.
  function viewerOpener() {
    const key = openedBy?.dataset.focusKey;
    if (!key || openedBy.isConnected) return openedBy;
    return $("register-list").querySelector(`[data-focus-key="${CSS.escape(key)}"]`);
  }

  document.addEventListener("click", (event) => {
    pressed = event.target instanceof Element ? event.target.closest("button") : null;
    setTimeout(() => { pressed = null; }, 0);
  }, { capture: true });

  function pressedPlace() {
    if (!pressed?.isConnected) return null;
    if (pressed.matches("[data-opens]")) return pressed;
    return pressed.closest(".evidence-group .evidence > li")?.querySelector(".location") ?? null;
  }

  // Registers a button as the way to `item`. A button drawn while its citation is already open starts marked.
  function opens(button, item) {
    opened.set(button, item);
    button.setAttribute("data-opens", "");
    setCurrent(button, sameCitation(item, shownCitation()));
    return button;
  }

  watchViewer((source, fromHistory) => {
    if (!source) {
      library.mark(null);
      if (!analysisPanel.sourceId) analysisPanel.hide();
    } else {
      const matched = [...sources.values()].find(item => item.documentId === source.document_id);
      if (matched && (matched.needsAiAnalysis || matched.aiAnalysis)) {
        if (analysisPanel.sourceId !== matched.id) void analysisPanel.sync(matched.id);
      } else {
        analysisPanel.hide();
      }
    }
    if (fromHistory) {
      openedFrom = source;
      openedBy = [...document.querySelectorAll("[data-opens]")]
        .find((button) => sameCitation(opened.get(button), source)) ?? null;
    }
    updateVisualLayoutControls();
    const shown = shownCitation();
    for (const button of document.querySelectorAll("[data-opens]")) setCurrent(button, sameCitation(opened.get(button), shown));
    for (const card of document.querySelectorAll(".evidence-group .evidence > li")) {
      setCurrent(card, Boolean(shown) && card.dataset.evidence === shown.evidence_id);
    }
  });

  // ---- Evidence and sources ---------------------------------------------------

  // A table page read as flat text arrives with its numbers hidden ("…"); shown as is it reads as noise.
  // Such an excerpt is folded (still one click away), and the card's "원문 열기" stays the way to the values.
  function excerptView(text) {
    const body = el("p", { class: "excerpt" }, text);
    if (!mostlyMasked(text)) return body;
    return el("details", { class: "excerpt-folded" },
      el("summary", {}, "표·수치 위주의 위치입니다. 숫자를 가린 본문은 접어 두었습니다. 값은 ‘원문 열기’로 확인하세요."), body);
  }

  function visualReadButton(item) {
    if (!visual.available) return null;
    const id = sourceIdForItem(item);
    const reason = visualBlockReason(sources.get(id));
    return el("button", {
      type: "button", class: "secondary visual-read-trigger", "data-source-id": id,
      "aria-haspopup": "dialog", "aria-controls": "visual-read-scope",
      ...(reason ? { disabled: "", title: reason } : {}),
      onclick: async () => {
        await openEvidence(item);
        await chooseVisualScope(item);
      },
    }, "AI로 이 페이지 분석");
  }

  function visualEvidenceCard(item) {
    const page = locationLabel(item.locator);
    const captures = item.thumbnail_url ? reviewChoices({ status: "candidates", review_candidates: [item] },
      { openEvidence, opens, titleOf, captureSummaryButton: visual.captureSummaryButton, compact: true }) : null;
    if (item.visual_target && ["contextual_relevance","confirmed_relevance","uncertain"].includes(item.match_status)) {
      const located = {...item, citation_url:item.visual_target};
      let disclosure = "문맥으로 찾은 후보 · 강조된 영역의 내용은 원문에서 확인하세요.";
      if (item.match_status === "uncertain") {
        disclosure = item.visual_review
          ? "확인 필요 · 관련성과 영역을 원문 전체 쪽에서 확인하세요."
          : "확인 필요 · 질문과 관련 있는지 원문에서 확인하세요.";
      } else if (item.visual_association_review) {
        disclosure = "확인 필요 · 문맥과 연결할 영역이 불확실해 원문 전체 쪽을 엽니다.";
      } else if (item.visual_review) {
        disclosure = "확인 필요 · 영역 경계가 불확실해 원문 전체 쪽을 엽니다.";
      } else if (item.match_status === "confirmed_relevance") {
        disclosure = "검색 문맥이 질문과 일치합니다. 시각 자료의 내용은 원문에서 확인하세요.";
      }
      if (item.analysis_policy === "local-pdf-context-v1") {
        disclosure = item.visual_review ? "이미지에서 읽은 글자로 찾은 쪽입니다. 원문을 확인하세요."
          : "자동으로 찾은 영역입니다. 붉은 테두리와 수치를 원문에서 확인하세요.";
      }
      const appearance = item.visual_match_source === "appearance";
      if (appearance) {
        disclosure = "모양이나 색상이 비슷한 후보입니다. 질문과 관련된 자료인지 원문에서 확인하세요.";
      }
      const sourceLabels = {caption:"캡션",heading:"제목",body:"본문",ocr:"이미지에서 읽은 글자"};
      // Keep the full source text available in the disclosure, including truncated titles.
      const parts = item.visual_context || [];
      const caption = parts.find(part => part.kind === "caption" && part.source === "native" &&
        part.page === item.locator?.number && typeof part.text === "string" && part.text.trim());
      const title = Array.from(caption?.text.trim().replace(/\s+/gu, " ") || "");
      const preview = title.length ? el("p", {class:"excerpt"}, el("strong", {}, "캡션"), " · ",
        title.length > 140 ? title.slice(0, 139).join("") + "…" : title.join("")) : null;
      const note = item.visual_reference_note;
      const mention = !appearance && note?.source === "native" && note.page === item.locator?.number &&
        typeof note.text === "string" && note.text.trim() && Array.isArray(note.terms) && note.terms.length
        ? el("details", {class:"visual-reference-note"},
            el("summary", {}, "같은 번호를 언급한 본문 확인"),
            el("p", {class:"note"}, "질문과 겹치는 단어 · " + note.terms.join(", ")),
            el("p", {class:"excerpt"}, note.text),
            el("p", {class:"note"}, "같은 쪽의 본문 일부입니다. 그림이나 표와의 관계는 원문에서 확인하세요."))
        : null;
      const context = parts.filter(part => part !== caption || title.length > 140).map(part =>
        el("li", {}, el("strong", {}, sourceLabels[part.kind] || "문맥"), " · " + part.text));
      return el("li", {"data-evidence":item.evidence_id,"data-document":item.document_id,"data-rank":String(item.rank)},
        el("h3", {}, item.label), el("p", {class:"location"}, [page, ...item.visual_labels].join(" · ")),
        preview, captures,
        el("p", {class:"note"}, disclosure),
        mention,
        context.length ? el("details", {}, el("summary", {}, appearance ? "그림 주변의 글" : "검색에 사용한 문맥"), el("ul", {}, ...context)) : null,
        el("div", { class: "row" },
          captures ? null : opens(el("button", {type:"button",class:"secondary open-source",onclick:() => openEvidence(located)},
            "시각 근거 보기"),located),
          visualReadButton(located)));
    }
    const statusText = el("p", {class:"note",role:"status"}, item.visual_review ? "검토 필요 · 원문에서 확인하세요."
      : item.visual_locations.length ? "위치 확인" : "원문 전체 쪽에서 확인");
    const controls = el("div", {class:"row"},
      opens(el("button", {type:"button",class:"secondary open-source",onclick:() => openEvidence(item)}, "전체 쪽 열기"),item),
      ...item.visual_locations.map((area,index) => {
        const located = {...item,citation_url:area.citation_url};
        const label = area.label + (item.visual_locations.length > 1 ? ` ${index+1}` : "") + " 위치 열기";
        return opens(el("button", {type:"button",class:"secondary open-source",onclick:() => openEvidence(located)},label),located);
      }),
      visualReadButton(item));
    if (canInspectPlacement() && typeof item.visual_placement === "string") {
      const change = el("select", {"aria-label":`${item.label} ${page} 검토 상태`},
        new Option("자동 판정", "auto"),new Option("원문 확인함", "show"),new Option("검토 필요", "review"));
      change.value = item.visual_placement;
      change.addEventListener("change", async () => {
        change.disabled = true;
        try {
          const reply = await fetch("/api/v1/research/visual-index", {method:"POST",body:JSON.stringify({action:"placement",
            source_id:item.source_id,version:item.version,page:item.locator.number,placement:change.value})});
          if (!reply.ok) throw new Error("visual placement unavailable");
          item.visual_placement = (await reply.json()).placement;
          statusText.textContent = "검토 상태를 저장했습니다. 다시 검색하면 반영됩니다.";
        } catch {
          change.value = item.visual_placement;
          statusText.textContent = "검토 상태를 저장하지 못했습니다. 판본과 등급을 확인하세요.";
        } finally { change.disabled = false; }
      });
      controls.append(change);
    }
    return el("li", {"data-evidence":item.evidence_id,"data-document":item.document_id,"data-rank":String(item.rank)},
      el("h3", {}, item.label),el("p", {class:"location"}, [page,...item.visual_labels].join(" · ")),
      statusText,item.text ? excerptView(item.text) : null,captures,controls);
  }

  function passageFor(item, question, line = "") {
    const heading = item.locator?.kind === "section" && shortLocation(item.locator) !== locationLabel(item.locator)
      ? item.locator.heading || item.locator.printed_label : "";
    const passage = excerpt(item.text, question, line);
    const quoted = heading && passage.startsWith(heading + "\n") ? passage.slice(heading.length + 1) : passage;
    return { heading, quoted };
  }

  function copyExcerpt(item, question) {
    const { quoted } = passageFor(item, question);
    return mostlyMasked(quoted) ? "" : quoted;
  }

  function evidenceCard(item, question, line = "", group = null) {
    const location = locationLabel(item.locator);
    const rank = `${item.rank}위`;
    const card = el("li", { "data-evidence": item.evidence_id, "data-document": item.document_id, "data-rank": String(item.rank) });
    let focusText = line;
    const open = el("button", { type: "button", class: "secondary open-source",
      onclick: () => openEvidence(item, focusText) }, "원문 열기");
    if (group) {
      const { cited, compact, markers } = group;
      const short = shortLocation(item.locator);
      const { heading, quoted } = passageFor(item, question, line);
      const label = cited ? el("span", { class: "cited-hit" + (compact ? " visually-hidden" : "") },
        compact ? "인용한 원문 " : `[${cited.marker}] `) : null;
      // Keep neighbouring lines (units and context) unless the metadata already shows that heading.
      // The DOCX preview renders a heading and its paragraph in separate nodes.
      // Only pass a complete, unmasked paragraph to the viewer's unique-match check.
      if (!cited && heading && !/[\r\n…]/u.test(quoted) && item.text?.trim() === heading + "\n" + quoted) {
        focusText = quoted;
      }
      card.className = cited ? "result-passage cited-passage" : "result-passage";
      const caption = el("span", { class: "citation-title" });
      const header = el("h3", {}, label, caption, el("span", { class: "location" }, " · " + short));
      bindCaption(header, item, title => {
        caption.textContent = title;
        header.title = `${title} · ${location}`;
        open.setAttribute("aria-label", `${header.title} 원문 열기`);
      });
      open.setAttribute("aria-controls", "viewer-panel");
      card.append(
        header,
        open,
        excerptView(quoted),
        el("p", { class: "citation-meta" }, markers?.length ? markers.map(id => `[${id}]`).join(" ") + " · " : "",
          heading ? heading + " · " : "", "검색 " + rank));
    } else {
      const header = el("h3");
      bindCaption(header, item, title => { header.textContent = item.score === null ? title : `${rank} · ${title}`; });
      card.append(header, el("p", { class: "location" }, location),
        excerptView(excerpt(item.text, question)), open);
    }
    // Drawn while the viewer still shows its citation (a new question can keep the viewer open).
    const shown = shownCitation();
    setCurrent(card, Boolean(shown) && shown.evidence_id === item.evidence_id);
    return card;
  }

  async function openEvidence(item, line = "") {
    openedFrom = item;
    const excerpt = item.text || item.excerpt;
    const passage = item.observation_kind === "ocr" ? "" : line || (typeof excerpt === "string" ? excerpt.trim() : "");
    const outcome = await openSource(item, titleOf(item), towardViewer(), passage, () => openEvidence(item, line));
    viewerOpened(outcome, true);
    if (outcome === "denied") withdraw(item.document_id);
  }

  for (const [buttonId, direction] of [["viewer-back", -1], ["viewer-forward", 1]]) {
    const button = $(buttonId);
    button.addEventListener("click", async () => {
      const hadFocus = document.activeElement === button || document.activeElement === $("viewer-more");
      const result = await stepOriginalHistory(direction);
      if (result?.outcome === "denied") void withdraw(result.item.document_id);
      viewerOpened(result?.outcome);
      if (hadFocus && [button, document.body].includes(document.activeElement)) {
        ($("viewer-more") || $("viewer-history").querySelector("button:enabled") || $("viewer-toggle")).focus({ preventScroll: true });
      }
    });
  }

  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && (event.target === viewerOpener() || $("viewer-panel").contains(event.target)
        || (event.target === document.body && $("viewer-panel").getClientRects().length)
        || event.target.closest?.(".viewer-history")
        || $("viewer-heading").contains(event.target))) {
      closeViewerOnEscape(event);
    }
  });

  $("viewer-close").addEventListener("click", () => {
    analysisPanel.hide();
    dismissViewer();
    // Back to what was pressed to open it (in one column that is a screen or more above). It may still hold the
    // focus, and focusing it again would not move the page, so it is brought into view by itself.
    const target = viewerOpener();
    openedBy = null;
    // Let the compact layout restore the library before checking opener visibility.
    queueMicrotask(() => {
      if (target?.isConnected && target.getClientRects().length) {
        target.focus({ preventScroll: true });
        target.scrollIntoView({ block: "nearest" });
      } else if (stacked()) {
        $("mobile-nav").querySelector('[aria-current="page"]')?.focus({ preventScroll: true });
      } else {
        $("viewer-toggle").focus({ preventScroll: true });
      }
    });
  });

  return {
    bindCaption, refreshCaptions, copyExcerpt,
    evidenceCard, visualEvidenceCard, excerptView, openEvidence, openListedReport, openReadingQuote,
    opens, setCurrent,
  };
}
