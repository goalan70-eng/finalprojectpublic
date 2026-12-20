import { errorMessage, gradeEra, startVisualLayout, visualLayoutAction, visualLayoutStatus, workspaceTasks } from "./api.js";
import { $, el, status } from "./dom.js";
import { viewerSource } from "./viewer.js";

export function setupLayoutTasks({ available, searchResults, openEvidence }) {
  const layoutJobs = new Map();
  const layoutModeLabels = {preliminary:"예비 분석",detailed:"검색 결과 상세 분석",page:"이 쪽 상세 분석",document:"문서 전체 분석"};
  const layoutLabels = {queued:"분석 대기",ready:"분석 완료",failed:"분석 실패",
    cancelled:"분석 취소",cancelling:"분석 취소 중"};

  function layoutLabel(mode, state) {
    return state === "running" ? (mode === "preliminary" ? "예비 분석 중" : "상세 분석 중")
      : layoutLabels[state];
  }

  function renderLayoutTasks() {
    const panel = $("visual-layout-task-list");
    panel.replaceChildren(...[...layoutJobs.values()].reverse().map(({url, mode, state}) => {
      const label = `${layoutModeLabels[mode]} · ${layoutLabel(mode,state.status)} · ${state.done}/${state.total}쪽`;
      const outstanding = state.total - state.done;
      const control = state.can_cancel ? "cancel" : state.can_retry ? "retry" : "";
      return el("li",{"data-job":url,"data-job-status":state.status},
        el("span",{},outstanding ? `${label} · 미분석 ${outstanding}쪽 ` : `${label} `),
        ...(control ? [el("button",{type:"button",class:"secondary",
          onclick:event=>void controlLayoutTask(url,mode,control,event.currentTarget)},
          control === "cancel" ? "취소" : "다시 분석")] : []));
    }));
    panel.hidden = layoutJobs.size === 0;
    const latest = Array.from(layoutJobs.values()).at(-1);
    const note = $("visual-layout-status");
    const pages = $("visual-layout-pages");
    if (!latest) {
      note.hidden = pages.hidden = true;
      pages.replaceChildren();
      return;
    }
    const {mode, state} = latest;
    note.hidden = false;
    note.dataset.jobStatus = state.status;
    status(note,`${layoutLabel(mode,state.status)} · ${state.done}/${state.total}쪽`,state.status==="failed");
    pages.replaceChildren(...state.pages.map(page=>el("li",{"data-document":page.document_id},
      el("span",{},`PDF ${page.physical_page}쪽 · ${page.regions.length ? "후보 "+page.regions.length+"개" : "검출된 영역 없음"} `),
      el("button",{type:"button",class:"secondary",onclick:()=>openEvidence(page.source)},"전체 쪽 열기"),
      ...page.regions.map((region, i) => region.citation_url && el("button", {
        type:"button", class:"secondary",
        onclick:()=>openEvidence({...page.source, citation_url:region.citation_url}),
      }, (region.label || "영역") + " " + (i + 1) + " 위치 보기")).filter(Boolean))));
    pages.hidden = !state.pages.length;
  }

  function keepLayoutTask(accepted, mode, documents, snapshot) {
    const url = accepted.job_url;
    if (layoutJobs.has(url)) return;
    const controller = new AbortController();
    const task = {url, mode, controller, documents, state:snapshot || {status:accepted.status,
      done:0,total:accepted.total,pages:[],can_cancel:true}};
    task.terminal = ["failed","cancelled","ready"].includes(task.state.status);
    layoutJobs.set(url, task);
    if (layoutJobs.size > 12) {
      for (const [key, item] of layoutJobs) {
        if (item.terminal) { layoutJobs.delete(key); break; }
      }
    }
    renderLayoutTasks();
    if (task.terminal) return;
    void (async () => {
      while (!controller.signal.aborted) {
        try {
          const state = await visualLayoutStatus(url,controller.signal);
          if (controller.signal.aborted) return;
          task.state = state;
          task.terminal = ["failed","cancelled","ready"].includes(state.status);
          renderLayoutTasks();
          if (task.terminal) return;
        } catch (error) {
          if (controller.signal.aborted) return;
          if ([401,403,404,409].includes(error.httpStatus)) {
            layoutJobs.delete(url);
            renderLayoutTasks();
            return;
          }
          // A failed poll has no authority to change the job's server-side status.
          status($("visual-layout-status"),"분석 상태를 다시 확인하고 있습니다.",true);
        }
        await new Promise(resolve=>setTimeout(resolve,500));
      }
    })();
  }

  async function controlLayoutTask(url, mode, action, button) {
    button.disabled = true;
    try {
      const state = await visualLayoutAction(url,action);
      const task = layoutJobs.get(url);
      if (task && action === "retry") keepLayoutTask(state,mode,task.documents);
    } catch (error) {
      status($("visual-layout-status"),errorMessage(error),true);
    } finally {
      button.disabled = false;
    }
  }

  async function inspectVisualLayout(mode) {
    if (!available()) return;
    const sources = ["preliminary", "detailed"].includes(mode) ? searchResults().slice(0,5) : [viewerSource()].filter(Boolean);
    if (!sources.length) return;
    const era = gradeEra.value;
    try {
      const accepted = await startVisualLayout(mode,sources);
      if (era !== gradeEra.value) return;
      keepLayoutTask(accepted, mode, new Set(sources.map(source=>source.document_id)));
    } catch (error) {
      if (era === gradeEra.value) {
        const note = $("visual-layout-status");
        note.hidden = false;
        status(note,`분석 요청을 처리하지 못했습니다. ${errorMessage(error)}`,true);
      }
    }
  }

  async function restoreLayoutTasks() {
    const era = gradeEra.value;
    try {
      const tasks = await workspaceTasks();
      if (era !== gradeEra.value) return;
      for (const task of tasks.filter(item=>item.kind==="visual_layout").slice(-12)) {
        keepLayoutTask(task,task.mode,new Set(task.document_ids),task);
      }
    } catch {
      // A refresh will try again. The work remains owned by the server session.
    }
  }

  function clearLayoutTasks(documentId) {
    for (const [url, task] of layoutJobs) {
      if (!documentId || task.documents.has(documentId)) {
        task.controller.abort();
        layoutJobs.delete(url);
      }
    }
    renderLayoutTasks();
  }

  $("visual-detailed-button").addEventListener("click",()=>void inspectVisualLayout("detailed"));
  $("visual-preliminary-button").addEventListener("click",()=>void inspectVisualLayout("preliminary"));
  $("visual-layout-page").addEventListener("click",()=>void inspectVisualLayout("page"));
  $("visual-layout-document").addEventListener("click",()=>void inspectVisualLayout("document"));


  return { restoreLayoutTasks, clearLayoutTasks };
}
