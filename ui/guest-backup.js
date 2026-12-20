const byId = (id) => document.getElementById(id);
const messages = {
  workspace_backup_busy: "작업공간에서 다른 요청을 처리 중입니다. 잠시 후 다시 시도하세요.",
  workspace_backup_empty: "먼저 원본을 등록하세요.",
  workspace_registration_incomplete: "올린 원본의 등록을 완료한 뒤 다시 시도하세요.",
  workspace_backup_limit: "백업이 이 서버의 크기 한도를 넘었습니다.",
  workspace_backup_disk_limit: "서버에 백업을 임시로 저장할 공간이 부족합니다.",
  workspace_storage_limit: "이 작업공간에 저장할 수 있는 원본 한도를 넘었습니다.",
  workspace_span_limit: "이 작업공간에 등록할 수 있는 원본 페이지 한도를 넘었습니다.",
  workspace_index_incompatible: "이 서버에서 사용할 수 없는 버전의 색인입니다.",
  workspace_backup_invalid: "백업, 개인키 또는 암호를 확인하세요.",
  workspace_backup_other_server: "백업의 발행 정보를 확인할 수 없습니다. 서버 관리자에게 발행 검증 키를 확인해 달라고 요청하세요.",
  workspace_required: "서버가 작업공간을 종료했습니다. 페이지를 새로고침하세요.",
};
const phases = {
  gather: "원본과 색인을 확인하는 중입니다.",
  encrypt: "백업을 압축하고 암호화하는 중입니다.",
  upload: "암호화 백업을 업로드하는 중입니다.",
  verify: "암호, 백업 무결성, 발행 정보를 확인하는 중입니다.",
  catalog: "원본과 검색 색인을 복원하는 중입니다.",
};
const MIB = 1024 * 1024;
const RECEIPT = "akasha-pqc-restore-result";

async function stageDownload(response, update) {
  const total = Number(response.headers.get("Content-Length"));
  if (!response.body || !Number.isSafeInteger(total) || total < 1) {
    throw new Error("서버에서 백업 파일 크기를 확인할 수 없습니다.");
  }
  if (!navigator.storage?.getDirectory) {
    if (total > 32 * MIB) {
      await response.body.cancel();
      throw new Error("대용량 백업에는 최신 Chrome 또는 Edge가 필요합니다.");
    }
    return {archive: await response.blob(), dispose() {}};
  }
  const storage = await navigator.storage.getDirectory();
  const folder = await storage.getDirectoryHandle("akasha-encrypted-backups", {create: true});
  const name = crypto.randomUUID() + ".akash";
  const dispose = () => folder.removeEntry(name).catch(() => {});
  try {
    const file = await folder.getFileHandle(name, {create: true});
    const target = await file.createWritable();
    let bytes = 0;
    await response.body.pipeThrough(new TransformStream({
      transform(chunk, controller) {
        bytes += chunk.byteLength;
        update(bytes, total);
        controller.enqueue(chunk);
      },
    })).pipeTo(target);
    if (bytes !== total) throw new Error("받은 백업 파일이 완전하지 않습니다. 다시 시도하세요.");
    return {archive: await file.getFile(), dispose};
  } catch (error) {
    await dispose();
    if (error.name === "QuotaExceededError") throw new Error("브라우저에 백업을 임시 저장할 공간이 부족합니다.");
    throw error;
  }
}

async function checked(response) {
  if (response.ok) return response;
  const body = await response.json().catch(() => ({}));
  throw new Error(messages[body.error] ?? "백업 요청을 처리하지 못했습니다.");
}

function save(file, filename) {
  const url = URL.createObjectURL(file);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function initGuestBackup({archiveLimit, refresh, setBusy}) {
  try {
    const message = sessionStorage.getItem(RECEIPT);
    if (message) {
      byId("workspace-feedback").textContent = message;
      sessionStorage.removeItem(RECEIPT);
    }
  } catch {
    // Completion is still announced in the open dialog when storage is disabled.
  }
  byId("settings-server-data").hidden = true;
  byId("settings-backup-state").textContent = "사용 가능";
  byId("settings-backup-info").dataset.available = "true";
  const section = byId("guest-backup");
  section.hidden = false;
  const notice = byId("guest-backup-status");
  const downloads = byId("guest-backup-downloads");
  const progress = byId("guest-backup-progress");
  let files = null;
  let receiving = false;

  function update(message, bytes, total) {
    notice.textContent = message;
    if (total > 0 && Number.isFinite(bytes)) {
      progress.max = total;
      progress.value = bytes;
    } else {
      progress.removeAttribute("value");
    }
  }

  async function sample() {
    const response = await fetch("/api/v1/workspace/backup-progress");
    if (!response.ok) return;
    const state = await response.json();
    if (!progress.hidden && !receiving && phases[state.phase]) update(phases[state.phase], state.bytes, state.total);
  }

  async function waitForCleanup() {
    // A streamed response can finish before the server releases its workspace lease.
    for (let attempt = 0; attempt < 50; attempt++) {
      try {
        const response = await fetch("/api/v1/workspace/backup-progress", {
          cache: "no-store", signal: AbortSignal.timeout(2000),
        });
        if (!response.ok || (await response.json()).phase === "idle") return;
      } catch { return; }
      await new Promise(resolve => setTimeout(resolve, 100));
    }
  }

  async function run(form, pending, task) {
    const buttons = section.querySelectorAll("form button");
    if (form.querySelector("button").disabled) return;
    for (const button of buttons) button.disabled = true;
    let reloading = false;
    progress.hidden = false;
    update(pending);
    const timer = setInterval(() => { void sample().catch(() => {}); }, 400);
    try {
      await setBusy(true);
      const afterCleanup = await task();
      clearInterval(timer);
      await waitForCleanup();
      if (afterCleanup) {
        afterCleanup();
        reloading = true;
      }
    } catch (error) {
      notice.textContent = error.message || "백업 요청을 처리하지 못했습니다.";
    } finally {
      clearInterval(timer);
      progress.hidden = true;
      if (!reloading) setBusy(false);
      receiving = false;
      for (const button of buttons) button.disabled = false;
    }
  }

  byId("guest-backup-export").addEventListener("submit", (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const password = byId("guest-backup-new-password").value;
    if (password !== byId("guest-backup-confirm-password").value) {
      notice.textContent = "두 암호가 일치하는지 확인하세요.";
      return;
    }
    form.reset();
    void files?.dispose();
    files = null;
    downloads.hidden = true;
    void run(form, "백업 파일을 만드는 중입니다.", async () => {
      const response = await checked(await fetch("/api/v1/workspace/export", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({password}),
      }));
      const encodedKey = response.headers.get("X-Akasha-Protected-Key");
      if (!encodedKey) throw new Error("보호된 개인키를 받지 못했습니다.");
      const key = Uint8Array.from(atob(encodedKey), (char) => char.charCodeAt(0));
      receiving = true;
      const backup = await stageDownload(response, (bytes, total) => update("암호화 백업을 받는 중입니다.", bytes, total));
      files = {...backup, key: new Blob([key], {type: "application/json"})};
      downloads.hidden = false;
      notice.textContent = "암호화 백업과 보호된 개인키를 각각 저장하세요.";
    });
  });

  byId("guest-archive-download").addEventListener("click", () => {
    if (files) save(files.archive, "akasha-workspace.akash");
  });
  byId("guest-key-download").addEventListener("click", () => {
    if (files) save(files.key, "akasha-recipient.akey");
  });

  byId("guest-backup-restore").addEventListener("submit", (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const archive = byId("guest-archive-input").files[0];
    const key = byId("guest-key-input").files[0];
    const password = byId("guest-backup-password").value;
    byId("guest-backup-password").value = "";
    void run(form, "백업을 확인하고 복원하는 중입니다.", async () => {
      if (archive.size > archiveLimit || key.size > 8 * 1024) {
        throw new Error("백업 또는 개인키 파일 크기를 확인하세요.");
      }
      let protectedKey;
      try {
        protectedKey = JSON.parse(await key.text());
      } catch {
        throw new Error("보호된 개인키 파일을 확인하세요.");
      }
      const metadata = new TextEncoder().encode(JSON.stringify({protectedKey, password}));
      const response = await checked(await fetch("/api/v1/workspace/restore", {
        method: "POST",
        headers: {"Content-Type": "application/octet-stream", "X-Akasha-Metadata-Length": String(metadata.length)},
        body: new Blob([metadata, archive]),
      }));
      const result = await response.json();
      form.reset();
      void files?.dispose();
      files = null;
      downloads.hidden = true;
      const details = [];
      if (result.index_pending) details.push("KURE 색인이 끝날 때까지 기본 검색을 사용합니다");
      if (result.term_pages_rebuilt) details.push(`검색 색인 ${result.term_pages_rebuilt}쪽 재생성`);
      if (result.semantic_pages_rebuilt) details.push(`의미 색인 ${result.semantic_pages_rebuilt}쪽 재생성`);
      if (result.semantic_pages_unavailable) details.push("의미 색인을 사용할 수 없어 키워드 검색으로 표시합니다");
      const message = `원본 ${result.documents}개를 복원했습니다.` + (details.length ? " " + details.join(", ") + "." : "");
      notice.textContent = message;
      try { sessionStorage.setItem(RECEIPT, message); } catch {}
      return refresh;
    });
  });
  window.addEventListener("pagehide", () => { void files?.dispose(); }, {once: true});
}
