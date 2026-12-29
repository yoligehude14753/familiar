// 干什么：新机器 claim 首次登录——host_id 校验（正例 / 反例，向量来自 Python base64.b32encode）、名册排序（中继在前、出厂入口在后）、
//   hello 带 claim、hello_ok.auth 的令牌落进会话（base = 中继、core_pub 当 pin）、成功后 claim 清空、失败不存会话。Noise 用假 socket。
// 怎么跑（web/ 下）：npx rolldown test/ownMachine.test.ts --file /tmp/ownMachine.test.mjs --platform node && node --test /tmp/ownMachine.test.mjs
// 需要：web/node_modules；不连中继和 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { base32 } from '../src/lib/bytes'
import { adopt, ClaimError, claimLogin, deviceIdOwnedByShell, forgetDeviceId, hostIdOf, join, orderRoster, setupErrorText, verifyHostId, waitReady, type ClaimSocket, type OnlineInfo } from '../src/lib/ownMachine'
import { EDGE_CORE_URL, PUBLIC_CORE_URL } from '../src/lib/client'

// python3: pub = bytes(range(32)); base64.b32encode(sha256(pub).digest()[:10]).lower()
const PUB = 'AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8'
const HOST = 'mmg42klgyqzwneis'
const RELAY = 'https://relay.example/'
const ENTRY = `https://relay.example/h/${HOST}`

test('base32：RFC 4648 向量（小写、不补 =）', () => {
  const enc = (s: string) => base32(new TextEncoder().encode(s))
  assert.equal(enc('foobar'), 'mzxw6ytboi')
  assert.equal(enc('f'), 'my')
})

test('host_id 校验：对得上通过', async () => {
  assert.equal(await hostIdOf(PUB), HOST)
  await verifyHostId(HOST, PUB)
})

test('host_id 校验：对不上 / 大写 / 公钥长度不对都抛错', async () => {
  await assert.rejects(verifyHostId('aaaaaaaaaaaaaaaa', PUB), (e: any) => e instanceof ClaimError && e.code === 'host_mismatch')
  await assert.rejects(verifyHostId(HOST.toUpperCase(), PUB), (e: any) => e.code === 'host_mismatch')
  await assert.rejects(verifyHostId(HOST, 'AAEC'), (e: any) => e.code === 'bad_input')
})

test('名册：中继入口第一，其余按 priority，出厂入口挪到最后，去重并重编 priority', () => {
  const r = orderRoster(ENTRY, 'c9', [
    { core_id: 'f', url: PUBLIC_CORE_URL + '/', priority: 0, kind: 'public' },
    { core_id: 'c9', url: 'http://192.168.1.5:18810', priority: 2, kind: 'lan' },
    { core_id: 'f', url: EDGE_CORE_URL, priority: 1 },
    { core_id: 'c9', url: ENTRY + '/', priority: 3, kind: 'relay' },
  ])
  assert.deepEqual(r.map((x) => x.url), [ENTRY, 'http://192.168.1.5:18810', PUBLIC_CORE_URL, EDGE_CORE_URL])
  assert.deepEqual(r.map((x) => x.priority), [0, 1, 2, 3])
  assert.equal(r[0].kind, 'relay'); assert.equal(r[0].core_id, 'c9')
})

/** 假 Noise：记下 url / pin / 发出的帧；reply 决定收到 hello 后回什么 */
function fakeSocket(reply: (hello: any, s: ClaimSocket) => void) {
  const log: { url?: string; pin?: Uint8Array; sent: any[]; closed: boolean } = { sent: [], closed: false }
  const factory = (url: string, pin: Uint8Array): ClaimSocket => {
    log.url = url; log.pin = pin
    const s: ClaimSocket = {
      onopen: null, onmessage: null, onclose: null,
      send(t) { const f = JSON.parse(t); log.sent.push(f); setTimeout(() => reply(f, s), 1) },
      close() { if (log.closed) return; log.closed = true; setTimeout(() => s.onclose?.({ code: 1000 }), 0) },
    }
    setTimeout(() => s.onopen?.(), 1)
    return s
  }
  return { log, factory }
}
const online = (): OnlineInfo => ({ host_id: HOST, core_pub: PUB, relay_url: RELAY, claim: 'claim-secret-0123456789' })
const stored = () => JSON.parse(localStorage.getItem('pam.session') || 'null')
const ok = { type: 'hello_ok', core_id: 'c9', host_id: HOST,
  auth: { host_id: HOST, core_pub: PUB, access_token: 'pat', refresh_token: 'prt', expires_in: 60, roster: [] } }

test('claim 登录成功：hello 带 claim 不带令牌，令牌存进会话，base 是中继，core_pub 当 pin，claim 清空', async () => {
  localStorage.removeItem('pam.session')
  const { log, factory } = fakeSocket((h, s) => s.onmessage?.({ data: JSON.stringify({
    type: 'hello_ok', core_id: 'c9', host_id: HOST, seq: 0,
    auth: { access_token: 'pat_new', refresh_token: 'prt_new', expires_in: 43200, owner_id: 'o1', core_pub: PUB, host_id: HOST,
      roster: [{ core_id: 'f', url: PUBLIC_CORE_URL, priority: 0 }, { core_id: 'c9', url: ENTRY, priority: 1, kind: 'relay' }] },
  }) }))
  const o = online()
  await claimLogin(o, { socket: factory })

  assert.equal(log.url, `wss://relay.example/h/${HOST}/v1/noise`)
  assert.equal(Buffer.from(log.pin!).toString('base64url'), PUB)
  assert.equal(log.sent.length, 1)
  assert.equal(log.sent[0].type, 'hello'); assert.equal(log.sent[0].claim, 'claim-secret-0123456789')
  assert.equal(log.sent[0].access_token, undefined); assert.equal(log.sent[0].last_seq, 0)
  assert.ok(log.closed, '拿到令牌后关掉这条连接')

  const s = stored()
  assert.equal(s.access_token, 'pat_new'); assert.equal(s.refresh_token, 'prt_new')
  assert.equal(s.base, ENTRY); assert.equal(s.core_pub, PUB); assert.equal(s.host_id, HOST)
  assert.deepEqual(s.custom_entry, { url: ENTRY, host_id: HOST, core_pub: PUB, saved_at: s.saved_at })
  assert.deepEqual(s.roster.map((r: any) => r.url), [ENTRY, PUBLIC_CORE_URL])
  assert.equal(localStorage.getItem('pam.lastcore'), 'c9')
  assert.equal(o.claim, '')
})

test('claim 拒绝回包里缺失或矛盾的主机身份、空令牌，保留原会话和入口', async () => {
  const old = JSON.stringify({ host_id: 'A', base: 'https://a.example', custom_entry: { host_id: 'A', url: 'https://a.example' } })
  localStorage.setItem('pam.session', old)
  localStorage.setItem('pam.lastcore', 'A')
  for (const [reply, code] of [
    [{ ...ok, host_id: 'A' }, 'host_mismatch'],
    [{ ...ok, host_id: undefined }, 'host_mismatch'],
    [{ ...ok, core_pub: 'other' }, 'host_mismatch'],
    [{ ...ok, auth: { ...ok.auth, host_id: 'A' } }, 'host_mismatch'],
    [{ ...ok, auth: { ...ok.auth, host_id: undefined } }, 'host_mismatch'],
    [{ ...ok, auth: { ...ok.auth, core_pub: 'other' } }, 'host_mismatch'],
    [{ ...ok, auth: { ...ok.auth, core_pub: undefined } }, 'host_mismatch'],
    [{ ...ok, auth: { ...ok.auth, access_token: '' } }, 'bad_reply'],
    [{ ...ok, auth: { ...ok.auth, refresh_token: '' } }, 'bad_reply'],
  ] as const) {
    const { factory } = fakeSocket((_h, s) => s.onmessage?.({ data: JSON.stringify(reply) }))
    await assert.rejects(claimLogin(online(), { socket: factory }), (e: any) => e instanceof ClaimError && e.code === code)
    assert.equal(localStorage.getItem('pam.session'), old)
    assert.equal(localStorage.getItem('pam.lastcore'), 'A')
  }
})

test('host_id 对不上：不开连接、不存会话、claim 留着', async () => {
  localStorage.removeItem('pam.session')
  const { log, factory } = fakeSocket(() => {})
  const o = { ...online(), host_id: 'aaaaaaaaaaaaaaaa' }
  await assert.rejects(claimLogin(o, { socket: factory }), (e: any) => e.code === 'host_mismatch')
  assert.equal(log.url, undefined); assert.equal(stored(), null); assert.ok(o.claim)
})

test('claim 被拒（error unauthorized + 4401）：抛 unauthorized，不存会话', async () => {
  localStorage.removeItem('pam.session')
  const { factory } = fakeSocket((_h, s) => { s.onmessage?.({ data: JSON.stringify({ type: 'error', error: { code: 'unauthorized' } }) }); s.onclose?.({ code: 4401 }) })
  const o = online()
  await assert.rejects(claimLogin(o, { socket: factory }), (e: any) => e.code === 'unauthorized')
  assert.equal(stored(), null); assert.ok(o.claim)
  const bad = fakeSocket((_h, s) => { s.onmessage?.({ data: JSON.stringify({ type: 'error', error: { code: 'bad_request' } }) }); s.onclose?.({ code: 4401 }) })
  await assert.rejects(claimLogin(online(), { socket: bad.factory }), (e: any) => e.code === 'bad_input')
})

test('握手公钥不对（4010）/ hello_ok 没令牌 / 超时', async () => {
  localStorage.removeItem('pam.session')
  const pin = (url: string, p: Uint8Array): ClaimSocket => { const s: ClaimSocket = { onopen: null, onmessage: null, onclose: null, send() {}, close() {} }; void url; void p; setTimeout(() => s.onclose?.({ code: 4010 }), 1); return s }
  await assert.rejects(claimLogin(online(), { socket: pin }), (e: any) => e.code === 'pin_mismatch')
  const noAuth = fakeSocket((_h, s) => s.onmessage?.({ data: JSON.stringify({ type: 'hello_ok', core_id: 'c9' }) }))
  await assert.rejects(claimLogin(online(), { socket: noAuth.factory }), (e: any) => e.code === 'bad_reply')
  const silent = fakeSocket(() => {})
  await assert.rejects(claimLogin(online(), { socket: silent.factory, timeoutMs: 30 }), (e: any) => e.code === 'timeout')
  assert.equal(stored(), null)
})

// ---- P0-2：终态认证错误保真，不折叠成 closed，不白重试 ----

/** 只回一个终态错误帧的连接（和 Core 一样：先 error 帧，再按 4401 关） */
const errorFrame = (code: string) => fakeSocket((_h, s) => {
  s.onmessage?.({ data: JSON.stringify({ type: 'error', error: { code } }) })
  s.onclose?.({ code: 4401 })
})
/** 只给闭码、没有错误帧的连接（错误帧丢了时端上也得认出终态） */
const closeOnly = (code: number) => (_url: string, _pin: Uint8Array): ClaimSocket => {
  const s: ClaimSocket = { onopen: null, onmessage: null, onclose: null, send() {}, close() {} }
  setTimeout(() => s.onclose?.({ code }), 0)
  return s
}

test('claim 被拒（node_taken / device_removed / client_too_old / wrong_core）：码保真传出，不折叠成 closed', async () => {
  localStorage.removeItem('pam.session')
  for (const code of ['node_taken', 'device_removed', 'client_too_old', 'wrong_core'] as const) {
    const o = online()
    await assert.rejects(claimLogin(o, { socket: errorFrame(code).factory }), (e: any) => e instanceof ClaimError && e.code === code, code)
    assert.equal(stored(), null, `${code} 不存会话`)
    assert.equal(o.claim, 'claim-secret-0123456789', `${code} 不消费 claim（P0-3：换标识后还能重放）`)
  }
})

test('只有闭码时也认终态：4426 → client_too_old、4412 → wrong_core、4401 → unauthorized、4400 → bad_input、1006 → closed', async () => {
  localStorage.removeItem('pam.session')
  for (const [n, code] of [[4426, 'client_too_old'], [4412, 'wrong_core'], [4401, 'unauthorized'], [4400, 'bad_input'], [1006, 'closed']] as const) {
    await assert.rejects(claimLogin(online(), { socket: closeOnly(n) }), (e: any) => e instanceof ClaimError && e.code === code && e.closeCode === n, String(n))
  }
})

/** 走一遍 join → waitReady，让 adopt 的 pending 里有这台机器（adopt 只认 /wait 拿到的那份） */
async function readyPending(): Promise<void> {
  const g = globalThis as any
  g.fetch = async (u: string) => new Response(JSON.stringify(String(u).includes('/wait?')
    ? { status: 'ready', host_id: HOST, core_pub: PUB }
    : { code: 'J-1234abcd', expires_in: 1800 }), { status: 200 })
  const j = await join(RELAY)
  const w = await waitReady(j.code, Date.now() + 5000, RELAY)
  assert.equal(w.status, 'ready')
}

test('adopt 遇 node_taken：终态，只连 1 次不重试（不是 60 秒里每 2 秒一次），码保真', async () => {
  localStorage.removeItem('pam.session')
  await readyPending()
  let conns = 0
  const socket = (_url: string, _pin: Uint8Array): ClaimSocket => {
    conns += 1
    const s: ClaimSocket = { onopen: null, onmessage: null, onclose: null, close() {}, send() {
      setTimeout(() => { s.onmessage?.({ data: JSON.stringify({ type: 'error', error: { code: 'node_taken' } }) }); s.onclose?.({ code: 4401 }) }, 0)
    } }
    setTimeout(() => s.onopen?.(), 0)
    return s
  }
  await assert.rejects(adopt(HOST, PUB, RELAY, { socket }), (e: any) => e instanceof ClaimError && e.code === 'node_taken')
  assert.equal(conns, 1, 'node_taken 是终态：不该像 closed / timeout 那样每 2 秒重连一次')
  assert.equal(stored(), null)
})

test('adopt 遇 closed：仍在重试白名单里（Core 可能还没起好），等 2 秒再连一次就成功', async () => {
  localStorage.removeItem('pam.session')
  await readyPending()
  let conns = 0
  const socket = (_url: string, _pin: Uint8Array): ClaimSocket => {
    conns += 1
    const attempt = conns
    const s: ClaimSocket = { onopen: null, onmessage: null, onclose: null, close() {}, send() {
      setTimeout(() => {
        if (attempt === 1) { s.onclose?.({ code: 1006 }); return }
        s.onmessage?.({ data: JSON.stringify(ok) })
      }, 0)
    } }
    setTimeout(() => s.onopen?.(), 0)
    return s
  }
  const entry = await adopt(HOST, PUB, RELAY, { socket })
  assert.equal(conns, 2, 'closed 不在终态里：等 2 秒后重连一次')
  assert.equal(entry.host_id, HOST)
  assert.ok(stored()?.access_token === 'pat')
})

test('setupErrorText：每种终态一句能照着做的话，不再让人「检查那台机器能不能访问外网」', () => {
  const nodeTaken = setupErrorText(new ClaimError('node_taken'))
  assert.equal(nodeTaken, '这台电脑的旧登录还占着这台 Familiar，点「换一个设备标识重试」')
  assert.doesNotMatch(nodeTaken, /检查那台机器能不能访问外网/)
  const want = { device_removed: /移除/, client_too_old: /升级/, wrong_core: /另一台/, unauthorized: /一次性登录凭据/ } as const
  for (const [code, re] of Object.entries(want)) {
    const text = setupErrorText(new ClaimError(code as any))
    assert.match(text, re, code)
    assert.doesNotMatch(text, /检查那台机器能不能访问外网/, code)
  }
  // 真·瞬态还照旧给「再点重试」（ownMachineResume.test.ts 锁着这句）
  assert.equal(setupErrorText(new ClaimError('timeout')), 'Agent Computer 已上线，但登录超时。请检查网络后重试。')
})

test('forgetDeviceId：清掉本机 node_id 并现生成一个（P0-3 换标识重试的前半截）', () => {
  localStorage.setItem('pam.node_id', 'web-deadbeef')
  assert.equal(deviceIdOwnedByShell(), false, '浏览器里标识归 localStorage，web 层能换')
  const after = forgetDeviceId()
  assert.match(after, /^web-[0-9a-f]{8}$/)
  assert.notEqual(after, 'web-deadbeef')
  assert.equal(localStorage.getItem('pam.node_id'), after, '新标识写回本机存储，下次登录就用它')
})
