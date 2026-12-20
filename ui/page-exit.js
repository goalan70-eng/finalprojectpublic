let hasWork;

function warnBeforeExit(event) {
  if (!hasWork()) return;
  event.preventDefault();
  event.returnValue = true;
}

export function protectWorkspace(check) {
  hasWork = check;
  window.addEventListener("beforeunload", warnBeforeExit);
}

// Expired sessions and confirmed workspace replacements must not be cancellable
// by the warning meant for an accidental refresh or closing the browser tab.
export function replaceWorkspace(url) {
  window.removeEventListener("beforeunload", warnBeforeExit);
  if (url) window.location.replace(url);
  else window.location.reload();
}
