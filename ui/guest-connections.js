import { connectReader, errorMessage, guestLocalModels } from "./api.js";
import { $, status } from "./dom.js";
import { azureErrors, azureFields } from "./azure-connection.js";

const companies = { openai: "OpenAI", anthropic: "Anthropic", gemini: "Google", azure: "Microsoft Azure OpenAI" };
const problems = {
  busy: "진행 중인 작업이 끝나면 다시 선택해 주세요.",
  key_rejected: "키를 확인하지 못했습니다. 회사와 API 키를 확인해 주세요.",
  invalid_connection: "연결 정보를 확인해 주세요.",
  forbidden: "선택한 모델을 사용할 권한이 없습니다.",
  rate_limited: "사용 한도에 도달했습니다. 잠시 후 다시 시도해 주세요.",
  token_budget_exhausted: "설정된 토큰 한도에 도달했습니다.",
  demo_unavailable: "데모 키를 다시 등록해 주세요.",
  ollama_not_running: "Ollama를 실행한 후 다시 확인해 주세요.",
  ollama_model_missing: "이 PC에서 모델을 찾지 못했습니다. 목록을 다시 확인해 주세요.",
  ollama_model_without_tools: "채팅이나 이미지 판독을 지원하는 모델을 선택하세요.",
};

export function setupGuestConnections(initial, { busy, changed }) {
  const group = $("guest-chat-choices");
  const note = $("guest-connection-status");
  const keyForm = $("guest-key-form");
  const localForm = $("guest-local-form");
  const company = $("guest-key-provider");
  const input = $("guest-key-value");
  const keyButton = $("guest-key-connect");
  const agree = $("guest-key-agree");
  const azure = azureFields(company, agree, controls);
  const local = $("guest-local-model");
  const disconnect = $("guest-disconnect");
  let current = initial;
  let way = "demo";
  let replacing = false;
  const reuseDemo = () => way === "demo" && Boolean(current.demo) && !replacing;
  if (initial.hosted) {
    group.querySelector('[value="ollama"]').closest("label").hidden = true;
    if (initial.managed) {
      const demo = group.querySelector('[value="demo"]').closest("label");
      demo.querySelector("small").textContent = companies[initial.demo];
      demo.querySelector(".guest-model-note").textContent = "운영자가 준비한 키로 연결합니다. 개인 키를 입력할 필요가 없습니다.";
      $("guest-replace-demo").hidden = $("guest-forget-demo").hidden = true;
    }
  }
  let working = false;
  let listRequest = 0;

  function clearKey() {
    input.value = "";
    agree.checked = false;
  }
  function controls() {
    group.disabled = disconnect.disabled = working;
    for (const field of [...keyForm.elements, ...localForm.elements]) field.disabled = working;
    const stored = reuseDemo();
    const connected = stored && current.using_demo;
    keyButton.hidden = connected;
    agree.closest(".notice").hidden = connected;
    const needsAzure = way === "key" && company.value === "azure";
    const ready = azure.sync(needsAzure);
    $("guest-key-label").textContent = way === "demo" ? "GPT Luna 데모용 OpenAI API 키" : needsAzure ? "Azure API 키" : "API 키";
    keyButton.disabled = working || connected || !ready || !agree.checked || (!stored && input.value.trim().length < 20);
    $("guest-local-connect").disabled = working || !local.value;
  }
  async function loadLocal() {
    const token = ++listRequest;
    const state = $("guest-local-state");
    const before = local.value;
    local.replaceChildren();
    local.closest(".field").hidden = $("guest-local-connect").hidden = true;
    status(state, "이 PC에 설치된 모델을 확인하고 있습니다…");
    controls();
    try {
      const data = await guestLocalModels();
      if (token !== listRequest) return;
      if (!data.running) return status(state, problems.ollama_not_running);
      for (const row of data.models) {
        if (!row.tools && !row.vision) continue;
        const type = row.tools ? (row.vision ? "채팅 및 이미지" : "채팅") : "이미지 전용";
        local.add(new Option(row.name + " · " + type, row.name));
      }
      if (!local.length) return status(state, "사용 가능한 모델이 없습니다. Ollama에 모델을 설치한 뒤 다시 확인하세요.");
      const selected = current.provider === "ollama" ? current.model.replace(/^ollama:/, "") : before;
      if ([...local.options].some(o => o.value === selected)) local.value = selected;
      local.closest(".field").hidden = $("guest-local-connect").hidden = false;
      status(state, "설치된 모델만 표시합니다. 처음 연결할 때는 시간이 걸릴 수 있습니다.");
      controls();
    } catch {
      if (token === listRequest) status(state, "모델 목록을 불러오지 못했습니다. Ollama를 확인해 주세요.", true);
    }
  }
  function select(next, replace = false) {
    way = next;
    replacing = replace;
    clearKey();
    for (const radio of group.querySelectorAll("input")) radio.checked = radio.value === way;
    keyForm.hidden = way === "ollama";
    localForm.hidden = way !== "ollama";
    const demo = way === "demo";
    company.closest(".field").hidden = demo;
    $("guest-key-entry").hidden = reuseDemo();
    $("guest-demo-actions").hidden = !demo || !current.demo;
    $("guest-replace-demo").textContent = replacing ? "변경 취소" : "키 변경";
    $("guest-key-note").textContent = demo
      ? "데모 키는 이 작업공간의 서버 메모리에만 보관합니다. 작업공간을 초기화하거나 서버를 종료하면 삭제됩니다."
      : "이 키는 다른 모델로 바꾸거나 연결을 끊으면 삭제됩니다.";
    keyButton.textContent = !demo ? "키 확인하고 연결" : reuseDemo() ? "데모 키로 연결" :
      replacing ? "데모 키 변경하고 연결" : "데모 키 등록하고 연결";
    controls();
    if (way === "ollama") void loadLocal();
  }
  function show(connection) {
    current = connection;
    const { provider, model, providers, using_demo: demo, visual_only: visualOnly } = current;
    const name = (model || "").replace(/^ollama:/, "Ollama · ");
    $("guest-current").dataset.state = !provider ? "none" : provider === "ollama" ? "local" : "external";
    $("guest-current-model").textContent = provider
      ? (visualOnly ? "이미지 전용 · " : "연결됨 · ") + name + (demo ? " · 데모 키" : "")
      : "연결된 모델이 없습니다. 문서 검색을 사용할 수 있습니다.";
    disconnect.hidden = !provider;
    company.replaceChildren(...providers.map(p => new Option(
      p.id === "azure" ? companies.azure : companies[p.id] + " · " + p.model, p.id)));
    $("guest-demo-info").textContent = current.managed ? "서버에 등록된 데모 키를 사용합니다." :
      current.demo ? "GPT Luna 데모 키 등록됨" : "";
    if (companies[provider]) company.value = provider;
    select(!provider || demo ? "demo" : provider === "ollama" ? "ollama" : "key");
  }
  async function change(payload) {
    if (working) return;
    if (busy()) {
      show(current);
      return status(note, problems.busy, true);
    }
    working = true;
    controls();
    status(note, "연결을 확인하고 있습니다…");
    try {
      const result = await connectReader(payload);
      if (!result.guest_connection) {
        const details = payload.provider === "azure" && azureErrors[result.reason];
        return status(note, details || problems[result.reason] || "연결하지 못했습니다. 기존 설정을 유지합니다.", true);
      }
      show(result.guest_connection);
      if (result.changed) await changed(result);
      const msg = payload.provider === "forget_demo" ? "데모 키를 삭제했습니다." :
        payload.provider === "none" ? "연결을 끊었습니다." : payload.save_demo
          ? "데모 키를 이 작업공간에 보관하고 연결했습니다." : "모델을 연결했습니다.";
      status(note, msg);
    } catch (error) {
      show(current);
      status(note, errorMessage(error), true);
    } finally {
      working = false;
      controls();
    }
  }
  group.addEventListener("change", event => {
    status(note, "");
    select(event.target.value);
  });
  company.addEventListener("change", () => { clearKey(); controls(); status(note, ""); });
  input.addEventListener("input", controls);
  $("guest-replace-demo").addEventListener("click", () => {
    status(note, "");
    select("demo", !replacing);
    if (replacing) input.focus();
  });
  agree.addEventListener("change", controls);
  keyForm.addEventListener("submit", event => {
    event.preventDefault();
    if (keyButton.disabled || keyForm.hidden) return;
    const payload = reuseDemo() ? { provider: "demo", company: current.demo }
      : way === "demo" ? { provider: "openai", key: input.value.trim(), save_demo: true }
      : { provider: company.value, key: input.value.trim(), ...(company.value === "azure" ? azure.payload() : {}) };
    clearKey();
    void change(payload);
  });
  localForm.addEventListener("submit", event => {
    event.preventDefault();
    if (local.value) void change({ provider: "ollama", model: local.value });
  });
  $("guest-local-refresh").addEventListener("click", loadLocal);
  disconnect.addEventListener("click", () => change({ provider: "none" }));
  $("guest-forget-demo").addEventListener("click", () => {
    if (current.demo && window.confirm("데모 키를 삭제할까요? 이 키를 사용 중이면 연결도 끊깁니다.")) {
      void change({ provider: "forget_demo", company: current.demo });
    }
  });
  $("settings-panel").addEventListener("close", () => {
    if (replacing) select("demo");
    clearKey();
    controls();
  });
  show(initial);
}
