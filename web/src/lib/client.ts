// Core 连接：HTTP 免口令自动登录/刷新 + WS hello/req/res/event，last_seq 续推；连之前名册全部并发探测选路（./net pickRoute：档位先、同档按质量），
// 连着时定时 / 当前入口变差 / 名册变了再比一次，明显更好就等空闲换过去（recheck，docs/design/conn-route.md）
// 存活检测与重连节奏见 ./net（入站帧即存活、回复中 2 s 无帧补 ping、3 s 无回应判死；断开先立即重连再 0.5 s 起退避；online / 回前台立刻探测）
import { nodeId, persistSession, saveSession, loadSession, nativeCoreBase, isElectronShell, isIosShell, isMacShell, isAndroidShell, isNativeTransportShell, isNative, onNativeSession, appVersion, customEntry, nativePost, nativeCall, subscribeNativeTransportPush, shellCan, setTicketSource, nativeTransportDescriptor, type CustomEntry, type NativeSession, type StoredSession } from './bridge'
import { NativeTransport, nativeAuthLogin, nativeAuthDevice, nativeAuthRefresh } from './transport/nativeTransport'
import { normalizeStatePayload } from './transport/contract'
import { TransportError, type TransportWsHandle } from './transport/types'
import { handleNotifyEvent, noteCoreNow, onNotifyConnected, onNotifyDisconnected } from './notifyPrefs'
import { onAgentRelayConnected, relayEvent } from './agentRelay'
import type { EventFrame, LoginResult } from './types'
import { t as tr, lang } from './i18n'
import { Liveness, NET, PROTO, ROUTE, RETRY_LATER_BACKOFF_MS, RETRY_LATER_CODES, RouteStats, betterKnown, dropCountsAgainstRoute, helloTimeoutFor, isReadMethod, isRelayUrl, jitteredBackoff, pickRoute, probeHealth, protoIssue, raceAlternate, resendSafe, shouldSwitch } from './net'
import { NoiseSocket, PIN_MISMATCH, b64u } from './noise'
import { Tunnel, hasTunnel, openTunnelWsHandle, setTunnel, setTunnelTransport, tunnelFetch } from './tunnel'
import { bulkMinBytes, directBase, useSecondConn } from './bulkRoute'
import { bindBulk } from './bulkConn'
import { clientConfig } from './clientConfig'
import { clearDeviceSecret, loadDeviceSecret, saveDeviceSecret } from './deviceSecret'
import { trackJobs } from './jobs'
import { userErrorByCode } from './errors'
import { bootClear } from './bootCache'
import { SITE_URL } from './endpoints'
import { clearRejected, mismatch, rejectUrl, withoutRejected } from './binding'
import { DEVICE_LIMIT_TEXT, failureCode, httpFetch, interceptFailure, isAuthzCode, classifyFailure } from './http'
import { useEffect, useState } from 'react'

export type ConnState = 'idle' | 'connecting' | 'connected' | 'reconnecting' | 'local'
/** error 只是原因代号（lost 断线 / auth 登录失效且自动重登也失败），界面不显示原文、地址和次数（A:chat-status S10） */
/** fails：本轮连续失败次数（连上清零），连接条据此判断「连不上」（onboarding-empty §8.1 S5） */
/** error = 'removed'：这台设备已在设备页被移除（settings-devices §7.4），不再自动重连，App 显示「已移除」整屏；
 *  'client_too_old' / 'core_too_old'：协议版本对不上（net.ts protoIssue），停在说明该升级哪一端的整屏，用户升级后点重试 */
export interface ConnInfo { state: ConnState; coreId?: string; retryIn?: number; error?: ConnError; role?: string; fails?: number
  hostId?: string
  backOnCloudAt?: number
  /** hello_ok.naming_asked：这台 Core 问过称呼没有；没连上过时 undefined（components/Naming.tsx 据此决定首次引导那一屏要不要出） */
  namingAsked?: boolean
  /** hello_ok.credential_masking：聊天里的密码 / 验证码会不会被 Core 隐去；旧 Core 不带时 undefined，按会隐去 */
  credentialMasking?: boolean
  /** 计划内重启（core.restarting / hello_ok.restarting，proto/CONTRACT.md）：soon = 准备重启中，顶部提示「服务即将重启…」；
   *  now = Core 正在关停或刚断开，断线这段显示「Familiar 正在升级，马上回来」而不是连不上；重新连上清掉 */
  restarting?: 'soon' | 'now'
  /** hello_ok.client_config 带 orchestration 段：新 Core 设置页才调 orchestration.get / set（老版本 Core 没有这个方法） */
  orchestration?: boolean }

/** core.restarting 的 phase → ConnInfo.restarting：draining / ready 准备中，stopping 正在关停，cancelled 撤销 */
export function restartPhase(phase: unknown): ConnInfo['restarting'] {
  return phase === 'cancelled' ? undefined : phase === 'stopping' ? 'now' : 'soon'
}

/** hello_ok.client_config 有没有带 orchestration 能力段（新 Core 带 {values:{orchestration:{unlimited}}, rev}；老版本 Core 不带） */
export function clientConfigSupportsOrchestration(raw: unknown): boolean {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return false
  const cc = raw as Record<string, unknown>
  const values = cc.values && typeof cc.values === 'object' && !Array.isArray(cc.values) ? cc.values as Record<string, unknown> : cc
  const orchestration = values.orchestration
  return !!orchestration && typeof orchestration === 'object' && typeof (orchestration as { unlimited?: unknown }).unlimited === 'boolean'
}

type Listener = (e: EventFrame) => void
type Pending = { resolve: (v: any) => void; reject: (e: Error) => void; timer: number }
type BusyTurn = { session?: string; ids: string[]; earlyDone?: { session: string; ids: string[] }[] }
const BACKGROUND_TURNS = new Set(['proactive', 'proactive_work', 'handoff', 'schedule', 'subagent', 'workflow', 'todo'])

/** message 是给用户看的话（按 code 映射，lib/errors.ts）；Core 原文只存 raw 并写 console.warn，不上屏 */
/** 换路断开后等重新连上的最长时间，再补发安全的请求 */
const RESEND_WAIT_MS = 15_000

export class CoreError extends Error {
  /** true = 这个错误是 Core 在 res 帧里回的（不是本地等超时 / 掉线）：timeout / too_large / overloaded 只有这种才自动重试 */
  remote = false
  /** data：Core 回的 error 对象原样（除 code / message 外的结构化字段，如 voice.dictation.start 的 model） */
  constructor(public code: string, public raw = '', shown?: string, public data?: Record<string, unknown>) {
    super(shown ?? userErrorByCode(code))
    if (raw) console.warn('[pam]', code, raw)
  }
}

/** Contract v1 platform detection: native transport shells report their injected platform (windows/linux/android/macos);
 *  legacy Electron shells reporting no transport keep legacy 'web' behavior. */
export const platform = () => {
  const injected = (window as any).__PAM_NATIVE__?.platform
  if (isIosShell()) return 'ios'
  if (isAndroidShell()) return 'android'
  if (isMacShell()) return 'macos'
  if (isElectronShell() && isNativeTransportShell() && (injected === 'windows' || injected === 'linux')) return injected
  if (isElectronShell()) return 'web'
  return 'web'
}
/** 设备页只分手机 / 电脑（settings-devices §8.2）：Android/iOS 壳是手机，其余壳是电脑；浏览器按 UA */
export const deviceFamily = (): 'phone' | 'computer' => (isIosShell() || isAndroidShell() || (!isNative() && /Android|iPhone|iPad|Mobile/.test(navigator.userAgent)) ? 'phone' : 'computer')

/** 连接条 / 整屏按它说原因：needs_join = 这台设备不能自己进来（公网入口 / 凭据失效 / 被移除），要一条加入链接（ReconnectGate）；
 *  lan_only = 这台 Familiar 只允许局域网；too_many = 请求太频繁（429）。后两种照常退避重试 */
export type ConnError = 'lost' | 'auth' | 'removed' | 'needs_join' | 'lan_only' | 'too_many' | 'client_too_old' | 'core_too_old' | 'wrong_core'

/** 这台设备已被移除（login 403 device_removed）：不再自动重试，等用户点「重新连接」（autoLogin(base, true)） */
export class DeviceRemovedError extends Error { constructor() { super('device_removed') } }
/** 公网入口进来、这台 Familiar 只允许局域网（403 lan_only） */
export class LanOnlyError extends Error { constructor() { super('lan_only') } }
/** 设备数已到上限（login 403 device_limit，B1 / 契约第 1 条）：**不是** AuthN，已有会话与凭据一律不动，
 *  只是这台机器现在加不进来。code / raw 两个字段让 errors.userMessage 直接用它这句人话上屏
 *  （同一句文案的真源在 http.authzText 的 DEVICE_LIMIT_TEXT，这里不抄第二份）。 */
export class DeviceLimitError extends Error {
  readonly code = 'device_limit'
  readonly raw = ''
  constructor() { super(DEVICE_LIMIT_TEXT) }
}
/** 这台设备加入的不是这台 Familiar（Core 回 409 wrong_core，或登录响应 / hello_ok 的 host_id 和绑定的对不上）：不存会话、不换过去，停下来让用户选（docs/design/one-core-per-user.md） */
export class WrongCoreError extends Error { constructor(public hostId?: string, public url?: string) { super('wrong_core') } }
/** 请求太频繁（429 too_many）：wait_s 是 Core 说还要等几秒（老 Core 不给） */
export class TooManyError extends Error { constructor(public waitS?: number) { super('too_many') } }

/** 登录类失败按 Core 的错误码分开（login / refresh / device 共用）；不是这几种返回 null */
async function loginFailure(r: Response): Promise<Error | null> {
  const err = r.status === 403 || r.status === 409 || r.status === 429 ? (await r.clone().json().catch(() => null))?.error : undefined
  const code = err?.code
  if (r.status === 409 && code === 'wrong_core') return new WrongCoreError(typeof err?.host_id === 'string' ? err.host_id : undefined, r.url ? r.url.replace(/\/v1\/auth\/[a-z_]+$/, '') : undefined)
  if (r.status === 403 && code === 'device_removed') return new DeviceRemovedError()
  if (r.status === 403 && code === 'lan_only') return new LanOnlyError()
  // 新增设备超上限：403 但**不清会话**（老设备还在用，凭什么被踢回配对页）；由拦截器弹一句友好提示
  if (r.status === 403 && code === 'device_limit') { interceptFailure(403, 'device_limit'); return new DeviceLimitError() }
  if (r.status === 429) { const s = Number(err?.retry_after_s); return new TooManyError(Number.isFinite(s) && s > 0 ? s : undefined) }
  return null
}

/** 设备已绑定的那台 Familiar（会话里的 host_id）；没有会话 / 老会话没有为 undefined。登录 / 刷新 / 申请都带上它，Core 不是这台就拒绝 */
async function boundNow(): Promise<string | undefined> {
  return (await loadSession().catch(() => null))?.host_id || undefined
}
/** 登录响应的 host_id 和绑定的对不上（老 Core 不核对 bound 时的兜底）：不存会话 */
function checkBound(bound: string | undefined, res: { host_id?: string }, url?: string) {
  if (mismatch(bound, res.host_id)) throw new WrongCoreError(res.host_id, url)
}

/** 失败对应的连接条原因（ensureSession / PreChat 也用） */
export function failureReason(e: unknown): ConnError | undefined {
  return e instanceof LanOnlyError ? 'lan_only' : e instanceof TooManyError ? 'too_many' : e instanceof NeedsJoinError ? 'needs_join' : undefined
}

/** 这台设备不能自己换到令牌（公网入口没凭据、凭据不认了、被移除）：只能拿一条加入链接重新接入（components/ReconnectGate.tsx）。
 *  口令、恢复码、6 位跨设备确认都已物理删除，这条之外没有别的进门方式。 */
export class NeedsJoinError extends Error { constructor() { super('needs_join') } }

/** 本机免登录：Core 开了 [auth] auto_login 且这次请求真从本机发来时，直接换令牌；没有本地令牌、令牌失效时都走这里。
 *  signal：首次连接页「立即重试」用来中止挂着的请求；另有 10 s 超时，对端不响应时不会一直挂着（onboarding-empty §8.4）
 *  bound：null = 用户明确选了「换到这个 Familiar」，不带绑定；省略 = 用会话里记的那台 */
export async function autoLogin(base: string, opts: { signal?: AbortSignal; bound?: string | null } = {}): Promise<StoredSession> {
  const s = await requestLogin(base, opts)
  if (opts.signal?.aborted) throw new DOMException('Aborted', 'AbortError')
  await persistSession(s)
  saveDeviceSecret(s.device_secret)
  return s
}

function mapNativeAuthError(e: unknown): Error {
  const code = e instanceof TransportError ? e.code : (e && typeof e === 'object' && typeof (e as { code?: unknown }).code === 'string' ? String((e as { code: string }).code) : '')
  if (code === 'device_removed') return new DeviceRemovedError()
  if (code === 'lan_only') return new LanOnlyError()
  if (code === 'too_many') return new TooManyError()
  if (code === 'wrong_core') return new WrongCoreError()
  if (code === 'needs_join' || code === 'unauthorized' || code === 'token_expired' || code === 'token_invalid' || code === 'invalid_session') return new NeedsJoinError()
  return e instanceof Error ? e : new Error(code || 'native_auth_failed')
}

/** Contract v1 native auth reply -> Web session. Never fabricate empty refresh_token/device_secret: native owns them. */
function nativeStoredSession(ns: NativeSession, base: string, nodeIdOverride?: string): StoredSession {
  const out: Record<string, unknown> = {
    ...ns,
    access_token: ns.access_token,
    owner_id: ns.owner_id ?? '',
    expires_in: ns.expires_in ?? 0,
    roster: ns.roster ?? [],
    base,
    node_id: ns.node_id || nodeIdOverride || nodeId(),
    saved_at: Date.now(),
  }
  if (!ns.refresh_token) delete out.refresh_token
  if (!ns.device_secret) delete out.device_secret
  return out as unknown as StoredSession
}

/** 只取登录响应。试连新主机时连同源 Set-Cookie 也不能提前覆盖当前设备凭据。 */
async function requestLogin(base: string, opts: { signal?: AbortSignal; bound?: string | null; candidate?: boolean }): Promise<StoredSession> {
  const { signal, bound } = opts
  base = base.replace(/\/$/, '')
  const host = bound === null ? undefined : bound || await boundNow()
  if (isNativeTransportShell()) {
    if (signal?.aborted) throw new DOMException('Aborted', 'AbortError')
    try {
      const ns = await nativeAuthLogin({ base, node_id: nodeId(), display_name: displayName(), device_family: deviceFamily(), ...(host ? { bound: host } : {}) })
      if (signal?.aborted) throw new DOMException('Aborted', 'AbortError')
      checkBound(host, ns, base)
      return nativeStoredSession(ns, base)
    } catch (e) {
      throw mapNativeAuthError(e)
    }
  }
  if (signal?.aborted) throw new DOMException('Aborted', 'AbortError')
  const node_id = nodeId()
  // 不用 AbortSignal.any / timeout：旧版 WKWebView（Safari < 17.4）没有
  const ac = new AbortController()
  const abort = () => ac.abort()
  const to = setTimeout(abort, 10000)
  signal?.addEventListener('abort', abort, { once: true })
  const r = await fetch(base + '/v1/auth/login', {
    method: 'POST', headers: { 'content-type': 'application/json' },
    signal: ac.signal, credentials: opts.candidate ? 'omit' : 'same-origin',
    body: JSON.stringify({ node_id, platform: platform(), display_name: displayName(), device_family: deviceFamily(), ...(host ? { bound: host } : {}) }),
  }).finally(() => { clearTimeout(to); signal?.removeEventListener('abort', abort) })
  const fail = await loginFailure(r)
  if (fail) throw fail
  // 401 才是 AuthN：这台设备不免登录（公网入口、没有凭据的新设备）——只能去拿加入链接
  if (r.status === 401) throw new NeedsJoinError()
  // 503 要看码：not_configured（没开 auto_login）确实只能去拿加入链接；
  // 没有码的 5xx（Core 正在重启、前面挡着网关）是对面坏了，不是这台设备不被认，按可重试的失败处理。
  // 以前这里把 401 和 503 一起当 NeedsJoinError，一次 Core 重启就把所有人清态踢回配对页（规范 §2.2 契约 A 的兜底红线）。
  if (r.status === 503 && (await failureCode(r)) === 'not_configured') throw new NeedsJoinError()
  if (!r.ok) throw Object.assign(new Error('auto_login ' + r.status), { status: r.status }) // 只在 main.tsx 重试循环里被吞掉，不上屏
  const res: LoginResult = await r.json()
  checkBound(host, res, base)
  return { ...res, base, node_id, saved_at: Date.now() }
}

/** 种 cookie 这一下的上限：跨域（局域网 IP、公网入口）时 credentials:'same-origin' 根本种不上，
 *  而浏览器要等到 TCP / TLS 彻底失败才肯回来——曾经把「经中继加入成功」这一步卡了几十秒（P0）。超时静默跳过。 */
export const PLANT_COOKIE_TIMEOUT_MS = 3_000

/** 加入链接 / 凭据登录拿到 device_secret 之后，静默调一次 POST /v1/auth/device 把 HttpOnly cookie（pam_device）种下：
 *  H5 清光 localStorage / IndexedDB 后靠它无感自愈（docs/design/device-secret.md）。失败不影响这次登录。
 *  display_name 与登录 / 加入握手同源（原生壳用 __PAM_NATIVE__.display_name，浏览器按 UA 兜底），
 *  以前这里漏传导致 Core 用 node_id 把配对时记下的设备名冲掉（E2E-Sunny）。
 *  timeoutMs 只给单测压时间用；调用方一律用默认值。 */
export async function plantDeviceCookie(base: string, secret: string | undefined, timeoutMs = PLANT_COOKIE_TIMEOUT_MS): Promise<void> {
  if (!secret || isNativeTransportShell()) return
  // 不用 AbortSignal.timeout / any：旧版 WKWebView（Safari < 17.4）没有
  const ac = new AbortController()
  const to = setTimeout(() => ac.abort(), Math.max(0, timeoutMs))
  try {
    await fetch(base.replace(/\/$/, '') + '/v1/auth/device', {
      method: 'POST', headers: { 'content-type': 'application/json' }, credentials: 'same-origin', signal: ac.signal,
      body: JSON.stringify({ secret, node_id: nodeId(), platform: platform(), display_name: displayName(), device_family: deviceFamily() }),
    })
  } catch { /* 种不上 / 超时（AbortError）就照常靠 localStorage 那张凭据 */ } finally { clearTimeout(to) }
}

/** 两条公网入口（与 Android AuthApi、macOS Store 同值）。
 *  EDGE_CORE_URL 是原来的官方备用线路（Oracle edge1，sslip.io 内嵌 IP）——那条口 2026-12 已下线，官方现在只有 SITE_URL 一条公网入口。
 *  常量与 FACTORY / devices 里的「备用线路」标注留着：名册排序与标签的代码路径和测试还按两条入口写，值换成 RFC 5737 的 TEST-NET-3 地址，
 *  它不可路由，不会被真的当成 Core 连；等名册那边确认备用线路不再回来，这条常量连同标注一起删。 */
export const PUBLIC_CORE_URL = SITE_URL
export const EDGE_CORE_URL = 'https://familiar.203-0-113-7.sslip.io:8443'

/** 同一台设备用本地凭据换一对令牌（POST /v1/auth/device，docs/design/device-secret.md）。
 *  没凭据、或 Core 不认这张凭据（401）时返回 null，调用方落回自动登录 / 口令 / 确认码那条老路。
 *  成功时 Core 会顺手把新的凭据同时种进 cookie，并回一个 node_id（以凭据里记的为准：端上可能只丢了一部分存储）。 */
export async function deviceLogin(base: string, signal?: AbortSignal): Promise<StoredSession | null> {
  // 本地凭据没有也照样试一次：HttpOnly cookie（pam_device）可能还在——清缓存通常不动它，
  // 而"同一台手机不该重新配"正是靠它。没有 cookie 时这一下就是 401，代价一次请求。
  const secret = await loadDeviceSecret()
  base = base.replace(/\/$/, '')
  const host = await boundNow()
  if (isNativeTransportShell()) {
    if (signal?.aborted) return null
    try {
      const ns = await nativeAuthDevice({ secret: secret ?? '', base, node_id: nodeId(), display_name: displayName(), ...(host ? { bound: host } : {}) })
      if (signal?.aborted) return null
      checkBound(host, ns, base)
      const node = ns.node_id || nodeId()
      if (ns.node_id) { try { localStorage.setItem('pam.node_id', ns.node_id) } catch { /* ignore */ } }
      const s = nativeStoredSession(ns, base, node)
      saveSession(s)
      return s
    } catch (e) {
      if (e instanceof WrongCoreError) throw e
      return null
    }
  }
  const ac = new AbortController()
  const to = setTimeout(() => ac.abort(), 10000)
  signal?.addEventListener('abort', () => ac.abort(), { once: true })
  try {
    const r = await fetch(base + '/v1/auth/device', {
      method: 'POST', headers: { 'content-type': 'application/json' }, signal: ac.signal, credentials: 'same-origin',
      body: JSON.stringify({ secret, node_id: nodeId(), platform: platform(), display_name: displayName(), device_family: deviceFamily(), ...(host ? { bound: host } : {}) }),
    })
    // 401 才是「这张凭据不认了」：丢掉它，别再拿它反复试。
    // 403 是授权类拒绝（只允许局域网 / 设备被移除 / 围栏），凭据本身没问题——清了它，用户下次还得重新配对，
    // 而这一趟本来会被 loginFailure 分开抛成 LanOnlyError / DeviceRemovedError（规范 §2.2 契约 A：403 不清态）。
    if (r.status === 401) { clearDeviceSecret(); return null }
    if (r.status === 403) return null
    if (!r.ok) return null
    const res = await r.json() as LoginResult
    checkBound(host, res, base)
    saveDeviceSecret(res.device_secret)
    const node = res.node_id || nodeId()
    if (res.node_id) { try { localStorage.setItem('pam.node_id', res.node_id) } catch { /* ignore */ } }
    const s: StoredSession = { ...res, base, node_id: node, saved_at: Date.now() }
    saveSession(s)
    return s
  } catch (e) {
    // 落到别的 Familiar 上了不静静吞掉：和别的通道一样整屏让用户选（docs/design/one-core-per-user.md）
    if (e instanceof WrongCoreError) throw e
    return null
  } finally { clearTimeout(to) }
}

/** 浏览器沿用当前站点。包内页面只连接壳中明确选定的 Core。 */
export const defaultBase = () => (location.protocol.startsWith('http') ? location.origin : nativeCoreBase())

// ---- D12 / 契约 2：中继上换令牌（Noise WS 的 hello 换 hello_ok.auth）----
// 中继只认 Noise WS（<relay>/h/<host_id>，HTTP 打不过去），所以「出门 >12h」时 HTTP /v1/auth/refresh 没有可用地址：
// 客户端直接在 Noise 连接的首帧 hello 里带 refresh_token（不带 access_token）换一对新令牌，回 4401 再用 device_secret 重连一次。
/** 换令牌用的那条连接（lib/noise.ts 的 NoiseSocket 装成 WebSocket 的样子；测试塞假连接） */
export type RefreshSocket = {
  onopen: (() => void) | null
  onmessage: ((m: { data: string }) => void) | null
  onclose: ((e: { code: number }) => void) | null
  send(s: string): void
  close(code?: number): void
}
export type RefreshSocketFactory = (url: string) => RefreshSocket
/** 换到了新会话 / 两张凭据都不认了（要重新拿一条加入链接）/ null = 连不上、超时、对端没给出结论（退避重试，别惊动人） */
export type NoiseRefresh = { res: LoginResult } | { rejected: true } | null
/** 凭据被拒的关闭码（同握手期 authBad 那一组：4401 unauthorized / 4001 / 1008） */
const AUTH_CLOSE_CODES = [4401, 4001, 1008]

/** 在 Noise WS 上换一对令牌（契约 2）：先带 refresh_token，被拒了再带 device_secret 重连一次；
 *  拿到的就是 hello_ok.auth（access_token / refresh_token / expires_in / roster / core_pub / host_id …），由调用方落盘。
 *  url 是中继入口（http(s)://<relay>/h/<host_id>），pin 是登录时拿到的 Core 公钥。
 *  每次都只用一条短连接：换到令牌后照常走既有的连接流程（hello_ok 的处理只有 connect() 一份，不抄第二套）。 */
export async function refreshOverNoise(o: {
  url: string
  pin: Uint8Array
  session: { node_id: string; host_id?: string; refresh_token: string; device_secret?: string }
  /** 显式覆盖仅用于调用方已识别当前设备的情况，null 禁止回退。 */
  deviceSecret?: string | null
  open?: RefreshSocketFactory
}): Promise<NoiseRefresh> {
  const open = o.open ?? ((u: string) => new NoiseSocket(u, o.pin))
  const hello = (cred: { refresh_token: string } | { device_secret: string }) => JSON.stringify({
    type: 'hello', ...cred, node_id: o.session.node_id, bound: o.session.host_id || undefined,
    platform: platform(), display_name: displayName(), device_family: deviceFamily(),
    proto: PROTO, stream_modes: ['v2'], build: helloBuild() || undefined, route: 'relay',
  })
  /** 一条连接换一次：hello_ok 带 auth 就是换到了；错误帧 / 4401 是这张凭据不认了；其余（超时、连不上、对端忙）算没换成 */
  const attempt = (cred: { refresh_token: string } | { device_secret: string }) => new Promise<NoiseRefresh>((resolve) => {
    let sock: RefreshSocket
    try { sock = open(o.url.replace(/^http/, 'ws') + '/v1/noise') } catch { resolve(null); return }
    let done = false
    let timer = 0
    const finish = (r: NoiseRefresh) => { if (done) return; done = true; clearTimeout(timer); try { sock.close() } catch { /* 已关 */ } resolve(r) }
    timer = setTimeout(() => finish(null), helloTimeoutFor(o.url)) // 先等 Noise 握手（中继那条路要绕一次）
    sock.onopen = () => {
      clearTimeout(timer)
      timer = setTimeout(() => finish(null), NET.authTimeoutMs) // 握手完成后的往返按刷新请求的上限
      sock.send(hello(cred))
    }
    sock.onmessage = (m) => {
      let f: any
      try { f = JSON.parse(m.data) } catch { return }
      if (f.type === 'hello_ok') { finish(f.auth?.access_token ? { res: f.auth as LoginResult } : { rejected: true }); return }
      if (f.type !== 'error') return
      const code = String(f?.error?.code ?? f?.code ?? '')
      // 只有「这张凭据不认了」才算 rejected（换下一张）；too_many / bad_request 之类的码只说明这次没换成
      finish(classifyFailure(undefined, code) === 'authn' || /unauthor|auth|token|secret/i.test(code) ? { rejected: true } : null)
    }
    sock.onclose = (e) => finish(AUTH_CLOSE_CODES.includes(e?.code ?? 0) ? { rejected: true } : null)
  })
  const first = await attempt({ refresh_token: o.session.refresh_token })
  if (first && 'res' in first) return first
  if (!first) return null // 连不上 / 超时：不是凭据的事，别拿设备凭据去烧
  // 刷新令牌也过期了（或上次旋转的回包丢在路上）：用设备凭据再来一次（契约 2）
  // 固定页面源下，未分主机的浏览器缓存可能属于上一台电脑，只能取当前绑定里的凭据。
  const secret = o.deviceSecret !== undefined ? o.deviceSecret
    : location.protocol === 'app:' ? o.session.device_secret : await loadDeviceSecret()
  if (!secret) return { rejected: true }
  return await attempt({ device_secret: secret })
}

/** 登录上报的设备名。壳内与原生共用 node_id：用原生注入的系统名（__PAM_NATIVE__.display_name），没有就发空串，Core 保留原生登记的名字，不来回改 */
export function displayName() {
  const ua = navigator.userAgent
  if (isNative()) return String((window as any).__PAM_NATIVE__?.display_name ?? '')
  return /Android/.test(ua) ? tr('Android 浏览器') : /Mac/.test(ua) ? tr('Mac 浏览器') : tr('浏览器')
}

/** Core 重新部署后换新版：首次连上记下 /v1/health 的 web_build，之后重连发现变了——macOS 壳内直接 reload（App 更新由原生弹窗提示）；
 *  普通浏览器不打断用户：顶部横幅「已更新到新版本，点击刷新」+ 这次的更新说明（取同一次发版的 macOS manifest 的 version / notes）。只比较托管本页的 Core */
export interface WebUpdate { version: string; notes: string }
let webBuild: string | undefined
let webUpdate: WebUpdate | null = null
const webUpdateSubs = new Set<() => void>()
export const webUpdateStore = {
  get: () => webUpdate,
  subscribe(f: () => void) { webUpdateSubs.add(f); return () => { webUpdateSubs.delete(f) } },
}
async function checkWebBuild(base: string) {
  if (!location.protocol.startsWith('http') || base !== location.origin) return
  try {
    const h = await (await fetch(base + '/v1/health', { cache: 'no-store' })).json()
    if (!h?.web_build) return
    if (webBuild === undefined) { webBuild = h.web_build; return }
    if (h.web_build === webBuild) return
    if (isNative()) { location.reload(); return }
    webBuild = h.web_build
    let u: WebUpdate = { version: '', notes: '' }
    try {
      const m = await (await fetch(`${base}/v1/app/manifest?platform=macos&channel=${lang === 'en' ? 'en' : 'zh'}`, { cache: 'no-store' })).json()
      u = { version: String(m?.version ?? '').split('+')[0], notes: String(m?.notes ?? '') }
    } catch { /* 没有 manifest 也照样提示刷新 */ }
    webUpdate = u; webUpdateSubs.forEach((f) => f())
  } catch { /* 下次重连再看 */ }
}

/** 助理名字（identity.get，useIdentity 取到后更新）：通知缺省标题用 */
let assistantName = 'mili'
export const setAssistantName = (n: string) => { assistantName = n || 'mili' }
export const getAssistantName = () => assistantName
const wsUrl = (base: string) => base.replace(/^http/, 'ws') + '/v1/ws'
/** 中继地址（<relay>/h/<host_id>）只能走 Noise WS，HTTP（文件、安装包）走名册里别的地址 */
export const isRelay = (u: string) => /\/h\/[a-z2-7]{16}\/?$/.test(u)

/** 登录时拿到了 core_pub 就走 /v1/noise（钉公钥）；老 Core 没给公钥才退回明文 /v1/ws（中继地址不退） */
function openSocket(base: string, pin?: string): WebSocket | NoiseSocket | null {
  if (pin) return new NoiseSocket(base.replace(/^http/, 'ws') + '/v1/noise', b64u(pin))
  return isRelay(base) ? null : new WebSocket(wsUrl(base))
}

/** 直连换机只验证一条控制连接，不接管当前 reader、隧道或存储。确认写入由调用方完成。 */
export async function loginCandidate(base: string, signal?: AbortSignal, expectedHost?: string): Promise<StoredSession> {
  if (isRelay(base)) throw new NeedsJoinError()
  if (isNativeTransportShell()) {
    const s = await requestLogin(base, { signal, bound: null, candidate: true })
    if (signal?.aborted) throw new DOMException('Aborted', 'AbortError')
    if (typeof s.host_id !== 'string' || !s.host_id.trim() || mismatch(expectedHost, s.host_id)) throw new WrongCoreError(s.host_id, s.base)
    if (!s.access_token) throw new NeedsJoinError()
    return s
  }
  const s = await requestLogin(base, { signal, bound: null, candidate: true })
  if (signal?.aborted) throw new DOMException('Aborted', 'AbortError')
  if (typeof s.host_id !== 'string' || !s.host_id.trim() || mismatch(expectedHost, s.host_id)) throw new WrongCoreError(s.host_id, s.base)
  if (!s.access_token || !s.refresh_token) throw new NeedsJoinError()
  const ws = openSocket(s.base, s.core_pub)
  if (!ws) throw new NeedsJoinError()
  return new Promise((resolve, reject) => {
    const abort = () => finish(new DOMException('Aborted', 'AbortError'))
    const timer = setTimeout(() => finish(new CoreError('timeout')), helloTimeoutFor(s.base))
    const finish = (error?: Error) => {
      clearTimeout(timer)
      signal?.removeEventListener('abort', abort)
      ws.onopen = ws.onmessage = ws.onerror = ws.onclose = null
      ws.close()
      if (error) reject(error)
      else resolve(s)
    }
    signal?.addEventListener('abort', abort, { once: true })
    ws.onopen = () => {
      try {
        ws.send(JSON.stringify({ type: 'hello', connection_role: 'control', access_token: s.access_token, node_id: s.node_id,
          platform: platform(), last_seq: 0, proto: PROTO, bound: s.host_id, route: urlKind(s.base) }))
      } catch { finish(new CoreError('offline')) }
    }
    ws.onmessage = (m: { data: string }) => {
      let f: any
      try { f = JSON.parse(m.data) } catch { finish(new CoreError('bad_shape')); return }
      if (f?.type === 'error') { finish(new CoreError(f.error?.code ?? f.code ?? 'offline')); return }
      if (f?.type !== 'hello_ok') return
      if (typeof f.host_id !== 'string' || !f.host_id || mismatch(s.host_id, f.host_id)) { finish(new WrongCoreError(f.host_id, s.base)); return }
      if (protoIssue({ coreProto: f.proto }) === 'core') { finish(new CoreError('core_too_old')); return }
      finish()
    }
    ws.onerror = () => finish(new CoreError('offline'))
    ws.onclose = ({ code }: { code: number }) => finish(code === 4412 || code === PIN_MISMATCH ? new WrongCoreError(undefined, s.base) : new CoreError('offline'))
  })
}
const seqKey = (core: string) => `pam.seq.${core}`
/** Core 的数据纪元（hello_ok.epoch）：别的设备重置 / 导入数据后会变，握手带上，Core 据此让这端整页重拉 */
const epochKey = (core: string) => `pam.epoch.${core}`

/** 名册条目 kind / hello.route 的取值（proto/CONTRACT.md「登录」roster） */
/** hello_ok 说这是本机核（role local）才走 local 状态；core_id 不参与（见 hello_ok 处理处的注释） */
export const helloIsLocal = (f: { role?: string; core_id?: string }) => f.role === 'local'
export type RouteKind = 'lan' | 'tailscale' | 'public' | 'relay' | 'local'
const ROUTE_KINDS: RouteKind[] = ['lan', 'tailscale', 'public', 'relay', 'local']
/** 名册没给 kind 时的兜底（同 Core auth.url_kind，只看通用特征）：中继路径 relay；IP 按网段；域名 https → public、http → lan */
export function urlKind(u: string): RouteKind | undefined {
  if (isRelay(u)) return 'relay'
  let url: URL
  try { url = new URL(u) } catch { return undefined }
  const h = url.hostname.replace(/^\[|\]$/g, '').toLowerCase()
  if (h === 'localhost' || h === '::1' || /^127\./.test(h)) return 'local'
  const m = /^(\d+)\.(\d+)\.\d+\.\d+$/.exec(h)
  if (m) {
    const [a, b] = [Number(m[1]), Number(m[2])]
    if (a === 100 && b >= 64 && b < 128) return 'tailscale'
    return a === 10 || (a === 172 && b >= 16 && b < 32) || (a === 192 && b === 168) || (a === 169 && b === 254) ? 'lan' : 'public'
  }
  if (h.includes(':')) return /^f[cd]/.test(h) || /^fe80/.test(h) ? 'lan' : 'public'
  return url.protocol === 'https:' ? 'public' : 'lan'
}
export function remotePrimary(role: string | undefined, base: string): boolean {
  const kind = urlKind(base)
  return role === 'primary' && kind !== undefined && kind !== 'local'
}

const CLOUD_RETURN_MS = 8000
export function cloudReturnLeft(info: ConnInfo, now = Date.now()): number {
  const at = info.backOnCloudAt
  if (info.state !== 'connected' || info.role !== 'primary' || !at || at > now) return 0
  return Math.max(0, at + CLOUD_RETURN_MS - now)
}

// 只跨过 reset 触发的整页重载。首次确认角色时取走原时间，重放不能延长提示。
function resetCloudTime(host: string | undefined, save?: number): number {
  if (!host) return 0
  const key = 'pam.back_on_cloud.' + host
  try {
    if (save !== undefined) {
      if (save > 0) sessionStorage.setItem(key, String(save))
      else sessionStorage.removeItem(key)
    } else {
      const at = Number(sessionStorage.getItem(key))
      sessionStorage.removeItem(key)
      if (at > 0 && at <= Date.now() && Date.now() - at < CLOUD_RETURN_MS) return at
    }
  } catch (e) { console.warn('[pam] Could not access cloud return time:', e) }
  return 0
}

type NativeHandshake = { coreId: string; hostId?: string; role?: string; url?: string; generation?: number; backAt?: number }
/** hello.build：壳内 = 原生注入的 __PAM_NATIVE__.app.build；浏览器 = 构建时的 PAM_BUILD，没给就用 VERSION */
const helloBuild = () => { const a = appVersion(); return a.build || (isNative() ? '' : a.version) }

/** 连接顺序：自选入口（设置 › 用我自己的机器）→ 会话 base → 名册按 priority；去尾斜杠去重，core_id / kind 取先出现的 */
export function entryOrder(custom: CustomEntry | null, base: string, lastCore: string | undefined, roster: { url: string; core_id: string; priority: number; kind?: string }[]) {
  const list: { url: string; core_id?: string; kind?: RouteKind; core_pub?: string }[] = []
  const add = (url: string, core_id?: string, kind?: RouteKind, core_pub?: string) => {
    url = url.replace(/\/$/, '')
    const hit = list.find((x) => x.url === url)
    if (hit) { hit.core_id ??= core_id; hit.kind ??= kind }
    else list.push({ url, core_id, ...(kind ? { kind } : {}), ...(core_pub ? { core_pub } : {}) })
  }
  if (custom?.url) add(custom.url, undefined, urlKind(custom.url), custom.core_pub)
  add(base, lastCore)
  for (const r of [...roster].sort((a, b) => a.priority - b.priority)) {
    const k = ROUTE_KINDS.includes(r.kind as RouteKind) ? (r.kind as RouteKind) : undefined
    add(r.url, r.core_id, k)
  }
  return list
}
type Target = ReturnType<typeof entryOrder>[number]

/** 一次连接尝试：在赛跑的入口、赛跑的下一条、已起过没、赢家 */
interface Race { socks: Set<WebSocket | NoiseSocket>; alt?: Target; started: boolean; winner?: WebSocket | NoiseSocket; timer?: number }

export class CoreClient {
  private native?: NativeTransport
  private lastRole?: { role: string; hostId?: string; backAt: number }
  private nativeHello?: NativeHandshake
  private nativeRoute?: NativeHandshake
  private nativeGeneration = 0
  private offNativeRoute?: () => void
  private ticketCleanup?: () => void
  private ticketSourceAllowed = false
  private ws?: WebSocket | NoiseSocket
  private pending = new Map<string, Pending>()
  private listeners = new Set<Listener>()
  private stopListeners = new Set<() => void>()
  private stateListeners = new Set<(c: ConnInfo) => void>()
  private nextId = 1
  private attempt = 0
  private urlIdx = 0
  private pingTimer?: number
  private retryTimer?: number
  private stopped = false
  private failsBeforeHello = 0
  /** 中继这一轮已经原地重试过（中继入口握手没成功时先等 2 s 再试同一条，再不行才换下一条） */
  private relayRetried = false
  private authRejected = false
  private lanOnly = false
  /** 这台 Familiar 说过只允许局域网：选路只留局域网 / tailnet / 本机入口，网络变化或用户点重试时清掉 */
  private lanLatched = false
  /** 连上过（收到过 hello_ok）：区分「正在连接…」和「正在重新连接…」（onboarding-empty §8.1 S2/S3） */
  private everUp = false
  /** 连着时断开、还没定要不要记成入口坏了一次：等下次 hello_ok 比 started_at（Core 重启过就不记） */
  private pendingDrop?: { url: string; startedAt?: number }
  private startedAt?: number
  info: ConnInfo = { state: 'idle' }
  /** 这次连上的是哪条入口（hello_ok 时记下）；断了清空 */
  private via?: string
  get connectedUrl() { return this.via }
  private live = new Liveness(() => { this.pingAt = Date.now(); this.send({ type: 'ping' }) }, () => this.dropDead())
  private turns = new Map<string, BusyTurn>()
  /** 最近一次心跳发出的时刻：回音的往返时间记进入口质量 */
  private pingAt = 0
  private dropped?: () => void
  /** 选路结果（pickRoute）与各入口最近的质量；openGen 让过期的选路结果作废（选路途中 stop / 立即重试） */
  private route = new RouteStats()
  /** 连续几次请求超时（期间链路上没收到任何帧）；有请求正常回来就清零 */
  private timeouts = 0
  /** 这条连接上收到过 res（不管成败）：线路已验证能往返；每次 hello_ok 清零。没验证过的连接上，首批请求才走 ROUTE.firstReplyMs 的短时限 */
  private replied = false
  private deadStrikes = 0
  private lastDeadAt = Number.NEGATIVE_INFINITY
  /** 每换一次路加一：request 据此知道自己是因为换路断的（只有这种情况才对安全的请求补发一次） */
  private deadGen = 0
  private abandonedWs?: unknown
  private lastRecheck = 0
  private target?: Target
  /** 当前这次连接尝试（可能有两条入口在赛跑）：旧尝试的回调据此知道自己已经过期 */
  private race?: Race
  private openGen = 0
  // 同一主机换路后仍须收下轮换的令牌。退出或换绑定才作废在途认证。
  private bindingGen = 0
  private rechecking = false

  constructor(public session: StoredSession, opts: { mode?: 'web' | 'native' } = {}) {
    trackJobs(this) // job.progress 与动态预取（./jobs）
    this.ticketSourceAllowed = isNative() && opts.mode !== 'web'
    if (this.ticketSourceAllowed) this.ticketCleanup = setTicketSource((path, o) => this.ticketSrc(path, o))
    ;(window as any).__pamBusy = () => this.live.busy() // macOS 换入口前查询，原生桥和浏览器共用
    if (isNativeTransportShell() && opts.mode !== 'web') { this.setupNativeTransport(); return }
    // 切网（Wi-Fi↔4G、回家 / 出门）/ 回到前台：清掉入口失败记忆；连着就立刻探一下（半开连接 5 s 内判死）并重新选路，
    // 有更好一档的入口（如回家后的局域网）就等当前回复结束再换；没连着就跳过退避立即重连
    const kick = (net: boolean) => {
      if (this.stopped) return
      if (net) { this.route.clear(); this.lanLatched = false } // 换了网络：「只允许局域网」时跳过的公网入口重新可试
      // 连着（hello_ok 之后）才探 / 比；还在握手的尝试（socket 已 open 但没 hello_ok 也算）绑在旧网络上，掐掉重来（via 在 hello_ok 时才有）
      if (this.via && this.ws?.readyState === 1) { this.live.probe(); void this.recheck(net ? 'net' : 'visible') } else this.retryNow()
    }
    window.setInterval(() => { void this.recheck('periodic') }, ROUTE.recheckMs)
    // 两次定时之间：记录里已看得出别的入口明显更好（当前这条回音变慢、请求超时）就马上比，不等 5 分钟或连续两次 30 s 请求超时
    window.setInterval(() => { if (this.via && betterKnown(this.via, this.routes(), this.route)) void this.recheck('stats') }, ROUTE.evalMs)
    window.addEventListener('online', () => kick(true))
    window.addEventListener('pam-net-change', () => kick(true)) // macOS 壳：NWPathMonitor 发现网络变了
    ;(navigator as any).connection?.addEventListener?.('change', () => kick(true))
    document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') kick(false) })
    // 壳内：原生自己刷新 / 重新登录后推来新令牌，手里的旧令牌（刷新令牌已轮换作废）当场换掉；没连着就立刻用新令牌重连（F77）
    onNativeSession((s) => {
      if (s.access_token === this.session.access_token && s.refresh_token === this.session.refresh_token) return
      if (mismatch(this.session.host_id, s.host_id)) { this.wrongCore(this.target?.url ?? this.session.base, s.host_id); return } // 原生那边换到了另一台 Familiar：不悄悄换，让用户选
      this.session = { ...this.session, ...s, base: this.session.base }
      if (!this.stopped && this.ws?.readyState !== 1 && !this.halted()) this.retryNow()
    })
  }

  private setupNativeTransport() {
    const t = new NativeTransport(this.session)
    this.native = t
    this.registerNativeTunnel()
    t.onHello((h) => this.handleNativeHello(h))
    t.onState(raw => {
      if (raw.state !== 'connected' && raw.state !== 'local') this.handleNativeState(raw)
    })
    this.watchNativeRoute()
    t.onEvent((f) => this.handleNativeEvent(f))
    t.onSession((s) => {
      if (s) {
        const changed = mismatch(this.session.host_id, s.host_id)
        this.session = { ...this.session, ...(s as StoredSession), base: this.session.base } as StoredSession
        if (changed) {
          this.lastRole = this.nativeHello = this.nativeRoute = undefined
          this.setInfo({ state: 'connecting', hostId: s.host_id, backOnCloudAt: 0 })
        }
      }
    })
  }

  /** Expose native WS tunnel (transport.ws.*) to the cloud-browser viewer helper. */
  private registerNativeTunnel() {
    if (!this.native) { setTunnelTransport(null); return }
    const descriptor = nativeTransportDescriptor()
    setTunnelTransport(descriptor?.ws_tunnel === false ? null : this.native)
  }

  /** 只在握手确认角色时记录回切。中间的断线、选路和状态重放都不算切换。 */
  private connectedRole(role: string | undefined, url: string | undefined, hostId?: string, nativeBackAt?: number, kind?: RouteKind): Partial<ConnInfo> {
    const local = helloIsLocal({ role })
    let backOnCloudAt = 0
    // 旧壳可能先发 hello。未确认线路的 primary 不能消费上一次的 local。
    if (role && (role !== 'primary' || (url && urlKind(url)))) {
      const previous = this.lastRole?.hostId === hostId ? this.lastRole : undefined
      const restored = !this.native && !previous ? resetCloudTime(hostId) : 0
      if (kind !== 'local' && url && remotePrimary(role, url)) {
        backOnCloudAt = nativeBackAt ?? (previous?.role === 'local' ? Date.now() : previous?.backAt ?? restored)
      }
      this.lastRole = { role, hostId, backAt: backOnCloudAt }
    }
    return { role, hostId, state: local ? 'local' : 'connected', backOnCloudAt }
  }

  private acceptNativeGeneration(generation?: number) {
    if (generation === undefined) return this.nativeGeneration === 0
    if (generation < this.nativeGeneration) return false
    if (generation > this.nativeGeneration) {
      this.nativeGeneration = generation
      this.nativeHello = this.nativeRoute = undefined
    }
    return true
  }

  // NativeTransport 在 hello 前还会合成一次沿用旧地址的 state。只从原生实际推送取线路。
  private watchNativeRoute() {
    this.offNativeRoute ??= subscribeNativeTransportPush({ state: raw => {
      if (raw?.state !== 'connected' && raw?.state !== 'local') return
      const generation = typeof raw.connection_generation === 'number' ? raw.connection_generation : undefined
      const state = normalizeStatePayload(raw)
      if (!state || !this.acceptNativeGeneration(generation)) return
      // 旧 Mac 先发 hello。中间插入的其他核快照不能撤销正在等地址的握手。
      if (isMacShell() && this.nativeHello && !this.nativeHello.url && state.coreId &&
          state.coreId !== this.nativeHello.coreId && !state.error) return
      this.handleNativeState(state)
      const url = state.via || state.http_base
      if (this.wrong || !state.coreId || !urlKind(url)) return
      const confirmed = isMacShell() && generation !== undefined && typeof raw.back_on_cloud === 'number'
      const hello = this.nativeHello
      if (hello && hello.coreId === state.coreId && hello.generation === generation && (!hello.url || confirmed)) {
        if (hello.url && hello.url !== url) return
        hello.url = url
        if (confirmed) {
          hello.role ??= state.role
          hello.backAt ??= raw.back_on_cloud
        }
        this.setInfo(this.connectedRole(hello.role, url, hello.hostId, hello.backAt))
      } else {
        this.nativeRoute = { coreId: state.coreId, url, generation,
          ...(confirmed ? { role: state.role, backAt: raw.back_on_cloud } : {}) }
      }
    } })
  }

  /** Contract v1 transport.hello: carry the full hello_ok (client_config/disk/deps/voice/soul/...) and fire parity side effects. */
  private handleNativeHello(h: Record<string, unknown> & { coreId?: string; seq?: number }) {
    const generation = typeof h.connection_generation === 'number' ? h.connection_generation : undefined
    if (!this.acceptNativeGeneration(generation)) return
    const coreId = typeof h.coreId === 'string' ? h.coreId : (typeof h.core_id === 'string' ? h.core_id : '')
    const seq = typeof h.seq === 'number' ? h.seq : 0
    const hostId = typeof h.host_id === 'string' ? h.host_id : undefined
    if (hostId && mismatch(this.session.host_id, hostId)) {
      this.wrongCore(this.native?.httpBase() || this.session.base, hostId)
      return
    }
    const role = typeof h.role === 'string' ? h.role : undefined
    const before = this.nativeRoute
    this.nativeRoute = undefined
    const mac = isMacShell()
    const hello: NativeHandshake = {
      coreId, role, generation, hostId: hostId || this.session.host_id,
      backAt: mac && typeof h.back_on_cloud === 'number' ? h.back_on_cloud : undefined,
      url: mac && typeof h.transport_via === 'string' ? h.transport_via : undefined,
    }
    this.nativeHello = hello
    if (before?.coreId === coreId && before.generation === generation && (!hello.url || hello.url === before.url)) {
      if (!hello.url && mac && generation === undefined && role !== 'local') {
        // 旧 Mac 壳没有连接代次，同名核的提前快照可能是重放。只接受当前连接核实的地址。
        void nativeCall<{ state?: { state: string; coreId?: string; via?: string; http_base?: string } }>({ type: 'transport.status' }).then(reply => {
          const state = reply?.state
          if (this.nativeHello !== hello || hello.url || state?.coreId !== coreId || state.state !== 'connected') return
          hello.url = state.via || state.http_base
          this.setInfo(this.connectedRole(hello.role, hello.url, hello.hostId, hello.backAt))
        })
      } else {
        hello.url = before.url
        hello.role ??= before.role
        hello.backAt ??= before.backAt
      }
    }
    const payload: Record<string, unknown> = {
      ...h,
      type: 'hello_ok',
      core_id: coreId,
      seq,
      last_seq: typeof h.last_seq === 'number' ? h.last_seq : 0,
      ...(typeof h.host_id === 'string' ? { host_id: h.host_id } : {}),
      ...(typeof h.client_config === 'object' && h.client_config ? { client_config: h.client_config } : {}),
      ...(typeof h.naming_asked === 'boolean' ? { naming_asked: h.naming_asked } : {}),
      ...(typeof h.credential_masking === 'boolean' ? { credential_masking: h.credential_masking } : {}),
      ...(typeof h.now_ms === 'number' ? { now_ms: h.now_ms } : {}),
      ...(typeof h.started_at === 'number' ? { started_at: h.started_at } : {}),
      ...(role ? { role } : {}),
    }
    if (h.resync === true) payload.reset = true
    noteCoreNow(h.now_ms)
    if (typeof h.started_at === 'number') this.startedAt = h.started_at
    this.everUp = true
    this.attempt = 0; this.failsBeforeHello = 0; this.relayRetried = false
    const restarting = h.restarting === 'soon' || h.restarting === 'now' ? h.restarting
      : h.restarting && typeof h.restarting === 'object' ? 'soon' : undefined
    this.setInfo({
      ...this.connectedRole(hello.role, hello.url, hello.hostId, hello.backAt),
      ...(coreId ? { coreId } : {}),
      error: undefined,
      fails: 0,
      restarting: restarting === 'soon' ? 'soon' : undefined,
      orchestration: clientConfigSupportsOrchestration(h.client_config),
      ...(typeof h.naming_asked === 'boolean' ? { namingAsked: h.naming_asked } : {}),
      ...(typeof h.credential_masking === 'boolean' ? { credentialMasking: h.credential_masking } : {}),
    })
    if (shellCan('update_on_connect') && hostId) nativePost({ type: 'update.connected', host_id: hostId })
    this.emitEvent({ type: 'event', event: '_connected', payload, seq: 0, ts_ms: Date.now() })
    onNotifyConnected((m, p) => this.request(m, p), assistantName, seq)
    onAgentRelayConnected((m, p) => this.request(m, p))
    // hello_ok 不带 role 时用 core.status 判断是否已落到本机 Core（与浏览器路径一致）。
    this.request('core.status').then((s: any) => {
      if (hello.role || this.nativeHello !== hello || !s?.role) return
      hello.role = s.role
      this.setInfo(this.connectedRole(hello.role, hello.url, hello.hostId, hello.backAt))
    }).catch((e) => console.warn('[pam] core.status probe failed:', e))
  }

  private handleNativeState(raw: any) {
    const prev = this.info.state
    const state = raw?.state
    if (typeof state !== 'string') return
    if (raw.error === 'wrong_core') {
      this.wrongCore(this.native?.httpBase() || this.session.base, typeof raw.hostId === 'string' ? raw.hostId : typeof raw.host_id === 'string' ? raw.host_id : undefined)
      return
    }
    if (this.wrong && (state === 'connected' || state === 'local')) return // 整屏 WrongCore 已盖住，迟到/同批的 hello 状态不能把它冲掉
    const up = state === 'connected' || state === 'local'
    // transport.state 也可能是基于上一条线路合成的快照。服务角色只取当前 hello 或其 status。
    if (raw.coreId && raw.coreId !== this.info.coreId) this.nativeHello = undefined
    const role = this.nativeHello ? this.info.role : undefined
    const patch: Partial<ConnInfo> = { state: up ? (helloIsLocal({ role }) ? 'local' : 'connected') : state as ConnState, role }
    if (raw.coreId !== undefined) patch.coreId = raw.coreId
    if (raw.error !== undefined) patch.error = raw.error
    else if (state === 'connected' || state === 'local') patch.error = undefined
    if (raw.retryIn !== undefined) patch.retryIn = raw.retryIn
    if (raw.fails !== undefined) patch.fails = raw.fails
    if (raw.restarting !== undefined) patch.restarting = raw.restarting
    if (typeof raw.namingAsked === 'boolean') patch.namingAsked = raw.namingAsked
    if (typeof raw.credentialMasking === 'boolean') patch.credentialMasking = raw.credentialMasking
    this.setInfo(patch)
    const wasUp = prev === 'connected' || prev === 'local'
    if (up) this.everUp = true
    // _connected is emitted by transport.hello so the full hello_ok payload reaches listeners; state alone only handles disconnect.
    if (!up && wasUp) {
      this.emitEvent({ type: 'event', event: '_disconnected', payload: {}, seq: 0, ts_ms: Date.now() })
      onNotifyDisconnected()
    }
  }

  private handleNativeEvent(f: EventFrame) {
    if (this.info.coreId && f.seq) {
      const k = seqKey(this.info.coreId)
      if (f.seq > Number(localStorage.getItem(k) || 0)) localStorage.setItem(k, String(f.seq))
    }
    if (f.event === 'core.restarting') this.setInfo({ restarting: restartPhase(f.payload?.phase) })
    handleNotifyEvent(f, assistantName)
    relayEvent(f)
    this.emitEvent(f)
  }

  private nativeError(e: unknown): CoreError {
    if (e instanceof TransportError) {
      interceptFailure(undefined, e.code)
      const ce = new CoreError(e.code, e.raw ?? '', undefined, e.data)
      ce.remote = true
      return ce
    }
    if (e instanceof CoreError) return e
    const code = e && typeof e === 'object' && typeof (e as { code?: unknown }).code === 'string' ? String((e as { code: string }).code) : 'offline'
    return new CoreError(code, e instanceof Error ? e.message : '')
  }

  private async nativeRequest<T>(method: string, params: Record<string, unknown>, timeoutMs: number): Promise<T> {
    // 原生壳自行组装 hello。沿用聊天在拉历史前的渲染能力登记，旧核忽略新增的渲染选项。
    if (method === 'client.register_capabilities') {
      const caps = params.capabilities as { rendering?: Record<string, unknown> } | undefined
      if (caps?.rendering) params = { ...params, capabilities: { ...caps, rendering: { ...caps.rendering, lazy_widget_html: true } } }
    }
    try { return await this.native!.request<T>(method, params, timeoutMs) }
    catch (e) { throw this.nativeError(e) }
  }

  private nativeHttpBase(): string {
    const base = this.native?.httpBase() || this.session.base || ''
    return base.replace(/\/+$/, '')
  }

  private nativeUrl(path: string): string {
    const base = this.nativeHttpBase()
    if (!base) return path
    try {
      const u = new URL(base + path)
      u.searchParams.delete('access_token')
      return u.toString()
    } catch { return base + path }
  }

  /** 存活检测判死：不等关闭握手（半开连接上它永远等不到），直接按断线处理 */
  private dropDead() {
    const ws = this.ws
    if (!ws) return
    try { ws.close() } catch { /* ignore */ }
    this.dropped?.()
  }

  /** 自选入口在前，其次本机地址，其余按 roster priority；去重（entryOrder） */
  private urls(): Target[] {
    return withoutRejected(entryOrder(customEntry(), this.session.base, localStorage.getItem('pam.lastcore') ?? undefined, this.session.roster ?? []), this.session.host_id)
  }

  /** 这次没连上从什么时候算起（ms；连着为 0）。连接条、形象按它算「等了多久」；回前台 / 切网 / 点重试（retryNow）重新起算——
   *  页面被挂起（Mac 合盖、标签页冻结）的那段不算，不会一醒来就是「暂时连不上」 */
  downSince = Date.now()

  private setInfo(p: Partial<ConnInfo>) {
    this.info = { ...this.info, ...p }
    const up = this.info.state === 'connected' || this.info.state === 'local'
    if (!up) {
      this.nativeHello = undefined
      this.nativeRoute = undefined
      this.info.role = undefined
      if (this.info.state === 'idle') { this.lastRole = undefined; this.info.backOnCloudAt = 0 }
    }
    if (!up && p.state) this.clearTurns()
    if (up) this.downSince = 0
    else if (!this.downSince) this.downSince = Date.now()
    this.stateListeners.forEach((l) => {
      try { l(this.info) } catch (e) { console.warn('[pam] state listener failed:', e) }
    })
  }

  /** Deliver one event to every listener even when an earlier listener throws. */
  private emitEvent(e: EventFrame) {
    if (e.event === 'delta.turn_done') this.turnDone(e.payload)
    if (e.event === '_disconnected') this.clearTurns()
    this.listeners.forEach((l) => {
      try { l(e) } catch (err) { console.warn('[pam] event listener failed:', err) }
    })
  }

  private emitStopped() {
    for (const l of [...this.stopListeners]) {
      try { l() } catch (err) { console.warn('[pam] stop listener failed:', err) }
    }
  }

  onState(l: (c: ConnInfo) => void) { this.stateListeners.add(l); l(this.info); return () => { this.stateListeners.delete(l) } }
  on(l: Listener) { this.listeners.add(l); return () => { this.listeners.delete(l) } }
  /** 当前 Core 的 hello_ok.client_config 带了 orchestration 段：老版本 Core 没有该方法，设置页据此跳过 orchestration.get */
  supportsOrchestration(): boolean { return this.info.orchestration === true }
  /** 连接被 stop()（退出登录 / 换连接）时通知；断线重连不触发。返回退订函数。 */
  onStop(l: () => void) { this.stopListeners.add(l); return () => { this.stopListeners.delete(l) } }

  start() {
    this.stopped = false
    if (this.ticketSourceAllowed && !this.ticketCleanup) this.ticketCleanup = setTicketSource((path, o) => this.ticketSrc(path, o))
    if (this.native) {
      this.native.attach()
      this.watchNativeRoute()
      this.registerNativeTunnel()
      if (this.info.state === 'idle') this.setInfo({ state: 'connecting' })
      this.native.start(this.session)
      return
    }
    this.watchTz(); this.open()
  }

  stop() {
    this.stopped = true
    this.lastRole = undefined
    this.bindingGen++
    if (this.native) {
      const wasUp = this.info.state === 'connected' || this.info.state === 'local'
      this.native.stop('user')
      this.native.detach()
      this.offNativeRoute?.()
      this.offNativeRoute = undefined
      setTunnelTransport(null)
      this.setInfo({ state: 'idle' })
      if (wasUp) {
        this.emitEvent({ type: 'event', event: '_disconnected', payload: {}, seq: 0, ts_ms: Date.now() })
        onNotifyDisconnected()
      }
      if (this.ticketCleanup) { this.ticketCleanup(); this.ticketCleanup = undefined }
      this.emitStopped()
      return
    }
    this.teardown()
    if (this.ticketCleanup) { this.ticketCleanup(); this.ticketCleanup = undefined }
    this.emitStopped()
  }

  /** Finalizer for discarding a client (stop() is reversible and keeps native push subscriptions alive). */
  destroy() {
    this.stop()
    this.native?.dispose()
  }

  /** 丢掉当前连接和在途的尝试：换会话 / 重试 / 换令牌 / 换入口 / 停都走这里，善后只写这一份。
   *  顺序要紧：先作废 race（之后旧 socket 的回调一律 !isCur()，Noise 的 close() 同步触发 onclose 也不会再排一次重连），再关 socket；
   *  在途请求当场以 disconnected 结算（原生 WS 的 onclose 异步到达时已不是当前连接，不会再替它结算，以前只能等 30 s 超时） */
  private teardown() {
    this.openGen++
    clearTimeout(this.retryTimer); clearInterval(this.pingTimer); this.live.stop()
    const old = this.ws, wasUp = !!this.via
    this.ws = undefined; this.via = undefined
    this.dropRace()
    try { old?.close() } catch { /* ignore */ }
    setTunnel(null); bindBulk(null)
    for (const [, p] of this.pending) { clearTimeout(p.timer); p.reject(new CoreError('disconnected')) }
    this.pending.clear()
    if (wasUp) { this.emitEvent({ type: 'event', event: '_disconnected', payload: {}, seq: 0, ts_ms: Date.now() }); onNotifyDisconnected() }
  }

  /** 重连的唯一入口：teardown 后重新选路连接；to = 已经选好的入口（换入口时直连它） */
  private restart(to?: Target) {
    if (this.native) {
      this.native.attach()
      this.native.start(this.session)
      return
    }
    this.teardown()
    if (to) this.openTo(to); else this.open()
  }

  /** 丢掉当前这次尝试：在赛跑的入口全部关掉，它们之后的回调都按过期处理（不记失败、不排重试） */
  private dropRace() {
    const r = this.race; this.race = undefined
    if (!r) return
    clearTimeout(r.timer)
    for (const s of r.socks) { try { s.close() } catch { /* ignore */ } }
    r.socks.clear()
  }

  /** 选路候选。收到过 lan_only（错误帧或 4403）后公网、中继入口不再试，直到网络变化或用户点重试（proto/CONTRACT.md「连接准入」） */
  private routes() {
    const all = this.urls().map((t) => ({ ...t, kind: t.kind ?? urlKind(t.url) }))
    return this.lanLatched ? all.filter((t) => t.kind !== 'public' && t.kind !== 'relay') : all
  }

  /** 收到 lan_only：记下，之后选路跳过公网入口 */
  private latchLanOnly() { this.lanOnly = true; this.lanLatched = true }

  /** 连之前选路：名册全部同时探 health（pickRoute）；中继原地重试时沿用上一条；一条都探不通（如跨源被浏览器拦）时按名册顺序轮着试 */
  private open() {
    if (this.native) return // native transport owns the connection; Web must never construct WS/Noise
    const gen = ++this.openGen
    this.setInfo({ state: this.everUp ? 'reconnecting' : 'connecting', retryIn: undefined })
    const targets = this.routes()
    // 最近一次 hello_ok 的入口（切网 / 它握手失败都会作废，RouteStats.lastGood）：还有效就先直连它，不把名册探一遍——探测上限 8 s，探完才开始握手，
    // 这条刚通过，直接连比探一遍快，也不会因为探测抖动（health 成功率约 70%）被误判不通。这次没成，下一轮照常选路
    const good = this.route.lastGood()
    const goodT = good && !this.route.demoted(good) && !betterKnown(good, targets, this.route) ? targets.find((t) => t.url === good) : undefined
    const pick = this.relayRetried && this.target ? Promise.resolve(this.target) : goodT ? Promise.resolve(goodT) : pickRoute(targets, probeHealth, this.route)
    void pick.then((hit) => {
      if (gen !== this.openGen || this.stopped) return
      // 一条都探不通时按名册顺序轮着试（盲连，不直接报连不上）
      const first = hit ?? targets[this.urlIdx % targets.length]
      if (!first) { this.scheduleRetry('lost'); return }
      this.openTo(first, raceAlternate(first.url, targets, this.route))
    })
  }

  /** 换入口不会打断任何东西：没有进行中的回复、没有没回的请求 */
  private idle() { return !this.live.busy() && this.pending.size === 0 }

  /** 连着时重新比一次入口（切网 / 回前台 / 定时 / 当前入口变差 / 名册变了）：按 shouldSwitch 决定换不换（更低一档、或同档明显更好），
   *  要换就等到空闲再断开、直连新入口，hello 带 last_seq 补推，用户看不到 */
  private async recheck(why: 'net' | 'visible' | 'periodic' | 'degraded' | 'roster' | 'stats') {
    const cur = this.via
    if (this.rechecking || !cur || this.stopped) return
    if (why !== 'net' && Date.now() - this.lastRecheck < ROUTE.recheckGapMs) return
    this.lastRecheck = Date.now()
    this.rechecking = true
    try {
      const routes = this.routes()
      const hit = await pickRoute(routes, probeHealth, this.route)
      const tierOf = (u: string) => this.route.tier(u, routes.find((t) => t.url === u)?.kind ?? urlKind(u))
      if (!hit || hit.url === cur || !shouldSwitch(tierOf(cur), this.route.cost(cur), this.route.tier(hit.url, hit.kind), this.route.cost(hit.url))) return
      while (!this.idle() && !this.stopped && this.via === cur) await new Promise((r) => setTimeout(r, 1000))
      if (this.stopped || this.via !== cur || this.ws?.readyState !== 1) return
      console.info('[pam] Switching routes:', why, cur, Math.round(this.route.cost(cur) ?? 0), '→', hit.url, Math.round(this.route.cost(hit.url) ?? 0))
      this.attempt = 0; this.failsBeforeHello = 0
      this.restart(hit)
    } finally { this.rechecking = false }
  }

  /** 请求超时：期间链路上一帧都没收到（只是 Core 慢的话心跳回音、事件照样到）才算入口的问题——记一次失败、马上探一下；连续几次就重新比入口 */
  private linkTimeout() {
    const cur = this.via
    if (!cur || this.live.sinceRx() < ROUTE.linkQuietMs) return
    this.route.fail(cur)
    this.live.probe()
    if (++this.timeouts >= ROUTE.degradedTimeouts) { this.timeouts = 0; void this.recheck('degraded') }
  }

  /** hello_ok.roster：Core 当前的名册（以前只随登录 / 刷新令牌更新）。变了就存下并比一次入口 */
  private adoptRoster(r: unknown) {
    if (!Array.isArray(r) || !r.length || JSON.stringify(r) === JSON.stringify(this.session.roster ?? [])) return
    this.session = { ...this.session, roster: r }
    saveSession(this.session)
    setTimeout(() => { void this.recheck('roster') }, 0)
  }

  /** 开始一次连接尝试：连首选入口 t；alt（名册的下一条）在 NET.raceDelayMs 内首选还没 hello_ok 就并发起，首选先失败则立刻起；先 hello_ok 的为准，其余关掉 */
  private openTo(t: Target, alt?: Target) {
    this.dropRace()
    const race: Race = { socks: new Set(), alt, started: false }
    this.race = race
    this.target = t
    this.connect(t, race)
    if (alt && this.race === race && !race.started) race.timer = window.setTimeout(() => { if (this.race === race && !race.winner) this.startAlt(race) }, NET.raceDelayMs)
  }

  /** 起赛跑的下一条入口；没有或已经起过 / 已经有赢家返回 false */
  private startAlt(race: Race): boolean {
    const a = race.alt
    if (!a || race.started || race.winner || this.race !== race || this.stopped) return false
    race.started = true
    clearTimeout(race.timer)
    console.info('[pam] Racing alternative route:', a.url, 'pending handshake:', this.target?.url)
    this.connect(a, race)
    return true
  }

  private connect(t: Target, race: Race) {
    let ws: WebSocket | NoiseSocket
    try {
      const w = openSocket(t.url, t.core_pub || this.session.core_pub)
      if (!w) { this.route.fail(t.url); if (!race.socks.size && !this.startAlt(race)) { this.urlIdx++; this.scheduleRetry('lost') }; return }
      ws = w
    } catch { if (!race.socks.size && !this.startAlt(race)) this.scheduleRetry('lost'); return }
    this.ws = ws; race.socks.add(ws)
    /** 这条还是「现在这次连接」：没被新的尝试 / stop 顶掉，且没输给赛跑的另一条（原来的 ws === this.ws） */
    const isCur = () => this.race === race && (!race.winner || race.winner === ws)
    const born = Date.now()
    let helloOk = false, bye = false
    // 对端不应答（TCP / TLS / 握手挂住）时 onclose 可能永远不来：限时没 hello_ok 就按这次失败处理（F77）
    const helloTimer = window.setTimeout(() => { if (!helloOk && isCur()) { try { ws.close() } catch { /* ignore */ } onGone({ code: 1006 }) } }, helloTimeoutFor(t.url))
    ws.onopen = () => {
      // 游标和 epoch 按上次 hello_ok 回来的 core_id 取，不看入口有没有 core_id（中继、自选入口没有，以前就发 last_seq=0 且不带 epoch）
      const core = localStorage.getItem('pam.lastcore') || t.core_id
      const last_seq = core ? Number(localStorage.getItem(seqKey(core)) || 0) : 0
      const epoch = (core && localStorage.getItem(epochKey(core))) || undefined
      this.sentTz ??= startTz // Intl.DateTimeFormat 构造慢（首次要加载时区库），不压在握手上；之后回到前台时再取
      ws.send(JSON.stringify({ type: 'hello', stream_modes: ['v2'], connection_role: 'reader', lazy_widget_html: true,
        access_token: this.session.access_token, node_id: this.session.node_id, platform: platform(), last_seq, epoch, proto: PROTO, bound: this.session.host_id || undefined, build: helloBuild() || undefined, route: t.kind ?? urlKind(t.url), tz: this.sentTz }))
    }
    ws.onmessage = (m: { data: string }) => {
      let f: any
      try { f = JSON.parse(m.data) } catch { return }
      if (race.winner && race.winner !== ws) return // 输掉的那条：已关，迟到的帧不管
      if (isCur()) this.live.rx(f)
      switch (f.type) {
        case 'hello_ok': {
          if (!isCur()) { try { ws.close() } catch { /* ignore */ } break }
          helloOk = true
          clearTimeout(helloTimer)
          // 赢家定了：它成为这次连接（ws / target / dropped 随它），其余并发的入口关掉
          race.winner = ws; this.ws = ws; this.target = t; clearTimeout(race.timer)
          for (const o of race.socks) if (o !== ws) { try { o.close() } catch { /* ignore */ } }
          race.socks.clear()
          this.dropped = () => onGone({ code: 1006 })
          if (t === race.alt || Date.now() - born > 3000) console.info('[pam] Connected to', t.url, 'in', Date.now() - born, 'ms', t === race.alt ? '(alternative route won)' : '')
          if (protoIssue({ coreProto: f.proto }) === 'core') { this.outdated('core_too_old'); try { ws.close() } catch { /* ignore */ } break }
          // 老 Core 不核对 hello.bound：端上自己对 host_id。对不上就停在选择页，不当成连上了、也不采用这台的名册和数据
          if (mismatch(this.session.host_id, f.host_id)) { this.wrongCore(t.url, f.host_id); try { ws.close() } catch { /* ignore */ } break }
          if (isCur()) noteCoreNow(f.now_ms)
          const startedAt = typeof f.started_at === 'number' ? f.started_at : undefined
          if (this.pendingDrop && dropCountsAgainstRoute(false, this.pendingDrop.startedAt, startedAt)) this.route.fail(this.pendingDrop.url)
          this.pendingDrop = undefined; this.startedAt = startedAt
          const wasUp = this.everUp
          if (ws instanceof NoiseSocket && isCur()) { ws.onrx = () => { if (isCur()) this.live.rx() }; setTunnel(new Tunnel(ws)) // 数据请求也走这条加密连接（lib/tunnel.ts）
            // 大文件没有直连入口时另开第二条加密连接（lib/bulkConn.ts）：怎么开（同一个入口、同一把 Core 公钥）和怎么取票（在这条聊天连接上）交给它
            const pinKey = t.core_pub || this.session.core_pub
            if (isCur() && pinKey) bindBulk({ url: t.url.replace(/^http/, 'ws') + '/v1/noise', nodeId: this.session.node_id, open: (u) => new NoiseSocket(u, b64u(pinKey)), mk: (s) => new Tunnel(s), ticket: async () => (await this.request('bulk.ticket') as { ticket: string }).ticket })
          }
          if (isCur()) this.via = t.url
          this.route.handshakeOk(t.url); this.timeouts = 0
          this.replied = false
          this.everUp = true
          this.attempt = 0; this.failsBeforeHello = 0; this.relayRetried = false
          localStorage.setItem('pam.lastcore', f.core_id)
          // 游标只在这一处起头：还没存过 epoch（首次连上这个 Core）或 reset 时用 Core 当前 seq 做起点；epoch 一律存。
          // 之后 hello 总带 epoch，Core 把 last_seq=0 当成「从 0 之后续推」，不再和「新客户端」混在一起（proto/CONTRACT.md「续推」）
          if (f.reset || !localStorage.getItem(epochKey(f.core_id))) localStorage.setItem(seqKey(f.core_id), String(f.seq ?? 0))
          if (f.epoch) localStorage.setItem(epochKey(f.core_id), String(f.epoch))
          // reset：落后超过补推上限（gap）、或别的设备重置 / 导入了数据（epoch / seq）——这页手上的数据不全或已作废，整页重拉，别悄悄缺一段
          const hostId = f.host_id || this.session.host_id
          const resolved = (role?: string) => this.connectedRole(role, t.url, hostId, undefined, t.kind)
          if (f.reset && wasUp) {
            const reload = (role?: string) => {
              if (!isCur() || this.via !== t.url) return
              resetCloudTime(hostId, resolved(role).backOnCloudAt ?? 0)
              location.reload()
            }
            if (!f.role && this.lastRole?.role === 'local' && remotePrimary('primary', t.url)) {
              // 旧核在 hello 里省略角色。只问胜出的 socket，不能把探测补发到下一条线路。
              this.requestOnce('core.status', {}, 30_000).then(s => reload(s?.role), () => reload())
            } else reload(f.role)
            break
          }
          // 落在本机核（role local）才算「由这台 Mac 回答」；按名册换了一条路连上同一台云端 Core 不算（11-05 Mac 在办公室网络 WebView 局域网 WS 不通、走 CF 连上 heyi，横幅误报）。
          // core_id 只是配置里的名字（新装的 Familiar 默认就叫 local，F68），不能当成「本机核」：主备层删除后 Core 一律上报 primary，按 core_id 判会让每个新装的 Familiar 都显示「云端暂时连不上」
          this.setInfo({ ...resolved(f.role), coreId: f.core_id, error: undefined, fails: 0, restarting: f.restarting ? 'soon' : undefined, ...(typeof f.naming_asked === 'boolean' ? { namingAsked: f.naming_asked } : {}),
            orchestration: clientConfigSupportsOrchestration(f.client_config),
            ...(typeof f.credential_masking === 'boolean' ? { credentialMasking: f.credential_masking } : {}) })
          // 只有通过绑定校验的 hello_ok 才能确认已接通这台主机。旧核未上报时不补猜身份。
          if (shellCan('update_on_connect')) nativePost({ type: 'update.connected', host_id: f.host_id })
          clearInterval(this.pingTimer)
          this.live.start()
          this.emitEvent({ type: 'event', event: '_connected', payload: f, seq: 0, ts_ms: Date.now() })
          if (!isRelay(t.url)) void checkWebBuild(t.url)
          this.adoptRoster(f.roster)
          onNotifyConnected((m, p) => this.request(m, p), assistantName, f.seq) // hello_ok.seq：判补推按 seq，不比时钟；补弹断线期间仍在等的审批（settings-notify-appearance §3.8）
          onAgentRelayConnected((m, p) => this.request(m, p)) // Windows 壳读本机其他 AI 工具的会话，经页面调 Core
          // hello_ok 不带 role；用 core.status 判断是否已落到本机 Core
          this.request('core.status').then((s: any) => {
            if (!f.role && isCur() && this.via === t.url && s?.role) this.setInfo(resolved(s.role))
          }).catch(() => {})
          break
        }
        case 'pong':
          if (isCur() && this.via) { if (this.pingAt) this.route.echo(this.via, Date.now() - this.pingAt); else this.route.ok(this.via) }
          this.pingAt = 0
          break
        case 'res': {
          if (!isCur()) break // 被顶掉的连接：它的请求已在 teardown 里结算，同 id 的新请求不能被旧回包认领
          this.replied = true; this.deadStrikes = 0 // 回过包（哪怕是迟到的）= 线路能往返
          const p = this.pending.get(f.id)
          if (!p) return
          this.timeouts = 0
          this.pending.delete(f.id); clearTimeout(p.timer)
          f.ok ? p.resolve(f.result) : (() => {
            const code = f.error?.code ?? 'error'
            // 全栈分流（规范 §2.2 契约 A）：WS res 帧只有码没有状态码，所以这里按码判。
            // token_invalid / token_expired / device_revoked → 清会话回配对页；围栏 / 角色 / 策略 / 冻结 / 管理员只读 → 只提示。
            // 其余（含 5xx 类、业务错）原样抛给调用方，页面自己就地显示，不动登录态。
            interceptFailure(undefined, code)
            return p.reject(Object.assign(new CoreError(code, f.error?.message ?? '', undefined, f.error), { remote: true }))
          })()
          break
        }
        case 'event': {
          if (!isCur()) break // 孤儿连接的事件不分发：新连接会按 last_seq 补推，分发了页面就收到两遍
          if (this.info.coreId && f.seq) {
            const k = seqKey(this.info.coreId)
            if (f.seq > Number(localStorage.getItem(k) || 0)) localStorage.setItem(k, String(f.seq))
          }
          if (f.event === 'core.restarting') this.setInfo({ restarting: restartPhase(f.payload?.phase) })
          handleNotifyEvent(f, assistantName) // 弹不弹系统通知（settings-notify-appearance §3.8）
          relayEvent(f) // Windows 壳本机采集要的几个事件
          this.emitEvent(f)
          break
        }
        case 'stream.frame': case 'stream.snapshot':
          if (isCur()) this.emitEvent({ type: 'event', event: f.type, payload: f, seq: 0, ts_ms: Date.now() })
          break
        case 'voice.transcript': case 'voice.error': // 语音听写的下行帧（顶层帧、不是 event）：转给监听者，lib/dictation 按 id 认
          if (isCur()) this.emitEvent({ type: 'event', event: f.type, payload: f, seq: 0, ts_ms: Date.now() })
          break
        case 'bye': // Core 要重启 / 停服：接下来的断开和探测不通不记成入口坏了
          bye = true
          this.route.holdForRestart()
          break
        case 'invoke':
          // web 端不注册节点命令；回 not_supported，避免 Core 干等到超时
          this.request('client.invoke.result', { invoke_id: f.id, ok: false, error: { code: 'not_supported', message: tr('web 节点不支持命令') } }).catch(() => {})
          break
        case 'error': {
          // Core 形状 {type:'error', error:{code,message}}；也兼容平铺
          const code = f.error?.code ?? f.code ?? ''
          if (code === 'device_removed') { this.markRemoved(); break } // 设备页把这台移除了：停掉重连
          if (code === 'wrong_core') { this.wrongCore(t.url, f.error?.host_id); break } // 这台设备加入的不是这台 Familiar：不重试、不换过去，停在选择页
          if (protoIssue({ errorCode: code }) === 'client') { this.outdated('client_too_old'); break } // Core 嫌这端太旧：说明要升级 App，不再自动重连
          if (code === 'lan_only') this.latchLanOnly() // 只允许局域网：连接条照实说，之后只试局域网入口，直到网络变化 / 用户点重试
          // 握手期收到 AuthN 码（token_expired 等）：先走 refreshAuth 换令牌，换不到才落回配对页（autoLogin 的 401 → NeedsJoinError）。
          // 这里不直接调 interceptFailure：握手阶段 rpc 还没通，先抛整屏反而多一次来回。
          if (!helloOk && (classifyFailure(undefined, code) === 'authn' || /unauthor|auth|token/i.test(code))) this.authRejected = true
          break
        }
      }
    }
    let gone = false
    const onGone = (ev: { code?: number }) => {
      if (isCur()) { setTunnel(null); bindBulk(null); this.via = undefined }
      if (gone) return
      gone = true
      clearTimeout(helloTimer)
      if (!isCur()) return // 输掉赛跑被关的、被新尝试顶掉的：和这次连接无关，不动它的请求、计数、退避
      clearInterval(this.pingTimer)
      this.live.stop()
      if (helloOk) this.emitEvent({ type: 'event', event: '_disconnected', payload: {}, seq: 0, ts_ms: Date.now() }) // 听写等据此收尾
      for (const [, p] of this.pending) { clearTimeout(p.timer); p.reject(new CoreError('disconnected')) }
      this.pending.clear()
      if (this.stopped || this.halted()) return
      if (helloOk && this.info.restarting) this.info = { ...this.info, restarting: 'now' }
      if (helloOk) onNotifyDisconnected()
      // 连着时这条入口自己断了（主动换入口、切网不走到这里：那时 this.race 已经换掉）：等重连上比过 started_at 再记（Core 重启不算入口坏）
      // 4409：别的设备恢复 / 重置了数据，Core 断开各端让它们重拉，也不是入口坏了
      if (ev.code === 4409) bye = true
      if (ev.code === 4403) this.latchLanOnly() // 错误帧没到也认得出：4403 = 只允许局域网（Core trust.admit）
      if (helloOk && dropCountsAgainstRoute(bye)) this.pendingDrop = { url: t.url, startedAt: this.startedAt }
      if (bye) this.attempt = 0
      if (!helloOk) {
        if (ev.code === 4412) { this.wrongCore(t.url); return } // 同 error wrong_core（错误帧没到也能认出来）
        // Core：4401 = token 无效；4400 = 第一帧不是 hello
        // PIN_MISMATCH：Core 公钥和登录时的不一样（数据目录重建或被冒充）：重新登录拿新公钥（公网上要已登录设备确认）
        const authBad = ev.code === PIN_MISMATCH || ev.code === 4401 || ev.code === 4001 || ev.code === 1008 || this.authRejected
        race.socks.delete(ws)
        console.info('[pam] Handshake failed:', t.url, ev.code ?? '', Date.now() - born, 'ms')
        // 赛跑里还有别的入口在途 / 还没起：这条先记失败，不排重试，等它们（首选失败得早，下一条立刻起）
        if (!authBad && (race.socks.size > 0 || this.startAlt(race))) { this.route.handshakeFail(t.url); return }
        this.dropRace()
        this.failsBeforeHello++ // 整次尝试没连上才算一次
        if (authBad || this.failsBeforeHello === 3) { this.authRejected = false; this.refreshAuth(); return }
        // 中继入口：Core 到中继的长连接断了会自己几秒内连回来（core/src/pam/mesh/relay_link.py），这期间握手被拒（503）或被断（1012），
        // 先原地等 2 s 再试一次，再不行才换名册下一条
        if (isRelay(t.url) && !this.relayRetried) { this.relayRetried = true; this.scheduleRetryIn(2000); return }
        this.relayRetried = false
        this.route.handshakeFail(t.url) // health 通、握手不通：记在这条入口的质量里，连续几次就降档（net.ts ROUTE.demoteAfter）
        this.urlIdx++ // 一条都探不通时按 roster 顺序试下一个
      }
      const lan = this.lanOnly; this.lanOnly = false
      this.scheduleRetry(lan ? 'lan_only' : 'lost')
    }
    ws.onclose = onGone
  }

  private scheduleRetryIn(ms: number) {
    if (this.stopped) return
    clearTimeout(this.retryTimer)
    this.setInfo({ state: this.everUp ? 'reconnecting' : 'connecting', retryIn: Math.ceil(ms / 1000), error: 'lost' })
    const gen = this.openGen
    this.retryTimer = window.setTimeout(() => { if (gen === this.openGen) this.open() }, ms)
  }

  private scheduleRetry(error: ConnError) {
    if (this.stopped) return
    const ms = jitteredBackoff(this.attempt) // 0, 0.5, 1, 2, 4, 8, 15 s，封顶后一直 15 s，每次最多缩短 25%（net.ts）
    this.attempt++
    clearTimeout(this.retryTimer)
    // 排定之后又有人重连过（restart / stop 会把 openGen 加一）：这个计时器作废，不再多开一条
    const gen = this.openGen
    if (ms < 1000) {
      this.setInfo({ state: this.everUp ? 'reconnecting' : 'connecting', retryIn: ms ? 1 : undefined, error, fails: this.attempt })
      this.retryTimer = window.setTimeout(() => { if (gen === this.openGen) this.open() }, ms)
      return
    }
    let left = Math.round(ms / 1000)
    this.setInfo({ state: this.everUp ? 'reconnecting' : 'connecting', retryIn: left, error, fails: this.attempt })
    const tick = () => {
      if (gen !== this.openGen) return
      left--
      if (left <= 0) { this.open(); return }
      this.setInfo({ retryIn: left })
      this.retryTimer = window.setTimeout(tick, 1000)
    }
    this.retryTimer = window.setTimeout(tick, 1000)
  }

  /** 停在整屏说明、不自动重连的状态：被移除 / 要一条加入链接，或协议版本对不上 */
  private halted() { const e = this.info.error; return e === 'removed' || e === 'needs_join' || e === 'client_too_old' || e === 'core_too_old' || e === 'wrong_core' }

  private outdated(error: 'client_too_old' | 'core_too_old') {
    clearTimeout(this.retryTimer)
    this.setInfo({ state: 'idle', error, retryIn: undefined })
  }

  private markRemoved() {
    clearTimeout(this.retryTimer)
    bootClear()
    this.setInfo({ state: 'idle', error: 'removed', retryIn: undefined })
  }

  /** 连上的 / 登录到的不是这台设备加入的那台 Familiar：断开、停下来，整屏让用户选（WrongCore）。url = 答话的那条入口 */
  wrong?: { url: string; hostId?: string }
  private wrongCore(url: string | undefined, hostId?: string) {
    clearTimeout(this.retryTimer)
    this.dropRace()  // 并发赛跑里在途的入口一起关掉
    this.wrong = { url: (url || this.session.base).replace(/\/$/, ''), hostId }
    const old = this.ws; this.ws = undefined
    try { old?.close() } catch { /* ignore */ }
    this.setInfo({ state: 'idle', error: 'wrong_core', retryIn: undefined })
  }

  /** 换令牌时才发现绑定的不是这台（Core 先验令牌后验绑定）：同样整屏让用户选 */
  reportWrongCore(e: WrongCoreError) { this.wrongCore(e.url ?? this.session.base, e.hostId) }

  /** 「继续用原来的 Familiar」：这条地址记成「不是它」，选路跳过；会话的 base 要是正好是这条，换成名册里别的可用地址，再连 */
  keepBound() {
    const w = this.wrong ?? (this.info.error === 'wrong_core'
      ? (this.wrong = { url: (this.connectedUrl || this.session.base).replace(/\/$/, '') })
      : undefined)
    if (!w) return
    rejectUrl(this.session.host_id, w.url)
    this.wrong = undefined
    const next = this.urls().find((x) => !isRelay(x.url) && x.url.replace(/\/$/, '') !== w.url)
    if (next && this.session.base.replace(/\/$/, '') === w.url) { this.session = { ...this.session, base: next.url }; saveSession(this.session) }
    this.failsBeforeHello = 0; this.attempt = 0; this.urlIdx = 0
    this.setInfo({ state: this.everUp ? 'reconnecting' : 'connecting', error: undefined, retryIn: undefined, fails: 0 })
    this.restart()
  }

  /** 「换到这个 Familiar」只在候选握手和绑定写入都成功后离开选择页。 */
  async switchHere() {
    const w = this.wrong ?? (this.info.error === 'wrong_core'
      ? (this.wrong = { url: (this.connectedUrl || this.session.base).replace(/\/$/, '') })
      : undefined)
    if (!w || isRelay(w.url)) return
    if (this.native) {
      const s = await loginCandidate(w.url, undefined, w.hostId)
      if (this.stopped || this.wrong !== w) return
      await persistSession(s, { url: s.base, host_id: s.host_id, core_pub: s.core_pub, saved_at: s.saved_at })
      if (!this.stopped) this.adoptCommitted(s)
      return
    }
    const s = await loginCandidate(w.url, undefined, w.hostId)
    if (this.stopped || this.wrong !== w) return
    await persistSession(s, { url: s.base, host_id: s.host_id, core_pub: s.core_pub, saved_at: s.saved_at })
    if (!this.stopped) this.adoptCommitted(s)
  }

  /** 换机已写盘。丢弃原主机的连接、选路和资源票据，第一条 reader 走刚验证的地址。 */
  adoptCommitted(s: StoredSession) {
    this.bindingGen++
    this.lastRole = undefined
    if (this.native) {
      this.session = s
      this.wrong = undefined
      clearRejected()
      bootClear()
      this.route = new RouteStats()
      this.target = undefined; this.pendingDrop = undefined; this.startedAt = undefined
      this.relayRetried = this.authRejected = this.lanLatched = this.lanOnly = this.everUp = false
      this.urlIdx = this.attempt = this.failsBeforeHello = this.deadStrikes = 0
      this.info = { state: 'connecting' }
      this.setInfo(this.info)
      this.native.attach()
      this.native.start(s)
      return
    }
    this.teardown()
    this.session = s
    this.wrong = undefined
    clearRejected()
    bootClear()
    this.ticketCache.clear(); this.ticketInflight.clear()
    this.route = new RouteStats()
    this.target = undefined; this.pendingDrop = undefined; this.startedAt = undefined
    this.relayRetried = this.authRejected = this.lanLatched = this.lanOnly = this.everUp = false
    this.urlIdx = this.attempt = this.failsBeforeHello = this.deadStrikes = 0
    this.info = { state: 'connecting' }
    this.setInfo(this.info)
    this.openTo({ url: s.base, kind: urlKind(s.base), core_pub: s.core_pub })
  }

  /** 「重新登录」（连接条 / 整屏）：重新自动登录；要加入链接就进 ReconnectGate，被移除同此，其他失败照常退避 */
  async relogin() {
    clearTimeout(this.retryTimer)
    if (this.native) {
      await this.refreshAuth(true)
      return
    }
    await this.refreshAuth(true)
  }

  /** 确认卡里别的设备点了允许 / 重新登录成功：换上新会话，从头连 */
  adopt(s: StoredSession) {
    const sameHost = s.host_id ? s.host_id === this.session.host_id : !this.session.host_id && s.base === this.session.base
    if (!sameHost) { this.bindingGen++; this.lastRole = undefined }
    this.session = { ...(sameHost ? this.session : {}), ...s, saved_at: Date.now() }
    saveSession(this.session) // 同 refreshAuth、Android Graph.rejoin：合并后的会话当场落盘
    this.failsBeforeHello = 0; this.attempt = 0
    this.setInfo({ state: 'connecting', error: undefined, hostId: sameHost ? this.info.hostId : s.host_id, backOnCloudAt: sameHost ? this.info.backOnCloudAt : 0 })
    if (this.native) { this.native.attach(); this.native.start(this.session); return }
    this.restart()
  }

  private needsJoin() {
    clearTimeout(this.retryTimer)
    bootClear()
    this.setInfo({ state: 'idle', error: 'needs_join', retryIn: undefined })
  }

  private loginFailed(e: unknown) {
    if (this.stopped) return
    if (e instanceof DeviceRemovedError) { this.markRemoved(); return }
    if (e instanceof NeedsJoinError) { this.needsJoin(); return }
    if (e instanceof WrongCoreError) { this.wrongCore(e.url ?? this.target?.url ?? this.session.base, e.hostId); return }
    this.urlIdx++
    this.scheduleRetry(failureReason(e) ?? 'auth')
  }

  /** 「立即重试」（连接条按钮、切网、回前台、原生换了令牌；[user] = 用户亲手点的，降档的入口一并恢复）：新一轮从 0 计——失败次数、原因一并清掉，连接条马上回到「正在连接 / 正在重新连接…」；从首选地址重新来，不卡在上次挂住的入口（F77） */
  retryNow(user = false) {
    if (this.info.error === 'removed' || this.info.error === 'needs_join' || this.info.error === 'wrong_core') return // 要用户自己选，重试不替他选
    if (!user && this.halted()) return // 版本对不上：切网、回前台不自动重连，升级后用户点重试
    if (user) { this.route.clearDemoted(); this.lanLatched = false } // 用户点了重试：降档的入口、「只允许局域网」时跳过的公网入口都重新试
    this.attempt = 0; this.urlIdx = 0; this.failsBeforeHello = 0
    if (this.downSince) this.downSince = Date.now()
    if (this.info.state !== 'connected' && this.info.state !== 'local') this.setInfo({ state: this.everUp ? 'reconnecting' : 'connecting', fails: 0, error: undefined, retryIn: undefined })
    if (this.native) { this.native.attach(); this.registerNativeTunnel(); this.native.start(this.session); return }
    this.restart()
  }

  /** 刷新令牌；刷新令牌也失效就静默自动登录。任何失败（含超时、公网入口要确认的 401/503）都按退避继续试，不停（F77） */
  private async refreshAuth(relogin = false) {
    if (this.native) {
      this.setInfo({ state: this.everUp ? 'reconnecting' : 'connecting', retryIn: undefined, ...(relogin ? { error: undefined } : {}) })
      try {
        const ns = relogin
          ? await nativeAuthLogin({ base: this.session.base, node_id: this.session.node_id, bound: this.session.host_id })
          : await nativeAuthRefresh()
        if (this.stopped) return
        const updated = { ...this.session, ...ns, base: this.session.base, node_id: ns.node_id || this.session.node_id, saved_at: Date.now() } as StoredSession
        if (!ns.refresh_token) delete (updated as { refresh_token?: string }).refresh_token
        if (!ns.device_secret) delete (updated as { device_secret?: string }).device_secret
        this.session = updated
        this.failsBeforeHello = 0
        this.native.attach()
        this.native.start(updated)
        return
      } catch (e) {
        if (this.stopped) return
        const mapped = mapNativeAuthError(e)
        if (mapped instanceof DeviceRemovedError) this.markRemoved()
        else if (mapped instanceof NeedsJoinError) this.needsJoin()
        else if (mapped instanceof WrongCoreError) this.wrongCore(mapped.url ?? this.session.base, mapped.hostId)
        else this.loginFailed(mapped)
        return
      }
    }
    // 刷新途中有人重连过（立即重试 / 换会话 / stop 会把 openGen 加一）：刷新回来不再开第二条连接，也不再记失败
    const gen = this.openGen
    const binding = this.bindingGen
    const stale = () => this.stopped || gen !== this.openGen
    this.setInfo({ state: this.everUp ? 'reconnecting' : 'connecting', retryIn: undefined, ...(relogin ? { error: undefined } : {}) })
    try {
      const res = relogin ? await requestLogin(this.session.base, { bound: this.session.host_id ?? null }) : await this.refreshTokens()
      if (this.stopped || binding !== this.bindingGen) return
      checkBound(this.session.host_id, res, this.session.base) // 老 Core 不核对 bound：落到了别的 Familiar 上也不静默换过去（这里以前直接覆盖会话）
      const updated = { ...this.session, ...res, saved_at: Date.now() }
      if (!saveSession(updated)) return // 新绑定可能已写入，但页面还没接管它。
      this.session = updated
      saveDeviceSecret(res.device_secret)
      if (stale()) return // 过期的刷新也要往下走到存会话：Core 已轮换刷新令牌，丢掉回包手里就只剩作废的旧令牌
      this.failsBeforeHello = 0
      this.restart()
    } catch (e) {
      if (!stale()) this.loginFailed(e)
    }
  }

  /** 换一对令牌：中继入口只认 Noise WS（契约 2），HTTP /v1/auth/refresh 打不通时也改走它；其余照旧走 HTTP */
  private async refreshTokens(): Promise<LoginResult> {
    if (this.stopped) throw new Error('refresh_stopped') // 已经 stop（退出 / 换会话）：这次刷新不作数，连请求都不发
    const binding = this.bindingGen
    const relay = this.relayEntry()
    // 只剩中继这一条路（加入时就是经中继进的）：HTTP 那边根本没有可用的地址，直接走 Noise
    if (relay && isRelay(this.session.base)) return this.refreshOverRelay(relay)
    try {
      return await this.refreshOverHttp()
    } catch (e) {
      // 出门在外：名册里的局域网 / 公网入口都不通，只有中继活着——换 Noise 通道，别等到回家才连得上
      if (this.stopped || binding !== this.bindingGen) throw e
      if (!relay || !(e as { unreachable?: boolean }).unreachable) throw e
      return this.refreshOverRelay(relay)
    }
  }

  /** 中继上换令牌（refreshOverNoise，契约 2）：换到了就是新会话；两张凭据都不认了 → 只能重新拿一条加入链接；
   *  连不上 / 手上没有 Core 公钥 → 抛可重试的失败，照常退避重连（不把人踢去配对页） */
  private async refreshOverRelay(t: Target): Promise<LoginResult> {
    const pin = t.core_pub || this.session.core_pub
    if (!pin) throw Object.assign(new Error('refresh_unreachable'), { unreachable: true }) // 没有公钥就没法钉 Noise 握手，中继上没有别的路
    const r = await refreshOverNoise({ url: t.url, pin: b64u(pin), session: this.session })
    if (r && 'res' in r) return r.res
    if (r) throw new NeedsJoinError()
    throw Object.assign(new Error('refresh_unreachable'), { unreachable: true })
  }

  /** 名册里的中继入口：正在连的那条优先，其次名册里第一条中继（HTTP 打不通时唯一能换令牌的地址） */
  private relayEntry(): Target | undefined {
    const list = this.urls()
    return (this.via ? list.find((t) => t.url === this.via && isRelay(t.url)) : undefined) ?? list.find((t) => isRelay(t.url))
  }

  /** HTTP 换令牌（本机 / 局域网 / 公网入口）；打不通（fetch 抛错、超时）时标记 unreachable，交给 refreshTokens 决定要不要改走 Noise */
  private async refreshOverHttp(): Promise<LoginResult> {
    const binding = this.bindingGen
    const { base, host_id, node_id, refresh_token } = this.session
    const ac = new AbortController()
    const to = window.setTimeout(() => ac.abort(), NET.authTimeoutMs) // 对端不应答时 fetch 会一直挂着，重连就此停住
    let r: Response
    try {
      r = await fetch(base + '/v1/auth/refresh', {
        method: 'POST', headers: { 'content-type': 'application/json' }, signal: ac.signal,
        body: JSON.stringify({ refresh_token, node_id, bound: host_id || undefined }),
      }).finally(() => clearTimeout(to))
    } catch (e) {
      // 这条地址打不通（出门只剩中继 / 名册地址都不在）：不是令牌的问题，让调用方换 Noise 通道
      throw Object.assign(new Error('refresh_unreachable'), { unreachable: true, cause: e })
    }
    const fail = r.status === 429 || r.status === 409 ? await loginFailure(r) : null
    if (fail) throw fail
    // 401 = 刷新令牌真失效了：静默重新自动登录（被移除 / 只允许局域网 / 要确认由 autoLogin 分开抛）。
    // 403 先看码：授权类 403（围栏、角色不够、策略锁定…）说明这个令牌还有效，只是这件事不许做，
    // 拿它去换一个新会话既没用又会让页面以为被踢出去；老码（device_removed / lan_only / wrong_core）照旧走 autoLogin 分开抛。
    const forbiddenCode = r.status === 403 ? await failureCode(r) : undefined
    if (this.stopped || binding !== this.bindingGen) throw new Error('refresh_stopped')
    if (r.status === 403 && isAuthzCode(forbiddenCode)) { interceptFailure(403, forbiddenCode); throw Object.assign(new Error('refresh_forbidden'), { status: 403 }) }
    if (r.status === 401 || r.status === 403) return requestLogin(base, { bound: host_id ?? null })
    if (!r.ok) throw new Error(String(r.status))
    return await r.json()
  }

  private send(f: unknown) { if (this.ws?.readyState === 1) this.ws.send(JSON.stringify(f)) }

  /** Open a WebSocket stream through the active transport (native transport.ws.* in native mode). */
  openWs(path: string, protocols: string[] = []): Promise<TransportWsHandle> {
    if (this.native) return this.native.openWs(path, protocols)
    if (hasTunnel()) {
      const h = openTunnelWsHandle(path, protocols)
      if (h) return Promise.resolve({
        send: (d) => h.send(d),
        close: (code = 1000, reason = '') => h.close(code, reason),
        onMessage: (fn) => h.onMessage(fn),
        onClose: (fn) => h.onClose(fn),
      })
    }
    return Promise.reject(new CoreError('unsupported'))
  }

  /** 发一条二进制业务帧（语音上行）：Noise 连接走 sendBytes，明文 WebSocket 直接发字节；没连上返回 false */
  sendBinary(b: Uint8Array): boolean {
    if (this.native) return this.native.sendBinary(b)
    const ws = this.ws
    if (!ws || ws.readyState !== 1) return false
    if (ws instanceof NoiseSocket) return ws.sendBytes(b)
    ;(ws as WebSocket).send(b)
    return true
  }

  request<T = any>(method: string, params: Record<string, unknown> = {}, timeoutMs = 30_000): Promise<T> {
    if (method === 'chat.stream' || method === 'chat.option.select') return this.requestTurn<T>(method, params, timeoutMs)
    return this.sendRequest<T>(method, params, timeoutMs)
  }

  // 同一会话可以并发多轮。每轮从发出请求到 turn_done 始终占一个独立的忙态名额。
  private async requestTurn<T>(method: string, params: Record<string, unknown>, timeoutMs: number): Promise<T> {
    const key = 'req:r' + this.nextId++
    const turn: BusyTurn = { ids: [], earlyDone: [] }
    if (typeof params.session_id === 'string' && params.session_id) turn.session = params.session_id
    else if (!params.side) turn.session = 'main' // 主聊省略会话号，新旁聊则要等回执分配
    if (typeof params.client_message_id === 'string') turn.ids.push(params.client_message_id)
    this.turns.set(key, turn)
    this.live.turnStarted(key)
    try {
      const result = await this.sendRequest<T>(method, params, timeoutMs)
      const ack = result as { session_id?: string; message_id?: string | null; turn_id?: string; queued?: boolean; duplicate?: boolean } | null
      if (!ack?.session_id || ack.message_id === null || ack.queued || ack.duplicate) this.endTurn(key)
      else if (this.turns.has(key)) {
        turn.session = ack.session_id
        if (ack.message_id) turn.ids.push(ack.message_id)
        if (ack.turn_id) turn.ids.push(ack.turn_id)
        if (turn.earlyDone?.some((e) => e.session === turn.session && (!e.ids.length || e.ids.some((id) => turn.ids.includes(id))))) this.endTurn(key)
        delete turn.earlyDone
      }
      return result
    } catch (e) {
      this.endTurn(key)
      throw e
    }
  }

  private turnDone(p: EventFrame['payload']) {
    if (!p?.session_id || BACKGROUND_TURNS.has(p.origin)) return
    const ids = [p.turn_id, p.user_message_id, p.reply_to_message_id, p.message_id].filter(Boolean)
    const candidates = [...this.turns].filter(([, t]) => t.session === p.session_id)
    const match = candidates.find(([, t]) => t.ids.some((id) => ids.includes(id)))
    if (match) { this.endTurn(match[0]); return }
    // 旧事件只带会话号；有明确轮次时，终态可能比回执先到。
    if (!ids.length && candidates.length) { this.endTurn(candidates[0][0]); return }
    for (const t of this.turns.values()) {
      if (!t.session || t.session === p.session_id) t.earlyDone?.push({ session: p.session_id, ids })
    }
  }

  private endTurn(key: string) {
    this.turns.delete(key)
    this.live.turnEnded(key)
  }

  private clearTurns() {
    for (const key of this.turns.keys()) this.endTurn(key)
  }

  /** 发一个 req 并等 res。刚连上的首批请求若因「线路是死路」被换路打断，安全的（读 / 幂等写，resendSafe）在新连接上补发一次；
   *  其余照常抛 disconnected，由调用方决定要不要重来。 */
  private sendRequest<T>(method: string, params: Record<string, unknown>, timeoutMs: number): Promise<T> {
    if (this.native) return this.nativeRequest<T>(method, params, timeoutMs)
    const gen = this.deadGen
    return this.requestOnce<T>(method, params, timeoutMs).catch(async (e) => {
      if (e instanceof CoreError && e.remote && RETRY_LATER_CODES.has(e.code) && isReadMethod(method)) { // Core 说「稍后再试」：读类等一会儿重试一次
        await new Promise((r) => setTimeout(r, RETRY_LATER_BACKOFF_MS))
        return this.requestOnce<T>(method, params, timeoutMs)
      }
      if (!(e instanceof CoreError) || e.code !== 'disconnected' || this.deadGen === gen || !resendSafe(method)) throw e
      const until = Date.now() + RESEND_WAIT_MS
      while (!this.stopped && Date.now() < until && !(this.ws?.readyState === 1 && (this.info.state === 'connected' || this.info.state === 'local'))) await new Promise((r) => setTimeout(r, 50))
      return this.requestOnce<T>(method, params, timeoutMs)
    })
  }

  private requestOnce<T = any>(method: string, params: Record<string, unknown>, timeoutMs: number): Promise<T> {
    return new Promise((resolve, reject) => {
      const probingWinner = method === 'core.status' && this.ws === this.race?.winner && !!this.via
      if (this.ws?.readyState !== 1 || (this.info.state !== 'connected' && this.info.state !== 'local' && method !== 'client.invoke.result' && !probingWinner))
        return reject(new CoreError('offline'))
      const id = 'r' + this.nextId++
      const timer = window.setTimeout(() => { this.pending.delete(id); this.linkTimeout(); reject(new CoreError('timeout', method)) }, timeoutMs)
      this.pending.set(id, { resolve, reject, timer })
      if (method === 'chat.list.select') params = withClientTz(params) // 列表卡点选也会发一条消息（S-TM-11）
      if (method === 'chat.stream' || method === 'chat.option.select') {
        params = withClientTz(params) // safety S-TM-11：设备时区随消息带上，Core 只在和他的时区不同时给模型补一个设备时间
      } else {
        if (!this.replied && timeoutMs > ROUTE.firstReplyMs + ROUTE.firstProbeMs) this.watchFirstReply(id, this.ws)
      }
      this.send({ type: 'req', id, method, params })
    })
  }

  /** 刚连上、这条连接还没回过任何 res：首批请求发出 ROUTE.firstReplyMs 内一帧回音都没有，就发一个 ping 再等 ROUTE.firstProbeMs；ping 也没回音 = 这条线路多半是死路，
   *  不等 30 s 超时，马上断开换路。有任何一帧回来（Core 只是慢、链路是活的）就不动，照原来的超时等。 */
  private watchFirstReply(id: string, ws: unknown) {
    const sentAt = Date.now()
    const dead = () => this.pending.has(id) && this.ws === ws && !this.replied && this.live.sinceRx() >= Date.now() - sentAt // sinceRx ≥ 发出后经过的时间 ⇔ 发出之后没收到过任何帧
    window.setTimeout(() => {
      if (!dead()) return
      this.send({ type: 'ping' }) // 直接发，不经 live：live.probe 只会判死后原路重连，不换路
      window.setTimeout(() => { if (dead()) this.abandonDeadPath(ws) }, ROUTE.firstProbeMs)
    }, ROUTE.firstReplyMs)
  }

  /** 判这条线路是死路：记一次入口失败、断开、马上重新选路重连。防抖：每条连接只换一次；两次换路至少隔 ROUTE.deadPathCooldownMs；连续 ROUTE.maxDeadPathReroutes 次换了还没回包就不再换 */
  private abandonDeadPath(ws: unknown): boolean {
    if (this.ws !== ws || this.abandonedWs === ws) return false // 同一条连接上几个首批请求同时超时：只算一次
    const now = Date.now()
    if (this.deadStrikes >= ROUTE.maxDeadPathReroutes || now - this.lastDeadAt < ROUTE.deadPathCooldownMs) return false
    this.abandonedWs = ws; this.deadStrikes++; this.lastDeadAt = now; this.deadGen++
    if (this.via) this.route.fail(this.via)
    console.warn('[pam] Initial requests unanswered, switching routes:', this.via)
    clearTimeout(this.retryTimer); this.attempt = 0 // 不先退避
    this.dropDead()
    this.pendingDrop = undefined // 失败已经记过了，不等下次 hello_ok 再记一次
    return true
  }

  /**
   * 大文件（附件上传）走哪条路（lib/bulkRoute.ts）：达到 client_config.media.bulk_min_mb 且名册有 https 入口（或当前就是局域网）→ 直连那个入口，
   * 请求要带 X-Pam-Bulk（SW 据此放行，不进 Noise 隧道）；否则用当前地址，Noise 连着时同源请求由 SW 转进隧道。令牌一律走 Authorization 头，不放地址参数。
   * Core 对名册里的地址开了 /v1/uploads、/v1/files 的跨域（含 X-Pam-Bulk、Range）。
   */
  bulkRoute(path: string, size = -1): { url: string; direct: boolean; conn?: boolean } {
    if (this.native) return this.native.bulkRoute(path, size)
    const base = this.httpBase()
    const min = bulkMinBytes(clientConfig())
    const d = directBase(base, this.session.roster ?? [], size, min, urlKind, location.protocol)
    if (d) return { url: d + path, direct: true }
    // 没有直连入口：Noise 连着、页面有 Service Worker 时另开第二条加密连接（请求发给本页同源，SW 转给页面，页面按 X-Pam-Bulk: conn 选连接）
    if (useSecondConn(d, size, min, hasTunnel(), !!globalThis.navigator?.serviceWorker?.controller)) return { url: location.origin + path, direct: false, conn: true }
    return { url: base.replace(/\/+$/, '') + path, direct: false }
  }

  /** 不关心直连时用（删半截上传等小请求）：当前地址 */
  bulkUrl(path: string, size = -1) { return this.bulkRoute(path, size).url }

  /** 取消半截上传（DELETE /v1/uploads/{id}）：小请求，跟随当前线路；经中继时必须走 Noise 隧道
   *  （中继不转普通 HTTP，P1-2），令牌始终现读走 Authorization。
   *  这是后台 best-effort 清理：不经过全局 401/403 分流，旧连接的附件删除绝不能把新账号 / 新绑定踢出去。
   *  中继线路但隧道不在（例如 client.stop() 后）时不能退回普通 HTTP——中继会回 404 被误当成已删除，直接返回 false。
   *  返回是否已确认删除 / 已不存在；网络失败返回 false（调用方按 best-effort 取消，不抛错）。 */
  async deleteUpload(uploadId: string): Promise<boolean> {
    if (this.native) return this.native.deleteUpload(uploadId)
    const id = encodeURIComponent(String(uploadId || '').trim())
    if (!id) return false
    const path = `/v1/uploads/${id}`
    const headers = this.httpAuthHeaders()
    try {
      let r: Response
      const base = this.httpBase()
      if (isRelay(base) || isRelayUrl(base)) {
        if (!hasTunnel()) return false
        r = await tunnelFetch(path, { method: 'DELETE', headers })
      } else {
        // 不走 httpFetch：它会对 401/403 触发全局拦截（清会话 / 重新登录）。
        r = await fetch(this.bulkUrl(path, -1), { method: 'DELETE', headers })
      }
      return r.ok || r.status === 404
    } catch (e) {
      console.warn('[pam] Upload cancellation failed:', e)
      return false
    }
  }

  /** 落到本机核时由哪台设备回答：连的是回环地址才是这台设备（壳内 mac，浏览器按 UA 分手机 / 电脑）；
   *  连的是别处的 local 角色 Core（临时云端、别的设备）认不出是谁，返回 null，横幅用中性说法 */
  answeredBy(): 'mac' | 'phone' | 'computer' | null {
    if (this.native) return this.native.answeredBy()
    const u = this.via ?? this.target?.url
    if (!u || urlKind(u) !== 'local') return null
    return isMacShell() ? 'mac' : deviceFamily()
  }

  /** 现在是经中继连着的（按入口类型，不看主机）：中继只转 Noise WS，要 WebSocket 的地方（云电脑画面）得走隧道 */
  viaRelay() { return this.native ? this.native.viaRelay() : (!!this.via && isRelay(this.via) && this.ws instanceof NoiseSocket) }

  /** 连着时系统时区变了（换了地方、手动改了）：回到前台时报给 Core（device.timezone），所在地不用等下次重连（R3-29） */
  private sentTz: string | undefined
  private tzWatched = false
  private watchTz() {
    if (this.tzWatched || typeof window === 'undefined') return
    this.tzWatched = true
    const check = () => {
      const tz = deviceTz()
      if (!tz || tz === this.sentTz) return
      this.sentTz = tz // 没连着就留给下次握手带上
      if (this.ws?.readyState === 1) this.request('device.timezone', { tz }).catch(() => {})
    }
    window.addEventListener('focus', check)
    document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') check() })
  }

  /** 附件跟随已完成握手的线路。切网不改绑定，也不把鉴权头发给尚未验证的候选地址。 */
  httpBase(): string {
    if (this.native) return this.native.httpBase() || this.session.base
    return this.via ?? this.session.base
  }

  /** 当前 HTTP 目标在中继上且 Noise 隧道活着：中继不转普通 HTTP，只能走隧道 */
  usesRelayHttp(): boolean {
    if (this.native) return this.native.usesRelayHttp()
    const base = this.httpBase()
    return hasTunnel() && (isRelay(base) || isRelayUrl(base))
  }

  /** 页面 / iframe 用的地址（产物原文、noVNC）：**令牌不再进查询串**（B8）——
   *  放进 `#fragment`，浏览器不把 fragment 发给服务端、不进 Referer、不进访问日志 / 历史记录 / 代理日志，
   *  页面自己的 JS 从 `location.hash` 取（Core 的 vnc.html 已经是 `location.hash` 优先，见 browser/vnc.html 的
   *  `new URLSearchParams(location.hash.slice(1))`）；一键「复制链接」也不会带出令牌。
   *  查询串原样保留（inline=1 / v=… 这类参数一个不少）。
   *
   *  opts.mode：
   *   - 'fragment'（默认）：地址里带 `#access_token=…`，给 iframe / 页面内 JS 用；
   *   - 'none'：一个令牌都不带。要用 Authorization 头自己发请求时用这个（配合 httpAuthHeaders / httpFetchAuth）。
   *  能发 header 的一律走 header（fetch），只有 iframe 这类带不了 header 的才要 fragment。 */
  httpUrl(path: string, opts: { mode?: 'fragment' | 'none' } = {}) {
    if (this.native) return this.nativeUrl(path)
    const base = this.httpBase()
    const u = new URL(base + path)
    u.hash = '' // 调用方自己带的 #t=0.001 之类会被覆盖：这里只管鉴权片段，别的片段由调用方最后拼
    const mode = opts.mode ?? 'fragment'
    const tok = this.session.access_token
    if (mode === 'none' || !tok) return u.toString()
    u.hash = new URLSearchParams({ access_token: tok }).toString()
    return u.toString()
  }

  /** 发给 Core 的 HTTP 请求头（B8）：令牌只走 Authorization，地址里一个字节都不带。
   *  壳里由壳另外补 `X-Pam-Local`（本机身份，契约第 1 条）；浏览器里没有那个凭据，只带 Bearer。 */
  httpAuthHeaders(extra: Record<string, string> = {}): Record<string, string> {
    if (this.native) {
      const h: Record<string, string> = {}
      for (const [k, v] of Object.entries(extra)) if (!/^(authorization|cookie|x-pam-local)$/i.test(k)) h[k] = v
      return h
    }
    const h: Record<string, string> = { ...extra }
    if (this.session.access_token) h.authorization = 'Bearer ' + this.session.access_token
    return h
  }

  /** 带身份头 + 全局 401/403 分流的 HTTP 请求（产物原文、下载、截图…凡是能在 JS 里发的都走这条）：
   *  地址不带令牌、头里带；401 清会话、403 device_limit 只提示不清会话（lib/http.ts 的分流）。 */
  httpFetchAuth(path: string, init: RequestInit = {}): Promise<Response> {
    if (this.native) return this.nativeHttpFetch(path, init)
    const h = this.httpAuthHeaders((init.headers as Record<string, string> | undefined) ?? {})
    if (this.usesRelayHttp()) {
      return tunnelFetch(path, { ...init, headers: h }).then((r) => {
        if (!r.ok && (r.status === 401 || r.status === 403)) void failureCode(r).then((code) => interceptFailure(r.status, code))
        return r
      })
    }
    return httpFetch(this.httpUrl(path, { mode: 'none' }), { ...init, headers: h })
  }

  private async nativeHttpFetch(path: string, init: RequestInit = {}): Promise<Response> {
    const rawHeaders = init.headers
    const headers: Record<string, string> = {}
    if (rawHeaders) {
      if (typeof Headers !== 'undefined' && rawHeaders instanceof Headers) rawHeaders.forEach((v, k) => { headers[k] = v })
      else if (Array.isArray(rawHeaders)) for (const [k, v] of rawHeaders) headers[String(k)] = String(v)
      else for (const [k, v] of Object.entries(rawHeaders as Record<string, string>)) if (v != null) headers[k] = String(v)
    }
    let body: Uint8Array | ReadableStream<Uint8Array> | string | undefined
    const rb = init.body
    if (rb != null) {
      if (typeof rb === 'string') body = rb
      else if (rb instanceof Uint8Array) body = rb
      else if (rb instanceof ArrayBuffer) body = new Uint8Array(rb)
      else if (ArrayBuffer.isView(rb)) body = new Uint8Array(rb.buffer, rb.byteOffset, rb.byteLength)
      else if (typeof URLSearchParams !== 'undefined' && rb instanceof URLSearchParams) body = rb.toString()
      else if (typeof Blob !== 'undefined' && rb instanceof Blob) body = new Uint8Array(await rb.arrayBuffer())
      else if (typeof ReadableStream !== 'undefined' && rb instanceof ReadableStream) body = rb as ReadableStream<Uint8Array>
      else body = new Uint8Array(await new Response(rb as BodyInit).arrayBuffer())
    }
    const method = (init.method ?? 'GET').toUpperCase() as 'GET' | 'POST' | 'PUT' | 'DELETE' | 'HEAD'
    const r = await this.native!.http(path, {
      method: ['GET', 'POST', 'PUT', 'DELETE', 'HEAD'].includes(method) ? method : 'GET',
      headers, auth: 'session', body,
      ...(init.signal ? { signal: init.signal } : {}),
    })
    const bytes = r.body instanceof Uint8Array ? r.body : new Uint8Array(await new Response(r.body as ReadableStream<Uint8Array>).arrayBuffer())
    const nullBody = [101, 204, 205, 304].includes(r.status)
    const resp = new Response(nullBody ? null : (bytes as unknown as BodyInit), { status: r.status, headers: r.headers })
    if (!resp.ok && (resp.status === 401 || resp.status === 403)) void failureCode(resp).then((c) => interceptFailure(resp.status, c))
    return resp
  }

  /** 给 src / href 和原生 file.open 换短期票据。Core 只返回 ticket 和 expires_in。
   *  始终在当前 Core 的原资源地址上追加票据，保留查询参数，不附带登录令牌。
   *  老 Core 不支持换票时沿用 httpUrl 的片段地址。 */
  async ticketUrl(path: string): Promise<string> {
    return this.ticketSrc(path, { fresh: true })
  }

  /** 同 path 换出来的带票地址，票的有效期内复用（path → {url, expiresAt}）；并发只发一次 RPC。
   *  Core 限制每张票的使用次数，允许分段读取及同一资源重复加载。
   *  有效期按 Core 给的 expires_in 减 8 秒算、最多 30 秒；元素加载失败时调用方 `dropTicket(path)` 作废，
   *  重试（fresh: true）一律跳过缓存重取一张新票。 */
  private ticketCache = new Map<string, { url: string; expiresAt: number }>()
  private ticketInflight = new Map<string, Promise<string>>()

  /** 直接可放进 src / href 的地址（给 <img> / <video> / <a download> 这些带不了 Authorization 头的地方）：
   *  内部异步换票、拼 `?ticket=…`（原有 query 保留）；未登录 / 老 Core 没这个 RPC / 壳内本机凭据场景
   *  **退回 httpUrl(path)**，不让换票失败把图变成空白。path 为空（外部地址、data:）原样交出。 */
  async ticketSrc(path: string, opts: { fresh?: boolean; retries?: number } = {}): Promise<string> {
    if (this.native) return this.native.ticketSrc(path, opts)
    if (!path || !path.startsWith('/')) return path
    const now = Date.now()
    const hit = this.ticketCache.get(path)
    if (!opts.fresh && hit && hit.expiresAt > now) return hit.url
    if (opts.fresh) { this.ticketCache.delete(path); this.ticketInflight.delete(path) }
    const going = this.ticketInflight.get(path)
    if (going) return going
    // 退避重试必须放在这里：mintTicket 自己吞异常、永远 resolve（回退地址），调用方的 reject 分支不可达
    //（真机回归实测：阻断通道后 70ms 就发出无票请求）。只在「拿不到票」时重试，拿到票立刻返回。
    const backoff = [300, 900, 2_000]
    const tries = Math.max(0, Math.min(3, opts.retries ?? 0))
    const p = (async () => {
      for (let k = 0; ; k++) {
        const r = await this.mintTicket(path)
        if (r.ticket) {
          if (this.ticketCache.size > 64) this.ticketCache.clear() // 一台设备手里也就几十张票：不留历史
          this.ticketCache.set(path, { url: r.url, expiresAt: Date.now() + Math.min(30_000, Math.max(5_000, (r.expiresIn - 8) * 1_000)) })
          return r.url
        }
        if (k >= tries) return r.url
        await new Promise<void>((res) => { setTimeout(res, backoff[Math.min(k, backoff.length - 1)]) })
      }
    })().finally(() => { if (this.ticketInflight.get(path) === p) this.ticketInflight.delete(path) })
    this.ticketInflight.set(path, p)
    return p
  }

  /** 这张带票地址已经用掉了（加载失败 / 401）：把缓存条目丢掉，下次 ticketSrc 重取新票 */
  dropTicket(path: string) {
    if (this.native) { this.native.dropTicket(path); return }
    this.ticketCache.delete(path)
  }

  /** 换一张票：成功给 {url, ticket, expiresIn}，失败（未登录 / unknown_method / 离线）给 httpUrl 的回退地址 + ticket='' */
  private async mintTicket(path: string): Promise<{ url: string; ticket: string; expiresIn: number }> {
    try {
      const r = await this.request<{ ticket?: unknown; expires_in?: unknown }>('auth.url_ticket', { path }, 5_000)
      const n = Number(r?.expires_in)
      const expiresIn = Number.isFinite(n) && n > 0 ? n : 60
      const ticket = typeof r?.ticket === 'string' ? r.ticket : ''
      if (ticket) {
        const u = new URL(this.httpUrl(path, { mode: 'none' }))
        u.searchParams.set('ticket', ticket)
        return { url: u.toString(), ticket, expiresIn }
      }
    } catch { /* 老 Core 没这个 RPC / 没登录 / 本机凭据：退回不带令牌的地址（由调用方补 Authorization 头） */ }
    return { url: this.httpUrl(path, { mode: 'none' }), ticket: '', expiresIn: 0 }
  }
}

/** 从一个地址里去掉所有凭据痕迹（B8）：查询串里的 access_token 与片段里的那份都删掉。
 *  给「把链接交给别人 / 交给系统浏览器 / 手机」的场合用（网页产物、云项目链接、分享链接）——
 *  这些地址本来就是能力地址，不该带着登录令牌走。 */
export function stripToken(url: string): string {
  try {
    const absolute = /^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(url)
    const u = new URL(url, 'http://local.invalid')
    u.searchParams.delete('access_token')
    if (u.hash) {
      const h = new URLSearchParams(u.hash.slice(1))
      if (h.has('access_token')) { h.delete('access_token'); u.hash = h.has('') || h.toString() ? h.toString() : '' }
    }
    if (absolute) return u.toString()
    const rel = u.pathname + u.search + u.hash
    return url.startsWith('/') || rel.startsWith('/') ? rel : url
  } catch { return url }
}

/** <img src> / <video src> / <a href> 用的带票地址（B8 收尾）：进组件时异步换票，拿不到就退回 httpUrl。
 *  首帧给空串（调用方写 `src={src || undefined}`，不起请求、不裂图），票到了再赋值；
 *  path 变了 / 卸载后不再 setState。n 是调用方本来就有的重试计数：变了就跳过缓存重取一张新票。
 *  fresh：每次挂载都重取（票一次性，看图器这种「一次显示一次请求」的地方用），不吃缓存。 */
export function useTicketSrc(c: CoreClient, path: string, n = 0, fresh = false): string {
  const [src, setSrc] = useState('')
  useEffect(() => {
    let alive = true
    let objectUrl: string | null = null
    if (!path) { setSrc(''); return }
    const target = path.startsWith('/') ? c.httpUrl(path, { mode: 'none' }) : ''
    // 中继上 <img>/<video> 拿不到带票地址（Cloudflare 只转 Noise WS，普通 HTTP 直接 404）：经隧道取回 Blob 再给 object URL
    if (target && c.usesRelayHttp()) {
      c.httpFetchAuth(path)
        .then((r) => (r.ok ? r.blob() : Promise.reject(new Error('http ' + r.status))))
        .then((b) => {
          if (!alive) return
          const u = URL.createObjectURL(b)
          objectUrl = u
          setSrc(u)
        })
        .catch(() => { if (alive) setSrc('') })
      return () => { alive = false; if (objectUrl) { URL.revokeObjectURL(objectUrl); objectUrl = null } }
    }
    // 已有会话刷新时 WS 还没握手完，换票会先失败；退避重试在 ticketSrc 内部（它不 reject），
    // 这里只把最终地址（带票，或拿不到票时的回退地址）交给 <img>。
    c.ticketSrc(path, { fresh: fresh || n > 0, retries: 3 })
      .then((u) => {
        if (!alive) return
        if (/[?#&]access_token=/.test(u)) {
          // Never hand a bearer-token URL to <img>/<video>: fall back to an authenticated blob fetch.
          c.httpFetchAuth(path)
            .then((r) => (r.ok ? r.blob() : Promise.reject(new Error('http ' + r.status))))
            .then((b) => { if (alive) { objectUrl = URL.createObjectURL(b); setSrc(objectUrl) } })
            .catch(() => { if (alive) setSrc('') })
          return
        }
        setSrc(u)
      })
      .catch(() => { if (alive) setSrc(c.httpUrl(path, { mode: 'none' })) })
    return () => { alive = false; if (objectUrl) { URL.revokeObjectURL(objectUrl); objectUrl = null } }
  }, [c, path, n, fresh])
  return src
}

/** 设备的 IANA 时区；拿不到返回 undefined（hello.tz、client_tz 都用它） */
export function deviceTz(): string | undefined {
  try { return Intl.DateTimeFormat().resolvedOptions().timeZone || undefined } catch { return undefined }
}
const startTz = deviceTz()

/** safety S-TM-11：设备的 IANA 时区（拿不到就不带）；调用方自己给了 client_tz 就不覆盖 */
function withClientTz(params: Record<string, unknown>): Record<string, unknown> {
  if (params.client_tz) return params
  const tz = deviceTz()
  return tz ? { ...params, client_tz: tz } : params
}
