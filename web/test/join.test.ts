// 干什么：扫码加入链接解析（src/lib/join.ts），和 Core auth.pairing_link()、Android JoinLinkTest 同一格式。
//   外加：终态码、两阶段选路，以及种 device_secret cookie 的落点（中继上不 POST，经中继加入时用第一条非中继入口补种）。
// 怎么跑（web/ 下）：npx rolldown test/join.test.ts --file /tmp/join.test.mjs --platform node && node --test /tmp/join.test.mjs
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { findJoinLink, parseJoinLink, joinUsed, joinWithLink, isTerminalJoin, isRelayUrl, joinTried, relayRoute, JoinCancelled, JoinError, shareEntry, takeHashJoinLink, TERMINAL_JOIN_CODES, PROBE_FAILED, type JoinSocketFactory } from '../src/lib/join'
import { SessionSaveError, customEntry, loadSession } from '../src/lib/bridge'
import { displayName, plantDeviceCookie, PLANT_COOKIE_TIMEOUT_MS } from '../src/lib/client'
import type { ClaimSocket } from '../src/lib/ownMachine'
import { HISTORIC_PREFIXES } from '../src/lib/codes.generated'
// 历史前缀（改名前的旧包发出去的那一版）：只从 codes.generated 取，测试里不写死旧字面量
// 空表说明生成物没把身份表的历史前缀注进来：那样下面这条用例只是在拿一个拼坏的空串充数，停在这里比跑绿更诚实
if (!HISTORIC_PREFIXES[0]) throw new Error('codes.generated 的 HISTORIC_PREFIXES 是空的：历史前缀由 ops/ci/gen_codes.py 从 core/src/pam/data/pre_rename_identity.json 注入')
const OLD_CODE = `${HISTORIC_PREFIXES[0]}-E8NV-PH5G-R4XP-2HH6`
const JOIN_PREFIX = 'familiar://join#'

const b64u = (s: string | Uint8Array) => Buffer.from(s).toString('base64').replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')
const pub = b64u(Uint8Array.from({ length: 32 }, (_, i) => i))
const link = (o: unknown) => JOIN_PREFIX + b64u(JSON.stringify(o))
/** H5 写法：https://<入口>#join=<b64u>（Core devices.pairing.create 回的 web_link，中继地址 <relay>/h/<host_id>#join= 也走这条） */
const webLink = (o: unknown, base = 'https://relay.example/h/mmg42klgyqzwneis') => base + '#join=' + b64u(JSON.stringify(o))
const host = 'mmg42klgyqzwneis' // 与上面的 32 字节测试公钥配套
const ok = { type: 'hello_ok', host_id: host, auth: { host_id: host, core_pub: pub, access_token: 'pat', refresh_token: 'prt', expires_in: 60 } }
const good = link({ v: 1, t: 'ppt_abc', r: [{ url: 'https://relay.example/h/mmg42klgyqzwneis', kind: 'relay' }, { url: 'http://192.168.1.2:18810/', kind: 'lan' }], k: pub, h: host })

test('解析合法链接：令牌、名册顺序、公钥', () => {
  const j = parseJoinLink(good)!
  assert.equal(j.token, 'ppt_abc')
  assert.equal(j.corePub, pub)
  assert.equal(j.hostId, host)
  assert.deepEqual(j.roster.map((r) => r.url), ['https://relay.example/h/mmg42klgyqzwneis', 'http://192.168.1.2:18810'])
})

test('从一段文字里找出链接', () => {
  assert.equal(findJoinLink(`电脑上复制的：${good} 点开就行`), good)
  assert.equal(findJoinLink('没有链接'), null)
  assert.equal(findJoinLink(null), null)
})

test('拒绝不对的链接', () => {
  assert.equal(parseJoinLink('https://familiar.example/s#FAMILIAR-1'), null)
  assert.equal(parseJoinLink(JOIN_PREFIX + '!!!'), null)
  assert.equal(parseJoinLink(link({ v: 2, t: 'x', r: [{ url: 'https://a' }], k: pub })), null)
  assert.equal(parseJoinLink(link({ v: 1, r: [{ url: 'https://a' }], k: pub })), null)
  assert.equal(parseJoinLink(link({ v: 1, t: 'x', r: [], k: pub })), null)
  assert.equal(parseJoinLink(link({ v: 1, t: 'x', r: [{ url: 'https://a' }], k: 'c2hvcnQ' })), null)
})

test('Windows 外壳把 familiar://join#… 规范成 familiar://join/#…：两种写法都认，令牌一样', () => {
  const slashed = good.replace(JOIN_PREFIX, 'familiar://join/#')
  assert.notEqual(slashed, good)
  assert.equal(findJoinLink(`请打开 ${slashed} 加入`), slashed)
  assert.deepEqual(parseJoinLink(slashed), parseJoinLink(good))
  assert.equal(parseJoinLink(slashed)?.token, 'ppt_abc')
})

test('joinUsed：没成功加入过的链接不算用过；乱码不算', () => {
  assert.equal(joinUsed(good), false)
  assert.equal(joinUsed('familiar://join#garbage'), false)
})

test('治理版链接 familiar-gov://join#… 同样认（scheme 由变体决定，粘贴文本不认死 familiar）；非 scheme 前缀的串不认', () => {
  const gov = good.replace(JOIN_PREFIX, 'familiar-gov://join#')
  assert.equal(findJoinLink(`粘贴 ${gov} 加入`), gov)
  assert.equal(parseJoinLink(gov)?.token, 'ppt_abc')
  assert.equal(parseJoinLink(gov.replace('familiar-gov://join#', 'familiar-gov://join/#'))?.token, 'ppt_abc')
  assert.equal(parseJoinLink('https://join#abc'), null)
})

// ---- P2-2：设备加入链接 ≠ 算力口令 ----

test('shareEntry：「使用朋友分享的算力」里贴设备加入链接被认出来（该拦），口令和入口地址不拦', () => {
  assert.equal(shareEntry(good), 'device-join-link')
  assert.equal(shareEntry(`电脑上复制的：${good} 点开就行`), 'device-join-link')
  assert.equal(shareEntry(good.replace(JOIN_PREFIX, 'familiar://join/#')), 'device-join-link')
  assert.equal(shareEntry('familiar-gov://join#' + b64u(JSON.stringify({ v: 1, t: 'x', r: [{ url: 'https://a' }], k: pub }))), 'device-join-link')
  for (const other of ['FAMILIAR-E8NV-PH5G-R4XP-2HH6', OLD_CODE, 'http://192.168.1.5:18810', 'https://relay.example/h/mmg42klgyqzwneis', '', null]) {
    assert.equal(shareEntry(other), 'other', String(other))
  }
})

// ---- P0-2：终态错误一旦出现立刻停手，不再试名册里的下一条地址 ----

test('终态白名单就是契约那 5 个码（全端唯一一份，多一个都不算终态）', () => {
  assert.deepEqual([...TERMINAL_JOIN_CODES], ['unauthorized', 'node_taken', 'device_removed', 'client_too_old', 'wrong_core'])
})

type Fake = ClaimSocket & { url: string }
/** 假连接：连上就发 hello，send() 里按 reply 回话；记下每条被连的地址 */
function sockets(reply: (s: Fake) => void) {
  const opened: Fake[] = []
  const factory: JoinSocketFactory = (url) => {
    const s: Fake = { url, onopen: null, onmessage: null, onclose: null, close() {}, send() { setTimeout(() => reply(s), 0) } }
    opened.push(s)
    setTimeout(() => s.onopen?.(), 0)
    return s
  }
  return { opened, factory }
}
const notices = () => ({ relay: 'wss://relay.example/h/mmg42klgyqzwneis/v1/noise', lan: 'ws://192.168.1.2:18810/v1/noise' })
/** 阶段 1（并发探 health）在这里一律探不通：直接退回按名册原序握手，老用例量的还是原来那套顺序语义 */
const OFF = { probe: async () => false, plantCookie: false }

test('joinWithLink：第 1 条地址回 node_taken 就停，不连第 2 条，终态码保真', async () => {
  localStorage.removeItem('pam.session')
  const { opened, factory } = sockets((s) => {
    s.onmessage?.({ data: JSON.stringify({ type: 'error', error: { code: 'node_taken', message: '这个设备标识已经登录着，换一个再试' } }) })
    s.onclose?.({ code: 4401 }) // Core 发完错误帧就 4401 关；不能让它把 node_taken 覆盖成笼统的一条
  })
  await assert.rejects(joinWithLink(good, factory, OFF), (e: any) => e instanceof JoinError && e.code === 'node_taken')
  assert.deepEqual(opened.map((s) => s.url), [notices().relay], '名册里第 2 条（局域网）根本不该被连')
  assert.equal(localStorage.getItem('pam.session'), null, '没加入成功，不存会话')
})

test('joinWithLink：第 1 条只回闭码 4426（client_too_old）也当终态，不试第 2 条；4412 同理', async () => {
  for (const [close, code] of [[4426, 'client_too_old'], [4412, 'wrong_core']] as const) {
    localStorage.removeItem('pam.session')
    const { opened, factory } = sockets((s) => s.onclose?.({ code: close }))
    await assert.rejects(joinWithLink(good, factory, OFF), (e: any) => e instanceof JoinError && e.code === code, String(close))
    assert.equal(opened.length, 1, `${close} 不该再试下一条地址`)
  }
})

test('joinWithLink：连不上（1006）才换下一条地址——第 2 条成功就用它', async () => {
  localStorage.removeItem('pam.session')
  let n = 0
  const { opened, factory } = sockets((s) => {
    n += 1
    if (n === 1) { s.onclose?.({ code: 1006 }); return }
    s.onmessage?.({ data: JSON.stringify(ok) })
  })
  const s = await joinWithLink(good, factory, OFF)
  assert.deepEqual(opened.map((x) => x.url), [notices().relay, notices().lan])
  assert.equal(s.base, 'http://192.168.1.2:18810')
})

// ---- 回归（本轮）：白名单外的码只算「这条入口不可用」，不再把整个名册判死 ----
// Core 在同一局域网里第一条入口忙（too_many）、回个这版端不认识的码（新码 / 代理层塞的码）时，
// 以前任何 error 码都被折成 rejected 终态，一被拒就中止遍历，用户明明连着局域网也被挡住。

test('joinWithLink：第 1 条回 too_many（白名单外）→ 继续连第 2 条并成功', async () => {
  localStorage.removeItem('pam.session')
  let n = 0
  const { opened, factory } = sockets((s) => {
    n += 1
    if (n === 1) {
      s.onmessage?.({ data: JSON.stringify({ type: 'error', error: { code: 'too_many', message: '这台机器手上的配对太多了' } }) })
      s.onclose?.({ code: 4401 }) // Core 发完错误帧就 4401 关：闭码也不能把这条抬成终态
      return
    }
    s.onmessage?.({ data: JSON.stringify(ok) })
  })
  const s = await joinWithLink(good, factory, OFF)
  assert.deepEqual(opened.map((x) => x.url), [notices().relay, notices().lan], 'too_many 只说明这条入口不可用：第 2 条（局域网）要照试')
  assert.equal(s.base, 'http://192.168.1.2:18810', '用的是第 2 条的地址')
  assert.equal(joinUsed(good), true, '第 2 条成功同样记下这条链接用过')
})

test('joinWithLink：白名单外的码一条条试完仍不成 → 报最具体的那个码，不笼统说「连不上」', async () => {
  localStorage.removeItem('pam.session')
  const seen: string[] = []
  const { opened, factory } = sockets((s) => {
    const code = opened.length === 1 ? 'unknown_future_code' : 'too_many'
    seen.push(code)
    s.onmessage?.({ data: JSON.stringify({ type: 'error', error: { code } }) })
  })
  await assert.rejects(joinWithLink(good, factory, OFF),
    (e: any) => e instanceof JoinError && e.code === 'rejected' && e.coreCode === 'unknown_future_code')
  assert.deepEqual(seen, ['unknown_future_code', 'too_many'], '两条地址都要试过')
})

test('joinWithLink：unauthorized 仍在白名单里——还是终态（令牌错 / 过期 / 用过不白试），原始码保真', async () => {
  localStorage.removeItem('pam.session')
  const { opened, factory } = sockets((s) => s.onmessage?.({ data: JSON.stringify({ type: 'error', error: { code: 'unauthorized' } }) }))
  await assert.rejects(joinWithLink(good, factory, OFF), (e: any) => e instanceof JoinError && isTerminalJoin(e) && e.coreCode === 'unauthorized' && e.code === 'rejected')
  assert.equal(opened.length, 1, 'unauthorized 是终态：不该再试下一条地址')
})

test('H5 写法 https://…#join=<b64u> 与 familiar://join#… 解析出同一份内容', () => {
  const payload = { v: 1, t: 'ppt_web', r: [{ url: 'https://relay.example/h/mmg42klgyqzwneis', kind: 'relay' }], k: pub, h: 'h7' }
  const web = webLink(payload)
  const j = parseJoinLink(web)!
  assert.equal(j.token, 'ppt_web')
  assert.equal(j.hostId, 'h7')
  assert.equal(j.corePub, pub)
  assert.deepEqual(parseJoinLink(web), parseJoinLink(link(payload)), '两种写法同一份载荷')
  assert.equal(findJoinLink(`扫到的：${web}`), web)
  // 粘贴一段带 https 前缀、但 r 里是局域网入口的链接也认
  const lan = webLink({ ...payload, r: [{ url: 'http://192.168.1.2:18810/', kind: 'lan' }] }, 'http://192.168.1.2:18810')
  assert.deepEqual(parseJoinLink(lan)!.roster.map((r) => r.url), ['http://192.168.1.2:18810'])
})

test('H5 写法：算力链接（/s#…）不会被当成加入链接，缺载荷的 #join= 也不算', () => {
  assert.equal(parseJoinLink('https://familiar.yoliyoli.uk/s#FAMILIAR-AAAA-BBBB-CCCC-DDDD'), null)
  assert.equal(findJoinLink('https://familiar.yoliyoli.uk/s#FAMILIAR-AAAA-BBBB-CCCC-DDDD'), null)
  assert.equal(parseJoinLink('https://relay.example/h/mmg42klgyqzwneis#join='), null)
  assert.equal(parseJoinLink('https://relay.example/h/mmg42klgyqzwneis#join=!!!'), null)
})

test('地址栏的 #join= 取出来就擦掉：令牌不留在地址栏、历史和后端日志里', () => {
  const g = globalThis as any
  const payload = { v: 1, t: 'ppt_hash', r: [{ url: 'https://relay.example/h/mmg42klgyqzwneis', kind: 'relay' }], k: pub, h: 'h8' }
  const token = b64u(JSON.stringify(payload))
  const seen: string[] = []
  const real = g.location
  g.location = { origin: 'https://relay.example', pathname: '/h/mmg42klgyqzwneis', search: '', hash: '#join=' + token }
  g.history = { replaceState: (_a: unknown, _b: string, url: string) => { seen.push(url) } }
  try {
    const got = takeHashJoinLink()
    assert.equal(got, 'https://relay.example/h/mmg42klgyqzwneis#join=' + token)
    assert.deepEqual(seen, ['/h/mmg42klgyqzwneis'], '替换成不带 hash 的地址')
    assert.equal(parseJoinLink(got)!.token, 'ppt_hash', '取出来的就是能直接加入的链接')
    // 没有 #join= 的地址：什么都不动
    g.location = { origin: 'https://relay.example', pathname: '/h/mmg42klgyqzwneis', search: '', hash: '#/chat' }
    assert.equal(takeHashJoinLink(), null)
    assert.equal(seen.length, 1, '没命中就不 replaceState')
  } finally { g.location = real }
})

// ---- P0-5：两阶段安全选路（阶段 1 并发探 /v1/health 不碰令牌，阶段 2 只对胜出线路发唯一一次 hello）----
// 名册里中继排在前、局域网排在后；4G 上中继先通，同 Wi-Fi 下局域网 20 ms 就赢。

test('中继入口的形态认得出来（<relay>/h/<host_id>）：plantDeviceCookie / 选路都靠它', () => {
  assert.equal(isRelayUrl('https://relay.example/h/mmg42klgyqzwneis'), true)
  assert.equal(isRelayUrl('https://relay.example/h/mmg42klgyqzwneis/'), true)
  assert.equal(isRelayUrl('wss://relay.example/h/mmg42klgyqzwneis/v1/noise'), true)
  assert.equal(isRelayUrl('http://192.168.1.2:18810'), false)
  assert.equal(isRelayUrl('https://familiar.example.com'), false)
  assert.equal(isRelayUrl('不是地址'), false, '解析不了就当中继以外，不抛错')
  assert.equal(relayRoute({ url: 'https://x.example', kind: 'relay' }), true, 'kind 说了算（老 Core 的 URL 可能不带 /h/）')
  assert.equal(relayRoute({ url: 'http://192.168.1.2:18810', kind: 'lan' }), false)
})

test('阶段 1 并发探全部入口，阶段 2 只对胜出的那条握手：只发一次 hello，另一条完全不碰', async () => {
  localStorage.removeItem('pam.session')
  const probed: string[] = []
  const { opened, factory } = sockets((s) => s.onmessage?.({ data: JSON.stringify(ok) }))
  const s = await joinWithLink(good, factory, {
    probe: async (url) => { probed.push(url); return url.includes('192.168.1.2') },
    plantCookie: false,
  })
  assert.deepEqual(probed.sort(), ['http://192.168.1.2:18810', 'https://relay.example/h/mmg42klgyqzwneis'], '名册里两条入口都探过一次')
  assert.deepEqual(opened.map((x) => x.url), [notices().lan], '只有胜出的局域网线路开了 Noise 连接')
  assert.equal(s.base, 'http://192.168.1.2:18810')
})

test('胜出线路失败（非终态网络错）才顺延次优：两条 hello 不重叠，一次性令牌不会被同时消费', async () => {
  localStorage.removeItem('pam.session')
  const hellos: string[] = []
  let live = 0
  let maxLive = 0
  const { opened, factory } = sockets((s) => {
    const n = opened.length
    if (n === 1) { s.onclose?.({ code: 1006 }); return }
    const parsed = JSON.parse(helloSent[helloSent.length - 1])
    assert.equal(parsed.pairing_token, 'ppt_abc')
    s.onmessage?.({ data: JSON.stringify(ok) })
  })
  const helloSent: string[] = []
  const watched: JoinSocketFactory = (url, pin) => {
    const s = factory(url, pin)
    const send = s.send.bind(s)
    s.send = (data: string) => { helloSent.push(data); hellos.push(url); live += 1; maxLive = Math.max(maxLive, live); send(data) }
    const close = s.close.bind(s)
    s.close = () => { live = Math.max(0, live - 1); close() }
    return s
  }
  // 中继探通、局域网探不通 → 先走中继；中继 1006 断掉后才顺延局域网
  const s = await joinWithLink(good, watched, { probe: async (url) => url.includes('relay.example'), plantCookie: false })
  assert.deepEqual(hellos, [notices().relay, notices().lan], '先中继，断线后顺延次优')
  assert.equal(maxLive, 1, '同一时刻只有一条连接发过 hello')
  assert.equal(s.base, 'http://192.168.1.2:18810')
})

// ---- P0（终审）：跨网经中继加入成功后，别对着阶段 1 探不通的局域网 IP 补种 cookie ----
// 旧写法是 roster.find((x) => !relayRoute(x))：跨网时那条局域网 IP 通常根本不通，而 client.ts 的 plantDeviceCookie
// 既没有超时、又是 credentials:'same-origin'——跨域既种不上，还要等浏览器几十秒才肯回来，把「已经加入成功」卡在这一步。

test('经中继加入、局域网入口探不通：一次 HTTP 都不打（不种 cookie，也不干等那条 IP）', async () => {
  localStorage.removeItem('pam.session')
  const g = globalThis as any
  const realFetch = g.fetch
  const calls: string[] = []
  g.fetch = async (u: string) => { calls.push(String(u)); return new Response('{}', { status: 404 }) }
  try {
    const { factory } = sockets((s) => s.onmessage?.({ data: JSON.stringify({ ...ok, auth: { ...ok.auth, device_secret: 'pds_1' } }) }))
    const s = await joinWithLink(good, factory, { probe: async (url) => url.includes('relay.example') })
    assert.equal(s.base, 'https://relay.example/h/mmg42klgyqzwneis')
    assert.deepEqual(calls, [], '中继自己没有 /v1/auth/device（必 404），局域网那条阶段 1 就没探通——两条都不该打')
  } finally { g.fetch = realFetch }
})

test('经中继加入、局域网入口探通了（探通但握手不通才顺延到中继）：只在探通的那条上补种一次', async () => {
  localStorage.removeItem('pam.session')
  const g = globalThis as any
  const realFetch = g.fetch
  const calls: string[] = []
  g.fetch = async (u: string) => { calls.push(String(u)); return new Response('{}', { status: 200 }) }
  try {
    const { opened, factory } = sockets((s) => {
      if (s.url.includes('192.168.1.2')) { s.onclose?.({ code: 1006 }); return } // 局域网探得通、握手不通
      s.onmessage?.({ data: JSON.stringify({ ...ok, auth: { ...ok.auth, device_secret: 'pds_1' } }) })
    })
    const s = await joinWithLink(good, factory, { probe: async () => true })
    assert.equal(s.base, 'https://relay.example/h/mmg42klgyqzwneis', '最后是中继这条握上的')
    assert.deepEqual(opened.map((x) => x.url), [notices().lan, notices().relay], '局域网先试、断了才顺延中继')
    assert.deepEqual(calls, ['http://192.168.1.2:18810/v1/auth/device'], '探通的非中继入口补种一次；中继上绝不 POST')
  } finally { g.fetch = realFetch }
})

test('plantDeviceCookie 本身：默认 3 s 超时，超时静默返回、不抛（加入流程不靠它拍板）', async () => {
  assert.equal(PLANT_COOKIE_TIMEOUT_MS, 3_000, '契约值就是 3 s')
  const g = globalThis as any
  const realFetch = g.fetch
  const calls: string[] = []
  g.fetch = (u: string, init: any) => new Promise((_res, rej) => {
    calls.push(String(u))
    init?.signal?.addEventListener('abort', () => rej(Object.assign(new Error('aborted'), { name: 'AbortError' })), { once: true })
  })
  try {
    const t0 = Date.now()
    await plantDeviceCookie('http://192.168.1.2:18810', 'pds_1', 40) // 压到 40 ms，量的还是同一条路径
    const ms = Date.now() - t0
    assert.equal(calls.length, 1)
    assert.ok(ms >= 30 && ms < 2_000, `到点就放弃（实测 ${ms} ms）`)
    await plantDeviceCookie('http://192.168.1.2:18810', undefined, 40)
    assert.equal(calls.length, 1, '没有凭据就一次请求都不发')
  } finally { g.fetch = realFetch }
})

test('plantDeviceCookie 带上 display_name：浏览器按 displayName()，原生壳用 __PAM_NATIVE__.display_name', async () => {
  const g = globalThis as any
  const realFetch = g.fetch
  const bodies: any[] = []
  g.fetch = async (_u: string, init: any) => { bodies.push(JSON.parse(String(init?.body ?? '{}'))); return new Response('{}', { status: 200 }) }
  const savedNative = g.__PAM_NATIVE__
  const savedWebkit = g.webkit
  try {
    await plantDeviceCookie('http://192.168.1.2:18810', 'pds_1')
    assert.equal(bodies.length, 1)
    assert.equal(bodies[0].display_name, displayName())
    assert.ok(bodies[0].display_name, '浏览器场景也带非空设备显示名，不能丢')
    g.webkit = { messageHandlers: { pam: { postMessage: async () => null } } }
    g.__PAM_NATIVE__ = { platform: 'macos', display_name: 'sunny_friend' }
    await plantDeviceCookie('http://192.168.1.2:18810', 'pds_2')
    assert.equal(bodies[1].display_name, 'sunny_friend', '原生壳的已有设备名原样带上，Core 不再当空串处理')
  } finally {
    g.fetch = realFetch
    g.webkit = savedWebkit
    g.__PAM_NATIVE__ = savedNative
  }
})

test('补种 3 s 上限：对端一直不回就静默跳过，加入照样返回（不再卡几十秒）', async () => {
  localStorage.removeItem('pam.session')
  const g = globalThis as any
  const realFetch = g.fetch
  const calls: string[] = []
  // 一直不回的 fetch：只有收到 abort 才 reject（真实浏览器在跨域 / 无响应时的样子）
  g.fetch = (u: string, init: any) => new Promise((_res, rej) => {
    calls.push(String(u))
    init?.signal?.addEventListener('abort', () => rej(Object.assign(new Error('aborted'), { name: 'AbortError' })), { once: true })
  })
  try {
    const { factory } = sockets((s) => {
      if (s.url.includes('192.168.1.2')) { s.onclose?.({ code: 1006 }); return } // 局域网探通、握手不通，补种就打在它身上
      s.onmessage?.({ data: JSON.stringify({ ...ok, auth: { ...ok.auth, device_secret: 'pds_1' } }) })
    })
    const t0 = Date.now()
    const s = await joinWithLink(good, factory, { probe: async () => true })
    const ms = Date.now() - t0
    assert.equal(s.base, 'https://relay.example/h/mmg42klgyqzwneis')
    assert.deepEqual(calls, ['http://192.168.1.2:18810/v1/auth/device'])
    assert.ok(ms < 6_000, `超时后必须放行（实测 ${ms} ms）`)
  } finally { g.fetch = realFetch }
})

test('名册里只有中继：没有可补种的入口，一次 HTTP 都不打，照样加入成功', async () => {
  localStorage.removeItem('pam.session')
  const relayOnly = link({ v: 1, t: 'ppt_relay', r: [{ url: 'https://relay.example/h/mmg42klgyqzwneis', kind: 'relay' }], k: pub, h: host })
  const g = globalThis as any
  const realFetch = g.fetch
  const calls: string[] = []
  g.fetch = async (u: string) => { calls.push(String(u)); return new Response('{}', { status: 404 }) }
  try {
    const { factory } = sockets((s) => s.onmessage?.({ data: JSON.stringify({ ...ok, auth: { ...ok.auth, device_secret: 'pds_1' } }) }))
    const s = await joinWithLink(relayOnly, factory, { probe: async (url) => url.includes('relay.example') })
    assert.equal(s.base, 'https://relay.example/h/mmg42klgyqzwneis')
    assert.deepEqual(calls, [], '绝不在中继 URL 上 POST')
  } finally { g.fetch = realFetch }
})

test('局域网入口照样种 cookie（它不是中继）', async () => {
  localStorage.removeItem('pam.session')
  const g = globalThis as any
  const realFetch = g.fetch
  const calls: string[] = []
  g.fetch = async (u: string) => { calls.push(String(u)); return new Response('{}', { status: 200 }) }
  try {
    const { factory } = sockets((s) => s.onmessage?.({ data: JSON.stringify({ ...ok, auth: { ...ok.auth, device_secret: 'pds_1' } }) }))
    await joinWithLink(good, factory, { probe: async (url) => url.includes('192.168.1.2') })
    assert.deepEqual(calls, ['http://192.168.1.2:18810/v1/auth/device'])
  } finally { g.fetch = realFetch }
})

test('全部不通：JoinError 带 tried 逐条诊断（哪条入口、卡在哪一步）', async () => {
  localStorage.removeItem('pam.session')
  const { factory } = sockets((s) => s.onclose?.({ code: 1006 }))
  await assert.rejects(joinWithLink(good, factory, { probe: async () => false, plantCookie: false }), (e: any) => {
    assert.ok(e instanceof JoinError)
    assert.equal(e.code, 'unreachable')
    assert.deepEqual(joinTried(e).map((x) => [x.url, x.kind, x.reason]), [
      ['https://relay.example/h/mmg42klgyqzwneis', 'relay', 'unreachable'],
      ['http://192.168.1.2:18810', 'lan', 'unreachable'],
    ], '按名册原序列出每条入口和它的原因')
    return true
  })
})

test('终态失败也带 tried：没轮到试的入口标成 health_unreachable / not_tried，并保留 Core 原始码', async () => {
  localStorage.removeItem('pam.session')
  const { opened, factory } = sockets((s) => {
    s.onmessage?.({ data: JSON.stringify({ type: 'error', error: { code: 'unauthorized' } }) })
    s.onclose?.({ code: 4401 })
  })
  await assert.rejects(joinWithLink(good, factory, { probe: async (url) => url.includes('192.168.1.2'), plantCookie: false }), (e: any) => {
    assert.ok(e instanceof JoinError && e.code === 'rejected' && e.coreCode === 'unauthorized')
    assert.deepEqual(joinTried(e).map((x) => [x.url, x.reason]), [
      ['https://relay.example/h/mmg42klgyqzwneis', PROBE_FAILED],
      ['http://192.168.1.2:18810', 'unauthorized'],
    ])
    return true
  })
  assert.equal(opened.length, 1, '终态立刻停手，不再往下试')
})

test('加入链接、握手身份和公钥必须一致，收到不完整的 hello_ok 不再换线路兑换', async () => {
  const old = JSON.stringify({ host_id: 'old', base: 'https://old.example' })
  localStorage.setItem('pam.session', old)
  localStorage.removeItem('pam.join.used')
  const badLink = link({ v: 1, t: 'ppt_bad', r: [{ url: 'https://other.example' }], k: pub, h: 'aaaaaaaaaaaaaaaa' })
  const unused = sockets(() => assert.fail('链接的公钥和主机身份冲突，不得发出配对令牌'))
  await assert.rejects(joinWithLink(badLink, unused.factory, OFF), (e: JoinError) => e.code === 'wrong_core')
  assert.equal(unused.opened.length, 0)
  for (const frame of [
    { ...ok, host_id: 'other' }, { ...ok, host_id: undefined }, { ...ok, core_pub: 'other' },
    { ...ok, auth: { ...ok.auth, host_id: 'other' } }, { ...ok, auth: { ...ok.auth, core_pub: 'other' } },
    { ...ok, auth: { ...ok.auth, host_id: undefined } }, { ...ok, auth: { ...ok.auth, core_pub: undefined } },
    { ...ok, auth: { ...ok.auth, access_token: '' } }, { ...ok, auth: { ...ok.auth, refresh_token: '' } },
  ]) {
    const { opened, factory } = sockets((s) => s.onmessage?.({ data: JSON.stringify(frame) }))
    const expected = frame.auth.access_token && frame.auth.refresh_token ? 'wrong_core' : 'rejected'
    await assert.rejects(joinWithLink(good, factory, OFF), (e: JoinError) => e.code === expected)
    assert.equal(opened.length, 1)
    assert.equal(localStorage.getItem('pam.session'), old)
    assert.equal(joinUsed(good), false)
  }
})

test('加入已取消时不发配对令牌，握手回包后取消也不替换旧绑定', async () => {
  const old = JSON.stringify({ host_id: 'old', base: 'https://old.example' })
  localStorage.setItem('pam.session', old)
  localStorage.removeItem('pam.join.used')
  for (const beforeSend of [true, false]) {
    let wanted = true
    let sent = 0
    const { opened, factory } = sockets((s) => {
      sent++
      wanted = false
      s.onmessage?.({ data: JSON.stringify(ok) })
    })
    await assert.rejects(joinWithLink(good, (url, pin) => {
      if (beforeSend) wanted = false
      return factory(url, pin)
    }, { ...OFF, stillWanted: () => wanted }), JoinCancelled)
    assert.equal(sent, beforeSend ? 0 : 1)
    assert.equal(opened.length, 1)
    assert.equal(localStorage.getItem('pam.session'), old)
    assert.equal(joinUsed(good), false)
  }
})

test('换机等原生整笔回执才发布，拒写时原会话、入口和链接状态不变且不重复兑换', async () => {
  const g = globalThis as any
  const old = { host_id: 'old', base: 'https://old.example' }
  const prior = g.webkit
  const previous = g.__PAM_NATIVE__
  const messages: any[] = []
  const { opened, factory } = sockets((s) => s.onmessage?.({ data: JSON.stringify(ok) }))
  localStorage.removeItem('pam.join.used')
  g.__PAM_NATIVE__ = { platform: 'macos', session_pending: false }
  g.pamNative.setSession(old)
  try {
    for (const accepted of [false, true]) {
      let ack!: (reply: { ok: boolean }) => void
      const writing = new Promise<void>((started) => {
        g.webkit = { messageHandlers: { pam: { postMessage(m: any) {
          if (m.type === 'ready') return
          messages.push(m)
          return new Promise((resolve) => { ack = resolve; started() })
        } } } }
      })
      const joining = joinWithLink(good, factory, accepted ? OFF : { ...OFF, customEntry: true })
      await writing
      assert.equal(await loadSession(), old)
      assert.equal(customEntry(), null)
      assert.equal(joinUsed(good), false)
      const message = messages.at(-1)
      ack({ ok: accepted })
      if (!accepted) {
        await assert.rejects(joining, SessionSaveError)
        assert.equal(await loadSession(), old)
        assert.equal(customEntry(), null)
        assert.equal(joinUsed(good), false)
      } else {
        const result = await joining
        assert.equal((await loadSession())?.host_id, host)
        assert.equal(customEntry()?.url, result.base)
        assert.equal(joinUsed(good), true)
      }
      assert.equal(message.type, 'session.save')
      assert.deepEqual(message.session.custom_entry, { url: message.session.base, host_id: host, core_pub: pub, saved_at: message.session.saved_at })
    }
    assert.equal(opened.length, 2, '两次用户操作各兑换一遍')
    assert.equal(messages.length, 2, '每次只写一笔，不能在第二次写入口时才发现失败')
  } finally { g.webkit = prior; g.__PAM_NATIVE__ = previous; g.pamNative.setSession(null) }
})

test('浏览器首次配对不新增自选入口，已有绑定时热加入会替换旧入口和凭据', async () => {
  for (const key of ['pam.session', 'pam.custom_entry', 'pam.device_secret']) localStorage.removeItem(key)
  const { factory } = sockets((s) => s.onmessage?.({ data: JSON.stringify({ ...ok, auth: { ...ok.auth, device_secret: 'pds_next' } }) }))
  await joinWithLink(good, factory, OFF)
  assert.equal(customEntry(), null)
  assert.equal(localStorage.getItem('pam.device_secret'), 'pds_next')
  localStorage.setItem('pam.session', JSON.stringify({ host_id: 'old', base: 'https://old.example' }))
  localStorage.setItem('pam.custom_entry', JSON.stringify({ host_id: 'old', url: 'https://old.example' }))
  localStorage.setItem('pam.device_secret', 'pds_old')
  const joined = await joinWithLink(good, factory, OFF)
  assert.equal((await loadSession())?.host_id, host)
  assert.equal(customEntry()?.url, joined.base)
  assert.equal(customEntry()?.host_id, host)
  assert.equal(localStorage.getItem('pam.device_secret'), 'pds_next')
})
