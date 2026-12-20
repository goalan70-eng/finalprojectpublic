import { errorMessage, findNavigation, gradeEra } from "./api.js";
import { el, locationLabel, status } from "./dom.js";
import { currentSource } from "./source-state.js";

// Search one document from the original question at a time. Never fall back to
// an empty documents array, which would mean the entire library.
export function reviewDocuments(reading, scope, offered, versions) {
  const selected = new Set(scope);
  const seen = new Set([...(reading.served_documents || []),
    ...(reading.review_candidates || []).map(item => item.document_id)]);
  const documents = [];
  for (const source of offered) {
    if (selected.size ? !selected.has(source.id) : !seen.has(source.documentId)) continue;
    const saved = versions?.get(source.documentId);
    if (!saved || !currentSource(versions, saved)) continue;
    documents.push({ id: source.id, label: source.label, document_id: source.documentId, version: saved.version });
  }
  return documents;
}

export function reviewSearch(reading, repeat, session, viewer, checkSources, references) {
  if (!repeat || globalThis.AkashaStatic || reading.visual_read || reading.clarification) return null;
  const missing = reading.status === "hold" || reading.status === "failed"
    || (reading.status === "partial" && !reading.quotes?.length)
    || (reading.status === "candidates" && !reading.review_candidates?.length);
  if (!missing) return null;
  const documents = reviewDocuments(reading, repeat.reviewIds ?? repeat.scope, session.offered, session.versions);
  if (!documents.length) return null;
  references.review = documents;
  const era = gradeEra.value;
  const select = el("select", { "aria-label": "찾을 문서", required: "" },
    documents.length > 1 ? el("option", { value: "" }, "문서 선택") : null,
    ...documents.map(doc => el("option", { value: doc.id }, doc.label)));
  const input = el("input", { type: "search", "aria-label": "문서에서 찾을 단어", maxlength: "200",
    placeholder: "문서에서 찾을 단어", autocomplete: "off", required: "" });
  const note = el("p", { class: "note", role: "status" });
  const result = el("div", { class: "review-search-result" });
  const form = el("form", { role: "search", "aria-label": "질문한 문서에서 직접 찾기" },
    documents.length > 1 ? select : el("span", { class: "note" }, documents[0].label),
    el("div", { class: "row" }, input, el("button", { type: "submit", class: "secondary" }, "찾기")),
    el("div", { class: "review-actions" }, ...["목차", "부록", "분류", "정의"].map(term =>
      el("button", { type: "button", class: "link", onclick: () => {
        input.value = term;
        reset();
        form.requestSubmit();
      } }, term))), note, result);
  const details = el("details", { class: "review-more review-search" },
    el("summary", {}, "문서에서 직접 찾기"), form);
  let pending;
  function reset() {
    pending?.abort();
    result.replaceChildren();
    status(note, "");
  }
  async function find(offset) {
    reset();
    const term = input.value.trim();
    const doc = documents.find(item => item.id === select.value);
    if (!doc || !term) return status(note, "문서와 찾을 단어를 확인하세요.", true);
    const controller = new AbortController();
    pending = controller;
    const { signal } = controller;
    const active = () => !signal.aborted && details.isConnected && details.open && era === gradeEra.value;
    status(note, "본문을 찾고 있습니다…");
    try {
      const { pages } = await findNavigation(term, signal, [doc.id], { library: true, offset });
      if (!active()) return;
      const versions = await checkSources(signal);
      if (!active()) return;
      const page = pages[0];
      if (!versions || !currentSource(versions, doc) || (page &&
          (doc.document_id !== page.document_id || doc.version !== page.version))) {
        return status(note, "문서의 판본이나 열람 권한을 다시 확인하세요.", true);
      }
      if (!page?.match_count) return status(note, "일치하는 본문이 없습니다. 다른 단어로 찾아보세요.");
      status(note, `${page.match_index + 1} / ${page.match_count}곳`);
      const open = viewer.opens(el("button", { type: "button", class: "link", "aria-controls": "viewer-panel",
        onclick: () => void viewer.openEvidence(page) }, locationLabel(page.locator) + " 열기"), page);
      const previous = el("button", { type: "button", class: "link", onclick: () => void find(offset - 1) }, "이전 위치");
      const next = el("button", { type: "button", class: "link", onclick: () => void find(offset + 1) }, "다음 위치");
      previous.disabled = offset === 0;
      next.disabled = offset + 1 >= page.match_count;
      result.append(el("div", { class: "review-actions" }, open, ...(page.match_count > 1 ? [previous, next] : [])));
      if (page.preview) result.append(el("p", {}, page.preview));
      if (page.notice) result.append(el("p", { class: "note" }, page.notice));
      if (form.contains(document.activeElement)) open.focus({ preventScroll: true });
    } catch (error) {
      if (active()) status(note, errorMessage(error), true);
    }
  }
  details.addEventListener("toggle", () => { if (!details.open) reset(); });
  input.addEventListener("input", reset);
  select.addEventListener("change", reset);
  form.addEventListener("submit", event => { event.preventDefault(); void find(0); });
  function forPage(page) {
    const doc = documents.find(d => d.id === page.source_id && d.document_id === page.document_id
      && d.version === page.version);
    if (!doc) return null;
    return () => {
      reset();
      select.value = doc.id;
      details.open = true;
      input.focus();
    };
  }
  return { details, forPage };
}
