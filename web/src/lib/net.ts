// 连接存活检测与重连节奏（docs/archive/network-optimization.md §2.3/§2.4），三端同一套参数：
// - 任何入站帧都算存活；空闲每 25 s 发 ping，等回音 10 s（idlePongTimeoutMs）；急探（回复卡住、回前台、切网、刚被挂起过）等 5 s（pongTimeoutMs）；
//   慢链路按实测回音时延放宽到 15 s。原来一律 3 s：公网入口一次握手就要 2–4 s，回音晚 3 s 很常见，没坏的连接被自己掐断（2026-11-11）
// - 回复进行中（有 chat.stream 未收到 turn_done）2 s 没收到帧就补发一次 ping：切网后约 7 s 判死，而不是等下一个心跳周期
// - 计时的一拍来晚了 suspendGapMs 以上 = 页面 / 进程刚被挂起过（Mac 合盖、标签页被冻结）：挂起的那段不算「没回音」，醒来马上探一次、重新等
// - 断开后第一次立即重连，之后 0.5,1,2,4,8,15 s 退避，封顶 15 s 一直是 15 s（旧：1,2,4,…30 s）；每次等待带最多 25% 的抖动（jitteredBackoff），各端不踩同一个节拍
// - 连一条入口从开连接到 hello_ok 最多 20 s（局域网 6 s）；首选入口 raceDelayMs 还没 hello_ok 就并发起名册下一条（raceAlternate），先成功的为准、另一条取消（client.ts）
// - 开连接到 hello_ok 最多等 helloTimeoutMs，登录 / 刷新请求最多等 authTimeoutMs：对端不应答时按失败重试，不会一直挂着（F77）
import { ccNum } from './clientConfig'

export const NET = { idlePingMs: 25_000, pongTimeoutMs: 5_000, idlePongTimeoutMs: 10_000, maxPongTimeoutMs: 15_000, suspendGapMs: 1_500, stallMs: 2_000, backoffMs: [0, 500, 1000, 2000, 4000, 8000, 15000], helloTimeoutMs: 20_000, authTimeoutMs: 10_000, raceDelayMs: 1_500, backoffJitter: 0.25,
  // 选路（pickRoute）：health 探测上限 http 3 s / https 8 s；公网先通时最多再等局域网 lanWaitMs；其余参数见 ROUTE
  probeHttpMs: 3_000, probeHttpsMs: 8_000, lanWaitMs: 1_000 }

// 每条入口等 hello_ok 的上限：局域网 6 s（正常 <0.1 s，连不上就该尽快换下一条），其余一律 20 s（三端同一个值：Android ConnTimings.HELLO_MS、macOS ConnTimings.swift）。
// 2026-11-16 实测国内到 Cloudflare 入口 / 中继：TLS 握手 p90 约 6 s、WS 升级 p90 约 7.7 s、health 成功率约 70%——慢但能通的相当多，原来 https 15 s / 国内明文 12 s 把它们砍掉；
// 放长上限救「慢但能通」，卡死的不靠等满，靠首选入口 raceDelayMs 没握手成功就并发起下一条（raceAlternate）。以前这里按类型各给一个值（中继 20、https 15、国内明文 12、局域网 6）。
const PRIVATE_LAN = /^http:\/\/(localhost|127\.|10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)/
// NET.helloTimeoutMs 是总上限（单测把它压到几十 ms）
export const helloTimeoutFor = (url: string) => Math.min(NET.helloTimeoutMs, PRIVATE_LAN.test(url) ? 6_000 : 20_000)

// 界面门槛（连接条、形象、三端同一组；Android ui/ConnBanner.kt）：断开 quietMs 内什么都不显示；等满 unreachableMs 或连续失败 unreachableFails 次才说「暂时连不上」。
// 原来 3 s / 15 s / 3 次：公网入口重连一次 2–4 s，几乎每次都露出连接条；Core 发版重启十几秒，每次都显示成连不上
export const CONN_UI = { quietMs: 5_000, unreachableMs: 30_000, unreachableFails: 5, upgradeMs: 300_000 }
export const connStuck = (waitedMs: number, fails = 0, error?: string) =>
  waitedMs >= CONN_UI.unreachableMs || fails >= CONN_UI.unreachableFails || error === 'auth'

export const backoffDelay = (attempt: number) => NET.backoffMs[Math.min(attempt, NET.backoffMs.length - 1)]
/** 带抖动的退避：在 [d × (1 − jitter), d] 里随机取，只缩短不超过原定值。中继 / Cloudflare 出一次问题，所有端的 0 / 0.5 / 1 / 2 s … 是同一个节拍，恢复那一刻一起冲上去；错开后重连请求摊开 */
export const jitteredBackoff = (attempt: number, rnd: () => number = Math.random, jitter = NET.backoffJitter) => {
  const d = backoffDelay(attempt)
  return d <= 0 || jitter <= 0 ? d : Math.floor(d * (1 - jitter * Math.min(1, Math.max(0, rnd()))))
}

// 选路（三端同一套规则，Android AuthApi.decideRoute、macOS RoutePick.decide；docs/design/conn-route.md）：名册里的入口全部同时探 /v1/health。
// 档位：0 = 局域网 / 本机，1 = tailnet 和公网（同档按质量），2 = 中继（中继自己回 health、总是最快，但长连接最容易断，前两档都不通才用）。
// 局域网通就用局域网；公网先通时最多再等局域网 lanWaitMs（局域网正常几十 ms 就回）。
// 同档按每条入口最近的成功率和延迟（RouteStats）挑：代价 = 延迟 + 失败率 × 8 s。同档还有没回的、而它可能更好（没量过或历史代价更低）时，
// 第一条探通后最多再等 settleMs（happy eyeballs 式短窗口）。连着时什么时候换、怎么换见 client.ts recheck 和 shouldSwitch。
export const routeTier = (kind?: string) => (kind === 'relay' ? 2 : kind === 'lan' || kind === 'local' ? 0 : 1)
/** 探测通、握手连续 demoteAfter 次不通的入口排到所有档之后（DEMOTED_TIER），同一个网络上一直这样，直到网络变化或用户点重试 */
export const DEMOTED_TIER = 3
export const ROUTE = { settleMs: 1_000, alpha: 0.25, failPenaltyMs: 8_000, defaultRttMs: 1_000, skipMs: 300_000, switchMinGainMs: 1_000, switchDownMaxRatio: 3, switchDownMaxCostMs: 1_000, recheckMs: 300_000, recheckGapMs: 20_000, evalMs: 10_000, degradedTimeouts: 2, linkQuietMs: 5_000, demoteAfter: 2, restartHoldMs: 120_000,
  // 刚连上、这条连接还没回过任何 res 时：首批请求发出 firstReplyMs 内链路上一帧都没来，就发 ping 再等 firstProbeMs，仍没回音 = 死路，立刻断开换路
  // （2026-11-15 手机走公网入口，连接只活 82 s，三个廉价请求同时没回包，页面转满 30 s；原来要两次 30 s 请求超时才换路，至少 60 s）。
  // 连续 maxDeadPathReroutes 次换了还没有任何回包就不再换，两次换路至少隔 deadPathCooldownMs：防止所有入口都慢时来回抖
  firstReplyMs: 6_000, firstProbeMs: 3_000, deadPathCooldownMs: 20_000, maxDeadPathReroutes: 2 }

/** 每条入口最近的质量：成功率和延迟各一个滑动平均（新样本占 1/4）。样本：health 探测（成功带耗时）、连着时的心跳回音（带往返时间，比探测超时还慢算失败）、
 *  请求超时 / 握手不通 / 连着时断开（失败）。网络变化时清空 */
export class RouteStats {
  private m = new Map<string, { rtt?: number; fail: number; lastFailAt: number; lastOk: boolean }>()
  /** 每条入口连续握手不通的次数（health 探测通不算握手成功，hello_ok 才算）；不随 ok / fail 衰减 */
  private hs = new Map<string, number>()
  /** Core 说了要重启 / 停服（bye 帧）后到下次连上之前：各入口不通是 Core 不在，不记成入口坏了（最多 ROUTE.restartHoldMs） */
  private holdUntil = 0
  /** 最近一次 hello_ok 的入口：下次连接先直连它，不先把名册探一遍（探测上限 8 s，这条刚通过，直连比探一遍快也稳）。
   *  这条入口握手 / 心跳失败、或网络变了（clear）就作废——换了网络，它在新网络上通不通没有依据 */
  private good?: string
  constructor(private now = () => Date.now()) {}
  lastGood() { return this.good }
  /** 收到 bye：Core 要重启或停服 */
  holdForRestart() { this.holdUntil = this.now() + ROUTE.restartHoldMs }
  private held() { return this.now() < this.holdUntil }
  /** 握手不通（health 通、hello_ok 没等到）：除了记一次失败，连续计数 */
  handshakeFail(url: string) { if (this.held()) return; this.fail(url); this.hs.set(url, (this.hs.get(url) ?? 0) + 1) }
  /** hello_ok：这条入口握手通了 */
  handshakeOk(url: string) { this.holdUntil = 0; this.ok(url); this.hs.delete(url); this.good = url }
  /** 降档了：连续握手不通够 demoteAfter 次 */
  demoted(url: string) { return (this.hs.get(url) ?? 0) >= ROUTE.demoteAfter }
  /** 用户点了重试：降档标记全部作废，质量样本留着 */
  clearDemoted() { this.hs.clear() }
  /** 选路用的档位：降档的排到最后 */
  tier(url: string, kind?: string) { return this.demoted(url) ? DEMOTED_TIER : routeTier(kind) }
  /** rttMs = health 探测耗时或心跳往返时间 */
  ok(url: string, rttMs?: number) {
    const s = this.m.get(url), r = rttMs === undefined ? undefined : Math.max(0, rttMs)
    if (!s) { this.m.set(url, { rtt: r, fail: 0, lastFailAt: 0, lastOk: true }); return }
    s.rtt = r === undefined ? s.rtt : s.rtt === undefined ? r : s.rtt + (r - s.rtt) * ROUTE.alpha
    s.fail *= 1 - ROUTE.alpha; s.lastOk = true
  }
  /** 心跳回音：比 health 探测的超时还慢就算失败（同一条线路探测也会判不通），否则带往返时间算一次成功 */
  echo(url: string, rttMs: number) { if (rttMs > probeTimeoutMs(url)) this.fail(url); else this.ok(url, rttMs) }
  fail(url: string) {
    if (this.held()) return
    if (this.good === url) this.good = undefined
    const s = this.m.get(url)
    if (!s) { this.m.set(url, { fail: 1, lastFailAt: this.now(), lastOk: false }); return }
    s.fail += (1 - s.fail) * ROUTE.alpha; s.lastFailAt = this.now(); s.lastOk = false
  }
  /** 估计代价（ms）；没有样本时 undefined */
  cost(url: string): number | undefined {
    const s = this.m.get(url)
    return s && (s.rtt ?? ROUTE.defaultRttMs) + s.fail * ROUTE.failPenaltyMs
  }
  /** 最近一次是失败、且不到 skipMs：这一档还没有探通的时候不等它 */
  skip(url: string) { const s = this.m.get(url); return !!s && !s.lastOk && this.now() - s.lastFailAt < ROUTE.skipMs }
  failRate(url: string) { return this.m.get(url)?.fail }
  /** 网络变化：上一个网络的质量和降档都不作数 */
  clear() { this.m.clear(); this.hs.clear(); this.good = undefined }
}

/** 纯决策（同 Android AuthApi.decideRoute）：cost[i] 现在的估计代价（探通的已含这次耗时）；skip[i] 最近失败过；done[i] 探测结果（undefined = 还在探）；
 *  settled = 第一条探通后已过 settleMs；lanOpen = 还在局域网等待期。返回下标、'wait' 或 'none'（全都不通） */
export function decideRoute(tiers: number[], cost: (number | undefined)[], skip: boolean[], done: (boolean | undefined)[], settled: boolean, lanOpen: boolean): number | 'wait' | 'none' {
  const anyOk = done.some((d) => d === true)
  for (const t of [0, 1, 2, DEMOTED_TIER]) {
    const ok = tiers.flatMap((x, i) => (x === t && done[i] === true ? [i] : []))
    const pend = tiers.flatMap((x, i) => (x === t && done[i] === undefined ? [i] : []))
    if (ok.length) {
      const best = ok.reduce((a, b) => ((cost[b] ?? Infinity) < (cost[a] ?? Infinity) ? b : a))
      const bestCost = cost[best] ?? Infinity
      // 只按代价比：刚断过一次、但一向比先回的那条好得多的入口照样等它
      if (!settled && pend.some((i) => (cost[i] ?? -1) < bestCost)) return 'wait'
      return best
    }
    if (pend.some((i) => !skip[i]) && !(t === 0 && !lanOpen && anyOk)) return 'wait'
  }
  return done.every((d) => d !== undefined) ? 'none' : 'wait'
}

/** 连着 cur 时要不要换到 best（同 Android AuthApi.shouldSwitch）：更低一档就换，除非它量过的代价超过当前 switchDownMaxRatio 倍且超过 switchDownMaxCostMs
 *  （这两个 Core 能经 client.toml [route] 下发，lib/clientConfig.ts）；
 *  更高一档不换；同档要代价不到一半、且至少省 switchMinGainMs */
export function shouldSwitch(curTier: number, curCost: number | undefined, bestTier: number, bestCost: number | undefined) {
  if (bestTier > curTier) return false
  if (bestTier < curTier) return curCost === undefined || bestCost === undefined
    || bestCost <= curCost * ccNum('switch_down_max_ratio', ROUTE.switchDownMaxRatio) || bestCost <= ccNum('switch_down_max_cost_ms', ROUTE.switchDownMaxCostMs)
  if (curCost === undefined || bestCost === undefined) return false
  return bestCost * 2 < curCost && curCost - bestCost >= ROUTE.switchMinGainMs
}

/** 只看已有记录、不探：名册里有没有量过、最近没失败、按 shouldSwitch 值得换过去的入口（同 Android AuthApi.betterKnown）。
 *  连着时每 evalMs 看一次，看得出来才真去探一遍再换；没量过的不算，不在家时局域网地址不会每 10 s 探一遍 */
export function betterKnown(cur: string, list: { url: string; kind?: string }[], stats: RouteStats) {
  const tierOf = (u: string) => stats.tier(u, list.find((t) => t.url === u)?.kind)
  const curTier = tierOf(cur), curCost = stats.cost(cur)
  return list.some((t) => t.url !== cur && stats.cost(t.url) !== undefined && !stats.skip(t.url) && shouldSwitch(curTier, curCost, tierOf(t.url), stats.cost(t.url)))
}

/** 赛跑的下一条入口（Android EntryRace.alternate、macOS EntryRace.alternate）：首选 primary 之外，最近没失败的排前面（失败过的不是不用，可能刚恢复），
 *  再按档位（降档的最后）、代价（没量过按默认）。名册里没有别的入口返回 undefined。 */
export function raceAlternate<T extends { url: string; kind?: string }>(primary: string, list: T[], stats: RouteStats): T | undefined {
  return list.filter((t) => t.url !== primary).sort((a, b) =>
    (Number(stats.skip(a.url)) - Number(stats.skip(b.url)))
    || (stats.tier(a.url, a.kind) - stats.tier(b.url, b.kind))
    || ((stats.cost(a.url) ?? ROUTE.defaultRttMs) - (stats.cost(b.url) ?? ROUTE.defaultRttMs)))[0]
}

/** 并发探测 list，按 decideRoute 选一条；没有能通的给 null。选完后还没回的探测照常跑完，结果（成功带耗时）记进 stats */
export function pickRoute<T extends { url: string; kind?: string }>(list: T[], probe: (url: string) => Promise<boolean>, stats = new RouteStats()): Promise<T | null> {
  return new Promise((resolve) => {
    if (!list.length) { resolve(null); return }
    const tiers = list.map((e) => stats.tier(e.url, e.kind))
    const skip = list.map((e) => stats.skip(e.url))
    const done: (boolean | undefined)[] = list.map(() => undefined)
    let finished = false
    // 等待期由定时器关闭，不在 decide 里再比 Date.now()：定时器按事件循环缓存的时间排，忙时会比 Date.now() 早一两毫秒到，
    // 那一刻再算「还在等待期」就返回 wait，之后若再没有探测回来（局域网 / tailnet 挂住）就永远不选
    let lanOpen = tiers.includes(0)
    let settled = false // 第一条探通后过了 settleMs
    let lanTimer: ReturnType<typeof setTimeout> | undefined
    let settleTimer: ReturnType<typeof setTimeout> | undefined
    const decide = () => {
      if (finished) return
      const r = decideRoute(tiers, list.map((e) => stats.cost(e.url)), skip, done, settled, lanOpen)
      if (r === 'wait') return
      finished = true; clearTimeout(lanTimer); clearTimeout(settleTimer)
      resolve(r === 'none' ? null : list[r])
    }
    if (lanOpen) lanTimer = setTimeout(() => { lanOpen = false; decide() }, NET.lanWaitMs)
    list.forEach((e, i) => {
      const t0 = Date.now()
      probe(e.url).catch(() => false).then((ok) => {
        done[i] = ok
        if (ok) stats.ok(e.url, Date.now() - t0); else stats.fail(e.url)
        if (ok && !settleTimer && !finished) settleTimer = setTimeout(() => { settled = true; decide() }, ROUTE.settleMs)
        decide()
      })
    })
  })
}

/** 浏览器里探 health：同源读 body 看 serving；跨源（health 不开 CORS）用 no-cors，能拿到回应就算通。
 *  中继例外（<relay>/h/<host_id>/v1/health）：中继侧已经给 /h/<id>/v1/health 加了 CORS 头，先按普通 cors 请求读真实的 r.ok / body——
 *  opaque 响应分不出「中继在、Core 不在（502）」和「都在」，会把死条目探成通。读不到（旧中继没这些头、扩展拦了）再回落 opaque 判定，保持旧 Core / 旧中继兼容。 */
/** health 探测超时：https 要多握几次手 */
export const probeTimeoutMs = (url: string) => (url.startsWith('https:') ? NET.probeHttpsMs : NET.probeHttpMs)

/** 中继入口的形态：<relay>/h/<host_id>（lib/ownMachine.ts relayEntry）。host_id 是 16 位 base32，要求至少 8 位，免得把 /h/help 这种普通路径当中继。
 *  放在 net.ts：探路（probeHealth）和 join.ts 的 relayRoute / 补种 cookie 都要认它，net 不反向依赖 join。 */
export function isRelayUrl(url: string): boolean {
  const HOST_PATH = /\/h\/[A-Za-z0-9_-]{8,}(?:\/|$)/
  try { return HOST_PATH.test(new URL(url).pathname) } catch { return HOST_PATH.test(String(url)) }
}

/** health 回包算不算「这条入口能连」：非 2xx 不算；draining 不算；role 只认 primary / hybrid / local（老 Core 没有 role 字段） */
async function healthOk(r: Response): Promise<boolean> {
  if (!r.ok) return false
  const h = await r.json().catch(() => ({}))
  return h?.draining !== true && ['primary', 'hybrid', 'local', undefined].includes(h?.role)
}

export async function probeHealth(url: string): Promise<boolean> {
  const base = url.replace(/\/$/, '')
  const ac = new AbortController()
  let timedOut = false
  let to: ReturnType<typeof setTimeout> | undefined
  const timeout = new Promise<false>((r) => { to = setTimeout(() => { timedOut = true; ac.abort(); r(false) }, probeTimeoutMs(base)) })
  const go = async () => {
    const same = typeof location !== 'undefined' && location.origin === new URL(base).origin
    if (same) return healthOk(await fetch(base + '/v1/health', { cache: 'no-store', signal: ac.signal }))
    if (isRelayUrl(base)) {
      // undefined = 这次 cors 请求根本没读成（CORS 被拒 / 网络错 / 被扩展拦），回落 opaque；false = 读到了，按真实结果说话
      const read = await fetch(base + '/v1/health', { cache: 'no-store', signal: ac.signal }).then(healthOk, () => undefined)
      if (read !== undefined) return read
      if (timedOut) return false // 超时被 abort 的，重试一次 no-cors 也只是再等一轮，不留
    }
    const r = await fetch(base + '/v1/health', { cache: 'no-store', signal: ac.signal, mode: 'no-cors' as RequestMode })
    return r.type === 'opaque' || r.ok
  }
  try { return await Promise.race([go(), timeout]) } catch { return false } finally { clearTimeout(to) }
}

const TICK_MS = 250

export class Liveness {
  private lastRx = 0
  private lastPing = 0
  private pingAt = 0
  private waitFrom = 0 // 等回音从什么时候算：平常就是 pingAt，等的时候被挂起过就从醒来那一刻重新算
  private waitMs = 0
  private lastTick = 0
  private rtt = 0 // 回音时延的滑动平均（ping 发出到下一帧入站）
  private timer?: number
  private active = new Map<string, number>() // 进行中的回复：session_id（或还没回 res 的 'req:<id>'）→ 开始时间

  constructor(private sendPing: () => void, private onDead: () => void, private now: () => number = () => Date.now()) {}

  start() {
    this.stop()
    this.lastRx = this.lastPing = this.lastTick = this.now()
    this.pingAt = 0
    this.timer = window.setInterval(() => this.tick(), TICK_MS)
  }

  stop() { clearInterval(this.timer); this.timer = undefined }

  /** 每收到一帧调用；带上解析后的帧，用来跟踪回复是否进行中 */
  rx(f?: any) {
    const t = this.now()
    if (this.pingAt) { const d = Math.max(0, t - this.pingAt); this.rtt = this.rtt ? (this.rtt * 7 + d) / 8 : d }
    this.lastRx = t
    this.pingAt = 0
    if (f?.type === 'event' && f.event === 'delta.turn_done') this.active.delete(f.payload?.session_id ?? '')
  }

  /** 发出 chat.stream / chat.option.select 时用请求 id 登记；res 回来后换成 session_id（turn_done 按它清掉） */
  turnStarted(key: string) { this.active.set(key, this.now()) }
  turnEnded(key: string) { this.active.delete(key) }
  /** 有回复在进行（换入口要等它结束） */
  busy() { return this.active.size > 0 }
  /** 多久没收到任何帧了（ms） */
  sinceRx() { return this.now() - this.lastRx }

  /** 立刻探一下（回到前台、网络变化时）：pongTimeoutMs 内没回应就判死重连 */
  probe() { this.ping(true) }

  private ping(urgent: boolean) {
    this.lastPing = this.pingAt = this.waitFrom = this.now()
    const floor = urgent ? NET.pongTimeoutMs : NET.idlePongTimeoutMs
    this.waitMs = Math.min(Math.max(floor, this.rtt * 4), Math.max(floor, NET.maxPongTimeoutMs))
    this.sendPing()
  }

  /** 每 250 ms 一拍（定时器调；单测直接调） */
  tick() {
    const now = this.now()
    const woke = now - this.lastTick - TICK_MS >= NET.suspendGapMs
    this.lastTick = now
    if (this.pingAt) {
      if (woke) this.waitFrom = this.lastPing = now // 这次 ping 的等待从醒来算起
      else if (now - this.waitFrom > this.waitMs) { this.stop(); this.onDead() }
      return
    }
    for (const [k, t] of this.active) if (now - t > 600_000) this.active.delete(k) // 丢了 turn_done 的兜底
    if (woke || (this.active.size > 0 && now - this.lastRx >= NET.stallMs)) this.ping(true)
    else if (now - this.lastPing >= NET.idlePingMs) this.ping(false)
  }
}

/** 握手的协议版本（proto/CONTRACT.md「协议版本」）：Core 不认识的大改动才加 1；端能连的最低 Core 协议是 MIN_CORE_PROTO */
export const PROTO = 1
export const MIN_CORE_PROTO = 0
/** 哪一端该升级：Core 回 client_too_old → 'client'；Core 的 hello_ok.proto（老 Core 不带算 0）低于端能连的最低版本 → 'core'；能连 → undefined */
export function protoIssue(o: { errorCode?: string; coreProto?: unknown; minCore?: number }): 'client' | 'core' | undefined {
  if (o.errorCode === 'client_too_old') return 'client'
  if (o.errorCode !== undefined) return undefined
  const p = typeof o.coreProto === 'number' ? o.coreProto : 0
  return p < (o.minCore ?? MIN_CORE_PROTO) ? 'core' : undefined
}
/** 连着时断开要不要记成这条入口坏了一次：Core 先说了 bye（重启 / 停服）不记；重连后 hello_ok.started_at 和断开前不同（Core 重启过，没来得及说 bye）也不记 */
export const dropCountsAgainstRoute = (bye: boolean, before?: number, after?: number) =>
  !bye && !(typeof before === 'number' && typeof after === 'number' && before !== after)

/** 换路断开后可以在新连接上补发一次的请求：只读（*.list / *.get / chat.history / core.status）和幂等写（node.register 是 upsert；chat.mark_seen 已读指针只前进不后退；
 *  onboarding.state 带 answer 时是「这一屏答过了」的幂等记录：同一屏重复写不报错、不加第二遍、不发第二个事件，见 proto/CONTRACT.md「首次打开引导」）。
 *  其余写类（chat.stream、创建 / 删除 / 审批…）绝不自动重发：第一次可能已经到了 Core，重发会做两遍，交给调用方按结果对账 */
const RESEND_SAFE = new Set(['chat.history', 'chat.stream.snapshot', 'chat.unread_count', 'core.status', 'background.status', 'node.register', 'chat.mark_seen', 'onboarding.state'])
export const resendSafe = (method: string) => method.endsWith('.list') || method.endsWith('.get') || RESEND_SAFE.has(method)

/** Core 回的三个「可以稍后重试」的错误码（proto/CONTRACT.md 通用错误，M58）：方法超时、回包过大、连接 / 方法过载。端上显示现有的通用「等了太久没有回应，再试一次」，不新写文案 */
export const RETRY_LATER_CODES = new Set(['timeout', 'too_large', 'overloaded'])
const READ_ONLY = new Set(['chat.history', 'chat.stream.snapshot', 'chat.unread_count', 'core.status', 'background.status'])
/** 纯读请求：这三个码来了自动重试一次（带退避）；写类绝不自动重试（第一次可能已经做了一半） */
export const isReadMethod = (method: string) => method.endsWith('.list') || method.endsWith('.get') || READ_ONLY.has(method)
export const RETRY_LATER_BACKOFF_MS = 800
