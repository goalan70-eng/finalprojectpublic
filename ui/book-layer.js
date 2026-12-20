// The booklet introduction (the #book-layer dialog of index.html, turned by book.js). The question screen opens with
// the book over it, whatever the address (/ or index.html); its hand-over buttons (data-ask, see app.js) put it away
// for the question box, and '소개' in the workspace controls brings it back.
// The address says which of the two is in front: "#ask" once the book is put away, so a reload in the middle of work
// stays on the question screen. "#connect" also loads the workspace so settings can open there.
const layer = document.getElementById("book-layer");
const workspace = document.querySelector("main");
const ASKING = "#ask";
const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
let requestedOpen = false;
let requestedOrigin = null;
let settling = false;
let handoff = Promise.resolve();

function showBook() {
  layer.showModal();
  layer.focus({ preventScroll: true });
  if (location.hash === ASKING) history.replaceState(history.state, "", location.pathname + location.search);
}

function chatFocus() {
  const add = document.getElementById("register-first-open");
  if (add.getClientRects().length) return add;
  const question = document.getElementById("question");
  return question.getClientRects().length ? question : document.getElementById("mode-toggle");
}

function dismissBook() {
  if (!layer.open) return;
  layer.close();
  chatFocus().focus({ preventScroll: true });
}

function animationEnd(element, name) {
  return element.getAnimations().find(animation => animation.animationName === name)?.finished.catch(() => {});
}

// Match the actual dialog and workspace rectangles, including narrow and scrolled layouts.
async function unfoldToChat(rule) {
  const field = chatFocus();
  const destination = field.id === "question" ? field.closest(".ask-box") : field;
  const start = rule.getBoundingClientRect();
  const color = getComputedStyle(rule).backgroundColor;
  const root = document.documentElement;
  root.dataset.bookHandoff = "from-cover";
  const end = destination.getBoundingClientRect();
  // Aim at the flat section between the two top corners. Let the rule start
  // moving before it widens, keeping its centre on the same path throughout.
  const inset = Math.min(end.height / 2, end.width / 4, parseFloat(getComputedStyle(destination).borderTopLeftRadius) || 0);
  const width = Math.max(1, end.width - 2 * inset);
  const line = document.createElement("span");
  line.className = "book-to-chat";
  line.setAttribute("aria-hidden", "true");
  line.style.width = `${width}px`;
  const from = `${start.left + (start.width - width) / 2}px ${start.top + start.height / 2 - 1}px`;
  const to = `${end.left + inset}px ${end.top - 1}px`;
  const scale = `${start.width / width} .5`;
  const frames = [
    { offset: 0, translate: from, scale, backgroundColor: color,
      easing: "cubic-bezier(.34,0,.26,1)" },
    { offset: .13, scale, easing: "cubic-bezier(.36,0,.38,1)" },
    { offset: .32, backgroundColor: "var(--foil)", easing: "ease-out" },
    { offset: 1, translate: to, scale: "1 1", backgroundColor: "var(--scope-ink)" },
  ];
  layer.append(line);
  const stop = new AbortController();
  try {
    const motion = line.animate(frames, { id: "book-to-chat", duration: 340, fill: "both" });
    // If the target moves or motion is disabled mid-flight, reveal the real control immediately.
    const finish = () => {
      motion.cancel();
      delete root.dataset.bookHandoff;
    };
    for (const [target, event] of [[window, "resize"], [document, "visibilitychange"], [reducedMotion, "change"]]) {
      target.addEventListener(event, finish, { signal: stop.signal });
    }
    await motion.finished.catch(() => {});
    // Release the modal as the stroke lands. The real field can take input
    // while its focus outline finishes tracing and the side panels fade in.
    line.remove();
    dismissBook();
    const reveals = document.getAnimations().filter(a =>
      a.animationName === "book-chat-reveal" || a.animationName === "book-input-edge");
    await Promise.allSettled(reveals.map(a => a.finished));
  } finally {
    stop.abort();
    delete root.dataset.bookHandoff;
    if (line.isConnected) {
      line.remove();
      dismissBook();
    }
  }
}

async function transitionBook(open, origin) {
  if (!open) {
    // Position a long, single-column workspace while it is still covered.
    chatFocus().scrollIntoView({ block: "nearest", inline: "nearest", behavior: "instant" });
  }
  if (reducedMotion.matches || document.hidden || !layer.getAnimations) {
    if (open) showBook();
    else dismissBook();
    return;
  }
  const rule = !open && origin?.querySelector(".cs-rule:last-child");
  if (rule && rule.getClientRects().length && layer.animate) return unfoldToChat(rule);
  const root = document.documentElement;
  root.dataset.bookHandoff = open ? "to-book" : "to-chat";
  try {
    if (open) showBook();
    const cover = animationEnd(layer, open ? "book-handoff-show" : "book-handoff-hide");
    const chat = animationEnd(workspace, open ? "book-handoff-chat-out" : "book-handoff-chat-in");
    if (!open) {
      await cover;
      // Release the modal focus trap as soon as the cover has faded.
      dismissBook();
    }
    await Promise.all([cover, chat]);
  } finally {
    delete root.dataset.bookHandoff;
  }
}

async function settleBook() {
  try {
    // A repeat in the same direction is a no-op; the opposite request runs once the current motion settles.
    while (layer.open !== requestedOpen) await transitionBook(requestedOpen, requestedOrigin);
  } finally {
    requestedOrigin = null;
    settling = false;
  }
}

function requestBook(open, origin = null) {
  if (!settling || open !== requestedOpen) requestedOrigin = origin;
  requestedOpen = open;
  if (!settling && layer.open !== open) {
    settling = true;
    handoff = settleBook();
  }
  return handoff;
}

export function openBook() { return requestBook(true); }
export function closeBook(origin) { return requestBook(false, origin); }

layer.addEventListener("cancel", (event) => {
  event.preventDefault();
  void closeBook();
});
layer.addEventListener("close", () => {
  if (layer.open) return;
  history.replaceState(history.state, "", location.pathname + location.search + ASKING);
});

document.getElementById("book-open").addEventListener("click", openBook);
if (location.hash !== ASKING && location.hash !== "#connect") showBook();
