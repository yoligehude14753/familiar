// 大文件走哪条路（M54，Android BulkRoute.kt / macOS 壳同一套规则）：文件达到 client_config.media.bulk_min_mb（默认 8 MB）、且名册里有 https 入口
// （或当前就是局域网直连）时，请求带 X-Pam-Bulk: 1，Service Worker 放行，走独立的 HTTP 连接，不占聊天那条加密连接；
// 没有直连入口（只连着中继 / 国内明文入口）而 Noise 连着、页面有 Service Worker 时，请求带 X-Pam-Bulk: conn，由页面另开第二条加密连接传（lib/bulkConn.ts，X41）；文件不到阈值仍走聊天那条隧道。直连 / 第二条连接连续失败两次就换回聊天隧道，同一个续传会话、偏移不归零（[BulkFailover]）。纯函数，test/bulkRoute.test.ts。
export const BULK_HEADER = 'X-Pam-Bulk'
export const DEFAULT_BULK_MIN_MB = 8
/** X-Pam-Bulk 的值：1 = 直连（SW 放行走网络）；conn = 第二条加密连接（SW 照常转给页面，页面按头选连接） */
export const BULK_DIRECT = '1'
export const BULK_CONN = 'conn'
/** 直连连续失败几次就换回隧道 */
export const DIRECT_FAILS = 2

export interface RosterEntry { url: string; kind?: string }

/** 阈值（字节）：Core 下发的 client_config.media.bulk_min_mb（正数才用），缺省 8 MB */
export function bulkMinBytes(cfg: { media?: { bulk_min_mb?: number } } | undefined): number {
  const v = cfg?.media?.bulk_min_mb
  return (typeof v === 'number' && v > 0 && Number.isFinite(v) ? v : DEFAULT_BULK_MIN_MB) * 1024 * 1024
}

/**
 * 能直连 HTTP 的入口地址，没有返回 null：文件不到阈值（或大小不知道）→ null；当前地址是局域网 / tailnet / 本机 → 就是它
 * （页面是 https 时 http 地址会被浏览器当混合内容拦下，不选）；否则名册里 kind 为 public 的 https 入口（当前地址若是其中之一先用它）。
 * 中继不转 HTTP，不算。按名册的 kind 选，不写死任何域名。
 */
export function directBase(cur: string, roster: RosterEntry[], size: number, minBytes: number, kindOf: (u: string) => string | undefined, pageProtocol = 'https:'): string | null {
  if (!(size >= 0) || size < minBytes) return null
  const trim = (u: string) => u.replace(/\/+$/, '')
  const okForPage = (u: string) => !(pageProtocol === 'https:' && u.startsWith('http:'))
  const k = kindOf(cur)
  if ((k === 'lan' || k === 'tailscale' || k === 'local') && okForPage(cur)) return trim(cur)
  const pub = roster.map((r) => ({ url: trim(r.url), kind: r.kind ?? kindOf(r.url) })).filter((r) => r.kind === 'public' && r.url.startsWith('https://')).map((r) => r.url)
  if (k === 'public' && cur.startsWith('https://') && pub.includes(trim(cur))) return trim(cur)
  return pub[0] ?? null
}

/** 这次大文件要不要走第二条加密连接：够大、没有直连入口、Noise 连着、页面有 Service Worker 控制着（请求才会被转进页面） */
export function useSecondConn(direct: string | null, size: number, minBytes: number, tunnelUp: boolean, swControlled: boolean): boolean {
  return !direct && size >= 0 && size >= minBytes && tunnelUp && swControlled
}

/** PUT 回 429 too_many_uploads 时等多久再原地重试（Retry-After 秒，没给或不合理按 2 秒，最多 30 秒；Android BulkRoute.busyWaitMs 同式） */
export function busyWaitMs(retryAfter: string | null | undefined): number {
  const s = Number.parseInt(String(retryAfter ?? '').trim(), 10)
  return (Number.isFinite(s) ? Math.min(30, Math.max(1, s)) : 2) * 1000
}

/** 上传 / 续传时的换路（契约「大文件选路与换路」，用例 proto/vectors/bulk_route.json）：先直连（或第二条连接），连续失败 [DIRECT_FAILS] 次换回聊天隧道，回到隧道后一直用它。
 *  PUT 回 429 不是失败，不要调 failed() */
export class BulkFailover {
  direct: boolean
  conn: boolean
  private streak = 0
  constructor(direct: boolean, conn = false) { this.direct = direct; this.conn = conn }
  /** 在用直连或第二条连接 */
  get off() { return this.direct || this.conn }
  /** 换回聊天隧道 */
  toTunnel() { this.direct = false; this.conn = false; this.streak = 0 }
  ok() { this.streak = 0 }
  /** 返回是否换了路（直连 / 第二条连接 → 聊天隧道）；hard = TLS 失败或超时，立刻换（同 Android / macOS） */
  failed(hard = false): boolean {
    if (!this.off) return false
    if (++this.streak < DIRECT_FAILS && !hard) return false
    this.toTunnel()
    return true
  }
}
