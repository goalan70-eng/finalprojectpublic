import { isDeepStrictEqual } from 'node:util';
import { ArchiveError, openVerified } from './archive.mjs';

const COMPATIBILITY_FIELDS = ['schema', 'extractor', 'model', 'tokenizer', 'dimension', 'chunking', 'policy'];

export function compatible(profile, active) {
  return Boolean(profile && active && COMPATIBILITY_FIELDS.every(
    field => typeof active[field] === 'string' && active[field] === profile[field],
  ));
}

// transaction() may only expose the requesting account's workspace. It performs
// policy and destination reads, confirmation and publication as one unit.
export function restoreWorkspace(archive, {identity, transaction, confirm}) {
  if (!identity?.principal || typeof transaction !== 'function' || typeof confirm !== 'function') {
    throw new ArchiveError('WORKSPACE_CONTEXT_REQUIRED');
  }
  return openVerified({...archive, consume: verified => transaction(identity, async destination => {
    const {manifest, paths, signal, mode} = verified;
    const approved = new Map();
    const counts = {documents: manifest.documents.length, bytes: 0, newBytes: 0,
      inserts: 0, duplicate: 0, conflict: 0, held: 0, reused: 0, reindex: 0};
    const entries = manifest.entries.map((entry, i) => ({...entry, path: paths[i]}));
    for (const entry of entries) counts.bytes += entry.bytes;
    const originals = new Map(entries.filter(e => e.kind === 'original').map(e => [e.sha256, e]));
    const artifacts = new Map();
    for (const entry of entries) {
      if (entry.kind === 'original') continue;
      if (!artifacts.has(entry.document)) artifacts.set(entry.document, []);
      artifacts.get(entry.document).push(entry);
    }
    const candidates = new Map();
    for (const document of manifest.documents) {
      signal?.throwIfAborted();
      // The archived grade is an input to review. It never becomes a grant.
      const {sha256, format, grade} = document;
      const policy = await destination.review({sha256, format, sourceGrade: grade});
      if (!policy?.allowed || !['1', '2', '3', '4', '5'].includes(policy.effectiveGrade)) {
        counts.held++;
        continue;
      }
      candidates.set(sha256, {
        assigned: {...document, grade: policy.effectiveGrade},
        existing: await destination.existing(sha256),
      });
    }
    for (const [sha256, {assigned, existing}] of candidates) {
      signal?.throwIfAborted();
      const before = assigned.revision?.before;
      const predecessor = candidates.get(before);
      const rebuild = [];
      if (before && !(predecessor && !predecessor.existing) && !await destination.linkVisible(before)) {
        delete assigned.revision;
        rebuild.push({kind: 'revision', reason: 'predecessor_unavailable'});
      }
      if (existing) {
        counts[isDeepStrictEqual(existing, assigned) ? 'duplicate' : 'conflict']++;
        continue;
      }
      const reusable = [];
      for (const item of artifacts.get(sha256) ?? []) {
        const active = await destination.compatibility(item.kind, assigned);
        if (compatible(item.profile, active) && await destination.inspect(item, assigned)) reusable.push(item);
        else rebuild.push({kind: item.kind, reason: 'incompatible_or_invalid'});
      }
      if (mode === 'A') rebuild.push({kind: 'legacy_indexes', reason: 'compatibility_unproven'});
      const original = originals.get(sha256);
      approved.set(sha256, {document: assigned, original, reusable, rebuild});
      counts.inserts++;
      counts.newBytes += original.bytes + reusable.reduce((total, e) => total + e.bytes, 0);
      counts.reused += reusable.length;
      counts.reindex += rebuild.length;
    }
    if (!await confirm(Object.freeze({...counts}))) return {status: 'cancelled', ...counts};
    signal?.throwIfAborted();
    if (counts.inserts) await destination.apply([...approved.values()], signal);
    return {status: 'verified', ...counts};
  })});
}
