import { fullOcr, fullOcrStatus } from "./api.js";
import { $ } from "./dom.js";
import { viewerSource, watchViewer } from "./viewer.js";

const labels = {
  queued: "전체 OCR 대기 중", running: "전체 OCR 진행 중", completed: "전체 OCR 완료",
  cancelled: "전체 OCR 중단", failed: "전체 OCR 일부 실패",
};
const errors = {
  ocr_disabled: "설정 → 일반 및 화면에서 스캔 문서 자동 문자 인식(OCR)을 먼저 켜세요.",
  ocr_unavailable: "서버에 Tesseract와 한국어·영어 인식 파일이 필요합니다.",
  ocr_not_ready: "문서 등록이 끝나면 다시 시도하세요.",
  not_found_or_denied: "문서가 변경되었거나 열람 권한이 없습니다. 원문을 다시 열어 주세요.",
};

function estimate(pages) {
  // The broad range covers the measured page recognition time, excluding the embedding queue.
  if (pages < 15) return "예상 인식 시간 1분 이내";
  const low = Math.ceil(pages / 60), high = Math.ceil(pages * 4 / 60);
  return "예상 인식 시간 약 " + (low === high ? low : low + "~" + high) + "분";
}

export function setupFullOcr(tasks, viewedReport, apply) {
  const button = $("viewer-ocr"), dialog = $("full-ocr-dialog"), start = $("full-ocr-start");
  const close = $("full-ocr-close"), message = $("full-ocr-estimate"), error = $("full-ocr-error");
  const progress = $("viewer-ocr-progress"), stop = $("viewer-ocr-stop");
  let state, target, timer, polling = false;
  const dismissed = new Set();
  const find = item => state?.full?.find(job => job.document_id === item?.document_id && job.version === item.version);
  function stage(job) {
    if (job.phase === "completed" && !job.recognized) return "전체 OCR 완료 · 인식된 글자 없음";
    if (job.vector_failed) return labels[job.phase] + " · 일부 키워드 검색만 가능";
    return labels[job.phase];
  }

  function render() {
    const item = viewerSource();
    const pdf = item?.locator?.kind === "page" && viewedReport()?.format === "pdf";
    const job = find(item);
    button.hidden = button.disabled = !pdf || !Array.isArray(state?.full) || !button.closest("#viewer-options");
    button.textContent = job?.busy ? "전체 OCR 진행 상황" : "전체 문자 인식 (OCR)";
    $("viewer-ocr-status").hidden = !pdf || !job || dismissed.has(job.id);
    if (!job) {
      progress.textContent = "";
      return;
    }
    const text = stage(job) + " · " + job.done + "/" + job.total + "쪽";
    if (progress.textContent !== text) progress.textContent = text;
    stop.textContent = job.busy ? "중단" : "닫기";
  }

  function schedule() {
    clearTimeout(timer);
    if (!document.hidden && state?.full?.some(job => job.busy) && !polling) {
      timer = setTimeout(poll, 850);
    }
  }
  async function poll() {
    polling = true;
    try {
      apply((await fullOcrStatus()).ocr);
    } catch {
      // The periodic source check also handles permission changes or an unavailable workspace.
    } finally {
      polling = false;
      schedule();
    }
  }
  document.addEventListener("visibilitychange", schedule);
  document.addEventListener("akasha:viewer-document", render);
  watchViewer(() => {
    if (dialog.open) dialog.close();
    $("viewer-ocr-status").hidden = true;
  });

  async function cancel(job) {
    const result = await fullOcr("cancel", { source_id: job.source_id, version: job.version, job_id: job.id });
    apply(result.ocr);
  }
  stop.addEventListener("click", async () => {
    const job = find(viewerSource());
    if (!job) return;
    if (!job.busy) {
      dismissed.add(job.id);
      render();
      $("viewer-more")?.focus();
      return;
    }
    stop.disabled = true;
    try { await cancel(job); }
    catch { if (find(viewerSource()) === job) progress.textContent = "중단하지 못했습니다. 다시 시도하세요."; }
    finally { stop.disabled = false; }
  });

  function report(failure) {
    error.textContent = errors[failure.code] || "OCR 작업 상태를 확인하지 못했습니다. 다시 시도하세요.";
    error.hidden = false;
    close.textContent = "닫기";
    start.hidden = true;
  }
  button.addEventListener("click", async () => {
    const source = viewedReport(), item = viewerSource();
    if (!source || source.format !== "pdf" || item?.locator?.kind !== "page") return;
    const active = find(item);
    if (active?.busy) {
      stop.focus();
      return;
    }
    const request = { source_id: source.id, version: item.version };
    target = request;
    $("full-ocr-name").textContent = source.label;
    message.textContent = "페이지를 확인하고 있습니다.";
    error.hidden = true;
    close.textContent = "취소";
    start.hidden = false;
    start.disabled = true;
    dialog.showModal();
    if (!state.available || !state.enabled) {
      message.textContent = "";
      report({ code: state.available ? "ocr_disabled" : "ocr_unavailable" });
      return;
    }
    try {
      const result = await fullOcr("preview", request);
      if (!dialog.open || target !== request) return;
      apply(result.ocr);
      const { total, remaining } = result;
      const cached = total - remaining;
      message.textContent = "전체 " + total + "쪽" + (cached ? " · 인식 완료 " + cached + "쪽" : "");
      if (!remaining || find(item)?.busy) {
        message.textContent += remaining ? "\n이미 처리 중입니다." : "\n모든 페이지의 인식 결과가 저장되어 있습니다.";
        close.textContent = "닫기";
        start.hidden = true;
      } else {
        message.textContent += "\n" + estimate(remaining) + " · 검색 색인 시간 별도";
        start.textContent = cached ? "남은 " + remaining + "쪽 인식" : "인식 시작";
        start.disabled = false;
      }
    } catch (failure) {
      if (target === request && dialog.open) { message.textContent = ""; report(failure); }
    }
  });
  dialog.addEventListener("close", () => {
    target = null;
    $("full-ocr-name").textContent = "";
    $("viewer-more")?.focus({ preventScroll: true });
  });
  start.addEventListener("click", async () => {
    const request = target;
    if (!request || start.disabled || request.source_id !== viewedReport()?.id ||
        request.version !== viewerSource()?.version) return;
    start.disabled = true;
    try {
      const result = await fullOcr("start", request);
      apply(result.ocr);
      if (target === request && dialog.open) {
        dialog.close();
        $("document-tasks").open = true;
      }
    } catch (failure) {
      if (target === request && dialog.open) report(failure);
    }
  });

  return next => {
    state = next;
    if (!Array.isArray(state.full)) return;
    for (const id of dismissed) if (!state.full.some(job => job.id === id)) dismissed.delete(id);
    tasks.scans(state.full.filter(job => job.phase !== "cancelled").map(job => ({
      id: job.id, name: job.name, phase: job.phase, ocr: stage(job), progress: { done: job.done, total: job.total },
      can_cancel: job.busy, cancel: () => cancel(job),
    })));
    render();
    schedule();
  };
}
