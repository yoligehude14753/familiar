// 解除远程连接登记（/unclaim）、撤销分享、设备密钥算 host_id。假服务只听 127.0.0.1，不碰真实网络。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { existsSync } from 'node:fs'
import { runUninstall } from '../lib/uninstall.mjs'
import { hostIdFromDataDir, base32, upsertFamiliarEnv } from '../lib/relay.mjs'
import { fakeServer, makeDataDir, sandbox, localFetch } from './helpers.mjs'


async function withRelay(status, fn) {
  const srv = await fakeServer(() => ({ status, body: { ok: status === 200 } }))
  try { return await fn(srv) } finally { await srv.close() }
}

test('host_id 由设备公钥算出，和 Python（core/src/pam/identity/keys.py）一致', () => {
  const sb = sandbox('linux')
  const key = makeDataDir(sb, sb.path('.pam-own'))
  const py = `import base64,hashlib,sys\nfrom cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey\nk=X25519PrivateKey.from_private_bytes(bytes.fromhex(sys.argv[1]))\nfrom cryptography.hazmat.primitives import serialization as s\npub=k.public_key().public_bytes(s.Encoding.Raw,s.PublicFormat.Raw)\nprint(base64.b32encode(hashlib.sha256(pub).digest()[:10]).decode().lower())`
  let want
  try { want = execFileSync('python3', ['-c', py, key.toString('hex')], { encoding: 'utf8' }).trim() } catch { want = null }
  const got = hostIdFromDataDir(sb.path('.pam-own'))
  assert.match(got, /^[a-z2-7]{16}$/)
  if (want) assert.equal(got, want)
  assert.equal(base32(Buffer.from('0123456789')), 'gaytemzugu3doobz')
})

test('/unclaim 200：带 host_id 和本机令牌，登记解除', async () => {
  await withRelay(200, async (srv) => {
    const sb = sandbox('linux')
    makeDataDir(sb, sb.path('.pam-own'))
    upsertFamiliarEnv(sb.path('.pam-own'), { PAM_RELAY_URL: srv.url })
    const want = hostIdFromDataDir(sb.path('.pam-own'))
    const ctx = sb.ctx({ fetch: localFetch, env: {} })
    const { results, exitCode } = await runUninstall(ctx, {})
    assert.equal(exitCode, 0)
    const post = srv.seen.find((r) => r.url === '/unclaim')
    assert.equal(post.method, 'POST')
    const body = JSON.parse(post.body)
    assert.equal(body.host_id, want)
    assert.equal(body.token, 'a'.repeat(64))
    assert.equal(results.find((r) => r.id === 'relay-unclaim').status, 'removed')
  })
})

test('/unclaim 404：线上还没升级，跳过并提示，不算失败', async () => {
  await withRelay(404, async (srv) => {
    const sb = sandbox('linux')
    makeDataDir(sb, sb.path('.pam-own'))
    upsertFamiliarEnv(sb.path('.pam-own'), { PAM_RELAY_URL: srv.url })
    const ctx = sb.ctx({ fetch: localFetch, env: {} })
    const { results, exitCode } = await runUninstall(ctx, {})
    const r = results.find((x) => x.id === 'relay-unclaim')
    assert.equal(r.status, 'note')
    assert.match(r.what, /还没升级/)
    assert.equal(exitCode, 0)
    assert.equal(existsSync(sb.path('.pam-own')), false, '404 不挡后面的删除')
  })
})

test('/unclaim 403 → 无法删除（需要手动），退出码非零；连不上 → 只提示', async () => {
  await withRelay(403, async (srv) => {
    const sb = sandbox('linux')
    makeDataDir(sb, sb.path('.pam-own'))
    upsertFamiliarEnv(sb.path('.pam-own'), { PAM_RELAY_URL: srv.url })
    const { results, exitCode } = await runUninstall(sb.ctx({ fetch: localFetch, env: {} }), {})
    assert.equal(results.find((x) => x.id === 'relay-unclaim').status, 'failed')
    assert.equal(exitCode, 1)
  })
  const sb = sandbox('linux')
  makeDataDir(sb, sb.path('.pam-own'))
  upsertFamiliarEnv(sb.path('.pam-own'), { PAM_RELAY_URL: 'http://127.0.0.1:9' })
  const { results, exitCode } = await runUninstall(sb.ctx({}), {})
  assert.equal(results.find((x) => x.id === 'relay-unclaim').status, 'note')
  assert.equal(exitCode, 0)
})

test('没有设备密钥（或没登记过令牌）：跳过解除登记，不发任何请求', async () => {
  await withRelay(200, async (srv) => {
    const sb = sandbox('linux')
    makeDataDir(sb, sb.path('.pam-own'), { key: false })
    const sb2 = sandbox('linux')
    makeDataDir(sb2, sb2.path('.pam-own'), { token: false })
    for (const box of [sb, sb2]) {
      upsertFamiliarEnv(box.path('.pam-own'), { PAM_RELAY_URL: srv.url })
      const { results } = await runUninstall(box.ctx({ fetch: localFetch, env: {} }), {})
      assert.equal(results.find((x) => x.id === 'relay-unclaim').status, 'absent')
    }
    assert.equal(srv.seen.length, 0)
  })
})

test('--keep-data：不解除登记、不撤销分享', async () => {
  await withRelay(200, async (srv) => {
    const sb = sandbox('linux')
    makeDataDir(sb, sb.path('.pam-own'))
    upsertFamiliarEnv(sb.path('.pam-own'), { PAM_RELAY_URL: srv.url })
    await runUninstall(sb.ctx({ fetch: localFetch, env: {} }), { keepData: true })
    assert.equal(srv.seen.length, 0)
  })
})

test('撤销分享：经本机回环请正在运行的服务，带本机口令；先于删除数据', async () => {
  const core = await fakeServer((req) => ({ status: 200, raw: JSON.stringify({ out: 'revoked 2' }) + '\n' + JSON.stringify({ exit: 0 }) + '\n', headers: { 'content-type': 'application/x-ndjson' } }))
  try {
    const sb = sandbox('linux')
    makeDataDir(sb, sb.path('.pam-own'), { coreJson: { pid: 1, role: 'serve', port: core.port, token: 'loopback-secret' } })
    const { results, plan } = await runUninstall(sb.ctx({ fetch: localFetch }), {})
    const post = core.seen[0]
    assert.equal(post.url, '/v1/local/cli')
    assert.equal(post.headers['x-pam-local'], 'loopback-secret')
    assert.deepEqual(JSON.parse(post.body), { argv: ['shares', 'revoke-all'] })
    assert.match(results.find((r) => r.id === 'share-revoke').what, /已撤销 2 份/)
    assert.ok(plan.indexOf('share-revoke') < plan.indexOf('data-dirs'))
    assert.equal(existsSync(sb.path('.pam-own')), false)
  } finally { await core.close() }
})

test('撤销分享：服务没在运行 / 旧版本不支持 / 失败 → 只提示，不阻塞、不算失败', async () => {
  const sb = sandbox('linux')
  makeDataDir(sb, sb.path('.pam-own'))  // 没有 core.json
  let r = await runUninstall(sb.ctx(), {})
  assert.equal(r.results.find((x) => x.id === 'share-revoke').status, 'note')
  assert.equal(r.exitCode, 0)
  for (const [frames, re] of [[{ exit: 2, error: '命令行参数不对' }, /还不支持/], [{ exit: 1, error: '分享通道没连上' }, /没能撤销/]]) {
    const core = await fakeServer(() => ({ status: 200, raw: JSON.stringify(frames) + '\n' }))
    try {
      const box = sandbox('linux')
      makeDataDir(box, box.path('.pam-own'), { coreJson: { port: core.port, token: 't' } })
      const out = await runUninstall(box.ctx({ fetch: localFetch }), {})
      const s = out.results.find((x) => x.id === 'share-revoke')
      assert.equal(s.status, 'note'); assert.match(s.what, re); assert.equal(out.exitCode, 0)
      assert.equal(existsSync(box.path('.pam-own')), false)
    } finally { await core.close() }
  }
})
