import { $, el, status, locationLabel } from "./dom.js";
import { accountChannel, clearFeedback, feedbackSettings, gradeEra, voteOnAnswer } from "./api.js";

const reasons = [
  ["fact", "사실과 다름"], ["calculation", "수치·계산 오류"], ["source", "관련 없는 출처"],
  ["missing", "정보 누락 (기록만)"], ["intent", "질문 의도와 다름 (기록만)"], ["style", "설명 방식 (기록만)"],
];
const labels = { up: "좋아요", down: "싫어요" };
const flights = new WeakMap();
const edits = new WeakMap();
let settings;
let generation = 0;

function thumb(down) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS(ns, "path");
  path.setAttribute("d", "M7 10v10H3V10h4Zm0 0 4-5 .7-2.5c2.2-.4 3.2.9 2.9 3L14 9h5.1c1.5 0 2.4 1 2.1 2.5l-1.6 7c-.2 1-1 1.5-2.2 1.5H7");
  if (down) path.setAttribute("transform", "rotate(180 12 12)");
  svg.append(path);
  return svg;
}

function expireFeedback() {
  generation++;
  for (const node of document.querySelectorAll(".answer-votes")) node.remove();
}

export function setupFeedback(initial) {
  if (!initial) return;
  const toggle = $("settings-feedback");
  const note = $("settings-feedback-note");
  const erase = $("feedback-erase");
  const message = $("feedback-settings-status");
  let revision = 0;
  $("feedback-settings-row").hidden = false;
  function display(value) {
    settings = value;
    toggle.checked = value.mode !== "off";
    toggle.disabled = value.configured === "off";
    const retention = value.retention === "workspace"
      ? "평가는 이 임시 작업공간에서만 유지됩니다."
      : "평가는 내 작업공간에 저장됩니다.";
    const stats = value.comparison;
    const changes = stats && stats.matched && value.mode !== "off"
      ? " 이 실행에서 평가와 일치한 검색 " + stats.matched + "회 중 "
        + (value.mode === "shadow" ? stats.would_change + "회는 순위가 달라질 수 있었습니다."
          : stats.applied + "회에 순위 조정을 적용했습니다.") : "";
    note.textContent = (value.mode === "shadow"
      ? "시험 중입니다. 순위 변화만 비교하고 현재 검색 결과를 유지합니다."
      : value.mode === "active" ? "같은 질문을 다시 하면 좋아요를 누른 인용 위치의 순위를 높이고 싫어요를 누른 위치의 순위를 낮춥니다."
        : "평가를 남길 수 있지만 검색에는 사용하지 않습니다.") + " " + retention + changes;
  }
  display(initial);
  async function update(action) {
    const key = ++revision;
    const previous = settings;
    toggle.disabled = erase.disabled = true;
    status(message, "");
    try {
      const result = await action();
      if (key !== revision) return;
      display(result);
    } catch {
      if (key !== revision) return;
      display(previous);
      status(message, "평가 설정을 확인하지 못했습니다. 다시 시도하세요.", true);
    } finally {
      if (key === revision) erase.disabled = false;
    }
  }
  toggle.addEventListener("change", () => {
    const enabled = toggle.checked;
    void update(async () => {
      const value = await feedbackSettings(enabled);
      accountChannel?.postMessage("feedback-settings");
      return value;
    });
  });
  erase.addEventListener("click", () => {
    if (!confirm("이 작업공간에서 내가 남긴 답변 평가를 모두 삭제할까요? 되돌릴 수 없습니다.")) return;
    void update(async () => {
      const value = await clearFeedback();
      expireFeedback();
      accountChannel?.postMessage("feedback-cleared");
      status(message, "평가 기록을 삭제했습니다.");
      return value;
    });
  });
  accountChannel?.addEventListener("message", event => {
    if (event.data === "feedback-cleared") expireFeedback();
    if (event.data === "feedback-settings" || event.data === "feedback-cleared") {
      void update(() => feedbackSettings());
    }
  });
  $("settings-open").addEventListener("click", () => {
    if (!erase.disabled) void update(() => feedbackSettings());
  });
}

// The receipt belongs to this answer, even when a different tab becomes visible during the POST.
export function mountFeedback(result) {
  const receipt = result.feedback;
  if (!settings || !receipt?.feedback_id || receipt.expired) return;
  receipt.generation ??= generation;
  if (receipt.generation !== generation) return;
  const section = $(result.reading ? "reading-section" : "answer-section");
  if (section.hidden) return;
  const row = result.reading ? section.querySelector("#reading-body > .copy-row") : $("answer-actions");
  const host = row || section;
  host.querySelector(".answer-votes")?.remove();
  const group = el("div", { class: "answer-votes", role: "group", "aria-label": "답변 평가" });
  const detail = el("div", { class: "vote-detail" });
  const note = el("span", { class: "vote-status", role: "status", "aria-live": "polite" });
  const buttons = {};
  const era = gradeEra.value;
  const multiple = receipt.choices.length > 1;
  for (const [vote, label] of Object.entries(labels)) {
    const button = el("button", { type: "button", class: "secondary chat-action vote-" + vote,
      "aria-label": label, "aria-pressed": "false", onclick: () => {
        if (multiple) {
          const prior = edits.get(receipt) ?? receipt;
          edits.set(receipt, { vote, reason: vote === "down" ? prior.reason : null, claim_id: prior.claim_id });
          paint();
          detail.querySelector("select")?.focus({ preventScroll: true });
        } else {
          const next = vote === receipt.vote ? "clear" : vote;
          if (next === "down") edits.set(receipt, { vote: next });
          else edits.delete(receipt);
          void save(next);
        }
      } }, thumb(vote === "down"));
    buttons[vote] = button;
    group.append(button);
  }
  group.append(detail, note);
  const copy = row?.querySelector(".copy-action");
  if (copy) copy.after(group);
  else host.append(group);

  function paint() {
    const busy = flights.has(receipt);
    for (const [vote, button] of Object.entries(buttons)) {
      button.disabled = busy;
      button.setAttribute("aria-pressed", String(vote === receipt.vote));
    }
    if (busy) {
      for (const input of detail.querySelectorAll("button,select")) input.disabled = true;
      return;
    }
    detail.replaceChildren();
    const edit = edits.get(receipt);
    if (!edit) {
      if (receipt.vote && !note.classList.contains("error")) status(note, savedMessage(receipt));
      return;
    }
    function editing() {
      const saved = receipt.vote ? `저장됨 · ${labels[receipt.vote]} (${targetLabel(receipt)}) · ` : "";
      status(note, saved + `${labels[edit.vote]} 편집 중 · 완료를 누르면 저장됩니다.`);
    }
    if (edit.failed === "clear") status(note, "삭제하지 못했습니다. 평가 삭제를 다시 누르세요.", true);
    else if (edit.failed) status(note, "저장하지 못했습니다. 선택을 확인하고 완료를 다시 누르세요.", true);
    else if (multiple || !receipt.vote || edit.reason !== receipt.reason) editing();
    else status(note, savedMessage(receipt));
    const sources = result.reading?.quotes || result.answer?.sources || [];
    const select = (label, items, key, accessibleName = label) => {
      const field = el("select", { "aria-label": accessibleName }, el("option", { value: "" }, label),
        ...items.map(([value, text]) => el("option", { value }, text)));
      field.value = edit[key] || "";
      field.addEventListener("change", () => {
        edit[key] = field.value || null;
        edit.failed = false;
        editing();
      });
      detail.append(field);
      return field;
    };
    if (edit.vote === "down") select("아쉬운 점 (선택)", reasons, "reason");
    if (multiple) select("인용 자료 전체", receipt.choices.map(item => {
      const source = sources[item.citation - 1];
      const location = source?.locator ? locationLabel(source.locator) : "";
      return [item.claim_id, [item.citation + "번", source?.label, location].filter(Boolean).join(" · ")];
    }), "claim_id", "평가할 자료");
    detail.append(el("button", { type: "button", class: "secondary", onclick: () => {
      const why = edit.reason || null, id = edit.claim_id || null;
      if (edit.vote !== receipt.vote || why !== (receipt.reason || null) || id !== (receipt.claim_id || null)) {
        void save(edit.vote, why, id);
      } else {
        edits.delete(receipt);
        paint();
        buttons[receipt.vote].focus();
      }
    } }, "완료"));
    if (multiple) {
      detail.append(el("button", { type: "button", class: "link", onclick: () => {
        edits.delete(receipt);
        status(note, "");
        paint();
        buttons[edit.vote].focus();
      } }, "편집 취소"));
      if (receipt.vote) detail.append(el("button", { type: "button", class: "link",
        onclick: () => void save("clear") }, "평가 삭제"));
    }
  }

  function targetLabel(value) {
    const source = receipt.choices.find(item => item.claim_id === value.claim_id);
    return source ? `인용 ${source.citation}번` : "인용 전체";
  }

  function savedMessage(value) {
    if (!value.vote) return "평가를 취소했습니다.";
    if (!value.source_preference) return "평가만 저장했습니다. 이 평가는 검색 순위에 반영되지 않습니다.";
    if (value.mode === "off") return "평가를 저장했습니다. 검색 반영이 꺼져 있습니다.";
    if (value.mode === "shadow") return "평가를 저장했습니다. 순위 변화만 비교합니다.";
    const target = multiple ? value.claim_id ? `이 자료(${targetLabel(value)})` : "인용 위치 전체" : "이 자료에서 인용한 부분";
    const higher = value.vote === "up";
    return "같은 질문에서 " + target + "의 우선순위를 " + (higher ? "높입니다." : "낮춥니다.");
  }

  async function save(vote, reason = null, claim = null) {
    if (flights.has(receipt) || era !== gradeEra.value) return;
    const request = voteOnAnswer({ feedback_id: receipt.feedback_id, expected_revision: receipt.revision,
      vote, reason, claim_id: claim });
    flights.set(receipt, request);
    paint();
    status(note, "저장 중…");
    try {
      const value = await request;
      if (era !== gradeEra.value || generation !== receipt.generation) return;
      if (!multiple && vote === "down" && receipt.vote !== "down") {
        edits.set(receipt, { vote, reason: value.reason, claim_id: value.claim_id });
      } else edits.delete(receipt);
      Object.assign(receipt, { vote: value.vote, revision: value.revision,
        reason: value.reason, claim_id: value.claim_id, source_preference: value.source_preference,
        mode: value.mode });
      status(note, savedMessage(value));
    } catch (error) {
      if (error.httpStatus === 404 || error.httpStatus === 409) {
        receipt.expired = true;
        group.replaceChildren(note);
        status(note, "평가할 수 없는 답변입니다. 다시 질문해 주세요.", true);
      } else {
        const edit = edits.get(receipt);
        if (edit) edit.failed = vote;
        status(note, "저장하지 못했습니다. 다시 시도하세요.", true);
      }
    } finally {
      flights.delete(receipt);
      if (group.isConnected && !receipt.expired) paint();
    }
  }
  paint();
  // A restored tab may have mounted a second view of this same in-flight vote.
  const pending = flights.get(receipt);
  if (pending) {
    const settle = () => receipt.expired ? group.remove() : paint();
    pending.then(settle, settle);
  }
}
