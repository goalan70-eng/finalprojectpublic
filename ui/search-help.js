import { $, el } from "./dom.js";
import { errorMessage } from "./api.js";

export function setupSearchHelp({
  chatTabs, chatView, targetScope, session, focusQuestion, setQuestion, runSearch,
  runFind, documentFinderRequest, clearSelectedSources, resetQuestionFilters,
}) {
  function useReportSearch(question) {
    $("kind-search").click();
    focusQuestion(question);
  }

  function showNoSearchMatch(turn) {
    const { question, scope, finder } = turn;
    const ids = turn.documentRoute?.picked ? [turn.documentRoute.picked.source_id] : turn.sharedIds ?? scope;
    const name = ids.length === 1 && targetScope.names.get(ids[0]);
    const range = "검색 범위 · " + (name || (ids.length ? `문서 ${ids.length}개` : "전체 문서"));
    const coverage = turn.result?.search_coverage ?? [];
    const revise = () => focusQuestion(question);
    const edit = searchAction("질문 수정", revise);
    if (!targetScope.offered.length) {
      turn.waitingForDocuments = true;
      const canAdd = !$("upload-file").disabled || !$("source").disabled;
      if (canAdd) {
        showSearchHelp("검색할 문서가 없습니다. 먼저 문서를 추가하세요.", "",
          searchAction("문서 추가", () => $("source-register").click(), true), edit);
      } else {
        showSearchHelp("문서 목록에서 열람 권한과 등록 상태를 확인하세요.", "",
          searchAction("문서 목록 확인", focusLibrarySearch, true), edit);
      }
      return;
    }
    // Registration updates the prompt, never sends the old question on its own.
    if (turn.waitingForDocuments) {
      showSearchHelp("문서가 준비됐습니다. 같은 질문으로 다시 검색하세요.", "", searchAction("다시 검색", () => {
        if (chatView.displayedChatTurn !== turn || !targetScope.offered.length || $("search-button").disabled) return;
        if (finder) return void runFind(question);
        if ($("question").value.trim() === question) setQuestion("");
        void runSearch(question);
      }, true), edit);
      return;
    }
    // A partial index is not evidence that the selected documents contain no match.
    if (coverage.some(item => item.state === "failed" || item.state === "cancelled")) {
      showSearchHelp("문서 처리가 중단됐습니다. 문서 목록에서 상태를 확인하세요.", range,
        searchAction("문서 목록 확인", focusLibrarySearch, true), edit);
      return;
    }
    const partial = coverage.some(item => item.state === "indexing");
    const indexing = coverage.some(item => ["queued", "waiting_for_text", "indexing"].includes(item.semantic?.state));
    if (partial || indexing) {
      showSearchHelp(partial ? "문서 처리 중입니다. 완료 후 다시 검색하세요."
        : "키워드 검색 결과가 없습니다. 임베딩 완료 후 다시 검색하세요.", range,
        searchAction("질문 불러오기", revise, true));
      return;
    }
    if (scope.length && scope.length < targetScope.offered.length) {
      const retryLabel = !session.guest && finder && (finder.tag || finder.excluded?.length)
        ? "문서 범위를 넓혀 다시 찾기" : "전체 문서에서 다시 검색";
      showSearchHelp("선택한 문서에 결과가 없습니다. 검색 범위를 넓혀 보세요.", range, searchAction(retryLabel, () => {
        if (targetScope.matches(scope)) clearSelectedSources();
        if (targetScope.filtered()) resetQuestionFilters();
        if (finder) {
          if (session.guest) return void runFind(question, documentFinderRequest(question, []));
          const { sources, ...body } = finder.body;
          void runFind(question, { ...finder, body });
          return;
        }
        $("kind-search").click();
        chatTabs.current().reuse = false;
        if ($("question").value.trim() === question) setQuestion("");
        void runSearch(question, { allDocuments: true });
      }, true), edit);
      return;
    }
    const title = finder ? "일치하는 문서가 없습니다. 다른 검색어를 입력해 보세요."
      : turn.result?.retrieval?.fallback ? "키워드 검색 결과가 없습니다. 문서에 쓰인 표현으로 바꿔 보세요."
      : "검색 결과가 없습니다. 핵심어만 입력해 보세요.";
    showSearchHelp(title, range, searchAction("질문 수정", revise, true),
      ...(session.guest && !finder ? [searchAction("문서 찾기", () => runFind(question))] : []));
  }

  function showSearchProblem(error, { edit, retry, question, structured }) {
    const revise = searchAction(structured ? "조건 수정" : "질문 수정", edit);
    if (error.code === "reader_unavailable" && !structured) {
      showSearchHelp("AI 연결이 끊겼습니다. 보고서 검색으로 전환하세요.", "",
        searchAction("보고서 검색으로 전환", () => useReportSearch(question), true));
    } else if (error.code === "empty_question") {
      showSearchHelp("찾을 단어나 지표명을 입력하세요.", "", revise);
    } else if (error.code === "clarification_expired") {
      showSearchHelp("이전 질문에 조건을 추가해 다시 보내세요.", "", revise);
    } else if (error.code === "source_state_changed" || error.code === "version_mismatch") {
      showSearchHelp("문서가 변경됐습니다. 최신 문서를 확인하고 다시 검색하세요.", "",
        searchAction("문서 목록 확인", focusLibrarySearch, true), revise);
    } else if (error.code === "not_found_or_denied" || error.httpStatus === 403
      || error.httpStatus === 404 || error.httpStatus === 409) {
      showSearchHelp("문서 목록에서 열람 권한과 등록 상태를 확인하세요.", "",
        searchAction("문서 목록 확인", focusLibrarySearch, true), revise);
    } else {
      const offline = error.code === "server_unreachable";
      const title = offline && !globalThis.AkashaStatic
        ? "서버 연결을 확인하고 다시 검색하세요."
        : "검색을 마치지 못했습니다. 잠시 후 다시 검색하세요.";
      const detail = offline || error.code === "internal_error" ? "" : errorMessage(error);
      showSearchHelp(title, detail, searchAction("다시 검색", retry, true), revise);
    }
  }

  return { useReportSearch, showNoSearchMatch, showSearchProblem };
}

export function clearSearchHelp() {
  $("search-help").hidden = true;
  $("search-help-actions").replaceChildren();
}

export function searchAction(label, action, primary = false) {
  return el("button", { type: "button", class: primary ? "" : "secondary", onclick: action }, label);
}

function focusLibrarySearch() {
  document.dispatchEvent(new Event("akasha:focus-library-search"));
}

export function showSearchHelp(title, detail, ...actions) {
  $("search-help-title").textContent = title;
  $("search-help-text").textContent = detail;
  $("search-help-text").hidden = !detail;
  $("search-help-actions").replaceChildren(...actions);
  $("search-help").hidden = false;
}

export function focusResearch() {
  const field = [...$("research-form").querySelectorAll("select:enabled, input:enabled")]
    .find(control => control.getClientRects().length);
  (field ?? $("mode-toggle")).focus();
}
