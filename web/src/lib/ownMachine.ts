// 用自己的机器当 Core：新机器只能经中继 <relay>/h/<host_id> 走 Noise 连，第一次登录用一次性 claim（proto/CONTRACT.md「一次性 owner claim」，
// claude/own-machine-claim 501bd58b）。流程：校验 host_id 和 core_pub 对得上 → 钉 core_pub 握手，msg3 的 hello 不带 access_token、改带 claim
// → hello_ok.auth 里拿令牌 → 存成会话（base = 中继地址，core_pub 当 pin，名册里中继排第一、出厂入口排最后）→ 清掉内存里的 claim。
// 之后 CoreClient 照常用 access_token 连（client.ts openSocket 按 session.core_pub 钉公钥）。

import { useEffect, useState } from 'react'
import type { CoreClient, ConnInfo } from './client'
import { sha256 } from '@noble/hashes/sha2.js'
import { nodeId, persistSession, SessionSaveError, type CustomEntry, type StoredSession } from './bridge'
import { BUILT_RELAY_URL, relayJoinToken, relayUrl, siteUrl } from './endpoints'
import { EDGE_CORE_URL, PUBLIC_CORE_URL, urlKind, deviceFamily, displayName, platform } from './client'
import { helloTimeoutFor } from './net'
import { installFailure } from './installFail'
import { isLoopbackUrl } from './modelRecovery'
import { t } from './i18n'
import { NoiseSocket, PIN_MISMATCH, b64u } from './noise'
import type { LoginResult } from './types'
import { base32 } from './bytes'
import { httpFetch } from './http'
import { markDataOp } from './dataOps'

export interface OnlineInfo { host_id: string; core_pub: string; relay_url: string; claim: string }

/** Core 明确拒绝、重试也没用的终态白名单（全端同一份：proto/CONTRACT.md「登录」、docs/reports/2026-12-09-fix-plan.md P0-2）：
 *  unauthorized claim 错 / 过期 / 用过（这里也含 device_removed 没等到错误帧的情况）；
 *  node_taken 这个设备标识已经登录着（旧登录 / 旧版 App 还占着）；device_removed 这台设备已被移除；
 *  client_too_old 端太旧；wrong_core 这台设备加入的是另一台 Familiar。
 *  白名单之外一律不算终态：too_many、代理层塞进来的码、将来新加的码只说明这一轮没成，还能再试（见 retryableClaim）。 */
export const TERMINAL_CLAIM_CODES = ['unauthorized', 'node_taken', 'device_removed', 'client_too_old', 'wrong_core'] as const
export type TerminalClaimCode = (typeof TERMINAL_CLAIM_CODES)[number]
/** bad_input 参数不全 / bad_request；host_mismatch host_id 和 core_pub 对不上；pin_mismatch 握手公钥不是 core_pub；
 *  timeout 限时没回 hello_ok；closed 没回就断了；bad_reply hello_ok 里没有令牌；其余是上面那组终态（保真传出，不折叠成 closed） */
export type ClaimErrorCode = 'bad_input' | 'host_mismatch' | 'pin_mismatch' | 'timeout' | 'closed' | 'bad_reply' | TerminalClaimCode
export class ClaimError extends Error { constructor(public code: ClaimErrorCode, public closeCode?: number) { super('claim_' + code) } }
/** 这个码在不在终态白名单里（终态判定的唯一依据） */
export const isTerminalClaimCode = (code: string): code is TerminalClaimCode =>
  (TERMINAL_CLAIM_CODES as readonly string[]).includes(code)
/** 是不是终态（重试同一个 claim 只会得到同一句）：只认白名单，任何别的码都不算终态 */
export const isTerminalClaim = (e: unknown): e is ClaimError => e instanceof ClaimError && isTerminalClaimCode(e.code)
/** 本端就能判死、不必重试的码（不是 Core 给这次登录的定性；bad_request 也算在这里：它被 claimFrameCode 折成 bad_input，
 *  同一份 hello 再发一次结果不变） */
const LOCAL_CLAIM_CODES = ['bad_input', 'host_mismatch', 'pin_mismatch'] as const
/** adopt 的 60 秒重试窗口里该不该再来一次：唯一的否决项是上面的白名单（Core 已经定性）。
 *  白名单之外的码（too_many、代理层塞进来的、将来新加的）一律当「这一轮没成」再试一次；
 *  本端的参数 / 握手错误（LOCAL_CLAIM_CODES）不是 Core 的答复，同一份参数重试结果不变，立刻结束。 */
export const retryableClaim = (e: unknown): boolean =>
  e instanceof ClaimError && !isTerminalClaimCode(e.code) && !(LOCAL_CLAIM_CODES as readonly string[]).includes(e.code)
/** error 帧的 code → ClaimErrorCode：终态码原样保真；bad_request 归到 bad_input（本端 hello 参数不全，同一份参数重试不变）；
 *  不认识的按 closed（白名单之外，还能重试一次） */
const claimFrameCode = (code: string): ClaimErrorCode => code === 'bad_request' ? 'bad_input'
  : (TERMINAL_CLAIM_CODES as readonly string[]).includes(code) ? code as TerminalClaimCode : 'closed'
/** 闭码 → ClaimErrorCode（错误帧没到、只有闭码时靠它认）：4426 client_too_old、4412 wrong_core、4401 unauthorized /
 *  device_removed（没错误帧时分不清，按登录失效算）、4400 bad_input（第一帧不是 hello / last_seq 不对） */
const claimCloseCode = (n: number): ClaimErrorCode =>
  n === 4426 ? 'client_too_old' : n === 4412 ? 'wrong_core' : n === 4401 ? 'unauthorized' : n === 4400 ? 'bad_input' : 'closed'

/** 测试注入用：和 NoiseSocket 同形状的最小接口 */
export interface ClaimSocket {
  onopen: (() => void) | null; onmessage: ((m: { data: string }) => void) | null; onclose: ((e: { code: number }) => void) | null
  send(s: string): void; close(code?: number): void
}
export type SocketFactory = (url: string, pin: Uint8Array) => ClaimSocket

/** host_id = base32(sha256(core_pub)[:10]) 小写（同 core/src/pam/identity/keys.py）。WebCrypto 只在安全上下文有，没有时退回 noble */
export async function hostIdOf(corePub: string): Promise<string> {
  const pub = b64u(corePub)
  if (pub.length !== 32) throw new ClaimError('bad_input')
  const subtle = (globalThis as any).crypto?.subtle as SubtleCrypto | undefined
  const d = subtle ? new Uint8Array(await subtle.digest('SHA-256', pub)) : sha256(pub)
  return base32(d.subarray(0, 10))
}

export async function verifyHostId(hostId: string, corePub: string): Promise<void> {
  let want: string
  try { want = await hostIdOf(corePub) } catch { throw new ClaimError('bad_input') }
  if (hostId !== want) throw new ClaimError('host_mismatch')
}

/** 加入码 / 等上线 / 第一次登录失败时给人看的说明：按真实原因说，不笼统说「检查网络」。
 *  每个终态码一句能照着做的话（P0-2）；只有真·瞬态（timeout / closed / bad_reply）才让人重试网络。 */
export function setupErrorText(e: unknown): string {
  if (e instanceof SessionSaveError) return e.message
  if (e instanceof ClaimError) {
    if (e.code === 'unauthorized') return t('Agent Computer 已上线，但一次性登录凭据不对或已用过。请重新生成并运行安装命令。')
    if (e.code === 'node_taken') return t('这台电脑的旧登录还占着这台 Familiar，点「换一个设备标识重试」')
    if (e.code === 'device_removed') return t('这台设备已经被那台 Familiar 移除了，换不回原来的登录。请在已登录的设备上重新添加这台设备。')
    if (e.code === 'client_too_old') return t('这个 App 版本太旧，连不上现在的 Familiar。先把 App 升级到最新版，再重新生成安装命令。')
    if (e.code === 'wrong_core') return t('这台设备已经加入了另一台 Familiar。先在那一台上把它移除，再重新生成安装命令。')
    if (e.code === 'host_mismatch' || e.code === 'pin_mismatch') return t('连接的 Agent Computer 和刚装好的那台对不上，未登录。请重新生成安装命令再试。')
    if (e.code === 'bad_input') return t('丢了这次安装的一次性登录凭据（可能换了浏览器或标签页）。重新生成安装命令再试。')
    if (e.code === 'timeout') return t('Agent Computer 已上线，但登录超时。请检查网络后重试。')
    if (e.code === 'closed') return t('登录时连接中断，请重新连接 Agent Computer。')
    return t('Agent Computer 已上线，但登录失败。请检查 Agent Computer 的网络后重试。')
  }
  const m = (e as Error)?.message ?? ''
  if (m === 'rate_limited') return t('请求太频繁，过一分钟再试')
  if (m.startsWith('join')) return t('拿不到加入码，检查网络后重试')
  return t('请检查网络连接后重试。')
}

export const relayEntry = (relayUrl: string, hostId: string) => `${relayUrl.replace(/\/+$/, '')}/h/${hostId}`

const FACTORY = [PUBLIC_CORE_URL, EDGE_CORE_URL]
type RosterItem = LoginResult['roster'][number]
/** 名册：中继入口排第一（kind relay），其余按原 priority，出厂入口（PUBLIC / EDGE）挪到最后；去尾斜杠去重，priority 重新从 0 编 */
export function orderRoster(entry: string, coreId: string, roster: RosterItem[]): RosterItem[] {
  const norm = (u: string) => u.replace(/\/+$/, '')
  const rest = [...roster].sort((a, b) => a.priority - b.priority).map((r) => ({ ...r, url: norm(r.url) }))
  const seen = new Set<string>([entry])
  const pick = (f: (r: RosterItem) => boolean) => rest.filter((r) => f(r) && !seen.has(r.url) && seen.add(r.url))
  const head: RosterItem = { core_id: rest.find((r) => r.url === entry)?.core_id ?? coreId, url: entry, priority: 0, kind: 'relay' }
  const others = pick((r) => !FACTORY.includes(r.url)), factory = pick((r) => FACTORY.includes(r.url))
  return [head, ...others, ...factory].map((r, i) => ({ ...r, priority: i }))
}

/** 新机器第一次登录：会话和入口一起保存，确认后才发布新主机。保存失败不重兑一次性 claim。 */
export async function claimLogin(online: OnlineInfo, opts: { socket?: SocketFactory; timeoutMs?: number; signal?: AbortSignal } = {}): Promise<CustomEntry> {
  if (opts.signal?.aborted) throw new DOMException('Aborted', 'AbortError')
  const { host_id, core_pub, relay_url } = online
  if (!host_id || !core_pub || !online.claim || !/^https?:\/\//.test(relay_url ?? '')) throw new ClaimError('bad_input')
  await verifyHostId(host_id, core_pub)
  if (opts.signal?.aborted) throw new DOMException('Aborted', 'AbortError')
  const base = relayEntry(relay_url, host_id)
  const url = base.replace(/^http/, 'ws') + '/v1/noise'
  const open: SocketFactory = opts.socket ?? ((u, pin) => new NoiseSocket(u, pin))
  const node_id = nodeId()

  const { auth, coreId } = await new Promise<{ auth: LoginResult; coreId: string }>((resolve, reject) => {
    let done = false
    const ws = open(url, b64u(core_pub))
    const finish = (e: ClaimError | null, v?: { auth: LoginResult; coreId: string }) => {
      if (done) return
      done = true; clearTimeout(timer); opts.signal?.removeEventListener('abort', abort)
      if (e) { try { ws.close() } catch { /* 已关 */ } reject(e) } else resolve(v!)
    }
    const abort = () => finish(new ClaimError('closed'))
    const timer = setTimeout(() => finish(new ClaimError('timeout')), opts.timeoutMs ?? helloTimeoutFor(base))
    opts.signal?.addEventListener('abort', abort, { once: true })
    if (opts.signal?.aborted) abort()
    // 第一帧 = msg3：只在握手钉住 core_pub 之后才发，claim 不会落到别的公钥上
    ws.onopen = () => { if (!done) ws.send(JSON.stringify({ type: 'hello', claim: online.claim, node_id, platform: platform(), display_name: displayName(), device_family: deviceFamily(), last_seq: 0, route: 'relay', connection_role: 'control' })) }
    ws.onmessage = (m) => {
      let f: any
      try { f = JSON.parse(m.data) } catch { return }
      if (f?.type === 'error') { // Core：claim 错 / 过期 / 用过 → unauthorized；node_id 已被占（旧登录还在）→ node_taken；
        // 已被移除 → device_removed；版本太旧 → client_too_old；加入了另一台 → wrong_core；node_id 空、platform 不对 → bad_request。
        // 终态码原样保真（P0-2）：折叠成 closed 会让 adopt 白重试 60 秒并给出“检查外网”这种错原因
        finish(new ClaimError(claimFrameCode(String(f.error?.code ?? f.code ?? '')))); return
      }
      if (f?.type !== 'hello_ok') return
      const a = f.auth
      if (typeof a?.access_token !== 'string' || !a.access_token || typeof a?.refresh_token !== 'string' || !a.refresh_token) {
        finish(new ClaimError('bad_reply')); return
      }
      if (f.host_id !== host_id || (f.core_pub !== undefined && f.core_pub !== core_pub)
        || a.core_pub !== core_pub || a.host_id !== host_id) {
        finish(new ClaimError('host_mismatch')); return
      }
      finish(null, { auth: a as LoginResult, coreId: String(f.core_id ?? '') })
      try { ws.close() } catch { /* 已关 */ } // 这条只用来拿令牌，CoreClient 之后用 access_token 重新连
    }
    // 闭码：只有错误帧没到时才用它（上面收到错误帧已经 finish，done 守卫挡住这里的覆盖）——4426 / 4412 / 4401 也保真
    ws.onclose = (e) => finish(e.code === PIN_MISMATCH ? new ClaimError('pin_mismatch', e.code) : new ClaimError(claimCloseCode(e.code), e.code))
  })

  const s: StoredSession = {
    ...auth, core_pub, host_id, base, node_id, saved_at: Date.now(),
    expires_in: Number(auth.expires_in) || 0, roster: orderRoster(base, coreId, auth.roster ?? []),
  }
  const entry: CustomEntry = { url: base, host_id, core_pub, saved_at: s.saved_at }
  // 同一轮里 hello_ok 可能先于取消到达。提交前再检查一次，提交后以写入回执为准。
  if (opts.signal?.aborted) throw new DOMException('Aborted', 'AbortError')
  await persistSession(s, entry)
  if (coreId) localStorage.setItem('pam.lastcore', coreId)
  online.claim = '' // 用过就作废，内存里也别留
  return entry
}

export type Mark = 'done' | 'bad' | 'run' | 'todo' | 'skip' | 'ok' | 'unknown'
export interface Join { code: string; expires_in: number }
export interface Readiness { online?: Mark; connected?: Mark; models?: Mark; computer?: Mark }
export const RELAY_URL = BUILT_RELAY_URL // 构建时的默认；实际用 relayUrl()（设置页存的自建地址优先），见 lib/endpoints.ts
export const INSTALL_URL = siteUrl('/install')
const claims = new Map<string, string>()
const pending = new Map<string, OnlineInfo>()
const validCode = (code: string) => /^J-[0-9a-f]{8}$/.test(code)
// 复制命令后刷新页面，加入码和 claim 不能丢（命令已在服务器上跑，装好要用这个 claim 登录）：存本标签页的 sessionStorage，过期、装好、重新生成时清掉
const JOIN_KEY = 'pam.ownmachine.join'
type SavedJoin = { code: string; claim: string; until: number }
const store = (): Storage | null => { try { return globalThis.sessionStorage ?? null } catch { return null } }
function forgetJoin() { try { store()?.removeItem(JOIN_KEY) } catch {} }
/** 用户另选电脑才放弃原命令。普通卸载页面仍可凭原码继续等待。 */
export function cancelJoin() { claims.clear(); pending.clear(); forgetJoin() }

/** 刷新后接着等：还没过期就恢复加入码和 claim，返回 {code, until}；没有或过期返回 null */
export function resumeJoin(now = Date.now()): { j: Join; until: number } | null {
  let s: SavedJoin | null = null
  try { s = JSON.parse(store()?.getItem(JOIN_KEY) ?? 'null') } catch {}
  if (!s || !validCode(s.code) || typeof s.claim !== 'string' || s.claim.length < 16 || !(s.until > now)) { forgetJoin(); return null }
  claims.clear(); pending.clear(); claims.set(s.code, s.claim)
  return { j: { code: s.code, expires_in: Math.floor((s.until - now) / 1000) }, until: s.until }
}

export function installCommand(code: string): string {
  const claim = claims.get(code)
  if (!validCode(code) || !claim) throw new Error('join_bad_code')
  return `PAM_CLAIM='${claim}' bash -c "$(curl -fsSL ${INSTALL_URL})" -- --join ${code}`
}

export async function join(relay = relayUrl(), signal?: AbortSignal): Promise<Join> {
  const r = await fetch(relay.replace(/\/+$/, '') + '/join', { method: 'POST', signal, headers: { 'X-Platform-Token': relayJoinToken() } })
  if (r.status === 429) throw new Error('rate_limited')
  if (!r.ok) throw new Error('join ' + r.status)
  const j = await r.json()
  if (signal?.aborted) throw new DOMException('Aborted', 'AbortError')
  if (typeof j?.code !== 'string' || !validCode(j.code) || !Number.isFinite(j.expires_in) || j.expires_in <= 0) throw new Error('join_bad_reply')
  claims.clear(); pending.clear()
  const claim = [...crypto.getRandomValues(new Uint8Array(32))].map(b => b.toString(16).padStart(2, '0')).join('')
  claims.set(j.code, claim)
  try { store()?.setItem(JOIN_KEY, JSON.stringify({ code: j.code, claim, until: Date.now() + j.expires_in * 1000 } satisfies SavedJoin)) } catch {}
  return { code: j.code, expires_in: j.expires_in }
}

export type WaitResult = { status: 'ready'; host_id: string; pubkey: string } | { status: 'expired' | 'not_found' } | { status: 'error'; reason: string }

export async function waitReady(code: string, until: number, relay = relayUrl(), signal?: AbortSignal): Promise<WaitResult> {
  if (!validCode(code) || !claims.has(code)) throw new Error('join_bad_code')
  const ac = new AbortController()
  const abort = () => ac.abort()
  signal?.addEventListener('abort', abort, { once: true })
  if (signal?.aborted) ac.abort()
  const timer = setTimeout(abort, Math.max(0, until - Date.now()))
  const pause = () => new Promise<void>((resolve, reject) => {
    const stop = () => { clearTimeout(t); reject(new DOMException('Aborted', 'AbortError')) }
    const t = setTimeout(() => { ac.signal.removeEventListener('abort', stop); resolve() }, 2000)
    ac.signal.addEventListener('abort', stop, { once: true })
    if (ac.signal.aborted) stop()
  })
  try {
    while (!ac.signal.aborted) {
      const r = await fetch(relay.replace(/\/+$/, '') + '/wait?code=' + encodeURIComponent(code), { signal: ac.signal, cache: 'no-store' })
      if (ac.signal.aborted) throw new DOMException('Aborted', 'AbortError')
      if (r.status === 410) { forgetJoin(); return { status: 'expired' } }
      if (r.status === 404) { forgetJoin(); return { status: 'not_found' } }
      if (!r.ok) throw new Error('wait ' + r.status)
      const w = await r.json()
      if (w.status === 'error' && typeof w.reason === 'string') return { status: 'error', reason: w.reason }
      if (w.status === 'ready') {
        await verifyHostId(w.host_id, w.core_pub)
        if (ac.signal.aborted || !claims.has(code)) throw new DOMException('Aborted', 'AbortError')
        pending.set(w.host_id, { host_id: w.host_id, core_pub: w.core_pub, relay_url: relay, claim: claims.get(code)! })
        return { status: 'ready', host_id: w.host_id, pubkey: w.core_pub }
      } else if (w.status !== 'pending') throw new Error('wait_bad_reply')
      await pause()
    }
    throw new DOMException('Aborted', 'AbortError')
  } catch (e) {
    if (ac.signal.aborted && !signal?.aborted) { forgetJoin(); return { status: 'expired' } }
    throw e
  } finally { clearTimeout(timer); signal?.removeEventListener('abort', abort) }
}

/** adopt 里值得等 2 秒重连的：白名单之外的都算（Core 可能还没把监听起好 closed / 这一轮等超了 timeout / 回了个没定性过的码）。
 *  终态白名单（node_taken / device_removed / client_too_old / wrong_core / unauthorized）和本端参数、握手错误一律立刻抛给上层
 *  （见 retryableClaim）：重试只会得到同一句，还白等 60 秒（P0-2）。 */
export async function adopt(hostId: string | undefined, pubkey: string | undefined, relay = relayUrl(), opts: Parameters<typeof claimLogin>[1] = {}): Promise<CustomEntry> {
  if (!hostId || !pubkey) throw new Error('missing hostId or pubkey')
  const online = pending.get(hostId)
  if (!online || online.core_pub !== pubkey || online.relay_url !== relay) throw new ClaimError('bad_input')
  const deadline = Date.now() + 60_000
  while (true) {
    try {
      const entry = await claimLogin(online, opts)
      pending.delete(hostId); claims.clear(); forgetJoin()
      return entry
    } catch (e) {
      if (opts.signal?.aborted || !retryableClaim(e) || Date.now() >= deadline) throw e
      // /wait 在 register 就返回；Core 的长连接可能还没启动。
      await new Promise(resolve => setTimeout(resolve, 2000))
    }
  }
}

/** 分流页「用我自己的服务器」等机器上线到登录的结局（FirstOpen OwnMachineSetup 照它切页面）：
 *  done 已登录；expired 加入码过期 / 等到期限；error 给人看的原因（安装脚本报错原样带上、登录失败按 setupErrorText），
 *  code 是 ClaimError 的真实码（P0-3：node_taken 要在文案下面挂「换一个设备标识重试」）；用户离开（signal 中止）返回 null，不报错 */
export type SetupOutcome = { k: 'done' } | { k: 'expired' } | { k: 'error'; msg: string; detail?: string; code?: ClaimErrorCode }
export async function finishSetup(j: Join, until: number, opts: { relay?: string; signal?: AbortSignal; socket?: SocketFactory } = {}): Promise<SetupOutcome | null> {
  const relay = opts.relay ?? relayUrl()
  try {
    const w = await waitReady(j.code, until, relay, opts.signal)
    if (w.status === 'ready') { await adopt(w.host_id, w.pubkey, relay, { signal: opts.signal, socket: opts.socket }); return { k: 'done' } }
    if (w.status === 'error') { // 脚本给的原因：英文原始报错换成分类原因 + 下一步，原文放进「查看详情」（lib/installFail.ts）
      const f = installFailure(w.reason)
      return { k: 'error', msg: f.detail ? f.line : t('安装失败：{0}', f.line), ...(f.detail ? { detail: f.detail } : {}) }
    }
    return { k: 'expired' }
  } catch (e) { return opts.signal?.aborted ? null : { k: 'error', msg: setupErrorText(e), ...(e instanceof ClaimError ? { code: e.code } : {}) } }
}

/** lib/bridge.ts nodeId() 存本机标识的键（同一份，轮换就是删掉它） */
const NODE_ID_KEY = 'pam.node_id'

/** 换一个设备标识（P0-3，node_taken 的脱困口）：清掉本机 node_id 让 bridge.nodeId() 现生成一个，返回新的标识。
 *  只删 localStorage 那份（lib/bridge.ts nodeId() 的 'pam.node_id'）；会话里存的是上次登录时写的 node_id，下一次登录会写入新的。
 *  壳里 node_id 由原生注入（__PAM_NATIVE__.node_id），web 删不掉，得靠原生端的轮换（macOS Store.rotateNodeID，P0-3）——
 *  那种情况下 deviceIdOwnedByShell() 为真，界面不摆这个按钮，免得点了没效果。 */
export function forgetDeviceId(): string {
  try { localStorage.removeItem(NODE_ID_KEY) } catch { /* 存不上就算了 */ }
  return nodeId()
}
/** 本机标识归原生壳管（web 层轮换不了）：只用来判断要不要显示「换一个设备标识重试」 */
export const deviceIdOwnedByShell = () => !!(window as any).__PAM_NATIVE__?.node_id

/** machine.uninstall 回来后的一句话：中继登记解除了没有（relay：released / none / Core 给的原因） */
export function uninstallDone(relay: string): string {
  const done = t('已从这台 Agent Computer 卸载 Familiar，数据已删除，服务已停止。')
  return relay === 'released' || relay === 'none' ? done : `${done} ${relay}`
}

/** 卸载确认框：输入和服务器名称完全一致（区分大小写、不去空格，同重置）才能点「卸载」；名称还没读到时不能点 */
export const uninstallConfirmed = (typed: string, name: string) => !!name && typed === name

/** GET /v1/browser/selfcheck 的结果，只给清单打勾用：超时 / 网络错 / 404 / 其他非 200 / 不认识的 status 都是 unverified，不会报 ok */
export type BrowserCheck = { status: 'ok' | 'failed' | 'unverified' }
export async function browserSelfcheck(client: { httpUrl: (p: string) => string; httpFetchAuth?: (p: string, init?: RequestInit) => Promise<Response> }, timeoutMs = 10_000): Promise<BrowserCheck> {
  const ac = new AbortController()
  const timer = setTimeout(() => ac.abort(), timeoutMs)
  try {
    // B8：令牌不再进地址（httpUrl 只把令牌放片段），自检必须走带头的那条，否则一定 401 并触发全局「清会话重配对」
    const r = client.httpFetchAuth
      ? await client.httpFetchAuth('/v1/browser/selfcheck', { cache: 'no-store', signal: ac.signal })
      : await httpFetch(client.httpUrl('/v1/browser/selfcheck'), { cache: 'no-store', signal: ac.signal })
    if (!r.ok) return { status: 'unverified' }
    const j = await r.json() as { status?: string }
    return { status: j.status === 'ok' || j.status === 'failed' ? j.status : 'unverified' }
  } catch { return { status: 'unverified' } } finally { clearTimeout(timer) }
}

type ReadinessProbe = {
  health: () => Promise<number | null>
  connected: () => boolean
  browser: () => Promise<{ status?: string } | null>
}
export async function readiness(p: ReadinessProbe): Promise<Readiness> {
  const code = await p.health().catch(() => null)
  const online: Mark = code == null ? 'unknown' : code === 200 ? 'ok' : 'bad'
  const connected: Mark = p.connected() ? 'ok' : 'bad'
  if (connected !== 'ok') return { online, connected, models: 'unknown', computer: 'unknown' }
  const b = await p.browser().catch(() => null)
  return { online, connected, models: 'unknown', computer: b?.status === 'ok' ? 'ok' : b?.status === 'failed' ? 'bad' : 'unknown' }
}

// ---- Agent Computer：这台电脑自己当主机，还是连着一台外部 Agent Computer（设备页状态卡、本页区 1 共用这一份判断）----
/** online 连接已握上；offline 那台电脑自己不在（合盖 / 关机）；neterr 这台设备自己的网络断了，问不到它 */
export type Runner = { k: 'here' } | { k: 'external'; url: string; name?: string; state: 'online' | 'offline' | 'neterr' }
/** 自选入口可能为空，回环地址也可能是隧道。只有壳明确登记的本机核才称「这台电脑」。 */
export function runnerOf(entry: CustomEntry | null, conn: { state: string }, online = true, host?: { url: string; name?: string; solo?: boolean }): Runner {
  const url = host?.url || entry?.url || ''
  if (!entry && host?.solo && urlKind(url) === 'local') return { k: 'here' }
  const up = conn.state === 'connected' || conn.state === 'local'
  return { k: 'external', url, ...(host?.name ? { name: host.name } : {}), state: up ? 'online' : online ? 'offline' : 'neterr' }
}

/** 只读 RPC 返回运行 Core 的系统主机名。切换主机时不能沿用上一台的响应。 */
export function useRunner(c: CoreClient, conn: ConnInfo, entry: CustomEntry | null): Runner {
  const url = c.connectedUrl || entry?.url || c.session?.base || ''
  const id = c.session?.host_id || url
  const [machine, setMachine] = useState<{ id: string; name: string }>()
  useEffect(() => {
    if (conn.state !== 'connected' && conn.state !== 'local') return
    let live = true
    void c.request<{ name: string }>('machine.uninstall_info', {}).then(({ name }) => {
      if (live) setMachine({ id, name: name.trim() })
    }).catch(() => {}) // 旧核没有此只读接口时显示入口域名
    return () => { live = false }
  }, [c, conn.state, id])
  const solo = c.session?.roster?.some((r) => r.core_id === 'mac-solo' && r.kind === 'local' && r.url === url)
  return runnerOf(entry, conn, navigator.onLine !== false, { url, solo, name: machine?.id === id ? machine.name : undefined })
}
/** 回环地址可能是转发入口，不能用来标识 Agent Computer。只展示可辨认的 host[:port]。 */
export function runnerHost(url: string): string {
  let u: URL
  try { u = new URL(url) } catch { return '' }
  if (isLoopbackUrl(u) || u.hostname === '0.0.0.0' || u.hostname === '[::]') return ''
  return u.host
}
export function runnerTitle(r: Runner): string {
  if (r.k === 'here') return t('这台电脑')
  // 无法从回环地址区分本机和隧道，直接列出机器名与在线状态。
  return !r.url || urlKind(r.url) === 'local' ? t('当前 Agent Computer') : t('外部 Agent Computer')
}
export function runnerSub(r: Runner): string {
  if (r.k === 'here') return t('合盖或关机时手机暂停')
  const host = r.name || runnerHost(r.url) || t('Agent Computer')
  if (r.state === 'online') return t('{0} · 在线', host)
  if (r.state === 'neterr') return t('{0} · 网络错误', host)
  return t('{0} · 当前离线（合盖或关机时暂停）', host)
}

// ---- 后台自动搬数据（契约 3：空白新库免口令导入）----
// 顺序是死的，不能颠倒：旧主机 data.export → 切新主机（新主机 hello_ok 握通前绝不覆写旧会话）→ 读新主机 core.status.is_empty
// → 为空才分块上传 + data.import({file_id, confirm:true}) 并清暂存；非空保留新机已有数据；任何一步失败零损伤，暂存留着给一键重试。
export type MoveStep = 'export' | 'download' | 'switch' | 'status' | 'upload' | 'import'
/** 暂存的临时包：切离前从旧主机拉下来的那份。switched 之前一个字节都不进新主机；
 *  uploadId / fileId 留在里面，重试接着断点传，不重头再来一遍。 */
type MoveIdentity = { moveId: string; sourceHostId: string; targetHostId: string }
export type MoveStaged = MoveIdentity & { name: string; zip: File; switched: boolean; uploadId?: string; fileId?: string }
type StoredMove = MoveIdentity & { zip?: Blob; importsTried: number; importClaimed: boolean; result?: 'done' | 'not_empty' }
function sameMove(a: MoveIdentity | null | undefined, b: MoveIdentity | null | undefined): boolean {
  return !!a?.moveId && !!a.sourceHostId && !!a.targetHostId && a.moveId === b?.moveId
    && a.sourceHostId === b.sourceHostId && a.targetHostId === b.targetHostId
}
let stagedMove: MoveStaged | null = null
/** 手上还留着的临时包（有它才值得给「重试」；没有就是从导出那一步从头再来） */
export const staged = (): MoveStaged | null => stagedMove
export async function dropStaged() {
  const s = stagedMove
  stagedMove = null
  if (!s) return
  if (readStore<{ moveId: string }>(STAGE_KEY)?.moveId === s.moveId) clearStore(STAGE_KEY)
  const tried = carryRun.importsTried
  const removed = await updateMove(s, (row, store) => {
    if (row.result || row.importClaimed || row.importsTried !== tried) return false
    store.delete(s.moveId)
    return true
  })
  if (removed === null) console.warn('[pam] carry package removal failed')
}

export type MoveResult = { k: 'done' } | { k: 'not_empty' } | { k: 'failed'; step: MoveStep; err: unknown }

// ---- 搬家的运行状态：跨挂载（P0 FIX-WEB-HANDOFF）----
// 切主机 = 换 Core = 新会话：这一页会被整段重挂（换会话 / 连接状态门 / 设置行重画都能把它换掉），
// 组件里的阶段和结果一个都活不下来。于是「导出完成 → 等新连接 → 上传 → 导入 → 报结果」这条链在新挂载的组件里没有恢复点：
// 既不继续也不报错（用户只看到「已连上新主机」，新主机却是空的）。阶段和结果放在模块里，
// 页面每次挂载都从这里读，也从这里接着走（resumeCarry）。表在 carryState()，订阅 subscribeCarry。
export type CarryTarget =
  /** 首次加入：一次性 claim 还在这份内存里，同一次页面里还能重来一遍 */
  { k: 'adopt'; host_id: string; core_pub: string }
  /** 加入链接只预存目标身份，实际连接地址由名册探路决定。 */
  | { k: 'join'; host_id: string }
  /** 已经有会话（贴加入链接 / 地址直连接过一次）：按 base 认目标，重建的是「拿已存的会话当场用上」 */
  | { k: 'session'; url: string; host_id: string }
export interface CarryState {
  move: MoveIdentity | null
  /** 正在做哪一步（null = 没在跑） */
  step: MoveStep | null
  /** 有一轮正在跑（重挂载后不能并着再起一轮） */
  running: boolean
  /** 这一轮的结果（done / not_empty / failed）：重挂载后界面靠它给出结束语与重试入口 */
  result: MoveResult | null
  /** 失败那一步的原始原因，已经翻成人话（正文说清数据在哪，原因折进「查看详情」） */
  detail: string | null
  /** data.import 试过几次：写操作不许自动重试，试过一次就不再自己来（只有人点「重试搬数据」才再来） */
  importsTried: number
  /** 这次要切到哪台（重挂载后重建 switchTo 用，不含任何令牌） */
  target: CarryTarget | null
}
/** 「上一轮切主机时页面被换掉、没走完」的标记（不是 Core 的错误码，只在本地流转） */
const CARRY_LOST = 'carry_switch_lost'
/** 「包已经交给新主机、没等到结果」的标记：这种情况下同样不许自动再导一次 */
const CARRY_UNCONFIRMED = 'carry_import_unconfirmed'
/** 「页面在搬家途中被整页刷新，手上的包没留下来」的标记（IndexedDB 存不上 / 字节没了） */
const CARRY_PACK_LOST = 'carry_pack_lost'
/** 「导出的包没能暂存到这台设备」的标记：写不进 IndexedDB 就不许切主机，留在当前可用设备 */
const CARRY_PACK_UNSAVED = 'carry_pack_unsaved'
const CARRY_PROGRESS_UNSAVED = 'carry_progress_unsaved'
const CARRY_READ_FAILED = 'carry_read_failed'
export const carryReadFailed = (e: unknown): boolean => (e as Error | null)?.message === CARRY_READ_FAILED
const idleCarry: CarryState = { move: null, step: null, running: false, result: null, detail: null, importsTried: 0, target: null }
let carryRun = idleCarry
let generation = 0
const carrySubs = new Set<() => void>()
/** 当前这一轮的快照（引用稳定：只在真的变了才换对象，useSyncExternalStore 才不会转圈） */
export const carryState = (): CarryState => carryRun
export function subscribeCarry(fn: () => void): () => void { carrySubs.add(fn); return () => { carrySubs.delete(fn) } }
function publishCarry(next: CarryState) { carryRun = next; for (const f of [...carrySubs]) f() }
function setCarry(p: Partial<CarryState>) {
  const next = { ...carryRun, ...p }
  const saved = persistRun(next)
  publishCarry(next)
  return saved
}
/** 只切主机也要取消旧选择，避免重挂载后恢复上一轮。 */
export function setCarryStep(s: 'switch' | null) {
  if (s) resetCarry()
  publishCarry({ ...idleCarry, step: s, running: !!s })
}
export function resetCarry() {
  generation++
  hydrated = null
  interruptedStep = null
  stagedMove = null
  clearStore(STAGE_KEY)
  clearStore(RUN_KEY)
  publishCarry(idleCarry)
}
/** 测试注入：把这一轮摆成「页面在搬家半路被换掉、旧挂载的 promise 再也不会回来」的样子。
 *  产品代码不用它——真实的重挂载由 resumeCarry 按 running / result 判断。 */
export function interruptCarry() { interruptedStep = carryRun.step; setCarry({ running: false, step: null, result: null }) }
/** 这一轮的失败是不是「页面被换掉、半路断了」（文案另说一句，不能当成 Core 的失败原因） */
export const carryLost = (e: unknown): boolean => (e as Error | null)?.message === CARRY_LOST
/** 这一轮的失败是不是「包交给新主机了、没等到结果」 */
export const importUnconfirmed = (e: unknown): boolean => (e as Error | null)?.message === CARRY_UNCONFIRMED
/** 这一轮的失败是不是「整页刷新把暂存包弄丢了」（数据还在旧主机上，什么都没写进新主机） */
export const packLost = (e: unknown): boolean => (e as Error | null)?.message === CARRY_PACK_LOST
/** 这一轮的失败是不是「导出包没能暂存到这台设备」（还没切主机） */
export const packUnsaved = (e: unknown): boolean => (e as Error | null)?.message === CARRY_PACK_UNSAVED
/** data.import 被「先验证身份」拒掉 = 新主机不是空白库（契约 3 只给空白库免这一步）：这不是失败，是「不覆盖」 */
export const verifyRequired = (e: unknown): boolean => (e as { code?: string } | null)?.code === 'verify_required'

// ---- 跨整页刷新（不是重挂载，是换文档）----
// 切到一台「core_id 也是 local」的新主机时，客户端会把 last_seq 发给新 Core，那边回 hello_ok.reset，
// lib/client.ts 见到 reset && wasUp 就整页 reload（那边是数据新鲜度的正确做法，这里不碰）。整页刷新会连模块 store
// 一起清掉——于是「包已经拿到手上、主机也切过去了」这件事凭空消失。所以两样东西必须落地：
//   ① 阶段 / 结果 / 目标 → sessionStorage（几 KB，同步、便宜）；
//   ② 暂存的导出包 → IndexedDB（Blob 走结构化克隆，大包也放得下；sessionStorage 装不下）。
// 页面挂载时 hydrateCarry() 先把它们捞回来，再 resumeCarry() 从断掉的那一步接着走。
const RUN_KEY = 'pam.carry.run'
const STAGE_KEY = 'pam.carry.staged'
const STAGE_DB = 'pam-carry'
const STAGE_STORE = 'staged'
/** 上次一轮是不是在跑（页面被整页刷新打断的样子）：只有 resumeCarry 用，界面上不显示 */
let interruptedStep: MoveStep | null = null

/** 失败原因的落盘形状（Error 进 JSON 会变成 {}：code / message 这两个够了——文案只看它们） */
type PackedErr = { code?: string; message?: string } | null
type PackedResult = { k: 'done' } | { k: 'not_empty' } | { k: 'failed'; step: MoveStep; err: PackedErr }
const packErr = (e: unknown): PackedErr => {
  if (e == null) return null
  const code = (e as { code?: unknown }).code
  return { ...(typeof code === 'string' ? { code } : {}), ...(typeof (e as Error)?.message === 'string' ? { message: (e as Error).message } : {}) }
}
const packResult = (r: MoveResult | null): PackedResult | null =>
  !r ? null : r.k === 'failed' ? { k: 'failed', step: r.step, err: packErr(r.err) } : { k: r.k }
const unpackResult = (r: PackedResult | null | undefined): MoveResult | null =>
  !r ? null : r.k === 'failed' ? { k: 'failed', step: r.step, err: r.err } : { k: r.k }

/** 切机和导入都会跨文档，只有同步读回同一份记录才算写入成功。 */
function writeStore(k: string, v: unknown): boolean {
  try {
    const raw = JSON.stringify(v)
    sessionStorage.setItem(k, raw)
    return sessionStorage.getItem(k) === raw
  } catch (err) {
    console.warn('[pam] carry storage write failed', k, err)
    return false
  }
}
function readStore<T>(k: string): T | null {
  try { const raw = sessionStorage.getItem(k); return raw ? (JSON.parse(raw) as T) : null }
  catch (err) { console.warn('[pam] carry storage read failed', k, err); return null }
}
function clearStore(k: string) {
  try { sessionStorage.removeItem(k) }
  catch (err) { console.warn('[pam] carry storage removal failed', k, err) }
}

/** 这一轮的状态落盘：running 一律存 false —— 刷新以后没有「正在跑」的那一轮了，它的 promise 跟着文档一起没了 */
function persistRun(run: CarryState, step = run.running ? run.step : run.result ? null : interruptedStep): boolean {
  return writeStore(RUN_KEY, {
    ...run.move,
    step,
    result: packResult(run.result),
    detail: run.detail,
    importsTried: run.importsTried,
    target: run.target,
  })
}
function persistStaged({ moveId, sourceHostId, targetHostId, name, switched, uploadId, fileId }: MoveStaged): boolean {
  return writeStore(STAGE_KEY, { moveId, sourceHostId, targetHostId, name, switched, uploadId, fileId })
}

/** 先按现有版本打开。只有写入需要补建 staged，升级时保留旧库的其他 store。 */
function idbOpen(mode: IDBTransactionMode, version?: number): Promise<IDBDatabase | null> {
  return new Promise((resolve) => {
    const req = version === undefined ? indexedDB.open(STAGE_DB) : indexedDB.open(STAGE_DB, version)
    let blocked = false
    req.onupgradeneeded = () => {
      if (blocked || mode === 'readonly') { req.transaction!.abort(); return }
      if (!req.result.objectStoreNames.contains(STAGE_STORE)) req.result.createObjectStore(STAGE_STORE)
    }
    req.onsuccess = () => {
      const db = req.result
      if (blocked) { db.close(); return }
      db.onversionchange = () => db.close()
      resolve(db)
    }
    req.onerror = () => resolve(null)
    req.onblocked = () => { blocked = true; resolve(null) }
  })
}
async function idbTx<T>(mode: IDBTransactionMode, f: (s: IDBObjectStore) => IDBRequest<T>): Promise<T | null> {
  let db: IDBDatabase | null = null
  try {
    db = await idbOpen(mode)
    if (!db) return null
    if (!db.objectStoreNames.contains(STAGE_STORE)) {
      if (mode === 'readonly') return null
      const version = db.version
      db.close()
      db = await idbOpen(mode, version + 1)
      if (!db) return null
    }
    const tx = db.transaction(STAGE_STORE, mode)
    const req = f(tx.objectStore(STAGE_STORE))
    return await new Promise<T | null>((resolve) => {
      tx.oncomplete = () => resolve(req.result)
      tx.onerror = tx.onabort = () => resolve(null)
    })
  } catch (err) {
    console.warn('[pam] carry database access failed', err)
    return null
  } finally { db?.close() }
}
/** 在同一个读写事务内读、比较并提交。回调不能 await，否则事务会在写回前关闭。 */
async function updateMove(move: MoveIdentity, update: (row: StoredMove, store: IDBObjectStore) => boolean) {
  let changed = false
  const result = await idbTx<StoredMove | undefined>('readwrite', (store) => {
    const req = store.get(move.moveId)
    req.onsuccess = () => {
      const row: StoredMove | undefined = req.result
      if (row && sameMove(row, move)) changed = update(row, store)
    }
    return req
  })
  return result === null ? null : changed
}

type StoredRun = Partial<MoveIdentity> & {
  step: MoveStep | null; result: PackedResult | null; detail: string | null; importsTried?: number; target: CarryTarget | null
}
let hydrated: Promise<boolean> | null = null
export function hydrateCarry(): Promise<boolean> {
  if (hydrated) return hydrated
  const epoch = generation
  hydrated = (async () => {
    const run = readStore<StoredRun>(RUN_KEY)
    if (!run) return true
    const meta = readStore<Omit<MoveStaged, 'zip'>>(STAGE_KEY)
    const { moveId, sourceHostId, targetHostId } = run
    const move = moveId && sourceHostId && targetHostId ? { moveId, sourceHostId, targetHostId } : null
    const terminal = run.result?.k === 'done' || run.result?.k === 'not_empty'
    const row = !terminal && moveId && meta?.moveId === moveId
      ? await idbTx<StoredMove | undefined>('readonly', (store) => store.get(moveId)) : undefined
    if (epoch !== generation) return false
    const restored = { ...idleCarry, move, target: run.target ?? null, importsTried: run.importsTried ?? 0 }
    // 只有成功提交的 get 返回 undefined 才表示不存在。读取异常时绝不改写恢复索引。
    if (row === null) {
      hydrated = null
      publishCarry({ ...restored, result: { k: 'failed', step: run.step ?? 'status', err: new Error(CARRY_READ_FAILED) },
        detail: restored.importsTried ? moveDoneText({ k: 'failed', step: 'import', err: new Error(CARRY_UNCONFIRMED) }) : null })
      return false
    }
    const match = move && move.targetHostId === run.target?.host_id && sameMove(meta, move) && sameMove(row, move)
    if (match && row?.result) {
      publishCarry({ ...restored, result: { k: row.result } })
      return true
    }
    stagedMove = match && meta && row?.zip
      ? { ...meta, zip: new File([row.zip], meta.name, { type: 'application/zip' }) } : null
    const lost = !terminal && !stagedMove && (meta || moveId)
    const result = lost ? null : unpackResult(run.result)
    interruptedStep = result ? null : run.step ?? null
    if (lost) interruptedStep ??= run.result?.k === 'failed' ? run.result.step : 'export'
    if (match && row && row.importsTried > restored.importsTried) {
      restored.importsTried = row.importsTried
      publishCarry({ ...restored, result: { k: 'failed', step: 'import', err: new Error(CARRY_UNCONFIRMED) } })
    } else {
      publishCarry({ ...restored, result, detail: lost ? null : run.detail ?? null })
    }
    return true
  })()
  return hydrated
}

export interface MoveDeps {
  currentHostId: () => string | undefined
  target: CarryTarget | null
  reload?: () => void
  /** 旧主机的 data.export（只读）：url = /v1/exports/<id>，name = Familiar-<日期>.zip */
  exportOld: () => Promise<{ url: string; name?: string }>
  download: (url: string, name: string) => Promise<File>
  /** 切到新主机：真正换会话这一步，resolve 之前（新主机 hello_ok 没握通）旧会话、旧数据一律不动 */
  switchTo: () => Promise<void>
  /** 新主机 core.status.is_empty（契约 3） */
  isEmpty: () => Promise<boolean>
  /** 分块续传 /v1/uploads；uploadId 有值就从断点接着传 */
  upload: (zip: File, o: { uploadId?: string; onUploadId: (u: string | undefined) => void }) => Promise<string>
  /** 新主机 data.import({ file_id, confirm: true }) */
  importZip: (fileId: string) => Promise<unknown>
}

/** 搬数据这一刻在哪一步 / 结束语另外那两个本地标记：界面文案的唯一处 */
export interface CarryOpts {
  /** 只有明确重试同一轮才能复用包。 */
  retryMoveId?: string
  /** 现在做到哪一步（页面画「正在…」；store 里也有一份，重挂载后照样有） */
  onStep?: (s: MoveStep) => void
  /** 失败那一步的原因翻成人话（页面知道 JoinError / ClaimError 各自的说法） */
  reasonOf?: (e: unknown) => string
}

/** 唯一执行器（换主机时 / 用户点「重试搬数据」都走它）：阶段严格串行，进度和结果落进模块 store——
 *  页面重挂载后照样读得到、也从这里接着走。真正换主机的 switchTo 由调用方给（只有它知道落地地址与 claim）。 */
export async function runCarry(d: MoveDeps, o: CarryOpts = {}): Promise<MoveResult> {
  // 已经有一轮在跑：不并跑（两次上传 / 两次导入都是写操作），把现在的处境照实说回去
  if (carryRun.running) return { k: 'failed', step: carryRun.step ?? 'export', err: new Error('carry_busy') }
  if (o.retryMoveId !== undefined) {
    if (o.retryMoveId !== carryRun.move?.moveId || !sameMove(stagedMove, carryRun.move)
      || d.target?.host_id !== carryRun.move.targetHostId) {
      return { k: 'failed', step: 'switch', err: new Error('carry_no_target') }
    }
    generation++
  } else {
    resetCarry()
  }
  hydrated = Promise.resolve(true)
  interruptedStep = null
  publishCarry({ ...carryRun, target: d.target, running: true, step: staged() ? 'status' : 'export', result: null, detail: null })
  return drive(d, o)
}

/** 页面被换掉（重挂载或整页刷新）以后从 store 接着走，而不是从零开始：
 *  - 有一轮在跑（同一份文档里）：不并跑，界面接着显示那一步，结果会照常落进 store；
 *  - 已经有结果：什么都不用做（成功 / 非空 / 失败 + 重试入口界面读 store 就有）；
 *  - 有暂存包又没有结果：从断掉的那一步接着走。切主机那一步会再叫一次 switchTo——页面那边的 switchFromStore
 *    是幂等的（已经连着的就是目标主机就什么都不做），所以「切过去了但还没标记 switched」这种（整页刷新的常见样子）能接上；
 *    还没切过去而目标也重建不出来就由页面明确报错。
 *  - **data.import 是写操作**：已经试过一次就不再自动来，只落成一句「点重试」给人点。
 *  - 暂存包也没了（刷新时还没存进 IndexedDB）：照实说「包丢了、旧主机上的数据还在」，别静默。
 *  返回 null = 这一次没有要接的活。 */
export async function resumeCarry(d: MoveDeps, o: CarryOpts = {}): Promise<MoveResult | null> {
  if (carryRun.running || carryRun.result) return null
  const s = staged()
  if (carryRun.importsTried > 0) {
    const r: MoveResult = { k: 'failed', step: 'import', err: new Error(CARRY_UNCONFIRMED) }
    setCarry({ result: r, detail: failDetail(r, o) })
    return r
  }
  if (!s) {
    if (!interruptedStep) return null
    const step = interruptedStep
    interruptedStep = null
    const r: MoveResult = { k: 'failed', step, err: new Error(CARRY_PACK_LOST) }
    setCarry({ result: r, detail: failDetail(r, o) })
    return r
  }
  interruptedStep = null
  publishCarry({ ...carryRun, running: true, step: s.switched ? 'status' : 'switch', result: null, detail: null })
  return drive(d, o)
}

/** 本标签先记终态。共享记录只留结果，让已复制的标签也能辨认完成的轮次。 */
async function settleMove(r: MoveResult, o: CarryOpts, mine = false): Promise<MoveResult> {
  const next = { ...carryRun, step: null, running: false, result: r, detail: failDetail(r, o) }
  const saved = persistRun(next)
  if (r.k !== 'failed' && next.move) {
    const move = next.move
    const recorded = await updateMove(move, (row, store) => {
      if (row.result) return true
      if (row.importClaimed !== mine || row.importsTried !== next.importsTried) return false
      store.put({ ...move, importsTried: row.importsTried, importClaimed: false, result: r.k }, move.moveId)
      return true
    })
    stagedMove = null
    if (saved) clearStore(STAGE_KEY)
    if (!saved && !recorded) next.detail = t('这台设备没能保存搬家结果。')
    if (recorded === null) console.warn('[pam] carry package removal failed')
  } else if (!saved && r.k === 'failed' && !packUnsaved(r.err)) {
    next.detail = t('这台设备没能保存搬家结果。')
  }
  publishCarry(next)
  return r
}

/** Web Locks 随文档释放，只有人工重试才可接管已退出文档的认领。导入资格始终由 IDB 事务决定。 */
async function drive(d: MoveDeps, o: CarryOpts): Promise<MoveResult> {
  const phase = (step: MoveStep) => {
    if (step === 'switch' || step === 'import') publishCarry({ ...carryRun, step })
    else if (!setCarry({ step })) throw new Error(stagedMove?.switched ? CARRY_PROGRESS_UNSAVED : CARRY_PACK_UNSAVED)
    o.onStep?.(step)
  }
  let mine = false
  const send = async (exclusive: boolean) => {
    const r = await importMove(d, !!o.retryMoveId && exclusive, () => { mine = true; markDataOp(true) })
    return settleMove(r, o, mine)
  }
  try {
    if (!stagedMove) await collectMove(d, phase)
    if (!await prepareMove(d, phase)) return await settleMove({ k: 'not_empty' }, o)
    phase('import')
    // 没有 Web Locks 的环境仍可按已确认的失败重试，但不能接管进行中的认领。
    const r = navigator.locks
      ? await navigator.locks.request('pam.carry.' + stagedMove!.moveId, { ifAvailable: true }, lock => {
          if (!lock) throw new Error(CARRY_UNCONFIRMED)
          return send(true)
        })
      : await send(false)
    if (mine && r.k === 'done' && !carryRun.detail) d.reload?.()
    return r
  } catch (err) {
    return await settleMove({ k: 'failed', step: carryRun.step ?? 'export', err }, o)
  } finally {
    if (mine) markDataOp(false)
  }
}

/** 失败那句「为什么」：本地标记各说一句（数据在哪 / 下一步做什么），其余交给调用方按真实错误翻译 */
function failDetail(r: MoveResult, o: CarryOpts): string | null {
  if (r.k !== 'failed') return null
  if (carryLost(r.err)) return t('上次切换设备时这一页被换掉了，没走完：重新贴一次新电脑的加入链接再切，数据包还在这台设备上。')
  if (packLost(r.err)) return t('搬家途中页面被刷新了，手上的包没能留下来：原来电脑上的记忆和聊天都还在，重新接回去再搬一次。')
  if (packUnsaved(r.err) || (r.err as Error | null)?.message === CARRY_PROGRESS_UNSAVED) return null
  if (importUnconfirmed(r.err)) return t('上一次已经把包交给新电脑，没等到结果。先去新电脑上看看有没有这些聊天，再决定要不要重试。')
  if (verifyRequired(r.err)) return t('新电脑已有数据，未覆盖。')
  return o.reasonOf ? o.reasonOf(r.err) : null
}

/** 导出和下载期间必须一直连着同一台旧电脑。 */
async function collectMove(d: MoveDeps, phase: (step: MoveStep) => void) {
  phase('export')
  const sourceHostId = d.currentHostId(), targetHostId = d.target?.host_id
  if (!sourceHostId || !targetHostId) throw new Error('carry_no_target')
  const e = await d.exportOld()
  const name = e.name || 'Familiar.zip'
  phase('download')
  if (d.currentHostId() !== sourceHostId) throw new Error('carry_no_target')
  const zip = await d.download(e.url, name)
  if (d.currentHostId() !== sourceHostId) throw new Error('carry_no_target')
  const moveId = base32(crypto.getRandomValues(new Uint8Array(16)))
  const move = { moveId, sourceHostId, targetHostId }
  const row: StoredMove = { ...move, zip, importsTried: 0, importClaimed: false }
  const key = await idbTx('readwrite', (store) => store.add(row, moveId))
  if (key !== moveId) throw new Error(CARRY_PACK_UNSAVED)
  stagedMove = { ...move, name, zip, switched: false }
  publishCarry({ ...carryRun, move })
}

function boundToTarget(d: MoveDeps, s: MoveStaged) {
  return sameMove(s, carryRun.move) && d.target?.host_id === s.targetHostId
    && carryRun.target?.host_id === s.targetHostId && d.currentHostId() === s.targetHostId
}

async function prepareMove(d: MoveDeps, phase: (step: MoveStep) => void): Promise<boolean> {
  const s = stagedMove!
  const atTarget = () => boundToTarget(d, s)
  if (!s.switched) {
    // 刷新可能落在会话已提交、switched 尚未写回的间隙。
    if (!sameMove(s, carryRun.move) || d.target?.host_id !== s.targetHostId
      || (d.currentHostId() !== s.sourceHostId && !atTarget())) throw new Error('carry_no_target')
    if (!persistStaged(s) || !persistRun(carryRun, 'switch')) {
      if (carryRun.step === 'download') {
        await dropStaged()
        publishCarry({ ...carryRun, move: null })
      }
      throw new Error(CARRY_PACK_UNSAVED)
    }
    phase('switch')
    await d.switchTo()
    if (!atTarget()) throw new Error('carry_no_target')
    s.switched = true
  }
  phase('status')
  if (!atTarget()) throw new Error('carry_no_target')
  if (!persistStaged(s)) throw new Error(CARRY_PROGRESS_UNSAVED)
  const empty = await d.isEmpty()
  if (!atTarget()) throw new Error('carry_no_target')
  if (!empty) return false
  if (!s.fileId) {
    phase('upload')
    if (!atTarget()) throw new Error('carry_no_target')
    // uploadResumable 会把回调抛错转成 failed，先留住本地保存失败的原始原因。
    let storageError: Error | undefined
    try {
      s.fileId = await d.upload(s.zip, { uploadId: s.uploadId, onUploadId: (u) => {
        if (!u) return
        s.uploadId = u
        if (!persistStaged(s)) {
          storageError = new Error(CARRY_PROGRESS_UNSAVED)
          throw storageError
        }
      } })
    } catch (err) { throw storageError ?? err }
    if (storageError) throw storageError
    if (!persistStaged(s)) throw new Error(CARRY_PROGRESS_UNSAVED)
  }
  return true
}

async function importMove(d: MoveDeps, canReclaim: boolean, beginImport: () => void): Promise<MoveResult> {
  const s = stagedMove!
  if (!boundToTarget(d, s)) throw new Error('carry_no_target')
  const prior = carryRun.importsTried
  const attempt = { ...carryRun, importsTried: prior + 1 }
  let completed: StoredMove['result']
  let markerSaved = true
  // 复制标签有同一份 sessionStorage。失败也保留递增的次数，迟到的旧文档不能抢下一次。
  const claimed = await updateMove(s, (row, store) => {
    if (row.result) { completed = row.result; return false }
    if (row.importClaimed && !canReclaim) return false
    // 存好本标签标记、共享事务尚未提交时刷新，已确认的尝试数会少一次。
    if (row.importsTried !== prior && !(prior > 0 && !row.importClaimed && row.importsTried === prior - 1)) return false
    markerSaved = persistRun(attempt, 'import')
    if (!markerSaved) return false
    store.put({ ...row, importsTried: prior + 1, importClaimed: true }, s.moveId)
    return true
  })
  if (claimed === null || !markerSaved) throw new Error(CARRY_PROGRESS_UNSAVED)
  if (completed) return { k: completed }
  if (!claimed) throw new Error(CARRY_UNCONFIRMED)
  publishCarry(attempt)
  try {
    if (!boundToTarget(d, s)) throw new Error('carry_no_target')
    beginImport()
    await d.importZip(s.fileId!)
    return { k: 'done' }
  } catch (err) {
    if (verifyRequired(err)) return { k: 'not_empty' }
    const code = (err as { code?: string } | null)?.code ?? (err as Error | null)?.message
    // 空间和忙碌检查在服务端接管文件前后都可能发生，收到这些拒绝后不能继续依赖旧 ID。
    const consumed = !!code && ['not_found', 'disk_full', 'unsupported_archive', 'backup_failed', 'busy'].includes(code)
    if (consumed) {
      delete s.fileId
      delete s.uploadId
    }
    const saved = !consumed || persistStaged(s)
    const released = await updateMove(s, (row, store) => {
      if (row.importsTried !== attempt.importsTried || !row.importClaimed) return false
      store.put({ ...row, importClaimed: false }, s.moveId)
      return true
    })
    if (!saved || !released) throw new Error(CARRY_PROGRESS_UNSAVED)
    throw err
  }
}

/** 搬数据这一刻在做什么（区 3 那一行状态文案） */
export function moveStepText(s: MoveStep): string {
  if (s === 'export') return t('正在导出这台电脑的记忆与聊天…')
  if (s === 'download') return t('正在把导出的包拿到手上…')
  if (s === 'switch') return t('正在切换到新的 Agent Computer…')
  if (s === 'status') return t('正在检查新电脑是否为空…')
  if (s === 'upload') return t('正在把记忆与聊天传到新电脑…')
  return t('正在恢复到新电脑…')
}
/** 结束语 / 失败原因：说清「现在数据在哪、旧主机还在不在」，不笼统说「失败」 */
export function moveDoneText(r: MoveResult): string {
  if (r.k === 'done') return t('记忆与聊天已经搬到新电脑。手机上停在设备页的话，重新扫一次码。')
  if (r.k === 'not_empty') return t('新电脑上已经有数据，这次没有覆盖它，先留着它自己的。')
  if (carryReadFailed(r.err)) return t('暂时读不到搬家进度，请重试。')
  if (carryLost(r.err)) return t('上次切换设备时这一页被换掉了，这次没有走完：重新贴一次新电脑的加入链接再切，数据包还在这台设备上。')
  if (packLost(r.err)) return t('搬家途中页面被刷新了，手上的包没能留下来：原来电脑上的记忆和聊天都还在，重新接回去再搬一次。')
  if (packUnsaved(r.err)) return t('这台设备没能保存数据包，仍连接原电脑。')
  if ((r.err as Error | null)?.message === CARRY_PROGRESS_UNSAVED) return t('这台设备没能保存搬家进度，尚未导入数据。')
  if (importUnconfirmed(r.err)) return t('上一次已经把包交给新电脑了，这次没有等到结果。到新电脑上确认一下，再决定要不要重试搬数据。')
  if (verifyRequired(r.err)) return t('新电脑上已经有数据，这次没有覆盖它，先留着它自己的。')
  if (r.step === 'export' || r.step === 'download') return t('没能拿到这台电脑的数据包，这次没有切换，什么都没动。')
  if (r.step === 'switch') return t('没能切换到新的 Agent Computer，原来的电脑和数据都还在。')
  if (r.step === 'status') return t('已切换到新的 Agent Computer，但无法确认它是否为空，未写入数据。')
  return t('数据还在手上，点「重试」接着传。')
}
/** 区 2 ① 「在聊天里让 Familiar 帮我配」写进主聊天草稿的那段话（填好不发送）：
 *  当前正在跑的这台 Familiar 自己就能 ssh 到新主机把服务端装好，用户只需要点一下。 */
export function configPrompt(): string {
  return [
    t('帮我切换 Agent Computer。请用 SSH 在新电脑上安装 Familiar 并接入。'),
    t('一、问我要新电脑的地址、SSH 端口和用户名（密码不要写在聊天里）。'),
    t('二、安装并启动 Familiar，等新的 Agent Computer 上线。'),
    t('三、装好后告诉我，我在 设置 › 设备 › 切换设备 里连接新的 Agent Computer，记忆和聊天会自动搬过去。'),
    t('换过去以后，手机和其他设备都连新的 Agent Computer；旧的这台先不动，等我确认。'),
  ].join('\n')
}
