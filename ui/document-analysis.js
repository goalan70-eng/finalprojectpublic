import { analyzeDocumentWithAi, documentAiAnalysis, errorMessage, setScanRecognition } from "./api.js";
import { $, el } from "./dom.js";
import { setupFullOcr } from "./full-ocr.js";

export function setupScanRecognition(refreshSearch, tasks, viewedReport) {
  const toggle = $("settings-ocr");
  const note = $("ocr-note");
  let current;
  let saving = false;
  const syncFull = setupFullOcr(tasks, viewedReport, update);
  function update(state) {
    if (!state || saving || state.revision < (current?.revision ?? 0)) return;
    $("ocr-row").hidden = false;
    toggle.checked = state.enabled && state.available;
    toggle.disabled = !state.available;
    const messages = [];
    if (!state.available) messages.push("서버에 Tesseract와 한국어·영어 인식 파일이 필요합니다.");
    else if (!state.enabled) messages.push("인식을 멈추고 기존 OCR 결과도 검색에서 제외합니다.");
    else {
      messages.push("스캔한 쪽과 큰 이미지의 글자를 자동으로 읽습니다. PDF 전체를 읽으려면 원문 보기의 ⋯ 메뉴를 이용하세요.");
      if (state.busy || state.recognized) messages.push((state.busy ? "인식 중" : "검색 가능") + " · " + state.recognized + "쪽");
      if (state.failed) messages.push("일부 쪽을 읽지 못했습니다.");
      if (state.vector_failed) messages.push("일부 쪽은 키워드로만 찾을 수 있습니다.");
    }
    const message = messages.join(" ");
    if (note.textContent !== message) note.textContent = message;
    const changed = current && (current.enabled !== state.enabled || current.recognized !== state.recognized
      || current.revision !== state.revision);
    current = state;
    syncFull(state);
    if (changed) refreshSearch();
  }
  toggle.addEventListener("change", async () => {
    saving = toggle.disabled = true;
    try {
      const result = await setScanRecognition(toggle.checked);
      saving = false;
      update(result);
    } catch {
      saving = false;
      update(current);
      note.textContent = "설정을 적용하지 못했습니다. 다시 시도해 주세요.";
    }
  });
  return update;
}

export function setupDocumentAnalysis(sources, renderSources) {
  let aiDocAnalysisRequest = null;
  let aiDocAnalysisSourceId = null;
  let aiDocAnalysisRunning = false;

  function hideAiDocAnalysisPanel() {
    aiDocAnalysisRequest?.abort();
    aiDocAnalysisRequest = null;
    aiDocAnalysisSourceId = null;
    aiDocAnalysisRunning = false;
    const panel = $("ai-doc-analysis");
    if (!panel) return;
    panel.hidden = true;
    panel.removeAttribute("data-state");
    panel.replaceChildren();
  }

  function renderAiDocAnalysisPanel(source, payload, { running = false, errorText = "" } = {}) {
    const panel = $("ai-doc-analysis");
    if (!panel) return;
    const analysis = payload?.analysis || null;
    const needsAi = Boolean(payload?.needs_ai_analysis ?? source?.needsAiAnalysis);
    const pageCount = typeof payload?.page_count === "number" ? payload.page_count
      : (typeof analysis?.page_count === "number" ? analysis.page_count : source?.pageCount ?? null);
    const threshold = typeof payload?.large_document_threshold === "number" ? payload.large_document_threshold : 20;
    const isLarge = Boolean(payload?.large_document_warning || (typeof pageCount === "number" && pageCount >= threshold));
    if (!analysis && !needsAi && !running && !errorText) {
      hideAiDocAnalysisPanel();
      return;
    }
    panel.hidden = false;
    panel.dataset.state = analysis ? "preserved" : "needed";
    const children = [];
    const allowed = payload?.analysis_allowed ?? payload?.external_allowed;
    const ready = allowed && payload?.model_available;
    const destination = payload?.external === false
      ? `이 PC의 ${payload.model} 모델로 분석합니다. 외부로 전송하지 않습니다.`
      : `분석을 실행하면 전체 페이지 이미지를 외부 AI(${payload?.model || "연결된 모델"})로 보냅니다.`;

    if (analysis) {
      const pagesNote = `${analysis.analyzed_pages ?? analysis.pages?.length ?? 0}/${analysis.page_count ?? 0}쪽 보존됨`;
      const metaParts = [
        analysis.model ? `모델: ${analysis.model}` : "",
        pagesNote,
        analysis.analyzed_at ? `분석 시각: ${analysis.analyzed_at.replace("T", " ").replace("+00:00", " UTC")}` : "",
        analysis.truncated ? "일부 페이지까지만 분석됨" : "",
      ].filter(Boolean);
      children.push(
        el("div", { class: "ai-doc-analysis-head" },
          el("h3", { id: "ai-doc-analysis-title" }, "AI 전용 문서 분석 결과"),
          el("span", { class: "ai-doc-analysis-badge" }, analysis.provenance_label || "AI 시각 분석 보존본 · 원문 확인 필요")),
        el("p", { class: "ai-doc-analysis-meta" }, metaParts.join(" · ")),
        el("p", { class: "ai-doc-analysis-summary" }, analysis.summary || "요약이 없습니다."),
      );
      const pages = Array.isArray(analysis.pages) ? analysis.pages : [];
      for (const page of pages) {
        const heading = page.heading ? `${page.page_number}쪽 · ${page.heading}` : `${page.page_number}쪽`;
        const bodyParts = [];
        if (Array.isArray(page.key_points) && page.key_points.length) {
          bodyParts.push(el("ul", {}, ...page.key_points.map(pt => el("li", {}, pt))));
        }
        if (Array.isArray(page.numeric_items) && page.numeric_items.length) {
          bodyParts.push(el("table", {},
            el("thead", {}, el("tr", {},
              el("th", {}, "항목"), el("th", {}, "기간"), el("th", {}, "수치"), el("th", {}, "단위"))),
            el("tbody", {}, ...page.numeric_items.map(item => el("tr", {},
              el("td", {}, item.label || ""), el("td", {}, item.period || ""),
              el("td", {}, item.value || ""), el("td", {}, item.unit || ""))))));
        }
        if (page.visible_text) {
          bodyParts.push(el("pre", { class: "ai-doc-visible-text" }, page.visible_text));
        }
        const details = el("details", { class: "ai-doc-page" },
          el("summary", {}, heading),
          el("div", { class: "ai-doc-page-body" }, ...bodyParts));
        if (pages.length <= 2) details.open = true;
        children.push(details);
      }
      const actions = el("div", { class: "ai-doc-analysis-actions" });
      const rerun = el("button", {
        type: "button", class: "secondary",
        onclick: () => {
          if (isLarge && !window.confirm(`대용량 스캔 문서(${pageCount}쪽)의 전체 페이지를 다시 AI로 분석합니다. 시간과 토큰이 많이 소요될 수 있습니다. 계속할까요?`)) {
            return;
          }
          void runAiDocAnalysis(source.id, payload, true, isLarge);
        },
      }, running ? (isLarge ? `전체 ${pageCount}쪽 다시 분석 중...` : "AI가 다시 분석 중...") : "AI로 다시 분석");
      rerun.disabled = running || !ready;
      if (ready) children.push(el("p", { class: "note" }, destination));
      actions.append(rerun);
      children.push(actions);
    } else {
      children.push(
        el("div", { class: "ai-doc-analysis-head" },
          el("h3", { id: "ai-doc-analysis-title" }, "스캔 문서"),
          el("span", { class: "ai-doc-analysis-badge" }, pageCount ? `스캔·이미지 PDF · ${pageCount}쪽` : "스캔·이미지 PDF")),
        el("p", { class: "ai-doc-analysis-summary" },
          "이미지로 저장된 문서입니다. 문자 인식으로 찾은 내용은 원문과 대조하세요. 필요하면 AI 분석을 요청하세요."),
      );
      if (payload?.loading) {
        children.push(el("p", { class: "note" }, "연결된 모델을 확인하고 있습니다…"));
      } else if (payload && !allowed) {
        children.push(el("p", { class: "ai-doc-analysis-error" },
          "이 문서 등급은 외부 API 전송이 차단되어 있습니다. 원문을 직접 확인하세요."));
      } else if (payload && !payload.model_available) {
        children.push(el("p", { class: "ai-doc-analysis-error" },
          "시각 판독을 지원하는 AI 모델이 연결되어 있지 않습니다. AI 연결 후 다시 시도하세요."));
      } else {
        children.push(el("p", { class: "note" }, destination));
        const startBtn = el("button", {
          type: "button",
          onclick: () => void runAiDocAnalysis(source.id, payload, false, isLarge),
        }, running
          ? (isLarge && pageCount
            ? `전체 ${pageCount}쪽을 AI가 순차 분석하고 결과를 보존하는 중... (시간이 걸릴 수 있습니다)`
            : "AI가 페이지 이미지를 분석하고 결과를 보존하는 중...")
          : (isLarge && pageCount ? `전체 ${pageCount}쪽 AI 분석 실행 및 결과 보존` : "AI로 문서 분석 및 결과 보존"));
        startBtn.disabled = running || isLarge;
        if (isLarge && pageCount) {
          const ack = el("input", {
            type: "checkbox",
            id: "ai-doc-large-confirm",
          });
          ack.disabled = running;
          ack.addEventListener("change", () => { startBtn.disabled = running || !ack.checked; });
          const impactNote = payload?.external === false
            ? "로컬 PC에서 처리 시간이 크게 늘어날 수 있습니다."
            : "처리 시간과 AI 토큰 사용량이 크게 늘어날 수 있습니다.";
          children.push(
            el("div", { class: "ai-doc-analysis-large-warn", role: "alert" },
              el("strong", {}, `대용량 스캔 문서 추가 경고 (${pageCount}쪽)`),
              el("p", {},
                `${threshold}쪽 이상의 대용량 스캔 PDF입니다. 진행하면 1쪽부터 ${pageCount}쪽까지 전체 페이지를 AI가 순차 분석하므로 ${impactNote}`),
              el("label", { class: "ai-doc-large-check", for: "ai-doc-large-confirm" },
                ack,
                el("span", {}, payload?.external === false
                  ? `전체 ${pageCount}쪽 분석(추가 처리 시간 소요)을 확인했습니다.`
                  : `전체 ${pageCount}쪽 분석(추가 시간·토큰 소요)을 확인했습니다.`)),
            ),
          );
        }
        children.push(el("div", { class: "ai-doc-analysis-actions" }, startBtn));
      }
    }
    if (errorText) {
      children.push(el("p", { class: "ai-doc-analysis-error", role: "alert" }, errorText));
    }
    panel.replaceChildren(...children);
  }

  async function syncAiDocAnalysisPanel(sourceId) {
    const source = sources.get(sourceId);
    if (!source || source.state !== "ready" || (!source.needsAiAnalysis && !source.aiAnalysis)) {
      hideAiDocAnalysisPanel();
      return;
    }
    aiDocAnalysisRequest?.abort();
    const controller = new AbortController();
    aiDocAnalysisRequest = controller;
    aiDocAnalysisSourceId = sourceId;
    renderAiDocAnalysisPanel(source, {
      needs_ai_analysis: source.needsAiAnalysis,
      page_count: source.pageCount,
      large_document_warning: source.largeDocumentWarning,
      loading: true,
      analysis: null,
    }, { running: false });
    try {
      const detail = await documentAiAnalysis(sourceId, controller.signal);
      if (controller.signal.aborted || aiDocAnalysisSourceId !== sourceId) return;
      if (typeof detail.page_count === "number") source.pageCount = detail.page_count;
      source.largeDocumentWarning = detail.large_document_warning === true;
      if (detail.analysis) {
        source.aiAnalysis = {
          status: "preserved",
          analyzed_at: detail.analysis.analyzed_at,
          model: detail.analysis.model,
          page_count: detail.analysis.page_count,
          analyzed_pages: detail.analysis.analyzed_pages,
          truncated: Boolean(detail.analysis.truncated),
          provenance: detail.analysis.provenance,
          provenance_label: detail.analysis.provenance_label,
        };
      }
      renderAiDocAnalysisPanel(source, detail);
    } catch (error) {
      if (error.name === "AbortError" || aiDocAnalysisSourceId !== sourceId) return;
      renderAiDocAnalysisPanel(source, {
        needs_ai_analysis: source.needsAiAnalysis,
        page_count: source.pageCount,
        large_document_warning: source.largeDocumentWarning,
        external_allowed: false,
        model_available: false,
      }, { errorText: errorMessage(error) });
    }
  }

  async function runAiDocAnalysis(sourceId, readerInfo, force = false, confirmLarge = false) {
    const source = sources.get(sourceId);
    if (!source || aiDocAnalysisRunning) return;
    aiDocAnalysisRequest?.abort();
    const controller = new AbortController();
    aiDocAnalysisRequest = controller;
    aiDocAnalysisSourceId = sourceId;
    aiDocAnalysisRunning = true;
    renderAiDocAnalysisPanel(source, readerInfo, { running: true });
    try {
      const reply = await analyzeDocumentWithAi(sourceId, {
        confirm: true, confirm_large: confirmLarge, force,
        expected_model: readerInfo.model, expected_external: readerInfo.external,
      }, controller.signal);
      if (controller.signal.aborted || aiDocAnalysisSourceId !== sourceId) return;
      const analysis = reply.analysis;
      source.aiAnalysis = {
        status: "preserved",
        analyzed_at: analysis.analyzed_at,
        model: analysis.model,
        page_count: analysis.page_count,
        analyzed_pages: analysis.analyzed_pages,
        truncated: Boolean(analysis.truncated),
        provenance: analysis.provenance,
        provenance_label: analysis.provenance_label,
      };
      renderSources();
      renderAiDocAnalysisPanel(source, {
        ...readerInfo,
        page_count: analysis.page_count,
        large_document_warning: analysis.page_count >= 20,
        analysis,
      });
    } catch (error) {
      if (error.name === "AbortError" || aiDocAnalysisSourceId !== sourceId) return;
      renderAiDocAnalysisPanel(source, {
        ...readerInfo,
        analysis_allowed: error.code !== "external_sharing_not_allowed",
        model_available: !["ai_analysis_unavailable", "ai_analysis_reader_changed"].includes(error.code),
      }, { errorText: errorMessage(error) });
    } finally {
      aiDocAnalysisRunning = false;
    }
  }


  return {
    get sourceId() { return aiDocAnalysisSourceId; },
    get running() { return aiDocAnalysisRunning; },
    hide: hideAiDocAnalysisPanel,
    sync: syncAiDocAnalysisPanel,
  };
}
