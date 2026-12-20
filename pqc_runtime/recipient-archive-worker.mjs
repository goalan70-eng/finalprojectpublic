/** Internal one-shot IPC worker for the Python host. Its stdio is private to the parent service. */
import { createInterface } from 'node:readline';
import { openRecipientArchive, withSealedRecipientArchive } from './recipient-archive.mjs';

const input = createInterface({input: process.stdin});
const messages = input[Symbol.asyncIterator]();
let credential;
try {
  const next = await messages.next();
  if (next.done) throw new Error('missing request');
  const {action, options, passphrase} = JSON.parse(next.value);
  const hold = async (kind, value) => {
    process.stdout.write(JSON.stringify({kind, ...value}) + '\n');
    await messages.next(); // Keep staged bytes alive until parent finishes consuming them.
  };
  if (action === 'seal') {
    await withSealedRecipientArchive(options, ({path, bytes}) => hold('sealed', {path, bytes}));
  } else if (action === 'open') {
    credential = Buffer.from(passphrase);
    await openRecipientArchive({...options, recipient: {...options.recipient, privateKeyPassphrase: credential}},
      ({manifest, paths}) => hold('verified', {manifest, paths}));
  } else {
    throw new Error('unknown operation');
  }
} catch (error) {
  const code = typeof error.code === 'string' && /^[A-Z0-9_]+$/u.test(error.code) ? error.code : 'ARCHIVE_WORKER_FAILED';
  process.stdout.write(JSON.stringify({error: code}) + '\n');
  process.exitCode = 1;
} finally {
  credential?.fill(0);
  input.close();
}
