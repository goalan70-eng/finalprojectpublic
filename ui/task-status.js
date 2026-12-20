import { cancelWorkspaceTask, registerSource, workspaceTasks } from "./api.js";
import { $, el } from "./dom.js";

const stages = Object.freeze({
  queued: "분석 대기",
  extracting: "본문 추출 중",
  text_indexing: "본문 색인 중",
  lexical_ready: "기본 검색 가능",
  semantic_indexing: "의미 색인 중",
  visual_inspection: "시각 자료 분석 중",
  completed: "완료",
  failed: "처리 실패",
});
const terminal = ({ phase }) => phase === "completed" || phase === "failed";
// Refresh the library when a row becomes pending, searchable, or idle, not on every progress tick.
function libraryStage(task) {
  if (!task || task.phase === "visual_inspection") return null;
  if (terminal(task)) return task.phase;
  if (task.phase === "queued" || task.phase === "extracting") return "pending";
  return task.phase === "text_indexing" ? "text" : "indexing";
}
function stageLabel(task) {
  if (task.ocr) return task.ocr;
  if (task.semantic?.error === "vector_capacity") return "색인 공간 부족 · 공간 확보 후 다시 시도하세요";
  if (!terminal(task) && task.semantic?.storage_warning) return "의미 색인 중 · 공간이 부족할 수 있습니다";
  return stages[task.phase];
}
function pages(progress) {
  const { done, total } = progress ?? {};
  return Number.isSafeInteger(done) && Number.isSafeInteger(total) && total > 0 && done >= 0 && done <= total
    ? `${done}/${total}쪽` : "";
}

export function setupTaskStatus(onLibraryChange) {
  const panel = $("document-tasks");
  const summary = $("document-tasks-summary");
  const list = $("document-task-list");
  const error = $("document-task-error");
  const local = new Map();
  const scans = new Map();
  const files = new WeakMap();
  const dismissed = new Set();
  const recent = new Set();
  const actions = new Set();
  let nextLocal = 0;
  let remote = new Map();
  let signature = "";
  let enabled = false, polling = null, timer = null;

  function update(previous, task) {
    if (!terminal(task)) dismissed.delete(task.id);
    if (previous && !terminal(previous) && task.phase === "completed") recent.add(task.id);
  }

  function announce(message) {
    const node = $("document-task-announcement");
    if (node.textContent !== message) node.textContent = message;
  }

  function focusedKey() {
    return list.contains(document.activeElement) ? document.activeElement.dataset.taskAction : null;
  }

  function render() {
    const tasks = [...scans.values(), ...remote.values(), ...local.values()];
    const running = tasks.filter(task => !terminal(task));
    const failed = tasks.filter(task => task.phase === "failed" && !dismissed.has(task.id));
    const completed = tasks.filter(task => task.phase === "completed" && recent.has(task.id));
    if (!running.length && !failed.length && !panel.open) {
      recent.clear();
      for (const task of completed) local.delete(task.id);
    }
    const finished = running.length || failed.length || panel.open ? completed : [];
    const heading = [
      running.length ? `문서 처리 중 · ${running.length}건` : "",
      failed.length ? `처리 실패 · ${failed.length}건` : "",
    ].filter(Boolean).join(" / ") || (finished.length ? `문서 처리 완료 · ${finished.length}건` : "");
    const before = focusedKey();
    const focusWithin = panel.contains(document.activeElement);
    panel.hidden = !heading;
    if (panel.hidden) {
      panel.open = false;
      if (focusWithin) $("settings-open").focus({ preventScroll: true });
    }
    panel.toggleAttribute("data-running", Boolean(running.length));
    summary.textContent = heading;
    const current = running[0] ?? failed[0];
    announce(current ? `${heading}. ${current.name} · ${stageLabel(current)}`
      : heading || (completed.length ? `문서 처리 완료 · ${completed.length}건` : ""));
    const shown = [...running, ...failed, ...finished];
    const next = JSON.stringify([shown, [...actions]]);
    if (next !== signature) {
      signature = next;
      list.replaceChildren(...shown.map(row));
      if (before && !panel.hidden) {
        ([...list.querySelectorAll("button")].find(button => button.dataset.taskAction === before)
          ?? panel.querySelector("summary")).focus({ preventScroll: true });
      }
    }
  }

  function row(task) {
    const action = (label, run) => el("button", { type: "button", class: "link",
      "aria-label": `${label}: ${task.name}`, "data-task-action": `${task.id}:${label}`, onclick: run }, label);
    const finish = task.phase === "failed" ? action("확인", () => {
      if (remote.has(task.id) || scans.has(task.id)) dismissed.add(task.id);
      local.delete(task.id);
      error.hidden = true;
      render();
    }) : null;
    const control = actions.has(task.id) ? null
      : task.can_cancel ? action("중단", () => act(task, task.cancel || cancelWorkspaceTask))
      : task.can_retry ? action("다시 시도", () => act(task, registerSource)) : null;
    return el("li", { "data-phase": task.phase },
      el("div", { class: "task-document" }, el("strong", { title: task.name }, task.name),
        el("span", { class: "task-stage" }, [stageLabel(task), pages(task.progress)].filter(Boolean).join(" · "))),
      finish || control ? el("div", { class: "task-actions" }, control, finish) : null);
  }

  async function act(task, run) {
    actions.add(task.id);
    error.hidden = true;
    render();
    try {
      await run(task.id);
      dismissed.delete(task.id);
    } catch {
      error.textContent = "요청을 처리하지 못했습니다. 문서 상태를 확인해 주세요.";
      error.hidden = false;
    } finally {
      actions.delete(task.id);
      wake();
      render();
    }
  }

  async function refresh() {
    if (!enabled || document.hidden || polling) return;
    const controller = new AbortController();
    polling = controller;
    try {
      const tasks = await workspaceTasks(AbortSignal.any([controller.signal, AbortSignal.timeout(3000)]));
      const items = tasks.filter(task => task.kind !== "visual_layout");
      if (controller.signal.aborted) return;
      const next = new Map();
      for (const task of items) {
        if (typeof task?.id !== "string" || typeof task.name !== "string" || !Object.hasOwn(stages, task.phase)) continue;
        next.set(task.id, task);
        update(remote.get(task.id), task);
      }
      for (const id of dismissed) if (!next.has(id) && !scans.has(id)) dismissed.delete(id);
      const changed = [...next.values()].filter(task => {
        const previous = remote.get(task.id);
        return libraryStage(task) !== libraryStage(previous);
      }).map(task => task.id);
      for (const task of remote.values()) {
        if (libraryStage(task) && task.phase !== "completed" && !next.has(task.id)) changed.push(task.id);
      }
      remote = next;
      if (changed.length) onLibraryChange(changed);
    } catch {
      if (!controller.signal.aborted) remote.clear();
    } finally {
      if (polling === controller) {
        polling = null;
        render();
        const active = [...remote.values()].some(task => !terminal(task));
        timer = setTimeout(refresh, active ? 450 : 2200);
      }
    }
  }

  function wake() {
    clearTimeout(timer);
    void refresh();
  }

  panel.addEventListener("toggle", () => {
    if (!panel.open) {
      recent.clear();
      for (const [id, task] of local) if (task.phase === "completed") local.delete(id);
      error.hidden = true;
      render();
    }
  });
  document.addEventListener("visibilitychange", wake);
  window.addEventListener("pageshow", wake);

  function localStage(file, phase, progress) {
    const id = files.get(file);
    const previous = local.get(id);
    if (!previous) return;
    const task = { ...previous, phase, progress };
    local.set(id, task);
    update(previous, task);
    render();
  }

  document.addEventListener("akasha:local-extraction", ({ detail }) => {
    localStage(detail.file, "extracting", detail.progress);
  });

  let visual = null;
  const visualPanel = $("viewer-task");
  const visualPosition = $("viewer-task-position");
  const visualAnnouncement = $("viewer-task-announcement");
  document.addEventListener("akasha:visual-progress", ({ detail }) => {
    if (!visual || visual !== detail.signal || visual.aborted) return;
    if (visualPanel.hidden) {
      document.dispatchEvent(new Event("akasha:viewer-opening"));
      visualPanel.hidden = false;
    }
    const announcement = `${stages.visual_inspection} · ${detail.name}`;
    if (visualAnnouncement.textContent !== announcement) visualAnnouncement.textContent = announcement;
    visualPosition.textContent = [detail.name, pages(detail.progress)].filter(Boolean).join(" · ");
  });

  function endVisual(signal) {
    if (visual !== signal) return;
    visual = null;
    visualPanel.hidden = true;
    visualPosition.textContent = "";
    visualAnnouncement.textContent = "";
  }

  return {
    scans(jobs) {
      const next = new Map(jobs.map(job => [job.id, job]));
      for (const id of scans.keys()) {
        if (!next.has(id)) {
          dismissed.delete(id);
          recent.delete(id);
          scans.delete(id);
        }
      }
      for (const job of jobs) {
        update(scans.get(job.id), job);
        scans.set(job.id, job);
      }
      render();
    },
    connect(available) {
      enabled = available;
      if (!enabled) {
        clearTimeout(timer);
        polling?.abort();
        polling = null;
        return;
      }
      wake();
    },
    wake,
    dismissFailure(id) {
      if (remote.get(id)?.phase === "failed") dismissed.add(id);
      render();
      wake();
    },
    clear() {
      local.clear();
      scans.clear();
      remote.clear();
      recent.clear();
      dismissed.clear();
      polling?.abort();
      polling = null;
      render();
      wake();
    },
    queueLocal(selected) {
      for (const file of selected) {
        const id = `local-${++nextLocal}`;
        files.set(file, id);
        local.set(id, { id, name: file.name, phase: "queued" });
      }
      render();
    },
    async runLocal(file, operation) {
      try {
        const result = await operation();
        localStage(file, "completed");
        return result;
      } catch (error) {
        localStage(file, "failed");
        throw error;
      }
    },
    startVisual(signal) {
      visual = signal;
      signal.addEventListener("abort", () => endVisual(signal), { once: true });
    },
    endVisual,
  };
}
