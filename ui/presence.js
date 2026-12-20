import { accountChannel, getRecoveryCode, leaveEntry, lockEntry, updatePresence } from "./api.js";
import { $, status } from "./dom.js";
import { replaceWorkspace } from "./page-exit.js";

export function showPresence(session) {
  const tab = crypto.randomUUID();
  const label = $("online-count");
  const lock = $("entry-lock");
  const failure = $("logout-feedback");
  lock.hidden = label.hidden = false;
  if (session.hosted_demo) {
    lock.classList.remove("icon-button");
    lock.removeAttribute("data-icon");
    lock.textContent = lock.title = "로그아웃";
    lock.setAttribute("aria-label", "로그아웃");
    $("hosted-recovery").hidden = false;
    const manual = $("manual-recovery");
    let timer;
    function clearCode() {
      clearTimeout(timer);
      manual.value = "";
      manual.hidden = true;
    }
    $("settings-panel").addEventListener("close", clearCode);
    $("copy-recovery").addEventListener("click", async () => {
      clearCode();
      let code;
      try {
        ({ code } = await getRecoveryCode());
      } catch {
        status($("recovery-feedback"), "복귀 코드를 가져오지 못했습니다. 다시 시도하세요.", true);
        return;
      }
      if (!$("settings-panel").open) return;
      try {
        await navigator.clipboard.writeText(code);
        status($("recovery-feedback"), "복사했습니다. 안전한 곳에 보관하세요.");
      } catch {
        if (!$("settings-panel").open) return;
        manual.value = code;
        manual.hidden = false;
        manual.select();
        status($("recovery-feedback"), "선택된 코드를 직접 복사하세요. 1분 뒤 화면에서 숨깁니다.");
        timer = setTimeout(clearCode, 60000);
      }
    });
  }
  let pending = false;
  let closed = false;
  async function refresh() {
    if (pending || closed) return;
    pending = true;
    try {
      const { online } = await updatePresence(tab);
      label.textContent = "접속 " + online + "명";
      label.dataset.ready = "";
    } catch {
      delete label.dataset.ready;
      label.textContent = "연결 확인 중";
    } finally {
      pending = false;
    }
  }
  void refresh();
  setInterval(refresh, 20000);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) void refresh(); });
  window.addEventListener("pagehide", () => {
    closed = true;
    if (!lock.disabled) leaveEntry(tab);
  });
  window.addEventListener("pageshow", event => {
    if (event.persisted) replaceWorkspace();
  });
  accountChannel?.addEventListener("message", event => {
    if (event.data === "entry-locked") replaceWorkspace();
  });
  lock.addEventListener("click", async () => {
    if (!window.confirm(session.hosted_demo
      ? "모든 탭에서 로그아웃할까요? 다시 열려면 설정의 데이터 관리·백업에서 개인 복귀 코드를 먼저 복사하세요."
      : "이 브라우저의 모든 Akasha 탭을 잠글까요? 등록한 문서는 유지되며 작성 중인 내용은 사라질 수 있습니다.")) return;
    lock.disabled = true;
    try {
      await lockEntry();
      accountChannel?.postMessage("entry-locked");
      replaceWorkspace();
    } catch {
      status(failure, "화면을 잠그지 못했습니다. 다시 시도하세요.", true);
      lock.disabled = false;
    }
  });
}
