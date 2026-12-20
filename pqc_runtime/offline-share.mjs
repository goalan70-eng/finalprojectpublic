import { execFile } from 'node:child_process';
import { createHash, generateKeyPairSync, randomBytes, X509Certificate } from 'node:crypto';
import { constants, createReadStream } from 'node:fs';
import { copyFile, lstat, mkdir, mkdtemp, open, realpath, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { basename, dirname, extname, join, resolve } from 'node:path';
import { createInterface } from 'node:readline';
import { Writable } from 'node:stream';
import { parseArgs } from 'node:util';
import { ArchiveError, fingerprintRecipientCertificate, openRecipientArchive, sealRecipientArchive }
  from './recipient-archive.mjs';

const SUPPORTED = new Set(['pdf', 'docx', 'pptx', 'xlsx', 'csv', 'png', 'jpg', 'tiff']);
const FILE_MAX = 2 * 1024 ** 3;
const PROFILES = {
  fingerprint: ['recipient'],
  keygen: ['output'],
  seal: ['recipient', 'pin', 'output'],
  open: ['input', 'keys', 'output'],
};
const HELP = `Akasha 오프라인 양자내성 파일 공유 (ML-KEM-768)

  node offline-share.mjs keygen --output <새 키 폴더>
  node offline-share.mjs fingerprint --recipient <recipient.pem>
  node offline-share.mjs seal --recipient <recipient.pem> --pin <SHA-256 지문> --output <보관.akash> -- <파일...>
  node offline-share.mjs open --input <보관.akash> --keys <내 키 폴더> --output <새 복원 폴더>

암호 관련 명령에는 OpenSSL 경로를 --openssl 또는 AKASHA_OPENSSL로 지정할 수 있습니다.
키 생성과 복원은 명령줄 인수 대신 터미널에서 개인키 암호를 입력받습니다.`;

const controller = new AbortController();
const {signal} = controller;

class ShareError extends Error {}

function demand(condition, message) {
  if (!condition) throw new ShareError(message);
}

function invoke(program, args, input = Buffer.alloc(0), issue = 'OpenSSL 처리에 실패했습니다.') {
  return new Promise((done, fail) => {
    const child = execFile(program, args, {
      windowsHide: true, encoding: 'buffer', timeout: 25_000, maxBuffer: 256 * 1024, signal,
    }, (error, out) => {
      if (error) fail(new ShareError(issue));
      else done(out);
    });
    child.stdin.on('error', () => {});
    child.stdin.end(input);
  });
}

async function opensslPath(explicit) {
  const program = explicit || process.env.AKASHA_OPENSSL || 'openssl';
  const version = await invoke(program, ['version'], undefined,
    'OpenSSL 실행 파일을 찾을 수 없습니다. --openssl로 경로를 지정하세요.');
  const parts = /^OpenSSL (\d+)\.(\d+)\./u.exec(version.toString('ascii'));
  demand(parts && (+parts[1] > 3 || (+parts[1] === 3 && +parts[2] >= 6)),
    'ML-KEM CMS를 지원하는 OpenSSL 3.6 이상을 지정하세요.');
  return program;
}

async function privateAccess(path) {
  if (process.platform !== 'win32') return; // mkdir/mkdtemp use owner-only permissions.
  const identity = await invoke('whoami.exe', ['/user', '/fo', 'csv', '/nh'], undefined,
    '현재 Windows 사용자의 보안 식별자를 확인할 수 없습니다.');
  const [sid] = identity.toString('latin1').match(/S-1-(?:\d+-)+\d+/u) ?? [];
  demand(sid, '현재 Windows 사용자의 보안 식별자를 확인할 수 없습니다.');
  await invoke('icacls.exe', [path, '/inheritance:r', '/grant:r', `*${sid}:(OI)(CI)F`, '*S-1-5-18:(OI)(CI)F'],
    undefined, '폴더 권한을 제한할 수 없습니다. Windows ACL을 지원하는 위치를 사용하세요.');
}

async function removeCreated(path, initial) {
  const info = await lstat(path);
  demand(info.isDirectory() && !info.isSymbolicLink() && info.ino === initial.ino && info.dev === initial.dev
    && await realpath(path) === path, '폴더가 다른 경로로 바뀌어 자동 정리를 중단했습니다.');
  await rm(path, {recursive: true});
}

async function privateScratch(task) {
  const parent = await realpath(tmpdir());
  const path = await mkdtemp(join(parent, '.akasha-offline-'));
  const initial = await lstat(path);
  try {
    await privateAccess(path);
    return await task(path);
  } finally {
    await removeCreated(path, initial);
  }
}

async function newPrivateOutput(target, task) {
  const normalized = resolve(target);
  const path = join(await realpath(dirname(normalized)), basename(normalized));
  try {
    await mkdir(path, {mode: 0o700});
  } catch (error) {
    if (error.code === 'EEXIST') throw new ShareError('출력 폴더가 이미 있습니다. 새 폴더 이름을 사용하세요.');
    throw error;
  }
  const initial = await lstat(path);
  try {
    await privateAccess(path);
    const result = await task(path);
    return {path, result};
  } catch (error) {
    await removeCreated(path, initial);
    throw error;
  }
}

async function boundedFile(path, limit) {
  const file = await open(path, 'r');
  try {
    const {size} = await file.stat();
    demand(size > 0 && size <= limit, '파일 크기 또는 형식이 올바르지 않습니다.');
    const bytes = Buffer.alloc(size);
    await file.readv([bytes], 0).then(({bytesRead}) => demand(bytesRead === size, '파일이 변경됐습니다.'));
    return bytes;
  } finally {
    await file.close();
  }
}

async function secrets(prompts) {
  const mute = new Writable({write(_chunk, _encoding, done) { done(); }});
  const input = createInterface({input: process.stdin, output: mute, terminal: Boolean(process.stdin.isTTY),
    historySize: 0, crlfDelay: Infinity});
  input.once('SIGINT', () => {
    controller.abort();
    input.close();
  });
  const rows = input[Symbol.asyncIterator]();
  const answers = [];
  try {
    for (const prompt of prompts) {
      if (process.stdin.isTTY) process.stderr.write(prompt + ': ');
      const next = await rows.next();
      if (process.stdin.isTTY) process.stderr.write('\n');
      signal.throwIfAborted();
      demand(!next.done && Buffer.byteLength(next.value) <= 768 && !/[\r\n\0]/u.test(next.value),
        '개인키 암호 입력을 확인하세요.');
      answers.push(next.value);
    }
    return answers;
  } finally {
    input.close();
  }
}

async function keygen(args, program) {
  const [first, second] = await secrets(['새 개인키 암호 (16자 이상)', '개인키 암호 다시 입력']);
  demand(first.length >= 16 && first === second, '16자 이상의 동일한 암호를 두 번 입력하세요.');
  return privateScratch(async scratch => {
    const setup = randomBytes(32).toString('hex');
    const kem = generateKeyPairSync('ml-kem-768');
    const issuer = generateKeyPairSync('ed25519');
    const intermediate = join(scratch, 'encrypted-intermediate.pem');
    const issuerKey = join(scratch, 'encrypted-issuer.pem');
    const issuerCertificate = join(scratch, 'local-issuer.pem');
    const certificateConfig = join(scratch, 'certificate.cnf');
    await writeFile(certificateConfig, [
      '[ req ]',
      'distinguished_name = issuer_name',
      '[ issuer_name ]',
      '[ issuer_ca ]',
      'basicConstraints = critical, CA:TRUE',
      'keyUsage = critical, keyCertSign',
      '[ recipient ]',
      'basicConstraints = critical, CA:FALSE',
      'keyUsage = critical, keyEncipherment',
      '',
    ].join('\n'), {flag: 'wx', mode: 0o600});
    const publicKey = join(scratch, 'public.pem');
    const encryptedPem = key => key.export({type: 'pkcs8', format: 'pem', cipher: 'aes-256-cbc', passphrase: setup});
    await writeFile(intermediate, encryptedPem(kem.privateKey), {flag: 'wx', mode: 0o600});
    await writeFile(issuerKey, encryptedPem(issuer.privateKey), {flag: 'wx', mode: 0o600});
    await writeFile(publicKey, kem.publicKey.export({type: 'spki', format: 'pem'}), {flag: 'wx'});
    const serial = Buffer.concat([Buffer.from([1]), randomBytes(15)]).toString('hex');
    const issuePin = Buffer.from(setup + '\n');
    const passPair = Buffer.from(setup + '\n' + first + '\n');
    try {
      await invoke(program, ['req', '-new', '-x509', '-config', certificateConfig, '-extensions', 'issuer_ca',
        '-days', '730', '-subj', '/CN=Akasha Offline Local Issuer',
        '-key', issuerKey, '-passin', 'stdin', '-out', issuerCertificate], issuePin);
      const certificate = await invoke(program, ['x509', '-new', '-extfile', certificateConfig, '-extensions', 'recipient',
        '-days', '730', '-subj', '/CN=Akasha Offline Recipient',
        '-force_pubkey', publicKey, '-CA', issuerCertificate, '-CAkey', issuerKey,
        '-passin', 'stdin', '-set_serial', '0x' + serial], issuePin);
      const privateKey = await invoke(program, ['pkcs8', '-topk8', '-v2', 'aes-256-cbc', '-v2prf', 'hmacWithSHA256',
        '-iter', '600000', '-in', intermediate, '-passin', 'stdin', '-passout', 'stdin'], passPair);
      demand(privateKey.toString('ascii', 0, 37).startsWith('-----BEGIN ENCRYPTED PRIVATE KEY-----'),
        '개인키를 암호화된 PKCS#8 형식으로 저장하지 못했습니다.');
      const fingerprint = createHash('sha256').update(new X509Certificate(certificate).raw).digest('hex');
      const output = await newPrivateOutput(args.output, async path => {
        signal.throwIfAborted();
        await writeFile(join(path, 'recipient-private.pem'), privateKey, {flag: 'wx', mode: 0o600, signal});
        await writeFile(join(path, 'recipient.pem'), certificate, {flag: 'wx', mode: 0o600, signal});
        await writeFile(join(path, 'fingerprint.txt'), fingerprint + '\n', {flag: 'wx', mode: 0o600, signal});
      });
      console.log('키 폴더 ' + output.path);
      console.log('수신자 인증서 SHA-256 지문 ' + fingerprint);
    } finally {
      issuePin.fill(0);
      passPair.fill(0);
    }
  });
}

function normalizePin(value) {
  const pin = value.toLowerCase();
  demand(/^[a-f0-9]{64}$/u.test(pin), '수신자가 별도 연락 경로로 알려 준 SHA-256 지문 64자를 입력하세요.');
  return pin;
}

async function share(args, positionals, program) {
  demand(positionals.length > 0 && positionals.length <= 5000, '공유할 파일을 하나 이상 지정하세요.');
  const cert = resolve(args.recipient);
  const pin = normalizePin(args.pin);
  demand(await fingerprintRecipientCertificate(cert) === pin, '입력한 지문과 수신자 인증서가 일치하지 않습니다.');
  const docs = [], entries = [], known = new Set();
  let total = 0;
  for (const input of positionals) {
    const path = resolve(input);
    const info = await lstat(path);
    const label = basename(path);
    const format = extname(label).slice(1).toLowerCase();
    demand(SUPPORTED.has(format) && info.isFile() && info.size > 0
      && label.length <= 200 && !/\p{Cc}/u.test(label), '지원하는 형식의 일반 파일을 선택하세요.');
    total += info.size;
    demand(total <= FILE_MAX, '한 보관에 담는 원본은 합계 2 GiB까지 지원합니다.');
    const hash = createHash('sha256');
    for await (const chunk of createReadStream(path, {signal})) hash.update(chunk);
    const sha256 = hash.digest('hex');
    demand(!known.has(sha256), '입력 파일 중에 바이트가 같은 원본이 있습니다.');
    known.add(sha256);
    docs.push({sha256, format, label, grade: '1', topics: []});
    entries.push({kind: 'original', bytes: info.size, path, sha256});
  }
  const target = resolve(args.output);
  demand(extname(target).toLowerCase() === '.akash', '출력 파일의 확장자를 .akash로 지정하세요.');
  await sealRecipientArchive({target, bundle: {documents: docs, entries},
    recipient: {openssl: program, certificate: cert, pin}, signal});
  console.log(`암호화 완료 · ${docs.length}개 파일 · ${target}`);
}

function recoveryName(ordinal, title, format) {
  const extension = '.' + format;
  const stem = title.toLowerCase().endsWith(extension) ? title.slice(0, -extension.length) : title;
  const clean = stem.replace(/[<>:"/\\|?*\p{Cc}\p{Cf}]/gu, '_').trim().slice(0, 90).replace(/[. ]+$/u, '');
  return String(ordinal).padStart(4, '0') + '-' + (clean || 'document') + extension;
}

async function restore(args, program) {
  const [password] = await secrets(['개인키 암호']);
  const credential = Buffer.from(password);
  const keys = resolve(args.keys);
  const certificate = join(keys, 'recipient.pem');
  try {
    const pinFile = await boundedFile(join(keys, 'fingerprint.txt'), 256);
    const pin = normalizePin(pinFile.toString('ascii').trim());
    const privateKey = join(keys, 'recipient-private.pem');
    const keyInfo = await lstat(privateKey);
    demand(keyInfo.isFile() && keyInfo.size > 0 && keyInfo.size <= 16384, '개인키 파일을 확인하세요.');
    const result = await privateScratch(scratch => openRecipientArchive({
      input: resolve(args.input),
      stagingRoot: scratch,
      recipient: {openssl: program, certificate, pin, privateKey, privateKeyPassphrase: credential,
        allowExpiredForRestore: true},
      signal,
    }, ({manifest, paths}) => newPrivateOutput(args.output, async output => {
        const originals = new Map(manifest.entries.flatMap((entry, i) =>
          entry.kind === 'original' ? [[entry.sha256, paths[i]]] : []));
        const documents = [];
        for (const doc of manifest.documents) {
          signal.throwIfAborted();
          const file = recoveryName(documents.length + 1, doc.label, doc.format);
          await copyFile(originals.get(doc.sha256), join(output, file), constants.COPYFILE_EXCL);
          documents.push({file, originalName: doc.label, sha256: doc.sha256});
        }
        await writeFile(join(output, 'manifest.json'), JSON.stringify({documents}, null, 2) + '\n',
          {mode: 0o600, flag: 'wx', signal});
        return documents.length;
      })));
    console.log(`복원 완료 · ${result.result}개 파일 · ${result.path}`);
  } finally {
    credential.fill(0);
  }
}

async function main() {
  const [action, ...argv] = process.argv.slice(2);
  if (!action || action === '--help' || argv.includes('--help')) return console.log(HELP);
  demand(Object.hasOwn(PROFILES, action), '명령을 확인하세요. --help로 사용법을 볼 수 있습니다.');
  const options = Object.fromEntries([...PROFILES[action], 'openssl'].map(name => [name, {type: 'string'}]));
  const {values, positionals} = parseArgs({args: argv, options, allowPositionals: action === 'seal'});
  demand(PROFILES[action].every(name => values[name]), '필수 옵션이 누락됐습니다. --help로 사용법을 볼 수 있습니다.');
  if (action === 'fingerprint') return console.log(await fingerprintRecipientCertificate(resolve(values.recipient)));
  const program = await opensslPath(values.openssl);
  if (action === 'keygen') return keygen(values, program);
  if (action === 'seal') return share(values, positionals, program);
  return restore(values, program);
}

process.once('SIGINT', () => controller.abort());
try {
  await main();
} catch (error) {
  const known = {
    CMS_OPERATION_FAILED: '개인키 암호와 수신자 키 조합을 확인하세요. 보관 파일이 손상됐을 수도 있습니다.',
    RECIPIENT_CERTIFICATE_INVALID: 'ML-KEM-768 수신자 인증서를 확인하세요.',
    RECIPIENT_NOT_TRUSTED: '수신자 인증서 지문과 형식을 확인하세요. 새 공유에는 유효한 인증서가 필요합니다.',
    MODE_MISMATCH: 'ML-KEM 수신자 공유 모드로 만든 .akash 파일을 선택하세요.',
    EEXIST: '출력 파일이 이미 있습니다. 새 파일 이름을 사용하세요.',
    ENOENT: '입력 파일과 출력 상위 폴더가 있는지 확인하세요.',
  };
  const message = error instanceof ShareError ? error.message
    : known[error.code] || (signal.aborted ? '작업을 취소했습니다.'
      : error instanceof ArchiveError ? `보관 파일 검증 실패 (${error.code})`
      : '파일 처리 실패 (' + (error.code ?? error.name) + '). --help로 사용법을 확인하세요.');
  console.error(message);
  process.exitCode = 1;
}
