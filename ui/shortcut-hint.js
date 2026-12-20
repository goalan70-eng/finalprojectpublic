import { claimShortcutHint } from "./api.js";
import { $ } from "./dom.js";

export function initShortcutHint(session) {
  if (session.shortcut_hint === false || (session.shortcut_hint == null && history.state?.akashaShortcutsSeen)) return;
  const hint = $("shortcut-hint");
  // Measure the first-visit layout during the cover transition. The hint
  // stays hidden until the workspace is active and the session allows it.
  const list = hint.querySelector("dl");
  for (const row of document.querySelectorAll("#settings-shortcuts [data-first-use]")) {
    list.append(row.cloneNode(true));
  }
  hint.dataset.pending = "";
  const events = new AbortController();
  const options = { signal: events.signal };
  function dismiss() {
    delete hint.dataset.pending;
    hint.hidden = true;
    events.abort();
  }
  $("search-form").addEventListener("submit", dismiss, options);
  $("chat-new").addEventListener("click", dismiss, options);
  $("shortcut-hint-all").addEventListener("click", dismiss, options);
  $("shortcut-hint-close").addEventListener("click", () => {
    dismiss();
    const target = $("register-first-open").getClientRects().length ? $("register-first-open") : $("question");
    target.focus({ preventScroll: true });
  }, options);

  // The book and initial setup dialogs can finish in either order. Never take focus from them.
  async function onWorkspace() {
    if (document.hidden || document.querySelector("dialog[open]")) return;
    document.removeEventListener("close", onWorkspace, true);
    document.removeEventListener("visibilitychange", onWorkspace);
    if (session.shortcut_hint === true) {
      try {
        if (!(await claimShortcutHint()).show || events.signal.aborted) return dismiss();
      } catch { return dismiss(); } // Optional guidance must not block the workspace.
    } else {
      // The standalone HTML build has no server session. Keep only a flag on this history entry.
      try { history.replaceState({ ...history.state, akashaShortcutsSeen: true }, ""); } catch {}
    }
    delete hint.dataset.pending;
    hint.hidden = false;
  }
  document.addEventListener("close", onWorkspace, { ...options, capture: true });
  document.addEventListener("visibilitychange", onWorkspace, options);
  void onWorkspace();
}
