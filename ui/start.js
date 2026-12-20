// The AI connection controls in settings (index.html#connect; start.html#connect forwards there):
// shows which AI answers now and lets a user choose one. Its controls are the #ai-live set, which book.js moves into
// the pages on show. Each change is announced as "akasha:reader" for the book's status line and the question screen.
// Nothing is kept in the browser. A typed API key goes to the local server in one request and is cleared from the
// field as soon as it is sent; the server never sends it back. A provider marked `demo` (the HTML version's sealed key,
// html/seal_key.py) is the third way, '데모 키': nothing to type, the page decrypts its own.
import { ApiError, connectReader, errorMessage, openSession, readerOptions } from "./api.js";
import { $, el, status } from "./dom.js";
import { azureErrors, azureFields } from "./azure-connection.js";

const COMPANIES = { anthropic: "Anthropic (Claude)", openai: "OpenAI (GPT)", gemini: "Google (Gemini)", azure: "Microsoft Azure OpenAI" };
const azure = azureFields($("key-provider"), $("key-agree"), showButtons);
const REASONS = {
  ollama_not_running: "Ollama가 실행 중이 아닙니다. Ollama를 켠 뒤 ‘다시 확인’을 누르세요.",
  ollama_model_missing: "이 PC에서 그 모델을 찾지 못했습니다. ‘다시 확인’으로 목록을 새로 읽으세요.",
  ollama_model_without_tools: "도구 호출 또는 이미지 판독을 지원하는 모델을 선택하세요.",
  key_rejected: "그 회사가 이 키를 받아들이지 않았습니다. 키를 다시 확인하세요.",
  forbidden: "이 키로는 이 모델을 쓸 수 없습니다. 그 회사 계정의 권한이나 결제 설정을 확인하세요.",
  model_not_found: "모델을 찾지 못했습니다.",
  rate_limited: "그 회사의 사용 한도에 걸렸습니다. 잠시 뒤 다시 시도하세요.",
  bad_request: "요청이 받아들여지지 않았습니다. 이 연결 방식이 지금의 규격과 맞지 않을 수 있습니다.",
  request_too_large: "요청이 너무 커서 받아들여지지 않았습니다.",
  provider_error: "AI 쪽에서 오류가 났습니다. 잠시 뒤 다시 시도하세요.",
  http_error: "AI 쪽에서 요청을 받지 않았습니다.",
  timed_out: "응답이 너무 오래 걸려 멈췄습니다. 다시 시도하세요.",
  unreadable_reply: "AI의 응답을 읽지 못했습니다.",
  empty_reply: "AI가 빈 응답을 보냈습니다.",
  refused: "AI가 확인 요청에 답하지 않았습니다.",
  context_full: "모델이 한 번에 읽을 수 있는 길이를 넘었습니다.",
  driver_fault: "AI의 응답 형식이 예상과 달라 읽지 못했습니다.",
  busy: "다른 연결을 확인하는 중입니다. 잠시 뒤 다시 시도하세요.",
  demo_unavailable: globalThis.AkashaStatic ? "브라우저에서 데모 키를 열 수 없습니다. 최신 Chrome이나 Edge를 사용하세요."
    : "등록한 데모 키가 없습니다. OpenAI API 키를 등록하세요.",
};

let options = null;   // the last reader-options answer
let working = false;  // a connect or disconnect request is on its way

const count = (value) => Number(value).toLocaleString("ko-KR");
const gigabytes = (bytes) => (bytes > 0 ? `${(bytes / 1e9).toFixed(1)} GB` : "");

// "ollama:qwen3.5:4b" → "qwen3.5:4b", "anthropic:claude-haiku-5-5" → "Anthropic (Claude) · claude-haiku-5-5"
function modelName(attached) {
  const [provider, ...rest] = String(attached.model || "").split(":");
  const name = rest.join(":") || provider;
  return attached.external ? `${COMPANIES[provider] || provider} · ${name}` : name;
}

function failure(reason, way) {
  const text = reason === "connection_failed"
    ? (way === "ollama" ? "이 PC의 Ollama에 연결하지 못했습니다. Ollama가 켜져 있는지 확인하세요."
      : "그 회사에 연결하지 못했습니다. 인터넷 연결을 확인하세요.")
    : REASONS[reason] || "연결하지 못했습니다.";
  return `${text} (코드: ${/^[a-z0-9_]{1,40}$/.test(reason || "") ? reason : "unknown"})`;
}

function showCurrent() {
  const attached = options.attached;
  const box = $("current");
  box.dataset.state = attached ? (attached.external ? "external" : "local") : "none";
  $("current-text").textContent = !attached ? "지금은 AI 없이 ‘보고서 검색’만 쓰고 있습니다."
    : attached.visual_only ? `로컬 이미지 분석 전용 · ${modelName(attached)}. PDF 원문이나 스캔 문서에서 사용하세요.`
    : attached.external ? `AI 답변 사용 중: ${modelName(attached)}. ‘AI 챗봇’으로 물으면 보고서 내용이 이 회사로 전송됩니다.`
      : `AI 답변 사용 중: 이 PC의 모델 ${modelName(attached)}. 보고서는 PC 밖으로 나가지 않습니다.`;
  if (options.demo_key?.active) $("current-text").textContent = "GPT Luna · 데모 키로 연결했습니다. 승인한 자료만 OpenAI에 보냅니다.";
  $("current-open").hidden = !attached || Boolean(attached.visual_only);
  $("disconnect").hidden = !attached || options.setup !== "open";
}

function showOllamaCapabilities() {
  const selected = options.ollama.models.find(model => model.name === $("ollama-model").value);
  $("ollama-capabilities").textContent = !selected ? ""
    : selected.tools && selected.vision ? "보고서 채팅과 PDF 페이지·선택 영역·스캔 문서 분석을 지원합니다."
      : selected.tools ? "보고서 채팅을 지원합니다. 이미지 분석에는 시각 판독 모델이 필요합니다."
        : "PDF 이미지 분석 전용입니다. 보고서 채팅과 AI 태그 추천에는 도구 호출이 필요합니다.";
  if (selected?.vision && options.visual_read_enabled === false) {
    $("ollama-capabilities").textContent += " 현재 서버에서 페이지·영역 분석은 꺼져 있습니다.";
  }
}

function showOllama() {
  const { running, version, models } = options.ollama;
  const usable = models.filter(model => model.tools || model.vision);
  const state = $("ollama-state");
  state.dataset.state = running && usable.length ? "ready" : "missing";
  state.textContent = !running ? "이 PC에서 Ollama를 찾지 못했습니다. 아래 방법으로 설치하거나, 설치했다면 Ollama를 켜 주세요."
    : !models.length ? `Ollama는 실행 중이지만(${version || "판본 모름"}) 내려받은 모델이 없습니다.`
      : !usable.length ? "도구 호출이나 이미지 판독을 지원하는 모델을 설치한 뒤 다시 확인하세요."
        : `Ollama 실행 중 (${version || "판본 모름"}) · 쓸 수 있는 모델 ${usable.length}개`;
  const select = $("ollama-model");
  const chosen = select.value || String(options.attached?.model || "").replace(/^ollama:/, "");
  select.replaceChildren(...models.map(model => {
    const features = model.tools ? (model.vision ? "채팅 + 이미지" : "채팅")
      : model.vision ? "이미지 전용" : "도구 호출 미지원 · 이미지 미지원";
    return el("option", { value: model.name, ...(model.tools || model.vision ? {} : { disabled: "" }) },
      [model.name, features, model.parameters, gigabytes(model.size)].filter(Boolean).join(" · "));
  }));
  if (usable.some((model) => model.name === chosen)) select.value = chosen;
  else if (usable.length) select.value = usable[0].name;
  showOllamaCapabilities();
  $("ollama-ready").hidden = !usable.length;
  $("ollama-guide").open = !usable.length;
}

// The server keeps a demo key in workspace memory. Static copies can supply a sealed key.
const demoProvider = () => options?.demo_key || options?.providers.find((provider) => provider.demo);
const keyRetention = $("key-kept").textContent;
const chosenWay = () => document.querySelector('input[name="way"]:checked').value;
const demoChosen = () => chosenWay() === "demo" && Boolean(demoProvider());

function showDemoWay() {
  let card = document.getElementById("way-demo");
  if (!card && options.demo_key) {
    const radio = el("input", { type: "radio", name: "way", value: "demo" });
    radio.addEventListener("change", changeWay);
    card = el("label", { class: "way", id: "way-demo" }, radio,
      el("span", { class: "way-name" }, "데모 키", el("small", { id: "demo-model" })));
    $("way-ollama").after(card);
    const initial = !options.attached || options.demo_key.active ? "demo" : options.attached.external ? "key" : "ollama";
    document.querySelector('input[name="way"][value="' + initial + '"]').checked = true;
  }
  if (!card) return;
  const demo = demoProvider();
  card.hidden = !demo;
  $("demo-model").textContent = options.demo_key ? "GPT Luna" : demo ? `${COMPANIES[demo.company] || demo.company} · ${demo.model}` : "";
  if (!demo && chosenWay() === "demo") document.querySelector('input[name="way"][value="key"]').checked = true;
}

// The HTML version (a page opened from disk) cannot reach Ollama: the browser blocks a file page's requests to it.
// Keep only connection methods supported in this version.
function fileCopyWithoutOllama() {
  if (!globalThis.AkashaStatic) return;
  const card = $("way-ollama");
  const radio = card.querySelector("input");
  card.hidden = true;
  radio.disabled = true;
  if (radio.checked) {
    const demo = document.querySelector('input[name="way"][value="demo"]');
    (demo && demoProvider() ? demo : document.querySelector('input[name="way"][value="key"]')).checked = true;
  }
}

function showKeyForm() {
  const select = $("key-provider");
  const chosen = select.value;
  const typed = options.providers.filter((provider) => !provider.demo);
  select.replaceChildren(...typed.map((provider) => el("option", { value: provider.id },
    provider.id === "azure" ? COMPANIES.azure : `${COMPANIES[provider.id] || provider.id} · 모델 ${provider.model}`)));
  if (chosen && typed.some((provider) => provider.id === chosen)) select.value = chosen;
  showKeyScope();
}

function showKeyScope() {
  const demo = demoChosen();
  $("key-provider").closest(".field").hidden = demo;
  const register = demo && options.demo_key && !options.demo_key.saved;
  $("key-value").closest(".field").hidden = demo && !register;
  $("key-kept").textContent = register ? "GPT Luna용 OpenAI API 키를 입력하세요. 서버 메모리에만 보관하며 서버를 종료하면 삭제됩니다." : keyRetention;
  $("forget-demo").hidden = !(demo && options.demo_key?.saved);
  $("key-connect").textContent = register ? "데모 키 등록하고 연결" : demo ? "데모 키로 연결" : "키 확인하고 연결";
  const company = COMPANIES[demo ? demoProvider().company : $("key-provider").value] || "고른 회사";
  const { readable } = options.documents;
  const { used, total } = options.tokens;
  const scope = `일반 채팅에서 질문과 전송이 허용된 문서의 본문이 ${company}(으)로 전송됩니다. 핵심 정리나 이미지 분석을 요청하면 이미지도 보낼 수 있습니다. `
    + (readable > 0 ? `지금 볼 수 있는 보고서는 ${count(readable)}건입니다.`
      : "지금 내 등급으로 볼 수 있는 보고서가 없어, 이대로 연결하면 AI가 읽을 보고서가 없습니다.");
  $("key-scope").textContent = `${scope} ` + (total === null ? `누적 사용량은 ${count(used)}토큰입니다. 누적 상한이 없어 사용량에 따라 비용이 발생할 수 있습니다.`
    : `사용량 상한은 토큰 ${count(total)}개이며 지금까지 ${count(used)}개를 썼습니다.`);
}

function showWay() {
  const way = chosenWay();
  $("ollama-form").hidden = way !== "ollama";
  $("key-form").hidden = way !== "key" && way !== "demo";
  if (options) {
    showKeyScope();
    showButtons();
  }
}

function showButtons() {
  $("ollama-connect").disabled = working || !$("ollama-model").value;
  $("ollama-refresh").disabled = working;
  const demo = demoChosen();
  const needsKey = !demo || options.demo_key?.saved === false;
  $("forget-demo").disabled = working;
  const ready = azure.sync(chosenWay() === "key" && $("key-provider").value === "azure");
  $("key-connect").disabled = working || !ready || (needsKey && $("key-value").value.trim().length < 20) || !$("key-agree").checked;
  $("disconnect").disabled = working;
}

async function load({ quiet = false } = {}) {
  const [found] = await Promise.allSettled([readerOptions()]);
  if (found.status !== "fulfilled") {
    $("current").dataset.state = "none";
    status($("current-text"), `연결 상태를 확인하지 못했습니다: ${errorMessage(found.reason)}`, true);
    return false;
  }
  options = found.value;
  $("current-text").classList.remove("error");
  showCurrent();
  document.dispatchEvent(new CustomEvent("akasha:reader", { detail: { attached: options.attached || null } }));
  const open = options.setup === "open";
  $("locked-note").hidden = open;
  for (const part of document.querySelectorAll("[data-setup]")) part.hidden = !open;
  if (open) {
    fileCopyWithoutOllama();
    showOllama();
    showDemoWay();
    showKeyForm();
    showWay();
    showButtons();
    if (!quiet) status($("ollama-status"), "");
  }
  return true;
}

// One connect or disconnect at a time; the button that started it shows that it is busy.
async function change(button, note, payload, way, done) {
  if (working) return;
  working = true;
  button.setAttribute("aria-busy", "true");
  note.classList.remove("ok");
  showButtons();
  try {
    const answer = await connectReader(payload);
    if (answer.status === "failed") {
      const details = payload.provider === "azure" && azureErrors[answer.reason];
      status(note, details || failure(answer.reason, way), true);
    } else {
      status(note, done(answer));
      note.classList.add("ok");
    }
  } catch (error) {
    status(note, error instanceof ApiError ? errorMessage(error) : "화면에서 처리 중 오류가 발생했습니다.", true);
  } finally {
    working = false;
    button.removeAttribute("aria-busy");
    await load({ quiet: true });
    showButtons();
  }
}

function changeWay() {
  $("key-value").value = "";
  $("key-agree").checked = false;
  status($("key-status"), "");
  showWay();
}
for (const radio of document.querySelectorAll('input[name="way"]')) radio.addEventListener("change", changeWay);
$("key-provider").addEventListener("change", changeWay);
$("settings-panel").addEventListener("close", () => {
  $("key-value").value = "";
  $("key-agree").checked = false;
  if (options) showButtons();
});
$("key-value").addEventListener("input", showButtons);
$("key-agree").addEventListener("change", showButtons);
$("ollama-model").addEventListener("change", () => { showOllamaCapabilities(); showButtons(); });

$("ollama-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const model = $("ollama-model").value;
  if (!model) return;
  status($("ollama-status"), "모델을 불러와 확인하는 중입니다. 처음에는 1분쯤 걸릴 수 있습니다…");
  change($("ollama-connect"), $("ollama-status"), { provider: "ollama", model }, "ollama",
    (answer) => answer.visual_only ? "이미지 분석 전용 모델을 연결했습니다. PDF 원문에서 사용하세요."
      : `연결했습니다 (${answer.seconds}초). 질문 화면에서 ‘AI 챗봇’으로 물을 수 있습니다.`);
});

$("ollama-refresh").addEventListener("click", async () => {
  status($("ollama-status"), "다시 확인하는 중입니다…");
  if (await load({ quiet: true })) status($("ollama-status"), "목록을 새로 읽었습니다.");
});

$("key-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const field = $("key-value");
  const key = field.value.trim();
  const demo = demoChosen();
  if ($("key-connect").disabled || !$("key-agree").checked) return;
  field.value = "";   // the key leaves the page as soon as it is sent
  $("key-agree").checked = false;
  status($("key-status"), demo ? "데모 키를 확인하는 중입니다…" : "키를 확인하는 중입니다…");
  const payload = demo ? (options.demo_key?.saved === false ? { provider: "demo", key } : { provider: "demo" })
    : { provider: $("key-provider").value, key, ...($("key-provider").value === "azure" ? azure.payload() : {}) };
  change($("key-connect"), $("key-status"), payload, "key",
    () => "연결했습니다. 질문 화면에서 ‘AI 챗봇’으로 물을 수 있습니다.");
});

$("forget-demo").addEventListener("click", () => {
  if (options?.demo_key?.saved && window.confirm("데모 키를 삭제할까요? 이 키를 사용 중이면 연결도 끊깁니다.")) {
    $("key-agree").checked = false;
    change($("forget-demo"), $("key-status"), { provider: "forget_demo" }, "key", () => "데모 키를 삭제했습니다.");
  }
});

$("disconnect").addEventListener("click", () => {
  const note = options?.setup !== "open" ? $("current-text") : ($("key-form").hidden ? $("ollama-status") : $("key-status"));
  const hadKey = options?.attached?.external && !options?.demo_key?.active;
  change($("disconnect"), note, { provider: "none" }, "none",
    () => "연결을 끊었습니다." + (hadKey ? " 메모리에 있던 키도 함께 지웠습니다." : ""));
});

$("pull-copy").addEventListener("click", async () => {
  const button = $("pull-copy");
  try {
    await navigator.clipboard.writeText($("pull-command").textContent);
    button.textContent = "복사했습니다";
  } catch {
    getSelection().selectAllChildren($("pull-command"));   // no clipboard permission: leave the command selected
    button.textContent = "Ctrl+C로 복사하세요";
  }
});

document.addEventListener("akasha:settings-ai", () => {
  if (options && !working) void load({ quiet: true });
});

try {
  await openSession();
  await load();
} catch (error) {
  status($("current-text"), `화면을 시작하지 못했습니다: ${errorMessage(error)}`, true);
}
