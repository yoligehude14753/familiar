// 第二条加密连接（X41，Android net/BulkConn.kt 同一套规则）：页面只连着中继（或国内明文入口）、没有 https / 局域网直连入口时，大文件（≥ bulk_min_mb）
// 不占聊天那条 Noise 连接：聊天连接上 bulk.ticket 取一张票（60 秒、只能用一次、绑身份和设备）→ 再开一条 Noise WebSocket（中继地址带 ?kind=bulk，
// 中继按「传输连接」单独计数）→ hello {mode:"bulk", ticket, node_id} → Core 回 hello_ok{mode:"bulk"} 后只走隧道流，不推事件、不收请求。
// 按需开：页面桥（lib/tunnel.ts installTunnelBridge）收到 X-Pam-Bulk: conn 的请求时才开；没有在途流且空闲 60 s 就关（Core 的 bulk.idle_s 同为 60 s）；
// 断了在途的流失败，上传 / 下载的续传会话按偏移接着传，下一次请求取新票重连。取不到票（旧 Core）、连不上：bulkTunnel() 返回 null，退回聊天隧道。
import type { NoiseSocket } from './noise'
import type { Tunnel } from './tunnel'

export const BULK_IDLE_MS = 60_000
const HELLO_TIMEOUT_MS = 15_000

export interface BulkTarget {
  /** 聊天连接用的 Noise 地址（ws(s)://…/v1/noise） */
  url: string
  nodeId: string
  open: (url: string) => NoiseSocket
  mk: (sock: NoiseSocket) => Tunnel
  /** 在聊天连接上取票；Core 没有这个方法时抛 {code:'unknown_method'} */
  ticket: () => Promise<string>
}

interface Live { sock: NoiseSocket; tunnel: Tunnel; lastUse: number; dead: boolean }

let target: BulkTarget | null = null
let live: Live | null = null
let pending: Promise<Tunnel | null> | null = null
let unsupported = false
let sweeper: ReturnType<typeof setInterval> | null = null
let idleMs = BULK_IDLE_MS
let opened = 0

/** 中继地址（<relay>/h/<host_id>/v1/noise）加 ?kind=bulk：中继把它按「传输连接」计数，不占聊天那 64 个名额；其他入口不用 */
export function bulkUrl(u: string): string {
  return /\/h\/[a-z2-7]{16}\//.test(u) && !u.includes('kind=') ? u + (u.includes('?') ? '&' : '?') + 'kind=bulk' : u
}

/** 聊天连接建好 / 断开时调：换了连接就关掉旧的第二条（它的票据和令牌是旧连接的），旧 Core 的「不支持」记号也清掉 */
export function bindBulk(t: BulkTarget | null) {
  target = t; unsupported = false
  closeLive('rebind')
}

export const bulkOpened = () => opened
export const bulkIsOpen = () => !!live && !live.dead
/** 测试用：空闲多久关 */
export function setBulkIdleMs(ms: number) { idleMs = ms }

/** 要用第二条连接：开着就复用；没开就取票、连接、握手；开不了返回 null（调用方退回聊天隧道）。并发调用共用同一次握手 */
export function bulkTunnel(): Promise<Tunnel | null> {
  if (live && !live.dead) return Promise.resolve(live.tunnel)
  if (pending) return pending
  const t = target
  if (!t || unsupported) return Promise.resolve(null)
  pending = connect(t).finally(() => { pending = null })
  return pending
}

/** 这次请求用过 / 用完了：重新计空闲时间 */
export function touchBulk(t: Tunnel | null) { if (live && live.tunnel === t) live.lastUse = Date.now() }

async function connect(t: BulkTarget): Promise<Tunnel | null> {
  let ticket: string
  try { ticket = await t.ticket() } catch (e) {
    if ((e as { code?: string })?.code === 'unknown_method') unsupported = true // 旧 Core：这条聊天连接上不再试
    console.warn('[pam] Transfer ticket unavailable, using chat connection:', (e as { code?: string })?.code ?? e)
    return null
  }
  if (target !== t) return null // 取票期间聊天连接换了
  return new Promise<Tunnel | null>((resolve) => {
    let sock: NoiseSocket
    try { sock = t.open(bulkUrl(t.url)) } catch { resolve(null); return }
    const tunnel = t.mk(sock)
    const l: Live = { sock, tunnel, lastUse: Date.now(), dead: false }
    let settled = false
    const settle = (ok: boolean) => { if (settled) return; settled = true; clearTimeout(timer); resolve(ok ? tunnel : null) }
    const gone = () => {
      settle(false)
      if (l.dead) return
      l.dead = true
      tunnel.fail() // 在途的流失败：上传按偏移续、下载按已收字节续，下一次请求取新票重连
      if (live === l) live = null
    }
    const timer = setTimeout(() => { try { sock.close(1000) } catch { /* 已关 */ } gone() }, HELLO_TIMEOUT_MS)
    sock.onopen = () => sock.send(JSON.stringify({ type: 'hello', mode: 'bulk', ticket, node_id: t.nodeId }))
    sock.onmessage = (m) => {
      let f: { type?: string; error?: { code?: string } }
      try { f = JSON.parse(m.data) } catch { return }
      if (f.type === 'hello_ok' && !settled) { live = l; opened++; startSweeper(); settle(true) }
      else if (f.type === 'error') { console.warn('[pam] Transfer connection rejected:', f.error?.code); try { sock.close(1000) } catch { /* 已关 */ } gone() }
    }
    sock.onclose = gone
    sock.onerror = () => { /* 随后 onclose */ }
  })
}

function closeLive(why: string) {
  const l = live
  live = null
  if (!l) return
  l.dead = true
  l.tunnel.fail()
  try { l.sock.close(1000) } catch { /* 已关 */ }
  void why
}

/** 空闲检查：没有在途流、超过 idleMs 没用过就关（导出给测试） */
export function sweepBulk(now = Date.now()) {
  const l = live
  if (!l) return
  if (l.tunnel.active > 0) { l.lastUse = now; return }
  if (now - l.lastUse >= idleMs) closeLive('idle')
}

function startSweeper() {
  if (sweeper) return
  sweeper = setInterval(() => sweepBulk(), 5000)
  ;(sweeper as { unref?: () => void }).unref?.()
}
