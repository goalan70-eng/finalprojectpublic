import { discardFailedUpload, removeGuestDocuments } from "./api.js";
import { $, el, status } from "./dom.js";
import { UPLOAD_GRADE } from "./upload-dialog.js";

export function syncBulkSelection(control, rows, selected, pending, limit = Infinity) {
  const count = rows.filter(row => selected.has(row.value)).length;
  const overLimit = selected.size + rows.length - count > limit;
  control.checked = rows.length > 0 && count === rows.length;
  control.indeterminate = count > 0 && count < rows.length;
  control.disabled = !rows.length || pending || overLimit;
  return overLimit;
}

export function setBulkSelection(rows, selected, checked) {
  for (const row of rows) {
    if (checked) selected.add(row.value);
    else selected.delete(row.value);
  }
}

export function setupDocumentRemoval({
  sources, grade, isAvailable, isGuestRemoval, getLibrary, renderSources, onFailureRemoved,
  pausePolling, resumePolling, syncApprovedSources, checkSources, pendingGradeReset, resetAfterRemoval,
}) {
  const sourceDelete = $("source-delete");
  const sourceDeleteTools = $("source-delete-tools");
  const sourceDeleteConfirm = $("source-delete-confirm");
  const sourceDeleteStatus = $("source-delete-status");
  const sourceDeleteAll = $("source-delete-all");
  const documentsToDelete = new Set();
  let selectionNotice = null;
  const review = $("delete-review");
  let reviewing = [];
  let sourceDeleteMode = false;
  let sourceDeleteBusy = false;
  let confirmedRemoval = null;

  const canDeleteSource = source => source.own && source.state === "ready" && source.documentId;

  // Offline extraction can fail before the file receives a catalog ID.
  const localFailures = new Map();
  let failureSerial = 0;
  function noteLocalFailure(file) {
    const id = `local-failure-${++failureSerial}`;
    localFailures.set(file.name, {
      id, label: file.name.replace(/\.[^.]+$/, ""), format: file.name.split(".").pop().toLowerCase(),
      state: "failed", localName: file.name, tags: [], catalogOrder: sources.size + failureSerial,
    });
    getLibrary().renderLibraryView();
    return id;
  }

  function libraryRows(visible) {
    return [...visible, ...localFailures.values()].filter(source => !source.dismissedFailure);
  }

  function failureAction(source) {
    if (source.state !== "failed" || source.dismissedFailure || source.documentId) return null;
    if (source.localName) return "hide";
    if (!source.own || grade() === null) return null;
    return grade() === UPLOAD_GRADE ? "remove" : "grade";
  }

  async function dismissFailure(source, trigger) {
    const action = failureAction(source);
    if (!isAvailable() || (action !== "remove" && action !== "hide")) return;
    const current = source.localName ? localFailures.get(source.localName) : sources.get(source.id);
    if (current !== source) return;
    const list = $("register-list");
    const buttons = () => [...list.querySelectorAll(".dismiss-failed")];
    const position = document.activeElement === trigger ? buttons().indexOf(trigger) : -1;
    source.dismissedFailure = true;
    getLibrary().renderLibraryView();
    let fallback;
    if (position >= 0) {
      const remaining = buttons();
      fallback = remaining[position] ?? remaining.at(-1) ?? $("source-register");
      fallback.focus({ preventScroll: true });
    }
    // Approved originals remain available for registration. Only remove an unpublished personal upload.
    if (action === "remove") {
      try {
        const result = await discardFailedUpload(source.id);
        if (result.removed !== 1) throw new Error("not_removed");
      } catch {
        const restoreFocus = fallback && document.activeElement === fallback;
        delete source.dismissedFailure;
        getLibrary().renderLibraryView();
        if (restoreFocus) {
          buttons().find(button => button.dataset.focusKey === trigger.dataset.focusKey)?.focus({ preventScroll: true });
        }
        status(sourceDeleteStatus, "항목을 제거하지 못했습니다. 등록 상태를 확인한 뒤 다시 시도하세요.", true);
        await syncApprovedSources(undefined, true);
        return;
      }
      await syncApprovedSources();
    }
    if (source.localName) localFailures.delete(source.localName);
    onFailureRemoved(source.id);
    status(sourceDeleteStatus, action === "hide"
      ? "등록 실패 항목을 이 화면에서만 숨겼습니다." : "등록 실패 항목을 제거했습니다.");
  }

  function updateDeleteTools(visible = isAvailable() ? [...sources.values()] : []) {
    const supported = isGuestRemoval() || typeof globalThis.AkashaLibrary?.removeDocuments === "function";
    const eligible = new Set(grade() === UPLOAD_GRADE ? visible.filter(canDeleteSource).map(source => source.id) : []);
    for (const id of documentsToDelete) if (!eligible.has(id)) documentsToDelete.delete(id);
    if (!eligible.size && !sourceDeleteBusy) sourceDeleteMode = false;
    sourceDelete.hidden = !supported || !visible.length;
    sourceDelete.disabled = !eligible.size || sourceDeleteBusy;
    sourceDelete.setAttribute("aria-pressed", String(sourceDeleteMode));
    sourceDeleteTools.hidden = !sourceDeleteMode;
    sourceDeleteAll.hidden = !sourceDeleteMode;
    $("sources-panel").toggleAttribute("data-deleting", sourceDeleteMode);
    $("source-delete-cancel").disabled = sourceDeleteBusy;
  }

  function visibleDeleteBoxes() {
    return visibleLibraryBoxes(".source-delete-pick");
  }

  function visibleLibraryBoxes(selector) {
    return [...$("register-list").querySelectorAll(selector)]
      .filter(box => !box.closest(".shelf:not([open])"));
  }

  function shelfSelectionRows(control, selector) {
    return [...control.closest(".shelf-row").querySelectorAll(selector)];
  }

  function syncDeleteSelection() {
    const boxes = sourceDeleteMode ? visibleDeleteBoxes() : [];
    const visible = new Set(boxes.map(box => box.value));
    const before = documentsToDelete.size;
    for (const id of documentsToDelete) if (!visible.has(id)) documentsToDelete.delete(id);
    for (const box of $("register-list").querySelectorAll(".source-delete-pick")) box.checked = documentsToDelete.has(box.value);
    const count = documentsToDelete.size;
    if (sourceDeleteMode && !sourceDeleteBusy && before > count) {
      selectionNotice = { count, text: `현재 목록 밖 ${before - count}개 선택 해제 · 삭제 대상 ${count}개` };
      status(sourceDeleteStatus, selectionNotice.text);
    } else if (selectionNotice && (!sourceDeleteMode || selectionNotice.count !== count)) {
      if (sourceDeleteStatus.textContent === selectionNotice.text) status(sourceDeleteStatus, "");
      selectionNotice = null;
    }
    if (review.open && (reviewing.some(id => !documentsToDelete.has(id)) || grade() !== UPLOAD_GRADE || !isAvailable())) {
      review.close("cancel");
    }
    const pending = sourceDeleteBusy || getLibrary().pending;
    syncBulkSelection(sourceDeleteAll, boxes, documentsToDelete, pending);
    for (const control of document.querySelectorAll(".sources[data-deleting] #register-list .shelf-select")) {
      const rows = shelfSelectionRows(control, ".shelf[open] .source-delete-pick");
      syncBulkSelection(control, rows, documentsToDelete, pending);
    }
    sourceDeleteConfirm.disabled = !count || pending;
    sourceDeleteConfirm.textContent = count ? `${count}개 삭제` : "선택 삭제";
  }

  sourceDeleteAll.addEventListener("change", () => {
    setBulkSelection(visibleDeleteBoxes(), documentsToDelete, sourceDeleteAll.checked);
    syncDeleteSelection();
  });

  function closeDeleteMode() {
    sourceDeleteMode = false;
    documentsToDelete.clear();
    getLibrary().renderLibraryView();
    const trigger = sourceDelete.disabled ? $("source-register") : sourceDelete;
    trigger.focus({ preventScroll: true });
    if (matchMedia("(max-height: 540px)").matches) trigger.scrollIntoView({ block: "nearest" });
  }

  sourceDelete.addEventListener("click", () => {
    status(sourceDeleteStatus, "");
    if (sourceDeleteMode) return closeDeleteMode();
    sourceDeleteMode = true;
    getLibrary().renderLibraryView();
    if (matchMedia("(max-height: 540px)").matches) {
      sourceDeleteAll.focus({ preventScroll: true });
      $("sources-panel").querySelector(".panel-body").scrollIntoView({ block: "start" });
    }
  });
  $("source-delete-cancel").addEventListener("click", closeDeleteMode);

  async function confirmRemoval(ids) {
    const list = $("delete-review-list");
    const selected = ids.map(id => {
      const { label, edition, registrationVersion, documentId } = sources.get(id);
      return { label, edition, registrationVersion, documentId };
    });
    $("delete-review-title").textContent = `선택한 문서 ${ids.length}개를 삭제할까요?`;
    list.replaceChildren(...selected.map(item => {
      const duplicate = selected.some(other => other !== item && other.label === item.label);
      const version = duplicate ? " · 판본 " + (item.registrationVersion || item.documentId).slice(0, 12) : "";
      return el("li", {}, item.label + version);
    }));
    reviewing = ids;
    review.returnValue = "cancel";
    const closed = new Promise(resolve => review.addEventListener("close", resolve, { once: true }));
    review.showModal();
    list.scrollTop = 0;
    await closed;
    reviewing = [];
    list.replaceChildren();
    if (review.returnValue !== "delete") return false;
    syncDeleteSelection();
    if (sourceDeleteConfirm.disabled || ids.length !== documentsToDelete.size || ids.some((id, i) =>
      !documentsToDelete.has(id) || !sources.has(id) ||
      Object.keys(selected[i]).some(key => selected[i][key] !== sources.get(id)[key]))) {
      status(sourceDeleteStatus, "삭제 대상이 변경됐습니다. 문서를 다시 확인하세요.", true);
      return false;
    }
    return true;
  }

  sourceDeleteConfirm.addEventListener("click", async () => {
    syncDeleteSelection();
    if (sourceDeleteConfirm.disabled) return;
    const ids = [...documentsToDelete];
    if (isGuestRemoval() && (review.open || !await confirmRemoval(ids))) return;
    const { clearSourceSearch, updateSourceSearch, sourceFilter } = getLibrary();
    sourceDeleteBusy = true;
    const query = sourceFilter.value;
    const deletingAll = ids.length === sources.size && ids.every(id => sources.has(id));
    const originalGrade = grade();
    getLibrary().renderLibraryView();
    status(sourceDeleteStatus, "선택한 문서를 삭제하는 중입니다…");
    try {
      // Deletion takes the guest's exclusive workspace lease. Let periodic reads finish
      // before requesting it, and resume polling after the catalog is reconciled.
      if (isGuestRemoval()) {
        await pausePolling();
      }
      const { removed, cleanup } = isGuestRemoval() ? await removeGuestDocuments(ids)
        : { removed: await globalThis.AkashaLibrary.removeDocuments(ids), cleanup: true };
      if (removed === ids.length && grade() === originalGrade) confirmedRemoval = new Set(ids);
      if (isGuestRemoval()) {
        await syncApprovedSources();
        await checkSources();
      }
      const reset = pendingGradeReset();
      if (reset) await reset;
      confirmedRemoval = null;
      sourceDeleteBusy = false;
      closeDeleteMode();
      // Only an explicit, confirmed removal of the entire catalog resets the workspace.
      // A revoked permission or a failed catalog read must keep its own warning.
      if (deletingAll && removed === ids.length && !sources.size && isAvailable() && grade() === originalGrade) {
        sourceFilter.value = "";
        clearSourceSearch();
        resetAfterRemoval();
        if ($("viewer-toggle").getAttribute("aria-expanded") === "true") $("viewer-toggle").click();
        $("register-first-open").focus({ preventScroll: true });
      } else if (query && !sourceFilter.value && grade() === originalGrade) {
        sourceFilter.value = query;
        updateSourceSearch();
      }
      status(sourceDeleteStatus, `문서 ${removed}개를 삭제했습니다.`
        + (cleanup ? "" : " 일부 파일이나 캐시 정리가 끝나지 않았습니다."), !cleanup);
    } catch (error) {
      confirmedRemoval = null;
      sourceDeleteBusy = false;
      renderSources();
      if (isGuestRemoval()) await syncApprovedSources();
      status(sourceDeleteStatus, error.code === "workspace_upload_busy"
        ? "문서를 처리하고 있습니다. 잠시 후 다시 시도하세요."
        : isGuestRemoval() ? "삭제를 완료하지 못했습니다. 문서 목록을 확인하세요."
        : error.message || "문서를 삭제하지 못했습니다.", true);
    } finally {
      if (isGuestRemoval()) resumePolling();
    }
  });

  return {
    documentsToDelete, canDeleteSource, setBulkSelection, updateDeleteTools, syncDeleteSelection,
    libraryRows, failureAction, dismissFailure, noteLocalFailure,
    clearLocalFailure(file) { if (file) localFailures.delete(file.name); },
    clearLocalFailures() { localFailures.clear(); },
    get active() { return sourceDeleteMode; },
    get busy() { return sourceDeleteBusy; },
    confirmed: id => Boolean(confirmedRemoval?.has(id)),
  };
}
