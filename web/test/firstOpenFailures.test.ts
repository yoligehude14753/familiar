// 干什么：首次分流页「用我自己的服务器」的失败路径（T-330）：安装脚本报错、一次性登录凭据被拒、安装中途断网 / 加入码过期 / 用户离开时，
//   分流页拿到的结局（lib/ownMachine finishSetup，FirstOpen OwnMachineSetup 照它切页面）和留下的状态。
// 怎么跑（web/ 下）：npx rolldown test/firstOpenFailures.test.ts --file /tmp/firstOpenFailures.test.mjs --platform node && node --test --test-force-exit /tmp/firstOpenFailures.test.mjs
// 需要：web/node_modules；不连 Core、不连中继，用假 fetch / 假 Noise 连接。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { finishSetup, join, resumeJoin, type ClaimSocket, type Join } from '../src/lib/ownMachine'
import { customEntry, saveCustomEntry } from '../src/lib/bridge'

const PUB = 'AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8'
const HOST = 'mmg42klgyqzwneis'
const RELAY = 'https://relay.example'
const CODE = 'J-1234abcd'
const g = globalThis as any
const response = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status })

async function begin(): Promise<Join> {
  await saveCustomEntry(null)
  localStorage.removeItem('pam.session')
  g.fetch = async () => response({ code: CODE, expires_in: 1800 })
  return join(RELAY)
}
const relayWait = (body: unknown, status = 200) => { g.fetch = async (u: string) => (u.includes('/wait?') ? response(body, status) : response({}, 404)) }
const nothingStored = () => { assert.equal(customEntry(), null); assert.equal(localStorage.getItem('pam.session'), null) }

test('安装脚本报错：分流页写「安装失败：」加脚本给的原因，不存入口', async () => {
  const j = await begin()
  relayWait({ status: 'error', reason: '这台机器没有 curl，先装上 curl 再运行' })
  const r = await finishSetup(j, Date.now() + 1000, { relay: RELAY })
  assert.deepEqual(r, { k: 'error', msg: '安装失败：这台机器没有 curl，先装上 curl 再运行' })
  nothingStored()
  relayWait({ status: 'error', reason: '' })
  assert.deepEqual(await finishSetup(j, Date.now() + 1000, { relay: RELAY }), { k: 'error', msg: '安装失败：安装失败，请重试' }, '脚本没给原因时也不空着')
})

test('安装脚本给的是英文原始报错：端上不按原文猜原因，主行写通用一句 + 下一步，原文放 detail（「查看详情」）', async () => {
  const j = await begin()
  const raw = "error: Failed to initialize cache at `/Users/a/.pam-solo/runtime/uv-cache`: Operation not permitted (os error 1)"
  relayWait({ status: 'error', reason: raw })
  const r = await finishSetup(j, Date.now() + 1000, { relay: RELAY }) as { k: string; msg: string; detail?: string }
  assert.equal(r.k, 'error')
  assert.equal(r.msg, '没装成。再点一次；还不行，点开「查看详情」，把内容发给我们。')
  assert.doesNotMatch(r.msg, /Operation not permitted/)
  assert.equal(r.detail, raw)
  nothingStored()
})

test('机器上线但一次性登录凭据被拒：照实说凭据不对，不存会话和入口', async () => {
  const j = await begin()
  relayWait({ status: 'ready', host_id: HOST, core_pub: PUB })
  const socket = (): ClaimSocket => {
    const s: ClaimSocket = { onopen: null, onmessage: null, onclose: null, close() {}, send() {
      s.onmessage?.({ data: JSON.stringify({ type: 'error', error: { code: 'unauthorized' } }) })
      s.onclose?.({ code: 4401 })
    } }
    setTimeout(() => s.onopen?.(), 0)
    return s
  }
  const r = await finishSetup(j, Date.now() + 1000, { relay: RELAY, socket })
  assert.equal(r?.k, 'error')
  assert.match((r as { msg: string }).msg, /一次性登录凭据不对或已用过/)
  nothingStored()
})

test('连上的机器公钥对不上：不登录，说对不上', async () => {
  const j = await begin()
  relayWait({ status: 'ready', host_id: 'aaaaaaaaaaaaaaaa', core_pub: PUB })
  const r = await finishSetup(j, Date.now() + 1000, { relay: RELAY })
  assert.match((r as { msg: string }).msg, /对不上/)
  nothingStored()
})

test('安装中途断网：中继返回 5xx / 连不上时按网络原因说，加入码留着刷新后还能接着等', async () => {
  const j = await begin()
  relayWait({}, 502)
  assert.deepEqual(await finishSetup(j, Date.now() + 1000, { relay: RELAY }), { k: 'error', msg: '请检查网络连接后重试。' })
  g.fetch = async () => { throw new TypeError('Failed to fetch') }
  assert.deepEqual(await finishSetup(j, Date.now() + 1000, { relay: RELAY }), { k: 'error', msg: '请检查网络连接后重试。' })
  assert.equal(resumeJoin()?.j.code, CODE, '断网不丢加入码和凭据')
  nothingStored()
})

test('加入码过期 / 中继不认识 / 等到期限：分流页回「已过期」，加入码清掉', async () => {
  for (const [body, status] of [[{}, 410], [{}, 404]] as const) {
    const j = await begin()
    relayWait(body, status)
    assert.deepEqual(await finishSetup(j, Date.now() + 1000, { relay: RELAY }), { k: 'expired' })
    assert.equal(resumeJoin(), null)
  }
  const j = await begin()
  g.fetch = async (_u: string, o: RequestInit) => new Promise((_res, reject) => o.signal!.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError'))))
  assert.deepEqual(await finishSetup(j, Date.now() + 20, { relay: RELAY }), { k: 'expired' })
  nothingStored()
})

test('用户离开分流页（中止）：不报错，不存', async () => {
  const j = await begin()
  g.fetch = async (_u: string, o: RequestInit) => new Promise((_res, reject) => o.signal!.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError'))))
  const ac = new AbortController()
  const p = finishSetup(j, Date.now() + 5000, { relay: RELAY, signal: ac.signal })
  ac.abort()
  assert.equal(await p, null)
  nothingStored()
})

test('hello_ok 返回同一轮用户离开，分流页取消且原会话、入口、主机记录都不变', async () => {
  const j = await begin()
  const old = JSON.stringify({ host_id: 'A', base: 'https://a.example', custom_entry: { host_id: 'A', url: 'https://a.example' } })
  localStorage.setItem('pam.session', old)
  localStorage.setItem('pam.lastcore', 'A')
  relayWait({ status: 'ready', host_id: HOST, core_pub: PUB })
  const ac = new AbortController()
  const socket = (): ClaimSocket => {
    const s: ClaimSocket = { onopen: null, onmessage: null, onclose: null, close() {}, send() {
      s.onmessage?.({ data: JSON.stringify({ type: 'hello_ok', core_id: 'own', host_id: HOST,
        auth: { host_id: HOST, core_pub: PUB, access_token: 'pat', refresh_token: 'prt', expires_in: 60, roster: [] } }) })
      ac.abort()
    } }
    setTimeout(() => s.onopen?.(), 0)
    return s
  }
  assert.equal(await finishSetup(j, Date.now() + 1000, { relay: RELAY, socket, signal: ac.signal }), null)
  assert.equal(localStorage.getItem('pam.session'), old)
  assert.equal(customEntry()?.host_id, 'A')
  assert.equal(localStorage.getItem('pam.lastcore'), 'A')
})

test('都顺利：done，入口和会话都存下', async () => {
  const j = await begin()
  relayWait({ status: 'ready', host_id: HOST, core_pub: PUB })
  const socket = (): ClaimSocket => {
    const s: ClaimSocket = { onopen: null, onmessage: null, onclose: null, close() {}, send() {
      s.onmessage?.({ data: JSON.stringify({ type: 'hello_ok', core_id: 'own', host_id: HOST,
        auth: { host_id: HOST, core_pub: PUB, access_token: 'pat', refresh_token: 'prt', expires_in: 60, roster: [] } }) })
    } }
    setTimeout(() => s.onopen?.(), 0)
    return s
  }
  assert.deepEqual(await finishSetup(j, Date.now() + 1000, { relay: RELAY, socket }), { k: 'done' })
  assert.equal(customEntry()?.host_id, HOST)
})
