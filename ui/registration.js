import {
  ApiError, cancelRegistration, errorMessage, matchTopics, registerSource, registrationStatus, uploadSource,
} from "./api.js";
import { $, status } from "./dom.js";
import { setupUploadDialog } from "./upload-dialog.js";
import { UploadChoiceError } from "./upload-topics.js";

const REFUSED = "승인 목록에 있어도 지금은 등록하거나 읽을 수 없습니다. 운영자에게 접근 권한을 확인하세요. "
  + "(코드: not_found_or_denied)";
const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// The POST receipt omits scan analysis and indexing details. A catalog refresh can
// already have loaded the full registration for these exact bytes by the time it arrives.
export function hasCurrentRegistration(source, receipt) {
  return source.state === "ready" && Boolean(receipt.document_id && receipt.version)
    && source.documentId === receipt.document_id && source.registrationVersion === receipt.version;
}

export function setupRegistration({
  sources, available, remember, refresh, reconcile, renderSources, syncApprovedSources,
  access, loadIdentity, taskStatus, onRegistered, onUploaded, topics, canShareGrade,
  noteRegistrationChanges, onLocalFailure,
}) {
  let activeTransfer = null;
  let activeRegistration = null;
  let retryRegistration = null;
  let failedSelection = null;
  let dismissedWhilePolling = false;
  let uploading = false;
  let stopUploads = false;
  const dialog = setupUploadDialog({
    access, available, canShareGrade, ...topics,
    busy: () => uploading,
    canRetry: () => Boolean(retryRegistration),
    onSelectionChange() { retryRegistration = failedSelection = null; },
    onSubmit(rows) {
      retryRegistration = null;
      void completeUpload(rows);
    },
    onRetry: () => void completeUpload([{ file: null }]),
    onCancel: cancelUpload,
  });
  const { announce, announceRegistered } = dialog;

  // Resolve the failed row before the shell opens and focuses the dialog.
  $("register-list").addEventListener("click", event => {
    const trigger = event.target.closest(".failure-details");
    if (!trigger || $("source-register").disabled) return;
    const id = trigger.closest("[data-source]").dataset.source;
    if (uploading) {
      event.stopPropagation();
      status($("source-delete-status"), "현재 등록이 끝난 뒤 다시 시도하세요.");
      return;
    }
    if (failedSelection?.id !== id && retryRegistration !== id) {
      retryRegistration = failedSelection = null;
      dialog.resetSelection();
      announce("upload-status", "");
      dialog.syncUploadForm();
    }
    if (sources.has(id)) {
      $("source").value = id;
      $("source").dispatchEvent(new Event("change"));
    }
    announce("register-status", "");
  }, true);

  $("register-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const source = sources.get($("source").value);
    if (!available() || !source) return;
    delete source.dismissedFailure;
    source.registering = true;
    source.state = "pending";
    renderSources();
    announce("register-status", "등록 중입니다. 큰 보고서는 시간이 걸릴 수 있습니다…");
    try {
      let detail = await registerSource(source.id);
      while (detail.status === "pending") {
        await pause(2000);
        detail = await registrationStatus(source.id);
      }
      if (sources.get(source.id) !== source) return;
      remember(source, detail);
      if (detail.status !== "ready") throw new Error("not_ready");
      announceRegistered("register-status", `등록 완료: “${source.label}”`, source.documentId);
      renderSources();
      onRegistered();
    } catch (error) {
      const refused = error.code === "not_found_or_denied";
      if (sources.get(source.id) !== source) {
        // The source left the approved list while this request was out (the screen's own check re-read the list after
        // a revocation): the row is gone, but the press still gets its answer instead of silence.
        if (refused) announce("register-status", `등록 실패: ${REFUSED}`, true);
        return;
      }
      announce("register-status", `등록 실패: ${refused ? REFUSED : errorMessage(error)}`, true);
      // A failed request does not say what is readable now (an earlier registration may be); ask again.
      source.state = "failed";
      if (refused) await reconcile();
      else {
        await refresh(source);
        if (source.state === "empty") source.state = "failed";
        renderSources();
      }
    } finally {
      delete source.registering;
    }
  });

  async function cancelUpload() {
    stopUploads = true;
    try {
      if (activeRegistration) await cancelRegistration(activeRegistration);
      else activeTransfer?.abort();
    } catch (error) {
      announce("upload-status", errorMessage(error), true);
    }
  }

  $("edition-dialog").addEventListener("keydown", event => {
    if (event.key !== "Escape" || event.isComposing) return;
    event.preventDefault();
    event.stopPropagation();
    event.currentTarget.close("cancel");
  });

  // Only uploads owned by this user are replaceable. Approved originals retain their registration rules.
  async function chooseEdition({ file, grade, label }) {
    if (!file || !dialog.openUploads) return null;
    const format = /\.([a-z0-9]+)$/i.exec(file.name)?.[1].toLowerCase();
    const title = file.name.replace(/\.[^.]*$/, "").trim().slice(0, 200);
    const matching = [...sources.values()].filter(source => source.format === format
      && source.originalLabel?.toLowerCase() === title.toLowerCase() && source.state === "ready");
    const candidates = matching.filter(source => source.own && !source.edition?.startsWith("이전 판본"));
    if (!candidates.length) return null;
    // Keep the existing re-upload flow for identical bytes (including deliberate grade or topic changes).
    if (globalThis.crypto?.subtle && file.size <= 32 * 1024 ** 2) {
      const bytes = await crypto.subtle.digest("SHA-256", await file.arrayBuffer());
      const digest = Array.from(new Uint8Array(bytes), byte => byte.toString(16).padStart(2, "0")).join("");
      if (matching.some(source => source.registrationVersion === digest)) return null;
    }
    if (stopUploads || !$("register-panel").open) return false;
    const prompt = $("edition-dialog");
    const target = $("edition-target");
    $("edition-name").textContent = label;
    target.replaceChildren(...candidates.map((source, index) =>
      new Option(`${source.label} · ${source.accessGrade}등급 · ${source.registrationVersion?.slice(0, 8) ?? index + 1}`, source.id)));
    $("edition-target-row").hidden = candidates.length === 1;
    const showGrade = () => {
      const selected = sources.get(target.value);
      const mismatch = selected?.accessGrade !== grade;
      $("edition-replace").disabled = mismatch;
      $("edition-grade").hidden = !mismatch;
      $("edition-grade").textContent = mismatch && selected
        ? `대체하려면 열람 등급을 기존 문서와 같은 ${selected.accessGrade}등급으로 설정하세요.` : "";
    };
    target.onchange = showGrade;
    showGrade();
    announce("upload-status", "같은 이름의 문서가 있습니다. 등록 방법을 선택하세요.");
    prompt.returnValue = "cancel";
    const closed = new Promise(resolve => prompt.addEventListener("close", resolve, { once: true }));
    prompt.showModal();
    await closed;
    target.onchange = null;
    if (prompt.returnValue === "replace") return { replace: target.value };
    if (prompt.returnValue !== "keep") return false;
    const titles = new Set([...sources.values()].filter(source => source.format === format)
      .map(source => source.originalLabel?.toLowerCase()));
    for (let number = 2; ; number++) {
      const suffix = ` (${number})`;
      const copy = title.slice(0, 200 - suffix.length) + suffix;
      if (!titles.has(copy.toLowerCase())) return { title: copy };
    }
  }

  // The upload endpoint is per document. Freeze choices and await each registration before sending the next.
  async function uploadOne({ file, grade }, topics, batch, report, edition, review) {
    let detail = file ? await uploadSource(file, dialog.openUploads, grade, topics, activeTransfer ? {
      signal: activeTransfer.signal,
      progress: percent => report(percent < 100 ? `파일 전송 중 ${percent}%` : "파일을 받았습니다. 등록 중입니다…"),
    } : null, edition, review) : await registerSource(retryRegistration);
    const receipt = detail;
    if (dialog.capacity) activeRegistration = detail.source_id;
    // The grade the server registered the report at: bytes of an approved-list report keep the list's grade, whatever
    // was chosen here, so the status line names the server's grade (2026-12-09 review).
    let registered = detail.access_grade;
    if (access.tasks && detail.status === "pending") {
      if (!batch) dialog.close();
      taskStatus.wake();
    }
    let phase;
    while (detail.status === "pending") {
      if (dialog.capacity && phase !== detail.phase) {
        phase = detail.phase;
        report(phase === "queued" ? "등록 대기 중입니다." : "문서에서 검색 근거를 읽는 중입니다.");
      }
      await pause(dialog.capacity || access.tasks ? 600 : 2000);
      detail = await registrationStatus(detail.source_id);
      registered = detail.access_grade ?? registered;
    }
    if (detail.status !== "ready" || !detail.source_id) {
      const failure = new ApiError(detail.error || "not_ready");
      failure.sourceId = detail.source_id;
      throw failure;
    }
    failedSelection = null;
    retryRegistration = null;
    // The write is complete. Only the approved list may supply a visible title or a new library row.
    for (let tries = 0; tries < 3; tries += 1) {
      if (available() && sources.has(detail.source_id) && (!edition?.replace || tries > 0)) break;
      await syncApprovedSources(undefined, true);
    }
    const source = available() ? sources.get(detail.source_id) : null;
    if (source) {
      if (detail !== receipt || !hasCurrentRegistration(source, receipt)) remember(source, detail);
    } else {
      noteRegistrationChanges([detail.source_id]);
      void syncApprovedSources();
    }
    onUploaded(detail.source_id, file);
    const named = access.choices.find(choice => choice.id === registered)?.name
      ?? (typeof registered === "string" ? `${registered}등급` : "");
    return { source, named };
  }

  async function completeUpload(rows) {
    if (uploading) return;
    uploading = true;
    stopUploads = false;
    const review = dialog.review.snapshot();
    const batch = rows.length > 1;
    let completed = 0;
    let last;
    let cancelledChoice = false;
    let checking = null;
    let editTags = null;
    if (dialog.capacity && rows[0].file) activeTransfer = new AbortController();
    dialog.syncUploadForm();
    announce("upload-status", "파일을 업로드하고 등록하는 중입니다…");
    try {
      // Validate every draft before the first transfer. Shared names need only
      // one lookup, but each document keeps its own confirmation decisions.
      const plans = rows.map(row => {
        checking = row;
        return { row, topics: dialog.openUploads && row.file ? dialog.uploadTopics(row) : null,
          approval: review(row) };
      });
      const lookedUp = new Map();
      for (const { row, topics } of plans) {
        if (stopUploads) break;
        if (!access.matchTopics || !topics?.names?.length) continue;
        checking = row;
        const key = JSON.stringify(topics.names);
        if (!lookedUp.has(key)) lookedUp.set(key, await matchTopics(topics.names, activeTransfer?.signal));
        const { matches } = lookedUp.get(key);
        if (matches.some(m => m.reason === "similar" && !topics.separate?.some(
          choice => choice.name === topics.names[m.index] && choice.tag_id === m.tag_id))) {
          throw new ApiError("topic_choice_required");
        }
      }
      checking = null;
      if (access.tasks) taskStatus.wake();
      for (const { row, topics, approval } of plans) {
        if (stopUploads) break;
        const prefix = batch ? `${completed + 1}/${rows.length} · ${row.label} · ` : "";
        const report = message => announce("upload-status", prefix + message);
        const edition = await chooseEdition(row);
        if (edition === false || stopUploads) {
          cancelledChoice = true;
          break;
        }
        report("등록 중입니다…");
        last = await uploadOne(row, topics, batch, report, edition, approval);
        activeRegistration = null;
        completed += 1;
      }
      if (completed === rows.length) {
        dialog.resetSelection();
        const { source, named } = last;
        const message = batch || !source ? `업로드 완료: 보고서 ${completed}개`
          : `업로드 완료: “${source.label}”${named ? " · " + named : ""}`;
        announceRegistered("upload-status", message, source?.documentId);
      } else {
        announce("upload-status", cancelledChoice && !completed ? "등록을 취소했습니다. 선택한 파일은 유지됩니다." : `등록을 중단했습니다. ${completed}개 완료, ${rows.length - completed}개 남음`);
      }
    } catch (error) {
      // A workspace task can report failure before this dialog's next registration poll.
      if (dismissedWhilePolling) return;
      if (dialog.capacity && !batch) retryRegistration = activeRegistration ?? error.sourceId ?? retryRegistration;
      const failedRow = checking ?? rows[completed];
      if (error instanceof UploadChoiceError || error.code === "topic_choice_required") editTags = failedRow;
      const refused = error.code === "not_found_or_denied";
      const message = error instanceof UploadChoiceError ? error.message : refused
        ? (dialog.openUploads ? "이 파일은 등록할 수 없습니다. 접근이 막힌 원본과 같은 파일입니다. (코드: not_found_or_denied)"
          : "승인된 원본 바이트와 일치하지 않거나 등록 권한이 없습니다. (코드: not_found_or_denied)")
        : errorMessage(error);
      const detail = batch ? `${completed}개 완료 · ${message} · ${failedRow.label}` : message;
      announce("upload-status", `업로드 실패: ${detail}`, true);
      if (refused) await reconcile();
      const id = error.sourceId ?? activeRegistration;
      const file = failedRow?.file ?? failedSelection?.file;
      if (id && !refused) {
        failedSelection = { id, file };
        // Reconcile the list independently so the failed and unsubmitted files are retained immediately.
        noteRegistrationChanges([id]);
        void syncApprovedSources();
      } else if (globalThis.AkashaStatic && error.stage === "extraction" && file) {
        failedSelection = { id: onLocalFailure(file), file };
      } else if (error.code === "edition_target_changed") await syncApprovedSources(undefined, true);
      // Another screen may have changed the grade: the form follows the server's answer.
      if (error.code === "upload_grade_required") void loadIdentity();
    } finally {
      if (completed && completed < rows.length) {
        dialog.retainPending(rows.slice(completed));
      }
      if (dismissedWhilePolling) {
        dialog.dropFailed(rows[completed]?.file ?? failedSelection?.file);
        retryRegistration = failedSelection = null;
        dismissedWhilePolling = false;
        announce("upload-status", "");
      }
      if (completed) onRegistered();
      if (access.tasks) taskStatus.wake();
      uploading = false;
      activeTransfer = activeRegistration = null;
      dialog.syncUploadForm();
      if (editTags?.file) dialog.showTagProblem(editTags);
      if (cancelledChoice) $("upload-button").focus({ preventScroll: true });
    }
  }

  function forgetFailure(id) {
    if (uploading && activeRegistration === id) dismissedWhilePolling = true;
    if (retryRegistration === id) retryRegistration = null;
    if (failedSelection?.id !== id || uploading) return;
    dialog.dropFailed(failedSelection.file);
    failedSelection = null;
    if ($("upload-status").classList.contains("error")) announce("upload-status", "");
  }

  return { dialog, forgetFailure, get busy() { return uploading; } };
}
