import { $, el, status } from "./dom.js";
import { setupTagReview } from "./tag-review.js";
import { setupUploadTopics } from "./upload-topics.js";

export const UPLOAD_GRADE = "5";

const modifiedDate = new Intl.DateTimeFormat("ko-KR", {
  year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
});

// The ordinal still distinguishes copies with matching sizes and timestamps.
function fileDetails(file, ordinal) {
  const size = file.size.toLocaleString("ko-KR") + " B";
  const modified = Number.isFinite(file.lastModified) ? " · 수정 " + modifiedDate.format(file.lastModified) : "";
  return `${ordinal}번째 · ${size}${modified}`;
}

// A picker can return a fresh File for the same document. Only read same-name,
// same-size candidates, and keep memory bounded even for large reports.
async function sameUpload(file, other) {
  if (file === other) return true;
  const block = 256 * 1024;
  try {
    for (let start = 0; start < file.size; start += block) {
      const [a, b] = await Promise.all([file, other].map(async item =>
        new Uint8Array(await item.slice(start, start + block).arrayBuffer())));
      if (a.length !== b.length || a.some((byte, i) => byte !== b[i])) return false;
    }
    return true;
  } catch {
    return false;
  }
}

export function setupUploadDialog({
  access, available, canShareGrade, tagChoices, topicHints, separateChoices, maxTopics,
  busy, canRetry, onSelectionChange, onSubmit, onCancel, onRetry,
}) {
  const sourceDeleteStatus = $("source-delete-status");
  const standaloneOffice = Boolean(globalThis.AkashaStatic && globalThis.AkashaOffice);
  let guestCapacity = null;
  let standardGuest = false;
  let uploadsOpen = false;
  let uploadReady = false;
  let uploadRows = [];
  let comparingFiles = false;
  let tagProblem = null;
  const tags = setupUploadTopics({ tagChoices, topicHints, separateChoices, maxTopics,
    syncButton: syncUploadButton,
    onChange(row, modeChanged) {
      if (tagProblem && (tagProblem === row || (!row && !tagProblem.tagDraft))) announce("upload-status", "");
      if (modeChanged) {
        review.clear();
        updateUploadLabel();
      }
    },
  });
  const review = setupTagReview({ canShareGrade, refresh: updateUploadLabel,
    rows: () => uploadRows.filter(tags.automatic) });

  // The panel's labels and notes say which kind of upload this server takes (uploadsOpen).
  function showUploadMode(open) {
    uploadsOpen = open;
    $("source-label").textContent = open ? "등록할 보고서 (PDF · PPTX · DOCX · XLSX · CSV)" : "승인된 원본 (PDF · PPTX · DOCX · XLSX · CSV)";
    $("register-note").hidden = open;
    $("register-list").setAttribute("aria-label", open ? "보고서별 현재 조회 상태" : "승인된 원본별 현재 조회 상태");
    $("upload-label").textContent = open ? "파일 올리기 (PDF · PPTX · DOCX · XLSX · CSV)" : "승인 파일 업로드 (PDF · PPTX · DOCX · XLSX · CSV)";
    $("upload-button").textContent = open ? "문서 등록" : "파일 업로드";
    $("upload-topics").hidden = !open;
    syncUploadForm();
  }

  const usesGrades = () => uploadsOpen && access.choices.length > 0 && !globalThis.AkashaStatic;

  function refreshUploadGrades() {
    const batch = uploadRows.length > 1;
    const grade = $("upload-grade");
    const list = $("upload-grade-list");
    const mixed = uploadRows.some(row => row.grade !== uploadRows[0].grade);
    $("upload-grade-row").hidden = !usesGrades();
    $("upload-grade-label").textContent = batch ? "전체 파일 열람 등급" : "문서 열람 등급";
    const summary = $("upload-grade-summary");
    summary.hidden = !batch || $("upload-grade-row").hidden || busy();
    const gradeLabel = access.choices.find(choice => choice.id === uploadRows[0]?.grade)?.name;
    const missing = uploadRows.some(row => !row.grade);
    const summaryText = summary.hidden ? "" : missing ? "열람 등급 확인 필요" : mixed ? "파일별 등급 다름" : `${uploadRows.length}개 모두 ${gradeLabel}`;
    if (summary.textContent !== summaryText) summary.textContent = summaryText;
    summary.toggleAttribute("data-mixed", mixed);
    const note = batch
      ? "파일 이름을 누르면 해당 문서의 태그만 바꿀 수 있습니다."
      : "지정한 등급 이상의 사용자만 열람할 수 있습니다.";
    const blocked = uploadRows.filter(row => !canShareGrade(row.grade)).length;
    const gradeNote = $("upload-grade-note");
    gradeNote.textContent = note;
    if (access.externalPolicy && !access.externalPolicy.local && blocked) {
      gradeNote.append(el("strong", {}, `${batch ? blocked + "개 문서의" : "이 문서의"} 외부 API 전송이 차단됩니다.`));
    }
    const placeholder = grade.querySelector('option[value=""]');
    if (mixed || missing) {
      const option = placeholder ?? el("option", { value: "", disabled: "" });
      option.textContent = missing ? "등급 선택" : "개별 설정";
      if (!placeholder) grade.prepend(option);
    } else placeholder?.remove();
    if (uploadRows.length) grade.value = mixed ? "" : uploadRows[0].grade;
    list.hidden = !batch;
    for (const [index, select] of list.querySelectorAll("select").entries()) {
      select.value = uploadRows[index].grade;
      select.disabled = grade.disabled;
    }
  }

  function setUploadRows(rows) {
    review.clear();
    uploadRows = rows;
    tags.beginRows(rows);
    const list = $("upload-grade-list");
    list.replaceChildren();
    const counts = new Map();
    for (const { file } of rows) counts.set(file.name, (counts.get(file.name) || 0) + 1);
    const seen = new Map();
    for (const row of rows) {
      const { file } = row;
      let details = "";
      if (counts.get(file.name) > 1) {
        const ordinal = (seen.get(file.name) || 0) + 1;
        seen.set(file.name, ordinal);
        details = fileDetails(file, ordinal);
      }
      row.label = details ? `${file.name} (${details})` : file.name;
      if (rows.length > 1) {
        const name = el("span", { title: row.label }, file.name, details ? el("small", {}, details) : null);
        const remove = el("button", { type: "button", class: "secondary icon-button upload-remove", "data-icon": "x",
          "aria-label": row.label + " 선택 해제", title: "선택 해제", onclick: () => removeSelection(row) });
        const select = usesGrades() ? gradeSelect(row) : null;
        const label = uploadsOpen ? tags.rowButton(row, name) : name;
        list.append(el("div", { class: "upload-file-row" }, label, select, remove));
      }
    }
    tags.finishRows(rows);
    refreshUploadGrades();
  }

  function gradeSelect(row) {
    const select = el("select", { "aria-label": row.label + " 열람 등급" },
      ...access.choices.map(choice => el("option", { value: choice.id }, choice.name)));
    if (!row.grade) select.prepend(el("option", { value: "", disabled: "" }, "등급 선택"));
    select.addEventListener("change", () => {
      review.clear();
      row.grade = select.value;
      syncUploadForm();
    });
    return select;
  }

  function removeSelection(row) {
    if (busy() || comparingFiles || (row && !uploadRows.includes(row))) return;
    const index = uploadRows.indexOf(row);
    onSelectionChange();
    announce("upload-status", "");
    if (row && uploadRows.length > 1) retainPending(uploadRows.filter(item => item !== row));
    else resetSelection();
    syncUploadForm();
    const remaining = $("upload-grade-list").querySelectorAll(".upload-remove");
    (remaining[index] ?? remaining[remaining.length - 1] ?? uploadPicker).focus();
  }

  $("upload-clear").addEventListener("click", () => removeSelection());

  $("upload-grade").addEventListener("change", event => {
    review.clear();
    for (const row of uploadRows) row.grade = event.target.value;
    syncUploadForm();
  });

  function updateUploadLabel() {
    if (!globalThis.AkashaStatic) {
      $("upload-button").textContent = uploadRows.length > 1 ? `문서 ${uploadRows.length}개 등록` : uploadsOpen ? "문서 등록" : "파일 업로드";
      review.render();
    }
  }

  function syncUploadForm() {
    updateUploadLabel();
    const uploading = busy();
    const locked = uploading || comparingFiles;
    const allowed = access.grade === null || access.grade === UPLOAD_GRADE;
    $("upload-file").disabled = locked || !uploadReady || !allowed;
    $("upload-clear").disabled = locked;
    for (const button of $("upload-grade-list").querySelectorAll("button")) button.disabled = locked;
    $("upload-grade").disabled = !allowed || locked;
    $("upload-topics").disabled = locked;
    // Controls in a fieldset's first legend are exempt from its disabled state.
    $("upload-tag-common").disabled = locked;
    $("upload-tag-reset").disabled = locked;
    refreshUploadGrades();
    $("upload-cancel").hidden = !uploading || (!guestCapacity && uploadRows.length < 2);
    $("upload-cancel").textContent = guestCapacity ? "취소" : "이 파일까지만 등록";
    $("upload-retry").hidden = uploading || !canRetry();
    if (!standaloneOffice) validateFiles();
    syncUploadButton();
    if (!comparingFiles) renderUploadSelection($("upload-file").files);
    $("upload-note").textContent = !allowed ? "파일 업로드는 5등급에서만 할 수 있습니다."
      : uploadsOpen ? ""
        : "선택한 파일을 전송하면 서버가 승인 목록의 해시와 대조합니다.";
    if (allowed && standardGuest) $("upload-note").textContent = "파일당 최대 16 MiB";
    if (allowed && guestCapacity) {
      const { pdf_mib, office_mib, documents, originals_mib, pdf_pages } = guestCapacity;
      const total = originals_mib % 1024 ? `${originals_mib.toLocaleString("ko-KR")} MiB` : `${originals_mib / 1024} GiB`;
      const pages = pdf_pages ? ` (${pdf_pages.toLocaleString("ko-KR")}쪽)` : "";
      $("upload-note").textContent = `파일당 PDF ${pdf_mib} MiB${pages}, 기타 형식 ${office_mib} MiB · 전체 ${total}, 최대 ${documents.toLocaleString("ko-KR")}개`;
    }
    // The HTML version (html/engine.js) reads PDFs in the page and keeps them only while the window is open.
    const local = globalThis.AkashaStatic?.uploads;
    if (uploadsOpen && local) {
      $("upload-label").textContent = local.label;
      if (allowed) $("upload-note").textContent = local.note;
    }
    $("upload-note").hidden = !$("upload-note").textContent;
  }

  function renderUploadSelection(files) {
    const count = $("upload-selection-count");
    const name = $("upload-selection-name");
    const filename = files[0]?.name ?? "";
    const countText = files.length ? `파일 ${files.length}개 선택` : "선택한 파일 없음";
    const nameText = files.length > 1 ? `${filename} 외 ${files.length - 1}개` : filename;
    if (count.textContent !== countText) count.textContent = countText;
    if (name.textContent !== nameText) name.textContent = nameText;
    name.hidden = !filename;
    name.title = nameText;
    const clear = $("upload-clear");
    clear.hidden = !uploadRows.length;
    clear.textContent = uploadRows.length > 1 ? "전체 해제" : "선택 해제";
    $("upload-drop-zone").querySelector(".before-registration").textContent = uploadRows.length ? "파일 추가" : "파일 선택";
  }

  const uploadPicker = $("upload-file");
  const uploadDropZone = $("upload-drop-zone");
  const uploadDropStatus = $("upload-drop-status");
  const uploadDialog = $("register-panel");
  const selectionNote = $("upload-selection-note");
  const uploadExtensions = uploadPicker.accept.split(",");

  function syncUploadButton() {
    $("upload-button").disabled = uploadPicker.disabled || !uploadPicker.files.length
      || uploadPicker.getAttribute("aria-invalid") === "true" || $("upload-topic-names").validity.customError;
  }

  function fileError(file) {
    if (!file.size) return "빈 파일";
    if (!uploadExtensions.some(ext => file.name.toLowerCase().endsWith(ext))) return "지원하지 않는 형식";
    const mib = standardGuest ? 16 : guestCapacity && (/\.pdf$/i.test(file.name) ? guestCapacity.pdf_mib : guestCapacity.office_mib);
    return mib && file.size > mib * 1024 ** 2 ? `용량 초과 (최대 ${mib} MiB)` : "";
  }

  // Reuse the same preflight at selection and submission.
  function validateFiles() {
    const errors = [];
    for (const row of uploadRows) {
      const error = fileError(row.file);
      const reason = error || (!row.grade && "열람 등급을 다시 선택하세요.");
      if (!reason) continue;
      const line = el("span", { class: "upload-error" }, el("span", {}, `${row.label} · ${reason}`));
      if (error) line.append(el("button", {
        type: "button", class: "link", "aria-label": row.label + " 제외", onclick: () => removeSelection(row),
        ...(busy() || comparingFiles ? { disabled: "" } : {}),
      }, "제외"));
      errors.push(line);
    }
    const invalid = errors.length > 0;
    uploadDropStatus.replaceChildren(...errors);
    uploadDropStatus.classList.toggle("error", invalid);
    uploadPicker.setAttribute("aria-invalid", String(invalid));
    return invalid;
  }

  function isFileDrag(event) {
    return event.dataTransfer?.types.includes("Files");
  }

  uploadDialog.addEventListener("dragover", event => {
    if (!isFileDrag(event)) return;
    event.preventDefault();
    const allowed = !uploadPicker.disabled && uploadDropZone.contains(event.target);
    event.dataTransfer.dropEffect = allowed ? "copy" : "none";
    uploadDropZone.toggleAttribute("data-drag-over", allowed);
  });

  uploadDialog.addEventListener("dragleave", event => {
    if (!uploadDropZone.contains(event.relatedTarget)) uploadDropZone.removeAttribute("data-drag-over");
  });

  uploadDialog.addEventListener("drop", event => {
    if (!isFileDrag(event)) return;
    event.preventDefault();
    uploadDropZone.removeAttribute("data-drag-over");
    if (uploadPicker.disabled || !uploadDropZone.contains(event.target)) return;
    const files = event.dataTransfer.files;
    if (!files.length) return;
    if (standaloneOffice) {
      const invalid = [...files].filter(fileError);
      if (invalid.length) {
        uploadPicker.value = "";
        uploadPicker.dispatchEvent(new Event("change", { bubbles: true }));
        status(uploadDropStatus, invalid.map(file => `${file.name} · ${fileError(file)}`).join("\n"), true);
        uploadPicker.setAttribute("aria-invalid", "true");
        $("upload-button").disabled = true;
        return;
      }
    }
    uploadPicker.files = files;
    uploadPicker.dispatchEvent(new Event("change", { bubbles: true }));
  });

  uploadPicker.addEventListener("change", async () => {
    if (busy() || comparingFiles) return;
    onSelectionChange();
    announce("upload-status", "");
    // The standalone Office import has its own selection and classification table.
    if (standaloneOffice) {
      status(uploadDropStatus, "");
      return;
    }
    // The empty option means a mixed or incomplete selection. Never infer a
    // less restrictive grade for new files when there is no shared grade.
    const grade = usesGrades() ? $("upload-grade").value : access.choices[0]?.id ?? "1";
    const rows = [...uploadRows];
    const byName = new Map();
    for (const row of rows) {
      if (!byName.has(row.file.name)) byName.set(row.file.name, []);
      byName.get(row.file.name).push(row);
    }
    let duplicates = 0;
    for (const file of [...uploadPicker.files]) {
      const matches = byName.get(file.name) ?? [];
      let duplicate = false;
      for (const prior of matches) {
        if (prior.file.size !== file.size || fileError(file)) continue;
        if (!comparingFiles) {
          comparingFiles = true;
          selectionNote.textContent = "중복 파일을 확인하고 있습니다.";
          syncUploadForm();
        }
        if (await sameUpload(file, prior.file)) {
          duplicate = true;
          break;
        }
      }
      if (duplicate) duplicates++;
      else {
        // A different edition must not inherit another file's grade by name.
        const confirmGrade = matches.length && usesGrades();
        const row = { file, grade: confirmGrade ? "" : grade };
        rows.push(row);
        matches.push(row);
        byName.set(file.name, matches);
      }
    }
    comparingFiles = false;
    retainPending(rows);
    selectionNote.textContent = duplicates ? `이미 선택한 파일 ${duplicates}개를 제외했습니다.` : "";
    syncUploadForm();
  });

  uploadDialog.addEventListener("close", () => {
    if (uploadDialog.dataset.registered) {
      for (const id of ["upload-status", "register-status"]) {
        if ($(id).dataset.document || uploadDialog.dataset.registered === id) status($(id), "");
      }
    }
    uploadDropZone.removeAttribute("data-drag-over");
    if (!uploadRows.length) status(uploadDropStatus, "");
  });

  function announce(id, message, isError = false) {
    if (id === "upload-status") tagProblem = null;
    status($(id), message, isError);
    if (isError) $(id).scrollTop = 0;
    delete $(id).dataset.document;
    delete uploadDialog.dataset.registered;
    $(id).hidden = false;
  }

  // A count-only receipt remains visible while the approved list is unavailable.
  function announceRegistered(id, message, documentId = "") {
    const notice = $(id);
    status(notice, message);
    notice.dataset.document = documentId;
    if (uploadDialog.open) {
      uploadDialog.dataset.registered = id;
      if (!sourceDeleteStatus.classList.contains("error")) status(sourceDeleteStatus, "");
    }
    notice.hidden = !available() && Boolean(documentId);
  }

  $("upload-form").addEventListener("submit", event => {
    event.preventDefault();
    if (busy() || comparingFiles || !uploadRows.length) return;
    if (validateFiles()) return;
    onSubmit(uploadRows);
  });
  $("upload-cancel").addEventListener("click", onCancel);
  $("upload-retry").addEventListener("click", onRetry);

  function updateGradeChoices() {
    if (access.choices.length) {
      const select = $("upload-grade");
      const kept = select.value;
      select.replaceChildren(...access.choices.map(choice => el("option", { value: choice.id }, choice.name)));
      select.value = access.choices.some(choice => choice.id === kept) ? kept : access.choices[0].id;
    }
    syncUploadForm();
  }

  function resetSelection() {
    uploadPicker.value = "";
    selectionNote.textContent = "";
    setUploadRows([]);
    status(uploadDropStatus, "");
    uploadPicker.removeAttribute("aria-invalid");
    $("upload-grade").value = access.choices[0]?.id ?? "1";
  }

  function retainPending(pending) {
    selectionNote.textContent = "";
    const selection = new DataTransfer();
    for (const { file } of pending) selection.items.add(file);
    uploadPicker.files = selection.files;
    setUploadRows(pending);
  }

  function configure(session) {
    review.sync(session.tag_review);
    guestCapacity = session.limits ?? null;
    standardGuest = session.guest === true && !guestCapacity && !globalThis.AkashaStatic;
    if (session.auto_topics === true) {
      $("topic-setup-reason").textContent = "등록한 태그를 바탕으로 새 문서를 자동 분류합니다.";
      $("upload-topic-auto-label").textContent = "자동 태그";
      $("upload-topic-note").textContent = "바로 등록하면 주제가 분명한 문서에 태그를 하나 붙입니다. 등록 후 ‘태그 관리’에서 바꿀 수 있습니다.";
    } else if (session.topic_recommendations === true) {
      $("topic-setup-reason").textContent = "새 문서에 어울리는 태그를 추천해요.";
      $("upload-topic-auto-label").textContent = "태그 추천 받기";
      $("upload-topic-note").textContent = "추천 태그와 이유는 등록 후 ‘태그 관리’에 표시됩니다.";
    }
  }

  return {
    review, configure, announce, announceRegistered, updateGradeChoices, refreshUploadGrades, syncUploadForm,
    showUploadMode, uploadTopics: tags.payload, resetSelection, retainPending,
    showTagProblem(row) {
      tagProblem = row;
      tags.reveal(row);
    },
    dropFailed(file) {
      if (!uploadRows.some(row => row.file === file)) return;
      const kept = uploadRows.filter(row => row.file !== file);
      if (kept.length) retainPending(kept);
      else resetSelection();
      syncUploadForm();
    },
    enable() { uploadReady = true; syncUploadForm(); },
    close() { uploadDialog.close(); },
    get openUploads() { return uploadsOpen; },
    get hasSelection() { return comparingFiles || uploadRows.length > 0; },
    get capacity() { return guestCapacity; },
  };
}
