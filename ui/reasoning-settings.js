import { saveReaderEffort } from "./api.js";

const parts = {
  chat: "일반 채팅", follow: "이전 대화를 이어 묻기", compare: "문서 비교·분석", summary: "문서 요약",
  auto_tag: "자동 태그 검토", audit: "태그 중복 검수", expand: "약어 추가 분석",
  visual: "표·그래프 및 캡처 판독", analysis: "PDF 분석 및 저장",
};
const levels = { off: "끄기", on: "켜기", none: "없음", minimal: "Minimal", low: "Low",
  medium: "Medium", high: "High", xhigh: "Extra High", max: "Max" };
const modelNames = {
  "openai:gpt-6-luna": "GPT-6 Luna · OpenAI API",
  "anthropic:claude-haiku-5-5": "Claude Haiku 5.5 · Anthropic API",
  "gemini:gemini-3.5-flash-lite": "Gemini 3.5 Flash-Lite · Google API",
};

export function modelName(id) {
  return modelNames[id] || id.replace(/^ollama:/, "Ollama · ");
}

export function setupReasoningSettings(reload) {
  const get = id => document.getElementById(id);
  const root = get("reasoning-settings");
  const panel = get("effort-panel");
  const state = get("effort-state");
  const unavailable = get("effort-unavailable");
  const choices = get("effort-choices");
  const reset = get("effort-reset");
  const message = get("effort-status");
  let profile = null;
  let saving = false;

  document.addEventListener("akasha:settings-ai", () => { panel.open = false; });
  get("effort-jump").addEventListener("click", () => {
    panel.open = true;
    panel.querySelector("summary").focus({ preventScroll: true });
    panel.scrollIntoView({ block: "start" });
  });
  panel.addEventListener("toggle", () => {
    if (panel.open) panel.scrollIntoView({ block: "start" });
  });

  function sync(reader) {
    const next = reader?.reasoning;
    if (saving && next?.key === profile?.key) return;
    const changed = profile?.key !== next?.key || profile?.model !== next?.model;
    const sameValues = !changed && next?.values && Object.keys(next.values).length === choices.children.length &&
      Object.entries(next.values).every(([part, value]) => profile?.values?.[part] === value);
    profile = next;
    const adjustable = Boolean(next?.levels?.length && Object.keys(next.values).length);
    const fixed = !adjustable && (reader?.attached || globalThis.AkashaStatic);
    if (changed) panel.open = false;
    state.hidden = adjustable;
    state.textContent = adjustable ? "" : fixed ? "모델 기본값" : reader ? "AI 연결 필요" : "연결 확인 실패";
    unavailable.hidden = adjustable || Boolean(fixed);
    unavailable.textContent = reader
      ? "위에서 AI를 연결하면 채팅, 문서 비교, 요약 등 기능별로 추론 수준을 바꿀 수 있습니다. 선택할 수 있는 단계는 모델마다 다릅니다."
      : "AI 연결 상태를 불러오지 못했습니다. 설정에서 AI 연결을 다시 열어 주세요.";
    get("effort-editor").hidden = !adjustable;
    get("effort-fixed").hidden = !fixed;
    if (!adjustable) {
      choices.replaceChildren();
      get("effort-model").textContent = "";
      message.textContent = "";
      return;
    }
    get("effort-model").textContent = modelName(next.model);
    if (!sameValues) {
      message.classList.remove("error");
      message.textContent = "";
    }
    const fields = Object.keys(next.values);
    const rebuild = changed || fields.length !== choices.children.length ||
      fields.some(part => !get("effort-" + part));
    if (rebuild) {
      choices.replaceChildren(...fields.map(part => {
        const label = document.createElement("label");
        const select = document.createElement("select");
        select.id = "effort-" + part;
        select.dataset.part = part;
        select.autocomplete = "off";
        for (const level of next.levels) select.add(new Option(levels[level], level));
        label.htmlFor = select.id;
        label.append(parts[part], select);
        return label;
      }));
    }
    for (const part of fields) get("effort-" + part).value = next.values[part];
  }

  async function update(change) {
    if (saving || !profile?.key) return;
    const active = profile;
    const focused = document.activeElement;
    saving = true;
    message.classList.remove("error");
    message.textContent = "저장 중…";
    for (const field of choices.querySelectorAll("select")) field.disabled = true;
    reset.disabled = true;
    try {
      const saved = await saveReaderEffort({ key: active.key, ...change });
      if (active !== profile) return;
      profile = saved;
      for (const [part, value] of Object.entries(saved.values)) get("effort-" + part).value = value;
      message.textContent = change.reset ? "이 모델의 추천 기본값으로 복원했습니다." : "추론 수준을 저장했습니다.";
    } catch (error) {
      if (active !== profile) return;
      for (const [part, value] of Object.entries(active.values)) get("effort-" + part).value = value;
      message.classList.add("error");
      message.textContent = "저장하지 못했습니다. 다시 시도해 주세요.";
      if (error.code === "reader_changed") void reload();
    } finally {
      saving = false;
      for (const field of choices.querySelectorAll("select")) field.disabled = false;
      reset.disabled = false;
      if (root.contains(focused) && document.activeElement === document.body) focused.focus({ preventScroll: true });
    }
  }
  choices.addEventListener("change", ({ target }) => update({ part: target.dataset.part, level: target.value }));
  reset.addEventListener("click", () => update({ reset: true }));
  return sync;
}
