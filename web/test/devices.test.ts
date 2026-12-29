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
import { LoginEvents } from '../src/components/LoginSecurity'
import { stamp } from '../src/lib/format'
import { AddPhone, Devices, NetworkMode, RemoteAccess, RunnerCard, auxWebLink, fmtRemaining, lanChanged, noEntryAtAll, pairFailOf, pairLink, pairingRefreshNeeded, reachabilityOf, reachabilityText, relayControlsHere, relayNoticeOf } from '../src/pages/Devices'
import { cacheKey, queryCache } from '../src/lib/jobs'
import { router } from '../src/lib/router'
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
  assert.ok(src.includes('Agent Computer 合盖或关机时，手机会暂时离线。Agent Computer 恢复后会自动重连。'), '笔记本 solo 明示合盖离线预期')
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

test('旧服务端没有 host 时两个设备入口都能切换设备，未加载或没有无限模式状态时不显示管理按钮', () => {
  for (const standalone of [true, false]) {
    const page = h(Devices, { standalone, id: null })
    const loading = render(page)
    assert.doesNotMatch(loading, /无限模式|切换设备/)
    const old = renderCached([[cacheKey('devices.list', '{}'), { this_node_id: 'mac', devices: [] }]], page)
    assert.match(old, /<button[^>]*>切换设备 ›<\/button>/)
    assert.doesNotMatch(old, /无限模式|自动为设备和助手分配任务/)
    const current = renderCached([[cacheKey('devices.list', '{}'), { devices: [], host: { name: 'Studio', online: true } }]], page)
    assert.equal(current.match(/切换设备/g)?.length, 1)
    assert.match(current, /Studio/)
  }
})

test('设备一级页没有返回键，设置入口和详情保留返回键，中文无限模式使用全角冒号', () => {
  const device = { node_id: 'mac', name: 'Mac', route: 'local', online: true }
  const page = (standalone: boolean, enabled: boolean, id: string | null = null) => renderCached([
    [cacheKey('devices.list', '{}'), { this_node_id: 'mac', devices: [device], orchestration_unlimited: enabled }],
  ], h(Devices, { standalone, id }))
  const top = page(true, true)
  assert.doesNotMatch(top, /class="set-back"/)
  assert.match(top, /<h1 class="t-page-title">设备<\/h1>/)
  assert.match(top, /无限模式：开启/)
  assert.doesNotMatch(top, /自动为设备和助手分配任务/)
  assert.match(top, /电脑<i class="dev-dot online" aria-hidden="true"><\/i>在线 · 本机/)
  const settings = page(false, false)
  assert.match(settings, /class="set-back"/)
  assert.match(settings, /无限模式：关闭/)
  assert.match(page(true, true, 'mac'), /class="set-back"/)
})

test('详情只在有可展示的硬件时提到硬件，普通浏览器没有空的助手分组', () => {
  for (const hardware of [undefined, {}, { gpus: [{ name: '  ' }] }, { ram_avail_gb: 4 }]) {
    const devices = [{ node_id: 'web', name: 'Mac 浏览器', platform: 'web', build: '0.6.4.2', hardware }]
    const html = renderCached([[cacheKey('devices.list', '{}'), { this_node_id: 'web', devices }]], h(Devices, { standalone: true, id: 'web' }))
    assert.match(html, />设备状态<\/h2>/)
    assert.match(textOf(html), /类型电脑状态在线版本0\.6\.4\.2/)
    assert.doesNotMatch(html, /硬件配置|dev-detail-hardware|协作助手|协作 Agent/)
  }
})

test('主机详情只取 host，配对电脑只取自己的助手，同名手机和本地浏览器均不借用主机助手', () => {
  const running = { task_id: 'r', status: 'running', title: '核对清单' }
  const queued = { task_id: 'q', status: 'queued', title: '整理周报' }
  const host = { name: 'Studio', online: true, hardware: { chip: 'M4' }, agents: [
    { id: 'local:subagent', name: '本机子任务', kind: 'subagent', status: 'busy', active: 1, max_concurrency: 6,
      derived_from: 'model_concurrency', model_concurrency: 3, tasks: [running] },
  ], active_tasks: [running, queued] }
  const devices = [
    { node_id: 'web', platform: 'web', route: 'local', name: 'Studio', agents: [], running_tasks_count: 0, queued_tasks_count: 0 },
    { node_id: 'phone', platform: 'android', name: 'Studio', online: false, route: 'lan' },
    { node_id: 'host', name: 'Studio', platform: 'mac', online: true, route: 'tailscale', agents: [
      { id: 'host:codex', name: 'Codex', kind: 'codex', status: 'offline', max_concurrency: 5 },
      { id: 'host:dsh', name: 'DSH', kind: 'dsh', status: 'ready', max_concurrency: 5 },
    ], running_tasks_count: 0, queued_tasks_count: 2 },
  ]
  const page = (id: string | null, standalone: boolean) => renderCached([
    [cacheKey('devices.list', '{}'), { this_node_id: 'web', host, devices }],
  ], h(Devices, { standalone, id }))
  const previous = router.getLocation()
  try {
    for (const standalone of [true, false]) {
      const root = standalone ? 'devices' : 'settings'
      const q = standalone ? {} : { p: 'devices' }
      router.replace(root, { ...q, view: 'host' })
      const home = page(null, standalone)
      assert.match(home, /<h2[^>]*>协作助手<\/h2>/)
      assert.match(textOf(home), /Agent Computer.*M4.*运行中 1 项 · 排队中 1 项.*本机子任务运行中 1核对清单/)
      assert.equal(home.split('核对清单').length, 2)
      assert.doesNotMatch(home, /Codex|DSH|重命名|移除此设备|删除这台设备/)
      router.replace(root, q)
      const overview = page(null, standalone)
      assert.equal(overview.split('协作助手').length, 3)
      assert.match(overview, /dev-host-title.*<button/)
      assert.match(overview, /在线 · Tailscale/)
      const mac = page('host', standalone)
      assert.match(mac, /<h2[^>]*>协作助手<\/h2>/)
      assert.match(textOf(mac), /在线 · Tailscale.*运行中 0 项 · 排队中 2 项.*Codex离线.*DSH空闲/)
      assert.doesNotMatch(mac, /运行名额|上限|dev-agent-state ready/)
      assert.doesNotMatch(mac, /本机子任务|核对清单|整理周报|M4/)
      for (const id of ['web', 'phone']) {
        const html = page(id, standalone)
        assert.doesNotMatch(html, /协作助手|dev-agent|dev-task-counts|本机子任务|DSH|Codex|核对清单|M4/)
        if (id === 'phone') {
          assert.match(textOf(html), /类型手机状态离线/)
          assert.doesNotMatch(html, /局域网/)
        }
      }
    }
  } finally { router.replace(previous.page, previous.q) }
})

test('主机与设备只显示助手状态，任务按 ID 只展示一次，排队不计为运行中', () => {
  const task = { task_id: 't1', status: 'running', title: '检查测试结果' }
  const queued = { task_id: 't2', status: 'queued', title: '整理本周计划', started_at: Date.now() }
  const agents = [
    { id: 'a', name: 'Codex', kind: 'codex', status: 'ready', active: 0, max_concurrency: 4, tasks: [] },
    { id: 'b', name: 'DSH', kind: 'dsh', status: 'busy', active: 1, max_concurrency: 4, tasks: [task] },
    { id: 'c', name: 'Claude Code', kind: 'claude', status: 'busy', active: 0, max_concurrency: 4, tasks: [queued] },
    { id: 'd', name: '本机子任务', kind: 'subagent', status: 'ready', active: 0, max_concurrency: 64 },
  ]
  const activity = { agents, active_tasks: [task, queued, { task_id: 't3', status: 'running', title: '更新周报' }] }
  const list = { this_node_id: 'mac', host: { name: '主机', ...activity }, devices: [{ node_id: 'mac', name: 'Mac', ...activity }] }
  for (const id of [null, 'mac']) {
    const html = renderCached([[cacheKey('devices.list', '{}'), list]], h(Devices, { standalone: true, id }))
    assert.doesNotMatch(html, /当前没有运行中的任务|协作 Agent|这台设备上的 Agent/)
    const text = textOf(html)
    assert.match(text, /Codex空闲/)
    assert.match(text, /本机子任务空闲/)
    assert.match(text, /DSH运行中 1检查测试结果/)
    assert.match(text, /Claude Code排队中 1整理本周计划排队中/)
    assert.doesNotMatch(html, /上限|运行名额|dev-agent-state ready|dev-agent-capacity/)
    for (const title of ['检查测试结果', '整理本周计划', '更新周报']) {
      assert.equal(text.split(title).length - 1, id ? 1 : 2, title)
    }
  }
})

test('设备列表和详情兼容新旧并发字段，卡片与悬停提示不显示名额和公式', () => {
  const name = 'Xiaomi Redmi K20 Pro Premium Edition'
  const agent = { id: 'a', name: 'Codex', kind: 'codex', status: 'ready', active: 0 }
  const page = (fields: object, id: string | null) => renderCached([[cacheKey('devices.list', '{}'), {
    this_node_id: 'k20', devices: [{ node_id: 'k20', name, agents: [{ ...agent, ...fields }] }],
  }]], h(Devices, { standalone: true, id }))
  for (const id of [null, 'k20']) {
    for (const fields of [
      { max_concurrency: null, available: null },
      { derived_from: 'model_concurrency', model_concurrency: 2, max_concurrency: 4, available: 0 },
      { derived_from: 'cpu_half', max_concurrency: 5, available: 5 },
      { derived_from: 'env', max_concurrency: 100 },
      { derived_from: 'runs_override', max_concurrency: 6 },
      { derived_from: 'policy_default', max_concurrency: 12 },
    ]) {
      const html = page(fields, id)
      assert.match(textOf(html), /Codex空闲/)
      assert.doesNotMatch(html, /线程数|模型并发|上限|运行名额|可用 \d|class="dev-agent" title=|×|null|undefined/)
      if (id) assert.ok(html.includes(`class="t-card-title dev-title" title="${name}">${name}</h1>`))
    }
    const tasks = [{ task_id: 'wait', status: 'queued', title: '下一个任务' }]
    assert.match(textOf(page({ active: 7, tasks }, id)), /Codex运行中 7 · 排队中 1/)
    assert.match(textOf(page({ status: 'offline', tasks }, id)), /Codex离线 · 排队中 1/)
    assert.match(textOf(page({ status: 'busy' }, id)), /Codex忙碌/)
  }
})

test('重复登录只在同分钟补秒，同一秒内的两次登录保留毫秒', () => {
  const start = new Date(2026, 11, 29, 1, 0).getTime()
  const events = [61_000, 32_456, 32_024, 5_000].map((ms, id) => ({
    id, at: start + ms, kind: 'device_joined', name: 'Mac', method: 'pairing', route: 'local',
  }))
  const html = renderCached([[cacheKey('auth.events.list', '{"limit":30}'), { events }]], h(LoginEvents))
  const times = [...html.matchAll(/class="t-caption sec-event-time">([^<]+)</g)].map(m => m[1])
  assert.deepEqual(times, [stamp(start + 61_000), stamp(start) + ':32.456', stamp(start) + ':32.024', stamp(start) + ':05'])
})

test('主机、设备和详情逐卡标明显存已用量，只有总量时不加标签，CPU 线程数与单位不分行', () => {
  const hardware = {
    chip: 'AMD EPYC 9355 32-Core Processor', cpu_cores: 128, ram_avail_gb: 10, ram_total_gb: 32,
    gpus: [
      { name: 'RTX', vram_used_gb: 30.2, vram_total_gb: 31.8 },
      { name: 'GPU B', vram_used_gb: 0, vram_total_gb: 8 },
      { name: 'GPU C', vram_total_gb: 2 },
    ],
  }
  const list = { this_node_id: 'mac', host: { name: 'daheng', online: true, hardware }, devices: [{ node_id: 'mac', name: 'Mac', hardware }] }
  for (const id of [null, 'mac']) {
    const html = renderCached([[cacheKey('devices.list', '{}'), list]], h(Devices, { standalone: true, id }))
    const copies = id ? 1 : 2
    if (id) assert.match(html, />设备状态与硬件配置<\/h2>/)
    for (const [model, usage] of [['RTX', '30.2 GB 已用 / 31.8 GB'], ['GPU B', '0 GB 已用 / 8 GB'], ['GPU C', '2 GB']]) {
      assert.equal(html.split(`<dd><span>${model}</span><span>${usage}</span></dd>`).length - 1, copies)
    }
    assert.equal(html.split('128\u00a0线程').length - 1, copies)
    assert.equal(html.split('10 GB 可用 / 32 GB').length - 1, copies)
  }
})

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
