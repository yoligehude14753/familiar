import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { adopt, installCommand, join, readiness, setupErrorText, waitReady, type ClaimSocket } from '../src/lib/ownMachine'
import { customEntry, loadSession, saveCustomEntry, SessionSaveError } from '../src/lib/bridge'

const PUB = 'AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8'
const HOST = 'mmg42klgyqzwneis'
const RELAY = 'https://relay.example'
const CODE = 'J-1234abcd'
const response = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status })
const g = globalThis as any
g.__PAM_RELAY_JOIN_TOKEN__ = 'test-join-key' // 构建时注入的登记口令（仓库里没有默认值）

async function begin() {
  g.fetch = async (url: string, opts: RequestInit) => {
    assert.equal(url, RELAY + '/join')
    assert.equal(opts.method, 'POST')
    assert.equal((opts.headers as Record<string, string>)['X-Platform-Token'], 'test-join-key')
    return response({ code: CODE, expires_in: 1800 })
  }
  return join(RELAY)
}

test('安装命令使用真实脚本与 --join；claim 仅存内存，经环境传入，不占用 stdin', async () => {
  assert.deepEqual(await begin(), { code: CODE, expires_in: 1800 })
  const cmd = installCommand(CODE)
  assert.match(cmd, /^PAM_CLAIM='[0-9a-f]{64}' bash -c "\$\(curl -fsSL https:\/\/familiar.yoliyoli.uk\/install\)" -- --join J-1234abcd$/)
  assert.ok(!cmd.includes('| bash'))
  assert.ok(!cmd.includes('--fresh'))
  assert.ok(!localStorage.getItem('pam.session')?.includes(cmd.slice(11, 75)))
  assert.throws(() => installCommand('J-1234abcd; id'))
  await begin()
  assert.notEqual(installCommand(CODE), cmd)
})

test('join 拒绝限流、畸形加入码和过期时间', async () => {
  g.fetch = async () => response({}, 429)
  await assert.rejects(join(RELAY), /rate_limited/)
  for (const body of [{ code: 'J-xxx;id', expires_in: 30 }, { code: CODE, expires_in: 0 }]) {
    g.fetch = async () => response(body)
    await assert.rejects(join(RELAY), /join_bad_reply/)
  }
})

test('等待使用 core_pub，在线后 claim 登录再写入口；失败不写，成功清掉 claim', async () => {
  await begin()
  await saveCustomEntry(null)
  localStorage.removeItem('pam.session')
  const cmd = installCommand(CODE)
  g.fetch = async (url: string) => url.includes('/wait?') ? response({ status: 'ready', host_id: HOST, core_pub: PUB }) : response({ ok: true })
  assert.deepEqual(await waitReady(CODE, Date.now() + 1000, RELAY), { status: 'ready', host_id: HOST, pubkey: PUB })
  const bad = (): ClaimSocket => {
    const s: ClaimSocket = { onopen: null, onmessage: null, onclose: null, send() { s.onclose?.({ code: 4401 }) }, close() {} }
    setTimeout(() => s.onopen?.(), 0)
    return s
  }
  await assert.rejects(adopt(HOST, PUB, RELAY, { socket: bad }), /claim_unauthorized/)
  assert.equal(customEntry(), null)
  assert.equal(localStorage.getItem('pam.session'), null)
  const socket = (url: string, pin: Uint8Array): ClaimSocket => {
    assert.equal(url, `wss://relay.example/h/${HOST}/v1/noise`)
    assert.equal(Buffer.from(pin).toString('base64url'), PUB)
    const s: ClaimSocket = { onopen: null, onmessage: null, onclose: null, close() {}, send(text) {
      const hello = JSON.parse(text)
      assert.equal(hello.claim, /^PAM_CLAIM='([^']+)'/.exec(cmd)![1])
      assert.equal(hello.access_token, undefined)
      s.onmessage?.({ data: JSON.stringify({ type: 'hello_ok', core_id: 'own-test', host_id: HOST, auth: { access_token: 'pat_test', refresh_token: 'prt_test', expires_in: 3600, roster: [], host_id: HOST, core_pub: PUB } }) })
    } }
    setTimeout(() => s.onopen?.(), 0)
    return s
  }
  const e = await adopt(HOST, PUB, RELAY, { socket })
  assert.equal(e.url, `${RELAY}/h/${HOST}`)
  assert.equal(customEntry()?.core_pub, PUB)
  assert.equal(JSON.parse(localStorage.getItem('pam.session')!).base, e.url)
  assert.deepEqual(JSON.parse(localStorage.getItem('pam.session')!).custom_entry, e)
  assert.throws(() => installCommand(CODE))
})

test('claim 换机等待原生整笔写入，拒写保留 A、不重兑，确认后才发布 B', async () => {
  const previous = g.__PAM_NATIVE__, prior = g.webkit
  const old = { host_id: 'A', base: 'https://a.example' }
  const oldEntry = { host_id: 'A', url: old.base, saved_at: 1 }
  const messages: any[] = []
  let sent = 0
  const socket = (): ClaimSocket => {
    const s: ClaimSocket = { onopen: null, onmessage: null, onclose: null, close() {}, send() {
      sent++
      s.onmessage?.({ data: JSON.stringify({ type: 'hello_ok', host_id: HOST, core_id: 'B',
        auth: { host_id: HOST, core_pub: PUB, access_token: 'pat', refresh_token: 'prt', expires_in: 60, roster: [] } }) })
    } }
    queueMicrotask(() => s.onopen?.())
    return s
  }
  g.__PAM_NATIVE__ = { platform: 'macos', session_pending: false }
  g.webkit = { messageHandlers: { pam: { postMessage: () => ({ ok: true }) } } }
  g.pamNative.setSession(old)
  localStorage.setItem('pam.lastcore', 'A')
  try {
    await saveCustomEntry(oldEntry)
    for (const accepted of [false, true]) {
      await begin()
      g.fetch = async () => response({ status: 'ready', host_id: HOST, core_pub: PUB })
      await waitReady(CODE, Date.now() + 1000, RELAY)
      let ack!: (result: { ok: boolean }) => void
      const writing = new Promise<void>((started) => {
        g.webkit.messageHandlers.pam.postMessage = (m: any) => {
          if (m.type === 'ready') return
          messages.push(m)
          return new Promise((resolve) => { ack = resolve; started() })
        }
      })
      const adopting = adopt(HOST, PUB, RELAY, { socket })
      await writing
      assert.equal(await loadSession(), old)
      assert.deepEqual(customEntry(), oldEntry)
      assert.equal(localStorage.getItem('pam.lastcore'), 'A')
      const message = messages.at(-1)
      assert.equal(message.type, 'session.save')
      assert.deepEqual(message.session.custom_entry, { url: `${RELAY}/h/${HOST}`, host_id: HOST, core_pub: PUB, saved_at: message.session.saved_at })
      ack({ ok: accepted })
      if (accepted) {
        const entry = await adopting
        assert.deepEqual(entry, message.session.custom_entry)
        assert.deepEqual(customEntry(), entry)
        assert.equal((await loadSession())?.host_id, HOST)
        assert.equal(localStorage.getItem('pam.lastcore'), 'B')
      } else {
        await assert.rejects(adopting, (e) => e instanceof SessionSaveError && setupErrorText(e) === e.message)
        assert.equal(await loadSession(), old)
        assert.deepEqual(customEntry(), oldEntry)
        assert.equal(localStorage.getItem('pam.lastcore'), 'A')
      }
      assert.equal(sent, accepted ? 2 : 1)
      assert.equal(messages.length, sent)
    }
  } finally { g.webkit = prior; g.__PAM_NATIVE__ = previous; g.pamNative.setSession(null) }
})

test('安装错误、404、410、期限和取消都结束等待；无效公钥不落入口', async () => {
  for (const [body, status, expected] of [[{ status: 'error', reason: '磁盘不足' }, 200, { status: 'error', reason: '磁盘不足' }], [{}, 404, { status: 'not_found' }], [{}, 410, { status: 'expired' }]] as const) {
    await begin()
    g.fetch = async () => response(body, status)
    assert.deepEqual(await waitReady(CODE, Date.now() + 1000, RELAY), expected)
  }
  await begin()
  g.fetch = async (_u: string, o: RequestInit) => new Promise((_res, reject) => o.signal!.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError'))))
  assert.deepEqual(await waitReady(CODE, Date.now() + 20, RELAY), { status: 'expired' })
  const ac = new AbortController()
  const waiting = waitReady(CODE, Date.now() + 1000, RELAY, ac.signal)
  ac.abort()
  await assert.rejects(waiting, { name: 'AbortError' })
  g.fetch = async () => response({ status: 'ready', host_id: HOST, core_pub: 'AAEC' })
  await assert.rejects(waitReady(CODE, Date.now() + 1000, RELAY), /claim_bad_input/)
})

test('注册早于启动时重试 Noise 断连；取消后不认领或存储', async () => {
  await begin()
  await saveCustomEntry(null)
  localStorage.removeItem('pam.session')
  g.fetch = async () => response({ status: 'ready', host_id: HOST, core_pub: PUB })
  await waitReady(CODE, Date.now() + 1000, RELAY)
  const ac = new AbortController()
  let attempts = 0
  const socket = (): ClaimSocket => {
    attempts++
    const s: ClaimSocket = { onopen: null, onmessage: null, onclose: null, send() {}, close() {} }
    setTimeout(() => { if (attempts === 1) s.onclose?.({ code: 1006 }); else ac.abort() }, 0)
    return s
  }
  await assert.rejects(adopt(HOST, PUB, RELAY, { socket, signal: ac.signal }), /claim_closed/)
  assert.equal(attempts, 2)
  assert.equal(customEntry(), null)
  assert.equal(localStorage.getItem('pam.session'), null)
})

test('就绪清单不把在线或中继状态当模型测试，未知和失败不报正常', async () => {
  const probe = { health: async () => 200, connected: () => true, browser: async () => ({ status: 'ok' }) }
  assert.deepEqual(await readiness(probe), { online: 'ok', connected: 'ok', models: 'unknown', computer: 'ok' })
  assert.equal((await readiness({ ...probe, browser: async () => ({ status: 'failed' }) })).computer, 'bad')
  assert.equal((await readiness({ ...probe, browser: async () => { throw new Error('404') } })).computer, 'unknown')
  assert.deepEqual(await readiness({ ...probe, health: async () => null, connected: () => false }), { online: 'unknown', connected: 'bad', models: 'unknown', computer: 'unknown' })
})
