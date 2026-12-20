import {
  argon2, createCipheriv, createDecipheriv, createHash, pbkdf2, randomBytes,
  sign, verify, X509Certificate,
} from 'node:crypto';
import { execFile } from 'node:child_process';
import { createReadStream, createWriteStream } from 'node:fs';
import { link, lstat, mkdtemp, open, rm, writeFile } from 'node:fs/promises';
import { dirname, join, resolve } from 'node:path';
import { Readable, Transform } from 'node:stream';
import { pipeline } from 'node:stream/promises';
import { promisify } from 'node:util';
import { constants, createZstdCompress, createZstdDecompress } from 'node:zlib';

const MAGIC = Buffer.from('AKASHEX1');
const LEGACY = Buffer.from('AKASHA01');
const PREFIX = 8 + 1 + 12 + 2;
const TAG = 16;
const SIGNATURE = 3309;
const SIGN_DOMAIN = Buffer.from('Akasha workspace v1 ML-DSA-65 ciphertext SHA-512\0');
const MAX_META = 12_000_000;
const MAX_BYTES = 2 * 1024 ** 3;
const CHUNK = 256 * 1024;
const FILE_TYPES = new Set(['pdf', 'pptx', 'docx', 'xlsx', 'csv', 'png', 'jpg', 'tiff']);
const ARTIFACTS = new Set(['text', 'ocr', 'bm25', 'embedding', 'coordinates', 'visual', 'classification', 'provenance']);
const PROFILE = ['schema', 'extractor', 'model', 'tokenizer', 'dimension', 'chunking', 'policy'];
const TYPE_STATES = new Set(['manual', 'recommended', 'confirmed', 'unclassified']);
const HASH = /^[0-9a-f]{64}$/u;
const derive = promisify(argon2);
const deriveLegacy = promisify(pbkdf2);
const utf8 = new TextDecoder('utf-8', {fatal: true});

export class ArchiveError extends Error {
  constructor(code) {
    super(code);
    this.name = 'ArchiveError';
    this.code = code;
  }
}

function requireValid(condition, code = 'INVALID_ARCHIVE') {
  if (!condition) throw new ArchiveError(code);
}

function only(object, keys) {
  return object && typeof object === 'object' && !Array.isArray(object)
    && Object.keys(object).every(key => keys.includes(key));
}

function textWithin(value, length) {
  return typeof value === 'string' && value.length > 0 && value.length <= length
    && !/\p{Cc}/u.test(value);
}

function isHash(value) {
  return typeof value === 'string' && HASH.test(value);
}

function validateManifest(manifest) {
  requireValid(only(manifest, ['version', 'documents', 'entries']) && manifest.version === 1);
  const {documents, entries} = manifest;
  requireValid(Array.isArray(documents) && documents.length >= 1 && documents.length <= 5000
    && Array.isArray(entries) && entries.length <= 35000);
  const documentHashes = new Set();
  for (const doc of documents) {
    requireValid(only(doc, ['sha256', 'format', 'label', 'grade', 'topics', 'type', 'revision', 'manualTopics'])
      && isHash(doc.sha256) && !documentHashes.has(doc.sha256) && FILE_TYPES.has(doc.format)
      && textWithin(doc.label, 200) && ['1', '2', '3', '4', '5'].includes(doc.grade)
      && Array.isArray(doc.topics) && doc.topics.length <= 20 && doc.topics.every(x => textWithin(x, 80))
      && (doc.manualTopics === undefined || typeof doc.manualTopics === 'boolean'));
    requireValid((doc.type === undefined || (only(doc.type, ['id', 'state', 'source']) && (doc.type.id === null || textWithin(doc.type.id, 80))
      && TYPE_STATES.has(doc.type.state) && (doc.type.source === undefined || textWithin(doc.type.source, 32)))));
    documentHashes.add(doc.sha256);
  }
  for (const doc of documents) {
    requireValid(doc.revision === undefined || (only(doc.revision, ['mode', 'before', 'after'])
      && doc.revision.mode === 'position-text-v1' && doc.revision.after === doc.sha256
      && doc.revision.before !== doc.sha256 && documentHashes.has(doc.revision.before)));
  }
  const originals = new Set();
  const artifacts = new Set();
  let total = 0;
  for (const item of entries) {
    requireValid(only(item, ['kind', 'sha256', 'bytes', 'document', 'profile'])
      && isHash(item.sha256) && Number.isSafeInteger(item.bytes) && item.bytes >= 1);
    total += item.bytes;
    requireValid(total <= MAX_BYTES, 'SIZE_LIMIT');
    if (item.kind === 'original') {
      requireValid(documentHashes.has(item.sha256) && !originals.has(item.sha256)
        && item.document === undefined && item.profile === undefined);
      originals.add(item.sha256);
      continue;
    }
    const key = item.kind + ':' + item.document;
    requireValid(ARTIFACTS.has(item.kind) && documentHashes.has(item.document) && !artifacts.has(key)
      && only(item.profile, PROFILE) && Object.keys(item.profile).length === PROFILE.length
      && PROFILE.every(k => textWithin(item.profile[k], 200)));
    artifacts.add(key);
  }
  requireValid(originals.size === documentHashes.size);
}

function requirePassword(password, legacy = false) {
  requireValid(typeof password === 'string' && password.length >= (legacy ? 8 : 12)
    && (legacy || Buffer.byteLength(password) <= 1024), 'INVALID_PASSWORD');
}

function passwordKey(password, nonce) {
  requirePassword(password);
  return derive('argon2id', {
    message: Buffer.from(password), nonce, parallelism: 4,
    tagLength: 32, memory: 65536, passes: 3,
  });
}

// RFC 3394 default initial value. OpenSSL implements key wrapping and validation.
function wrapPassword(key, bytes, decrypt = false) {
  const operation = decrypt ? createDecipheriv : createCipheriv;
  const cipher = operation('id-aes256-wrap', key, Buffer.alloc(8, 0xa6));
  return Buffer.concat([cipher.update(bytes), cipher.final()]);
}

function inspectRecipient(recipient) {
  requireValid(typeof recipient?.openssl === 'string' && typeof recipient.certificate === 'string'
    && isHash(recipient.pin), 'RECIPIENT_CONFIGURATION');
}

function openssl(program, args, data, signal) {
  return new Promise((resolveResult, reject) => {
    const child = execFile(program, args, {
      encoding: 'buffer', maxBuffer: 64 * 1024, windowsHide: true, timeout: 15000, signal,
    }, (error, out) => {
      if (error) reject(new ArchiveError('CMS_OPERATION_FAILED'));
      else resolveResult(out);
    });
    child.stdin.on('error', () => {});
    child.stdin.end(data);
  });
}

async function readRecipientCertificate(certificate) {
  const source = await open(certificate, 'r');
  let pem;
  try {
    const {size} = await source.stat();
    requireValid(size > 0 && size <= 16384, 'RECIPIENT_CONFIGURATION');
    pem = Buffer.alloc(size);
    await readExactly(source, pem, 0);
  } finally {
    await source.close();
  }
  let certificateObject;
  try {
    certificateObject = new X509Certificate(pem);
  } catch {
    throw new ArchiveError('RECIPIENT_CERTIFICATE_INVALID');
  }
  requireValid(certificateObject.publicKey.asymmetricKeyType === 'ml-kem-768', 'RECIPIENT_CERTIFICATE_INVALID');
  const pin = createHash('sha256').update(certificateObject.raw).digest('hex');
  return {cert: certificateObject, pin};
}

export async function fingerprintRecipientCertificate(certificate) {
  const {pin} = await readRecipientCertificate(certificate);
  return pin;
}

async function withRecipient(recipient, stage, signal, operation, historical = false) {
  inspectRecipient(recipient);
  const {cert, pin} = await readRecipientCertificate(recipient.certificate);
  const now = new Date();
  requireValid(pin === recipient.pin
    && (historical || (now >= cert.validFromDate && now <= cert.validToDate)), 'RECIPIENT_NOT_TRUSTED');
  const path = join(stage, 'recipient.pem');
  await writeFile(path, cert.toString(), {flag: 'wx', mode: 0o600, signal});
  return operation(path);
}

async function wrapRecipient(recipient, data, stage, signal, decrypt) {
  return withRecipient(recipient, stage, signal, async cert => {
    const command = ['cms', '-binary'];
    if (decrypt) {
      requireValid(typeof recipient.privateKey === 'string', 'RECIPIENT_CONFIGURATION');
      // Inspection is bounded to the small key envelope. The profile is fail-closed.
      const description = await openssl(recipient.openssl, [...command, '-cmsout', '-inform', 'DER', '-print'], data, signal);
      const descriptionText = description.toString('utf8');
      requireValid(/id-smime-ct-authEnvelopedData/u.test(descriptionText)
        && /id-alg-ml-kem-768|ML-KEM-768|2\.16\.840\.1\.101\.3\.4\.4\.2/u.test(descriptionText)
        && /aes-256-gcm/u.test(descriptionText), 'CMS_PROFILE');
      const decryptCommand = [...command, '-decrypt', '-inform', 'DER',
        '-recip', cert, '-inkey', resolve(recipient.privateKey)];
      if (recipient.privateKeyPassphrase !== undefined) {
        const password = recipient.privateKeyPassphrase;
        requireValid(Buffer.isBuffer(password) && password.length > 0 && password.length <= 768
          && !password.some(byte => byte === 0 || byte === 10 || byte === 13), 'RECIPIENT_CONFIGURATION');
        const envelope = join(stage, 'recipient-envelope.der');
        // The disk input is the small encrypted CMS envelope. Stdin is reserved for the key passphrase.
        await writeFile(envelope, data, {flag: 'wx', mode: 0o600, signal});
        const input = Buffer.concat([password, Buffer.from('\n')]);
        try {
          return await openssl(recipient.openssl, [...decryptCommand, '-in', envelope, '-passin', 'stdin'],
            input, signal);
        } finally {
          input.fill(0);
        }
      }
      return openssl(recipient.openssl, decryptCommand, data, signal);
    }
    return openssl(recipient.openssl, [...command, '-encrypt', '-aes-256-gcm',
      '-outform', 'DER', '-recip', cert], data, signal);
  }, decrypt && recipient?.allowExpiredForRestore === true);
}

function readSize(size) {
  const bytes = Buffer.alloc(4);
  bytes.writeUInt32BE(size);
  return bytes;
}

async function readExactly(handle, bytes, position) {
  let offset = 0;
  while (offset < bytes.length) {
    const part = await handle.read(bytes, offset, bytes.length - offset, position + offset);
    requireValid(part.bytesRead > 0);
    offset += part.bytesRead;
  }
}

async function* inputBytes(manifest, entries, signal) {
  yield readSize(manifest.length);
  yield manifest;
  for (const {path, bytes, sha256} of entries) {
    signal?.throwIfAborted();
    const info = await lstat(path);
    requireValid(info.isFile() && info.size === bytes, 'SOURCE_CHANGED');
    const hash = createHash('sha256');
    let seen = 0;
    for await (const data of createReadStream(path, {highWaterMark: CHUNK, end: bytes - 1, signal})) {
      seen += data.length;
      hash.update(data);
      yield data;
    }
    requireValid(seen === bytes && hash.digest('hex') === sha256, 'SOURCE_CHANGED');
  }
}

function meter(hash, progress, stage) {
  let bytes = 0;
  return new Transform({
    transform(data, _, cb) {
      try {
        hash?.update(data);
        bytes += data.length;
        requireValid(bytes <= MAX_BYTES + MAX_META + 64 * 1024 * 1024, 'SIZE_LIMIT');
        progress?.({stage, bytes});
        cb(null, data);
      } catch (error) {
        cb(error);
      }
    },
  });
}

function signatureKey(key, type) {
  requireValid(key?.type === type && key.asymmetricKeyType === 'ml-dsa-65', 'SIGNER_CONFIGURATION');
  return key;
}

function body(mode, encrypt) {
  if (mode === 'B') return [];
  return encrypt
    ? [createZstdCompress({params: {[constants.ZSTD_c_compressionLevel]: 3}})]
    : [createZstdDecompress({params: {[constants.ZSTD_d_windowLogMax]: 23}})];
}

async function makeStage(stagingRoot) {
  return mkdtemp(join(resolve(stagingRoot), '.akasha-stage-'), {encoding: 'utf8'});
}

export async function seal({bundle, target, mode, password, recipient, signer, signal, progress}) {
  requireValid(['B', 'C', 'D', 'E'].includes(mode), 'UNSUPPORTED_MODE');
  const manifest = {
    version: 1, documents: bundle.documents,
    entries: bundle.entries.map(({path, ...item}) => item),
  };
  validateManifest(manifest);
  const encoded = Buffer.from(JSON.stringify(manifest));
  requireValid(encoded.length <= MAX_META, 'SIZE_LIMIT');
  if (mode === 'E') signatureKey(signer, 'private');
  const stage = await makeStage(dirname(target));
  const tmp = join(stage, 'sealed');
  const dek = randomBytes(32);
  let kek;
  try {
    const nonce = randomBytes(12);
    let wrapped;
    if (mode === 'B' || mode === 'C') {
      const salt = randomBytes(16);
      kek = await passwordKey(password, salt);
      wrapped = Buffer.concat([salt, wrapPassword(kek, dek)]);
    } else {
      wrapped = await wrapRecipient(recipient, dek, stage, signal, false);
    }
    signal?.throwIfAborted();
    requireValid(wrapped.length > 0 && wrapped.length <= 16384);
    const header = Buffer.concat([MAGIC, Buffer.from(mode), nonce, Buffer.alloc(2), wrapped]);
    header.writeUInt16BE(wrapped.length, PREFIX - 2);
    const cipher = createCipheriv('aes-256-gcm', dek, nonce, {authTagLength: TAG});
    cipher.setAAD(header);
    const transcript = mode === 'E' ? createHash('sha512').update(header) : null;
    await writeFile(tmp, header, {flag: 'wx', mode: 0o600, signal});
    await pipeline(
      Readable.from(inputBytes(encoded, bundle.entries, signal)),
      meter(null, progress, 'seal'), ...body(mode, true), cipher, meter(transcript),
      createWriteStream(tmp, {flags: 'a'}), {signal},
    );
    const tag = cipher.getAuthTag();
    const trailer = transcript
      ? Buffer.concat([tag, sign(null, Buffer.concat([SIGN_DOMAIN, transcript.update(tag).digest()]), signer)])
      : tag;
    await writeFile(tmp, trailer, {flag: 'a', signal});
    signal?.throwIfAborted();
    await link(tmp, target); // Atomic no-clobber publication on the target filesystem.
  } finally {
    dek.fill(0);
    kek?.fill(0);
    await rm(stage, {recursive: true, force: true});
  }
}

async function* verifiedPlaintext(handle, size, mode, stagingRoot, options) {
  const {password, recipient, trustedSigner, signal, progress} = options;
  if (mode === 'E') signatureKey(trustedSigner, 'public');
  requireValid(size <= MAX_BYTES + MAX_META + 64 * 1024 * 1024, 'SIZE_LIMIT');
  const prefix = Buffer.alloc(PREFIX);
  await readExactly(handle, prefix, 0);
  requireValid(prefix.subarray(0, 8).equals(MAGIC), 'UNSUPPORTED_VERSION');
  requireValid(prefix.toString('ascii', 8, 9) === mode, 'MODE_MISMATCH');
  const wrappedSize = prefix.readUInt16BE(PREFIX - 2);
  const start = PREFIX + wrappedSize;
  const suffix = TAG + (mode === 'E' ? SIGNATURE : 0);
  requireValid(wrappedSize > 0 && wrappedSize <= 16384 && size > start + suffix);
  const wrapped = Buffer.alloc(wrappedSize);
  await readExactly(handle, wrapped, PREFIX);
  const trailer = Buffer.alloc(suffix);
  await readExactly(handle, trailer, size - suffix);
  const header = Buffer.concat([prefix, wrapped]);
  const tag = trailer.subarray(0, TAG);
  const verified = join(stagingRoot, 'verified-stream');
  let dek, kek;
  try {
    if (mode === 'B' || mode === 'C') {
      requireValid(wrapped.length === 56);
      kek = await passwordKey(password, wrapped.subarray(0, 16));
      try { dek = wrapPassword(kek, wrapped.subarray(16), true); } catch { throw new ArchiveError('AUTHENTICATION_FAILED'); }
    } else {
      dek = await wrapRecipient(recipient, wrapped, stagingRoot, signal, true);
    }
    requireValid(dek.length === 32);
    const decipher = createDecipheriv('aes-256-gcm', dek, prefix.subarray(9, 21), {authTagLength: TAG});
    decipher.setAAD(header);
    decipher.setAuthTag(tag);
    const transcript = mode === 'E' ? createHash('sha512').update(header) : null;
    await pipeline(
      handle.createReadStream({start, end: size - suffix - 1, highWaterMark: CHUNK, autoClose: false}),
      meter(transcript, progress, 'authenticate'), decipher,
      createWriteStream(verified, {mode: 0o600, flags: 'wx'}), {signal},
    );
    if (transcript) {
      requireValid(verify(null, Buffer.concat([SIGN_DOMAIN, transcript.update(tag).digest()]),
        trustedSigner, trailer.subarray(TAG)), 'SIGNATURE_INVALID');
    }
  } catch (error) {
    signal?.throwIfAborted();
    if (error instanceof ArchiveError || !String(error.message).includes('Unsupported state or unable to authenticate')
      && !['ERR_OSSL_EVP_CIPHERUPDATE_FAILED', 'ERR_OSSL_BAD_DECRYPT'].includes(error.code)) throw error;
    throw new ArchiveError('AUTHENTICATION_FAILED');
  } finally {
    dek?.fill(0);
    kek?.fill(0);
  }
  const source = createReadStream(verified, {highWaterMark: CHUNK, signal});
  const unpacked = meter(null, progress, 'unpack');
  const streaming = pipeline(source, ...body(mode, false), unpacked, {signal});
  // Catch early, then propagate through the iterator/final await.
  streaming.catch(() => {});
  try {
    yield* unpacked;
    await streaming;
  } finally {
    unpacked.destroy();
    await streaming.catch(() => {});
  }
}

function decodeJSON(data) {
  try {
    return JSON.parse(utf8.decode(data));
  } catch {
    throw new ArchiveError('INVALID_METADATA');
  }
}

async function unpack(iterator, stage, signal, limits) {
  let chunk = Buffer.alloc(0);
  async function fill(size) {
    const result = Buffer.alloc(size);
    for (let offset = 0; offset < size;) {
      if (!chunk.length) {
        const next = await iterator.next();
        requireValid(!next.done);
        chunk = next.value;
      }
      const take = Math.min(size - offset, chunk.length);
      chunk.copy(result, offset, 0, take);
      chunk = chunk.subarray(take);
      offset += take;
    }
    return result;
  }
  const metaSize = (await fill(4)).readUInt32BE();
  requireValid(metaSize > 0 && metaSize <= MAX_META);
  const manifest = decodeJSON(await fill(metaSize));
  validateManifest(manifest);
  if (limits) {
    const documents = new Map(manifest.documents.map(doc => [doc.sha256, doc.format]));
    let originals = 0, artifacts = 0;
    for (const item of manifest.entries) {
      if (item.kind === 'original') {
        originals += item.bytes;
        requireValid(!limits.perFormat || item.bytes <= limits.perFormat[documents.get(item.sha256)], 'SIZE_LIMIT');
      } else {
        artifacts += item.bytes;
        requireValid(limits.artifactEntry === undefined || item.bytes <= limits.artifactEntry, 'SIZE_LIMIT');
      }
    }
    requireValid(manifest.documents.length <= limits.documents && originals + artifacts <= limits.bytes
      && (limits.originals === undefined || originals <= limits.originals)
      && (limits.artifacts === undefined || artifacts <= limits.artifacts), 'SIZE_LIMIT');
  }
  const paths = [];
  for (const item of manifest.entries) {
    const hash = createHash('sha256');
    const path = join(stage, 'entry-' + paths.length);
    const data = async function* () {
      for (let left = item.bytes; left > 0;) {
        signal?.throwIfAborted();
        const next = await fill(Math.min(left, CHUNK));
        left -= next.length;
        hash.update(next);
        yield next;
      }
    };
    await pipeline(Readable.from(data()), createWriteStream(path, {flags: 'wx', mode: 0o600}), {signal});
    requireValid(hash.digest('hex') === item.sha256, 'DIGEST_MISMATCH');
    paths.push(path);
  }
  requireValid(chunk.length === 0 && (await iterator.next()).done);
  return {manifest, paths};
}

async function legacyPlaintext(handle, size, password, stage, signal) {
  const LIMIT = 128 * 1024 ** 2;
  requireValid(size >= 60 && size <= LIMIT + 52, 'SIZE_LIMIT');
  requirePassword(password, true);
  const header = Buffer.alloc(36);
  const tag = Buffer.alloc(TAG);
  await readExactly(handle, header, 0);
  requireValid(header.subarray(0, 8).equals(LEGACY), 'UNSUPPORTED_VERSION');
  await readExactly(handle, tag, size - TAG);
  const key = await deriveLegacy(password, header.subarray(8, 24), 600000, 32, 'sha256');
  const target = join(stage, 'legacy');
  try {
    const decipher = createDecipheriv('aes-256-gcm', key, header.subarray(24), {authTagLength: TAG});
    decipher.setAuthTag(tag);
    await pipeline(handle.createReadStream({start: 36, end: size - TAG - 1, autoClose: false}),
      decipher, createWriteStream(target, {flags: 'wx', mode: 0o600}), {signal});
  } finally {
    key.fill(0);
  }
  return target;
}

async function* legacyPayload(path) {
  const source = await open(path, 'r');
  try {
    const length = Buffer.alloc(8);
    await readExactly(source, length, 0);
    requireValid(/^\d{8}$/u.test(length.toString('ascii')));
    const size = Number(length.toString('ascii'));
    requireValid(size > 0 && size <= MAX_META);
    const raw = Buffer.alloc(size);
    await readExactly(source, raw, 8);
    const list = decodeJSON(raw);
    requireValid(Array.isArray(list) && list.length >= 1 && list.length <= 200);
    const docHashes = new Set(list.map(m => m?.version));
    const documents = list.map(m => {
      requireValid(Number.isSafeInteger(m.size) && m.size >= 1 && m.size <= 64 * 1024 ** 2
        && ['pdf', 'pptx', 'docx', 'xlsx', 'csv'].includes(m.format)
        && Array.isArray(m.names) && m.names.length <= 3 && m.names.every(n => textWithin(n, 15)));
      const doc = {sha256: m.version, format: m.format, label: m.label, grade: m.grade, topics: m.names};
      if (typeof m.manual_topics === 'boolean') doc.manualTopics = m.manual_topics;
      if (m.revision?.mode === 'position-text-v1' && m.revision.after === m.version
        && docHashes.has(m.revision.before) && m.revision.before !== m.version) {
        doc.revision = {mode: m.revision.mode, before: m.revision.before, after: m.revision.after};
      }
      const type = m.document_type;
      const states = {manual: 'manual', offline: 'recommended', ai: 'recommended',
        subscription: 'recommended', unclassified: 'unclassified'};
      if (type && Object.hasOwn(states, type.source)
        && (type.id === null || textWithin(type.id, 80))) {
        const id = ['operations', 'technology', 'training'].includes(type.id)
          ? 'work_technology_education' : type.id;
        doc.type = {id, state: states[type.source], source: type.source};
      }
      return doc;
    });
    const entries = list.map(m => ({kind: 'original', sha256: m.version, bytes: m.size}));
    const manifest = {version: 1, documents, entries};
    validateManifest(manifest);
    requireValid(8 + size + entries.reduce((total, e) => total + e.bytes, 0) <= 128 * 1024 ** 2);
    const buffer = Buffer.from(JSON.stringify(manifest));
    yield readSize(buffer.length);
    yield buffer;
    yield* source.createReadStream({start: 8 + size, autoClose: false, highWaterMark: CHUNK});
  } finally {
    await source.close();
  }
}

export async function openVerified(options) {
  const {input, mode, stagingRoot, consume, password, signal} = options;
  requireValid(['A', 'B', 'C', 'D', 'E'].includes(mode), 'UNSUPPORTED_MODE');
  requireValid(typeof consume === 'function', 'RESTORE_CONSUMER_REQUIRED');
  const stage = await makeStage(stagingRoot);
  let handle, iterator;
  try {
    handle = await open(input, 'r');
    const info = await handle.stat();
    requireValid(info.isFile());
    iterator = mode === 'A'
      ? legacyPayload(await legacyPlaintext(handle, info.size, password, stage, signal))
      : verifiedPlaintext(handle, info.size, mode, stage, options);
    const restored = await unpack(iterator, stage, signal, options.limits);
    const finalStat = await handle.stat();
    requireValid(finalStat.size === info.size && finalStat.mtimeMs === info.mtimeMs, 'SOURCE_CHANGED');
    signal?.throwIfAborted();
    return await consume({...restored, mode, signal});
  } finally {
    try {
      await iterator?.return();
      await handle?.close();
    } finally {
      await rm(stage, {recursive: true, force: true});
    }
  }
}
