import { mountFeedback, setupFeedback } from "./answer-feedback.js";
import { setupAnswerPresentation } from "./answer-presentation.js";
import { setupAmountFormat } from "./amount-format.js";
import { setupAccessSettings } from "./access-settings.js";
import { setupReasoningSettings } from "./reasoning-settings.js";
import { errorMessage, openSession, readerStatus, researchFilters } from "./api.js";
import { setupGuestConnections } from "./guest-connections.js";
import { showPresence } from "./presence.js";
import { closeBook } from "./book-layer.js";
import { questionLength, setupChatComposer } from "./chat-composer.js";
import { setupChatConsent } from "./chat-consent.js";
import { selectedContextTurns, setupContextLimits } from "./chat-context.js";
import { setupTurnFetcher } from "./chat-fetch.js";
import { setupFollowUp } from "./chat-followup.js";
import { setupChatHistory } from "./chat-history.js";
import { setupChatRequests } from "./chat-requests.js";
import { setupChatRouting } from "./chat-routing.js";
import { setupChatTabs } from "./chat-tabs.js";
import { answerCopy, scrollToQuestion, setupThread } from "./chat-thread.js";
import { setupDocumentAnalysis, setupScanRecognition } from "./document-analysis.js";
import {
  appliedTopic, formatLabel, indexedTopic, makeFilters, reportedTopics,
} from "./document-filters.js";
import { setupDocumentLibrary } from "./document-library.js";
import { titleDifferences } from "./document-list.js";
import { setBulkSelection, setupDocumentRemoval, syncBulkSelection } from "./document-removal.js";
import { setupDocumentTopics } from "./document-topics.js";
import { $, el, status } from "./dom.js";
import { setupEmbeddings } from "./embedding-settings.js";
import { setupEvidenceView } from "./evidence-view.js";
import { initGuestBackup } from "./guest-backup.js";
import { protectWorkspace, replaceWorkspace } from "./page-exit.js";
import { setupQuestionScope } from "./question-scope.js";
import { setupRegistration } from "./registration.js";
import { setupReportDiscovery } from "./report-discovery.js";
import { setupReportReading } from "./report-reading.js";
import { initResearch } from "./research-form.js";
import { MAX_DIGEST, summaryLimit } from "./scope-picker.js";
import { clearSearchHelp, focusResearch, searchAction, setupSearchHelp, showSearchHelp } from "./search-help.js";
import { setupSearchResults, visualWarnings } from "./search-results.js";
import { initShortcutHint } from "./shortcut-hint.js";
import { setupSlashCommands } from "./slash-commands.js";
import { readRegistrations, setupSourceCatalog } from "./source-catalog.js";
import {
  checkReferences, currentSource, setupSourceChecks, stateNotice, versionsChanged,
} from "./source-state.js";
import { setupSourceWithdrawal } from "./source-withdrawal.js";
import { setupTaskStatus } from "./task-status.js";
import { setupTopicEditor } from "./topic-editor.js";
import { MAX_DOCUMENT_TOPICS, announceTopics, setupTopicHints, tagChoices } from "./topic-fields.js";
import { initTopicSetup } from "./topic-setup.js";
import { UPLOAD_GRADE } from "./upload-dialog.js";
import { closeViewer, keepReading, pruneViewerHistory, setViewerTitleHints, viewerSource, watchViewer } from "./viewer.js";
import { setupVisualReading } from "./visual-reading.js";

// Page-lifetime memory only. No localStorage, sessionStorage, IndexedDB or Cache API.
const sourceCatalog = setupSourceCatalog({
  onUnavailable: catalogUnavailable,
  beforeApply: catalogTopicView,
  onRemoved: (documentId, id) => drop(documentId, false, id),
  onApplied: catalogApplied,
});
const { sources, titles, remember, applyRegistration, refresh, syncApprovedSources, noteRegistrationChanges } = sourceCatalog;
const withdrawnDocuments = new Set();
let guestWorkspace = false;
let hostedDemo = false;
let guestRemoval = false;
let guestChat = null;
const chatRecipients = new Map([
  ["ollama", "이 PC의 Ollama"],
  ["openai", "OpenAI"], ["anthropic", "Anthropic(Claude)"], ["gemini", "Google(Gemini)"],
  ["azure", "Microsoft Azure OpenAI"],
]);
let scopeError = "";
const chatApprovals = new WeakMap();
let guestTopicRecommendations = false;
let guestTopicMatches = false;
let visualLayoutAvailable = false;
let visualReadAvailable = false;
let visualAuto = false;
let visualLayoutSearch = [];
let guestTaskStatus = false;
let guestBackupBusy = false;
let sourceNavigation = false;
const taskStatus = setupTaskStatus(ids => {
  noteRegistrationChanges(ids);
  void syncApprovedSources();
});
// A request lives on its tab. Only the active view owns the screen and its abort controllers.
const chatView = {
  searching: null, historyView: null, requesting: false, awaited: "",
  readingQuestion: "", serverContextTab: null, displayedChatTurn: null,
};
let composerReady = false;

function syncQuestionButtons() {
  const disabled = !composerReady || chatView.requesting || chatTabs.current().needsScope
    || (hasQuestionFilters() && !questionScope().length);
  const over = $("question").validity.customError;
  $("search-button").disabled = disabled || over;
  $("find-button").disabled = disabled || over;
  $("viewer-ask").disabled = !composerReady || chatView.requesting;
  $("skip-to-question").hidden = !composerReady;
}
let answerSources = [];
// Sources referenced by the visible panels must also be invalidated on a grade or revision change.
const reportReferences = { quoted: [], served: [], found: [], digest: [], review: [] };
let reader = { attached: false, external: false, model: null }; // the server's AI reading path (reader-status)
const syncReasoning = setupReasoningSettings(loadReader);
document.addEventListener("akasha:settings-ai", () => { if (guestWorkspace) void loadReader(); });
let wantedKind = null; // the answer kind a button of the book asked for, kept until the server says whether an AI is attached
let answerKind = "ai"; // "ai": AI 챗봇 (reading path) · "search": 보고서 검색 (no model)
const evidenceSources = new Map();
let knownVersions = null;
let stateUnavailable = false;
const CHECK_INTERVAL_MS = 4000;
const embeddings = setupEmbeddings(refreshEmbeddingProgress, CHECK_INTERVAL_MS);
const analysisPanel = setupDocumentAnalysis(sources, renderSources);
const updateScanRecognition = setupScanRecognition(() => {
  if (sourceFilter.value.trim()) library.updateSourceSearch(120);
}, taskStatus, () => {
  const source = viewedReport();
  return isHistorical(source) ? null : source;
});

async function refreshEmbeddingProgress() {
  try {
    const updates = await readRegistrations([...sources.keys()]);
    for (const [id, detail] of updates) {
      const source = sources.get(id);
      if (source && detail.status === "ready") applyRegistration(source, detail);
    }
    renderSources();
  } catch { /* The periodic source check retries while indexing. */ }
}

const chatEngine = globalThis.AkashaStatic;
const presentAnswer = setupAnswerPresentation();
setupAmountFormat($("settings-amount-unit"), $("amount-unit-note"));
const hasDraft = tab => tab.savedDrafts.length || (tab === chatTabs.current() ? $("question").value : tab.draft).trim();
const chatTabs = setupChatTabs({
  activate: (tab, previous) => activateChat(tab, previous),
  async canReopen(tab) {
    const versions = await checkSources(new AbortController().signal);
    if (!versions || access.resetting || stateUnavailable) return false;
    chatApprovals.delete(tab);
    return tab.turns.every(turn => turnAvailable(turn, versions));
  },
  hasDraft,
  discard(tab) {
    tab.pending?.controller.abort();
    tab.pending = null;
    chatEngine?.forgetConversation?.(tab.id);
    if (chatView.serverContextTab === tab) chatView.serverContextTab = null;
  },
  focusInput: () => document.dispatchEvent(new Event("akasha:focus-chat")),
});
chatEngine?.activateConversation?.(chatTabs.current().id);
let catalogChanged = false;
const research = initResearch({
  submit: plan => runSearch(plan.request.evidence_query ?? "", { structured: plan }),
  edit: () => cancelSearch(research.keepsPreview(viewerSource())),
  reload: reloadResearch,
  isPdf: doc => [...sources.values()].some(source =>
    source.documentId === doc.document_id && source.format === "pdf" && source.state === "ready"),
  coverage: showCoverage,
});

// The list is the operator-approved set. The state says what the KB lets this user read now.
const REASONS = {
  native_values_unavailable: "원본에 네이티브 수치 없음",
  native_unit_or_chart_structure_unavailable: "단위나 차트 구조를 확인하지 못한 차트 있음",
  scope_unavailable: "적용 범위를 확인하지 못함",
};
const reasonLabel = (code) => REASONS[code] || (/^[a-z0-9_]{1,60}$/.test(code) ? code : "사유 미제공");
let libraryTitleDifferences = new Map();
const titleOf = (item) => titles.get(item.document_id) || item.label
  || `제목 미확인 보고서 ${String(item.document_id).replace(/^[a-z]+-/, "").slice(0, 8)}`;

// ---- Source checks and registration ------------------------------------------

const { checkSources, checkWhenActive, checkOnResume, waitForChecks } = setupSourceChecks({
  paused: () => guestBackupBusy || (guestRemoval && removal.busy),
  hasGrade: () => access.grade !== null,
  checkIdentity: () => checkGrade(resultsShown()),
  requesting: () => chatView.requesting,
  fail: clearUnavailableSources, accept: acceptSources, onRecovery: sourcesRecovered,
  sources, readRegistrations, applyRegistration, renderSources,
});

const removal = setupDocumentRemoval({
  sources, grade: () => access.grade, isAvailable: () => sourceCatalog.ready && !stateUnavailable,
  isGuestRemoval: () => guestRemoval, getLibrary: () => library, renderSources,
  onFailureRemoved(id) {
    taskStatus.dismissFailure(id);
    registration.forgetFailure(id);
  },
  pausePolling() {
    taskStatus.connect(false);
    return waitForChecks();
  },
  resumePolling: () => taskStatus.connect(guestTaskStatus && !guestBackupBusy),
  syncApprovedSources, checkSources, pendingGradeReset: () => access.resetting,
  resetAfterRemoval() {
    if (research.active()) setMode("natural");
    else cancelSearch();
    resetQuestionContext();
  },
});

const isHistorical = source => source?.state === "ready" &&
  (source.edition?.startsWith("이전 판본") || knownVersions?.get(source.documentId)?.current === false);

function syncRegisterButton() {
  const current = sources.get($("source").value);
  $("register-button").disabled = !current || isHistorical(current) || current.state === "pending";
}

function renderSources() {
  updateVisualLayoutControls();
  const selector = $("source");
  const selected = selector.value;
  const available = sourceCatalog.ready && !stateUnavailable;
  const visible = available ? [...sources.values()] : [];
  $("guest-upload-notice").textContent = guestWorkspace && !hostedDemo && available && !visible.some(source => source.state === "ready")
    ? "서버를 재시작하면 등록한 문서와 대화가 모두 삭제됩니다." : "";
  selector.replaceChildren(...visible.map((source) =>
    el("option", { value: source.id }, `[${formatLabel(source.format)}] ${source.label}`)));
  if (available && sources.has(selected)) selector.value = selected;
  selector.disabled = visible.length === 0;
  // With open uploads a file is registered as it arrives; the picker is for listed reports not registered yet.
  $("register-form").hidden = upload.openUploads && visible.every(source => source.state === "ready");
  const offered = visible.filter(source => source.state === "ready");
  // Resolve names only against the current list. History stores IDs, including on inactive tabs.
  const counts = new Map();
  for (const { label } of offered) counts.set(label, (counts.get(label) ?? 0) + 1);
  const names = new Map(offered.map(({ id, label, format }) => [id,
    counts.get(label) > 1 && format ? `${label} · ${formatLabel(format)}` : label]));
  const namesChanged = names.size !== scopeNames.size || offered.some(({ id }) => names.get(id) !== scopeNames.get(id));
  scopeNames = names;
  libraryTitleDifferences = titleDifferences(visible);
  setViewerTitleHints(libraryTitleDifferences, titles);
  if (namesChanged) refreshCaptions();
  syncRegisterButton();
  for (const id of ["register-status", "upload-status"]) {
    const notice = $(id);
    notice.hidden = !available && Boolean(notice.dataset.document);
  }
  const availabilityChanged = Boolean(scopeOffered.length) !== Boolean(offered.length);
  scopeOffered = offered;
  syncViewerQuestion();
  renderScope({ availabilityChanged });
  library.refresh(visible);
  if (namesChanged && chatTabs.current().turns.length) renderChatHistory();
}

const filterTopics = source => guestTopicRecommendations
  ? (source.autoTags?.topic || []).filter(appliedTopic).map(topic => topic.name)
  : reportedTopics(source);

const visualReading = setupVisualReading({
  sources, chatTabs, canShareGrade: grade => canShareGrade(grade),
  capabilities: {
    get guestWorkspace() { return guestWorkspace; },
    get externalPolicy() { return access.externalPolicy; },
    get canRead() { return visualReadAvailable; },
    get busy() { return chatView.requesting; },
    isCurrent: source => knownVersions?.get(source.document_id)?.current && currentSource(knownVersions, source),
    get canLayout() { return visualLayoutAvailable; },
    get layoutResults() { return visualLayoutSearch; },
    get canSearch() { return sourceCatalog.ready && !stateUnavailable; },
  },
  verifyGrade: () => checkGrade(resultsShown()),
  openEvidence: item => openEvidence(item),
  runSearch: (...args) => runSearch(...args),
  startRequest: request => startRequest(request),
});
const { clearLayoutTasks, resetVisualRead, restoreLayoutTasks, updateVisualLayoutControls, visualBlockReason } = visualReading;
const {
  bindCaption, refreshCaptions, copyExcerpt,
  evidenceCard, visualEvidenceCard, excerptView, openEvidence, openListedReport, openReadingQuote, opens, setCurrent,
} = setupEvidenceView({
  sources, titleOf, analysisPanel, withdraw: id => withdraw(id),
  library: {
    get sortKey() { return library.sortKey; },
    render: () => renderLibraryView(), mark: id => markLibraryDocument(id),
  },
  visual: { ...visualReading, get available() { return visualReadAvailable; } },
  canInspectPlacement: () => access.grade === UPLOAD_GRADE,
});

const library = setupDocumentLibrary({
  catalog: {
    sources, isHistorical, checkSources, currentSource,
    isAvailable: () => sourceCatalog.ready && !stateUnavailable,
    get versions() { return knownVersions; },
    titles: () => libraryTitleDifferences,
  },
  filters: {
    get library() { return libraryFilters; },
    get draft() { return picker.draft; },
  },
  selection: removal,
  permissions: {
    get canEditTopics() { return canEditTopics; },
    get sourceNavigation() { return sourceNavigation; },
  },
  viewer: {
    openListedReport, opens, setCurrent, viewerSource,
    openMatch(item) {
      keepReading(item);
      const passage = item.notice ? "" : item.preview?.replace(/^…|…$/gu, "").trim();
      return openEvidence(item, passage);
    },
    openTopicRecommendations: (source, opener) => documentTopics.open(source, opener),
    closeTopicRecommendations: () => documentTopics.close(),
  },
  filterTopics, refreshFilterPicker: () => picker.refreshFilterPicker(),
  onRendered(summary) {
    picker.onLibraryRendered(summary);
    renderLibraryScope();
  },
});
const {
  renderLibraryView, clearSourceSearch, sourceFilter, sourceStateFilter, markLibraryDocument, topicLinks,
} = library;

let maxScopeChosen = 50;
let libraryFilters = makeFilters();
let scopeFilters = makeFilters();
let scopeOffered = [];
let scopeNames = new Map();
let canEditTopics = false;

// Bind to the current catalog and active tab. A scope or permission snapshot can expire during a request.
const scopeCatalog = {
  sources,
  visible: () => sourceCatalog.ready && !stateUnavailable ? [...sources.values()] : [],
  get offered() { return scopeOffered; },
  get names() { return scopeNames; },
  get differences() { return libraryTitleDifferences; },
  get unavailable() { return stateUnavailable || !sourceCatalog.ready; },
  isRemoved: removal.confirmed,
};
const {
  scopeChosen, scopePanel, picker, renderScope, renderLibraryScope, hasQuestionFilters, filteredReports, filterIds, questionScope,
  checkedScope, updateGuestExamples, resetQuestionFilters, restoreScope, matchesScope, noteScopeLoss,
  summarizeScope, scopeTitle, clearScopeError, clearSelectedSources,
} = setupQuestionScope({
  catalog: scopeCatalog, library, chatTabs, filterTopics, syncBulkSelection, setBulkSelection,
  session: {
    get guest() { return guestWorkspace; },
    get topicMatches() { return guestTopicMatches; },
    get displayedTurn() { return chatView.displayedChatTurn; },
  },
  scope: {
    get limit() { return maxScopeChosen; },
    get libraryFilters() { return libraryFilters; },
    set libraryFilters(value) { libraryFilters = value; },
    get filters() { return scopeFilters; },
    set filters(value) { scopeFilters = value; },
    get error() { return scopeError; },
    set error(value) { scopeError = value; },
  },
  syncQuestionButtons, finderFilters,
  chatScope: (...args) => chatScope(...args),
  syncChatApproval: () => syncChatApproval(),
  renderTargetDifference: (...args) => renderTargetDifference(...args),
  cancelSearch: keep => cancelSearch(keep),
  renderChatHistory: () => renderChatHistory(),
  refreshFound: () => refreshFound(),
  showNoSearchMatch: turn => showNoSearchMatch(turn),
  focusQuestion: (...args) => focusQuestion(...args),
  renderTopicTools: () => documentTopics.renderTopicTools(),
});

const topicSession = {
  get review() { return upload.review.state; },
  canReview: source => source.own && source.accessGrade === "1" && canShareGrade(source.accessGrade),
  get canEdit() { return canEditTopics; },
  get recommendations() { return guestTopicRecommendations; },
  get topicMatches() { return guestTopicMatches; },
};
const topicEditor = setupTopicEditor({ session: topicSession, sources, renderScope, syncApprovedSources });
const { loadSettingsTopics, loadTopicEditor } = topicEditor;
const topicHints = setupTopicHints(topicSession, topicEditor.refreshAliases);
const documentTopics = setupDocumentTopics({
  session: topicSession, catalog: scopeCatalog, renderScope, syncApprovedSources,
  refreshTopics: topicEditor.refreshTopics, opens, openEvidence, topicLinks, topicHints, separateChoices,
});
const closeTopicRecommendations = documentTopics.close;

function resetTopicRequests() {
  documentTopics.reset();
  topicEditor.reset();
  picker.resetAliases();
}

function catalogUnavailable() {
  if (research.active()) research.suspend("승인 원본 목록을 확인하지 못했습니다. 조건 목록을 새로고침하세요.");
  status($("catalog-status"), "문서 목록을 불러오지 못했습니다. 창을 닫고 ‘목록 다시 불러오기’를 누르세요.", true);
  $("catalog-recovery").hidden = false;
  renderSources();
}

$("catalog-retry").addEventListener("click", async ({ currentTarget: button }) => {
  button.disabled = true;
  button.textContent = "불러오는 중…";
  try {
    await syncApprovedSources(undefined, true);
    if (sourceCatalog.ready && stateUnavailable) await checkSources();
  } finally {
    button.disabled = false;
    button.textContent = "목록 다시 불러오기";
  }
});

function catalogTopicView() {
  const panel = documentTopics.view;
  return { panel, indexedValue: indexedTopic(sources.get(panel?.id))?.value };
}

function catalogApplied(documents, { panel, indexedValue }, recovered) {
  $("catalog-recovery").hidden = true;
  upload.showUploadMode(documents.uploads === "open");
  status($("catalog-status"), documents.length || upload.openUploads ? "" : "승인된 원본이 없습니다. 서버의 승인 목록을 확인하세요.");
  renderSources();
  if (panel?.recommend && panel === documentTopics.view && !documentTopics.editing
      && indexedValue !== indexedTopic(sources.get(panel.id))?.value) {
    void documentTopics.render(panel);
  }
  if (recovered && research.active() && !stateUnavailable && knownVersions) void research.refresh(knownVersions);
}

const canShareGrade = grade => Number(grade) < Number(access.externalPolicy?.block_from ?? "2");
function separateChoices(names, choices) {
  return names.filter(name => choices.has(name)).map(name => ({ name, tag_id: choices.get(name) }));
}

const registration = setupRegistration({
  sources, available: () => sourceCatalog.ready && !stateUnavailable,
  remember, refresh, reconcile, renderSources, syncApprovedSources,
  access: {
    get grade() { return access.grade; },
    get choices() { return access.choices; },
    get externalPolicy() { return access.externalPolicy; },
    get matchTopics() { return guestTopicMatches; },
    get tasks() { return guestTaskStatus; },
  },
  loadIdentity, taskStatus, canShareGrade,
  topics: { tagChoices, topicHints, separateChoices, maxTopics: MAX_DOCUMENT_TOPICS },
  noteRegistrationChanges, onLocalFailure: removal.noteLocalFailure,
  onUploaded(id, file) {
    removal.clearLocalFailure(file);
    library.noteUpload(id);
    renderSources();
  },
  onRegistered() {
    void loadCoverage();
    void checkSources();
  },
});
const upload = registration.dialog;

async function start() {
  try {
    const session = await openSession();
    hostedDemo = session.hosted_demo === true;
    if (session.entry_lock) showPresence(session);
    setupContextLimits(session.context_limits, () => {
      // A remembered approval covered the previous amount of conversation history.
      for (const tab of chatTabs.list()) chatApprovals.delete(tab);
      syncChatApproval();
      renderChatHistory();
    });
    setupFeedback(session.feedback);
    await embeddings.init(session);
    sourceNavigation = session.source_navigation === true;
    guestTaskStatus = session.guest === true && session.workspace_tasks === true;
    guestWorkspace = session.guest === true;
    guestRemoval = guestWorkspace && session.remove_uploads === true;
    guestChat = guestWorkspace && chatRecipients.has(session.guest_chat) ? session.guest_chat : null;
    $("answer-kinds").hidden = guestWorkspace;
    const switchable = guestWorkspace && Boolean(session.guest_connection);
    $("settings-tab-ai").hidden = guestWorkspace && !switchable;
    $("standard-connection").hidden = guestWorkspace;
    $("guest-connection").hidden = !switchable;
    if (switchable) setupGuestConnections(session.guest_connection, {
      busy: () => chatView.requesting || analysisPanel.running || registration.busy,
      changed: guestReaderChanged,
    });
    if (guestWorkspace) {
      if ($("viewer-toggle").getAttribute("aria-expanded") === "true" && !$("viewer-body").childElementCount) {
        $("viewer-toggle").click();
      }
      if (!switchable && $("settings-tab-ai").getAttribute("aria-selected") === "true") $("settings-tab-general").click();
      for (const trigger of document.querySelectorAll("#book-layer [data-open-ai]")) trigger.hidden = true;
    }
    guestTopicRecommendations = session.topic_recommendations === true;
    guestTopicMatches = session.topic_matches === true;
    upload.configure(session);
    maxScopeChosen = session.question_document_limit ?? 50;
    $("guest-workspace").hidden = !guestWorkspace;
    if (guestWorkspace) $("settings-privacy-documents").textContent =
      "서버를 재시작하거나 작업공간을 초기화하면 등록한 문서와 대화가 모두 삭제됩니다.";
    if (session.hosted_demo) {
      const until = new Date(session.workspace_expires * 1000).toLocaleString("ko-KR");
      const note = "문서와 태그는 " + until + "까지 보관합니다. 서버를 재시작하면 대화와 개인 API 키는 지워집니다.";
      $("settings-privacy-documents").textContent = $("workspace-reset-description").textContent = note;
      $("workspace-reset").dataset.release = "true";
      $("workspace-reset").textContent = "내 작업공간 삭제";
    }
    if ($("settings-server-data")) {
      $("settings-backup-info").hidden = false;
      $("settings-server-data").textContent = "양자내성 백업이 활성화된 통합 게스트 서버에서 내보내기와 복원을 사용할 수 있습니다.";
    }
    if (guestWorkspace && session.workspace_backup === true) initGuestBackup({
      archiveLimit: session.workspace_backup_bytes, refresh: () => replaceWorkspace(),
      setBusy: async busy => {
        guestBackupBusy = busy;
        $("workspace-reset").disabled = busy;
        taskStatus.connect(guestTaskStatus && !busy && !removal.busy);
        if (busy) await waitForChecks();
        else checkOnResume();
      },
    });
    visualLayoutAvailable = session.visual_layout === true;
    visualReadAvailable = session.visual_read === true;
    visualAuto = session.visual_auto === true;
    updateVisualLayoutControls();
    $("visual-index-button").hidden = session.visual_index !== true;
    $("visual-deep-button").hidden = session.visual_deep_replay !== true;
    // Which AI answers does not wait for every report's registration (one request each): the answer kinds and the
    // book's hand-over show the right state while the source list is still arriving. loadReader never throws.
    const readerLoaded = loadReader();
    await syncApprovedSources();
    if ([...sources.values()].some((source) => source.state === "unknown")) {
      status($("register-status"), "일부 원본의 등록 상태를 확인하지 못했습니다.", true);
    }
    await readerLoaded;
    await loadIdentity();
    taskStatus.connect(guestTaskStatus);
    if (typeof session.topic_setup === "boolean") {
      initTopicSetup(session.topic_setup, topicEditor.afterSetup);
    }
    initShortcutHint(session);
    composerReady = true;
    syncQuestionButtons();
    if (guestWorkspace && visualLayoutAvailable) void restoreLayoutTasks();
    $("structured-mode").disabled = false;
    $("original-mode").disabled = false;
    upload.enable();
    void loadCoverage();
    void checkSources();
    setInterval(checkWhenActive, CHECK_INTERVAL_MS);
    document.addEventListener("visibilitychange", checkOnResume);
    window.addEventListener("focus", checkOnResume);
    window.addEventListener("pageshow", checkOnResume);
  } catch (error) {
    status($("register-status"), `화면을 시작하지 못했습니다: ${errorMessage(error)}`, true);
    // The registration panel is folded; say it where the question is too.
    status($("search-status"), `화면을 시작하지 못했습니다: ${errorMessage(error)}`, true);
    $("register-summary").textContent = "화면을 시작하지 못했습니다.";
    // Nothing is coming: take the row shapes away rather than leave them looking busy.
    $("register-list").querySelector(".skeleton")?.remove();
  }
}

$("source").addEventListener("change", syncRegisterButton);

// ---- Question ---------------------------------------------------------------

function finderFilters() {
  const { tag, excluded, topics, type, format } = scopeFilters;
  return { tag, excluded: [...excluded], topics: [...topics], type, format };
}

function restoreQuestionTarget(ids, filters, needsScope = false, loss = null) {
  // Save any open picker against its own filters before restoring another conversation.
  library.sourceFacetPopover.hidePopover();
  chatTabs.current().needsScope = needsScope;
  scopeFilters = makeFilters(filters ?? {});
  restoreScope(ids, loss);
}

// Opening a document never changes the question scope. The explicit shortcut
// selects the viewed edition, leaving the draft and the normal send/consent path intact.
function viewedReport() {
  const item = viewerSource();
  if (!item || !sourceCatalog.ready || stateUnavailable || !knownVersions || !currentSource(knownVersions, item)) return null;
  return scopeOffered.find(source => source.documentId === item.document_id);
}
function syncViewerQuestion() {
  const frame = $("viewer-frame");
  $("viewer-ask").hidden = $("search-form").hidden || !frame || frame.hasAttribute("data-loading") || !viewedReport();
}
watchViewer(() => { $("viewer-ask").hidden = true; });
document.addEventListener("akasha:viewer-document", syncViewerQuestion);
$("viewer-ask").addEventListener("click", () => {
  const source = viewedReport();
  if (!source || $("search-form").hidden || chatView.requesting || picker.guardSubmit()) return;
  const ids = [source.id];
  const tab = chatTabs.current();
  if (!matchesScope(ids)) {
    tab.resend = null;
    tab.comparing = false;
    if (pendingClarification()) resetQuestionContext();
  }
  keepReading(viewerSource());
  restoreQuestionTarget(ids, filterIds(ids).length ? finderFilters() : {});
  clearScopeError();
  renderChatHistory();
  focusQuestion();
});

// Scope and connection can change while a consent dialog or a network request is pending.
const targetScope = {
  scopeTitle,
  get names() { return scopeNames; },
  get offered() { return scopeOffered; },
  get limit() { return maxScopeChosen; },
  set error(message) { scopeError = message; },
  get error() { return scopeError; },
  chosen: scopeChosen, filtered: hasQuestionFilters, matches: matchesScope,
  filters: finderFilters, restore: restoreQuestionTarget,
};
const chatSession = {
  get guest() { return guestWorkspace; },
  get provider() { return guestChat; },
  get externalPolicy() { return access.externalPolicy; },
  get reader() { return reader; },
  get answerKind() { return answerKind; },
};
const chatHistory = setupChatHistory({
  chatTabs, chatEngine, chatView, taskStatus, targetScope, session: chatSession,
  setMode, setQuestion, questionSelection, checkSources, currentSource, withdraw: id => withdraw(id),
  cancelSearch: keep => cancelSearch(keep), displayRequest: (tab, job) => requests.displayRequest(tab, job),
  showFailedRequest: tab => requests.showFailedRequest(tab), showAsked: question => showAsked(question),
  clearResults, presentTurn, revealResults, renderTargetDifference: () => renderTargetDifference(),
  renderThread: (...args) => renderThread(...args),
});
const { activateChat, renderChatHistory, pruneChatTurns } = chatHistory;

// A modal makes the workspace inert. Announce only the current result after it closes.
let deferredArrival = false;
document.addEventListener("close", () => {
  if (!deferredArrival || document.querySelector("dialog[open]")) return;
  deferredArrival = false;
  $("answer-arrival").textContent = "답변이 도착했습니다.";
}, true);

function clearResults(keepViewer = false) {
  hideSelectionAction();
  chatView.historyView?.abort();
  chatView.historyView = null;
  $("workspace-feedback").textContent = "";
  deferredArrival = false;
  $("answer-arrival").textContent = "";
  chatView.displayedChatTurn = null;
  renderChatHistory();
  visualLayoutSearch = [];
  updateVisualLayoutControls();
  showAsked();
  showPending();
  $("search-help").removeAttribute("data-follow-error");
  clearSearchHelp();
  withdrawnDocuments.clear();
  evidenceSources.clear();
  clearAnswer();
  clearFound();
  clearDigest();
  showReading(null);
  if (!keepViewer) closeViewer();
  for (const id of ["comparison-section", "evidence-section", "generation-notice"]) $(id).hidden = true;
  $("other-hits").hidden = true;
  $("other-evidence").hidden = true;
  $("other-evidence").replaceChildren();
  $("evidence-list").replaceChildren();
  $("evidence-notices").replaceChildren();
  $("comparison-body").replaceChildren();
}

function clearAnswer() {
  $("evidence-group").hidden = false;
  $("answer-summary-counts").before($("answer-actions"));
  $("answer-actions").replaceChildren();
  answerSources = [];
  $("answer-section").hidden = true;
  delete $("answer-section").dataset.related;
  $("answer-summary-counts").hidden = true;
  $("answer-summary-counts").setAttribute("aria-expanded", "false");
  $("answer-summary-counts").textContent = "";
  $("answer-summary-counts").removeAttribute("title");
  $("answer-citation-hint").textContent = "";
  // Chart replies borrow the comparison section so its controls and source links stay unique.
  if ($("answer-text").contains($("comparison-section"))) $("answer-section").after($("comparison-section"));
  $("answer-text").textContent = "";
  $("answer-meta").textContent = "";
  $("answer-model").textContent = "";
  $("answer-model").hidden = true;
  $("answer-section").append($("answer-method"));
  $("answer-method").querySelector("summary").textContent = "확인 방식";
  $("answer-section").querySelector(".answer-tools").before($("answer-citations"));
  $("answer-method").open = false;
  $("answer-method").hidden = true;
  $("research-result").replaceChildren();
  $("research-result").hidden = true;
  $("answer-citations").replaceChildren();
  if ($("comparison-body").querySelector("[data-kind=structured-comparison]")) {
    $("comparison-body").replaceChildren();
    $("comparison-section").hidden = true;
  }
}

function turnAvailable(turn, versions) {
  return turn.references.every(item => currentSource(versions, item))
    && (readingDependencies.get(turn) || []).every(item => currentSource(versions, item));
}

function invalidatePendingHistory() {
  chatTabs.forgetClosed();
  $("quote-target").close("cancel");
  $("question-route").close("cancel");
}

function applySourceState(versions) {
  const changed = versionsChanged(versions, knownVersions);
  if (changed) invalidatePendingHistory();
  // Discard answers produced before a revision once. A subsequent query may explicitly cite either edition.
  const prior = knownVersions;
  const review = changed ? new Map([...versions].map(([id, entry]) => [id,
    prior.get(id)?.current && !entry.current ? { ...entry, searchable: false } : entry])) : versions;
  knownVersions = versions;
  library.prune(review);
  pruneViewerHistory(item => currentSource(review, item), chatTabs.list().map(tab => tab.viewer));
  const checked = [...answerSources, ...reportReferences.quoted, ...reportReferences.served, ...evidenceSources.values(),
    ...reportReferences.found, ...reportReferences.digest, ...reportReferences.review, viewerSource()]
    .filter(Boolean);
  const { revoked, revised } = checkReferences(review, checked, drop);
  pruneChatTurns(turn => turnAvailable(turn, review));
  chatHistory.sourcesChecked();
  if (revoked || revised) stateNotice(revoked
    ? "접근할 수 없게 된 원본과 관련 결과를 지웠습니다."
    : "원본에 새 판본이 등록되어 이전 답과 관련 결과를 지웠습니다. 다시 질문하세요.");
  if ((revoked || revised) && !chatView.requesting && !$("search-status").classList.contains("error")) {
    if (!chatView.displayedChatTurn?.finder) status($("search-status"), "");
  }
  catalogChanged ||= Boolean(changed);
  if (changed) renderSources();
  if (changed) void checkGrade(resultsShown());
  if (changed && research.active() && sourceCatalog.ready) void research.refresh(versions);
  upload.review.sync(versions.tagReview);
  const newTopics = versions.topicRevision !== undefined && versions.topicRevision !== sourceCatalog.topicRevision;
  if ((catalogChanged || newTopics) && !chatView.requesting) {
    // Tag updates only need the list. Re-read each registration when a source changed.
    const refreshExisting = catalogChanged;
    catalogChanged = false;
    void syncApprovedSources(undefined, refreshExisting);
  }
}

function clearUnavailableSources() {
  invalidatePendingHistory();
  stateUnavailable = true;
  chatTabs.current().reuse = false;
  for (const tab of chatTabs.list()) {
    tab.viewer = null;
    tab.failure = null;
    tab.resend = null;
    tab.pending?.controller.abort();
    tab.pending = null;
  }
  pruneChatTurns(() => false);
  chatHistory.sourcesChecked();
  chatView.searching?.abort();
  clearResults();
  if (research.active()) research.suspend("원본의 상태를 확인하지 못했습니다. 연결을 복구한 뒤 새로고침하세요.");
  if (!chatView.requesting && !$("search-status").classList.contains("error")) status($("search-status"), "");
  renderSources();
  stateNotice("원본의 판본과 접근 권한을 확인하지 못해 결과를 지웠습니다. 연결이 복구되면 다시 질문하세요.", true);
}

function acceptSources(versions) {
  const recovered = stateUnavailable;
  stateUnavailable = false;
  if (versions.embeddings) {
    embeddings.update(versions.embeddings);
  }
  updateScanRecognition(versions.ocr);
  applySourceState(versions);
  return recovered;
}

function sourcesRecovered(versions) {
  renderSources();
  if (research.active() && sourceCatalog.ready) void research.refresh(versions);
  stateNotice(chatTabs.current().needsScope ? "" : "연결이 복구됐습니다. 다시 질문해 주세요.");
}

async function reloadResearch() {
  if (!research.active()) return;
  await syncApprovedSources();
  if (!sourceCatalog.ready || !research.active()) return;
  const versions = await checkSources();
  if (versions && research.active() && sourceCatalog.ready) await research.refresh(versions);
}

function setMode(mode, source = null) {
  if ($(`${mode}-mode`).getAttribute("aria-pressed") === "true" && !source) return;
  const wasResearch = research.active();
  cancelSearch(Boolean(source && source === viewerSource()));
  const usesResearch = mode !== "natural";
  $("search-form").hidden = usesResearch;
  syncViewerQuestion();
  $("research-form").hidden = !usesResearch;
  for (const name of ["natural", "structured", "original"]) {
    $(`${name}-mode`).setAttribute("aria-pressed", String(name === mode));
  }
  research.setOriginal(mode === "original");
  if (!usesResearch) return;
  if (!wasResearch) research.suspend("등록된 원본의 조건을 확인하고 있습니다.", false);
  if (source) research.useOriginalSource(source);
  if (!wasResearch) void reloadResearch();
}

function exploreOriginal(source = viewerSource()) {
  const current = source?.locator?.kind === "page" && sourceCatalog.ready && knownVersions
    && currentSource(knownVersions, source);
  setMode("original", current ? source : null);
}

$("natural-mode").addEventListener("click", () => setMode("natural"));
$("structured-mode").addEventListener("click", () => setMode("structured"));
$("original-mode").addEventListener("click", () => exploreOriginal());

// ---- Access grade and reader settings ----------------------------------------

// Shows or hides the topic editing controls (identity.can_edit_topics); the server decides every write.
function setTopicEditing(allowed) {
  if (canEditTopics === allowed) return;
  canEditTopics = allowed;
  if (!allowed) {
    topicEditor.reset();
    documentTopics.reset();
    $("topic-editor").hidden = true;
    announceTopics("");
  }
  renderSources();
}

const resultsShown = () => !$("asked-question").hidden || Boolean(viewerSource())
  || chatTabs.list().some(tab => tab.turns.length || tab.draft)
  || [...document.querySelectorAll("#chat-body > .card")].some(node => !node.hidden);

const willLoseChat = () => chatTabs.list().some(tab => tab.pending || tab.turns.length || hasDraft(tab));
protectWorkspace(() => willLoseChat() || $("chat-consent").open || $("question-route").open || upload.hasSelection);

const access = setupAccessSettings({
  isGuest: () => guestWorkspace, willLoseChat,
  setGuest(value) { guestWorkspace = value; },
  backupBusy: () => guestBackupBusy,
  upload, taskStatus, embeddings, analysisPanel, setTopicEditing,
  setVisualRead(available) {
    visualReadAvailable = available;
    updateVisualLayoutControls();
  },
  updateVisualLayoutControls, resetVisualRead, loadReader,
  updateRemovalControls(gradeChanged) {
    // The list may have arrived before the identity, including on a grade switch.
    if (gradeChanged && [...sources.values()].some(source => source.state === "failed")) renderLibraryView();
    else removal.updateDeleteTools();
  },
  resetConsent() {
    chatApprovals.delete(chatTabs.current());
    syncChatApproval();
  },
  resultsShown, reloadForGrade, resetTopicRequests, recoverTopics: topicEditor.afterSetup,
});

// Registration keeps this callback before the access controls are installed.
function loadIdentity() {
  return access.loadIdentity();
}

function checkGrade(shown) {
  return access.checkGrade(shown);
}

async function reloadForGrade() {
  invalidatePendingHistory();
  removal.clearLocalFailures();
  clearLayoutTasks();
  library.noteUpload(null);
  libraryFilters = makeFilters();
  sourceStateFilter.value = "";
  sourceFilter.value = "";
  clearSourceSearch();
  renderSources();
  cancelSearch();
  chatTabs.reset();
  showCoverage(0, 0);    // the counts of the earlier grade are not kept if they cannot be read again
  await syncApprovedSources(undefined, true);
  await loadIdentity();
  if (research.active()) await reloadResearch();
  void loadSettingsTopics();
  if (canEditTopics && !$("topic-editor").hidden) void loadTopicEditor(true);
  topicEditor.refreshAliases();
  void loadCoverage();
  void checkSources();
}

async function guestReaderChanged(result) {
  upload.review.sync(result.guest_connection.tag_review);
  closeTopicRecommendations();
  guestChat = result.guest_connection.visual_only ? null : result.provider;
  invalidatePendingHistory();
  for (const tab of chatTabs.list()) {
    chatApprovals.delete(tab);
    tab.reuse = false;
    tab.draftContext = null;
    tab.documentRouteReset = tab.viewed;
  }
  syncChatApproval();
  resetVisualRead();
  visualReadAvailable = result.visual_read === true;
  updateVisualLayoutControls();
  await Promise.all([loadReader(), checkGrade(resultsShown())]);
  upload.refreshUploadGrades();
  if (analysisPanel.sourceId) void analysisPanel.sync(analysisPanel.sourceId);
}

let readerLoad = 0;
async function loadReader() {
  const generation = ++readerLoad;
  try {
    const current = await readerStatus();
    if (generation !== readerLoad) return;
    reader = current;
    syncReasoning(reader);
    if (guestWorkspace && reader.reasoning) $("settings-tab-ai").hidden = false;
    if (reader.chat_available === false) reader.attached = false;
  } catch {
    if (generation !== readerLoad) return;
    syncReasoning(null);
    reader = { attached: false, external: false, model: null };
  }
  setAnswerKind(wantedKind ?? answerKind);
}

function setAnswerKind(kind) {
  answerKind = !guestWorkspace && reader.attached ? kind : "search";
  // Guest chat has a separate consent dialog. A preconfigured reader can send on Enter.
  const notice = $("external-reader-note");
  notice.hidden = answerKind !== "ai" || !reader.external;
  const model = String(reader.model || "").trim();
  const recipient = chatRecipients.get(model.split(":")[0]) || model;
  notice.textContent = notice.hidden ? "" :
    `외부 AI${recipient ? " (" + recipient + ")" : ""}에 질문과 전송이 허용된 문서의 본문을 보냅니다. 그림과 그래프는 이 기기에서 찾아 보여줍니다.`;
  const ai = $("kind-ai");
  ai.toggleAttribute("data-open-ai", !reader.attached);
  if (reader.attached) {
    ai.removeAttribute("aria-haspopup");
    ai.removeAttribute("aria-controls");
    ai.setAttribute("aria-pressed", String(answerKind === "ai"));
  } else {
    ai.removeAttribute("aria-pressed");
    ai.setAttribute("aria-haspopup", "dialog");
    ai.setAttribute("aria-controls", "settings-panel");
  }
  $("kind-search").setAttribute("aria-pressed", String(answerKind === "search"));
  $("search-button-label").textContent = reader.attached && answerKind === "ai" ? "AI에게 묻기" : "질문하기";
  $("search-button").title = $("search-button-label").textContent + " (Enter)";
  // The box's example follows the kind: a comparison for the AI to read and explain, or for 보고서 검색 a question
  // naming company, metric and period, the kind it can answer with a value (broad questions get source places only).
  if (guestWorkspace) updateGuestExamples();
  else $("question").placeholder = answerKind === "ai" ? "문서에 대해 질문하세요. /로 메뉴 열기" : "검색어나 질문을 입력하세요. /로 메뉴 열기";
  // Each answer kind offers the examples it can answer.
  for (const example of document.querySelectorAll("#question-examples .example")) {
    if (!guestWorkspace || example.dataset.kind !== "search") example.hidden = example.dataset.kind !== answerKind;
  }
}

// How many registered reports the condition search can use, said on its tab before it is opened.
// With nothing to choose at all the tab is hidden. Only the count shown changes; the server decides access.
function showCoverage(eligible, total) {
  const tab = $("structured-mode");
  tab.replaceChildren("조건 선택 검색", ...(eligible > 0 && eligible < total
    ? [el("span", { class: "tab-coverage" }, ` (보고서 ${total}건 중 ${eligible}건)`)] : []));
  tab.hidden = !eligible && tab.getAttribute("aria-pressed") !== "true";
}

async function loadCoverage() {
  try {
    const { documents, filters } = await researchFilters();
    const listed = new Set(documents.map(doc => doc.document_id));
    showCoverage(new Set(filters.map(row => row.document_id).filter(id => listed.has(id))).size, documents.length);
  } catch {
    // Servers without the condition API, or a failed check: the tab stays as it is.
  }
}

// The book's buttons (book.js sends "akasha:ask"): put the book away and leave the question box ready, with the
// answer kind asked for and, from the demonstration, its question filled in. Nothing is sent: the person presses Enter.
let handingOffBook = false;
document.addEventListener("akasha:ask", async (event) => {
  if (handingOffBook || !$("book-layer").open) return;
  handingOffBook = true;
  const { kind, question, origin } = event.detail;
  try {
    origin?.setAttribute("aria-busy", "true");
    if (kind === "ai" || kind === "search") wantedKind = kind;
    if (kind === "ai") await loadReader();
    if (!$("book-layer").open) return;
    if (wantedKind) setAnswerKind(wantedKind);
    if (question) fillExample(question);
    await closeBook(origin);
  } finally {
    origin?.removeAttribute("aria-busy");
    handingOffBook = false;
  }
});
$("kind-ai").addEventListener("click", () => {
  wantedKind = null;
  if (reader.attached) setAnswerKind("ai");
});
$("kind-search").addEventListener("click", () => {
  wantedKind = null;
  setAnswerKind("search");
});

// Keep pasted text intact so the author can choose what to trim.
const emptyQuestion = "질문을 입력하세요.";
function updateQuestionLength() {
  const field = $("question");
  const limit = Number(field.dataset.limit);
  const used = questionLength(field.value);
  const message = $("search-status");
  if (used && message.textContent === emptyQuestion) status(message, "");
  const over = used > limit;
  const note = $("question-length");
  note.hidden = used < limit * .9;
  note.classList.toggle("error", over);
  note.textContent = note.hidden ? "" : over
    ? `${limit.toLocaleString("ko")}자까지 전송할 수 있습니다. ${(used - limit).toLocaleString("ko")}자 줄여 주세요.`
    : `${used.toLocaleString("ko")} / ${limit.toLocaleString("ko")}자`;
  field.setCustomValidity(over ? note.textContent : "");
  field.setAttribute("aria-invalid", String(over));
  syncQuestionButtons();
}
for (const type of ["input", "filled"]) $("question").addEventListener(type, updateQuestionLength);
$("skip-to-question").addEventListener("click", () => {
  if (matchMedia("(max-width: 760px)").matches) $("mobile-nav").querySelector('[data-pane="chat"]').click();
  focusQuestion();
});

// Enter sends, Shift+Enter starts a new line. Enter that ends a Korean syllable (IME composition) only commits it.
$("question").addEventListener("keydown", (event) => {
  if (event.key !== "Enter" || event.shiftKey || event.isComposing || event.keyCode === 229) return;
  event.preventDefault();
  if (!$("search-button").disabled) $("search-form").requestSubmit($("search-button"));
});

for (const example of document.querySelectorAll("#question-examples .example")) {
  example.addEventListener("click", () => fillExample(example.textContent));
}

function fillExample(text) {
  const tab = chatTabs.current();
  if (tab.example === $("question").value) setQuestion(text);
  else focusQuestion(text);
  tab.example = text;
}

function questionSelection() {
  const field = $("question");
  return [field.selectionStart, field.selectionEnd, field.selectionDirection];
}

// Fills or empties the question box from script, which fires no input event; shell.js then refits the box.
function setQuestion(text, selection) {
  $("question").value = text;
  if (selection) $("question").setSelectionRange(...selection);
  if (!selection) {
    chatTabs.current().example = null;
    chatTabs.current().editedDraft = false;
  }
  $("question").dispatchEvent(new CustomEvent("filled"));
}

$("retry-original").addEventListener("click", () => {
  const retry = pendingResend();
  if (!retry || $("search-button").disabled || picker.guardSubmit()) return;
  void retryQuestion(retry);
});

$("search-form").addEventListener("submit", (event) => {
  event.preventDefault();
  if (picker.guardSubmit()) return;
  if ($("question").validity.customError) return updateQuestionLength();
  if (commands.submit()) return;
  const question = $("question").value.trim();
  if (!question) return status($("search-status"), emptyQuestion, true);
  const retry = pendingResend();
  if (retry && (retry.resultSummary || composer.sameResendScope(retry))) return retryQuestion(retry);
  if (pendingClarification()) return void replyToClarification(question, true);
  // The sent question moves up above its answer (showAsked); the box is free for the next one.
  setQuestion("");
  void runSearch(question);
});

$("question").addEventListener("input", () => {
  const tab = chatTabs.current();
  tab.example = null;
  tab.editedDraft = true;
  if (!$("question").value.trim()) tab.comparing = false;
  // Replacing the whole sentence may leave an edited question empty between keystrokes.
  if (tab.draftContext && !tab.draftContext.editing && !$("question").value.trim()) {
    tab.draftContext = null;
    renderChatHistory();
  }
  if (tab.resend && $("question").value.trim() !== tab.resend.request.question) {
    tab.resend = null;
    renderTargetDifference();
  }
  if (!hasQuestionFilters() || questionScope().length) clearScopeError();
});
const consent = setupChatConsent({
  chatTabs, targetScope, session: chatSession, chatApprovals, chatRecipients, questionScope,
  canShare: id => canShareGrade(sources.get(id)?.accessGrade),
  focusQuestion: text => focusQuestion(text), startRequest: request => startRequest(request),
});
const { chatScope, syncChatApproval, askGuest } = consent;
const composer = setupChatComposer({
  chatTabs, chatView, targetScope, session: chatSession, consent, questionSelection, setQuestion,
  renderChatHistory, discoveryResult: turn => discoveryResult(turn),
  documentSelectionIds: items => documentSelectionIds(items), filteredReports, clearScopeError,
  syncClarification: () => followUp.syncClarification(),
});
const { focusQuestion, saveDraft, hideSelectionAction, pendingResend, renderTargetDifference } = composer;
const routing = setupChatRouting({
  chatTabs, chatEngine, chatView, targetScope, session: chatSession, consent,
  checkedScope, filterIds, resetQuestionFilters, restoreScope, focusQuestion, renderChatHistory,
  discoveryResult: turn => discoveryResult(turn), groupFound: (items, turn) => groupFound(items, turn),
  filteredResults: items => filteredResults(items), documentItems: items => documentItems(items),
  documentSelectionIds: items => documentSelectionIds(items),
  documentFinderRequest: (...args) => documentFinderRequest(...args),
  startRequest: request => startRequest(request), runExtracts: (scope, options) => runExtracts(scope, options),
});
const { runSearch, retryQuestion, regenerateAnswer } = routing;
const followUp = setupFollowUp({
  chatTabs, chatView, targetScope, session: chatSession, consent, composer, routing,
  updateGuestExamples, setQuestion, documentItems: items => documentItems(items),
  titleOf, readableNote: (note, quotes) => readableNote(note, quotes),
});
const { resetQuestionContext, startFreshButton, pendingClarification, clarificationOptions,
  replyToClarification, supplementForm, readingText } = followUp;
const { useReportSearch, showNoSearchMatch, showSearchProblem } = setupSearchHelp({
  chatTabs, chatView, targetScope, session: chatSession, focusQuestion, setQuestion, runSearch,
  runFind: (...args) => runFind(...args), documentFinderRequest: (...args) => documentFinderRequest(...args),
  clearSelectedSources, resetQuestionFilters,
});
const fetchTurn = setupTurnFetcher({
  chatTabs, chatView, targetScope, renderChatHistory, showPending: message => showPending(message),
  documentItems: items => documentItems(items), groupFound: (items, turn) => groupFound(items, turn),
  visualSearchEnabled: () => visualAuto, isCurrent: pages => !knownVersions || pages.every(page => currentSource(knownVersions, page)),
});
const requests = setupChatRequests({
  chatTabs, chatView, targetScope, composer, history: chatHistory, research, taskStatus, fetchTurn,
  restoreScope, summarizeScope, setQuestion, syncQuestionButtons, clearResults,
  checkSources, currentSource, syncApprovedSources, stateNotice, sourceUnavailable: () => stateUnavailable,
  presentTurn, revealResults,
  openFirstVisual(result) {
    if (!visualLayoutAvailable || !result.visual_results) return;
    const candidates = [...result.evidence, ...(result.visual_results.uncertain || [])];
    if (candidates.length) void openEvidence(candidates[0]);
  },
  includeDependencies(items) { answerSources = [...answerSources, ...items]; },
  reloadResearch, retryQuestion, showSearchProblem,
});
const { startRequest, cancelSearch, showAsked, showPending } = requests;

function presentTurn(turn, signal, applied) {
  const { result, question, documentRoute: route, finder, scope } = turn;
  if (turn.extract) {
    showExtracts(turn);
    return;
  }
  if (finder) {
    const listing = documentItems(result.documents);
    const left = documentItems(result.excluded);
    reportReferences.found = turn.references;
    showFound(result, listing, left, turn);
    return;
  }
  if (route && !route.picked) {
    reportReferences.found = route.candidates.flatMap(item => item.pages);
    $("documents-title").textContent = "관련 문서";
    $("documents-body").replaceChildren(
      el("ul", { class: "routing-documents", "aria-label": "관련 문서" }, ...route.candidates.map(item => el("li", {},
        opens(el("button", { type: "button", class: "link", title: "원문 열기",
          onclick: () => void openEvidence(item.pages[0]) }, item.label), item.pages[0]),
        item.matched.length ? el("div", { class: "routing-tags" },
          ...item.matched.slice(0, 3).map(name => el("span", { class: "tag" }, name))) : null))),
      askWithButton(route.candidates));
    $("documents-section").hidden = false;
    status($("search-status"), "");
    return;
  }
  showResults(turn, signal, applied);
  presentAnswer(result);
  if (result.reading) readingDependencies.set(turn, [...reportReferences.quoted, ...reportReferences.served]);
  if (!applied && !$("answer-section").hidden && $("answer-text").textContent) {
    $("answer-actions").append(answerCopy($("answer-text"), result.answer?.sources, titleOf,
      $("answer-section").hasAttribute("data-related") ? () => relatedText(turn) : null));
  }
  mountFeedback(result);
  if (guestChat && result.reading?.status === "documents") {
    const read = result.reading;
    reportReferences.found = turn.references;
    showFound(read, documentItems(read.documents), documentItems(read.excluded), turn);
  }
  const related = result.relatedVisuals;
  if (related) {
    const {items, info} = related;
    const notices = visualWarnings(info);
    const pdfInScope = [...sources.values()].find(s => s.format === "pdf" && s.state === "ready"
      && (!scope.length || scope.includes(s.id)));
    const directPick = visualReadAvailable && pdfInScope && !visualBlockReason(pdfInScope) && (!items.length || info.uncertain?.length)
      ? el("button", { type: "button", class: "secondary visual-direct-select",
          "data-source-id": pdfInScope.id,
          onclick: event => void openListedReport(pdfInScope.id, pdfInScope.label, event.currentTarget) }, "원문에서 직접 선택")
      : null;
    if (items.length || info.pending || info.failed || notices.length || directPick) {
      $("evidence-section").hidden = false;
      $("evidence-notices").prepend(el("div", {class:"related-visuals"},
        el("strong", {}, "관련 시각 자료"), el("p", {class:"note"}, info.summary),
        ...notices, directPick, items.length ? el("ol", {class:"evidence"}, ...items.map(visualEvidenceCard)) : null));
      for (const item of items) {
        if (!evidenceSources.has(item.evidence_id)) evidenceSources.set(item.evidence_id, item);
      }
    }
  }
  if (visualLayoutAvailable) {
    const pages = [...(related?.items || []), ...(result?.evidence || []), ...(result?.visual_results?.uncertain || [])]
      .filter(item => item.locator?.kind === "page" && item.evidence_id && item.version);
    visualLayoutSearch = [...new Map(pages.map(item => [item.evidence_id, item])).values()].slice(0, 5);
    updateVisualLayoutControls();
  }
}

// Bring the first result into view and give it focus, so keyboard and screen reader users land on it.
function revealResults(moveFocus, arriving = false) {
  const focused = document.activeElement;
  if (arriving && (document.querySelector("dialog[open], :popover-open, #mode-toggle[aria-expanded=true]")
      || (focused && ![document.body, $("question"), $("search-button"), $("find-button")].includes(focused)))) {
    deferredArrival = Boolean(document.querySelector("dialog[open]"));
    const notice = $("search-status");
    if (!deferredArrival && (!notice.textContent.trim() || !notice.getClientRects().length)) {
      $("answer-arrival").textContent = "답변이 도착했습니다.";
    }
    return;
  }
  const writing = document.activeElement === $("question") && $("question").value;
  const section = ["search-help", "reading-section", "documents-section", "digest-section", "answer-section", "evidence-section", "comparison-section"]
    .map($).find(node => !node.hidden);
  if (!section) return;
  if (moveFocus && !writing) section.querySelector("h2").focus({ preventScroll: true });
  const asked = $("asked-question");
  const long = asked.querySelector(".question-expand") && asked.offsetHeight > $("chat-body").clientHeight * .42;
  const target = asked.hidden || long || section.hasAttribute("data-follow-error") ? section : asked;
  scrollToQuestion(target);
  // The comparison can arrive after the browser has clamped scrollTop to a short transcript.
  if (arriving && moveFocus && !writing && target === asked && !$("comparison-section").hidden) {
    $("comparison-note")?.setAttribute("data-follow-question", "");
  }
}

const reportSession = {
  chatTabs,
  get guestChat() { return guestChat; },
  get guestWorkspace() { return guestWorkspace; },
  get readerAttached() { return reader.attached; },
  get versions() { return knownVersions; },
  get offered() { return scopeOffered; },
  get displayedTurn() { return chatView.displayedChatTurn; },
};
const reportViewer = {
  captureSummaryButton: visualReading.captureSummaryButton,
  titleOf, bindCaption, copyExcerpt, openReadingQuote, opens, openEvidence, excerptView, withdrawnDocuments, withdraw,
  chooseReports() {
    if ($("search-form").hidden || chatView.requesting || picker.guardSubmit()) return;
    picker.openFilterPicker(true);
  },
};
const reportReading = setupReportReading({
  session: reportSession, viewer: reportViewer, references: reportReferences, sources, MAX_DIGEST,
  documents: {
    documentItems: raw => documentItems(raw),
    documentAnswer: (...args) => documentAnswer(...args),
    useQuestionDocuments: ids => useQuestionDocuments(ids),
  },
  actions: { clarificationOptions, supplementForm, startFreshButton, regenerateAnswer, readingText, readText: routing.readText,
    editBasis(reading, pages) {
      const turn = chatTabs.current().viewed;
      if (chatView.requesting || turn?.result?.reading !== reading) return;
      composer.editTurn(turn);
      setQuestion(turn.question + "\n" + pages + "의 집계 대상과 단위를 기준으로 비교해 줘. 같은 기준이 없으면 차이를 알려 줘.");
      focusQuestion();
    },
    continueSummary(reading) {
      const tab = chatTabs.current();
      const turn = tab.viewed;
      if (chatView.requesting || turn?.result?.reading !== reading) return;
      if (!selectedContextTurns()) return status($("search-status"), "설정에서 이전 대화 참조를 켜 주세요.", true);
      if (!turn.result.turn_id || turn.contextExpired) {
        return status($("search-status"), "참조할 수 있는 대화 기간이 지났습니다. 이미지를 다시 요약해 주세요.", true);
      }
      useQuestionDocuments(turn.scope, () => {
        tab.reuse = true;
        tab.documentRouteReset = null;
        renderChatHistory();
        focusQuestion();
      });
    },
  },
  cancelActiveSearch: () => chatView.searching?.abort(),
  checkSources, syncApprovedSources, clearResults, revealResults, reasonLabel,
});
const { clearDigest, showReading, readableNote } = reportReading;
const {
  askWithButton, clearFound, discoveryResult, documentFinderRequest, documentItems, documentAnswer,
  documentSelectionIds, filteredResults, groupFound, refreshFound, runExtracts, runFind, showExtracts,
  showFound, useQuestionDocuments, summarizeSelection,
} = setupReportDiscovery({
  session: reportSession, viewer: reportViewer, references: reportReferences, digest: reportReading,
  selection: {
    get limit() { return maxScopeChosen; },
    get names() { return scopeNames; },
    get offered() { return scopeOffered; },
    panel: scopePanel, checkedScope, questionScope, filterIds, restoreScope, clearScopeError, finderFilters,
    hasFilters: hasQuestionFilters, filtered: () => filteredReports(scopeFilters),
    setError(error) { scopeError = error; },
  },
  composer: { saveDraft, setQuestion, focusQuestion, renderChatHistory },
  startRequest, askGuest, showNoSearchMatch, MAX_DIGEST, summaryLimit,
});

const commands = setupSlashCommands({
  setQuestion, guard: () => picker.guardSubmit(),
  execute(command, query) {
    switch (command) {
      case "찾기": return runFind(query);
      case "요약": {
        const ids = checkedScope();
        if (!ids) return;
        if (query || (!ids.length && scopeOffered.length !== 1)) {
          return picker.openFilterPicker(true, { query, summarize: summarizeSelection });
        }
        return summarizeSelection();
      }
      case "위치": {
        const scope = checkedScope();
        if (scope) return startRequest({ question: query, scope, limit: Number($("limit").value),
          textOnly: true, readerMode: false, context: false });
        return;
      }
      case "표": return exploreOriginal();
      case "조건": return setMode("structured");
      case "근거":
        $("settings-open").click();
        $("limit").focus();
        return;
      case "질문": return runSearch(query);
    }
  },
});

const { showResults, archivedAnswer, relatedText } = setupSearchResults({
  session: {
    get guestChat() { return guestChat; },
    get guestWorkspace() { return guestWorkspace; },
    hasPriorComparison: () => chatTabs.current().turns.some(turn => turn.result?.answer?.comparison),
    hasCurrentPdf: () => [...sources.values()].some(source => source.state === "ready" && source.format === "pdf"
      && knownVersions?.get(source.documentId)?.current),
  },
  viewer: reportViewer,
  evidenceSources,
  setAnswerSources(items) { answerSources = items; },
  showReading, evidenceCard, visualEvidenceCard, showSearchHelp, searchAction, showNoSearchMatch,
  askWithButton, exploreOriginal, retryQuestion, runSearch, useReportSearch, focusResearch, reasonLabel,
});

// References read without a direct citation also expire when their document changes.
const readingDependencies = new WeakMap();
const renderThread = setupThread({
  focusQuestion, editTurn: composer.editTurn, restoreChatTurn: chatHistory.restoreChatTurn, viewer: reportViewer, documentItems,
  archivedAnswer, readingText,
  readingContent(turn) {
    const reading = turn.result.reading;
    // A response completed while reviewing another turn has not populated the active panels.
    if (!readingDependencies.has(turn)) {
      const { quoted, served } = reportReading.readingDetails(reading);
      readingDependencies.set(turn, [...quoted, ...served]);
    }
    return reportReading.readingContent(reading, { archived: true });
  },
});

// Registration and the viewer retain these callbacks during startup.
function withdraw(documentId) {
  return withdrawal.withdraw(documentId);
}

function reconcile() {
  return withdrawal.reconcile();
}

function drop(documentId, revised, sourceId) {
  return withdrawal.drop(documentId, revised, sourceId);
}

const withdrawal = setupSourceWithdrawal({
  sources, withdrawnDocuments, refresh, renderSources, research, reloadResearch,
  chatTabs, noteScopeLoss, pruneChatTurns, renderChatHistory, readingDependencies, invalidatePendingHistory, isGuest: () => guestWorkspace,
  isDisplayed: turn => turn === chatView.displayedChatTurn,
  redrawDiscovery(turn, result, documents, excluded) {
    if (documents.length) {
      showFound(turn.finder ? result : {}, documentItems(documents), documentItems(excluded), turn);
    } else {
      clearFound();
      status($("search-status"), "검색 결과에 남은 문서가 없습니다.");
    }
  },
  closePanels(documentId, sourceId) {
    if (documentTopics.view?.documentId === documentId) closeTopicRecommendations();
    if (analysisPanel.sourceId && (analysisPanel.sourceId === sourceId || sources.get(analysisPanel.sourceId)?.documentId === documentId)) {
      analysisPanel.hide();
    }
    if (viewerSource()?.document_id === documentId) resetVisualRead();
  },
  discardResults(documentId, message) {
    visualLayoutSearch = visualLayoutSearch.filter(item=>item.document_id!==documentId);
    clearLayoutTasks(documentId);
    updateVisualLayoutControls();
    for (const [id, item] of evidenceSources) if (item.document_id === documentId) evidenceSources.delete(id);
    if (answerSources.some(item => item.document_id === documentId)) clearAnswer();
    if ([...reportReferences.quoted, ...reportReferences.served].some(item => item.document_id === documentId)) showReading(null);
    if (reportReferences.review.some(item => item.document_id === documentId)) {
      $("reading-body").querySelector(".review-search")?.remove();
      reportReferences.review = [];
    }
    reportReferences.found = reportReferences.found.filter(item => item.document_id !== documentId);
    reportReferences.digest = reportReferences.digest.filter(item => item.document_id !== documentId);
  },
  clearUploadNotices(documentId) {
    for (const id of ["register-status", "upload-status"]) {
      if ($(id).dataset.document === documentId) upload.announce(id, "");
    }
  },
});

start();
