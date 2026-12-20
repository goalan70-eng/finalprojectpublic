import { accountChannel, documentEmbeddingSettings, setDocumentEmbeddings, setEmbeddingSearch } from "./api.js";
import { $, status } from "./dom.js";

export function setupEmbeddings(refreshEmbeddingProgress, pollMs) {
  const embeddingSearch = $("settings-embedding-search");
  const documentEmbeddings = $("settings-document-embeddings");
  let embeddingMode = null;
  let embeddingBusy = false;
  let preferEmbeddingSearch = true;
  let embeddingRevision = -1;
  let embeddingProgress = {};

  function embeddingStatus(active) {
    const { state, indexed, pages, failures } = embeddingProgress;
    if (state === "loading") return "임베딩 모델을 준비하고 있습니다.";
    if (state === "failed") return "모델을 불러오지 못해 키워드로 검색합니다.";
    if (!active) return "키워드로 검색합니다. 임베딩을 켜면 기존 문서도 처리합니다.";
    if (embeddingProgress.visual_failures) return "일부 그림과 표의 임베딩을 만들지 못했습니다.";
    if (embeddingProgress.visual_pending) return "그림과 표 처리 중 · " + embeddingProgress.visual_pending + "쪽 남음";
    if (state === "visual") return "이미지 검색용 임베딩을 사용합니다.";
    if (state === "indexing") return "문서 처리 중 · " + indexed + "/" + pages + "쪽"
      + (failures ? " · " + failures + "개 문서 실패" : "");
    if (failures) return "문서 " + failures + "개를 처리하지 못했습니다. 해당 문서는 키워드로 검색합니다.";
    if (state === "partial") return "일부 문서는 키워드로만 검색할 수 있습니다.";
    if (state === "ready") return pages ? "임베딩 완료 · " + pages + "쪽" : "모델 준비 완료 · 문서를 올리면 처리합니다.";
    return "기존 문서와 새로 올린 문서에서 필요한 임베딩을 만듭니다.";
  }

  function renderEmbeddings(mode) {
    embeddingMode = mode;
    const editable = ["on", "off", "ask"].includes(mode);
    const active = mode === "on" || mode === "available";
    $("document-embeddings-row").hidden = !editable;
    documentEmbeddings.checked = active;
    documentEmbeddings.disabled = embeddingBusy || embeddingProgress.state === "loading";
    status($("document-embeddings-note"), embeddingStatus(active));
    $("embedding-retry").hidden = embeddingProgress.state !== "failed" && !embeddingProgress.failures && !embeddingProgress.visual_failures;
    $("embedding-retry").disabled = documentEmbeddings.disabled;
    $("embedding-search-row").hidden = false;
    embeddingSearch.disabled = !active || embeddingBusy;
    embeddingSearch.checked = active && preferEmbeddingSearch;
    setEmbeddingSearch(embeddingSearch.checked);
    $("embedding-search-note").textContent = mode === "disabled"
      ? "서버에서 임베딩을 껐습니다. 사용하려면 서버를 다시 시작하세요."
      : mode === "unavailable" ? "사용할 수 있는 임베딩 모델이 없어 키워드로 검색합니다."
      : !active ? "문서 임베딩을 켜면 사용할 수 있습니다."
      : embeddingSearch.checked ? "문서와 답변 근거를 찾을 때 키워드와 질문의 의미를 함께 고려합니다."
      : "키워드로 검색합니다. 문서 임베딩은 계속 진행됩니다.";
  }

  function applyEmbeddingSettings(result) {
    if (embeddingBusy || result.embedding_revision < embeddingRevision) return;
    const previous = embeddingMode;
    const mode = result.embedding_choice || result.embedding_search;
    if (!mode) return;
    embeddingRevision = result.embedding_revision ?? 0;
    preferEmbeddingSearch = result.embedding_search_enabled ?? true;
    embeddingProgress = result.embedding_progress || (result.embedding_failed ? { state: "failed" }
      : previous === mode ? embeddingProgress : {});
    renderEmbeddings(mode);
    if (mode === "ask") {
      const loading = embeddingProgress.state === "loading";
      const failed = embeddingProgress.state === "failed";
      $("embedding-enable").disabled = $("embedding-skip").disabled = loading;
      $("embedding-enable").textContent = failed ? "다시 시도" : "임베딩 켜기";
      if (loading || failed) status($("embedding-setup-status"), embeddingStatus(false), failed);
    }
    if (mode !== "ask" && $("embedding-setup").open) $("embedding-setup").close();
    if (previous && previous !== "ask" && previous !== mode) void refreshEmbeddingProgress();
  }

  async function syncEmbeddings() {
    if (embeddingBusy || !["ask", "on", "off"].includes(embeddingMode)) return;
    try {
      applyEmbeddingSettings(await documentEmbeddingSettings());
    } catch { /* Keep the last confirmed choice until the next check. */ }
  }

  async function chooseEmbeddings(choice) {
    if (embeddingBusy) return;
    const { enabled, initial } = choice;
    const retry = enabled && embeddingMode === "on";
    embeddingBusy = true;
    documentEmbeddings.disabled = embeddingSearch.disabled = $("embedding-retry").disabled = true;
    $("embedding-enable").disabled = $("embedding-skip").disabled = true;
    const note = $(initial ? "embedding-setup-status" : enabled == null ? "embedding-search-note" : "document-embeddings-note");
    status(note, enabled && embeddingMode !== "on" ? "임베딩 모델을 준비하고 있습니다. 처음에는 시간이 걸릴 수 있습니다." : "설정을 적용하고 있습니다.");
    let error, result;
    try {
      result = await setDocumentEmbeddings(choice);
    } catch (problem) {
      error = problem;
    } finally {
      embeddingBusy = false;
      $("embedding-enable").disabled = $("embedding-skip").disabled = false;
    }
    if (error) {
      if (error.code === "embedding_unavailable") embeddingProgress = { state: "failed" };
      renderEmbeddings(embeddingMode);
      if (initial && error.code === "embedding_unavailable") $("embedding-enable").textContent = "다시 시도";
      status(note, error.code === "embedding_unavailable"
        ? "임베딩 모델을 준비하지 못했습니다. 키워드 검색은 사용할 수 있습니다."
        : "설정을 적용하지 못했습니다. 다시 시도해 주세요.", true);
    } else {
      applyEmbeddingSettings(result);
      accountChannel?.postMessage("embedding-settings");
      if (retry) void refreshEmbeddingProgress();
    }
  }

  documentEmbeddings.addEventListener("change", () => void chooseEmbeddings({ enabled: documentEmbeddings.checked }));
  $("embedding-retry").addEventListener("click", () => void chooseEmbeddings({ enabled: true }));
  embeddingSearch.addEventListener("change", () => {
    if (embeddingMode === "on") return void chooseEmbeddings({ search: embeddingSearch.checked });
    preferEmbeddingSearch = embeddingSearch.checked;
    renderEmbeddings(embeddingMode);
  });

  async function initEmbeddings(session) {
    if (!session.embedding_search) return;
    applyEmbeddingSettings(session);
    if (embeddingMode !== "ask") return;
    const dialog = $("embedding-setup");
    $("embedding-enable").onclick = () => void chooseEmbeddings({ enabled: true, initial: true });
    $("embedding-skip").onclick = () => void chooseEmbeddings({ enabled: false, initial: true });
    dialog.addEventListener("cancel", event => {
      event.preventDefault();
      void chooseEmbeddings({ enabled: false, initial: true });
    });
    dialog.showModal();
    const timer = setInterval(syncEmbeddings, pollMs);
    await new Promise(resolve => dialog.addEventListener("close", resolve, { once: true }));
    clearInterval(timer);
  }

  function update(settings) {
    if (settings.embedding_revision !== embeddingRevision) applyEmbeddingSettings(settings);
    if (documentEmbeddings.offsetWidth) void syncEmbeddings();
  }

  return { init: initEmbeddings, sync: syncEmbeddings, update };
}
