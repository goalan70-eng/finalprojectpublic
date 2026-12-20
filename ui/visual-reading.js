import { discardVisualPreview, errorMessage, gradeEra, previewVisualRead } from "./api.js";
import { $, el, locationLabel, status } from "./dom.js";
import { setupLayoutTasks } from "./layout-tasks.js";
import { clearManualRegion, selectImageRegion, selectManualRegion } from "./manual_viewer.js";
import { viewerSource, watchViewer } from "./viewer.js";

// The preview and the consent dialog belong to the page that initiated them.
export function setupVisualReading({
  sources, chatTabs, capabilities, canShareGrade, verifyGrade, openEvidence, runSearch, startRequest,
}) {
  let visualPreviewRequest = null;
  let activeCapture = null;
  const captureButtons = new WeakMap();

  $("visual-index-button")?.addEventListener("click", () => {
    if (!capabilities.canSearch) return;
    const question = $("question").value.trim() || ($("asked-question").querySelector(".question-text")?.textContent || "").trim();
    void runSearch(question || "PDF 시각 근거", { visualMode: true });
  });

  $("visual-deep-button")?.addEventListener("click", () => {
    if (!capabilities.canSearch) return;
    const question = $("question").value.trim() || ($("asked-question").querySelector(".question-text")?.textContent || "").trim();
    if (!question) return status($("search-status"),"질문을 입력하세요.",true);
    void runSearch(question, { visualMode: true, deepMode: true });
  });

  function visualBlockReason(source) {
    if (!source || (capabilities.guestWorkspace && !source.own)) return "이 문서는 AI로 분석할 수 없습니다.";
    if (!capabilities.externalPolicy?.local && !canShareGrade(source.accessGrade)) {
      return "문서 등급에 따라 외부 AI 전송이 차단되었습니다.";
    }
    return "";
  }

  function updateVisualLayoutControls() {
    $("visual-preliminary-button").hidden = !capabilities.canLayout || !capabilities.layoutResults.length;
    $("visual-detailed-button").hidden = !capabilities.canLayout || !capabilities.layoutResults.length;
    const isPage = viewerSource()?.locator?.kind === "page" && !viewerSource().display_only;
    $("visual-layout-actions").hidden = !capabilities.canLayout || !isPage;
    const show = capabilities.canRead && isPage;
    const reason = show ? visualBlockReason(sources.get(sourceIdForItem(viewerSource()))) : "";
    if (activeCapture ? !activeCapture.button.isConnected || captureReason(activeCapture.source)
                      : !show || reason) resetVisualRead();
    $("visual-manual-actions").hidden = !show;
    const pageRead = $("visual-page-read");
    pageRead.hidden = !show || !$("visual-manual-clear").hidden;
    pageRead.disabled = Boolean(reason || visualPreviewRequest);
    for (const button of document.querySelectorAll(".capture-summary-trigger")) {
      const item = captureButtons.get(button);
      if (item) syncCaptureButton(item);
    }
    if (reason || pageRead.title) status($("visual-manual-status"), reason);
    pageRead.title = reason;
    for (const button of document.querySelectorAll(".visual-read-trigger, .visual-direct-select")) {
      button.hidden = !capabilities.canRead;
      button.title = visualBlockReason(sources.get(button.dataset.sourceId));
      button.disabled = Boolean(button.title || visualPreviewRequest);
    }
  }

  const { restoreLayoutTasks, clearLayoutTasks } = setupLayoutTasks({
    available: () => capabilities.canLayout && capabilities.canSearch,
    searchResults: () => capabilities.layoutResults,
    openEvidence,
  });

  function resetVisualRead() {
    if (activeCapture) status(activeCapture.note, "");
    activeCapture = null;
    visualPreviewRequest?.abort();
    visualPreviewRequest = null;
    for (const dialog of [$("visual-read-scope"), $("visual-read-consent")]) {
      if (dialog.open) dialog.close("cancel");
    }
    // A local column marker also works when the image reader is disabled.
    const frame = $("viewer-frame");
    if (!frame?.contentDocument?.querySelector("#manual-region-layer[data-column]")) clearManualRegion(frame);
    $("visual-manual-clear").hidden = true;
    status($("visual-manual-status"), "");
  }

  function captureReason(source, includeBusy = true) {
    if (!capabilities.canRead) return "이미지 인식이 꺼져 있거나 현재 챗봇이 이미지를 지원하지 않습니다.";
    if (!capabilities.canSearch || !capabilities.isCurrent(source)) return "현재 열람할 수 있는 판본인지 확인해 주세요.";
    if (includeBusy && capabilities.busy) return "진행 중인 답변이 끝나면 다시 시도해 주세요.";
    return visualBlockReason(sources.get(sourceIdForItem(source)));
  }

  function syncCaptureButton(item) {
    const reason = captureReason(item.source, false);
    item.button.disabled = Boolean(reason || visualPreviewRequest);
    item.button.title = reason || "이 이미지와 주변 내용을 읽고 핵심을 요약합니다.";
    if (reason || item.blocked) status(item.note, reason);
    item.blocked = Boolean(reason);
  }

  function captureSummaryButton(source, description) {
    const token = source.capture_token || new URL(source.citation_url, location.origin).searchParams.get("capture");
    if (!token) return null;
    const note = el("span", { class: "note", role: "status" });
    const button = el("button", {
      type: "button", class: "secondary capture-summary-trigger",
      "aria-haspopup": "dialog", "aria-controls": "visual-read-consent",
      "aria-label": "챗봇으로 인식 · " + description,
    }, "챗봇으로 인식");
    const selection = { token, source, button, note };
    captureButtons.set(button, selection);
    syncCaptureButton(selection);
    button.addEventListener("click", async () => {
      if (visualPreviewRequest || activeCapture || $("visual-read-consent").open || $("visual-read-scope").open) return;
      const reason = captureReason(source);
      if (reason) return status(note, reason, true);
      activeCapture = selection;
      try {
        await openVisualReadPreview(source, "이 이미지와 주변 내용을 읽고 핵심 정보를 요약해 줘.", null, selection);
      } finally {
        if (activeCapture === selection) activeCapture = null;
      }
    });
    return el("div", { class: "capture-summary-action" }, button, note);
  }

  function visualDialogChoice(dialog) {
    dialog.returnValue = "cancel";
    return new Promise(resolve => {
      dialog.addEventListener("close", () => resolve(dialog.returnValue), { once: true });
      dialog.showModal();
      dialog.scrollTop = 0;
    });
  }

  function canAnalyzePage(source) {
    return capabilities.canRead && !visualPreviewRequest && source?.locator?.kind === "page"
      && !source.display_only && source === viewerSource() && !visualBlockReason(sources.get(sourceIdForItem(source)));
  }

  async function chooseVisualScope(source, draft = $("question").value.trim()) {
    const dialog = $("visual-read-scope");
    if (!canAnalyzePage(source) || dialog.open || $("visual-read-consent").open) return;
    $("visual-scope-page").textContent = `${sources.get(sourceIdForItem(source)).label} · ${source.locator.number}쪽`;
    $("visual-scope-question").value = draft;
    $("visual-scope-note").textContent = capabilities.externalPolicy?.local
      ? "범위를 확인한 뒤 로컬 모델로 분석합니다."
      : "다음 단계에서 이미지와 질문을 확인하고 전송을 결정할 수 있습니다.";
    const choice = await visualDialogChoice(dialog);
    const question = $("visual-scope-question").value.trim();
    $("visual-scope-question").value = "";
    $("visual-scope-page").textContent = "";
    if (!canAnalyzePage(source)) return;
    if (choice === "page") return openVisualReadPreview(source, question);
    if (choice !== "region") return;

    // Start on the original image, without a previous citation's highlights.
    const original = new URL(source.citation_url, location.origin);
    const highlights = [...original.searchParams.keys()].filter(key => !["current", "version"].includes(key));
    if (highlights.length) {
      for (const key of highlights) original.searchParams.delete(key);
      const {kind, number, printed_label} = source.locator;
      source = {...source, citation_url: original.pathname + original.search,
        locator: {kind, number, printed_label}, navigation_cell: undefined};
      await openEvidence(source);
      if (!canAnalyzePage(source)) return;
    }
    const frame = $("viewer-frame");
    if (!selectManualRegion(frame, source, bbox => {
      clearManualRegion(frame);
      $("visual-manual-clear").hidden = true;
      void openVisualReadPreview(source, question, bbox);
    }, () => $("visual-manual-clear").click())) {
      status($("visual-manual-status"), "원문이 표시된 뒤 다시 선택하세요.", true);
      return;
    }
    $("visual-page-read").hidden = true;
    $("visual-manual-clear").hidden = false;
    status($("visual-manual-status"), "드래그하거나 두 모서리를 선택하세요. 방향키로 이동하고 Enter로 선택합니다.");
  }

  $("visual-page-read").addEventListener("click", () => void chooseVisualScope(viewerSource()));
  $("visual-manual-clear").addEventListener("click", () => {
    resetVisualRead();
    updateVisualLayoutControls();
    $("visual-page-read").focus();
  });
  watchViewer(resetVisualRead);

  function sourceIdForItem(item) {
    if (item?.source_id && sources.has(item.source_id)) return item.source_id;
    const docId = item?.document_id;
    if (!docId) return null;
    return [...sources.values()].find(s => s.documentId === docId)?.id ?? null;
  }

  function formatBytes(bytes) {
    if (!Number.isFinite(bytes) || bytes < 1024) return `${bytes || 0} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`;
    return `${(bytes / (1024 * 1024)).toFixed(2)} MiB`;
  }

  function renderVisualReadPreviewDialog(preview) {
    const full = preview.regions[0].send_scope === "page";
    const capture = preview.regions[0].send_scope === "capture";
    $("visual-read-consent").querySelector("[value='reselect']").hidden = capture;
    const external = preview.external !== false;
    const recipient = external ? preview.recipient : `로컬 모델 · ${preview.model || "이 PC"}`;
    const target = capture ? "이미지" : full ? "페이지" : "영역";
    $("visual-read-title").textContent = (external ? "전송할 " : "분석할 ") + target + " 확인";
    const content = capture
      ? "아래 이미지" + (preview.excerpt_chars ? ", 주변 문장" : "") + "와 요약 요청만"
      : full ? "페이지 전체 이미지, 문서명, 질문" + (preview.excerpt_chars ? "과 아래 본문" : "") + "을"
        : "선택한 영역의 이미지와 질문만";
    $("visual-read-disclosure").textContent = external
      ? `${content} ${recipient}에 보냅니다.`
      : `${content} 외부 전송 없이 로컬 모델로 분석합니다.`;
    $("visual-read-warning").hidden = !external;
    $("visual-read-question-box").replaceChildren(el("strong", {}, "질문 "), el("span", {}, preview.question));
    $("visual-read-metrics").textContent = [
      recipient, `이미지 ${formatBytes(preview.total_image_bytes)}`,
      preview.excerpt_chars ? `본문 ${preview.excerpt_chars.toLocaleString("ko-KR")}자` : "",
    ].filter(Boolean).join(" · ");
    $("visual-read-previews").replaceChildren(...preview.regions.map(region => {
      const where = locationLabel(region.locator);
      const view = { capture: "선택한 이미지", context: "주변을 포함한 이미지", page: "원문 페이지 전체" }[region.send_scope] || "선택 영역";
      const img = el("img", {
        src: region.preview_data_url,
        width: region.width, height: region.height,
        alt: `${region.label} ${where} ${view} 미리보기`,
      });
      const zoom = el("button", { type: "button", class: "visual-preview-zoom",
        "aria-label": img.alt + " 확대", "aria-pressed": "false", title: "크게 보기" }, img);
      const card = el("figure", { class: "visual-read-crop-card" },
        el("figcaption", {},
          el("strong", {}, region.label),
          ` · ${where} · ${view} · ${region.width}×${region.height}px`),
        zoom);
      zoom.addEventListener("click", () => {
        const enlarged = card.classList.toggle("zoomed");
        zoom.setAttribute("aria-pressed", String(enlarged));
        zoom.title = enlarged ? "원래 크기로 보기" : "크게 보기";
        zoom.scrollIntoView({ block: "nearest" });
      });
      return card;
    }));
    const excerpts = preview.excerpts || [];
    $("visual-read-excerpts-box").hidden = !excerpts.length;
    $("visual-read-excerpts").replaceChildren(...excerpts.map(ex => el("li", {}, ex.text)));
    $("visual-read-approve").textContent = capture ? (external ? "보내고 요약하기" : "로컬에서 요약하기")
      : (external ? "이번 질문에만 보내기" : "로컬에서 분석");
  }

  // Only the full, same-page preview is a coordinate surface. A new crop must be approved again.
  function captureRange(bbox, capture) {
    const dialog = $("visual-read-consent");
    const controls = el("div", { class: "review-actions capture-range", role: "group", "aria-label": "요약 범위" });
    const approve = $("visual-read-approve");
    const full = bbox ? bbox.every((v, i) => v === (i < 2 ? 0 : 1))
      : capture.source.table_review && !capture.source.locator.capture;
    const slide = capture.source.locator.kind === "slide";
    const action = (key, title, onclick) => el("button", { type: "button", class: "link",
      "data-range": key, onclick }, title);
    if (bbox) controls.append(action("original", "처음 캡처로", () => dialog.close("original")));
    if (!full) controls.append(action("full", slide ? "슬라이드 전체 보기 · 영역 선택" : "페이지 전체 보기 · 영역 선택",
      () => dialog.close("full")));
    if (full) {
      const area = $("visual-read-previews");
      const img = area.querySelector("img");
      const draw = action("draw", "영역 직접 선택", () => {
        if (!img.naturalWidth) return;
        approve.disabled = true;
        const card = img.closest("figure");
        card.classList.add("zoomed");
        img.parentElement.replaceWith(img);
        controls.replaceChildren(el("span", { class: "note" }, "드래그하거나 두 모서리를 선택하세요."),
          action("full", "선택 취소", () => dialog.close("full")));
        selectImageRegion(img, box => {
          capture.box = box.map(v => Number(v.toFixed(6)));
          dialog.close("drawn");
        }, () => dialog.close("full"));
      });
      draw.disabled = !img.naturalWidth;
      img.addEventListener("load", () => { draw.disabled = false; }, { once: true });
      controls.append(draw);
    }
    if (bbox) {
      const title = full ? (slide ? "슬라이드 전체" : "페이지 전체") : "직접 선택한 영역";
      $("visual-read-previews").querySelector("figcaption").append(" · " + title);
    }
    $("visual-read-previews").before(controls);
    return controls;
  }

  async function openVisualReadPreview(source, draft, bbox = null, capture = null) {
    const canAnalyze = () => capture
      ? activeCapture === capture && capture.button.isConnected && !captureReason(source)
      : canAnalyzePage(source);
    if (!canAnalyze()) return;
    const id = sourceIdForItem(source);
    const question = capture && bbox ? "선택한 이미지에서 핵심 정보를 요약해 줘." : draft || (bbox ? "선택한 영역" : "이 페이지") + "의 주요 내용과 수치를 요약해 주세요.";
    const tab = chatTabs.current();
    const era = gradeEra.value;
    const request = new AbortController();
    visualPreviewRequest = request;
    updateVisualLayoutControls();
    const note = capture?.note || $("visual-manual-status");
    status(note, "분석할 내용을 준비하고 있습니다…");
    let preview;
    try {
      preview = await previewVisualRead({
        question, documents: [id],
        regions: [{ source_id: id, evidence_id: source.evidence_id, version: source.version,
          ...(capture ? { scope: "capture", capture_token: capture.token, ...(bbox ? { view_bbox: bbox } : {}) }
            : bbox ? { scope: "region", bbox } : { scope: "page" }) }],
      }); // Even after leaving the tab, collect the preview ID so it can be discarded.
    } catch (error) {
      if (!request.signal.aborted) status(note, errorMessage(error), true);
      return;
    } finally {
      if (visualPreviewRequest === request) {
        visualPreviewRequest = null;
        updateVisualLayoutControls();
      }
    }
    const current = () => !request.signal.aborted && tab === chatTabs.current()
      && era === gradeEra.value && canAnalyze();
    const discard = () => discardVisualPreview(preview.preview_id).catch(() => {
      if (current()) status(note, "미리보기 삭제를 확인하지 못했습니다. 이미지는 전송하지 않았습니다.", true);
    });
    if (!current()) return discard();
    if (!preview.can_send || (preview.external !== false && !preview.recipient)) {
      status(note, "현재 연결된 AI로는 이미지를 분석할 수 없습니다.", true);
      void verifyGrade();
      return discard();
    }
    const matches = capture
      ? preview.documents.length === 1 && preview.documents[0] === id && preview.question === question
        && preview.regions.length >= 1 && preview.regions.length <= 2
        && (!bbox || (preview.regions.length === 1 && !preview.excerpt_chars
          && bbox.every((n, i) => n === preview.regions[0].bbox[i])))
        && preview.regions.every((r, i) => r.send_scope === (i ? "context" : "capture")
          && r.evidence_id === source.evidence_id && r.version === source.version
          && r.locator.kind === source.locator.kind && r.locator.number === source.locator.number)
      : preview.regions.length === 1 && preview.regions[0].send_scope === (bbox ? "region" : "page")
        && !(bbox && preview.excerpt_chars);
    if (!matches) {
      void discard();
      return status(note, "선택한 범위와 분석할 내용이 일치하지 않습니다. 다시 선택하세요.", true);
    }
    status(note, "");
    renderVisualReadPreviewDialog(preview);
    const controls = capture && ["page", "slide"].includes(source.locator.kind) ? captureRange(bbox, capture) : null;
    const choice = await visualDialogChoice($("visual-read-consent"));
    controls?.remove();
    $("visual-read-approve").disabled = false;
    $("visual-read-previews").replaceChildren();
    $("visual-read-excerpts").replaceChildren();
    $("visual-read-question-box").replaceChildren();
    if (choice !== "send" || !current()) void discard();
    if (!current()) return;
    if (controls && ["full", "original", "drawn"].includes(choice)) {
      const box = choice === "full" ? [0, 0, 1, 1] : choice === "drawn" ? capture.box : null;
      return openVisualReadPreview(source, draft, box, capture);
    }
    if (capture && choice !== "send") capture.button.focus({ preventScroll: true });
    if (!capture && choice === "reselect") return chooseVisualScope(source, draft);
    if (choice !== "send") return;
    if (capture) activeCapture = null;
    return startRequest({
      fromButton: Boolean(capture),
      question: preview.question,
      scope: preview.documents,
      sharedIds: preview.documents,
      shareWith: capabilities.guestWorkspace ? preview.provider : null,
      readerMode: true,
      context: false,
      limit: Number($("limit").value),
      visualRead: { preview_id: preview.preview_id, confirmed: true },
    });
  }

  return {
    captureSummaryButton, chooseVisualScope, clearLayoutTasks, resetVisualRead, restoreLayoutTasks, sourceIdForItem,
    updateVisualLayoutControls, visualBlockReason,
  };
}
