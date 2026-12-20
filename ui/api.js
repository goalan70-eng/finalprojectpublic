// Server routes for the Akasha web client.
// The browser never sends a principal, permission, collection or path.
import { replaceWorkspace } from "./page-exit.js";

export class ApiError extends Error {
  constructor(code, httpStatus = 0) {
    super(code);
    this.code = code;
    this.httpStatus = httpStatus;
  }
}

// How many times this page has followed a change of the user grade (app.js raises it as it starts each reset). Every
// request notes it as it starts, so a refused reply says whether it began before a reset this page already ran.
export const gradeEra = { value: 0 };
export const accountChannel = globalThis.location?.protocol.startsWith("http") && typeof BroadcastChannel === "function"
  ? new BroadcastChannel("akasha-account") : null;

let guestScopeReady = false;
let openingSession;
let questionHistory = false;
let defaultContextTurns;
let embeddingSearch = true;

// Keep the request header for older servers. The workspace also enforces its saved preference.
export function setEmbeddingSearch(enabled) {
  embeddingSearch = enabled;
}

export async function documentEmbeddingSettings() {
  return json("/api/v1/embeddings", { signal: AbortSignal.timeout(5000) });
}

export async function setDocumentEmbeddings(choice) {
  const result = await post("/api/v1/embeddings", choice);
  if (!["ask", "on", "off"].includes(result.embedding_choice)) throw new ApiError("invalid_response");
  return result;
}

function followAuthentication(response, body) {
  if (body?.guest === true && typeof body.principal === "string") guestScopeReady = true;
  if (response.status !== 401) return;
  if (body?.error === "entry_required") replaceWorkspace();
  if (body?.error === "login_required") replaceWorkspace("/login.html");
  if (body?.error === "workspace_required" && guestScopeReady) replaceWorkspace();
}

async function json(path, { acceptFailed = false, ...options } = {}) {
  const era = gradeEra.value;
  let response;
  try {
    response = await fetch(path, { credentials: "same-origin", cache: "no-store", ...options });
  } catch (error) {
    if (error.name === "AbortError") throw error;
    throw new ApiError("server_unreachable");
  }
  const body = await response.json().catch(() => null);
  followAuthentication(response, body);
  if (!response.ok || body?.status === "denied" || (!acceptFailed && body?.status === "failed")) {
    // The user grade changed while this request was out (design 2026-12-09 §4.4): the server keeps its reply. The page
    // clears what it shows and reads the lists again (app.js), whoever made the request.
    if (response.status === 409 && body?.error === "grade_changed") {
      window.dispatchEvent(new CustomEvent("akasha:grade-changed", { detail: { era } }));
    }
    const error = new ApiError(body?.error || body?.status || "request_failed", response.status);
    error.sourceId = body?.source_id;
    error.stage = body?.stage;
    throw error;
  }
  if (!body || typeof body !== "object") throw new ApiError("invalid_response", response.status);
  return body;
}

const editionRequests = new Set(["/api/v1/questions", "/api/v1/research/documents", "/api/v1/research/navigation",
  "/api/v1/research/extracts", "/api/v1/research/digests"]);
const post = (path, payload, signal, acceptFailed = false) => json(path, {
  method: "POST",
  headers: { "Content-Type": "application/json",
    ...(editionRequests.has(path) ? { "X-Akasha-Editions": "all" } : {}),
    ...(!embeddingSearch && (path === "/api/v1/questions" || path.startsWith("/api/v1/research/"))
      ? { "X-Akasha-Embedding-Search": "off" } : {}) },
  body: JSON.stringify(payload),
  signal, acceptFailed,
});

// Citation links come from the server; only this API's own relative paths are followed.
export function localUrl(url) {
  if (typeof url !== "string" || !url.startsWith("/api/v1/") || url.includes("..") || url.includes("\\")) {
    throw new ApiError("invalid_response");
  }
  return url;
}

export const feedbackSettings = enabled => enabled === undefined
  ? json("/api/v1/feedback/settings") : post("/api/v1/feedback/settings", { enabled });
export const voteOnAnswer = vote => post("/api/v1/feedback", vote);
export const clearFeedback = () => post("/api/v1/feedback/clear", { confirm: true });
export const claimShortcutHint = () => post("/api/v1/session/shortcut-hint", {});
export const setScanRecognition = enabled => post("/api/v1/ocr", { enabled });
export const fullOcr = (action, target) => post("/api/v1/ocr/full", { action, ...target }, AbortSignal.timeout(10000));
export const fullOcrStatus = () => json("/api/v1/ocr/full", { signal: AbortSignal.timeout(5000) });

export function openSession() {
  // The workspace and connection settings can start together, before a guest cookie exists.
  if (!openingSession) {
    openingSession = json("/api/v1/session").then(body => {
      if (body.api_version !== "v1") throw new ApiError("unsupported_api_version");
      questionHistory = body.question_history === true;
      defaultContextTurns = body.context_limits?.defaultTurns;
      return body;
    }).finally(() => { openingSession = null; });
  }
  return openingSession;
}

export async function workspaceTasks(signal) {
  const body = await json("/api/v1/workspace/tasks", { signal });
  if (body.status !== "ready" || !Array.isArray(body.tasks)) throw new ApiError("invalid_response");
  return body.tasks;
}

export function startVisualLayout(mode,sources,signal) {
  return post("/api/v1/research/visual-layout",{
    mode,sources:sources.map(r=>({evidence_id:r.evidence_id,version:r.version})),
  },signal);
}

export function visualLayoutStatus(url,signal) {
  return json(localUrl(url),{signal,acceptFailed:true});
}

export function visualLayoutAction(url,action) {
  return post(localUrl(url) + "/" + action,{},undefined,true);
}

export function listVisualEvidence(documents, limit, signal, question = "", deep = false, live = false) {
  return post("/api/v1/research/visual-index", {
    action: "list", limit, ...(documents.length ? { documents } : {}), ...(question ? { question } : {}),
    ...(deep ? {deep:true} : {}), ...(live ? {live:true} : {}),
  }, signal);
}

export function previewVisualRead(payload, signal) {
  return post("/api/v1/research/visual-read/preview", payload, signal);
}

export function discardVisualPreview(previewId) {
  return post("/api/v1/research/visual-read/discard", { preview_id: previewId });
}

export const cancelWorkspaceTask = (sourceId) =>
  post(`/api/v1/registrations/${encodeURIComponent(sourceId)}/cancel`, {});

export const loginAccount = (username, password) => post("/api/v1/login", { username, password });
export const logoutAccount = () => post("/api/v1/logout", {});
export const lockEntry = () => post("/api/v1/entry/lock", {});
export const getRecoveryCode = () => post("/api/v1/entry/recovery", {});
export const updatePresence = tab => post("/api/v1/entry/presence", { tab }, AbortSignal.timeout(8000));
export function leaveEntry(tab) {
  const data = new Blob([JSON.stringify({ tab, leaving: true })], { type: "application/json" });
  navigator.sendBeacon("/api/v1/entry/presence", data);
}
export const resetWorkspace = () => post("/api/v1/workspace/reset", { confirm: true });
export const discardFailedUpload = id =>
  post(`/api/v1/registrations/${encodeURIComponent(id)}/dismiss-failed`, { confirm: true });
export const removeGuestDocuments = sources => post("/api/v1/workspace/remove-documents", { sources, confirm: true });

const recommendationPath = documentId => `/api/v1/documents/${encodeURIComponent(documentId)}/topic-recommendations`;
export const topicRecommendations = (documentId, signal) => json(recommendationPath(documentId), { signal });
export const reviewPendingTopics = (documentId, revision, signal) =>
  post(recommendationPath(documentId), { review: true, revision }, signal);
export const setTagReview = (enabled, connection) => post("/api/v1/topics/auto-review", { enabled, connection });
export const auditTopics = (id, payload) => post("/api/v1/documents/" + encodeURIComponent(id) + "/topic-audit", payload);
export const confirmTopicRecommendation = (documentId, tagId, revision, signal, existingId, remember = false) =>
  post(recommendationPath(documentId), { tag_id: tagId, revision, existing_id: existingId,
    ...(remember ? { remember_alias: true } : {}) }, signal);
export const changeTopicAlias = (id, name, remove = false) =>
  post(`/api/v1/topics/${encodeURIComponent(id)}/aliases`, { name, remove });
export const matchTopics = (names, signal) => post("/api/v1/topics/matches", { names }, signal);
export const documentAiAnalysis = (sourceId, signal) =>
  json(`/api/v1/documents/${encodeURIComponent(sourceId)}/ai-analysis`, { signal });
export const analyzeDocumentWithAi = (sourceId, { confirm = true, confirm_large, force = false, max_pages,
  expected_model, expected_external } = {}, signal) =>
  post(`/api/v1/documents/${encodeURIComponent(sourceId)}/ai-analyze`, {
    confirm, force, expected_model, expected_external,
    ...(typeof confirm_large === "boolean" ? { confirm_large } : {}),
    ...(typeof max_pages === "number" ? { max_pages } : {}),
  }, signal);

export async function approvedDocuments(signal) {
  const body = await json("/api/v1/approved-documents", { signal });
  if (!Array.isArray(body.documents)) throw new ApiError("invalid_response");
  // uploads "open": the server keeps and registers any PDF, PPTX, DOCX, XLSX or CSV sent here; otherwise only approved bytes.
  return Object.assign(body.documents, { uploads: body.uploads === "open" ? "open" : "approved",
    topicRevision: body.topic_revision });
}

export async function sourceState() {
  const body = await json("/api/v1/source-state", { signal: AbortSignal.timeout(3000) });
  if (body.status !== "ready" || !Array.isArray(body.versions) || body.versions.some(entry =>
    typeof entry.document_id !== "string" || !/^[a-f0-9]{64}$/.test(entry.version)
      || typeof entry.current !== "boolean")) throw new ApiError("invalid_response");
  const versions = new Map(body.versions.map(entry => [entry.document_id, entry]));
  versions.topicRevision = body.topic_revision;
  versions.tagReview = body.tag_review;
  versions.ocr = body.ocr;
  if (body.embedding_choice) versions.embeddings = body;
  return versions;
}

// Whether this server can answer with the AI reading path and whether that sends text out. A server without the
// endpoint (older or fixture servers) is treated as having no reader.
export async function guestLocalModels() {
  const data = await json("/api/v1/guest-ollama", { signal: AbortSignal.timeout(15000) });
  if (!Array.isArray(data.models)) throw new ApiError("invalid_response");
  return data;
}

export async function saveReaderEffort(change) {
  const body = await post("/api/v1/reader-effort", change);
  if (!body.reasoning?.values) throw new ApiError("invalid_response");
  return body.reasoning;
}

export async function readerStatus(signal) {
  const body = await json("/api/v1/reader-status", { signal });
  if (body.status !== "ready" || typeof body.attached !== "boolean" || typeof body.external !== "boolean") {
    throw new ApiError("invalid_response");
  }
  return body;
}

// The start page: which AI can answer here (the three companies, the models the Ollama program on this PC holds),
// what is attached now, and how many reports an outside model may be given. Names and counts only.
export async function readerOptions(signal) {
  const body = await json("/api/v1/reader-options", { signal });
  if (body.status !== "ready" || !["open", "locked"].includes(body.setup) || !Array.isArray(body.providers)
    || !body.ollama || !Array.isArray(body.ollama.models) || !body.documents || !body.tokens) {
    throw new ApiError("invalid_response");
  }
  return body;
}

// Attach or detach the AI model. A typed key travels in this one request body to the local server and is kept
// nowhere in the page. The answer is `attached`, `detached` or `failed` with a short reason word.
export async function connectReader(payload) {
  let response;
  try {
    response = await fetch("/api/v1/reader", {
      method: "POST", credentials: "same-origin", cache: "no-store",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
    });
  } catch {
    throw new ApiError("server_unreachable");
  }
  const body = await response.json().catch(() => null);
  followAuthentication(response, body);
  if (!body || typeof body.status !== "string") throw new ApiError("invalid_response", response.status);
  if (!response.ok || body.status === "denied") throw new ApiError(body.error || "request_failed", response.status);
  return body;
}

// Which search answers here: "dense" (BGE-M3 fused with the word search) or the word search alone.
export async function searchStatus(signal) {
  const body = await json("/api/v1/search-status", { signal });
  if (body.status !== "ready" || !body.search || typeof body.search.mode !== "string") throw new ApiError("invalid_response");
  return body.search;
}

// The principal this server answers for and, in the simulated organization, its own role and part. `grade` is the
// user's access grade id and `grades` the choices [{id, name}] (design 2026-12-09 §4.4); a server without them gives
// null and [] here.
export async function identity(signal) {
  const body = await json("/api/v1/identity", { signal });
  if (body.status !== "ready" || typeof body.principal !== "string" || typeof body.attributes !== "object") {
    throw new ApiError("invalid_response");
  }
  const grades = Array.isArray(body.grades) ? body.grades.filter(item => typeof item?.id === "string"
    && /^[0-9]{1,2}$/.test(item.id) && typeof item.name === "string").map(({ id, name }) => ({ id, name })) : [];
  const known = grades.some(item => item.id === body.grade);
  return { ...body, grade: known ? body.grade : null, grades: known ? grades : [] };
}

// The first blocked document grade is independent of the user's viewing permissions.
export async function setExternalGrade(grade, signal) {
  const body = await post("/api/v1/identity/external-grade", { block_from: grade }, signal);
  if (body.status !== "ready" || body.external_policy?.block_from !== grade) throw new ApiError("invalid_response");
  return body.external_policy;
}

export async function setGrade(grade, signal) {
  const body = await post("/api/v1/identity/grade", { grade }, signal);
  if (body.status !== "ready" || body.grade !== grade) throw new ApiError("invalid_response");
  return body;
}

export const registrationStatus = (sourceId, { signal, acceptFailed = false } = {}) =>
  json(`/api/v1/registrations/${encodeURIComponent(sourceId)}`, { signal, acceptFailed });

// Every listed source's registration in one reply, by source id. A source the reply leaves out is not visible to
// this principal (as a refused one-source read). Servers without the route answer 404: the caller reads one by one.
export async function registrationStatuses(signal) {
  const body = await json("/api/v1/registrations", { signal });
  if (body.status !== "ready" || !Array.isArray(body.registrations)) throw new ApiError("invalid_response");
  return new Map(body.registrations.filter(item => typeof item?.source_id === "string").map(item => [item.source_id, item]));
}

// A ready report's first readable position, bound to its exact edition.
export const sourceOpening = (sourceId, signal) => json(`/api/v1/registrations/${encodeURIComponent(sourceId)}/opening`, { signal });
export const registerSource = (sourceId) => post("/api/v1/registrations", { source_id: sourceId });
// named: the server takes uploads without an approved list, and the file's name (without its extension) becomes the
// report's title there. Otherwise no file name leaves the page. grade: the report's access grade id, always sent (the
// server keeps a re-sent file's stored grade only when the header is missing). The reply's access_grade is the grade
// the report was registered at.
// topics (2026-12-09): the uploader's own topics, {topics: [ids], names: [new names]}; null lets the AI choose.
export const uploadSource = (file, named = false, grade = "1", topics = null, transfer = null, edition = null, review = null) => {
  const format = /\.([a-z0-9]+)$/i.exec(file.name)?.[1].toLowerCase() || "unknown";
  const headers = { "Content-Type": "application/octet-stream", "X-Document-Format": format, "X-Document-Grade": grade };
  const title = edition?.title ?? file.name.replace(/\.[^.]*$/, "").trim().slice(0, 200);
  if (named && edition?.replace) headers["X-Document-Replaces"] = edition.replace;
  if (named && title) headers["X-Document-Label"] = encodeURIComponent(title);
  if (named && topics) headers["X-Document-Topics"] = encodeURIComponent(JSON.stringify(topics));
  if (named && !topics && review) {
    headers["X-Topic-Review"] = review.mode;
    headers["X-Topic-Connection"] = review.connection;
  }
  if (transfer) return uploadProgress(file, headers, transfer);
  return json("/api/v1/uploads", { method: "POST", headers, body: file });
};

export const cancelRegistration = key => post(`/api/v1/registrations/${encodeURIComponent(key)}/cancel`, {});

function uploadProgress(file, headers, { signal, progress }) {
  return new Promise((resolve, reject) => {
    if (signal.aborted) return reject(new ApiError("registration_cancelled"));
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/v1/uploads");
    xhr.responseType = "json";
    for (const [name, value] of Object.entries(headers)) xhr.setRequestHeader(name, value);
    const abort = () => xhr.abort();
    signal.addEventListener("abort", abort, { once: true });
    xhr.upload.onprogress = event => {
      if (event.lengthComputable) progress(Math.floor(event.loaded * 100 / event.total));
    };
    xhr.onload = () => {
      const body = xhr.response;
      followAuthentication(xhr, body);
      if (xhr.status >= 400 || !body || body.status === "failed" || body.status === "denied") {
        const error = new ApiError(body?.error || "request_failed", xhr.status);
        error.sourceId = body?.source_id;
        reject(error);
      } else {
        resolve(body);
      }
    };
    xhr.onerror = () => reject(new ApiError("server_unreachable"));
    xhr.onabort = () => reject(new ApiError("registration_cancelled"));
    xhr.onloadend = () => signal.removeEventListener("abort", abort);
    xhr.send(file);
  });
}

// reader: true asks with the AI reading path, false without it; null leaves the field out, and the server then
// calls no model (the reading path runs only when the request asks for it).
// documents: approved-list ids chosen in the report selector; null asks over every report the server allows.
// Existing embedded callers can continue using the original positional arguments.
export function ask(request, ...legacy) {
  if (typeof request !== "string") return submitQuestion(request);
  const [limit, signal, context, reader, documents, shareWith, resultOrder, clarification, visualRead, contextTurns] = legacy;
  return submitQuestion({ question: request, limit, signal, context, reader, documents, shareWith,
    resultOrder, clarification, visualRead, contextTurns });
}

async function submitQuestion({
  question, limit, signal, context = true, reader = null, documents = null, shareWith = null,
  presentation,
  resultOrder = [], clarification = null, visualRead = null, textOnly = false, contextTurns = defaultContextTurns,
}) {
  // A turn handle selects the displayed answer. Older servers and the HTML engine use a boolean.
  const payload = (context && !visualRead) ? { question, limit } : { question, limit, reuse_context: false };
  if (questionHistory && ["executive", "detailed"].includes(presentation)) payload.presentation = presentation;
  if (questionHistory && !visualRead) payload.previous_turn = typeof context === "string" ? context : null;
  if (contextTurns !== defaultContextTurns) payload.context_turns = contextTurns;
  if (reader !== null) payload.reader = reader;
  if (reader === true && shareWith) {
    payload.share_with = shareWith;
    if (clarification && !visualRead) {
      payload.question = clarification.original;
      payload.clarification_reply = clarification.reply;
    }
    if (resultOrder.length && !visualRead) {
      const permitted = new Set(documents);
      payload.result_order = resultOrder.map(id => permitted.has(id) ? id : null);
    }
  }
  if (visualRead) payload.visual_read = visualRead;
  else if (textOnly) payload.text_only = true;
  if (documents !== null && documents.length) payload.documents = documents;
  const body = await post("/api/v1/questions", payload, signal);
  if (!Array.isArray(body.evidence) || (body.evidence.length > 0 && !body.generation)) {
    throw new ApiError("invalid_response");
  }
  return body;
}

export async function findNavigation(question, signal, documents = [], { library = false, offset } = {}) {
  const request = documents.length ? { question, documents } : { question };
  if (library) Object.assign(request, { library, offset });
  const body = await post("/api/v1/research/navigation", request, signal);
  if (body.status !== "ready" || !Array.isArray(body.pages) || !Array.isArray(body.cells)) {
    throw new ApiError("invalid_response");
  }
  return body;
}

export async function researchFilters(signal) {
  const body = await json("/api/v1/research/filters", { signal });
  if (body.status !== "ready" || !Array.isArray(body.documents) || !Array.isArray(body.filters)) {
    throw new ApiError("invalid_response");
  }
  return body;
}

export async function askResearch(request, signal) {
  const body = await post("/api/v1/research/queries", request, signal);
  if (body.status !== "ready" || !body.answer || !Array.isArray(body.answer.sources) || !Array.isArray(body.evidence)) {
    throw new ApiError("invalid_response");
  }
  return body;
}

// Documents about a question without a model (design 2026-12-09 document finder §6): request keys `question`,
// `sources` (approved-list ids), `year_from`, `year_to`, `language`, `doc_type`, `topic`, `exclude_topics`,
// `exclude_doc_types`. The server ranks only what this principal may read and checks versions.
export async function findDocuments(request, signal) {
  const body = await post("/api/v1/research/documents", request, signal);
  if (body.status !== "ready" || !Array.isArray(body.documents) || !Array.isArray(body.excluded)) {
    throw new ApiError("invalid_response");
  }
  return body;
}

// 핵심 정리 (2026-12-09): the AI reads one chosen report and writes its key points with quotes; one report per request.
export async function digestDocument(sourceId, signal) {
  const body = await post("/api/v1/research/digests", { document: sourceId }, signal);
  if (body.status !== "ready" || typeof body.document !== "string" || !body.reading || typeof body.reading !== "object") {
    throw new ApiError("invalid_response");
  }
  return body;
}

export async function reportExtracts(sources, focus, signal, { limit, numeric } = {}) {
  const body = await post("/api/v1/research/extracts", { sources, focus, limit, numeric }, signal);
  if (body.status !== "ready" || !Array.isArray(body.documents) || body.documents.length !== sources.length
      || body.documents.some((item, index) => item.source_id !== sources[index] || !Array.isArray(item.pages))) {
    throw new ApiError("invalid_response");
  }
  return body;
}

// Topic editing (design 2026-12-09 §8). Only a server whose principal is a topic editor answers these; it checks every
// write again. Malformed entries are left out; a description comes only with an editor-written editor topic.
export async function topicsList(signal) {
  const body = await json("/api/v1/topics", { signal });
  if (body.status !== "ready" || !Array.isArray(body.topics)) throw new ApiError("invalid_response");
  return body.topics.filter(topic => topic && typeof topic.id === "string" && typeof topic.name === "string"
    && (topic.kind === "ai" || topic.kind === "editor") && typeof topic.hidden === "boolean")
    .map(({ id, name, kind, hidden, description }) => ({ id, name, kind, hidden,
      description: kind === "editor" && typeof description === "string" ? description : "" }));
}

// The topics anyone may give a document (ids and shown names); for uploaders who are not topic editors too.
export async function topicChoicesList(signal) {
  const body = await json("/api/v1/topics/choices", { signal });
  if (body.status !== "ready" || !Array.isArray(body.topics)) throw new ApiError("invalid_response");
  return body.topics.filter(topic => topic && typeof topic.id === "string" && typeof topic.name === "string")
    .map(({ id, name, aliases }) => ({ id, name, aliases, kind: "choice", hidden: false, description: "" }));
}

export const saveTopicSetup = names => post("/api/v1/topics/setup", { names });

export async function addTopic(name, description, signal) {
  const body = await post("/api/v1/topics", description ? { name, description } : { name }, signal);
  if (typeof body.id !== "string") throw new ApiError("invalid_response");
  return body.id;
}

// change: {name?, description?, hidden?}
export const updateTopic = (id, change, signal) => post(`/api/v1/topics/${encodeURIComponent(id)}`, change, signal);

// documentId: the approved-list id. topicsOrNull: up to three topic ids ([] = no topic), or null to go back to automatic.
// A confirmed alias consumes the same slot as its representative.
export const setDocumentTopics = (documentId, topicsOrNull, signal, names = [], separate = [], connection = null) =>
  post(`/api/v1/documents/${encodeURIComponent(documentId)}/topics`,
    topicsOrNull === null ? { automatic: true, ...(connection ? { review: true, connection } : {}) } : names.length
      ? { topics: topicsOrNull, names, ...(separate.length ? { separate } : {}) } : { topics: topicsOrNull },
    signal);

export const citation = (url, signal) => json(localUrl(url), { signal });

export const artifacts = (url, signal) => json(localUrl(url), { signal });

const MESSAGES = {
  unsupported: "지원하지 않는 형식이거나 구조입니다.",
  unsupported_format: "지원하지 않는 형식입니다.",
  html_pdf_only: "HTML 버전에서는 PDF만 올릴 수 있습니다. PPTX·DOCX는 실행 폴더 판(Windows)에서 올리세요.",
  edition_target_changed: "대표 판본이 변경되었습니다. 문서 목록을 다시 확인한 뒤 등록하세요.",
  edition_grade_mismatch: "대체하려면 기존 문서와 같은 열람 등급을 선택하세요. 다른 등급은 별도 문서로 등록할 수 있습니다.",
  edition_already_registered: "이미 등록된 판본입니다. 검색 범위에서 해당 문서를 선택하세요.",
  upload_format_mismatch: "파일의 확장자가 승인 원본 형식과 다릅니다.",
  upload_too_large: "파일 업로드 한도는 64 MiB입니다.",
  too_large_workbook: "표가 너무 큽니다(셀 50만 개, 셀·행·병합 칸 합계 75만 개, 열 200개, 셀 하나 32,767자 등 한도 초과).",
  unreadable_text_encoding: "CSV 인코딩을 읽지 못했습니다(UTF-8 또는 CP949만 지원).",
  upload_incomplete: "파일 전송이 끝나지 않았습니다. 다시 시도하세요.",
  registration_failed: "원본을 처리하지 못했습니다.",
  invalid_request: "요청 형식이 올바르지 않습니다.",
  reader_setup_locked: "이 서버는 화면에서 AI 연결을 바꿀 수 없게 설정되어 있습니다.",
  local_io_failed: "서버의 로컬 파일 작업에 실패했습니다.",
  event_write_failed: "서버가 작업 기록 파일에 쓰지 못했습니다. 기록 파일의 경로와 쓰기 권한을 확인하세요.",
  unavailable: "이 서버에서 제공하지 않는 기능입니다.",
  source_read_failed: "원본 파일을 읽지 못했습니다.",
  source_digest_mismatch: "원본 파일의 해시가 승인 목록과 다릅니다.",
  registration_conflict: "같은 원본이 다른 권리·권한 설정이나 추출기 판본으로 이미 등록되어 있습니다. 기존 등록은 그대로입니다.",
  pdf_parse_failed: "PDF를 읽지 못했습니다. 파일이 열리는지 확인하고 암호가 없는 사본을 다시 등록하세요.",
  no_text_layer: "파일에서 글자를 찾지 못했습니다. 스캔 문서는 PDF로 등록해 주세요.",
  pdf_dependency_unavailable: "서버의 PDF 처리 구성요소가 준비되지 않았습니다.",
  database_operation_failed: "서버 저장소 작업에 실패했습니다.",
  empty_question: "검색할 단어가 있는 질문을 입력하세요.",
  not_found_or_denied: "이 근거를 열 수 없습니다. 권한이 없거나 존재하지 않습니다.",
  observation_revision_stale: "이 셀의 원문 판독값은 이전 판독 방식으로 저장되어 표시하지 않습니다. 쪽 원문과 원본 파일은 그대로 확인할 수 있습니다. 판독 갱신이 끝나면 같은 링크로 다시 열 수 있습니다.",
  office_parse_failed: "PPTX/DOCX/XLSX/CSV를 해석하지 못했습니다. 손상되었거나 지원 범위를 벗어난 구조입니다.",
  source_preview_unavailable: "원문 미리보기를 만들지 못했습니다. 원본 파일을 내려받아 확인하세요.",
  preview_mismatch: "미리보기의 판본이나 위치가 인용과 달라 표시하지 않았습니다.",
  version_mismatch: "검색 당시의 보고서 판본과 다릅니다. 다시 검색하세요.",
  source_state_changed: "질문 처리 중 원본 판본이 변경되었습니다. 다시 질문하세요.",
  clarification_expired: "이전 질문이나 문서가 변경됐습니다. 원래 질문에 기준을 덧붙여 다시 보내 주세요.",
  clarification_too_long: "원래 질문과 답을 합쳐 4,000자 이내로 줄여 주세요.",
  server_unreachable: "로컬 서버에 연결할 수 없습니다.",
  invalid_response: "서버 응답 형식이 올바르지 않습니다.",
  unsupported_api_version: "서버의 API 판본이 이 화면과 다릅니다.",
  workspace_capacity: "사용 중인 작업공간이 많습니다. 잠시 후 새로고침해 주세요.",
  workspace_required: "임시 작업공간을 열지 못했습니다. 브라우저에서 이 사이트의 쿠키를 허용해 주세요.",
  workspace_backup_busy: "백업이나 복원이 끝난 뒤 다시 시도하세요.",
  workspace_storage_limit: "저장 한도에 도달했습니다. 등록 실패 항목이나 불필요한 파일을 정리한 뒤 다시 시도하세요.",
  workspace_upload_too_large: "파일이 업로드 한도를 넘었습니다. 문서 추가 창에서 형식별 한도를 확인하세요.",
  workspace_upload_busy: "다른 파일을 등록 중입니다. 잠시 후 다시 올려 주세요.",
  workspace_queue_full: "등록 대기열이 가득 찼습니다. 잠시 후 다시 시도해 주세요.",
  workspace_catalog_limit: "문서를 등록할 검색 저장소가 가득 찼습니다. 작업공간을 초기화하거나 더 작은 문서를 사용해 주세요.",
  workspace_span_limit: "작업공간의 검색 색인 한도에 도달했습니다.",
  pdf_page_limit: "페이지 수가 데모 한도를 넘었습니다.",
  pdf_text_limit: "텍스트가 데모의 페이지 또는 문서 한도를 넘었습니다.",
  derived_storage_limit: "추출한 표와 텍스트가 문서별 저장 한도를 넘었습니다.",
  parser_time_limit: "문서 분석 시간이 한도를 넘었습니다.",
  parser_resource_limit: "문서 분석이 처리 자원 한도 안에서 끝나지 않았습니다.",
  registration_cancelled: "등록을 취소했습니다. 전송한 원본이 남아 있으면 다시 시도할 수 있습니다.",
  grade_changed: "등급이 바뀌어 결과를 지웠습니다.",
  local_reader_active: "로컬 챗봇이 연결되어 있어 차단 등급을 변경할 수 없습니다.",
  upload_grade_required: "파일 업로드는 5등급에서만 할 수 있습니다.",
  topic_choice_required: "비슷한 주제가 있습니다. 기존 주제를 쓰거나 별칭으로 등록하세요. 뜻이 다르면 ‘별도 주제로 추가’를 선택하세요.",
  invalid_topic: "이름이 다른 주제와 겹치거나 입력 조건을 벗어났습니다. 문서당 최대 3개, 새 이름은 15자, 별칭은 64자 이내로 입력하세요.",
  visual_consent_required: "페이지 이미지를 보내려면 전송할 페이지 확인 창에서 매 질문마다 직접 동의해야 합니다.",
  visual_read_unavailable: "이 서버에서는 AI 페이지 판독 기능이 꺼져 있거나 지원되지 않습니다. 로컬 원문 확인을 이용해 주세요.",
  visual_preview_expired: "미리보기 유효 시간이 지났습니다. 페이지를 다시 미리 보고 확인해 주세요.",
  visual_preview_replayed: "이미 전송한 미리보기입니다. 다시 보내려면 새로 미리보기를 열어 확인해 주세요.",
  visual_preview_stale: "문서 판본이나 등급이 변경되었습니다. 페이지를 다시 확인해 주세요.",
  visual_preview_mismatch: "질문이나 대상 문서가 미리보기와 달라졌습니다. 다시 미리 보고 확인해 주세요.",
  visual_payload_too_large: "페이지 이미지 크기가 전송 상한(4 MiB)을 초과했습니다.",
  external_sharing_not_allowed: "외부 전송이 허용되지 않은 문서입니다. 로컬 원문 확인을 이용해 주세요.",
  visual_renderer_unavailable: "서버에서 문서 이미지를 만들 수 없습니다.",
  visual_render_failed: "이미지를 준비하지 못했습니다. 해당 위치에서 자료를 확인해 주세요.",
  ai_analysis_consent_required: "AI 전용 문서 분석을 실행하려면 외부 전송 동의가 필요합니다.",
  ai_analysis_unavailable: "시각 판독을 지원하는 AI 모델이 연결되어 있지 않습니다. 먼저 AI를 연결해 주세요.",
  ai_analysis_reader_changed: "연결된 모델이 변경되었습니다. 원문을 다시 열어 분석할 모델을 확인하세요.",
  pdf_render_failed: "PDF 페이지를 이미지로 변환하지 못했습니다.",
};

export function errorMessage(error) {
  if (!(error instanceof ApiError)) return "화면에서 처리 중 오류가 발생했습니다.";
  const code = /^[a-z0-9_]{1,60}$/i.test(error.code) ? error.code : "unknown";
  const message = MESSAGES[code]
    || (error.httpStatus === 403 ? "세션이 인정되지 않습니다. 화면을 새로고침하세요." : "")
    || (error.httpStatus === 422 ? "보고서에서 내용을 추출하지 못했습니다." : "")
    || "요청을 처리하지 못했습니다.";
  return code === "server_unreachable" ? message : `${message} (코드: ${code})`;
}
