// 扫码加入 / 粘贴加入链接（proto/CONTRACT.md「扫码加入」）：两种写法同一个载荷 <base64url(JSON)>：
//   familiar://join#<b64u>（桌面端深链）与 https://<入口>#join=<b64u>（H5 直接打开，Core 的 devices.pairing.create 回 web_link）。
// JSON = {v:1, t:配对令牌, r:[{url, kind}] 名册, k:core_pub, h:host_id, s?:算力链接（可选）}，与 Android net/JoinLink.kt 同一格式。
// joinWithLink 只按链接里的名册去连（不混别的入口），Noise 钉 k，hello 带 pairing_token，hello_ok.auth 存成会话；
// WP-2（§3.1 可选 share_code）：载荷带 s 时，配对成功就把这条算力链接放进**既有的**待兑换队列（shareCode.stashPendingCode），
// 由 Core 就绪后的「接受算力分享」确认框接上——全链路只输入一次链接，不再让用户手贴第二条；壳里同时写一次壳那份暂存（跨源唯一通道）。
// H5 拿到 device_secret 后立刻静默种一次 POST /v1/auth/device 的 HttpOnly cookie（清缓存后靠它自愈）；
// 经中继加入成功时中继自己没有这个接口，改由名册里探路真通了的第一条非中继入口补种（绝不在中继 URL 上 POST，也不对着探不通的局域网 IP 干等）。
import { sha256 } from '@noble/hashes/sha2.js'
import { base32 } from './bytes'
import { customEntry, isNative, isNativeTransportShell, loadSession, nativePost, nodeId, persistSession, shellCan, type StoredSession } from './bridge'
import { nativeAuthJoin } from './transport/nativeTransport'
import { saveDeviceSecret } from './deviceSecret'
import { deviceFamily, displayName, plantDeviceCookie, platform } from './client'
import { helloTimeoutFor, isRelayUrl, pickRoute, probeHealth, routeTier } from './net'
import { NoiseSocket, b64u } from './noise'
import { findCode, stashPendingCode } from './shareCode'
import type { ClaimSocket } from './ownMachine'
import type { LoginResult } from './types'

// scheme 由变体决定（日常版 familiar、治理版 familiar-gov，配置档 profiles/ 单一来源，Core 按自己变体生成链接）；网页只管粘贴 / 外壳转来的文本，内容靠令牌 + core_pub 钉住，所以不认死某一个 scheme。
// join 后面可带一个 /：Windows 外壳把 <scheme>://join#… 规范成 <scheme>://join/#…（windows/src/deep-link.ts），粘贴来的也可能是这种。
// 第 2 组是「地址 + #join=」的写法：https://<入口>#join=<b64u>（Core devices.pairing.create 的 web_link，中继地址 <relay>/h/<host_id>#join= 也走这条），
// 以及 Windows 壳把自家 scheme 的链接交给包内分流页时拼出来的 app://familiar/index.html#join=<b64u>（windows/src/entry.ts joinLoadUrl，
// 和 takeHashJoinLink 拼的是同一个形状）——不认 app:// 的话，壳里点开加入链接等于没反应。
const RE = /(?<![a-z0-9+.])[a-z][a-z0-9+.-]{1,31}:\/\/join\/?#([A-Za-z0-9_-]+=*)|(?:https?|app):\/\/[^\s<>"'#]+#join=([A-Za-z0-9_-]+=*)/i
/** 正则里命中的载荷（第 1 组深链，第 2 组 https） */
const payload = (m: RegExpExecArray) => m[1] ?? m[2]

export type JoinInfo = { token: string; roster: { url: string; kind?: string }[]; corePub: string; hostId: string
  /** 载荷里的可选 `s`（算力链接）：机主自己那条算力，配对成功后自动挂上。缺 s 时行为与以前完全一致 */
  shareCode?: string }

/** 从一段文字里找出链接（整条或夹在消息里） */
export const findJoinLink = (text: string | null | undefined) => (text ? RE.exec(text)?.[0] ?? null : null)

/** 当前地址的 origin（app: 这类自定义 scheme 在个别环境里 location.origin 是 "null"：那时按 protocol + host 拼，形状照样是 app://familiar/…） */
function originOf(): string {
  return location.origin && location.origin !== 'null' ? location.origin : location.protocol + '//' + location.host
}

/** 擦掉地址栏里的这一段：只留 pathname + 这些查询参数（replaceState 不新增历史记录，hash 一并没了）。
 *  壳里没有 history 时擦不掉也照常往下走 —— 别让「擦不干净」把链接处理本身挡住 */
function eraseAddress(search: string) {
  try { history.replaceState(null, '', location.pathname + search) } catch { /* 壳里没有 history：擦不掉也照常处理 */ }
}

/** 地址栏里的 `#join=<b64u>`（H5 扫码打开 /h/<host_id>#join=…，壳里是 app://familiar/index.html#join=…）或 `?join=<b64u>`：
 *  取出完整链接并当场把这一段擦掉，别让令牌留在地址栏、历史和后端日志里。
 *  返回 null = 这个地址没有加入链接。整段擦除（replaceState 只换到 pathname + search，hash 一并没了）。
 *  先看 hash（各端生成的就是这个形状），hash 里没有才看查询串（手抄地址 / 代理把 # 写成 ? 的兜底），擦的时候只去掉 join 这一个参数。 */
export function takeHashJoinLink(): string | null {
  if (typeof location === 'undefined') return null
  const m = /[#&]join=([A-Za-z0-9_-]+=*)/.exec(location.hash || '')
  if (m) {
    const link = originOf() + location.pathname + '#join=' + m[1]
    eraseAddress(location.search || '')
    return link
  }
  const q = new URLSearchParams(location.search || '')
  const tok = q.get('join')
  if (!tok || !/^[A-Za-z0-9_-]+=*$/.test(tok)) return null
  const link = originOf() + location.pathname + '#join=' + tok
  q.delete('join')
  const rest = q.toString()
  eraseAddress(rest ? '?' + rest : '')
  return link
}

/** 地址栏里的团队邀请（`familiar://invite#<token>` 由壳 / H5 转给网页时是 app://familiar/index.html#invite=<token>，
 *  也可能是 `?invite=<token>`）：**只取出、不兑换**，同样当场擦掉地址栏。
 *  无团队版（VITE_GROUP=0）拿它画「这个 Familiar 版本没有团队功能」那一页（components/NoGroupJoin.tsx）；
 *  有团队版不走这条启动分支（`member.join` 的兑换口在 pages/JoinTeam.tsx），这里返回 null 表示地址里没有 invite。
 *  与 #join= 同一个形状约定：令牌只从地址栏读一次，擦不干净也不挡住后续处理。 */
export function takeInviteLink(): string | null {
  if (typeof location === 'undefined') return null
  const m = /[#&]invite=([A-Za-z0-9_-]+=*)/.exec(location.hash || '')
  if (m) {
    const link = originOf() + location.pathname + '#invite=' + m[1]
    eraseAddress(location.search || '')
    return link
  }
  const q = new URLSearchParams(location.search || '')
  const tok = q.get('invite')
  if (!tok || !/^[A-Za-z0-9_-]+=*$/.test(tok)) return null
  const link = originOf() + location.pathname + '#invite=' + tok
  q.delete('invite')
  const rest = q.toString()
  eraseAddress(rest ? '?' + rest : '')
  return link
}

// ---- 地址栏加入链接：一次只发起一次 + 每次 hash 变化都消费（P1 热启动）----
// 窗口已经停在首屏时再点 familiar://join#…：Windows 壳（windows/src/main.ts receiveLink → entry.joinLoadUrl）给的是
// app://familiar/index.html#join=…，同路径、只换 hash → 文档不重载，模块顶层那一次 takeHashJoinLink() 早就跑过了，
// 以前页面完全没反应、令牌还留在地址栏。所以每次 hash 变化都要擦掉 hash 再走同一套兑换；而一条链接只能发起一次：
// 令牌被 Core 用掉之后再兑只会得到「过期 / 已用」，把一次成功误报成失败（StrictMode 双跑、hashchange 连发同理）。
// 闸的语义（别扩读成「这个页面只许加入一次」）：**只防同一次加入重入**，不阻止换会话之后的新加入。
//   挡的是：同一条一次性令牌被兑第二遍（StrictMode 双跑、hashchange 连发、壳里同路径只换 hash 的二次加载），
//   Core 已经把码用掉 → 回来「过期 / 已用」，把一次成功误报成失败。
//   不挡的是：加入成功后用户点「换个地址」回到首屏（FIRSTOPEN_EVENT 清会话）、或者这个 SPA 里会话被清掉之后
//   再点一条新的 #join= —— 那是另一次加入、另一个令牌，必须能兑。所以清会话那处要调 resetJoinGate()；
//   不调的话 joinedOnce 会跟着整个 SPA 生命周期不放，watchHashJoin 先擦 hash 再被 joinBlocked() 静默丢掉（agy 终审 P2）。
let joiningNow = false
let joinedOnce = false
/** 每次 resetJoinGate 进一格：上一格发起的那次兑换晚到的 endJoin 不许把新一格的闸重新关上 */
let gateRound = 0
/** 加入进行中 / 已经成功过：这时候再来一条不重复发起 */
export const joinBlocked = (): boolean => joiningNow || joinedOnce
/** 占住闸：返回这一轮加入的 r，已经在进行中或已经成功过返回 -1（调用方据此不发起这次兑换）。
 *  调用方必须把 r 原样交给 [endJoin]——共享变量记不住「谁发起的」：旧加入 A 在 reset 之后、新加入 B 已经发起时 settle，
 *  只看共享变量会误判成 B 的轮次（agy 终审 P2） */
export function beginJoin(): number {
  if (joiningNow || joinedOnce) return -1
  joiningNow = true
  return gateRound
}
/** 这一轮加入还算数吗（main.tsx 的 UI 回调据此丢弃 reset 之后才回来的旧结果） */
export const joinRoundActive = (r: number): boolean => r >= 0 && r === gateRound
/** 加入被调用方取消（会话已清空 / 换了一轮）：不落存储、不改 UI，调用方忽略即可 */
export class JoinCancelled extends Error {}

/** 放闸：ok=true 记成「已经加入成功」，之后不再发起；失败放行——用户可能真换了一条新链接贴进来。
 *  跨了 resetJoinGate（会话已被清空）才回来的那次兑换不算数（r 对不上当前轮）：它的成败属于上一个会话 */
export function endJoin(ok: boolean, r: number): void {
  if (r < 0 || r !== gateRound) return
  joiningNow = false
  if (ok) joinedOnce = true
}
/** 把闸拨回初始：会话被清空 / 回到首屏（main.tsx 处理 FIRSTOPEN_EVENT 那处，清 clearSession 的同时）调用。
 *  闸只管一次加入的重入（见上面「闸的语义」），换会话之后的 #join= 是一条新链接，得能再兑一遍。
 *  单测也用它在一个进程里跑多条用例。 */
export function resetJoinGate(): void { gateRound++; joiningNow = false; joinedOnce = false }

/** 每次 hash 变化都消费一次 `#join=`：先擦掉 hash（令牌不进地址栏历史、不进后端日志），再交给 redeem 兑换。
 *  闸关着（进行中 / 已成功）时只擦不兑。挂上监听时先补一次——模块加载完到 effect 挂上之间写进 hash 的那一下也算。
 *  返回取消订阅的函数。 */
export function watchHashJoin(redeem: (link: string) => void): () => void {
  const w = (globalThis as { window?: { addEventListener?: unknown; removeEventListener?: unknown } }).window
  const add = w?.addEventListener as ((t: string, f: () => void) => void) | undefined
  const del = w?.removeEventListener as ((t: string, f: () => void) => void) | undefined
  if (typeof add !== 'function') return () => {}
  const onChange = () => {
    const link = takeHashJoinLink()
    if (!link || joinBlocked()) return
    redeem(link)
  }
  add.call(w, 'hashchange', onChange)
  onChange()
  return () => { if (typeof del === 'function') del.call(w, 'hashchange', onChange) }
}

/** 「使用朋友分享的算力」的输入框收到这段文字该怎么处理（P2-2 术语铁律：设备加入链接只给自己用）：
 *  'device-join-link' 贴的是设备加入链接——照它加会把这台设备挂到对方账号，而不是拿到算力，所以不执行加入、给纠偏提示；
 *  'other' 照常交给下面的分流（口令 / 入口地址 / 认不出来）。 */
export const shareEntry = (text: string | null | undefined): 'device-join-link' | 'other' => findJoinLink(text) ? 'device-join-link' : 'other'

export function parseJoinLink(link: string | null | undefined): JoinInfo | null {
  const m = link ? RE.exec(link) : null
  if (!m) return null
  try {
    const o = JSON.parse(new TextDecoder().decode(b64u(payload(m).replace(/=+$/, ''))))
    if (o?.v !== 1 || typeof o.t !== 'string' || !o.t || typeof o.k !== 'string' || b64u(o.k).length !== 32) return null
    const roster = (Array.isArray(o.r) ? o.r : []).filter((r: any) => typeof r?.url === 'string' && r.url)
      .map((r: any) => ({ url: String(r.url).replace(/\/$/, ''), ...(typeof r.kind === 'string' ? { kind: r.kind } : {}) }))
    if (!roster.length) return null
    // s 可以是算式原文（FAMILIAR-XXXX-…）也可以是整条 /s#… 链接：一律走 shareCode.findCode 归一（输入宽容、输出规范）
    const s = typeof o.s === 'string' ? findCode(o.s) : null
    return { token: o.t, roster, corePub: o.k, hostId: typeof o.h === 'string' ? o.h : '', ...(s ? { shareCode: s } : {}) }
  } catch { return null }
}

const USED_KEY = 'pam.join.used'
const usedList = (): string[] => { try { return JSON.parse(localStorage.getItem(USED_KEY) || '[]') } catch { return [] } }
/** 这条链接这台设备已经成功加入过（一条链接只能用一次，再贴同一条会被拒）：只记链接里的令牌段，不记名册和公钥；只用来让提示说「已经用过」而不是笼统的「无效或过期」 */
export function joinUsed(link: string): boolean {
  const j = parseJoinLink(link)
  return !!j && usedList().includes(j.token)
}
function markJoinUsed(token: string) {
  try { localStorage.setItem(USED_KEY, JSON.stringify([token, ...usedList().filter((x) => x !== token)].slice(0, 20))) } catch { /* 存不上就算了 */ }
}

/** 唯一的终态白名单（proto/CONTRACT.md「登录」「扫码加入」那 5 个，全端同一份）：Core 已经给这次加入定了性，
 *  换名册里的下一条地址、重试同一条链接都是同一句答复，得用户先做点什么。
 *  unauthorized 令牌错 / 过期 / 用过；node_taken 这个设备标识还在目标 Familiar 上登录着（旧登录 / 旧版 App 还占着，P0-3 换标识才能进）；
 *  device_removed 这台设备已被那台 Familiar 移除；client_too_old 端太旧；wrong_core 这台设备加入的是另一台 Familiar。
 *  白名单之外一律不算终态（too_many、bad_request、将来 Core 新加的码、代理层塞进来的码）：那些只说明「这条入口这次不可用」，
 *  继续试下一条地址，全部试完再报错——同一局域网里第一条入口忙不该挡住第二条。 */
export const TERMINAL_JOIN_CODES = ['unauthorized', 'node_taken', 'device_removed', 'client_too_old', 'wrong_core'] as const
export type TerminalJoinCode = (typeof TERMINAL_JOIN_CODES)[number]

/** code 是给文案层 / 分支用的桶：
 *  unreachable 连不上 / 超时 / 公钥对不上（换下一条地址还有救）；
 *  rejected Core 回过话但没定性（令牌错 / 过期 / 用过 / too_many / bad_request / 将来新码）；
 *  node_taken / device_removed / client_too_old / wrong_core 各有专门文案。
 *  Core 下发的原始码另放在 coreCode 里：终态判定与「最具体的错误」都认它，不认这个桶。 */
export type JoinErrorCode = 'unreachable' | 'rejected' | 'node_taken' | 'device_removed' | 'client_too_old' | 'wrong_core'
/** 逐条线路的失败明细（JoinError.tried）：全部不通时界面照它一条条说清是哪条、为什么，而不是只甩一句「连不上」 */
export type JoinTried = { url: string; kind?: string; reason: string }
export class JoinError extends Error {
  /** coreCode：Core 原样下发的码，或按闭码还原出来的那个（没有就是 undefined）；全部试完时保留最具体的那个 */
  /** tried：名册里每条线路试到了哪一步（探路 / 握手 / 回话），给界面逐条诊断用 */
  constructor(public code: JoinErrorCode, public closeCode?: number, public coreCode?: string, public tried: JoinTried[] = []) { super(code) }
}
/** 这个失败是不是终态：只认白名单里的 Core 码（原始帧码优先，闭码还原出来的也算） */
export const terminalJoinCode = (e: unknown): TerminalJoinCode | null => {
  if (!(e instanceof JoinError)) return null
  for (const c of [e.coreCode, e.code]) {
    if (c && (TERMINAL_JOIN_CODES as readonly string[]).includes(c)) return c as TerminalJoinCode
  }
  return null
}
/** 终态：立刻停手，不再试名册里的下一条地址，也把真实码交给文案层 */
export const isTerminalJoin = (e: unknown): e is JoinError => terminalJoinCode(e) !== null
/** error 帧的 code → 文案桶 JoinErrorCode：4 个有专门文案的终态码原样保真，其余（unauthorized / too_many / bad_request / 新码）都算 'rejected'。
 *  原始码不丢，传进 JoinError.coreCode（见 tryOne）。 */
const joinFrameCode = (code: string): JoinErrorCode =>
  code === 'node_taken' || code === 'device_removed' || code === 'client_too_old' || code === 'wrong_core' ? code : 'rejected'
/** 闭码 → JoinErrorCode（错误帧没到时靠闭码认）：4426 client_too_old、4412 wrong_core、4401 归 rejected（unauthorized / device_removed 分不清，文案同一句） */
const joinCloseCode = (n: number): JoinErrorCode =>
  n === 4426 ? 'client_too_old' : n === 4412 ? 'wrong_core' : n === 4401 ? 'rejected' : 'unreachable'
/** 闭码 → Core 码（给了闭码但错误帧丢了时，至少按闭码还原终态）：4401 两种可能（unauthorized / device_removed）都算终态，按 unauthorized 记 */
const joinCloseCoreCode = (n: number): string | undefined =>
  n === 4426 ? 'client_too_old' : n === 4412 ? 'wrong_core' : n === 4401 ? 'unauthorized' : undefined

/** hello 发出后等 hello_ok 的上限。发出去之后 Core 可能已经把加入码作废了，这时放弃再重试只会得到「已用过」，所以比握手多等一会（Mac 原生层单条地址总共等 30 s） */
export const JOIN = { replyMs: 20_000 }
export type JoinSocketFactory = (url: string, pin: Uint8Array) => ClaimSocket

/** 一条地址：握手 + hello。Core 回错误帧 → 文案桶按 joinFrameCode（4 个专门文案的终态码保真），原始码放 coreCode：
 *  白名单里的（含 unauthorized）由调用方当终态停手，白名单外的（too_many / bad_request / 新码）只当这条入口不可用。
 *  连不上、超时、公钥对不上 → 'unreachable'（换下一条地址还有救）。
 *  握手阶段的上限按入口类型给（helloTimeoutFor：局域网 6 s，其余 20 s），和平时连 Core 同一套——原来写死 10 s，
 *  经中继 / Cloudflare 的第一次握手常要 10–20 s，第一次必超时、重试时通道已热才成功（Mac 冒烟 74 F4） */
function tryOne(base: string, j: JoinInfo, open: JoinSocketFactory, stillWanted?: () => boolean): Promise<{ host_id?: string; core_pub?: string; auth?: LoginResult }> {
  return new Promise((resolve, reject) => {
    let ws: ClaimSocket
    try { ws = open(base.replace(/^http/, 'ws') + '/v1/noise', b64u(j.corePub)) } catch { reject(new JoinError('unreachable')); return }
    let done = false
    const finish = (f: () => void) => { if (done) return; done = true; clearTimeout(timer); f(); try { ws.close() } catch { /* 已关 */ } }
    let timer = setTimeout(() => finish(() => reject(new JoinError('unreachable'))), helloTimeoutFor(base))
    ws.onopen = () => {
      if (done) return
      if (stillWanted && !stillWanted()) { finish(() => reject(new JoinCancelled('join superseded'))); return }
      clearTimeout(timer)
      timer = setTimeout(() => finish(() => reject(new JoinError('unreachable'))), JOIN.replyMs)
      ws.send(JSON.stringify({ type: 'hello', pairing_token: j.token, node_id: nodeId(), platform: platform(),
        display_name: displayName(), device_family: deviceFamily(), last_seq: 0, connection_role: 'control' }))
    }
    ws.onmessage = (m) => {
      let f: any
      try { f = JSON.parse(m.data) } catch { return }
      // 收到 hello_ok 后这张码可能已消耗，回包校验或写盘失败都不能再换线路兑换。
      if (f?.type === 'hello_ok') finish(() => resolve(f))
      // Core 的码原样带出（P0-2）：先处理错误帧，随后的 4401 闭码被 done 守卫挡住，不会覆盖成笼统的一条
      else if (f?.type === 'error') {
        const raw = String(f?.error?.code ?? f?.code ?? '')
        finish(() => reject(new JoinError(joinFrameCode(raw), undefined, raw || undefined)))
      }
    }
    ws.onclose = (e) => { const n = e?.code ?? 0; finish(() => reject(new JoinError(joinCloseCode(n), e?.code, joinCloseCoreCode(n)))) }
  })
}

// ---- 两阶段安全选路（P0-5）----
// 阶段 1：对名册里**全部**入口并发 GET <url>/v1/health（nets.probeHealth：LAN 3 s、公网 / https 8 s 上限），复用 net.ts 的
//         pickRoute / decideRoute 选一条（局域网优先、同档按代价、中继排最后）。这一阶段不碰 pairing_token，探多少次都不会烧掉一次性令牌。
// 阶段 2：只对**胜出**的那条线路做 Noise 握手 + 发出**唯一一次** hello(pairing_token)。两条线路同时发 hello 会互相冲废令牌
//         （Core 收下第一条就把码作废），所以顺延只在「非终态网络错」时发生：连不上 / 超时 / 公钥对不上。
// 探路一条都没通（老 Core 没 /v1/health、CORS 被挡、边界设备丢请求）时不拦着，退回按名册原序逐条试（等于旧行为），
// 只是把探路结果记进 tried 明细；真的全都不通，报错的 tried 里每条线路都有原因。

/** 中继入口的形态：<relay>/h/<host_id>（lib/ownMachine.ts relayEntry）。对中继打 POST /v1/auth/device 必然 404（它没有这个接口），跳过能省一次请求和一段延迟。
 *  实现在 net.ts（探路 probeHealth 也要认它，net 不反向依赖 join）；这里照旧对外导出，老调用方（pages/Devices.tsx 等）不用改。 */
export { isRelayUrl }

/** 这条线路是不是中继：kind 说了算；kind 没给（老 Core）就看 URL 形态 */
export const relayRoute = (r: { url: string; kind?: string }) => r.kind === 'relay' || isRelayUrl(r.url)

export type JoinProbe = (url: string) => Promise<boolean>
export type JoinOptions = {
  /** 阶段 1 的探路函数（默认 net.probeHealth）；注入 `() => Promise.resolve(false)` 等于「探路全不通」→ 退回按名册原序试 */
  probe?: JoinProbe
  /** 中继跳过 plantDeviceCookie（默认开；只有测试会关掉它看回归） */
  plantCookie?: boolean
  /** 每次要落存储前问一次：false = 这次加入已经作废（reset/换轮），不写 localStorage / IndexedDB / cookie */
  stillWanted?: () => boolean
  /** 设置页换主机时，选中的路线与会话一并提交。 */
  customEntry?: boolean
}

/** 探路这一步在 tried 里的原因码 */
export const PROBE_FAILED = 'health_unreachable'
export const NOT_TRIED = 'not_tried'

/** 名册里每条线路的诊断明细（按名册原序，界面照它逐条列） */
export function joinTried(e: unknown): JoinTried[] {
  return e instanceof JoinError ? e.tried : []
}

/** Contract v1: native transport owns the join handshake / credential exchange (transport.auth.join). */
async function joinWithNative(link: string, j: JoinInfo, opts: JoinOptions): Promise<StoredSession> {
  if (opts.stillWanted && !opts.stillWanted()) throw new JoinCancelled('join superseded')
  let ns
  try {
    ns = await nativeAuthJoin({ link, node_id: nodeId(), display_name: displayName(), platform: platform() })
  } catch (e) {
    const code = e && typeof e === 'object' && typeof (e as { code?: unknown }).code === 'string' ? String((e as { code: string }).code) : ''
    if (code === 'node_taken' || code === 'device_removed' || code === 'client_too_old' || code === 'wrong_core' || code === 'unauthorized') {
      throw new JoinError(joinFrameCode(code), undefined, code)
    }
    throw new JoinError('unreachable')
  }
  if (opts.stillWanted && !opts.stillWanted()) throw new JoinCancelled('join superseded')
  if ((ns.host_id && ns.host_id !== j.hostId) || (ns.core_pub && ns.core_pub !== j.corePub)) {
    throw new JoinError('wrong_core', undefined, undefined, j.roster.map((r) => ({ url: r.url, ...(r.kind ? { kind: r.kind } : {}), reason: 'wrong_core' })))
  }
  const auth: LoginResult = { ...ns, access_token: ns.access_token, expires_in: ns.expires_in ?? 0, owner_id: ns.owner_id ?? '', roster: ns.roster ?? [] } as LoginResult
  // Native owns refresh_token/device_secret: omit absent values instead of sending empty strings in session.save.
  if (!ns.refresh_token) delete (auth as { refresh_token?: string }).refresh_token
  if (!ns.device_secret) delete auth.device_secret
  const base = j.roster.find((r) => r.kind !== 'relay')?.url ?? j.roster[0]?.url ?? ns.base
  const s: StoredSession = { ...auth, base, node_id: ns.node_id || nodeId(), host_id: j.hostId, core_pub: j.corePub, saved_at: Date.now() }
  const withEntry = opts.customEntry || shellCan('custom_entry') || !!customEntry() || (!isNative() && !!(await loadSession()))
  if (withEntry) await persistSession(s, { url: s.base, host_id: j.hostId, core_pub: j.corePub, saved_at: s.saved_at })
  else await persistSession(s)
  markJoinUsed(j.token)
  if (j.shareCode) { stashPendingCode(j.shareCode); nativePost({ type: 'share.pending.set', code: j.shareCode }) }
  return s
}

/** 按名册顺序逐条试的老路径（探路全不通时的退路，也保留给只看名册顺序的调用方）。
 *  只有白名单里的码（unauthorized / node_taken / device_removed / client_too_old / wrong_core）才停——
 *  那是 Core 给这次加入定的性，换地址也不会变（P0-2）。别的码只说明这条入口不可用：Core 忙着（too_many）、参数不被这版 Core 认（bad_request）、
 *  代理层塞进来的码、将来新加的码，都继续试下一条地址（同一局域网里第一条入口忙不该挡住第二条）。open 只给测试注入假连接 */
export async function joinWithLink(link: string, open: JoinSocketFactory = (u, pin) => new NoiseSocket(u, pin), opts: JoinOptions = {}): Promise<StoredSession> {
  const j = parseJoinLink(link)
  if (!j) throw new JoinError('rejected')
  if (base32(sha256(b64u(j.corePub)).subarray(0, 10)) !== j.hostId) throw new JoinError('wrong_core')
  if (isNativeTransportShell()) return joinWithNative(link, j, opts)
  const probe = opts.probe ?? probeHealth
  /** 探路结果：true / false（undefined = 没探到，比如胜出后提前结束） */
  const probed = new Map<string, boolean>()
  /** 每条线路在阶段 2 的结果：URL → 原因码 */
  const reasons = new Map<string, string>()

  // 阶段 1：并发健康探路，不碰令牌。pickRoute 内部就是 decideRoute + RouteStats（档位：局域网 0、公网 1、中继 2）。
  const winner = await pickRoute(j.roster, async (url) => {
    let ok = false
    try { ok = await probe(url) } catch { ok = false }
    probed.set(url, ok)
    return ok
  }).catch(() => null)

  // 阶段 2 的顺序：胜出线路第一；其余按「探通的先于探不通的」再按档位（局域网 → 公网 → 中继），同档保持名册顺序。
  // 探路一条都没通：不动名册原序（老 Core 没有 /v1/health 时，探路失败不代表连不上）。
  const rest = j.roster.filter((r) => r !== winner)
  if (winner) {
    rest.sort((a, b) => (Number(probed.get(b.url) === true) - Number(probed.get(a.url) === true))
      || (routeTier(a.kind) - routeTier(b.kind)))
  }
  const order = winner ? [winner, ...rest] : j.roster
  const tried = (): JoinTried[] => j.roster.map((r) => ({
    url: r.url,
    ...(r.kind ? { kind: r.kind } : {}),
    reason: reasons.get(r.url) ?? (probed.get(r.url) === false ? PROBE_FAILED : NOT_TRIED),
  }))

  // 有人回过话但不在白名单里：比「连不上」具体，留着等全部试完再报（第一条有答复的优先，名册里越靠前越能代表真实原因）
  let refused: JoinError | null = null
  for (const r of order) {
    if (opts.stillWanted && !opts.stillWanted()) throw new JoinCancelled('join superseded')
    let reply
    try {
      reply = await tryOne(r.url, j, open, opts.stillWanted)
    } catch (e) {
      if (e instanceof JoinCancelled) throw e
      const je = e instanceof JoinError ? e : new JoinError('unreachable')
      reasons.set(r.url, je.coreCode ?? je.code)
      if (terminalJoinCode(je)) { je.tried = tried(); throw je }
      if (!refused && je.code !== 'unreachable') refused = je
      continue
    }

    if (opts.stillWanted && !opts.stillWanted()) throw new JoinCancelled('join superseded')
    const auth = reply.auth
    if (reply.host_id !== j.hostId || (reply.core_pub !== undefined && reply.core_pub !== j.corePub)
      || auth?.host_id !== j.hostId || auth.core_pub !== j.corePub) {
      reasons.set(r.url, 'wrong_core')
      throw new JoinError('wrong_core', undefined, undefined, tried())
    }
    if (typeof auth.access_token !== 'string' || !auth.access_token || typeof auth.refresh_token !== 'string' || !auth.refresh_token) {
      reasons.set(r.url, 'rejected')
      throw new JoinError('rejected', undefined, undefined, tried())
    }
    const s: StoredSession = { ...auth, base: r.url, node_id: nodeId(), saved_at: Date.now() }
    // 壳在换地址页隐藏原会话，深链也可能直接替换旧绑定。两种入口都只提交一次。
    const withEntry = opts.customEntry || shellCan('custom_entry') || !!customEntry() || (!isNative() && !!(await loadSession()))
    if (opts.stillWanted && !opts.stillWanted()) throw new JoinCancelled('join superseded')
    if (withEntry) {
      await persistSession(s, { url: s.base, host_id: j.hostId, core_pub: j.corePub, saved_at: s.saved_at })
    } else await persistSession(s)
    if (opts.stillWanted && !opts.stillWanted()) throw new JoinCancelled('join superseded')
    if (!withEntry) saveDeviceSecret(auth.device_secret) // 换机时由 bridge 与旧设备凭据一起处理。
    markJoinUsed(j.token)
    // §3.1：载荷自带算力链接（s）——配对成功就进既有待兑换队列，Core 就绪后「接受算力分享」框直接问，不用再贴第二条。
    // 壳里页面源和 Core 的页面不是同一个源（app://familiar → https://…），localStorage 不通，所以再写一次壳那份暂存（同 lib/shareCode 的唯一一套通道）。
    if (j.shareCode) { stashPendingCode(j.shareCode); nativePost({ type: 'share.pending.set', code: j.shareCode }) }
    // H5：这次给的 device_secret 立刻种进 HttpOnly cookie（pam_device），清缓存 / 7 天回收后能自己回来。
    // 中继没有 /v1/auth/device（打过去必 404，白等一个往返），所以：中继那条绝不 POST；
    // 经中继加入成功、而名册里还有别的入口时，拿**探路确实通了的第一条非中继入口**补种一次（P0）：
    //   cookie 是「这台设备自己回来」的唯一凭据，中继-only 的加入不补种就等于这次给了凭据却没人用（P2）；
    //   但跨网时名册里那条局域网 IP 通常根本不通——对着它 POST 既种不上（credentials:'same-origin' 跨域），
    //   又要等浏览器几十秒才放弃，把「已经加入成功」卡在这一步。探不通就不补种，加完立刻返回。
    // 非中继胜出的那条线路就是这次刚握过手的入口（老 Core 探路失败也不影响它通），照旧补种。
    if (opts.plantCookie !== false) {
      const plantAt = relayRoute(r) ? (j.roster.find((x) => !relayRoute(x) && probed.get(x.url) === true)?.url ?? '') : r.url
      if (plantAt) await plantDeviceCookie(plantAt, auth.device_secret)
    }
    return s
  }
  const err = refused ?? new JoinError('unreachable')
  err.tried = tried()
  throw err
}
