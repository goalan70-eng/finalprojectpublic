/** Akasha mode D. No terminal interaction or HTTP, identity or database dependencies. */
import { mkdtemp, realpath, rm, stat } from 'node:fs/promises';
import { join } from 'node:path';
import { ArchiveError, openVerified, seal } from './archive.mjs';
import { restoreWorkspace } from './workspace.mjs';

export { ArchiveError, fingerprintRecipientCertificate } from './archive.mjs';

const MODE = 'D';

/** Publish to an explicit new target. The caller supplies its approved bundle and pinned certificate. */
export function sealRecipientArchive({bundle, target, recipient, signal, progress}) {
  return seal({mode: MODE, bundle, target, recipient, signal, progress});
}

/** Give a sealed file to an awaited consumer within its private staging lifetime. */
export async function withSealedRecipientArchive({bundle, stagingRoot, recipient, signal, progress}, consume) {
  if (typeof consume !== 'function') throw new ArchiveError('EXPORT_CONSUMER_REQUIRED');
  signal?.throwIfAborted();
  const root = await realpath(stagingRoot);
  const stage = await mkdtemp(join(root, '.akasha-export-'));
  const path = join(stage, 'recipient.akash');
  try {
    await sealRecipientArchive({bundle, target: path, recipient, signal, progress});
    const {size} = await stat(path);
    signal?.throwIfAborted();
    return await consume({path, bytes: size, signal});
  } finally {
    await rm(stage, {recursive: true, force: true});
  }
}

function restoreOptions({input, stagingRoot, recipient, signal, progress, limits}) {
  return {mode: MODE, input, stagingRoot, recipient, signal, progress, limits};
}

/** Expose authenticated, digest-verified files only during the awaited callback. */
export function openRecipientArchive(options, consume) {
  return openVerified({...restoreOptions(options), consume});
}

/** Reuse the workspace adapter for a trusted identity, destination policy and transaction. */
export function restoreRecipientWorkspace(options, context) {
  return restoreWorkspace(restoreOptions(options), context);
}
