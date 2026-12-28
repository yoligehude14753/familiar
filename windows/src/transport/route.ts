// Route / header policy for the native transport (shared zero-divergence rules from shell_transport.json):
// - tokens never appear in URLs;
// - Authorization always comes from native memory (never from the page's headers);
// - X-Pam-Local is added only for the configured loopback local Core, never for relay / public origins;
// - route order mirrors web client.entryOrder (custom entry → base → roster by priority).
import { TransportError, isRelativeRequestPath } from './contract'
import type { NativeCustomEntry, NativeRosterEntry, NativeSessionPayload } from './contract'

export type RouteKind = 'lan' | 'tailscale' | 'public' | 'relay' | 'local'

export interface RouteTarget {
  url: string
  kind?: RouteKind
  core_id?: string
  core_pub?: string
  relay: boolean
}

export function trimBase(url: string): string {
  return String(url || '').trim().replace(/\/+$/, '')
}

export function isRelayUrl(url: string): boolean {
  return /\/h\/[a-z2-7]{16}\/?$/.test(String(url || ''))
}

export function isLoopbackUrl(url: string): boolean {
  try {
    const u = new URL(url)
    if (u.protocol !== 'http:' && u.protocol !== 'https:') return false
    const host = u.hostname.replace(/^\[|\]$/g, '').toLowerCase()
    return host === 'localhost' || host === '::1' || /^127(?:\.\d{1,3}){3}$/.test(host)
  } catch {
    return false
  }
}

export function originOf(url: string): string | null {
  try {
    const u = new URL(url)
    if (u.protocol !== 'http:' && u.protocol !== 'https:') return null
    return u.origin
  } catch {
    return null
  }
}

export function sameOrigin(a: string, b: string): boolean {
  const oa = originOf(a)
  return oa !== null && oa === originOf(b)
}

/** Effective loopback endpoint (protocol + port): localhost / ::1 / 127.0.0.0/8 are the same machine. */
function loopbackEndpoint(url: string): { protocol: string; port: string } | null {
  if (!isLoopbackUrl(url)) return null
  try {
    const u = new URL(url)
    return { protocol: u.protocol, port: u.port || (u.protocol === 'https:' ? '443' : '80') }
  } catch {
    return null
  }
}

/** Two loopback URLs on the exact same protocol and effective port. Remote origins never match,
 *  even when their own origins are identical; browser/navigation sameOrigin handles normal origins. */
export function sameLoopbackOrigin(a: string, b: string): boolean {
  if (!isLoopbackUrl(a) || !isLoopbackUrl(b)) return false
  const ea = loopbackEndpoint(a)
  const eb = loopbackEndpoint(b)
  return !!ea && !!eb && ea.protocol === eb.protocol && ea.port === eb.port
}

export function urlKind(url: string): RouteKind | undefined {
  if (isRelayUrl(url)) return 'relay'
  let u: URL
  try { u = new URL(url) } catch { return undefined }
  const h = u.hostname.replace(/^\[|\]$/g, '').toLowerCase()
  if (h === 'localhost' || h === '::1' || /^127(?:\.\d{1,3}){3}$/.test(h)) return 'local'
  const m = /^(\d+)\.(\d+)\.\d+\.\d+$/.exec(h)
  if (m) {
    const a = Number(m[1])
    const b = Number(m[2])
    if (a === 100 && b >= 64 && b < 128) return 'tailscale'
    return a === 10 || (a === 172 && b >= 16 && b < 32) || (a === 192 && b === 168) || (a === 169 && b === 254) ? 'lan' : 'public'
  }
  if (h.includes(':')) return /^f[cd]/.test(h) || /^fe80/.test(h) ? 'lan' : 'public'
  return u.protocol === 'https:' ? 'public' : 'lan'
}

export function routeTier(kind?: string): number {
  if (kind === 'local' || kind === 'lan') return 0
  if (kind === 'tailscale' || kind === 'public') return 1
  if (kind === 'relay') return 2
  return 1
}

/** Ordered connection candidates: custom entry → base → roster by priority; de-duplicated after trimming. */
export function routeOrder(session: NativeSessionPayload, custom?: NativeCustomEntry | null): RouteTarget[] {
  const out: RouteTarget[] = []
  const seen = new Set<string>()
  const add = (url: string, extra: Partial<RouteTarget> = {}) => {
    const clean = trimBase(url)
    if (!clean || seen.has(clean)) return
    seen.add(clean)
    const kind = extra.kind ?? urlKind(clean)
    out.push({
      url: clean,
      ...(kind ? { kind } : {}),
      ...(extra.core_id ? { core_id: extra.core_id } : {}),
      ...(extra.core_pub ? { core_pub: extra.core_pub } : {}),
      relay: kind === 'relay' || isRelayUrl(clean),
    })
  }
  const entry = custom !== undefined ? custom : session.custom_entry
  if (entry && typeof entry.url === 'string') add(entry.url, { core_pub: entry.core_pub })
  add(session.base)
  const roster: NativeRosterEntry[] = Array.isArray(session.roster)
    ? [...session.roster].filter((r) => r && typeof r.url === 'string').sort((a, b) => (Number(a.priority) || 0) - (Number(b.priority) || 0))
    : []
  for (const r of roster) {
    const kind = r.kind && ['lan', 'tailscale', 'public', 'relay', 'local'].includes(r.kind) ? r.kind as RouteKind : undefined
    add(r.url, { kind, core_id: r.core_id })
  }
  return out
}

export function relayCandidates(session: NativeSessionPayload, custom?: NativeCustomEntry | null): RouteTarget[] {
  return routeOrder(session, custom).filter((t) => t.relay || isRelayUrl(t.url))
}

export interface NativeLocalCoreConfig {
  url?: string
  headers?: () => Record<string, string>
}

export function isConfiguredLocalCore(url: string, sessionBase: string, localCoreUrl?: string): boolean {
  if (isRelayUrl(url)) return false
  if (localCoreUrl) {
    return isLoopbackUrl(localCoreUrl) && sameLoopbackOrigin(url, localCoreUrl)
  }
  // Without an explicit local Core URL, only a loopback session base counts as the local Core.
  return isLoopbackUrl(sessionBase) && sameLoopbackOrigin(url, sessionBase)
}

const DROP_REQUEST_HEADERS = /^(authorization|proxy-authorization|cookie|x-pam-local|x-pam-bulk|host|connection|content-length|transfer-encoding)$/i

/** Sanitize page-supplied headers: auth / local credentials are owned by native memory. */
export function cleanRequestHeaders(headers?: Record<string, string> | null): Record<string, string> {
  const out: Record<string, string> = {}
  if (!headers || typeof headers !== 'object') return out
  for (const [k, v] of Object.entries(headers)) {
    if (typeof v !== 'string' || !k) continue
    if (DROP_REQUEST_HEADERS.test(k)) continue
    out[k] = v
  }
  return out
}

export function buildRequestHeaders(o: {
  url: string
  sessionBase: string
  accessToken?: string
  auth?: 'session' | 'none'
  headers?: Record<string, string> | null
  localCoreUrl?: string
  localCoreHeaders?: () => Record<string, string>
}): Record<string, string> {
  const out = cleanRequestHeaders(o.headers)
  // Authorization is only ever attached to the active route origin (or the configured loopback local Core);
  // a page-supplied absolute URL must never receive the native bearer token.
  const trustedTarget = sameOrigin(o.url, o.sessionBase)
    || (isLoopbackUrl(o.sessionBase) && sameLoopbackOrigin(o.url, o.sessionBase))
    || (!!o.localCoreUrl && sameLoopbackOrigin(o.url, o.localCoreUrl))
  if (o.auth !== 'none' && o.accessToken && trustedTarget) {
    for (const key of Object.keys(out)) if (key.toLowerCase() === 'authorization') delete out[key]
    out.Authorization = `Bearer ${o.accessToken}`
  }
  if (o.auth !== 'none' && isConfiguredLocalCore(o.url, o.sessionBase, o.localCoreUrl)) {
    const local = o.localCoreHeaders?.() ?? {}
    for (const [k, v] of Object.entries(local)) {
      if (typeof v === 'string' && k.toLowerCase() === 'x-pam-local') out['X-Pam-Local'] = v
    }
  }
  return out
}

/** Absolute request URL: path appended to route base without ever putting tokens in query/hash. */
export function requestUrl(base: string, path: string): string {
  const clean = trimBase(base)
  const p = String(path || '')
  if (!isRelativeRequestPath(p)) throw new TransportError('bad_request', 'request path must be relative and start with /')
  const u = new URL(clean + (p.startsWith('/') ? p : `/${p}`))
  u.hash = ''
  // Native auth always travels in headers, never in query parameters.
  for (const key of [...u.searchParams.keys()]) {
    if (key.toLowerCase() === 'access_token') u.searchParams.delete(key)
  }
  return u.toString()
}

export function wsUrlFor(base: string, path: string): string {
  const url = new URL(requestUrl(base, path))
  url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:'
  return url.toString()
}

export function noiseUrlFor(base: string): string {
  const url = new URL(trimBase(base) + '/v1/noise')
  url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:'
  return url.toString()
}

// Friendly aliases for callers/tests using descriptive names.
export const isLocalCoreTarget = isConfiguredLocalCore
export const selectRoutes = routeOrder
export const httpHeadersFor = buildRequestHeaders
