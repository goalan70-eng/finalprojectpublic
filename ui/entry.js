const online = document.getElementById("online");
const form = document.getElementById("entry-form");
const password = document.getElementById("entry-password");
const show = document.getElementById("show-password");
const enter = form.querySelector("button[type=submit]");
const error = document.getElementById("entry-error");
const endpoint = "/api/v1/entry";
const recovery = document.getElementById("entry-recovery");
const code = document.getElementById("recovery-code");
recovery.addEventListener("toggle", () => { code.required = recovery.open; });
const messages = {
  invalid_credentials: "암호가 맞지 않습니다. 다시 입력하세요.",
  recovery_unavailable: "복귀 코드가 올바르지 않거나 보관 기간이 지났습니다.",
  login_throttled: "입력 횟수가 많습니다. 1분 후에 다시 시도하세요.",
  workspace_capacity: "이 서버의 작업공간이 모두 사용 중입니다. 기존 작업공간을 열었던 브라우저에서 접속하세요.",
};

function openApp() {
  if (["/login.html", "/entry.html"].includes(location.pathname)) location.replace("/index.html#ask");
  else location.reload();
}

async function state() {
  const response = await fetch(endpoint, { cache: "no-store", signal: AbortSignal.timeout(7000) });
  if (!response.ok) throw new Error();
  return response.json();
}

async function refresh() {
  try {
    const data = await state();
    if (data.unlocked && !enter.disabled) return openApp();
    online.textContent = "현재 접속 " + data.online + "명";
    if (data.hosted_demo) {
      recovery.hidden = false;
      const notice = document.getElementById("entry-notice");
      notice.hidden = false;
      notice.textContent = "문서와 태그는 처음 입장한 날부터 4일간 개인 작업공간에 보관됩니다. 같은 브라우저에서는 자동으로 이어집니다.";
      messages.workspace_capacity = "서버에 여유 공간이 부족합니다. 잠시 후 다시 시도하세요.";
    }
    online.dataset.ready = "";
  } catch {
    delete online.dataset.ready;
    online.textContent = "서버 연결 확인 중";
  }
}
void refresh();
setInterval(refresh, 10000);
document.addEventListener("visibilitychange", () => { if (!document.hidden) void refresh(); });

show.addEventListener("click", () => {
  const reveal = password.type === "password";
  password.type = reveal ? "text" : "password";
  show.textContent = reveal ? "숨김" : "표시";
  show.setAttribute("aria-pressed", String(reveal));
  password.focus();
});

form.addEventListener("submit", async event => {
  event.preventDefault();
  if (enter.disabled) return;
  enter.disabled = true;
  error.hidden = true;
  password.removeAttribute("aria-invalid");
  try {
    const body = JSON.stringify({ password: password.value, ...(recovery.open ? {recovery: code.value.trim()} : {}) });
    password.value = "";
    if (password.type === "text") show.click();
    const response = await fetch(endpoint, { method: "POST", headers: { "Content-Type": "application/json" },
      body, signal: AbortSignal.timeout(30000) });
    const data = await response.json();
    if (response.ok && data.status === "ready") {
      if ((await state()).unlocked) return openApp();
      error.textContent = "접속을 유지하려면 이 사이트의 쿠키를 허용하세요.";
    } else {
      error.textContent = messages[data.error] || "접속하지 못했습니다. 다시 시도하세요.";
      if (data.error === "invalid_credentials") password.setAttribute("aria-invalid", "true");
    }
  } catch {
    error.textContent = "서버에 연결하지 못했습니다. 잠시 후 다시 시도하세요.";
  }
  error.hidden = false;
  enter.disabled = false;
  password.focus();
});
