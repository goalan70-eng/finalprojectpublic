import { $, el, status } from "./dom.js";
import { saveTopicSetup } from "./api.js";

const TOPIC_LIMIT = 100;

function topicKey(name) {
  const spelling = name.normalize("NFKC").replace(/\s+/gu, " ").replace(/([가-힣]) (?=[가-힣])/gu, "$1");
  return /^[A-Za-z]{1,2}$/.test(spelling) ? spelling : spelling.toLowerCase();
}

// Mix the full name before choosing a ribbon so similar Korean endings do not cluster.
export function topicTone(name) {
  const key = name.normalize("NFKC").toLowerCase();
  const hash = Array.from(key).reduce((value, char) => (value * 31 + char.codePointAt(0)) >>> 0, 0);
  return String(Math.imul(hash, 2654435761) >>> 30);
}

export function initTopicSetup(firstVisit, onSaved) {
  const dialog = $("topic-setup");
  const form = $("topic-setup-form");
  const input = $("topic-setup-input");
  const list = $("topic-setup-list");
  const note = $("topic-setup-status");
  const save = $("topic-setup-save");
  const skip = $("topic-setup-skip");
  const open = $("topic-setup-open");
  const tags = new Map();
  const inputNames = () => input.value.split(/[,，·]/u).map(name => name.trim().normalize("NFC")).filter(Boolean);
  input.placeholder = `태그 입력 (최대 ${TOPIC_LIMIT}개)`;
  const order = new Intl.Collator("ko", { numeric: true, sensitivity: "base" });
  let busy = false;
  let onboarding = false;

  function updateButtons() {
    const count = new Set([...tags.keys(), ...inputNames().map(topicKey)]).size;
    $("topic-setup-count").textContent = tags.size ? tags.size + "개" : "";
    save.disabled = busy || !count || count > TOPIC_LIMIT;
    if (count > TOPIC_LIMIT) {
      status(note, `태그는 한 번에 ${TOPIC_LIMIT}개까지 저장할 수 있습니다. ${count - TOPIC_LIMIT}개 줄여 주세요.`, true);
    }
    form.querySelector('[type="submit"]').disabled = busy || !input.value.trim();
  }

  // Fly above the scrollable list so the bookmark stays visible over the input.
  let flight;
  let lastAdded = -Infinity;
  function land() {
    if (!flight) return;
    flight.target.style.opacity = "";
    flight.copy.remove();
    flight.animation.cancel();
    flight = null;
  }
  list.addEventListener("scroll", () => {
    if (flight && flight.scrollTop !== list.scrollTop) land();
  });
  dialog.addEventListener("close", land);
  window.addEventListener("resize", land);

  function fly(node, rect, rapid, origin) {
    const board = list.parentElement;
    const area = board.getBoundingClientRect();
    const field = origin ?? input.getBoundingClientRect();
    const copy = el("div", { class: "topic-bookmark", "data-tone": node.dataset.tone }, node.firstChild.data, node.lastElementChild.cloneNode(true));
    copy.inert = true;
    copy.setAttribute("aria-hidden", "true");
    Object.assign(copy.style, {
      top: (rect.top - area.top) + "px", left: (rect.left - area.left) + "px",
      width: rect.width + "px", height: rect.height + "px",
    });
    board.append(copy);
    node.style.opacity = "0";
    const dx = field.left + (origin ? (field.width - rect.width) / 2 : 10) - rect.left;
    const dy = field.top + (field.height - rect.height) / 2 - rect.top;
    const animation = copy.animate([
      { transform: "translate(" + dx + "px," + dy + "px) scale(.88)", opacity: .35, easing: "cubic-bezier(.25,.38,.65,.68)" },
      { transform: "translate(" + dx * .52 + "px," + (dy * .4 - 16) + "px) scale(1)", opacity: 1,
        offset: .29, easing: "cubic-bezier(.2,.6,.35,1)" },
      { transform: "translate(0,-3px) scale(1.025)", offset: .72, easing: "ease-in-out" },
      { transform: "translate(0,0) scale(1)", opacity: 1 },
    ], { duration: rapid ? 260 : 410 });
    flight = { target: node, copy, animation, scrollTop: list.scrollTop };
    animation.onfinish = () => { if (flight?.animation === animation) land(); };
  }

  // Start with the preferred size and tighten only when the actual rows overflow.
  function fitTags() {
    if (!onboarding || !list.clientHeight) return;
    const board = list.parentElement;
    const preferred = Math.max(-1, Math.min(1, (tags.size - 20) / (tags.size < 20 ? 15 : 25)));
    function apply(size) {
      board.style.setProperty("--emphasis", Math.max(0, -size));
      board.style.setProperty("--density", Math.max(0, size));
    }
    apply(preferred);
    if (preferred === 1 || list.scrollHeight <= list.clientHeight) return;
    let low = preferred, high = 1;
    for (let i = 0; i < 4; i++) {
      const mid = (low + high) / 2;
      apply(mid);
      if (list.scrollHeight > list.clientHeight) low = mid;
      else high = mid;
    }
    // Leave one step of room for rounding at a wrap boundary.
    apply(Math.min(1, high + (1 - preferred) / 16));
  }
  new ResizeObserver(fitTags).observe(list);
  document.fonts.addEventListener("loadingdone", fitTags);

  function arrange(added, origin) {
    land();
    const before = new Map([...list.children].map(node => [node, node.getBoundingClientRect()]));
    const rows = [...tags.values()].sort((a, b) => order.compare(a.name, b.name));
    for (const animation of list.getAnimations({ subtree: true })) animation.cancel();
    list.replaceChildren(...rows.map(row => row.node));
    fitTags();
    if (tags.size) input.removeAttribute("aria-describedby");
    else input.setAttribute("aria-describedby", "topic-setup-reason");
    if (added) added.scrollIntoView({ block: "nearest", behavior: "instant" });
    updateButtons();
    if (matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const single = rows.length === before.size + 1;
    const now = performance.now();
    const rapid = added && now - lastAdded < 800;
    if (added) lastAdded = now;
    for (const { node } of rows) {
      const old = before.get(node);
      const rect = node.getBoundingClientRect();
      if (node === added && single && onboarding) {
        fly(node, rect, rapid, origin);
        continue;
      }
      const dx = old ? old.left - rect.left : 0;
      const dy = old ? old.top - rect.top : 8;
      const scale = old && rect.height ? old.height / rect.height : 1;
      if (old && !dx && !dy && scale === 1) continue;
      node.animate([
        { transform: "translate(" + dx + "px," + dy + "px) scale(" + scale + ")", opacity: old ? 1 : 0 },
        { transform: "translate(0,0)", opacity: 1 },
      ], { duration: rapid ? 160 : 220, easing: "cubic-bezier(.2,.75,.25,1)" });
    }
  }

  function add(example) {
    const names = example ? [example.textContent] : inputNames();
    const invalid = names.find(name => Array.from(name).length > 15 || name.includes("|"));
    if (invalid) {
      status(note, invalid.includes("|") ? "태그에 ‘|’ 기호를 사용할 수 없습니다." : "태그는 15자 이내로 입력하세요.", true);
      input.focus();
      return false;
    }
    let added;
    for (const name of names) {
      const key = topicKey(name);
      if (tags.has(key)) continue;
      const remove = el("button", { type: "button", class: "link", "aria-label": name + " 삭제", onclick: () => {
        tags.delete(key);
        status(note, "");
        arrange();
        input.focus();
      } }, "×");
      added = el("li", { class: "topic-bookmark" }, name, remove);
      added.dataset.tone = topicTone(name);
      tags.set(key, { name, node: added });
    }
    if (!example) input.value = "";
    status(note, names.length && !added ? "이미 추가한 태그입니다." : "");
    arrange(added, example?.getBoundingClientRect());
    input.focus();
    return true;
  }

  for (const example of $("topic-examples").children) {
    example.dataset.tone = topicTone(example.textContent);
    example.addEventListener("click", () => add(example));
  }
  input.addEventListener("input", event => {
    status(note, "");
    if (!event.isComposing && /[,，·]$/u.test(input.value)) add();
    else updateButtons();
  });
  form.addEventListener("submit", event => {
    event.preventDefault();
    if (!busy) add();
  });

  async function finish(store) {
    if (busy || (store && (!add() || !tags.size || tags.size > TOPIC_LIMIT))) return;
    if (!store && !onboarding) {
      dialog.close();
      return;
    }
    busy = true;
    for (const control of form.elements) control.disabled = true;
    try {
      await saveTopicSetup(store ? [...tags.values()].map(tag => tag.name) : []);
      dialog.close();
      if (store) onSaved();
    } catch (error) {
      if (!store) dialog.close();
      else status(note, error.code === "invalid_topic" ? "태그 이름을 확인하세요." : "저장하지 못했습니다. 다시 시도하세요.", true);
    } finally {
      busy = false;
      for (const control of form.elements) control.disabled = false;
      updateButtons();
    }
  }
  save.addEventListener("click", () => void finish(true));
  const discard = $("topic-discard");
  function requestClose() {
    if (busy || discard.open) return;
    if (!tags.size && !input.value.trim()) return void finish(false);
    discard.returnValue = "stay";
    discard.showModal();
  }
  discard.addEventListener("close", () => {
    if (discard.returnValue === "discard") void finish(false);
    else input.focus();
  });
  skip.addEventListener("click", requestClose);
  dialog.addEventListener("cancel", event => {
    event.preventDefault();
    requestClose();
  });

  function show(initial) {
    onboarding = initial;
    lastAdded = -Infinity;
    dialog.toggleAttribute("data-welcome", initial);
    if (!initial) $("topic-setup-title").textContent = "업무 태그 추가";
    tags.clear();
    list.replaceChildren();
    input.setAttribute("aria-describedby", "topic-setup-reason");
    input.value = "";
    status(note, "");
    skip.textContent = initial ? "건너뛰기" : "취소";
    updateButtons();
    const startAtTitle = initial && matchMedia("(max-width: 760px), (pointer: coarse)").matches;
    $("topic-setup-title").toggleAttribute("autofocus", startAtTitle);
    input.toggleAttribute("autofocus", !startAtTitle);
    dialog.showModal();
  }
  $("settings-tab-topics").hidden = false;
  open.hidden = false;
  open.addEventListener("click", () => show(false));
  if (firstVisit) {
    function onMain() {
      if (document.querySelector("dialog[open]")) return;
      document.removeEventListener("close", onMain, true);
      show(true);
    }
    document.addEventListener("close", onMain, true);
    onMain();
  }
}
