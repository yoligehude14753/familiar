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
import { t } from './i18n'
import { NoiseSocket, PIN_MISMATCH, b64u } from './noise'
import type { LoginResult } from './types'
import { base32 } from './bytes'
import { httpFetch } from './http'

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
    if (e.code === 'unauthorized') return t('机器已经上线，但一次性登录凭据不对或已用过。重新生成安装命令，在那台机器上再运行一次。')
    if (e.code === 'node_taken') return t('这台电脑的旧登录还占着这台 Familiar，点「换一个设备标识重试」')
    if (e.code === 'device_removed') return t('这台设备已经被那台 Familiar 移除了，换不回原来的登录。请在已登录的设备上重新添加这台设备。')
    if (e.code === 'client_too_old') return t('这个 App 版本太旧，连不上现在的 Familiar。先把 App 升级到最新版，再重新生成安装命令。')
    if (e.code === 'wrong_core') return t('这台设备已经加入了另一台 Familiar。先在那一台上把它移除，再重新生成安装命令。')
    if (e.code === 'host_mismatch' || e.code === 'pin_mismatch') return t('连上的机器和刚装好的那台对不上，没有登录。重新生成安装命令再试。')
    if (e.code === 'bad_input') return t('丢了这次安装的一次性登录凭据（可能换了浏览器或标签页）。重新生成安装命令再试。')
    return t('机器已经上线，但登录它没有成功（{0}）。检查那台机器能不能访问外网，再点重试。', e.code)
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

export async function join(relay = relayUrl()): Promise<Join> {
  const r = await fetch(relay.replace(/\/+$/, '') + '/join', { method: 'POST', headers: { 'X-Platform-Token': relayJoinToken() } })
  if (r.status === 429) throw new Error('rate_limited')
  if (!r.ok) throw new Error('join ' + r.status)
  const j = await r.json()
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
      if (r.status === 410) { forgetJoin(); return { status: 'expired' } }
      if (r.status === 404) { forgetJoin(); return { status: 'not_found' } }
      if (!r.ok) throw new Error('wait ' + r.status)
      const w = await r.json()
      if (w.status === 'error' && typeof w.reason === 'string') return { status: 'error', reason: w.reason }
      if (w.status === 'ready') {
        await verifyHostId(w.host_id, w.core_pub)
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
  if (relay === 'released' || relay === 'none') return t('已从那台机器上卸载 Familiar，数据删掉了，服务停了。')
  return t('已从那台机器上卸载 Familiar，数据删掉了，服务停了。只是{0}', relay)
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

// ---- 运行主机（Agent Computer）：这台电脑自己当主机，还是连着一台外部主机（设备页状态卡、本页区 1 共用这一份判断）----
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
/** 外部主机在状态卡上怎么称呼：<relay>/h/<host_id> 只说域名，别的入口说 host:port（不露路径和令牌） */
export function runnerHost(url: string): string {
  let u: URL
  try { u = new URL(url) } catch { return url }
  return u.port ? `${u.hostname}:${u.port}` : u.hostname
}
export function runnerTitle(r: Runner): string {
  if (r.k === 'here') return t('这台电脑')
  // 无法从回环地址区分本机和隧道，直接列出机器名与在线状态。
  return !r.url || urlKind(r.url) === 'local' ? t('当前运行主机') : t('外部 Agent Computer')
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
export type MoveStaged = { name: string; zip: File; switched: boolean; uploadId?: string; fileId?: string }
let stagedMove: MoveStaged | null = null
/** 手上还留着的临时包（有它才值得给「重试」；没有就是从导出那一步从头再来） */
export const staged = (): MoveStaged | null => stagedMove
export function dropStaged() { stagedMove = null; forgetStaged() }

export type MoveResult = { k: 'done' } | { k: 'not_empty' } | { k: 'failed'; step: MoveStep; err: unknown }

// ---- 搬家的运行状态：跨挂载（P0 FIX-WEB-HANDOFF）----
// 切主机 = 换 Core = 新会话：这一页会被整段重挂（换会话 / 连接状态门 / 设置行重画都能把它换掉），
// 组件里的阶段和结果一个都活不下来。于是「导出完成 → 等新连接 → 上传 → 导入 → 报结果」这条链在新挂载的组件里没有恢复点：
// 既不继续也不报错（用户只看到「已连上新主机」，新主机却是空的）。阶段和结果放在这里——和 finishMove 同源、模块级，
// 页面每次挂载都从这里读，也从这里接着走（resumeCarry）。表在 carryState()，订阅 subscribeCarry。
export type CarryTarget =
  /** 首次加入：一次性 claim 还在这份内存里，同一次页面里还能重来一遍 */
  { k: 'adopt'; host_id: string; core_pub: string }
  /** 已经有会话（贴加入链接 / 地址直连接过一次）：按 base 认目标，重建的是「拿已存的会话当场用上」 */
  | { k: 'session'; url: string; host_id?: string }
export interface CarryState {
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
let carryRun: CarryState = { step: null, running: false, result: null, detail: null, importsTried: 0, target: null }
const carrySubs = new Set<() => void>()
/** 当前这一轮的快照（引用稳定：只在真的变了才换对象，useSyncExternalStore 才不会转圈） */
export const carryState = (): CarryState => carryRun
export function subscribeCarry(fn: () => void): () => void { carrySubs.add(fn); return () => { carrySubs.delete(fn) } }
function setCarry(p: Partial<CarryState>) { carryRun = { ...carryRun, ...p }; persistRun(); for (const f of [...carrySubs]) f() }
/** 这次要切到哪台：由真正的那一段 switchTo 写（知道落地地址 / claim 的只有它），重挂载后重建靠它 */
export function setCarryTarget(t: CarryTarget | null) { setCarry({ target: t }) }
/** 只切主机（没勾「自动把当前记忆与聊天带到新主机」）那一小段也要一行「正在切到新主机…」：借同一份 store，界面只有一个显示处 */
export function setCarryStep(s: MoveStep | null) { setCarry({ step: s }) }
/** 换一台主机从头开始：上一轮的结果 / 阶段都不再算数（暂存包由调用方 dropStaged 决定） */
export function resetCarry() { interruptedStep = null; setCarry({ step: null, running: false, result: null, detail: null, importsTried: 0, target: null }) }
/** 测试注入：把这一轮摆成「页面在搬家半路被换掉、旧挂载的 promise 再也不会回来」的样子。
 *  产品代码不用它——真实的重挂载由 resumeCarry 按 running / result 判断。 */
export function interruptCarry() { interruptedStep = carryRun.step; setCarry({ running: false, step: null }) }
/** 这一轮的失败是不是「页面被换掉、半路断了」（文案另说一句，不能当成 Core 的失败原因） */
export const carryLost = (e: unknown): boolean => (e as Error | null)?.message === CARRY_LOST
/** 这一轮的失败是不是「包交给新主机了、没等到结果」 */
export const importUnconfirmed = (e: unknown): boolean => (e as Error | null)?.message === CARRY_UNCONFIRMED
/** 这一轮的失败是不是「整页刷新把暂存包弄丢了」（数据还在旧主机上，什么都没写进新主机） */
export const packLost = (e: unknown): boolean => (e as Error | null)?.message === CARRY_PACK_LOST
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
const STAGE_ID = 'current'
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

/** 写 sessionStorage：存不上（隐私模式 / 配额）不算错，只是这次刷新接不上，别把搬家本身弄失败 */
function writeStore(k: string, v: unknown) {
  try { sessionStorage.setItem(k, JSON.stringify(v)) } catch { /* 存不上就算了 */ }
}
function readStore<T>(k: string): T | null {
  try { const raw = sessionStorage.getItem(k); return raw ? (JSON.parse(raw) as T) : null } catch { return null }
}
function clearStore(k: string) { try { sessionStorage.removeItem(k) } catch { /* 忽略 */ } }

/** 这一轮的状态落盘：running 一律存 false —— 刷新以后没有「正在跑」的那一轮了，它的 promise 跟着文档一起没了 */
function persistRun() {
  writeStore(RUN_KEY, {
    step: carryRun.running ? carryRun.step : carryRun.result ? null : interruptedStep,
    result: packResult(carryRun.result),
    detail: carryRun.detail,
    importsTried: carryRun.importsTried,
    target: carryRun.target,
  })
}
function persistStaged() {
  if (!stagedMove) return clearStore(STAGE_KEY)
  writeStore(STAGE_KEY, { name: stagedMove.name, switched: stagedMove.switched, ...(stagedMove.uploadId ? { uploadId: stagedMove.uploadId } : {}), ...(stagedMove.fileId ? { fileId: stagedMove.fileId } : {}) })
}
/** 暂存包作废：元数据和 IndexedDB 里的字节一起清（不留「重试」的假希望） */
function forgetStaged() {
  clearStore(STAGE_KEY)
  void idbOpen().then((db) => db && idbTx(db, 'readwrite', (s) => s.delete(STAGE_ID))).catch(() => {})
}

/** IndexedDB 的最小用法：一个库一个 store 一条记录。没有 IDB（老浏览器 / 单测的 node）就当存不上 */
function idbOpen(): Promise<IDBDatabase | null> {
  return new Promise((res) => {
    try {
      const g = globalThis as { indexedDB?: IDBFactory }
      if (!g.indexedDB) return res(null)
      const req = g.indexedDB.open(STAGE_DB, 1)
      req.onupgradeneeded = () => { try { req.result.createObjectStore(STAGE_STORE) } catch { /* 已经建过 */ } }
      req.onsuccess = () => res(req.result)
      req.onerror = () => res(null)
      req.onblocked = () => res(null)
    } catch { res(null) }
  })
}
function idbTx(db: IDBDatabase, mode: IDBTransactionMode, f: (s: IDBObjectStore) => void): Promise<boolean> {
  return new Promise((res) => {
    try {
      const tx = db.transaction(STAGE_STORE, mode)
      f(tx.objectStore(STAGE_STORE))
      tx.oncomplete = () => res(true)
      tx.onerror = () => res(false)
      tx.onabort = () => res(false)
    } catch { res(false) }
  })
}
/** 把包和它的元数据一起存下来（切主机之前就存，刷新以后还拿得回来） */
async function saveStaged(): Promise<void> {
  if (!stagedMove) return
  persistStaged()
  const db = await idbOpen()
  if (!db) return
  await idbTx(db, 'readwrite', (s) => s.put(stagedMove!.zip, STAGE_ID))
}
/** 页面挂载时先把上一轮的现场捞回来（幂等：刷新后只跑一次） */
let hydrated: Promise<void> | null = null
export function hydrateCarry(): Promise<void> {
  if (hydrated) return hydrated
  hydrated = (async () => {
    const run = readStore<{ step: MoveStep | null; result: PackedResult | null; detail: string | null; importsTried?: number; target: CarryTarget | null }>(RUN_KEY)
    if (run) {
      interruptedStep = run.result ? null : (run.step ?? null)
      carryRun = {
        step: null, running: false, result: unpackResult(run.result), detail: run.detail ?? null,
        importsTried: run.importsTried ?? 0, target: run.target ?? null,
      }
      for (const f of [...carrySubs]) f()
    }
    const meta = readStore<{ name: string; switched: boolean; uploadId?: string; fileId?: string }>(STAGE_KEY)
    if (!meta) return
    const db = await idbOpen()
    let blob: Blob | null = null
    if (db) blob = await new Promise<Blob | null>((res) => {
      try {
        const req = db.transaction(STAGE_STORE, 'readonly').objectStore(STAGE_STORE).get(STAGE_ID)
        req.onsuccess = () => res((req.result as Blob) ?? null)
        req.onerror = () => res(null)
      } catch { res(null) }
    })
    if (blob) stagedMove = { name: meta.name, zip: new File([blob], meta.name, { type: 'application/zip' }), switched: meta.switched, ...(meta.uploadId ? { uploadId: meta.uploadId } : {}), ...(meta.fileId ? { fileId: meta.fileId } : {}) }
    else interruptedStep = interruptedStep ?? 'export' // 元数据在、字节没了：包丢了，下面的 resumeCarry 会说清楚
  })()
  return hydrated
}

export interface MoveDeps {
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

/** 唯一入口（首次 + 一键重试都走它）：手上没有暂存包就从旧主机导出开始，有就从断点接着来。
 *  onPhase 只是给界面显示「现在在做哪一步」，不参与判断。 */
export function moveData(d: MoveDeps, o: { onPhase?: (s: MoveStep) => void } = {}): Promise<MoveResult> {
  return stagedMove ? finishMove(d, o) : collectMove(d, o)
}

/** 搬数据这一刻在哪一步 / 结束语另外那两个本地标记：界面文案的唯一处 */
export interface CarryOpts {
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
  interruptedStep = null
  setCarry({ running: true, step: staged() ? 'status' : 'export', result: null, detail: null, importsTried: 0 })
  return drive(d, o)
}

/** 页面被换掉（重挂载���整页刷新）以后从 store 接着走，而不是从零开始：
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
  if (carryRun.importsTried > 0 && s) {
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
  setCarry({ running: true, step: s.switched ? 'status' : 'switch', result: null, detail: null })
  return drive(d, o)
}

/** 跑一轮并把结果落到 store：moveData 本身不抛（各步都在自己的 try 里），真抛了也要落成一句能看的话，不许静默 */
async function drive(d: MoveDeps, o: CarryOpts): Promise<MoveResult> {
  let r: MoveResult
  try {
    r = await moveData(d, { onPhase: (s) => { setCarry({ step: s }); o.onStep?.(s) } })
  } catch (err) {
    r = { k: 'failed', step: carryRun.step ?? 'export', err }
  }
  setCarry({ step: null, running: false, result: r, detail: failDetail(r, o) })
  return r
}

/** 失败那句「为什么」：本地标记各说一句（数据在哪 / 下一步做什么），其余交给调用方按真实错误翻译 */
function failDetail(r: MoveResult, o: CarryOpts): string | null {
  if (r.k !== 'failed') return null
  if (carryLost(r.err)) return t('上一轮切主机时这一页被换掉了，没走完：重新贴一次新主机的加入链接再切，数据包还在这台设备上。')
  if (packLost(r.err)) return t('搬家途中页面被刷新了，手上的包没能留下来：旧主机上的记忆和聊天都还在，重新接回去再搬一次。')
  if (importUnconfirmed(r.err)) return t('上一次已经把包交给新主机，没等到结果。先去新主机上看看有没有这些聊天，再决定要不要重试。')
  if (verifyRequired(r.err)) return t('新主机上已经有数据（不是空白库），这次没有覆盖它。')
  return o.reasonOf ? o.reasonOf(r.err) : null
}

/** 切离前的准备：先在旧主机上导出并把包拿到手上。这一步失败等于什么都没发生，旧主机照常用 */
async function collectMove(d: MoveDeps, o: { onPhase?: (s: MoveStep) => void }): Promise<MoveResult> {
  o.onPhase?.('export')
  let name: string, url: string
  try {
    const e = await d.exportOld()
    url = e.url
    name = e.name || 'Familiar.zip'
  } catch (err) { return { k: 'failed', step: 'export', err } }
  // 包必须在切主机之前拿到：切走以后旧主机就不在这条连接上了
  let zip: File
  o.onPhase?.('download')
  try { zip = await d.download(url, name) } catch (err) { return { k: 'failed', step: 'download', err } }
  stagedMove = { name, zip, switched: false }
  await saveStaged() // 切主机之前先落盘：切过去那一下客户端可能整页刷新（hello_ok.reset），刷新以后包还得拿得回来
  return finishMove(d, o)
}

/** 从暂存接着走：切主机 → 只为空白库写入 → 清暂存 */
async function finishMove(d: MoveDeps, o: { onPhase?: (s: MoveStep) => void }): Promise<MoveResult> {
  const s = stagedMove!
  if (!s.switched) {
    o.onPhase?.('switch')
    try { await d.switchTo() } catch (err) { return { k: 'failed', step: 'switch', err } }
    s.switched = true // 从这里起才算真的换了主机
    persistStaged()
  }
  o.onPhase?.('status')
  let empty: boolean
  try { empty = await d.isEmpty() } catch (err) { return { k: 'failed', step: 'status', err } }
  if (!empty) { dropStaged(); return { k: 'not_empty' } } // 新主机上已经有东西：留它自己的，不覆写
  if (!s.fileId) {
    o.onPhase?.('upload')
    try {
      s.fileId = await d.upload(s.zip, { ...(s.uploadId ? { uploadId: s.uploadId } : {}), onUploadId: (u) => { if (u) { s.uploadId = u; persistStaged() } } })
      persistStaged()
    } catch (err) { return { k: 'failed', step: 'upload', err } }
  }
  o.onPhase?.('import')
  setCarry({ importsTried: carryRun.importsTried + 1 }) // 写操作记一笔：跨挂载恢复时靠它决定「不再自动导一次」
  try { await d.importZip(s.fileId) } catch (err) {
    // 新主机不是空白库（契约 3 只给空白库免「先验证身份」）：这是「不覆写」，不是失败——
    // 留着它自己的数据，包也不再留（再去导一次只会被同一句拒掉）。
    if (verifyRequired(err)) { dropStaged(); return { k: 'not_empty' } }
    return { k: 'failed', step: 'import', err }
  }
  dropStaged()
  return { k: 'done' }
}

/** 搬数据这一刻在做什么（区 3 那一行状态文案） */
export function moveStepText(s: MoveStep): string {
  if (s === 'export') return t('正在导出这台主机的记忆与聊天…')
  if (s === 'download') return t('正在把导出的包拿到手上…')
  if (s === 'switch') return t('正在切到新主机…')
  if (s === 'status') return t('正在看新主机是不是空白库…')
  if (s === 'upload') return t('正在把记忆与聊天传到新主机…')
  return t('正在恢复到新主机…')
}
/** 结束语 / 失败原因：说清「现在数据在哪、旧主机还在不在」，不笼统说「失败」 */
export function moveDoneText(r: MoveResult): string {
  if (r.k === 'done') return t('记忆与聊天已经搬到新主机。手机上停在设备页的话，重新扫一次码。')
  if (r.k === 'not_empty') return t('新主机上已经有数据，这次没有覆盖它，先留着它自己的。')
  if (carryLost(r.err)) return t('上一轮切主机时这一页被换掉了，这次没有走完：重新贴一次新主机的加入链接再切，数据包还在这台设备上。')
  if (packLost(r.err)) return t('搬家途中页面被刷新了，手上的包没能留下来：旧主机上的记忆和聊天都还在，重新接回去再搬一次。')
  if (importUnconfirmed(r.err)) return t('上一次已经把包交给新主机了，这次没有等到结果。到新主机上确认一下，再决定要不要重试搬数据。')
  if (verifyRequired(r.err)) return t('新主机上已经有数据，这次没有覆盖它，先留着它自己的。')
  if (r.step === 'export' || r.step === 'download') return t('没能拿到这台主机的数据包，这次没有切换，什么都没动。')
  if (r.step === 'switch') return t('没能切到新主机，旧的运行主机和数据都还在。')
  if (r.step === 'status') return t('已经切过去了，但没确认新主机是不是空白库，先没往里写。')
  return t('数据还在手上，点「重试」接着传。')
}
/** 区 2 ① 「在聊天里让 Familiar 帮我配」写进主聊天草稿的那段话（填好不发送）：
 *  当前正在跑的这台 Familiar 自己就能 ssh 到新主机把服务端装好，用户只需要点一下。 */
export function configPrompt(): string {
  return [
    t('帮我把运行主机换到另一台电脑：用 SSH 在那台机器上装好 Familiar，让它加入这台 Familiar。'),
    t('一、问我要新主机的地址、SSH 端口和用户名（密码不要写在聊天里）。'),
    t('二、在那台机器上装好 Familiar 并启动，等它上线。'),
    t('三、装好后告诉我，我在 设置 › 运行主机（Agent Computer）里点「切换主机」，记忆和聊天会自动搬过去。'),
    t('换过去以后，手机和其他设备都连新主机；旧的这台先不动，等我确认。'),
  ].join('\n')
}
