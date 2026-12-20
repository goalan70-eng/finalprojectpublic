// Akasha bound booklet introduction (a <dialog> of index.html laid over the question screen): stiff board covers +
// geometric fold page turns, synced with live server status via api.js.
// It touches only what is inside the book layer. Its buttons marked data-ask hand over to the question screen by
// sending an "akasha:ask" event (app.js listens); it never reaches into the question screen itself.
// A classic script, not a module: browsers refuse module scripts on a page opened from disk (file://), and the book
// should still read there. Only the live status lines need the server; they load api.js when there is one.
"use strict";

const $ = (id) => document.getElementById(id);
const layer = $("book-layer");
const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
const book = $("book"), left = $("left"), right = $("right"), turn = $("turn");
const cleaf = $("cleaf"), cfront = $("cfront"), cback = $("cback"), stage = $("stage");

// ---- pages ---------------------------------------------------------------------------------------------
const BOOK = "Akasha";
const spreads = [...document.querySelectorAll("#spreads > section")].map((s) => {
  const [a, b] = s.children;
  const page = (el) => el.tagName === "TEMPLATE" ? null : el;
  return { title: s.dataset.title, left: page(a), right: page(b) };
});
const last = spreads.length - 1;
const paperTurns = Math.max(1, last - 2); // Exclude the two rigid covers.
// Pen writing: every part to be written gets an id, so the copy on show and the page kept here can be matched.
document.querySelectorAll("#spreads [data-pen]").forEach((el, k) => { el.dataset.penId = String(k); });
// One page-number scheme for the whole booklet: spread i holds pages 2i-1 (left) and 2i (right).
const folioOf = (i, side) => side === "l" ? 2 * i - 1 : 2 * i;
const pages = 2 * (last - 1);
// The table of contents is the single list of chapters: tabs and its page numbers are read from it.
const tocEntries = [...document.querySelectorAll("#spreads .toc button[data-go]")];
tocEntries.forEach((b) => { b.parentElement.querySelector("[data-folio]").textContent = folioOf(+b.dataset.go, b.dataset.side); });
// A long chapter name may give its side tab a shorter one (data-tab).
const chapters = tocEntries.map((b) => [b.dataset.tab || b.textContent.trim(), +b.dataset.go, b.dataset.side]);

function putHTML(el, html) {
  el.innerHTML = html;
  el.querySelectorAll("[data-pen-style]").forEach((part) => {
    part.style.cssText = part.dataset.penStyle;
    part.removeAttribute("data-pen-style");
  });
}

function pageHTML(i, side, wrapInk = false) {
  const el = spreads[i]?.[side === "l" ? "left" : "right"];
  if (!el) return null;
  const node = el.cloneNode(true);
  // A part being written right now is copied from the page on show, set to the same point of the writing.
  const now = performance.now();
  node.querySelectorAll("[data-pen-id]").forEach((part) => {
    const writing = penLive.get(part.dataset.penId);
    if (!writing || now > writing.end) return;
    const copy = writing.el.cloneNode(true);
    copy.style.setProperty("--pen-shift", `${Math.round(writing.start - now)}ms`);
    // Copies go in as HTML text, where the page's style rule (CSP) drops style attributes: the timings ride in
    // data-pen-style and putHTML sets them again through the style object.
    for (const el of [copy, ...copy.querySelectorAll("[style]")]) {
      el.dataset.penStyle = el.getAttribute("style");
      el.removeAttribute("style");
    }
    part.replaceWith(copy);
  });
  const plain = node.matches(".cover, .bare");
  if (!plain && node.matches(".pg")) {
    const head = side === "l" ? `<span>${BOOK}</span><span></span>` : `<span></span><span>${node.dataset.head || spreads[i].title}</span>`;
    node.insertAdjacentHTML("afterbegin", `<div class="rh">${head}</div>`);
  }
  const folio = plain ? "" : `<div class="folio num">${folioOf(i, side)}</div>`;
  const gutter = node.matches(".cover") ? "" : `<div class="gutter-${side === "l" ? "l" : "r"}"></div>`;
  const ink = node.outerHTML + folio;
  return (wrapInk ? `<div class="page-ink"><div class="imprint">${ink}</div></div>` : ink) + gutter;
}

// ---- static spread -------------------------------------------------------------------------------------
let idx = 0, busy = false;
const where = $("where"), count = $("count"), barfill = $("barfill"), prev = $("prev"), next = $("next");
const thumbs = $("thumbs"), ribbon = book.querySelector(".ribbon");
const leftStack = book.querySelector(".paper-stack.l"), rightStack = book.querySelector(".paper-stack.r");
thumbs.innerHTML = chapters.map(([t, n, side]) => {
  const folio = folioOf(n, side);
  return `<button type="button" data-go="${n}" data-side="${side}" data-folio="${folio}" aria-label="${t}, ${folio}쪽">${t}</button>`;
}).join("");

// Only the initial full-size reader gets a landing. Never postpone a turn or replay it on return from chat.
const finishArrival = () => book.classList.remove("arriving");
if (!["#ask", "#connect"].includes(location.hash) && !reducedMotion.matches && getComputedStyle(stage).display !== "none") {
  book.classList.add("arriving");
  // Shorter animations on the cloth and ribbon also bubble up to the book.
  const onArrivalEnd = event => {
    if (event.animationName !== "book-arrive" || event.target !== book) return;
    finishArrival();
    book.removeEventListener("animationend", onArrivalEnd);
    book.removeEventListener("animationcancel", onArrivalEnd);
  };
  book.addEventListener("animationend", onArrivalEnd);
  book.addEventListener("animationcancel", onArrivalEnd);
  layer.addEventListener("close", finishArrival, { once: true });
}

// The board may change faces while the book is still arriving. Keep the
// reflection on the same timeline, including a cancelled first pull.
function syncArrivalLight() {
  if (!book.classList.contains("arriving")) return;
  const animations = book.getAnimations({ subtree: true });
  const arrival = animations.find(a => a.animationName === "book-arrive");
  if (arrival?.startTime == null) return;
  for (const a of animations) {
    if (a.animationName === "book-reflection") a.startTime = arrival.startTime;
  }
}

function showPageProgress(position, stackSteps = 0) {
  const fraction = position / last;
  barfill.style.transform = `scaleX(${fraction})`;
  // One continuous book block, independent of the number of printed spreads.
  // Use the actual fold position so dragging, jumping and reversing all agree.
  const read = Math.max(0, Math.min(1, (position - 1) / paperTurns));
  // Changing an inherited property on the book would restyle the printed
  // text on every frame. Only the stacks, index and ribbon use this value.
  const passed = read.toFixed(4);
  ribbon.style.setProperty("--book-share", passed);
  thumbs.style.setProperty("--book-share", `calc(1 - ${passed})`);
  // Repainting both cloth boards for every subpixel change is expensive.
  // Only the underlying piles share a paint step. The leaf, tabs and ribbon
  // keep the continuous position; static spreads always use the exact value.
  const pile = stackSteps ? (Math.round(read * stackSteps) / stackSteps).toFixed(4) : passed;
  if (leftStack.style.getPropertyValue("--book-share") !== pile) {
    leftStack.style.setProperty("--book-share", pile);
    rightStack.style.setProperty("--book-share", `calc(1 - ${pile})`);
  }
}

function showProgress(position) {
  showPageProgress(position);
  // Keep the index against the visible right edge, down to the spine when
  // the back board has turned past vertical. Reversing follows the same path.
  const closing = Math.max(0, position - (last - 1));
  thumbs.style.setProperty("--index-span", Math.max(0, Math.cos(Math.PI * closing)).toFixed(5));
  // At 90 degrees the board has cleared the entire pile. Keep the exposed
  // paper still for the rest of the swing, also when closing in reverse.
  const exposed = Math.min(1, 2 * position, 2 * (last - position));
  book.style.setProperty("--spread-open", cornerEase(exposed).toFixed(4));
}

// Settling never holds the navigation queue. The next turn can take over immediately.
let ribbonMotion;
function settleLeaf(dir, board = false) {
  if (!layer.open || reducedMotion.matches || !ribbon.animate) return;
  const amount = dir * (board ? 5 : 4);
  ribbonMotion?.cancel();
  const swing = board ? [0, amount, -amount * .2, 0] : [0, amount, -amount * .42, amount * .12, 0];
  ribbonMotion = ribbon.animate(swing.map(deg => ({ rotate: `${deg}deg` })),
    { id: "book-ribbon", duration: board ? 330 : 290, easing: "ease-out" });
}

function setPage(el, i, side) {
  const key = i == null ? "" : `${i}${side}`;
  if (el.dataset.key === key) return false;
  // Keep page keys working when the button that triggered a turn leaves the DOM.
  if (el.contains(document.activeElement)) layer.focus({ preventScroll: true });
  el.dataset.key = key;
  el.classList.remove("ready", "pulse");
  const html = i == null ? null : pageHTML(i, side);
  el.hidden = html == null;
  putHTML(el, html ?? "");
  el.classList.toggle("board-cover", Boolean(el.firstElementChild?.matches(".cover")));
  return true;
}
function fill(el, cls, i, side) {
  el.className = cls;
  const key = `${i}${side}`;
  if (el.dataset.key !== key) { el.dataset.key = key; putHTML(el, pageHTML(i, side, el === pBack)); }
}
const shift = (i) => i === 0 ? -25 : i === last ? 25 : 0;

let chapterChoice = null;
function updateChapter() {
  // Two tabs can lead to opposite pages of one spread. A plain turn starts on the left.
  const first = idx === last ? -1 : Math.max(-1, ...chapters.map(([, n]) => n).filter(n => n <= idx));
  const tabs = [...thumbs.children];
  const selected = tabs.find(b => +b.dataset.go === first && idx === chapterChoice?.spread && b.dataset.side === chapterChoice.side)
    ?? tabs.find(b => +b.dataset.go === first);
  for (const tab of tabs) tab.setAttribute("aria-current", String(tab === selected));
}

function renderStatic(replay = true) {
  book.classList.remove("grab");
  for (const [el, side] of [[left, "l"], [right, "r"]]) {
    if (setPage(el, idx, side) && !replay) el.classList.add("ready");
  }
  penWrite(left, right);
  if (replay) setTimeout(() => { left.classList.add("ready"); right.classList.add("ready"); }, 40);
  const at = idx;
  (window.requestIdleCallback || setTimeout)(() => {
    if (live || idx !== at || idx < 1 || idx >= last - 1) return;
    fill(pBack, "page back l", idx + 1, "l"); fill(pUnder, "page r", idx + 1, "r");
  });
  book.style.translate = `${shift(idx)}% 0`;
  book.classList.toggle("at-back", idx === last);
  where.textContent = spreads[idx].title;
  count.textContent = idx === 0 || idx === last ? "" : `${folioOf(idx, "l")}–${folioOf(idx, "r")} / ${pages}쪽`;
  showProgress(idx);
  prev.disabled = idx === 0; next.disabled = idx === last;
  updateChapter();
}

// ---- pen writing (사례) ----------------------------------------------------------------------------
// Each [data-pen] part of a page on show is written in turn: its letters are uncovered one after another (pen-ch,
// book.css). The printed text is retained on later visits and during the fold.
const PEN_SPEED = 1.75;   // 2026-12-09 lead: letters 1.5~2 times faster than the first version
// A part drawn as a box (frame, tinted ground, chips) fades in slowly and a little before its letters start
// (book.css .pen-box). 2026-12-09 lead: "박스 나타나는것도 서서히 나타나도록".
const PEN_BOX = ".bk-excerpt";
const PEN_BOX_LEAD = 420;
const penLive = new Map();   // penId -> the part being written on show: { el, start, end }
function penWrite(...sheets) {
  // Run the question and its answer on a single timeline across both pages.
  const parts = sheets.flatMap(sheet => [...sheet.querySelectorAll("[data-pen]:not(.inked)")]);
  if (!parts.length) return;
  const start = performance.now();
  for (const el of parts) document.querySelector(`#spreads [data-pen-id="${el.dataset.penId}"]`)?.classList.add("inked");
  pBack.dataset.key = pUnder.dataset.key = "";
  if (reducedMotion.matches) { parts.forEach((el) => el.classList.add("inked")); return; }
  let t = 0;
  for (const el of parts) {
    el.style.setProperty("--t", `${t}ms`);
    if (el.matches(PEN_BOX)) t += PEN_BOX_LEAD / PEN_SPEED;
    const nodes = [];
    const walk = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    while (walk.nextNode()) nodes.push(walk.currentNode);
    const letters = nodes.reduce((n, node) => n + node.data.replace(/\s/g, "").length, 0) || 1;
    const step = Math.max(7, Math.min(55, (+el.dataset.pen || letters * 32) / letters)) / PEN_SPEED;
    el.style.setProperty("--ch", `${Math.round(Math.max(140 / PEN_SPEED, step * 5))}ms`);
    for (const node of nodes) {
      const mark = node.parentElement.closest("mark");
      const frag = document.createDocumentFragment();
      for (const ch of node.data) {
        if (/\s/.test(ch)) { frag.append(ch); continue; }
        const span = document.createElement("span");
        span.className = "pen-ch";
        span.style.setProperty("--t", `${Math.round(t)}ms`);
        span.textContent = ch;
        frag.append(span);
        t += step;
      }
      node.replaceWith(frag);
      if (mark) mark.style.setProperty("--done", `${Math.round(t)}ms`);
    }
    el.classList.add("pen-box", "inked");
    t += 140 / PEN_SPEED;
  }
  for (const el of parts) penLive.set(el.dataset.penId, { el, start, end: start + t + 1200 });
}

// ---- fold geometry -------------------------------------------------------------------------------------
const dims = () => ({ W: book.offsetWidth / 2, H: book.offsetHeight });
const dot = (a, b) => a[0] * b[0] + a[1] * b[1];
const sub = (a, b) => [a[0] - b[0], a[1] - b[1]];
const len = (a) => Math.hypot(a[0], a[1]);

function clip(polyPts, M, n) {
  const out = [];
  for (let k = 0; k < polyPts.length; k++) {
    const a = polyPts[k], b = polyPts[(k + 1) % polyPts.length];
    const da = dot(sub(a, M), n), db = dot(sub(b, M), n);
    if (da >= 0) out.push(a);
    if ((da >= 0) !== (db >= 0)) { const t = da / (da - db); out.push([a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t]); }
  }
  return out;
}
const poly = (pts) => pts.length < 3 ? "polygon(0 0, 0 0, 0 0)" : `polygon(${pts.map((p) => `${p[0].toFixed(2)}px ${p[1].toFixed(2)}px`).join(",")})`;

function constrain(P, C, W, H) {
  const near = [W, C[1]], far = [W, H - C[1]];
  const lim = (p, o, r) => { const v = sub(p, o), d = len(v); return d > r ? [o[0] + v[0] * r / d, o[1] + v[1] * r / d] : p; };
  P = lim(P, near, W);
  P = lim(P, far, Math.hypot(W, H));
  return P;
}

turn.hidden = false; turn.classList.add("idle");
turn.innerHTML = `
  <svg width="0" height="0" aria-hidden="true">
    <filter id="book-ink-arc" x="0" y="0" width="100%" height="100%" color-interpolation-filters="sRGB">
      <feImage id="ink-field" preserveAspectRatio="none" height="100%" result="arc"/>
      <feDisplacementMap id="ink-bend" in="SourceGraphic" in2="arc" xChannelSelector="R" yChannelSelector="G"/>
    </filter>
  </svg>
  <div class="cast-o" id="tCast"></div>
  <div class="clip" id="tUnder"><div class="page" id="pUnder"></div><div class="band" id="bUnder"></div></div>
  <canvas id="fold-shadow"></canvas>
  <div class="flapbox" id="tBox">
    <div class="leaf-edge" hidden></div><div class="leaf-edge" hidden></div>
    <div class="clip" id="tFlap">
      <div class="page back" id="pBack"></div><div class="band" id="bFlap"></div>
      <div class="band" id="bRoll"><div id="bSheen"></div></div>
    </div>
  </div>`;
const extraLeaves = [...turn.querySelectorAll(".leaf-edge")].reverse();
const tUnder = $("tUnder"), bUnder = $("bUnder"), pUnder = $("pUnder");
const tBox = $("tBox"), tFlap = $("tFlap"), pBack = $("pBack"), bFlap = $("bFlap"), tCast = $("tCast");
const bRoll = $("bRoll"), bSheen = $("bSheen"), inkField = $("ink-field"), inkBend = $("ink-bend");
const shadow = $("fold-shadow").getContext("2d");

// The two halves serve opposite turns. Keep a small gap between them so
// sampling the last glyph cannot pick up displacement in the other direction.
const inkSpan = .46;
function prepareInkField() {
  const canvas = document.createElement("canvas");
  const size = 160;
  canvas.width = canvas.height = size;
  const ctx = canvas.getContext("2d");
  if (!ctx || !window.SVGFEDisplacementMapElement) return;
  const field = ctx.createImageData(size, size);
  for (let x = 0; x < size; x++) {
    const u = x / (size - 1);
    const s = Math.min(1, Math.min(u, 1 - u) / inkSpan);
    const arc = Math.sin(Math.PI * s);
    // Sample progressively more type per pixel as the paper turns away.
    // Keep the broad curve of the lines separate from this final compression.
    const squeeze = (u < .5 ? 1 : -1) * (.46 * s ** 10 - .19 * Math.sin(2 * Math.PI * s) * arc);
    for (let y = 0; y < size; y++) {
      const bow = (y / (size - 1) - .5) * arc;
      field.data.set([255 * (.5 + squeeze), 255 * (.5 + bow), 0, 255], 4 * (y * size + x));
    }
  }
  ctx.putImageData(field, 0, 0);
  inkField.setAttribute("href", canvas.toDataURL());
}
prepareInkField();

// Warp the print, including the folio and show-through, without moving the
// background or sampling outside the paper along the curved silhouette.
function curvePrint(W, H, n, d, roll, bend, mix) {
  const { ink, imprint, C, dir } = live;
  const amount = Math.min(.84 * bend, .03 * W) * mix;
  if (amount < 1 || !inkField.hasAttribute("href")) {
    if (ink.style.filter) {
      ink.classList.remove("curved");
      ink.style.filter = "";
      ink.style.maskImage = "";
      ink.style.transform = imprint.style.transform = "";
    }
    return;
  }
  // Undo the taper at the crease. In the filter's coordinates the crease
  // is vertical, even on a diagonal pull. The two transforms cancel exactly
  // for unwarped ink and leave line breaks and all paper geometry intact.
  const span = Math.min(W, d / Math.abs(n[0]));
  const slope = ((1 + roll) * n[1] + (C[1] ? -1 : 1) * roll * d / H) / n[0];
  imprint.style.transform = `matrix(1,0,${-slope},1,${slope * C[1]},0)`;
  ink.style.transform = `matrix(1,0,${slope},1,${-slope * C[1]},0)`;
  const width = span / inkSpan;
  inkField.setAttribute("width", width);
  const start = dir > 0 ? "0" : String(W - width);
  if (inkField.getAttribute("x") !== start) inkField.setAttribute("x", start);
  inkBend.setAttribute("scale", amount);
  if (!ink.style.filter) {
    ink.classList.add("curved");
    ink.style.filter = "url(#book-ink-arc)";
  }

  // The last strokes recede around the rounded rim before meeting the
  // uncovered page. Only the ink fades, never the paper or its reflection.
  const rim = bend * hingeBend / Math.abs(n[0]);
  const near = span - rim - W * .028, far = span - rim * .65;
  ink.style.maskImage = `linear-gradient(to ${dir > 0 ? "right" : "left"},
    black ${near}px, rgb(0 0 0 / ${(1 - mix) ** 2}) ${far}px)`;
}

// M can lie close to the grip. Centre the bowed reflection on the visible
// crease instead, and offset the soft highlight toward the point of tension.
function reflectRoll(folded, M, n, radius, H) {
  const tangent = [-n[1], n[0]];
  const ends = folded.filter(p => Math.abs(dot(sub(p, M), n)) < .01)
    .map(p => dot(sub(p, M), tangent));
  const lo = Math.min(...ends), hi = Math.max(...ends);
  if (hi <= lo) return;
  const mid = (lo + hi) / 2;
  const x = M[0] + tangent[0] * mid, y = M[1] + tangent[1] * mid;
  const width = radius * (1.04 + .28 * Math.abs(n[1]));
  bRoll.style.transform = `translate(${x}px, ${y - H / 2}px) rotate(${Math.atan2(n[1], n[0])}rad)
    scale(${width}, ${(hi - lo) / H}) translateX(-100%)`;
  const grip = dot(sub([live.C[0], live.gripY], M), tangent) - mid;
  bSheen.style.transform = `translateY(${32 * grip / (hi - lo)}%)`;
}

// Only the silhouette needs blurring. Keep the type and the fold at full
// resolution and draw the softer shadow at half scale, with room for its falloff.
const shadowMargin = 40;
$("fold-shadow").style.setProperty("--bleed", `${shadowMargin}px`);
function castShadow(paths, W, H, dir, height, lift, tail) {
  // A high sheet casts a broad, light shadow. Keep contact crisp at the foot.
  const x = -dir * (1 + 6 * height), y = 1 + 5 * height, blur = 1.6 + 12 * height;
  const opacity = (.23 - .08 * height) * lift;
  if (!shadow || !("filter" in shadow)) {
    tBox.style.filter = `drop-shadow(${x}px ${y}px ${blur}px rgb(var(--shadow-ink) / ${opacity + .09 * tail}))`;
    return;
  }
  const { canvas } = shadow;
  const w = Math.ceil(W + shadowMargin), h = Math.ceil(H / 2 + shadowMargin);
  if (canvas.width !== w || canvas.height !== h) {
    canvas.width = w;
    canvas.height = h;
  }
  shadow.clearRect(0, 0, w, h);
  if (!lift && !tail) return;
  shadow.beginPath();
  for (const path of paths) {
    for (const [i, [px, py]] of path.entries()) {
      const sx = (px + shadowMargin + x) / 2, sy = (py + shadowMargin + y) / 2;
      if (!i) shadow.moveTo(sx, sy);
      else shadow.lineTo(sx, sy);
    }
    shadow.closePath();
  }
  shadow.filter = `blur(${blur / 2}px)`;
  const ink = alpha => `rgb(22 37 54 / ${alpha})`;
  if (tail) {
    // Near contact only the last lifted edge still casts a shadow.
    const edge = (shadowMargin + (dir > 0 ? 0 : 2 * W)) / 2;
    const fade = shadow.createLinearGradient(edge, 0, edge + dir * W * .15, 0);
    fade.addColorStop(0, ink(opacity + .16 * tail));
    fade.addColorStop(1, ink(opacity));
    shadow.fillStyle = fade;
  } else shadow.fillStyle = ink(opacity);
  shadow.fill();
}

let live = null;

function begin(dir, from, to, corner) {
  // A paper turn stays in one spread. Refresh these measurements on resize.
  const size = dims();
  const { W, H } = size;
  if (dir > 0) {
    fill(pBack, "page back l", to, "l"); fill(pUnder, "page r", to, "r");
  } else {
    fill(pBack, "page back r", to, "r"); fill(pUnder, "page l", to, "l");
  }
  // The ink visible through a single thin sheet follows the folded side's transform.
  const ink = pBack.firstElementChild;
  const imprint = ink.firstElementChild;
  const current = dir > 0 ? right : left;
  const print = Math.abs(to - from) === 1 ? current.querySelector(".pg")?.cloneNode(true) : null;
  if (print) {
    print.classList.add("print-through");
    print.inert = true;
    print.querySelectorAll("[id]").forEach(el => el.removeAttribute("id"));
    imprint.append(print);
  }
  const C = [dir > 0 ? 2 * W : 0, corner === "top" ? 0 : H];
  tCast.className = `cast-o ${dir > 0 ? "on-l" : "on-r"}`;
  // The block varies by at most 9.5 CSS px. Keep the pre-layout error below
  // .04 device px and land exactly on each spread, including multi-page jumps.
  const stackSteps = paperTurns * Math.ceil(128 * Math.max(1, window.devicePixelRatio) / paperTurns);
  live = { dir, from, to, C, size, stackSteps, P: C.slice(), target: C.slice(), mode: "idle",
    gripY: C[1], lag: 0, flex: 1, hold: 0, tail: 0, pitch: 0, ink, imprint, print };
  extraLeaves.forEach((leaf, i) => { leaf.hidden = i + 1 >= Math.abs(to - from); });
}

// A bend propagates from the grip to the corners as the hand accelerates.
// Work in paper coordinates, before the fold and the perspective transform.
const responseMs = 32;
function flexibleEdge(folded, flap, project, M, n, W, H, flex) {
  if (!flex) return null;
  const { C, gripY, lag, dir } = live;
  const index = folded.findIndex((p, i) => p[0] === C[0] && folded[(i + 1) % folded.length][0] === C[0]);
  if (index < 0) return null;
  const next = (index + 1) % folded.length;
  const y0 = folded[index][1], y1 = folded[next][1];
  const span = Math.max(gripY, H - gripY);
  const speed = Math.tanh(lag / (.055 * W));
  const load = W * flex * (.018 + .017 * speed);
  const inset = y => {
    const distance = (y - gripY) / span;
    const slack = load * distance ** 2 * (1.08 - .16 * y / H);
    const depth = Math.max(0, dot(sub([C[0], y], M), n));
    return Math.min(slack, .25 * depth);
  };
  const sample = u => {
    const y = y0 + (y1 - y0) * u;
    return project([C[0] - dir * inset(y), y]);
  };
  flap[index] = sample(0);
  flap[next] = sample(1);
  // Fit the print to the two receding margins without splitting glyphs
  // into strips. The light broadens when the free edge falls behind.
  const top = inset(0), bottom = inset(H);
  const compression = .32 * (top + bottom);
  const shear = dir * .62 * (bottom - top) / H;
  const ink = `matrix(${1 - compression / W},0,${shear},1,${dir * compression / 2},0)`;
  const bias = 2 * gripY / H - 1;
  return { index, sample, weight: flex * (1 - .7 * bias ** 2), ink, speed };
}

// Bend both sides of the crease along the same arc. The outer edges curl toward
// the sheet centre, keeping the entire silhouette inside the printed surface.
const hingeBend = .42;
function bowEdges(points, M, n, bend, curlEdges = false, rim = null) {
  if (points.length < 3 || (!curlEdges && bend < .01)) return points;
  const path = [];
  for (let i = 0; i < points.length; i++) {
    const a = points[i], b = points[(i + 1) % points.length];
    path.push(a);
    const depthA = Math.abs(dot(sub(a, M), n)), depthB = Math.abs(dot(sub(b, M), n));
    const hinge = depthA < .01 && depthB < .01;
    if (!hinge && !curlEdges) continue;
    const [dx, dy] = sub(b, a), length = Math.hypot(dx, dy);
    if (length < 1) continue;
    // Reflection reversed the winding of the turned face.
    const inward = hinge ? [-n[0], -n[1]] : [dy / length, -dx / length];
    // Tighten the curve toward the crease. At the free edge the paper
    // straightens gradually, with the grip and the two ends still pinned.
    const skew = hinge ? 0 : .58 * (depthB - depthA) / length;
    const height = Math.min(bend * (hinge ? hingeBend : 1), length * .06);
    const steps = Math.min(22, Math.ceil(length / 25));
    for (let j = 1; j < steps; j++) {
      const u = j / steps, lift = height * 4 * u * (1 - u) * (1 + skew * (1 - 2 * u));
      const point = [a[0] + dx * u + inward[0] * lift, a[1] + dy * u + inward[1] * lift];
      if (rim && i === rim.index) {
        const pinned = rim.sample(u);
        point[0] += (pinned[0] - point[0]) * rim.weight;
        point[1] += (pinned[1] - point[1]) * rim.weight;
      }
      path.push(point);
    }
  }
  return path;
}

function draw() {
  if (!live) return;
  const { W, H } = live.size;
  const { dir, C, hold, tail } = live;
  // A pointer can leave the screen while captured. Keep the free corner on the sheet side of its edge.
  const P = constrain([live.P[0], Math.max(0, Math.min(H, live.P[1]))], C, W, H);
  live.P = P;
  const v = sub(C, P), d2 = len(v);
  // A stationary grip needs no overlay. Keep the original typesetting
  // visible and reveal only the part of the next page beyond the crease.
  if (d2 < .5) {
    turn.classList.add("idle");
    showPageProgress(live.from);
    return;
  }
  if (turn.classList.contains("idle")) turn.classList.remove("idle");
  const n = [v[0] / d2, v[1] / d2], M = [(C[0] + P[0]) / 2, (C[1] + P[1]) / 2], d = d2 / 2;
  const x0 = dir > 0 ? W : 0;
  const sheet = [[x0, 0], [x0 + W, 0], [x0 + W, H], [x0, H]];
  const folded = clip(sheet, M, n);
  const reflect = (p) => { const s = 2 * dot(sub(p, M), n); return [p[0] - s * n[0], p[1] - s * n[1]]; };

  const prog = Math.min(1, Math.max(0, dir > 0 ? (C[0] - P[0]) / (2 * W) : (P[0] - C[0]) / (2 * W)));
  const arch = Math.sin(Math.PI * prog);
  // A held edge follows the hand. Let the paper roll into its free arc
  // progressively on release so its first unheld frame matches the drag.
  const sq = 1 - (.17 + .09 * Math.abs(n[1])) * arch * arch * (1 - .86 * hold);
  // A lifted corner barely displaces the pile until the sheet crosses the gutter.
  showPageProgress(live.from + (live.to - live.from) * cornerEase(prog), live.stackSteps);
  const B = [1 - (1 - sq) * n[0] * n[0], -(1 - sq) * n[0] * n[1], -(1 - sq) * n[0] * n[1], 1 - (1 - sq) * n[1] * n[1]];
  const nm = dot(n, M), tau = [(1 - sq) * nm * n[0], (1 - sq) * nm * n[1]];
  const squeeze = (p) => [B[0] * p[0] + B[1] * p[1] + tau[0], B[2] * p[0] + B[3] * p[1] + tau[1]];

  // Foreshorten points away from the crease. The same perspective projection
  // drives the printed DOM face below, so the type stays attached to the paper.
  const height = arch * (.8 + .2 * Math.min(1, Math.abs(P[1] - C[1]) / (.12 * H)));
  const bend = W * (.041 + .014 * Math.abs(n[1]) + .009 * (1 - hold)) * height * Math.min(1, d / 110);
  let perspective = .065 * arch * (1 - .85 * hold) / W;
  const centreOffset = nm - dot([W, H / 2], n);
  let origin = [W + n[0] * centreOffset, H / 2 + n[1] * centreOffset];
  const project = p => {
    const scale = 1 / (1 - perspective * dot(sub(p, M), n));
    return [origin[0] + (p[0] - origin[0]) * scale, origin[1] + (p[1] - origin[1]) * scale];
  };
  // The opposite corner can rise past the book. Changing the fold angle
  // to limit it can jump between two solutions. Instead, foreshorten the
  // turned face, keeping the crease and horizontal grip position fixed.
  const far = squeeze(reflect([C[0], H - C[1]]));
  const depth = nm - dot(far, n);
  let roll = 0;
  if (depth > 0) {
    // Leave the same clearance for the header and the bottom controls.
    const limit = Math.min(H * .04, 14);
    const beyond = p => C[1] ? -p[1] : p[1] - H;
    const rise = beyond(project(far));
    if (rise > 0) {
      // Share the correction between the grip and its original edge so
      // the type stays legible even when pulling a corner high up the page.
      const grip = project(squeeze(P));
      const anchor = [grip[0], grip[1] + (C[1] - grip[1]) * .5 * (1 - hold)];
      const capped = rise * limit / Math.hypot(rise, limit);
      // Blend towards the anchor just enough to meet the soft limit. The
      // printed face uses the same projection as the silhouette below.
      const extra = (rise - capped) / (capped - beyond(anchor)) * (1 / depth + perspective);
      const weight = extra / (perspective + extra);
      origin = origin.map((v, i) => v + (anchor[i] - v) * weight);
      perspective += extra;
      // The far end rolls away from the reader. Shorten its printed width
      // while keeping the entire visible area covered up to the fold.
      roll = Math.min(.5, .5 * extra * d, Math.max(0, W * sq * Math.abs(n[0]) / depth - 1));
    }
  }
  tUnder.style.clipPath = poly(bowEdges(folded, M, n, bend));
  const onBack = p => project(squeeze(reflect(p)));
  const flap = folded.map(onBack);
  const flex = live.flex * cornerEase(Math.min(1, d / 95)) * cornerEase(Math.min(1, (1 - prog) * 4));
  const rim = flexibleEdge(folded, flap, onBack, M, n, W, H, flex);
  live.imprint.firstElementChild.style.transform = rim?.ink ?? "";
  const outline = bowEdges(flap, M, n, bend, true, rim);
  if (tail) {
    // The corner that led the turn touches down last. After contact only
    // the silhouette moves, leaving the type and gutter still.
    const tip = project(squeeze(P));
    for (const p of outline) {
      const across = Math.min(1, Math.abs(p[0] - tip[0]) / (.25 * W));
      const end = 2 * p[1] / H - 1;
      const curl = W * .011 * tail * (1 - cornerEase(across)) * (1 + .42 * end * live.pitch);
      p[0] += dir * curl * (.3 + .7 * end * end);
      p[1] -= curl * .65 * end ** 3;
    }
  }
  tFlap.style.clipPath = poly(outline);
  const silhouettes = [outline];
  // Each skipped leaf peaks a little later but shares the same first and last frame.
  let spread = 0;
  for (let i = 0; i < extraLeaves.length && !extraLeaves[i].hidden; i++) {
    const phase = prog - (i + 1) * .075 * arch;
    spread += .095 * Math.sin(Math.PI * phase) ** 2;
    const leaf = outline.map(p => {
      const reach = dot(sub(p, M), n) * spread * (.4 + .6 * p[1] / H);
      return [p[0] + reach * n[0], p[1] + reach * n[1]];
    });
    extraLeaves[i].style.clipPath = poly(leaf);
    silhouettes.push(leaf);
  }

  const S = dir > 0 ? 2 * W : W;
  const A = [1 - 2 * n[0] * n[0], -2 * n[0] * n[1], -2 * n[0] * n[1], 1 - 2 * n[1] * n[1]];
  const k = 2 * dot(n, M), t = [k * n[0], k * n[1]];
  const a0 = -A[0], b0 = -A[2], c0 = A[1], d0 = A[3];
  const e0 = A[0] * S + t[0], f0 = A[2] * S + t[1];
  const a = B[0] * a0 + B[1] * b0, b = B[2] * a0 + B[3] * b0;
  const c = B[0] * c0 + B[1] * d0, dd = B[2] * c0 + B[3] * d0;
  const e = B[0] * e0 + B[1] * f0 + tau[0], f = B[2] * e0 + B[3] * f0 + tau[1];
  const wx = -perspective * (a * n[0] + b * n[1]);
  const wy = -perspective * (c * n[0] + dd * n[1]);
  const wt = perspective * (nm - e * n[0] - f * n[1]);
  const [ox, oy] = origin;
  // Map the ink into a taper about the held corner before folding. The
  // two paper edges and both free corners stay on the same outline.
  const gx = dir > 0 ? 0 : W;
  const taper = roll ? `translate(${gx}px, ${C[1]}px)
    matrix3d(1,0,0,0, 0,${1 + roll},0,${(C[1] ? -roll : roll) / H}, 0,0,1,0, 0,0,0,1)
    translate(${-gx}px, ${-C[1]}px)` : "";
  pBack.style.transform = prog === 1
    ? (dir > 0 ? "none" : "translateX(100%)")
    : `matrix3d(${a + ox * wx},${b + oy * wx},0,${wx},
      ${c + ox * wy},${dd + oy * wy},0,${wy},0,0,1,0,
      ${e + ox * wt},${f + oy * wt},0,${1 + wt}) ${taper}`;

  // Crossfade the narrow bands only during the high arc. The original
  // lighting is fully restored before the first contact frame.
  const place = `translate(${M[0]}px, ${M[1] - H / 2}px) rotate(${Math.atan2(n[1], n[0])}rad)`;
  const lift = Math.min(1, d / 32, (1 - prog) * 5);
  const radius = Math.min(1, d * sq / 210) * (.5 + .5 * height);
  const spreadLight = 1 + flex * height * (.22 + .14 * (rim?.speed ?? 0));
  bFlap.style.transform = `${place} scaleX(${radius * spreadLight}) translateX(-100%)`;
  const airborne = 1 - (1 - live.flex) ** 2;
  const depthMix = cornerEase(Math.min(1, Math.max(0, (arch - .67) / .32))) * airborne;
  const underlap = (1 - (1 - depthMix) ** 2) * bend * hingeBend;
  bUnder.style.transform = `${place} translateX(${-underlap}px) scaleX(${radius})`;
  bUnder.style.opacity = lift;
  bFlap.style.opacity = lift * (1 - depthMix);
  bRoll.style.opacity = lift * depthMix;
  if (depthMix) reflectRoll(folded, M, n, radius * spreadLight, H);
  // Past the crest the paper still curves away after it loses the light.
  // Keep the ink foreshortened through that turn, but never into contact.
  const inkMix = prog < .5 ? depthMix : cornerEase(Math.min(1, Math.max(0, (arch - .4) / .5))) * airborne;
  curvePrint(W, H, n, d, roll, bend, inkMix);
  if (live.print) live.print.style.opacity = .03 * lift;
  castShadow(silhouettes, W, H, dir, height, lift, tail);
  tCast.style.opacity = .55 * arch * prog;
}

function end(commit) {
  if (!live) return;
  const { dir } = live;
  if (commit) idx = live.to;
  live.print?.remove();
  live = null;
  turn.classList.add("idle");
  for (const leaf of extraLeaves) leaf.hidden = true;
  tBox.style.filter = "none"; tCast.style.opacity = "0";
  renderStatic(commit);
  if (commit) settleLeaf(dir);
}

// Cubic Hermite interpolation with independent release and contact speeds.
function turnCurve(velocity, contact = 0) {
  return (t) => t <= 0 ? 0 : t * t * (3 - 2 * t) + velocity * t * (1 - t) ** 2 - contact * t * t * (1 - t);
}
const cornerEase = turnCurve(0);
function sweep(T, ms, liftFrac, velocity) {
  return new Promise((done) => {
    const { H } = live.size;
    const P0 = live.P.slice(), held = live.hold, up = live.C[1] === 0 ? 1 : -1, t0 = performance.now();
    const lag = live.lag;
    // A level pull should stay level on release. A diagonal pull carries
    // the pitch of the held edge into the arc. A cancelled turn has no tail.
    const tilt = Math.abs(P0[1] - T[1]) / (.065 * H);
    const pitch = held && len(sub(P0, live.C)) > 6 ? cornerEase(Math.min(1, tilt)) : 1;
    live.pitch = -up * pitch;
    const settle = liftFrac ? Math.min(55, ms * .14) : 0;
    const contact = ms - settle / 2;
    const ease = turnCurve(velocity * contact / ms);
    live.mode = "anim";
    let over = false;
    const finish = () => {
      if (over) return;
      over = true;
      clearTimeout(fallback);
      done(); // The caller commits the exact final spread.
    };
    const fallback = setTimeout(finish, ms + 250);
    const step = (now) => {
      if (over) return;
      if (!live || reducedMotion.matches) return finish();
      const elapsed = Math.max(0, now - t0);
      if (elapsed >= contact + settle) return finish();
      const t = Math.min(1, elapsed / contact), e = ease(t);
      live.hold = held * (1 - cornerEase(e));
      // Remove the drag response before the existing contact phase starts.
      live.lag = lag * Math.exp(-elapsed / responseMs);
      live.flex = 1 - cornerEase(Math.max(0, Math.min(1, (t - .36) / .30)));
      if (settle) {
        const load = cornerEase(Math.max(0, (t - .66) / .34));
        const release = cornerEase(Math.max(0, elapsed - contact) / settle);
        live.tail = load * (1 - release) * Math.min(1, liftFrac * 35);
      }
      const lift = t === 1 ? 0 : H * liftFrac * pitch * Math.sin(Math.PI * e ** .78) * (1 + .35 * e);
      live.P = [P0[0] + (T[0] - P0[0]) * e, P0[1] + (T[1] - P0[1]) * e + up * lift];
      draw();
      requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  });
}

async function pageTurn(from, to, speed = 0) {
  const dir = to > from ? 1 : -1;
  if (live && (live.dir !== dir || live.to !== to)) end(false);
  if (!live) begin(dir, from, to, "bottom");
  const { W } = live.size;
  const T = [dir > 0 ? 0 : 2 * W, live.C[1]];
  const distance = Math.abs(T[0] - live.P[0]);
  const remaining = distance / (2 * W);
  const trailing = Math.min(extraLeaves.length, Math.abs(to - from) - 1);
  const ms = Math.max(170, Math.min((500 + 45 * trailing) * Math.sqrt(remaining), 1.5 * distance / Math.max(.1, speed)));
  const velocity = Math.min(2.4, Math.max(live.hold ? .16 : .45, speed * ms / Math.max(1, distance)));
  await sweep(T, ms, .105 * remaining, velocity);
  end(true);
}

// ---- the covers: stiff board on a hinge --------------------------------------------------------------------
function setBoardFace(face, page, side) {
  const content = pageHTML(page, side);
  const isCover = spreads[page][side === "l" ? "left" : "right"].matches(".cover");
  const surface = isCover ? content : `<div class="board-paper ${side}">${content}</div>`;
  putHTML(face, surface + '<div class="sh"></div>');
  const hingeRadius = isCover ? "2px" : "0";
  face.style.borderRadius = side === "l"
    ? `var(--board-radius) ${hingeRadius} ${hingeRadius} var(--board-radius)`
    : `${hingeRadius} var(--board-radius) var(--board-radius) ${hingeRadius}`;
}

// The rotating back cover is inert. Carry the chat button's two lines
// through the change of face, including a drag cancelled over the button.
function backCoverFeedback(face) {
  const line = face.querySelector(".cs-rule");
  if (!line?.animate || reducedMotion.matches) return;
  const { backgroundColor, transform } = getComputedStyle(line);
  return target => target.querySelectorAll(".cs-rule").forEach(rule => {
    rule.animate([{ backgroundColor, transform }, {}], { duration: 250, easing: "ease-out" });
  });
}

function beginBoard(from, to) {
  const rtl = to > from;
  const feedback = from === last ? backCoverFeedback(left) : null;
  cleaf.classList.toggle("from-left", !rtl);
  setBoardFace(cfront, from, rtl ? "r" : "l");
  setBoardFace(cback, to, rtl ? "l" : "r");
  const atFront = Math.min(from, to) === 0;
  if (atFront) { setPage(left, null); setPage(right, 1, "r"); }
  else { setPage(left, last - 1, "l"); setPage(right, null); }
  const joint = (atFront ? right : left).querySelector(".gutter-l, .gutter-r");
  const [frontShade, backShade] = [cfront.lastElementChild, cback.lastElementChild];
  const x0 = shift(from), x1 = shift(to);
  let position = 0;
  const draw = (progress) => {
    position = progress;
    const angle = (rtl ? -180 : 180) * progress;
    // The viewer-facing side rests on the paper plane at both ends of the turn.
    cleaf.style.transform = `translateZ(calc(-1 * var(--board-half-depth))) rotateY(${angle}deg)`;
    // Centre the book by horizontal travel. Keep the vanishing
    // point over the free edge so perspective lifts it without pushing it out.
    const cosine = Math.cos(Math.PI * progress);
    book.style.translate = `${x0 + (x1 - x0) * (1 - cosine) / 2}% 0`;
    book.style.perspectiveOrigin = `${50 + (rtl ? 50 : -50) * cosine}% 50%`;
    showProgress(from + (to - from) * progress);
    const shade = Math.sin(Math.PI * progress);
    cleaf.style.setProperty("--cover-lift", shade.toFixed(3));
    joint.style.setProperty("--cover-lift", shade.toFixed(3));
    frontShade.style.opacity = (0.23 * shade).toFixed(3);
    backShade.style.opacity = (0.16 * shade).toFixed(3);
  };
  draw(0);
  cleaf.hidden = false;
  feedback?.(cfront);
  syncArrivalLight();
  function settle(commit) {
    const start = position, distance = (commit ? 1 : 0) - start;
    const ms = (commit ? 640 : 380) * Math.sqrt(Math.abs(distance));
    // A rigid board reaches the paper with a little angular speed. Its
    // projected horizontal travel already slows to zero as it lies flat.
    const ease = turnCurve(.25, commit ? .36 : 0);
    return new Promise(done => {
      const t0 = performance.now();
      let over = false;
      const finish = () => {
        if (over) return;
        over = true;
        clearTimeout(fallback);
        const restore = !commit && feedback ? backCoverFeedback(cfront) : null;
        if (commit) idx = to;
        cleaf.style.removeProperty("--cover-lift");
        joint.style.removeProperty("--cover-lift");
        renderStatic();
        cleaf.hidden = true;
        cleaf.style.transform = "";
        book.style.perspectiveOrigin = "";
        restore?.(left);
        syncArrivalLight();
        if (commit) settleLeaf(rtl ? 1 : -1, true);
        done();
      };
      const step = (now) => {
        if (over) return;
        const t = Math.min(1, (now - t0) / ms);
        if (t >= 1 || reducedMotion.matches) return finish();
        draw(start + distance * ease(t));
        requestAnimationFrame(step);
      };
      const fallback = setTimeout(finish, ms + 250);
      if (!ms || reducedMotion.matches || !layer.open) finish();
      else requestAnimationFrame(step);
    });
  }
  return { draw, settle };
}

// ---- going places ----------------------------------------------------------------------------------------
const hint = $("hint");
let queued = null, target = null;
function drainQueue() {
  if (queued != null && queued !== idx) { const q = queued; queued = null; go(q); }
  else queued = null;
}
async function go(j) {
  if (document.documentElement.dataset.bookHandoff === "from-cover") return;
  j = Math.max(0, Math.min(last, j));
  if (drag) return;
  if (busy) { queued = j; return; }
  if (j === idx) return;
  hint.style.opacity = "0";
  if (chapterChoice?.spread !== j) chapterChoice = null;
  busy = true;
  target = j;
  try {
    while (idx !== j) {
      if (reducedMotion.matches) {
        if (live) end(false);
        idx = j;
        renderStatic();
        break;
      }
      const board = idx === 0 || idx === last || (j < idx && idx === 1) || (j > idx && idx === last - 1);
      if (board) { if (live) end(false); await beginBoard(idx, idx + (j > idx ? 1 : -1)).settle(true); }
      else await pageTurn(idx, Math.max(1, Math.min(last - 1, j)));
    }
  } finally {
    busy = false;
    target = null;
    drainQueue();
  }
}
const stepBy = (delta) => go((queued ?? target ?? idx) + delta);
// Let the responsive layout in book.css decide which reader is in use.
const stacked = () => stack.getClientRects().length > 0;
next.addEventListener("click", () => stepBy(1));
prev.addEventListener("click", () => stepBy(-1));
// Touch can synthesize a click on the original button after a short drag,
// even after capture transfers to the stage. Keyboard clicks have detail 0.
let suppressCoverClick = false;
layer.addEventListener("click", (e) => {
  if (suppressCoverClick && e.detail && e.target.closest(".board-cover button")) return;
  const mode = e.target.closest(".connection-switch button");
  if (mode) {
    // This is a preview only. Never change the reader selected in Settings.
    const panel = mode.closest(".connection-art");
    const cards = panel.querySelectorAll(".paper-tile");
    panel.querySelectorAll("button").forEach((choice, i) => {
      choice.setAttribute("aria-pressed", String(choice === mode));
      cards[i].hidden = choice !== mode;
    });
    return;
  }
  const ask = e.target.closest("[data-ask]");
  if (ask) {
    document.dispatchEvent(new CustomEvent("akasha:ask", { detail: {
      kind: ask.dataset.ask, question: ask.dataset.question || "",
      origin: ask.matches(".cover-start") ? ask : null,
    } }));
    return;
  }
  const b = e.target.closest("[data-go]");
  if (!b) return;
  e.preventDefault();
  const n = +b.dataset.go;
  if (stacked()) {
    const el = stack.querySelector(`[data-spread="${n}"][data-side="${b.dataset.side || "l"}"]`) || stack.querySelector(`[data-spread="${n}"]`);
    if (b.matches(".is-cover")) el?.querySelector(".toc button")?.focus({ preventScroll: true });
    el?.scrollIntoView({ behavior: reducedMotion.matches ? "instant" : "smooth", block: "start" });
    return;
  }
  chapterChoice = { spread: n, side: b.dataset.side };
  if (n === idx && !busy) {
    updateChapter();
    left.classList.remove("pulse");
    right.classList.remove("pulse");
    const chosen = b.dataset.side === "r" ? right : left;
    void chosen.offsetWidth;
    chosen.classList.add("pulse");
    return;
  }
  go(n);
});
addEventListener("keydown", (e) => {
  if (!layer.open || !layer.contains(e.target) || stacked()) return; // Native scrolling in the stacked reader.
  if (e.target.closest?.("input, textarea, select")) return;
  if (e.key === " " && e.target.closest?.("button, a, summary, [role='button']")) return;
  if (["ArrowRight", "PageDown", " "].includes(e.key)) { e.preventDefault(); stepBy(1); }
  if (["ArrowLeft", "PageUp"].includes(e.key)) { e.preventDefault(); stepBy(-1); }
  if (e.key === "Home") go(0);
  if (e.key === "End") go(last);
});
// The mouse wheel turns one leaf per gesture (2026-12-09 user: "휠을 복구해줘"). A wheel or touchpad sends a stream of
// events, so a gesture ends at a pause of 260ms; small ticks are ignored. Narrow screens scroll their stacked pages,
// and a box that can still scroll that way (a form, a list) takes the wheel itself.
let lastWheel = 0, gestureUsed = false;
const scrollsItself = (node, dy) => {
  for (let el = node; el && el !== layer; el = el.parentElement) {
    const { overflowY } = getComputedStyle(el);
    if (!/(auto|scroll)/.test(overflowY) || el.scrollHeight <= el.clientHeight + 1) continue;
    if (dy > 0 ? el.scrollTop + el.clientHeight < el.scrollHeight - 1 : el.scrollTop > 0) return true;
  }
  return false;
};
layer.addEventListener("wheel", (e) => {
  if (!layer.open || e.ctrlKey || stacked()) return;
  const dy = Math.abs(e.deltaY) >= Math.abs(e.deltaX) ? e.deltaY : e.deltaX;
  if (scrollsItself(e.target, dy) || e.target.closest?.("select")) return;
  e.preventDefault();
  const now = performance.now();
  if (now - lastWheel > 260) gestureUsed = false;
  lastWheel = now;
  if (gestureUsed || Math.abs(dy) < 4) return;
  gestureUsed = true;
  stepBy(dy > 0 ? 1 : -1);
}, { passive: false });

// ---- hand on the page: corner lift on hover, drag to turn -------------------------------------------------
function local(e, r, { W, H }) {
  return [(e.clientX - r.left) * (2 * W) / r.width, (e.clientY - r.top) * H / r.height];
}
function grabAt(p, { W, H }) {
  if (p[1] < 0 || p[1] > H) return null;
  const corner = p[1] < H / 2 ? "top" : "bottom";
  if (idx >= 1 && idx < last - 1 && p[0] > 1.55 * W && p[0] <= 2 * W) return { dir: 1, to: idx + 1, corner };
  if (idx >= 2 && idx <= last - 1 && p[0] >= 0 && p[0] < 0.45 * W) return { dir: -1, to: idx - 1, corner };
  return null;
}

function boardAt([x, y], cover, { W, H }) {
  if (y < 0 || y > H) return null;
  if (idx === 0 && cover === right) return 1;
  if (idx === 1 && x > 0 && x < W * .45) return 0;
  if (idx === last - 1 && x > W * 1.55 && x < 2 * W) return last;
  if (idx === last && cover === left) return last - 1;
  return null;
}

let drag = null, loop = 0;
const pastTap = (grip, event) => Math.hypot(event.clientX - grip.x, event.clientY - grip.y) > 6;
function cancelGesture() {
  if (drag) {
    const owner = drag.button ?? stage;
    if (owner.hasPointerCapture(drag.pointerId)) owner.releasePointerCapture(drag.pointerId);
    drag.board?.settle(false);
    drag = null;
    layer.classList.remove("dragging");
  }
  if (live && !busy) end(false);
}
layer.addEventListener("close", cancelGesture);
reducedMotion.addEventListener("change", () => {
  ribbonMotion?.cancel();
  cancelGesture();
});
function follow() {
  loop = 0;
  if (!live || live.mode === "anim") return;
  // Time-based damping keeps the corner close to the pointer on both 60 and 120 Hz displays.
  const now = performance.now();
  const dt = live.lastFrame ? Math.min(32, now - live.lastFrame) : 16;
  live.lastFrame = now;
  // Smooth the hand before choosing the leading corner. Interpolating
  // between the top and bottom vertices would swing through a whole page.
  const held = live.mode === "drag";
  const k = 1 - Math.exp(-dt / (held ? 8 : 58));
  const prior = held ? drag.hand : live.P;
  // The corners can still be catching up after the hand has stopped.
  const point = held && len(sub(prior, live.target)) < .4 ? prior
    : prior.map((v, i) => v + (live.target[i] - v) * k);
  if (held) {
    // Integrate the distance the loose paper trails the hand. The signed
    // displacement relaxes at rest and changes direction on a reversal.
    const decay = Math.exp(-dt / responseMs);
    live.lag = live.lag * decay + (prior[0] - point[0]) * live.dir * (1 - decay) * responseMs / Math.max(.1, dt);
    drag.hand = point;
    live.P = heldCorner(point);
  } else live.P = point;
  draw();
  const settled = len(sub(point, live.target)) < 0.4;
  if (settled && !held && len(sub(live.target, live.C)) < 0.1) { end(false); return; }
  if ((!settled && len(sub(point, prior)) > .01) || (held && Math.abs(live.lag) > .2)) loop = requestAnimationFrame(follow);
}
const kick = () => { if (!loop) loop = requestAnimationFrame(follow); };

// The free edge rotates by twice the fold angle. Let a mid-edge grip
// raise both ends together and a corner grip lead with the nearer end.
function heldCorner(p) {
  const { W, H } = live.size;
  const { C, dir } = live;
  const { start, curl } = drag;
  const dx = Math.max(0, (start[0] - p[0]) * dir);
  const dy = start[1] - p[1];
  const bias = 2 * start[1] / H - 1;
  const proximity = Math.abs(bias);
  const edge = Math.min(start[1], H - start[1]);
  const inset = Math.abs(start[0] - C[0]);
  // Transfer the hover curl to the point under the finger, without
  // snapping on press. An inset grip needs paper on both sides of it.
  const travel = Math.hypot(dx, dy);
  const hover = 1 - cornerEase(Math.min(1, travel / (.32 * W)));
  const engaged = travel / (travel + inset + 1);
  const arch = Math.sin(Math.PI * Math.min(1, dx / (2 * W)));
  const pull = dx + Math.min(.2 * W, 1.8 * inset) * engaged + W * .04 * arch * (1 - proximity);
  // Signed rise passes through zero when the hand reverses. In the middle
  // of the edge steer with the drag; near a corner keep that end in tension.
  const tilt = Math.min(.2 * proximity, .32 * pull / (edge + 1), .05 * H / (pull + 1));
  const side = Math.sign(bias);
  const neutral = side * tilt * pull;
  const corner = side * Math.max(tilt * pull, side * dy + Math.min(edge, .04 * W) * engaged * proximity);
  const weight = cornerEase(Math.min(1, proximity / .65));
  const rise = (neutral + dy * .8) * (1 - weight) + corner * weight - curl[1] * hover;
  C[1] = rise >= 0 ? H : 0;
  const angle = Math.atan2(Math.abs(rise), pull);
  const lead = Math.min(pull, Math.abs(start[1] - C[1]) * Math.sin(2 * angle));
  const reach = Math.min(2 * W, pull + lead);
  return constrain([
    C[0] - dir * reach + curl[0] * hover,
    Math.max(0, Math.min(H, C[1] - rise)),
  ], C, W, H);
}

stage.addEventListener("pointermove", (e) => {
  if (busy || (reducedMotion.matches && !drag)) return;
  if (drag) {
    if (e.pointerId !== drag.pointerId || !(drag.button ?? stage).hasPointerCapture(e.pointerId)) return;
    // Screen coordinates stay stable even as the book slides to centre its hinge.
    drag.moved ||= pastTap(drag, e);
    drag.trail.push([performance.now(), e.clientX]);
    if (drag.trail.length > 6) drag.trail.shift();
    if (drag.button) {
      if (!drag.moved) return;
      suppressCoverClick = true;
      stage.setPointerCapture(e.pointerId);
      drag.button = null;
      if (!reducedMotion.matches) {
        layer.classList.add("dragging");
        hint.style.opacity = "0";
      }
    }
    if (reducedMotion.matches) return;
    if (drag.isBoard) {
      const pulled = (drag.x - e.clientX) * drag.dir;
      // Keep the resting face and its lighting until the hinge actually moves.
      if (!drag.board && pulled <= 0) return;
      drag.board ??= beginBoard(idx, drag.to);
      // The free edge crosses two boards while the hinge moves half a page the other way.
      const travel = Math.max(0, Math.min(1, pulled / (2 * cleaf.offsetWidth - drag.size.W / 2)));
      drag.board.draw(Math.acos(1 - 2 * travel) / Math.PI);
    } else {
      live.target = local(e, drag.bounds, drag.size);
      kick();
    }
    return;
  }
  const size = live?.size ?? dims();
  const { W, H } = size;
  const p = local(e, book.getBoundingClientRect(), size);
  const blocked = e.target.closest("a, button, .no-turn");
  const g = blocked ? null : grabAt(p, size);
  const proximity = g ? 1 - Math.hypot(p[0] - (g.dir > 0 ? 2 * W : 0), p[1] - (g.corner === "top" ? 0 : H)) / (.22 * W) : 0;
  book.classList.toggle("grab", !!g || (!blocked && boardAt(p, e.target.closest(".board-cover"), size) != null));
  if (proximity > 0) {
    if (live && (live.dir !== g.dir || live.C[1] !== (g.corner === "top" ? 0 : H))) end(false);
    if (!live) begin(g.dir, idx, g.to, g.corner);
    const curl = W * .115 * cornerEase(proximity);
    live.target = [live.C[0] - g.dir * curl, live.C[1] + (live.C[1] === 0 ? 1 : -1) * curl * .65];
    kick();
  } else if (live && live.mode === "idle") { live.target = live.C.slice(); kick(); }
});
stage.addEventListener("pointerleave", () => {
  book.classList.remove("grab");
  if (live && live.mode === "idle") { live.target = live.C.slice(); kick(); }
});

stage.addEventListener("pointerdown", (e) => {
  if (busy || drag || !e.isPrimary || e.button !== 0) return;
  suppressCoverClick = false;
  const button = e.target.closest(".board-cover .cover-start");
  if (!button && e.target.closest("a, button, .no-turn")) return;
  const bounds = book.getBoundingClientRect(), size = live?.size ?? dims();
  const p = local(e, bounds, size);
  const to = boardAt(p, e.target.closest(".board-cover"), size);
  const g = grabAt(p, size);
  if (to == null && !g) return;
  const dest = to ?? g.to;
  const grip = { pointerId: e.pointerId, x: e.clientX, y: e.clientY, bounds, size, moved: false,
    to: dest, isBoard: to != null, dir: Math.sign(dest - idx), trail: [[performance.now(), e.clientX]] };
  // Keep native button clicks, including touch and keyboard activation.
  // Only transfer capture to the book after the pointer leaves the tap radius.
  (button ?? stage).setPointerCapture(e.pointerId);
  if (button || reducedMotion.matches) {
    drag = { ...grip, button };
    return;
  }
  if (to != null) {
    if (live) end(false);
    drag = grip;
  } else {
    if (live && (live.dir !== g.dir || (live.C[1] === 0) !== (g.corner === "top"))) end(false);
    if (!live) begin(g.dir, idx, g.to, g.corner);
    live.mode = "drag";
    live.hold = 1;
    live.gripY = p[1];
    live.target = p;
    drag = { ...grip, start: p, hand: p, curl: sub(live.P, live.C) };
  }
  layer.classList.add("dragging");
  hint.style.opacity = "0";
});
async function release(e) {
  if (!drag || e.pointerId !== drag.pointerId) return;
  if (e.type === "lostpointercapture" && stage.hasPointerCapture(e.pointerId)) return;
  const { x, dir, trail, isBoard, board, to, button, size } = drag;
  const moved = drag.moved || pastTap(drag, e);
  const [ta, xa] = trail[0], [tb, xb] = trail[trail.length - 1];
  const toward = tb - ta > 8 && performance.now() - tb < 120 ? dir * (xa - xb) / (tb - ta) : 0;
  drag = null;
  layer.classList.remove("dragging");
  const { W } = size;
  const pulled = dir * (x - e.clientX);
  // A capture released during pointerdown can vanish before got/lostpointercapture fires.
  const releasedHere = e.type === "pointerup" && stage.hasPointerCapture(e.pointerId);
  // A slow leaf needs to approach the spine. Momentum can carry a shorter
  // flick over it. Keep the original travel for rigid covers and taps.
  const momentum = cornerEase(Math.max(0, Math.min(1, toward / .9)));
  const threshold = isBoard || reducedMotion.matches ? (toward > .5 ? .06 : .4) : .78 - .72 * momentum;
  const commit = releasedHere && (!moved || (pulled > threshold * W && toward > -.3));
  if (button) return;
  if (reducedMotion.matches || (isBoard && !board)) {
    if (commit) go(to);
    return;
  }
  busy = true;
  target = commit ? to : idx;
  if (commit) chapterChoice = null;
  try {
    if (board) await board.settle(commit);
    else if (commit) await pageTurn(idx, to, toward);
    else {
      const distance = Math.min(1, len(sub(live.P, live.C)) / W);
      await sweep(live.C.slice(), 150 + 200 * Math.sqrt(distance), 0, Math.min(2, .45 + Math.max(0, -toward)));
      end(false);
    }
  } finally {
    busy = false;
    target = null;
    drainQueue();
  }
}
stage.addEventListener("pointerup", release);
stage.addEventListener("pointercancel", release);
stage.addEventListener("lostpointercapture", release);

addEventListener("resize", () => {
  if (drag) cancelGesture();
  else if (live) {
    live.size = dims();
    draw();
  }
});

// ---- narrow screens: the pages as a plain stack -----------------------------------------------------------
const stack = $("stack");
spreads.forEach((s, i) => ["l", "r"].forEach((side) => {
  const html = pageHTML(i, side);
  if (html == null) return;
  const sheet = document.createElement(i === 0 ? "a" : "div");
  sheet.className = spreads[i][side === "l" ? "left" : "right"].matches(".cover") ? "sheet is-cover" : "sheet";
  sheet.dataset.spread = String(i);
  sheet.dataset.side = side;
  if (i === 0) {
    sheet.href = "#book-toc";
    sheet.dataset.go = "1";
    sheet.setAttribute("aria-label", "Akasha 소개 차례로 이동");
  }
  if (i === 1 && side === "r") sheet.id = "book-toc";
  putHTML(sheet, html);
  stack.append(sheet);
}));
const io = new IntersectionObserver((es) => es.forEach((x) => {
  if (!x.isIntersecting) return;
  x.target.classList.add("ready");
  if (x.target.querySelector("[data-pen]:not(.inked)")) {
    penWrite(...stack.querySelectorAll(`.sheet[data-spread="${x.target.dataset.spread}"]`));
  }
}), { threshold: 0.4 });
stack.querySelectorAll(".sheet").forEach((s) => io.observe(s));

renderStatic();

// ---- opened from disk -------------------------------------------------------------------------------------
// The book reads without the server, but the question screen cannot: say so where the button to it is.
// The HTML version (html/engine.js) answers in the page itself, so it is not "opened from disk" here.
if (location.protocol === "file:" && !globalThis.AkashaStatic) {
  const say = "파일로 연 책입니다. 질문 화면은 서버를 켠 뒤 http://127.0.0.1:8765/ 처럼 서버 주소로 여세요.";
  hint.textContent = say; hint.removeAttribute("aria-hidden"); hint.classList.add("file-note");
  // Without the server the hand-over buttons have nowhere to go.
  layer.querySelectorAll("[data-ask]").forEach((button) => { button.disabled = true; button.title = say; });
  $("current-text").textContent = "파일로 연 책에서는 AI를 연결할 수 없습니다. 서버를 켠 뒤 서버 주소로 여세요.";
  $("current").dataset.state = "none";
  // book-layer.js is a module and does not run from disk, so the book opens itself (and takes focus, as there).
  layer.showModal();
  layer.focus();
}

// ---- live server state hydration --------------------------------------------------------------------------
function setLive(name, text) {
  document.querySelectorAll(`[data-live="${name}"]`).forEach((node) => { node.textContent = text; });
  pBack.dataset.key = pUnder.dataset.key = "";
}


(async () => {
  try {
    if (location.protocol === "file:" && !globalThis.AkashaStatic) throw new Error("opened from disk: no server to ask");
    const { openSession, readerOptions } = globalThis.AkashaStatic?.api || await import("./api.js");
    await openSession();
    // A read begun just before the user grade changed is refused (409 grade_changed): ask once more.
    const opts = await readerOptions().catch((error) => {
      if (error?.code === "grade_changed") return readerOptions();
      throw error;
    });
    // The covers' volume number is the count of readable reports.
    const readable = Number(opts?.documents?.readable);
    if (Number.isFinite(readable)) setLive("vol", `VOL. ${readable}`);
  } catch {
    setLive("vol", "AKASHA");
  }
})();

// For checking single frames of a turn without running the animation (used by design/layout verification).
window.__bookState = () => ({ idx, busy, queued, target, drag: drag && { x: drag.x, y: drag.y }, live: live && { dir: live.dir, mode: live.mode } });
window.__bookPose = (at, dir, px, py) => {
  if (live) end(false);
  idx = at; renderStatic();
  if (dir == null) return;
  begin(dir, at, at + dir, "bottom");
  const { W, H } = live.size;
  live.mode = "anim"; live.P = [px * W, py * H]; draw();
};
