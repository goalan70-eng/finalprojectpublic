import {
  accountChannel, errorMessage, gradeEra, identity, logoutAccount, resetWorkspace, setExternalGrade, setGrade,
} from "./api.js";
import { $, el, status } from "./dom.js";
import { stateNotice } from "./source-state.js";
import { replaceWorkspace } from "./page-exit.js";

export function setupAccessSettings({
  isGuest, setGuest, willLoseChat, backupBusy, upload, taskStatus, embeddings, analysisPanel,
  setTopicEditing, setVisualRead, updateVisualLayoutControls, resetVisualRead, loadReader,
  updateRemovalControls, resetConsent, resultsShown, reloadForGrade, resetTopicRequests, recoverTopics,
}) {
  let workspaceAuthenticated = false;
  let userGrade = null;
  let gradeChoices = [];

  // In the simulated organization the header names the user this server answers for, with role and part, because
  // which reports appear depends on them. Elsewhere the user is the server's own account name (corpus-dev-reader and
  // the like), which says nothing to the person at the screen, so the line stays hidden. The server decides access.
  async function loadIdentity() {
    let who;
    try {
      who = await identity();
    } catch {
      $("identity-note").hidden = true;
      setTopicEditing(false);
      return null;
    }
    setTopicEditing(who.can_edit_topics === true);
    if (userGrade !== null && userGrade !== who.grade) taskStatus.clear();
    workspaceAuthenticated = who.authenticated === true;
    setGuest(who.guest === true);
    $("logout-button").hidden = !workspaceAuthenticated;
    if (!savingPolicy) {
      externalPolicy = who.external_policy ?? null;
      setVisualRead(who.visual_read === true);
    }
    accountButton.disabled = workspaceAuthenticated;
    accountButton.querySelector(".account-name").textContent = workspaceAuthenticated ? who.principal : "게스트";
    accountButton.querySelector(".avatar").textContent = workspaceAuthenticated ? who.principal[0].toUpperCase() : "게";
    showGrade(who.grade, who.grades);
    const names = { role: "직급", part: "파트", department: "부서", project: "프로젝트" };
    // Korean names for the demo directory's values; any other value is shown as the directory writes it.
    const words = { staff: "사원", manager: "팀장", lead: "리드", intern: "인턴", executive: "임원",
      sales: "영업", battery: "배터리", market: "시장", technology: "기술", board: "경영" };
    const parts = Object.entries(names).filter(([kind]) => Array.isArray(who.attributes[kind]))
      .map(([kind, label]) => `${label} ${who.attributes[kind].map((value) => words[value] || value).join("·")}`);
    $("identity-note").textContent = `현재 사용자: ${who.principal}` + (parts.length ? ` · ${parts.join(" · ")}` : "")
      + (who.simulated ? " (가상 조직: 보이는 보고서가 직급·파트에 따라 다릅니다)" : "");
    $("identity-note").hidden = !(workspaceAuthenticated || who.simulated || parts.length);
    return who.grade;
  }

  // ---- 게스트 row: the user grade (design 2026-12-09 §4.4) -----------------------------------------------------------
  // Lead 2026-12-09: "왼쪽 아래에 게스트라 적혀 있고 거기서 등급을 선택 가능하도록". The row at the foot of the sources panel
  // names the user (게스트) and the grade; pressed, a list of the grades opens upward. Choosing one changes the grade of
  // this server (every screen on it follows), clears what is shown and reads the lists again. The server decides what
  // each grade may see, and refuses a reply to a request begun under the earlier grade (409 grade_changed).

  const accountButton = $("account-button");
  const gradeMenu = $("grade-menu");
  const settingsGrade = $("settings-grade");
  const blockLine = $("external-grade-line");
  let externalPolicy = null;
  let savingPolicy = false;
  let drag = null;
  const GRADE_CHANGED = "등급이 바뀌어 열린 대화와 원문 보기를 초기화했습니다.";
  let gradeBusy = false;

  // identity.grade and identity.grades: the row, the menu, the upload choices, the header note.
  function showGrade(grade, choices) {
    const changed = userGrade !== grade;
    userGrade = grade;
    gradeChoices = grade === null ? [] : choices;
    $("account").hidden = userGrade === null;
    // Keep the introduction reachable in workspaces without an account row.
    const book = $("book-open");
    if (userGrade === null && $("account").contains(book)) document.querySelector(".workspace-nav").append(book);
    if (userGrade !== null && !$("account").contains(book)) $("settings-open").before(book);
    if (userGrade === null) closeGradeMenu(false);
    const name = gradeChoices.find(choice => choice.id === userGrade)?.name ?? "";
    $("account-grade").textContent = name;
    $("workspace-grade").textContent = name ? "게스트 · " + name : "게스트";
    // The whole name, also where the folded corner shows the grade alone.
    const accountName = accountButton.querySelector(".account-name").textContent;
    accountButton.setAttribute("aria-label", workspaceAuthenticated ? `${accountName} · ${name}` : `게스트 · ${name}, 내 등급 바꾸기`);
    accountButton.title = workspaceAuthenticated ? `${accountName} · ${name}` : "내 등급 바꾸기";
    gradeMenu.replaceChildren(...gradeChoices.map(choice => el("li", { role: "option", id: `grade-option-${choice.id}`,
      "data-grade": choice.id, "aria-selected": String(choice.id === userGrade) }, choice.name)));
    $("settings-grade-form").hidden = !gradeChoices.length;
    if (settingsGrade.childElementCount !== gradeChoices.length) {
      settingsGrade.replaceChildren(...gradeChoices.map(({ id, name }) => el("label", {},
        el("input", { class: "visually-hidden", type: "radio", name: "access-grade", value: id,
          "aria-label": name, "aria-describedby": `grade-permission-${id}` }),
        name, el("small", {}, "내 등급"), el("span", { class: "grade-permission", id: `grade-permission-${id}` }))));
    }
    syncSettingsGrade();
    updateRemovalControls(changed);
    upload.updateGradeChoices();
  }

  const gradeOptions = () => [...gradeMenu.querySelectorAll("[role=option]")];

  function markGrade(option) {
    for (const node of gradeOptions()) node.toggleAttribute("data-active", node === option);
    if (option) gradeMenu.setAttribute("aria-activedescendant", option.id);
    else gradeMenu.removeAttribute("aria-activedescendant");
  }

  // Anchor to the viewport so the menu can clear the header or the scrolling panel foot.
  function openGradeMenu() {
    if (!gradeChoices.length || gradeBusy) return;
    gradeMenu.hidden = false;
    const box = accountButton.getBoundingClientRect();
    const inHeader = Boolean(accountButton.closest("header"));
    gradeMenu.style.left = `${Math.max(8, Math.min(box.left, innerWidth - gradeMenu.offsetWidth - 8))}px`;
    gradeMenu.style.top = inHeader ? `${box.bottom + 8}px` : "auto";
    gradeMenu.style.bottom = inHeader ? "auto" : `${Math.max(8, innerHeight - box.top + 8)}px`;
    accountButton.setAttribute("aria-expanded", "true");
    markGrade(gradeOptions().find(node => node.dataset.grade === userGrade) ?? gradeOptions()[0]);
    gradeMenu.focus({ preventScroll: true });
  }

  function closeGradeMenu(returnFocus = true) {
    if (gradeMenu.hidden) return;
    gradeMenu.hidden = true;
    accountButton.setAttribute("aria-expanded", "false");
    markGrade(null);
    if (returnFocus) accountButton.focus({ preventScroll: true });
  }

  accountButton.addEventListener("click", () => (gradeMenu.hidden ? openGradeMenu() : closeGradeMenu()));
  accountChannel?.addEventListener("message", event => {
    if (event.data === "embedding-settings") void embeddings.sync();
    if (isGuest() && event.data === "guest-grade") void checkGrade(resultsShown());
    if (workspaceAuthenticated && event.data === "changed") replaceWorkspace("/index.html#ask");
    if (isGuest() && event.data === "guest-reset") replaceWorkspace();
  });
  window.addEventListener("pageshow", event => {
    if (event.persisted && (workspaceAuthenticated || isGuest())) replaceWorkspace();
  });
  $("workspace-reset").addEventListener("click", async () => {
    if (!isGuest() || backupBusy()) return;
    if (!window.confirm($("workspace-reset").dataset.release === "true"
      ? "내 작업공간을 삭제할까요? 문서와 대화가 삭제되고 복귀 코드도 만료됩니다. 필요한 문서는 먼저 백업하세요."
      : "작업공간을 초기화할까요? 이 브라우저에서 등록한 문서와 대화가 모두 삭제됩니다.")) return;
    const button = $("workspace-reset");
    status($("workspace-reset-status"), "");
    button.disabled = true;
    try {
      await resetWorkspace();
      accountChannel?.postMessage("guest-reset");
      replaceWorkspace();
    } catch (error) {
      status($("workspace-reset-status"), errorMessage(error), true);
      button.disabled = false;
    }
  });
  $("logout-button").addEventListener("click", async () => {
    const button = $("logout-button");
    button.disabled = true;
    try {
      await logoutAccount();
      accountChannel?.postMessage("changed");
      replaceWorkspace("/login.html");
    } catch {
      status($("logout-feedback"), "로그아웃하지 못했습니다. 다시 시도해 주세요.", true);
      button.disabled = false;
    }
  });
  gradeMenu.addEventListener("keydown", (event) => {
    const options = gradeOptions();
    const at = options.findIndex(node => node.hasAttribute("data-active"));
    const next = { ArrowDown: at + 1, ArrowUp: at - 1, Home: 0, End: options.length - 1 }[event.key];
    if (next !== undefined) {
      event.preventDefault();
      markGrade(options[Math.max(0, Math.min(options.length - 1, next))]);
    } else if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      if (options[at]) void chooseGrade(options[at].dataset.grade);
    } else if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      closeGradeMenu();
    } else if (event.key === "Tab") {
      closeGradeMenu();   // focus goes back to the row first, so Tab moves on from there
    }
  });
  gradeMenu.addEventListener("click", (event) => {
    const option = event.target instanceof Element ? event.target.closest("[role=option]") : null;
    if (option) void chooseGrade(option.dataset.grade);
  });
  gradeMenu.addEventListener("pointermove", (event) => {
    const option = event.target instanceof Element ? event.target.closest("[role=option]") : null;
    if (option && !option.hasAttribute("data-active")) markGrade(option);
  });
  gradeMenu.addEventListener("focusout", (event) => {
    if (!$("account").contains(event.relatedTarget)) closeGradeMenu(false);
  });
  // A press anywhere else closes the list; the press itself goes on to what it was meant for.
  document.addEventListener("pointerdown", (event) => {
    if (!gradeMenu.hidden && !$("account").contains(event.target)) closeGradeMenu(false);
  }, true);
  window.addEventListener("resize", () => closeGradeMenu(false));

  function setGradeBusy(busy) {
    gradeBusy = busy;
    $("account").toggleAttribute("aria-busy", busy);
    accountButton.setAttribute("aria-disabled", String(busy));
    syncSettingsGrade();
  }

  function gradeRange(highest) {
    if (highest < 1) return "전체 차단";
    return highest === 1 ? "1등급" : `1~${highest}등급`;
  }

  function syncSettingsGrade() {
    const fixed = workspaceAuthenticated;
    $("settings-grade-note").textContent = fixed
      ? "이 작업공간의 열람 등급은 고정되어 있습니다."
      : "아래에서 내 등급을 선택하세요. 등급을 바꾸면 대화와 원문 보기가 초기화됩니다.";
    $("grade-read-range").textContent = userGrade ? gradeRange(Number(userGrade)) : "";
    $("grade-send-summary").hidden = !externalPolicy;
    for (const radio of settingsGrade.querySelectorAll("input")) {
      radio.checked = radio.value === userGrade;
      radio.disabled = fixed || gradeBusy || savingPolicy;
    }
    const inactive = !externalPolicy?.editable || externalPolicy.local;
    $("settings-grade-form").toggleAttribute("data-inactive", inactive);
    blockLine.hidden = !externalPolicy;
    blockLine.disabled = inactive || gradeBusy || savingPolicy;
    if (blockLine.disabled) drag = null;
    $("external-grade-note").textContent = !externalPolicy ? "" : externalPolicy.local
      ? "로컬 챗봇 사용 중에는 차단선이 잠깁니다."
      : !externalPolicy.editable ? "5등급 계정만 차단선을 옮길 수 있습니다."
        : "외부 API 차단선을 좌우로 끌어 조정하세요.";
    if (externalPolicy) paintBlockLine(drag?.grade ?? externalPolicy.block_from);
  }

  function paintBlockLine(grade) {
    const { local } = externalPolicy;
    const ceiling = Number(grade) - 1;
    const readable = Number(userGrade);
    const cutoff = ceiling === 0 ? "전체 차단" : `${grade}등급부터 차단`;
    $("grade-send-range").textContent = local ? "로컬 처리 중" : gradeRange(Math.min(readable, ceiling));
    blockLine.style.setProperty("--cutoff", `${ceiling * 100 / gradeChoices.length}%`);
    blockLine.setAttribute("aria-valuenow", grade);
    blockLine.setAttribute("aria-valuetext", local ? `로컬 처리 중, 저장된 설정은 ${cutoff}` : cutoff);
    for (const row of settingsGrade.children) {
      const rank = Number(row.querySelector("input").value);
      const blocked = !local && rank > ceiling;
      row.toggleAttribute("data-blocked", blocked);
      row.querySelector(".grade-permission").textContent = blocked ? "전송 차단"
        : rank > readable ? "열람 불가" : local ? "로컬 처리" : "전송 가능";
    }
  }

  async function changeExternalGrade(grade) {
    if (blockLine.disabled || grade === externalPolicy?.block_from) return;
    savingPolicy = true;
    syncSettingsGrade();
    paintBlockLine(grade);
    status($("settings-grade-status"), "차단 등급 저장 중…");
    try {
      externalPolicy = await setExternalGrade(grade);
      upload.syncUploadForm();
      resetConsent();
      if (analysisPanel.sourceId && !analysisPanel.running) void analysisPanel.sync(analysisPanel.sourceId);
      status($("settings-grade-status"), grade === "1" ? "외부 전송 전체 차단을 저장했습니다."
        : `${grade}등급부터 전송을 차단합니다.`);
    } catch (error) {
      savingPolicy = false;
      await loadIdentity();
      status($("settings-grade-status"), errorMessage(error), true);
    } finally {
      savingPolicy = false;
      syncSettingsGrade();
      updateVisualLayoutControls();
    }
  }

  blockLine.addEventListener("pointerdown", event => {
    if (blockLine.disabled || drag || event.button !== 0) return;
    blockLine.setPointerCapture(event.pointerId);
    drag = { id: event.pointerId, grade: externalPolicy.block_from, start: event.clientX };
  });
  blockLine.addEventListener("pointermove", event => {
    if (drag?.id !== event.pointerId) return;
    if (Math.abs(event.clientX - drag.start) < 4 && drag.grade === externalPolicy.block_from) return;
    const rect = settingsGrade.getBoundingClientRect();
    const gap = Math.round((event.clientX - rect.left) / rect.width * gradeChoices.length);
    drag.grade = gradeChoices[Math.max(0, Math.min(gradeChoices.length - 1, gap))].id;
    paintBlockLine(drag.grade);
  });
  blockLine.addEventListener("pointerup", event => {
    if (drag?.id !== event.pointerId) return;
    const { grade } = drag;
    drag = null;
    if (grade === externalPolicy.block_from) paintBlockLine(grade);
    else void changeExternalGrade(grade);
  });
  blockLine.addEventListener("lostpointercapture", () => {
    if (drag) {
      drag = null;
      syncSettingsGrade();
    }
  });
  blockLine.addEventListener("keydown", event => {
    if (drag || blockLine.disabled) return;
    const i = gradeChoices.findIndex(choice => choice.id === externalPolicy.block_from);
    const next = {
      ArrowLeft: i - 1, ArrowRight: i + 1,
      Home: 0, End: gradeChoices.length - 1,
    }[event.key];
    if (next === undefined) return;
    event.preventDefault();
    if (gradeChoices[next]) void changeExternalGrade(gradeChoices[next].id).then(() => blockLine.focus());
  });
  document.addEventListener("akasha:reader", event => {
    if (!externalPolicy || isGuest()) return;
    // An attached text reader may not accept images. Recheck the server's actual capability.
    setVisualRead(false);
    void checkGrade(resultsShown());
    void loadReader();
    const local = event.detail?.attached?.external === false;
    if (local !== externalPolicy.local) {
      externalPolicy.local = local;
      syncSettingsGrade();
      upload.refreshUploadGrades();
    }
    if (analysisPanel.sourceId && !analysisPanel.running) void analysisPanel.sync(analysisPanel.sourceId);
  });

  $("settings-open").addEventListener("click", () => {
    void embeddings.sync();
    closeGradeMenu(false);
    syncSettingsGrade();
    status($("settings-grade-status"), "");
  });
  settingsGrade.addEventListener("change", async event => {
    const grade = event.target.value;
    if (await chooseGrade(grade) === false) {
      status($("settings-grade-status"), "기존 열람 등급을 유지했습니다.");
      settingsGrade.querySelector("input:checked")?.focus({ preventScroll: true });
      return;
    }
    status($("settings-grade-status"), userGrade === grade ? `내 열람 등급을 ${grade}등급으로 변경했습니다.` : "등급을 바꾸지 못했습니다.", userGrade !== grade);
    settingsGrade.querySelector("input:checked")?.focus({ preventScroll: true });
  });

  async function chooseGrade(grade) {
    closeGradeMenu();
    if (workspaceAuthenticated || gradeBusy || savingPolicy || grade === userGrade
        || !gradeChoices.some(choice => choice.id === grade)) return;
    if (willLoseChat() && !window.confirm("열람 등급을 바꾸면 작성 중인 질문과 열린 대화가 사라지고 진행 중인 요청이 중단됩니다. 등급을 바꿀까요?")) {
      syncSettingsGrade();
      return false;
    }
    const before = userGrade;
    const shown = resultsShown();
    setGradeBusy(true);
    // 2026-12-10: a reply refused while this change is on its way (409 grade_changed) is this change, not another
    // screen's: it must not say "결과를 지웠습니다" when nothing was shown. resetForGrade below clears what there is.
    gradeEra.value += 1;
    resetTopicRequests();
    try {
      try {
        await setGrade(grade);
        if (isGuest()) accountChannel?.postMessage("guest-grade");
      } catch (error) {
        // The server may have changed the grade before the failure (a log it could not write): show what it says.
        const now = await loadIdentity();
        if (now !== null && now !== before) await resetForGrade(shown);
        else if (now !== null) recoverTopics();
        if (now !== grade) stateNotice(`등급을 바꾸지 못했습니다: ${errorMessage(error)}`, true);
        return;
      }
      await resetForGrade(shown);
    } finally {
      setGradeBusy(false);
    }
  }

  // After a change of the grade, made here or seen in a refused reply: stop every request in flight; clear the answers,
  // the original, the found reports and the key points (the conversation the server kept is gone too); read the list,
  // the report scope and its chips, the condition-search choices and the identity again. One at a time; a change seen
  // meanwhile runs it once more.
  let gradeReset = null;
  let gradeAgain = false;
  let gradeNotice = false;
  function resetForGrade(notice) {
    gradeNotice ||= notice;
    if (gradeReset) {
      gradeAgain = true;
      return gradeReset;
    }
    gradeReset = (async () => {
      do {
        gradeAgain = false;
        gradeEra.value += 1;   // a refused reply to a request begun before this point is covered by this reset
        resetTopicRequests();
        await reloadForGrade();
      } while (gradeAgain);
      if (gradeNotice) stateNotice(GRADE_CHANGED);
      gradeNotice = false;
    })().finally(() => { gradeReset = null; });
    return gradeReset;
  }

  // The grade may have been changed by another screen on this server, between two requests of this one: the readable
  // reports then change. Read it, and when it is not the one shown, do as after a change made here.
  async function checkGrade(shown) {
    if (gradeBusy || gradeReset) return;   // a change under way here reads everything again anyway
    const before = userGrade;
    const now = await loadIdentity();
    if (before !== null && now !== null && now !== before && !gradeBusy && !gradeReset) await resetForGrade(shown);
  }
  // A reply refused because the grade changed while it was out (api.js: 409 grade_changed) always clears and reads
  // again, even when the grade is the one shown (it may have gone up and back meanwhile). Only a reply to a request
  // begun before a reset this page has already run (a slow read of the AI choices, say) changes nothing more.
  window.addEventListener("akasha:grade-changed", (event) => {
    if (event.detail?.era < gradeEra.value) return;
    resetVisualRead();
    void resetForGrade(resultsShown());   // the notice only when there was something to clear (2026-12-10)
  });

  // The folded desktop header and mobile footer reserve their own space outside the composer.
  const narrowScreen = window.matchMedia("(max-width: 760px)");
  function placeAccount() {
    const account = $("account");
    const folded = document.querySelector("main").hasAttribute("data-sources-folded");
    const place = narrowScreen.matches ? $("account-dock")
      : document.querySelector(folded ? "header .workspace-nav" : "#sources-panel .panel-foot");
    if (account.parentElement === place) return;
    const focused = account.contains(document.activeElement) ? document.activeElement : null;
    closeGradeMenu(false);
    place.append(account);
    if (focused) (focused === gradeMenu ? accountButton : focused).focus({ preventScroll: true });
  }
  new MutationObserver(placeAccount).observe(document.querySelector("main"),
    { attributes: true, attributeFilter: ["data-sources-folded"] });
  narrowScreen.addEventListener("change", placeAccount);
  placeAccount();


  return {
    loadIdentity, checkGrade,
    get grade() { return userGrade; },
    get choices() { return gradeChoices; },
    get externalPolicy() { return externalPolicy; },
    get resetting() { return gradeReset; },
  };
}
