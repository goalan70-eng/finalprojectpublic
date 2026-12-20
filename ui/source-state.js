import { sourceState } from "./api.js";
import { registrationPhase } from "./document-filters.js";
import { $, status } from "./dom.js";

export function stateNotice(message = "", failed = false) {
  const node = $("source-state-status");
  status(node, message, failed);
  node.hidden = !message;
}

export function currentSource(versions, source) {
  const entry = versions.get(source.document_id);
  return Boolean(entry && entry.version === source.version && (entry.current || entry.searchable === true));
}

export function versionsChanged(versions, knownVersions) {
  return knownVersions && (versions.size !== knownVersions.size ||
    [...knownVersions.values()].some(item => {
      const next = versions.get(item.document_id);
      return next?.version !== item.version || next.current !== item.current || next.edition !== item.edition;
    }));
}

export function checkReferences(versions, checked, drop) {
  let revoked = false;
  let revised = false;
  for (const item of checked) {
    if (currentSource(versions, item)) continue;
    const hasAccess = versions.get(item.document_id)?.version === item.version;
    revoked ||= !hasAccess;
    revised ||= hasAccess;
    drop(item.document_id, hasAccess);
  }
  return { revoked, revised };
}

// A post-response validation may never reuse the periodic read that predates the response.
export function setupSourceChecks({
  paused, hasGrade, checkIdentity, requesting, fail, accept, onRecovery,
  sources, readRegistrations, applyRegistration, renderSources,
}) {
  let stateCheck = null;
  let identityCheck = null;
  let lastCheckAt = -Infinity;
  let resumeCheck;

  // afterResponse: the check a question makes after its response arrived (displayRequest). Only that check decides whether
  // the answer may be shown.
  async function refreshSourceState(afterResponse = false) {
    let versions;
    try {
      versions = await sourceState();
    } catch {
      if (requesting() && !afterResponse) {
        // A routine check failed while a question is being answered (the server is busy with it). Nothing from this
        // question is on screen yet and it is shown only after a check started after its response succeeds, so the
        // question is not cancelled here; that later check applies any change, or clears everything if it fails too.
        return null;
      }
      fail();
      return null;
    }
    const recovered = accept(versions);
    if (!afterResponse) {
      // The tasks panel can miss a transition during reload. Poll pending registrations too,
      // but never overwrite a newer response or a different copy under the same ID.
      const active = new Map();
      for (const source of sources.values()) {
        if (registrationPhase(source) && !source.registering) {
          active.set(source.id, { source, state: source.state, indexing: source.indexing, semantic: source.semantic });
        }
      }
      if (active.size) {
        const updates = await readRegistrations([...active.keys()]);
        let changed = false;
        for (const [id, detail] of updates) {
          const before = active.get(id);
          const source = sources.get(id);
          if (!source || source !== before?.source || source.registering || source.state !== before.state
            || source.indexing !== before.indexing || source.semantic !== before.semantic) continue;
          if (detail.status !== "ready"
            && !(source.state === "pending" && ["failed", "unsupported"].includes(detail.status))) continue;
          applyRegistration(source, detail);
          changed = true;
        }
        if (changed) renderSources();
      }
    }
    if (recovered) onRecovery(versions);
    return versions;
  }

  async function checkSources(signal) {
    // Validate a completed query with a check started after its response.
    if (signal && stateCheck) await stateCheck;
    signal?.throwIfAborted();
    if (!stateCheck) {
      lastCheckAt = performance.now();
      stateCheck = refreshSourceState(Boolean(signal)).finally(() => { stateCheck = null; });
    }
    return stateCheck;
  }

  function checkWhenActive() {
    // Only suspend periodic refresh during exclusive workspace operations.
    // A question still checks the source version and access after its response.
    if (paused()) return;
    if (!document.hidden && performance.now() - lastCheckAt >= 600) void checkSources();
    // 2026-12-10: a grade changed on another screen is read at every check, not only when the readable reports change,
    // so the counts of the condition search (loadCoverage) follow it within one check, or at once on coming back here.
    if (!document.hidden && hasGrade() && !identityCheck) {
      identityCheck = checkIdentity().finally(() => { identityCheck = null; });
    }
  }

  function checkOnResume() {
    clearTimeout(resumeCheck);
    if (!document.hidden) resumeCheck = setTimeout(checkWhenActive, Math.max(0, 601 - (performance.now() - lastCheckAt)));
  }

  return {
    checkSources, checkWhenActive, checkOnResume,
    waitForChecks: () => Promise.allSettled([stateCheck, identityCheck]),
  };
}
