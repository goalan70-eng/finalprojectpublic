import { setTagReview } from "./api.js";
import { $, status } from "./dom.js";
import { modelName } from "./reasoning-settings.js";

export function setupTagReview({ canShareGrade, refresh, rows }) {
  const toggle = $("auto-tag-review");
  const once = $("upload-review-once");
  const note = $("tag-review-status");
  let current = null;
  let saving = false;

  function eligible({ file, grade }) {
    return grade === "1" && canShareGrade(grade) && /\.(pdf|pptx|docx)$/i.test(file?.name || "");
  }

  function settings() {
    $("tag-review-settings").hidden = !current?.automatic;
    toggle.checked = !!current?.enabled;
    toggle.disabled = saving || (!current?.connection && !toggle.checked);
    $("tag-review-note").textContent = current?.connection
      ? current.model + "에서 승인한 대표 태그만 붙입니다. 문서를 등록할 때 전송에 동의하면 API 비용이 들 수 있습니다."
      : toggle.checked ? "AI 연결이 끊겨 자동 태그를 보류합니다. 외부 AI나 데모 키를 연결하거나 검토를 끄세요."
        : "외부 AI나 데모 키를 연결하면 자동 태그 후보를 검토할 수 있습니다.";
  }

  function sync(next) {
    if (next === undefined || saving || (current?.connection === next?.connection &&
        current?.enabled === next?.enabled && current?.automatic === next?.automatic)) return;
    current = next?.model ? { ...next, model: modelName(next.model) } : next;
    once.checked = false;
    status(note, "");
    settings();
    refresh();
  }

  toggle.addEventListener("change", async () => {
    const enabled = toggle.checked;
    saving = true;
    toggle.disabled = true;
    try {
      const result = await setTagReview(enabled, current.connection);
      saving = false;
      sync(result.tag_review);
      status(note, enabled ? "다음 등록부터 AI 승인을 기다립니다." : "다음 등록부터 로컬에서 분류합니다.");
    } catch {
      status(note, "설정을 저장하지 못했습니다. AI 연결을 확인하세요.", true);
    } finally {
      saving = false;
      settings();
    }
  });
  once.addEventListener("change", refresh);

  function render() {
    const files = rows();
    const available = current?.connection ? files.filter(eligible).length : 0;
    const required = current?.enabled;
    $("upload-review").hidden = !available && !(required && files.length);
    $("upload-review-label").hidden = !available || required;
    if (!available || required) once.checked = false;
    if (!current) return;
    const blocked = required && files.length > available ? " 나머지 문서는 자동 태그 없이 등록됩니다." : "";
    $("upload-review-note").textContent = available
      ? (required ? "" : "선택하면 ") + "자동 태그를 사용하는 1등급 문서 " + available + "개의 도입부(각 최대 720자)와 태그 후보를 " +
        current.model + "에 보냅니다. API 비용이 들 수 있습니다." + blocked
      : (current.connection ? "외부 전송이 허용된 1등급 PDF·PPTX·DOCX만 검토할 수 있습니다." : "외부 AI 연결이 필요합니다.") +
        " 자동 태그 없이도 등록할 수 있습니다.";
    if ((required || once.checked) && available) $("upload-button").textContent = "AI 검토에 동의하고 등록";
    $("upload-topic-note").hidden = !document.querySelector('input[name="upload-topic-mode"][value="ai"]').checked || !$("upload-review").hidden;
  }

  function snapshot() {
    if (!current?.connection || (!current.enabled && !once.checked)) return () => null;
    const included = new Set(rows().filter(eligible));
    const request = { connection: current.connection, mode: current.automatic ? "required" : "public" };
    return row => included.has(row) ? request : null;
  }

  return { sync, render, snapshot, clear() { once.checked = false; }, get state() { return current; } };
}
