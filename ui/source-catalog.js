import { approvedDocuments, registrationStatus, registrationStatuses } from "./api.js";
import { cleanAutoTags } from "./document-filters.js";

async function readRegistration(id, signal) {
  try {
    // A failed job is a valid status. A broken or unavailable response is not evidence of failure.
    const detail = await registrationStatus(id, { signal, acceptFailed: true });
    return typeof detail.status === "string" ? detail : { status: "unknown" };
  } catch (error) {
    if (error.code === "not_found_or_denied") return { status: "denied" };
    return { status: "unknown" };
  }
}

// Several sources at once: one request for all of them (a source left out of the reply is not visible, as a refused
// one-source read says), or, from a server without that route, one request each as before.
export async function readRegistrations(ids, signal) {
  if (ids.length > 1) {
    try {
      const all = await registrationStatuses(signal);
      return ids.map(id => [id, all.get(id) ?? { status: "denied" }]);
    } catch {
      if (signal?.aborted) return [];   // superseded: the caller drops this read anyway
      // Older servers without the route, or a failed read: fall back to one request each.
    }
  }
  return Promise.all(ids.map(async id => [id, await readRegistration(id, signal)]));
}

// Keep catalog and registration state in page memory for the current principal.
export function setupSourceCatalog({ onUnavailable, beforeApply, onRemoved, onApplied }) {
  const sources = new Map(); // source_id -> registration and approved metadata
  const titles = new Map();  // document_id -> approved label
  const changedRegistrations = new Set();
  let ready = false;
  let topicRevision;
  let requestId = 0;

  function remember(source, detail) {
    const state = detail.status === "unsupported" ? "failed" : detail.status;
    if (source.state !== "failed" || state !== "failed") delete source.dismissedFailure;
    source.state = state;
    source.registrationVersion = detail.version;
    if (detail.access_grade) source.accessGrade = detail.access_grade;
    source.indexing = detail.indexing;
    source.semantic = detail.semantic;
    source.needsAiAnalysis = detail.needs_ai_analysis === true;
    source.textChars = typeof detail.text_chars === "number" ? detail.text_chars : null;
    source.pageCount = typeof detail.page_count === "number" ? detail.page_count : null;
    source.largeDocumentWarning = detail.large_document_warning === true;
    source.aiAnalysis = detail.ai_analysis && typeof detail.ai_analysis === "object" ? detail.ai_analysis : null;
    if (detail.document_id) {
      source.documentId = detail.document_id;
      titles.set(detail.document_id, source.label);
    }
  }

  function applyRegistration(source, detail) {
    remember(source, detail);
    if (source.state === "empty" && source.documentId) source.state = "denied";
  }

  async function refresh(source) {
    const detail = await readRegistration(source.id);
    if (sources.get(source.id) === source) applyRegistration(source, detail);
  }

  // Search hits are independent of catalog membership. Use the current principal's approved list.
  async function syncApprovedSources(signal, refreshExisting = false) {
    const request = ++requestId;
    const latest = () => request === requestId && !signal?.aborted;
    let documents;
    try {
      documents = await approvedDocuments(signal);
    } catch {
      if (!latest()) return;
      ready = false;
      onUnavailable();
      return;
    }
    if (!latest()) return;
    const wanted = documents.filter(({ id }) =>
      refreshExisting || !sources.has(id) || !ready || changedRegistrations.has(id));
    const checked = await readRegistrations(wanted.map(({ id }) => id), signal);
    // Commit only after all reads and the final abort check, so a superseded request cannot update the view.
    if (!latest()) return;
    const allowed = new Set(documents.map(document => document.id));
    const previousView = beforeApply();
    topicRevision = documents.topicRevision;
    for (const id of changedRegistrations) if (!allowed.has(id)) changedRegistrations.delete(id);
    for (const [id, source] of sources) {
      if (allowed.has(id)) continue;
      sources.delete(id);
      if (source.documentId) {
        onRemoved(source.documentId, id);
        titles.delete(source.documentId);
      }
    }
    for (const [catalogOrder, { id, label, format, tags, auto_tags: autoTags, own, access_grade, edition }] of documents.entries()) {
      const source = sources.get(id) || { id, state: "empty" };
      source.accessGrade = access_grade ?? "1";
      source.own = own === true;   // uploaded by this person: they may set its topics (the server checks again)
      source.originalLabel = label;
      source.edition = edition;
      source.label = edition ? `${label} · ${edition}` : label;
      if (source.documentId) titles.set(source.documentId, source.label);
      source.format = format;
      source.catalogOrder = catalogOrder;
      source.tags = Array.isArray(tags) ? tags.filter(tag => typeof tag === "string") : [];
      source.autoTags = cleanAutoTags(autoTags);
      sources.set(id, source);
    }
    for (const [id, detail] of checked) {
      const source = sources.get(id);
      if (changedRegistrations.delete(id) || source.state !== "pending") applyRegistration(source, detail);
    }
    const recovered = !ready;
    ready = true;
    onApplied(documents, previousView, recovered);
  }

  function noteRegistrationChanges(ids) {
    for (const id of ids) changedRegistrations.add(id);
  }

  return {
    sources, titles, remember, applyRegistration, refresh, syncApprovedSources, noteRegistrationChanges,
    get ready() { return ready; },
    get topicRevision() { return topicRevision; },
  };
}
