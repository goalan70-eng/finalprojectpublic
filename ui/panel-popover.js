// Native popovers handle outside clicks, Escape and focus restoration. Keep
// both the conversation history and the reader actions inside the viewport.
export function setupPanelPopover(toggle, panel) {
  const items = () => [...panel.querySelectorAll("a[href], button:enabled")];
  // A breakpoint or divider drag can move the trigger while the native popover is open.
  function place() {
    const rect = toggle.getBoundingClientRect();
    if (!rect.width || !rect.height) {
      watcher.disconnect();
      if (panel.matches(":popover-open")) panel.hidePopover();
      return;
    }
    const gap = 8;
    const below = innerHeight - rect.bottom - gap * 2;
    const above = rect.top - gap * 2;
    const useTop = below < 200 && above > below;
    panel.style.maxHeight = Math.max(0, useTop ? above : below) + "px";
    panel.style.top = useTop ? "auto" : rect.bottom + gap + "px";
    panel.style.bottom = useTop ? innerHeight - rect.top + gap + "px" : "auto";
    panel.style.left = "clamp(8px, calc(" + rect.right + "px - var(--popup-width)), 100vw - var(--popup-width) - 8px)";
  }
  const watcher = new ResizeObserver(place);
  panel.addEventListener("beforetoggle", event => {
    const opening = event.newState === "open";
    toggle.setAttribute("aria-expanded", String(opening));
    watcher.disconnect();
    if (!opening) return;
    place();
    watcher.observe(document.documentElement);
    watcher.observe(toggle.closest(".chat-dock, #viewer-panel") || toggle);
    watcher.observe(toggle.parentElement);
  });
  toggle.addEventListener("keydown", event => {
    if (!["ArrowDown", "ArrowUp"].includes(event.key)) return;
    event.preventDefault();
    if (!panel.matches(":popover-open")) toggle.click();
    items().at(event.key === "ArrowDown" ? 0 : -1)?.focus();
  });
  panel.addEventListener("keydown", event => {
    if (!["Home", "End", "ArrowUp", "ArrowDown"].includes(event.key)) return;
    const options = items();
    if (!options.length) return;
    event.preventDefault();
    const index = options.indexOf(document.activeElement);
    const next = event.key === "Home" ? 0 : event.key === "End" ? -1
      : (index + (event.key === "ArrowDown" ? 1 : -1) + options.length) % options.length;
    options.at(next).focus();
  });
  panel.addEventListener("click", event => {
    if (event.target.closest("a,button") && panel.matches(":popover-open")) panel.hidePopover();
  }, true);
}
