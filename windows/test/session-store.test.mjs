import assert from 'node:assert/strict'
import { existsSync } from 'node:fs'
import { mkdtemp, readFile, rm, stat, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { clearSessionFiles, isStoredSession, readSession, writeSession } from '../dist/session-store.js'

// 假 safeStorage：可逆、且密文里看不到原文
const codec = (available = true) => ({
  available: () => available,
  encrypt: (t) => Buffer.from(Buffer.from(t, 'utf8').toString('base64').split('').reverse().join(''), 'utf8'),
  decrypt: (b) => Buffer.from(b.toString('utf8').split('').reverse().join(''), 'base64').toString('utf8'),
})
const SESSION = { base: 'https://familiar.yoliyoli.uk', access_token: 'tok-secret', refresh_token: 'ref-secret', node_id: 'win-1', saved_at: 1 }

async function withDir(fn) {
  const dir = await mkdtemp(join(tmpdir(), 'familiar-win-session-'))
  try { await fn(join(dir, 'session.json')) } finally { await rm(dir, { recursive: true, force: true }) }
}

test('the token never reaches disk in clear when encryption is available', () => withDir(async (path) => {
  writeSession(path, SESSION, codec())
  const text = await readFile(path, 'utf8')
  assert.equal(text.includes('tok-secret'), false)
  assert.equal(JSON.parse(text).enc, 'safeStorage')
  assert.deepEqual(readSession(path, codec()), SESSION)
  if (process.platform !== 'win32') assert.equal((await stat(path)).mode & 0o777, 0o600)
}))

test('a missing or damaged binding never brings back a previous host', () => withDir(async (path) => {
  writeSession(path, SESSION, codec())
  writeSession(path, { ...SESSION, access_token: 'new' }, codec())
  assert.equal(existsSync(`${path}.bak`), false)
  await writeFile(`${path}.bak`, JSON.stringify(SESSION))
  await writeFile(path, '{"v":1,"enc":"safeS')
  assert.equal(readSession(path, codec()), null)
  await rm(path)
  assert.equal(readSession(path, codec()), null)
  assert.equal(existsSync(path), false)
}))

test('atomic replacement keeps the last complete session if encrypting the next session fails', () => withDir(async (path) => {
  writeSession(path, SESSION, codec())
  assert.throws(() => writeSession(path, { ...SESSION, base: 'https://other.invalid' }, { ...codec(), encrypt() { throw Error('locked') } }))
  assert.deepEqual(readSession(path, codec()), SESSION)
}))

test('binding completeness is independent of reachability and rejects only a missing managed local Core', () => {
  const local = { url: 'http://127.0.0.1:18820', installed: false }
  for (const patch of [{ base: '' }, { base: 'app://familiar' }, { access_token: ' ' }, { refresh_token: '' }, { node_id: null }, { roster: {} }, { roster: [null] }]) {
    assert.equal(isStoredSession({ ...SESSION, ...patch }, local), false)
  }
  assert.equal(isStoredSession({ ...SESSION, base: local.url + '/' }, local), false)
  assert.equal(isStoredSession({ ...SESSION, base: local.url }, { ...local, installed: true }), true)
  const managed = { ...SESSION, base: local.url, host_id: 'ovfhx4r6tihnqhrg' }
  for (const hostId of ['aaaaaaaaaaaaaaaa', '']) {
    assert.equal(isStoredSession(managed, { ...local, installed: true, hostId }), false)
  }
  assert.equal(isStoredSession(managed, { ...local, installed: true, hostId: managed.host_id }), true)
  assert.equal(isStoredSession({ ...SESSION, base: 'http://127.0.0.1:12345' }, local), true)
  assert.equal(isStoredSession({ ...SESSION, base: 'https://offline.invalid' }, local), true)
  const relay = { ...SESSION, base: 'https://relay.example/h/ovfhx4r6tihnqhrg', host_id: 'ovfhx4r6tihnqhrg', core_pub: 'pub' }
  assert.equal(isStoredSession(relay, local), true)
  for (const patch of [{ core_pub: '' }, { host_id: '' }, { host_id: 'other' }]) assert.equal(isStoredSession({ ...relay, ...patch }), false)
})

test('a plaintext session from the old shell is read once and rewritten encrypted, without a plaintext .bak', () => withDir(async (path) => {
  await writeFile(path, JSON.stringify(SESSION, null, 2), { mode: 0o644 })
  assert.deepEqual(readSession(path, codec()), SESSION)
  assert.equal((await readFile(path, 'utf8')).includes('tok-secret'), false)
  assert.equal(existsSync(`${path}.bak`), false)
  assert.deepEqual(readSession(path, codec()), SESSION)
}))

test('without OS encryption the session is still written atomically and privately', () => withDir(async (path) => {
  writeSession(path, SESSION, codec(false))
  assert.equal(JSON.parse(await readFile(path, 'utf8')).enc, 'none')
  assert.deepEqual(readSession(path, codec(false)), SESSION)
}))

test('an encrypted file is not readable once the key is gone, and garbage is not a session', () => withDir(async (path) => {
  writeSession(path, SESSION, codec())
  assert.equal(readSession(path, codec(false)), null)
  await writeFile(path, JSON.stringify({ token: 'no base' }))
  await rm(`${path}.bak`, { force: true })
  assert.equal(readSession(path, codec()), null)
}))

test('clearing removes the session and its backup', () => withDir(async (path) => {
  writeSession(path, SESSION, codec())
  await writeFile(`${path}.bak`, JSON.stringify(SESSION))
  assert.equal(existsSync(`${path}.bak`), true)
  clearSessionFiles(path)
  assert.equal(existsSync(path), false)
  assert.equal(existsSync(`${path}.bak`), false)
  assert.equal(readSession(path, codec()), null)
}))

test('缺令牌的残缺会话不会拦截新 join，兼容新旧令牌字段', () => withDir(async (path) => {
  for (const bad of [{ base: SESSION.base }, { base: SESSION.base, token: ' ', access_token: 7 }, { base: '  ', token: 'x' }]) {
    await writeFile(path, JSON.stringify(bad))
    assert.equal(readSession(path, codec()), null)
  }
  for (const key of ['access_token', 'refresh_token', 'token', 'access', 'refresh']) {
    const valid = { base: SESSION.base, [key]: 'ok' }
    writeSession(path, valid, codec())
    assert.deepEqual(readSession(path, codec()), valid)
  }
}))
