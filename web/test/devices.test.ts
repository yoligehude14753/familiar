// 干什么：设置 › 设备 ›「添加手机或电脑」（pages/Devices.tsx 的 AddPhone）：二维码编码什么链接、有效期怎么说（按绝对截止时间算）、
//   可达性徽章（走 Core 的真实 reachability 字段，不靠 roster kind 猜）、中继状态该说什么、network.updated 自动重生成、
//   no_reachable_entry 阻断画码，以及「已有 Familiar，添加这台设备」这条僵尸文案真的没了。
// 怎么跑（web/ 下）：bash test/run_all.sh devices
// 需要：web/node_modules；服务端渲染 + 假 client，不连 Core。
import './env-stub'
import './dom-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { CoreCtx } from '../src/lib/core'
import { AddPhone, NetworkMode, RemoteAccess, RunnerCard, auxWebLink, fmtRemaining, lanChanged, noEntryAtAll, pairFailOf, pairLink, pairingRefreshNeeded, reachabilityOf, reachabilityText, relayControlsHere, relayNoticeOf } from '../src/pages/Devices'
import { cacheKey, queryCache } from '../src/lib/jobs'
import { t } from '../src/lib/i18n'

const CORE = 'familiar://join#AAAA'
const WEB = 'https://familiar.example.com'
const pairing = (extra: Record<string, unknown> = {}) => ({
  token: 'ppt', expires_in: 86_400, link: CORE,
  roster: [{ url: 'http://192.168.1.2:18810', kind: 'lan' }], ...extra,
})
const core = { info: { state: 'connected' }, session: { base: 'http://192.168.1.2:18810' }, on: () => () => {}, onState: () => () => {}, request: async () => pairing() } as any
const render = (el: any) => renderToStaticMarkup(h(CoreCtx.Provider, { value: core }, el))
const textOf = (html: string) => html.replace(/<[^>]*>/g, '')

test('二维码默认编码更紧凑的 p.link（familiar://join#…），不拿 web_link 顶掉', () => {
  assert.equal(pairLink(pairing()), CORE)
  assert.equal(pairLink(pairing({ web_link: 'https://familiar.example.com#join=AAAA' })), CORE, '有 web_link 也还是画 familiar:// 那条')
  assert.equal(pairLink(null), '', '还没有生成时不画内容（Qr 出占位）')
})

test('web_link 只作可选的「网页打开链接」：中继地址和与 link 相同的都不给', () => {
  assert.equal(auxWebLink(pairing({ web_link: WEB + '#join=AAAA' })), WEB + '#join=AAAA')
  assert.equal(auxWebLink(pairing({ web_link: 'https://relay.example/h/aaaaaaaaaaaaaaaa#join=AAAA' })), '', '中继那条又长又不适合手抄，不给')
  assert.equal(auxWebLink(pairing({ web_link: CORE })), '', '和二维码同一条就不重复给')
  assert.equal(auxWebLink(pairing()), '')
  assert.equal(auxWebLink(null), '')
})

test('fmtRemaining：≥ 1 小时说「X 小时 Y 分」，不足 1 小时说 mm:ss（不再出现 1440:00）', () => {
  assert.equal(fmtRemaining(86_400), '24 小时 0 分')
  assert.equal(fmtRemaining(86_399), '23 小时 59 分', '1 天有效期到期前显示 23 小时 59 分，不是 1440:00')
  assert.equal(fmtRemaining(3600), '1 小时 0 分')
  assert.equal(fmtRemaining(3599), '59:59')
  assert.equal(fmtRemaining(60), '1:00')
  assert.equal(fmtRemaining(9), '0:09')
  assert.equal(fmtRemaining(0), '0:00')
  assert.equal(fmtRemaining(-5), '0:00', '负数当 0，不出现 -1:-5')
  assert.equal(t('{0}内有效，只能用一次', fmtRemaining(86_399)), '23 小时 59 分内有效，只能用一次')
})

const REACH = {
  lan: ['http://192.168.1.2:18810'], public: [],
  relay: { url: '', connected: false, state: 'disabled' as const, error: '' },
}

test('reachability 用 Core 的真实字段：lan 名册非空是「同 Wi-Fi」，public 非空或中继真连着才是「远程跨网」', () => {
  const reach = (r: Record<string, unknown>) => reachabilityOf(pairing({ reachability: r }))
  assert.equal(reach({ ...REACH, relay: { url: 'https://relay.example/h/aaaaaaaaaaaaaaaa', connected: true, state: 'connected' } }), 'both')
  assert.equal(reach({ lan: [], public: ['https://familiar.example.com'], relay: REACH.relay }), 'remote', '有公网入口就是远程就绪')
  assert.equal(reach({ ...REACH, relay: { url: 'https://relay.example/h/aaaaaaaaaaaaaaaa', connected: false, state: 'connecting' } }), 'lan',
    '中继只在名册里登记了地址、链路还没握上，不算远程就绪（那是「准备中」，不是「已就绪」）')
  assert.equal(reach({ lan: [], public: [], relay: { url: 'https://relay.example/h/aaaaaaaaaaaaaaaa', connected: false, state: 'connecting' } }), 'none',
    '只有一条还没握上的中继：什么都不算就绪')
  assert.equal(reach({ lan: [], public: [], relay: REACH.relay }), 'none')
  assert.equal(reachabilityText('both'), '同 Wi-Fi 直连已就绪 · 远程跨网已就绪')
  assert.equal(reachabilityText('lan'), '同 Wi-Fi 直连已就绪')
  assert.equal(reachabilityText('remote'), '远程跨网已就绪')
  assert.equal(reachabilityText('none'), '准备中…')
})

test('旧 Core 没有 reachability：退回按名册 kind 猜（那时也没有别的线索）', () => {
  assert.equal(reachabilityOf(pairing({ roster: [{ url: 'http://192.168.1.2:18810', kind: 'lan' }, { url: 'https://relay.example/h/aaaaaaaaaaaaaaaa', kind: 'relay' }] })), 'both')
  assert.equal(reachabilityOf(pairing({ roster: [{ url: 'http://192.168.1.2:18810', kind: 'lan' }] })), 'lan')
  assert.equal(reachabilityOf(pairing({ roster: [{ url: 'https://relay.example/h/aaaaaaaaaaaaaaaa', kind: 'relay' }] })), 'remote')
  assert.equal(reachabilityOf(pairing({ roster: [{ url: 'https://familiar.example.com', kind: 'public' }] })), 'remote')
  assert.equal(reachabilityOf(pairing({ roster: [] })), 'none')
  assert.equal(reachabilityOf(null), 'none')
})

test('relay.state：connecting 说「准备中」，disabled 单独一档（只摆 RelayOptIn），error 说「出错」，已就绪和旧 Core 都不多说一句', () => {
  const notice = (relay: Record<string, unknown>, pub: string[] = []) =>
    relayNoticeOf(pairing({ reachability: { lan: ['http://192.168.1.2:18810'], public: pub, relay } }))
  // 终审 P1：disabled 原来被折成 preparing，纯局域网 / 关中继的场景永远显示「远程连接准备中…」，和 RelayOptIn 打架
  assert.equal(notice({ url: '', connected: false, state: 'disabled', error: '' }), 'disabled', '没开通道 ≠ 正在准备')
  assert.equal(notice({ url: 'https://relay.example/h/aaaaaaaaaaaaaaaa', connected: false, state: 'connecting' }), 'preparing')
  assert.equal(notice({ url: 'https://relay.example/h/aaaaaaaaaaaaaaaa', connected: false, state: 'error', error: 'relay_unreachable' }), 'error')
  assert.equal(notice({ url: 'https://relay.example/h/aaaaaaaaaaaaaaaa', connected: true, state: 'connected' }), null, '已经连着：不重复说')
  assert.equal(notice({ url: '', connected: false, state: 'disabled' }, ['https://familiar.example.com']), null, '公网入口已就绪：中继状态不影响这句话')
  assert.equal(relayNoticeOf(pairing()), null, '旧 Core 没有这一栏：不编状态')
  assert.equal(relayNoticeOf(null), null)
})

test('pairFailOf：relay_connecting 不是失败（远程通道握手中），too_many 单说，其余走通用一句', () => {
  const err = (code: string) => Object.assign(new Error(code), { code })
  assert.equal(pairFailOf(err('relay_connecting')), 'relay_connecting')
  assert.equal(pairFailOf(err('too_many')), 'too_many')
  assert.equal(pairFailOf(err('no_reachable_entry')), 'other')
  assert.equal(pairFailOf(err('internal')), 'other')
  assert.equal(pairFailOf(undefined), 'other')
  assert.equal(pairFailOf(null), 'other')
})

test('network.updated：带 lan 的事件一律重刷（换 Wi-Fi 后旧 LAN IP 的码必须换掉），不带 lan 才看 needRemote / noEntry', () => {
  assert.equal(lanChanged({ payload: { mode: 'both', lan: ['192.168.1.2'] } }), true)
  assert.equal(lanChanged({ payload: { mode: 'both', lan: [] } }), true, 'lan 变成空也算变了')
  assert.equal(lanChanged({ payload: { mode: 'both' } }), false, '中继连上那条事件只带 mode')
  assert.equal(lanChanged(undefined), false)
  assert.equal(lanChanged({ payload: null } as any), false, 'payload 是 null 也不炸')
  assert.equal(lanChanged({ payload: 'network' } as any), false, 'payload 不是对象也不炸')
  assert.equal(pairingRefreshNeeded({ payload: { lan: ['10.0.0.9'] } }, false, false), true, '远程已就绪也要刷：地址变了')
  assert.equal(pairingRefreshNeeded({ payload: { lan: ['10.0.0.9'] } }, true, true), true)
  assert.equal(pairingRefreshNeeded({ payload: { mode: 'both' } }, true, false), true, '远程没就绪照旧刷')
  assert.equal(pairingRefreshNeeded({ payload: { mode: 'both' } }, false, true), true, '一条入口都没有时也刷')
  assert.equal(pairingRefreshNeeded({ payload: { mode: 'both' } }, false, false), false, '名册齐全、也没换网：不白刷（每次 create 都烧一条一次性令牌）')
})

test('noEntryAtAll：三条线路全空才阻断画码；中继在准备中也照实画（等握上手再重生成）', () => {
  assert.equal(noEntryAtAll(pairing({ reachability: { lan: [], public: [], relay: { url: '' } } })), true)
  assert.equal(noEntryAtAll(pairing({ reachability: { ...REACH } })), false)
  assert.equal(noEntryAtAll(pairing({ reachability: { lan: [], public: [], relay: { url: 'https://relay.example/h/aaaaaaaaaaaaaaaa' } } })), false)
  assert.equal(noEntryAtAll(pairing({ loopback_only: true })), true, '旧 Core：loopback_only 兜底')
  assert.equal(noEntryAtAll(pairing({ roster: [{ url: 'http://127.0.0.1:18810', kind: 'local' }] })), true, '旧 Core：名册全是回环')
  assert.equal(noEntryAtAll(pairing()), false)
  assert.equal(noEntryAtAll(null), false)
})

test('AddPhone 打开时：不再出现「选『已有 Familiar，添加这台设备』」这条僵尸文案，步骤改成扫码 / 相册', () => {
  const html = textOf(render(h(AddPhone, { known: [], onClose: () => {} })))
  assert.ok(!html.includes('已有 Familiar，添加这台设备'), '僵尸文案要清干净')
  assert.ok(html.includes('在新设备打开 Familiar，点「扫码」对准上面的二维码'), html)
  assert.ok(html.includes('相册'), '步骤里要提扫码页的「相册」入口')
  assert.ok(html.includes('正在生成…'), '还没拿到 pairing 时是生成中')
  assert.ok(html.includes('设备加入链接')) 
})

test('源码层面：倒计时按绝对截止时间算、reachability 走真实字段、订阅 network.updated 自动重生成', () => {
  const src = readFileSync('src/pages/Devices.tsx', 'utf8')
  const ok = (hit: boolean, msg: string) => assert.ok(hit, msg)
  ok(src.includes('fmtRemaining(left)'), '有效期文案走 fmtRemaining')
  ok(!/left\s*%\s*60/.test(src), '不再自己算 mm:ss（1 天会算成 1440:00）')
  ok(!src.includes('1440:00'), '老注释里的 1440:00 也不留')
  ok(src.includes('deadline.current = Date.now() + r.expires_in * 1000'), '截止时间 = 签发时刻 + expires_in')
  ok(!/setLeft\(\(x\) => x - 1\)/.test(src), '不再每秒 -1（后台被节流后回来会停在旧数）')
  ok(src.includes("document.addEventListener('visibilitychange'"), '回到前台立刻按真实时间重算')
  ok(src.includes("useEvents(['network.updated']"), 'network.updated 到达时静默重生成二维码')
  ok(src.includes("code === 'no_reachable_entry'"), 'no_reachable_entry 单独处理')
  ok(src.includes('reachabilityText(reach)'), '按 reachability 显示徽章')
  // 终审 P1：relay_connecting 单独接住，只说「远程连接准备中…」，不同时显示「正在生成…」
  ok(src.includes('pairFailOf(e)'), 'pairing.create 的失败按 pairFailOf 分类')
  ok(/relayWait \? t\('远程连接准备中…'\) : err \? '' : t\('正在生成…'\)/.test(src), '准备中/报错时不再显示「正在生成…」，三句不同屏')
  ok(/\{relayWait\s*\? <button className="btn primary" onClick=\{\(\) => void make\(\)\}>\{t\('再试一次'\)\}<\/button>/.test(src), '准备中给一个「再试一次」')
  ok(/→ 再生成一个/.test(src) || src.includes("再生成一个")) && ok(/: \(expired \|\| err\) &&/.test(src), '「再生成一个」只在非准备中时出现，不与「再试一次」并排')
  // 终审 P1：disabled 不再染指「准备中」那一行
  ok(src.includes("(relayNotice === 'preparing' || relayNotice === 'error')"), '只有 preparing / error 才说那句')
  ok(!src.includes("r.relay?.state === 'disabled') return 'preparing'"), "disabled 不再折成 preparing")
  ok(src.includes("r.relay?.state === 'disabled') return 'disabled'"), 'disabled 是独立的一档')
  // 终审 P1：带 lan 的 network.updated 也要重刷
  ok(src.includes('pairingRefreshNeeded(e, needRemote || relayWait, noEntry)'), 'network.updated 走 pairingRefreshNeeded（带 lan 就刷）')
  ok(/autoRefresh\.current >= 3/.test(src) && src.includes('setTimeout(() => { refreshTimer.current = null; autoRefresh.current += 1; void make(true) }, 800)'), '仍是 800 ms 去抖 + 最多 3 次')
  ok(src.includes('relayNoticeOf(p)'), '中继状态走 reachability.relay.state')
  ok(src.includes("t('远程连接准备中…')") && src.includes("t('远程连接出错（点下面打开通道）')"), '两种中继状态各有文案')
  ok(src.includes('reachability?: PairingReachability'), 'Pairing 收下 Core 的真实 reachability')
  ok(!src.includes('remote_reachable'), '不存在的 remote_reachable 死分支要删干净')
  ok(!src.includes('web_link || p?.link'), '二维码不再优先用 web_link')
})

// ---- W06：运行主机（Agent Computer）状态卡 + 单按钮「复制加入链接」+ 合盖预期（D4 / D11 / BUG-30·31）----

const cardCore = (state: string, session?: unknown) => ({ session, info: { state }, on: () => () => {}, onState: () => () => {}, request: async () => pairing() }) as any
const card = (state: string, session?: unknown) => textOf(renderToStaticMarkup(h(CoreCtx.Provider, { value: cardCore(state, session) }, h(RunnerCard))))

test('页顶 Agent Computer：未存自选入口的隧道和公网不显示本机', () => {
  for (const base of ['http://127.0.0.1:18810', 'https://familiar.yoliyoli.uk']) {
    const html = card('connected', { base, roster: [] })
    assert.ok(!html.includes('这台电脑'), html)
    assert.ok(html.includes(new URL(base).host), html)
  }
})

test('页顶 Agent Computer：壳登记本机核时说这台电脑，主按钮是「切换设备 ›」', () => {
  const base = 'http://127.0.0.1:18820'
  const html = card('connected', { base, roster: [{ core_id: 'mac-solo', kind: 'local', url: base }] })
  assert.ok(html.includes('Agent Computer'), html)
  assert.ok(!html.includes('运行主机'), '不再叫「运行主机」')
  assert.ok(html.includes('这台电脑'), html)
  assert.ok(html.includes('合盖或关机时手机暂停'), html)
  assert.ok(html.includes('切换设备 ›'), '主按钮是「切换设备 ›」')
  assert.ok(!html.includes('切换主机'), '不再叫「切换主机」')
})

test('连着外部主机时：称呼 + 域名 · 在线', () => {
  localStorage.setItem('pam.custom_entry', JSON.stringify({ url: 'https://relay.example/h/mmg42klgyqzwneis', host_id: 'h1', saved_at: 1 }))
  try {
    const html = card('connected')
    assert.ok(html.includes('外部 Agent Computer'), html)
    assert.ok(html.includes('relay.example · 在线'), html)
  } finally { localStorage.removeItem('pam.custom_entry') }
})

test('外部主机没握上：合盖 / 关机与网络错误分开说（D11）', () => {
  localStorage.setItem('pam.custom_entry', JSON.stringify({ url: 'http://192.168.1.5:18810', host_id: 'h1', saved_at: 1 }))
  const nav = globalThis.navigator as any
  const was = nav.onLine
  try {
    nav.onLine = true
    assert.ok(card('reconnecting').includes('192.168.1.5:18810 · 当前离线（合盖或关机时暂停）'), '那台电脑自己不在')
    nav.onLine = false
    assert.ok(card('reconnecting').includes('192.168.1.5:18810 · 网络错误'), '本机断网才说网络错误')
  } finally { nav.onLine = was; localStorage.removeItem('pam.custom_entry') }
})

test('源码：加入码只有一个复制按钮（BUG-30/31），二维码仍是短载荷，合盖预期只在自家当主机时说', () => {
  const src = readFileSync('src/pages/Devices.tsx', 'utf8')
  assert.ok(src.includes("t('复制加入链接')"), '合并后的单按钮')
  assert.ok(!src.includes("t('复制设备加入链接')"), '旧的「复制设备加入链接」不再是一个按钮')
  assert.ok(!src.includes("t('复制网页链接')"), '网页写法不再另占一个按钮')
  assert.ok(src.includes('text={pairLink(p)}'), '二维码保留短载荷')
  assert.ok(src.includes('keepAwakeGet()'), '按 hosting 判断这台电脑是不是运行主机')
  assert.ok(src.includes('合上笔记本盖子或关机以后，手机这边会暂时离线'), '笔记本 solo 明示合盖离线预期')
})


// ---- 联网方式：局域网 / 公网单选组（RemoteAccess）与 NetworkMode 去重 ----

const relayData = (extra: Record<string, unknown> = {}) => ({
  relay_url: 'https://relay.example', managed: true, configured: false, suggested: 'https://relay.example',
  connected: true, available: true, source: 'default', custom: '', custom_key: false, ...extra,
})
const netData = (extra: Record<string, unknown> = {}) => ({ mode: 'public', public_available: false, via_public: false, ...extra })
const renderCached = (entries: [string, unknown][], el: any) => {
  for (const [k, v] of entries) queryCache.set(k, v)
  try {
    return renderToStaticMarkup(h(CoreCtx.Provider, { value: core }, el))
  } finally {
    for (const [k] of entries) queryCache.delete(k)
  }
}

test('RemoteAccess：改成「联网方式」单选组，选「局域网和公网」调 set(true)、选「只用局域网」调 set(false)，高级保留', () => {
  const html = renderCached([[cacheKey('relay.get', '{}'), relayData()]], h(RemoteAccess))
  assert.ok(html.includes('role="radiogroup"') && html.includes('aria-label="联网方式"'), '单选组语义')
  assert.ok(html.includes('局域网和公网') && html.includes('只用局域网'), '两个选项')
  assert.ok(html.includes('radio-mark on'), '当前选中的一项有 RadioMark')
  assert.ok(html.includes('已连上'), '选中且 connected 时显示简短状态')
  assert.ok(html.includes('高级'), '高级入口保留')
  assert.ok(!html.includes('在外面也能连回电脑'), '旧开关标题不再出现')
  const src = readFileSync('src/pages/Devices.tsx', 'utf8')
  const remote = src.slice(src.indexOf('export function RemoteAccess'), src.indexOf('/** 「添加手机」里还没有对外地址时'))
  assert.ok(remote.includes('void set(true)') && remote.includes('void set(false)'), '两个选项分别调用 set(true) / set(false)')
  assert.ok(!src.includes('在外面也能连回电脑'), 'RelayOptIn 里也改名，不再展示旧文案')
})

test('RemoteAccess 与 NetworkMode 同时挂载且都可显示时，只出现一组「联网方式」', () => {
  assert.equal(relayControlsHere(relayData() as any), true)
  assert.equal(relayControlsHere(relayData({ available: false }) as any), false)
  const both = renderCached([
    [cacheKey('relay.get', '{}'), relayData()],
    [cacheKey('network.get', '{}'), netData({ public_available: true })],
  ], h('div', null, h(RemoteAccess), h(NetworkMode)))
  assert.equal((both.match(/role="radiogroup"/g) || []).length, 1, '只有一个联网方式单选组')
  assert.ok(both.includes('局域网和公网') && both.includes('只用局域网'))
  // 中继由配置文件管着 / 有 https 入口时 RemoteAccess 退场，NetworkMode 照常显示
  const fallback = renderCached([
    [cacheKey('relay.get', '{}'), relayData({ available: false })],
    [cacheKey('network.get', '{}'), netData({ public_available: true })],
  ], h('div', null, h(RemoteAccess), h(NetworkMode)))
  assert.equal((fallback.match(/role="radiogroup"/g) || []).length, 1)
  assert.ok(fallback.includes('联网方式'))
})

test('设备页文案：路由标签改叫「局域网」，保持常开 / 开机自启下方不再有说明小字', () => {
  const src = readFileSync('src/pages/Devices.tsx', 'utf8')
  assert.ok(src.includes("lan: t('局域网')"), 'lan 路由标签是「局域网」')
  assert.ok(!src.includes("lan: t('同一网络直连')"), '不再叫「同一网络直连」')
  assert.ok(!src.includes('这台电脑在运行 Familiar，你的手机和其他设备都连着它。'), '常开下方说明小字已删')
  assert.ok(!src.includes('登录这台电脑后 Familiar 自动在后台运行'), '开机自启下方说明小字已删')
  assert.ok(src.includes("t('保持这台电脑常开，让 Familiar 一直在线')") && src.includes("t('开机自启')"), '开关本身保留')
})
