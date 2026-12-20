/* User-drawn annotation on the authorized, full original page preview. */
export function selectManualRegion(frame, source, onSelected, onCancel) {
  const document = frame?.contentDocument;
  const main = document?.querySelector("main");
  const image = main?.querySelector("img");
  if (!image?.complete || !image.naturalWidth || main.dataset.version !== source.version
      || Number(main.dataset.number) !== source.locator.number) return false;
  clearManualRegion(frame);
  return selectImageRegion(image, onSelected, onCancel);
}

export function selectImageRegion(image, onSelected, onCancel) {
  const document = image.ownerDocument;
  const wrapper = document.createElement("span");
  wrapper.id = "manual-region-layer";
  wrapper.style.cssText = "display:inline-block;position:relative;max-width:100%;line-height:0";
  const surface = document.createElement("button");
  surface.type = "button";
  surface.setAttribute("aria-label", "분석 영역 선택. 방향키로 이동하고 Enter로 두 모서리를 지정하세요. Shift를 누르면 크게 이동합니다. Esc로 취소합니다.");
  surface.style.cssText = "position:absolute;inset:0;width:100%;height:100%;padding:0;border:0;background:transparent;outline-offset:-2px;cursor:crosshair;touch-action:none";
  const cursor = document.createElement("span");
  cursor.style.cssText = "position:absolute;pointer-events:none;width:9px;height:9px;transform:translate(-50%,-50%);background:#b91c1c;border:2px solid white;border-radius:50%;box-shadow:0 0 0 1px #202124";
  const position = document.createElement("span");
  position.setAttribute("role", "status");
  position.style.cssText = "position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)";
  const outline = document.createElement("span");
  outline.id = "manual-region-outline";
  outline.style.cssText = "position:absolute;pointer-events:none;box-sizing:border-box;border:2px dashed #b91c1c";
  outline.hidden = true;
  image.before(wrapper);
  wrapper.append(image,surface,outline,cursor,position);

  const clamp = value => Math.min(1,Math.max(0,value));
  const point = event => {
    const rect = surface.getBoundingClientRect();
    return [clamp((event.clientX-rect.left)/rect.width), clamp((event.clientY-rect.top)/rect.height)];
  };
  let start = null;
  let pointer = null;
  let current = [.5, .5];
  function move(to, keyboard = false) {
    current = to;
    const [x,y] = to.map(n => Math.round(n * 100));
    cursor.style.left = to[0] * 100 + "%";
    cursor.style.top = to[1] * 100 + "%";
    if (keyboard) cursor.scrollIntoView({block:"nearest", inline:"nearest"});
    position.textContent = (start ? "두 번째" : "첫 번째") + " 모서리, 가로 " + x + "%, 세로 " + y + "%";
  }
  function draw(from, end) {
    const [x0,y0,x1,y1] = [Math.min(from[0],end[0]), Math.min(from[1],end[1]),
      Math.max(from[0],end[0]), Math.max(from[1],end[1])];
    Object.assign(outline.style, {left:`${x0*100}%`,top:`${y0*100}%`,
      width:`${(x1-x0)*100}%`,height:`${(y1-y0)*100}%`});
    outline.hidden = false;
    return [x0,y0,x1,y1];
  }
  function choose(end, from = start) {
    if (!from) {
      start = end;
      outline.hidden = true;
      move(end);
      return;
    }
    const bbox = draw(from, end);
    const minimum = .01 - Number.EPSILON; // A single arrow step is exactly 1% before rounding.
    if (bbox[2]-bbox[0] < minimum || bbox[3]-bbox[1] < minimum) {
      start = from;
      outline.hidden = true;
      move(end);
      position.textContent = "가로와 세로가 모두 1% 이상이 되도록 두 번째 모서리를 옮겨 주세요.";
      return;
    }
    surface.remove();
    cursor.remove();
    onSelected(bbox);
  }
  surface.addEventListener("keydown", event => {
    if (event.altKey || event.ctrlKey || event.metaKey || event.isComposing) return;
    if (event.key === "Escape") {
      event.preventDefault();
      onCancel();
      return;
    }
    const delta = {ArrowLeft:[-1,0], ArrowRight:[1,0], ArrowUp:[0,-1], ArrowDown:[0,1]}[event.key];
    if (!delta || pointer) return;
    event.preventDefault();
    move(current.map((n,i) => clamp(n + delta[i] * (event.shiftKey ? .1 : .01))), true);
    if (start) draw(start, current);
  });
  // Native keyboard and assistive activation. Pointer taps finish on pointerup.
  surface.addEventListener("click", event => {
    if (event.detail === 0 && !pointer) choose(current);
  });
  surface.addEventListener("pointerdown",event=>{
    if (pointer || event.button !== 0) return;
    pointer = {id:event.pointerId, origin:point(event)};
  });
  surface.addEventListener("pointermove",event=>{
    if (pointer?.id === event.pointerId) draw(start ?? pointer.origin, point(event));
  });
  surface.addEventListener("pointerup",event=>{
    if (pointer?.id !== event.pointerId) return;
    const end = point(event);
    const {origin} = pointer;
    pointer = null;
    const dragged = end.some((v,i) => Math.abs(v-origin[i]) >= .01);
    choose(end, start ?? (dragged ? origin : null));
  });
  const abandon = ()=>{
    if (pointer === null) return;
    pointer = null;
    outline.hidden = true;
  };
  surface.addEventListener("pointercancel",abandon);
  surface.addEventListener("pointerleave",abandon);
  surface.focus({preventScroll:true});
  move(current, true);
  return true;
}

export function clearManualRegion(frame) {
  const layer = frame?.contentDocument?.querySelector("#manual-region-layer");
  if (!layer) return;
  const image = layer.querySelector("img");
  layer.replaceWith(image);
  layer.dispatchEvent(new Event("region-cleared"));
}

// A local reading aid. The mark belongs to this preview only and is never a model input.
export function markTableColumn(frame, detail, button, note) {
  const layer = () => frame.contentDocument?.getElementById("manual-region-layer");
  const clear = () => {
    clearManualRegion(frame);
    button.focus({ preventScroll: true });
  };
  if (layer()?.dataset.column) return clear();
  if (layer()) {
    note.textContent = "먼저 진행 중인 영역 선택을 마쳐 주세요.";
    return;
  }
  const started = selectManualRegion(frame, detail, () => {
    button.textContent = "표시 지우기";
    note.textContent = "이 화면에만 표시됩니다.";
    button.focus({ preventScroll: true });
  }, clear);
  if (!started) {
    note.textContent = "페이지가 열린 뒤 다시 시도하세요.";
    return;
  }
  const current = layer();
  current.dataset.column = "true";
  current.querySelector("button").setAttribute("aria-label",
    "열 표시. 방향키로 이동하고 Enter로 두 모서리를 지정하세요. Esc로 취소합니다.");
  note.textContent = "열 제목과 값이 함께 보이도록 드래그하거나 두 모서리를 선택하세요.";
  button.textContent = "선택 취소";
  current.addEventListener("region-cleared", () => {
    button.textContent = "열 직접 표시";
    note.textContent = "";
  }, { once: true });
}
