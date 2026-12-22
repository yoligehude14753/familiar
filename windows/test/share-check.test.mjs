import assert from 'node:assert/strict'
import { createHash, createPublicKey, verify } from 'node:crypto'
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { CLOCK_SKEW_S, OFFICIAL_SHARE_RELAY, checkShare, clockSkewSeconds, failKind, loadSeed } from '../dist/share-check.js'

const CODE = 'FAMILIAR-1TC2-CZP1-2XGX-FCD5'
const reply = (status, body) => async () => ({ status, text: async () => (typeof body === 'string' ? body : JSON.stringify(body)) })
const err = (status, code) => reply(status, { error: { code, message: code, type: 'familiar_share' } })
const dir = () => mkdtempSync(join(tmpdir(), 'familiar-share-check-'))

test('official relay address is the config-table default (the one core and the installer use)', () => {
  const table = JSON.parse(readFileSync(new URL('../../core/src/pam/data/config_table.json', import.meta.url), 'utf8'))
  const v = table.groups.flatMap((g) => g.vars).find((x) => x.name === 'PAM_SHARE_RELAY_URL')
  assert.equal(v.default, OFFICIAL_SHARE_RELAY)
})

test('a valid code passes and carries who shared it', async () => {
  const d = dir()
  try {
    let seen
    const r = await checkShare(`请用 Familiar 打开 ${CODE.toLowerCase()}`, {
      keyFile: join(d, 'keys', 'share_ed25519.key'),
      fetch: async (url, init) => { seen = { url, init }; return reply(200, { share_id: 's1', label: '小李', owner_online: true, limits: { total_tokens: 1e9 }, usage: { total: 5 } })() },
    })
    assert.deepEqual(r, { ok: true, label: '小李', ownerOnline: true })
    assert.equal(seen.url, `${OFFICIAL_SHARE_RELAY}/share/peek`, 'peek only: it never redeems, so no member is created and no seat is taken')
    assert.equal(JSON.parse(seen.init.body.toString()).code, CODE)
  } finally { rmSync(d, { recursive: true, force: true }) }
})

test('the request is signed the way core/share_receive.py Device.headers signs it, with the key core will use later', async () => {
  const d = dir()
  try {
    const keyFile = join(d, 'keys', 'share_ed25519.key')
    let h, body
    await checkShare(CODE, { keyFile, relay: 'https://relay.test/base/', fetch: async (_u, init) => { h = init.headers; body = init.body; return reply(200, { share_id: 's' })() } })
    const seed = readFileSync(keyFile)
    assert.equal(seed.length, 32, 'the device key is stored where core reads it, so the check and the later redeem are the same device')
    const pub = Buffer.from(h['X-Familiar-Pub'], 'base64url')
    assert.equal(pub.length, 32)
    const msg = `familiar-share-v1\nPOST\n/base/share/peek\n${h['X-Familiar-Ts']}\n${h['X-Familiar-Nonce']}\n${createHash('sha256').update(body).digest('hex')}`
    const key = createPublicKey({ key: Buffer.concat([Buffer.from('302a300506032b6570032100', 'hex'), pub]), format: 'der', type: 'spki' })
    assert.equal(verify(null, Buffer.from(msg), key, Buffer.from(h['X-Familiar-Sig'], 'base64url')), true)
    assert.match(h['X-Familiar-Device'], /^[a-z2-7]{16}$/)
    assert.match(h['X-Familiar-Nonce'], /^[0-9a-f]{32}$/)
    assert.deepEqual(loadSeed(keyFile), seed, 'reused, not regenerated')
  } finally { rmSync(d, { recursive: true, force: true }) }
})

test('each reason the code cannot be used gets its own kind', async () => {
  const opts = (f) => ({ fetch: f })
  assert.deepEqual(await checkShare('hello', opts(err(200, 'x'))), { ok: false, kind: 'format' })
  const cases = [[403, 'wrong_code', 'invalid'], [410, 'revoked', 'revoked'], [410, 'expired', 'expired'], [403, 'kicked', 'kicked'],
    [429, 'redeemers_full', 'full'], [429, 'rate_limited', 'later']]  // bad_signature 不在这里：要看通道的 Date 头才知道是不是时钟，见下一个用例
  for (const [status, code, kind] of cases) assert.deepEqual(await checkShare(CODE, opts(err(status, code))), { ok: false, kind }, code)
  assert.deepEqual(await checkShare(CODE, opts(reply(200, { share_id: 's', limits: { total_tokens: 100 }, usage: { total: 100 } }))), { ok: false, kind: 'used_up' })
})

test('the friend being offline is not a bad code; an old relay without peek is not a reason to stop', async () => {
  assert.deepEqual(await checkShare(CODE, { fetch: err(503, 'owner_offline') }), { ok: true, label: '', ownerOnline: false })
  assert.equal((await checkShare(CODE, { fetch: err(404, 'not_found') })).skipped, true)
  // 放行时记下问的是哪个通道（线上 share.yoliyoli.uk 对带合法签名的 /share/peek 就回 404 not_found：那份 Worker 还没发带预检的版本）
  const lines = []
  const r = await checkShare(CODE, { fetch: err(404, 'not_found'), relay: 'https://share.example.test/', log: (l) => lines.push(l) })
  assert.deepEqual({ ok: r.ok, skipped: r.skipped, from: r.from, status: r.status }, { ok: true, skipped: true, from: 'https://share.example.test', status: 404 })
  assert.equal(lines.length, 1)
  assert.match(lines[0], /share\.example\.test\/share\/peek -> HTTP 404 not_found/)
  assert.ok(!lines[0].includes(CODE) && !lines[0].includes('CZP1'), 'the code itself is never logged')
  assert.equal((await checkShare(CODE, { fetch: reply(405, 'Method Not Allowed') })).skipped, true)
})

test('network trouble is its own kind (retried once first), never reported as a wrong code', async () => {
  let n = 0
  assert.deepEqual(await checkShare(CODE, { fetch: async () => { n++; throw new Error('ConnectTimeout') } }), { ok: false, kind: 'network' })
  assert.equal(n, 2)
  assert.deepEqual(await checkShare(CODE, { fetch: reply(502, '<html>bad gateway</html>') }), { ok: false, kind: 'network' })
  let calls = 0
  assert.deepEqual(await checkShare(CODE, { fetch: async () => (++calls === 1 ? reply(502, 'x')() : reply(200, { share_id: 's' })()) }), { ok: true, label: '', ownerOnline: true })
  assert.equal(failKind('whatever', 500), 'network')
  assert.equal(failKind('whatever', 429), 'later')
})

test('an unreadable key file is replaced by an in-memory key instead of failing the check', () => {
  const d = dir()
  try {
    const f = join(d, 'k')
    writeFileSync(f, 'short')
    assert.equal(loadSeed(f).length, 32)
    assert.equal(loadSeed(undefined).length, 32)
  } finally { rmSync(d, { recursive: true, force: true }) }
})

test('bad_signature is only blamed on the clock when the relay\'s Date header really disagrees (11-15 sunny: 2 s apart was reported as a wrong clock)', async () => {
  const sig = (date) => async () => ({ status: 401, headers: { get: (k) => (k.toLowerCase() === 'date' && date ? date.toUTCString() : null) }, text: async () => JSON.stringify({ error: { code: 'bad_signature', message: 'x', type: 'familiar_share' } }) })
  const now = Date.UTC(2026, 10, 15, 12, 0, 0)
  const o = (date, extra = {}) => ({ now: () => now, fetch: sig(date), ...extra })
  // 差 2 秒：不是时钟，新 nonce 重签再试一次（共 2 次），之后说连不上
  let n = 0, nonces = new Set()
  assert.deepEqual(await checkShare(CODE, { now: () => now, fetch: async (u, init) => { n++; nonces.add(init.headers['X-Familiar-Nonce']); return sig(new Date(now + 2000))() } }), { ok: false, kind: 'network' })
  assert.equal(n, 2); assert.equal(nonces.size, 2)
  // 没有 Date 头：证明不了，不说时钟
  assert.deepEqual(await checkShare(CODE, o(null)), { ok: false, kind: 'network' })
  // 差一小时（超过阈值）：这才是时钟，不重试
  let m = 0
  assert.deepEqual(await checkShare(CODE, { now: () => now, fetch: async () => { m++; return sig(new Date(now + 3600_000))() } }), { ok: false, kind: 'clock' })
  assert.equal(m, 1)
  assert.deepEqual(await checkShare(CODE, o(new Date(now - 3600_000))), { ok: false, kind: 'clock' })
  // 第一次被拒、重签后成功
  let k = 0
  assert.equal((await checkShare(CODE, { now: () => now, fetch: async () => (++k === 1 ? sig(new Date(now + 1000))() : reply(200, { share_id: 's' })()) })).ok, true)
  assert.equal(clockSkewSeconds('Sun, 15 Nov 2026 12:00:10 GMT', now), 10)
  assert.equal(clockSkewSeconds(null, now), null)
  assert.equal(clockSkewSeconds('不是日期', now), null)
  assert.ok(CLOCK_SKEW_S < 300, 'smaller than the relay\'s 300 s tolerance, otherwise a request the relay accepts could be called a clock problem')
})

test('share channel address: familiar.env value or the built-in default, no other layer (bad values fall to the default, empty = no channel)', async () => {
  const { resolveShareRelay } = await import('../dist/share-check.js')
  assert.equal(resolveShareRelay({}), OFFICIAL_SHARE_RELAY)
  assert.equal(resolveShareRelay({ PAM_SHARE_RELAY_URL: 'https://mine.example/' }), 'https://mine.example')
  assert.equal(resolveShareRelay({ PAM_SHARE_RELAY_URL: 'https://a.example, https://b.example' }), 'https://a.example', 'first of several')
  assert.equal(resolveShareRelay({ PAM_SHARE_RELAY_URL: 'ftp://nope' }), OFFICIAL_SHARE_RELAY, 'a bad value falls to the default')
  assert.equal(resolveShareRelay({ PAM_SHARE_RELAY_URL: 'https://u:p@x.example' }), OFFICIAL_SHARE_RELAY)
  assert.equal(resolveShareRelay({ PAM_SHARE_RELAY_URL: '' }), '', 'written empty = this machine uses no share channel')
  assert.equal(resolveShareRelay({ PAM_SHARE_RELAY: 'https://old.example', HA_SHARE_RELAY_URL: 'https://old2.example' }), OFFICIAL_SHARE_RELAY, 'old env names are no longer a source')
})
