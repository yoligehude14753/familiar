// 朋友口令的「一粘贴就先验」：壳在装本机服务之前，用分享通道的 /share/peek（只查这份分享：在不在、撤没撤、过没过期、人满没满，
// 不建成员、不发会话令牌、不占名额）问一次。以前要等本机服务装完（约 2 分钟）才在「接受分享」框里发现口令不对。
// 签名方式同 core/src/pam/model/share_receive.py Device.headers：Ed25519，设备密钥 <数据目录>/keys/share_ed25519.key（32 字节种子），
// 装好以后本机服务用的就是这把，所以验口令和以后兑换是同一个设备身份。不依赖 Electron（fetch 由调用方给），测试直接调。
import { createHash, createPrivateKey, createPublicKey, randomBytes, sign as edSign, type KeyObject } from 'node:crypto'
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import * as path from 'node:path'
import { shareCode } from './share-code'

/** 内置默认的官方分享通道：口令是在它上面建的，没写别的就用它（配置表 PAM_SHARE_RELAY_URL 的默认值，windows/test/share-check.test.mjs 核对和 core/src/pam/data/config_table.json 一致）。
 *  实际用哪个由 resolveShareRelay 定：数据目录 familiar.env 里写了就用写的，没写就是这个默认，见 docs/config-table.md */
export const OFFICIAL_SHARE_RELAY = 'https://share.yoliyoli.uk'

const okRelay = (v: string): string | null => {
  const s = v.trim().replace(/\/+$/, '')
  try {
    const u = new URL(s)
    return (u.protocol === 'https:' || u.protocol === 'http:') && u.hostname && !u.username && !u.password && !u.search && !u.hash ? s : null
  } catch { return null }
}
/** 壳在本机服务装好之前验朋友口令要问的分享通道：familiar.env 的 PAM_SHARE_RELAY_URL（空白或逗号分隔取第一个合格的）；没写 = 内置默认；
 *  写成空 = 这台电脑不用分享通道，返回 ''（调用方跳过预检）；写的值一个都不合格也用默认（Core 的配置检查会指出写错了）。 */
export function resolveShareRelay(vals: Record<string, string | undefined> = {}): string {
  const v = vals.PAM_SHARE_RELAY_URL
  if (v === undefined) return OFFICIAL_SHARE_RELAY
  if (!v.trim()) return ''
  for (const x of v.split(/[\s,]+/)) { const u = x && okRelay(x); if (u) return u }
  return OFFICIAL_SHARE_RELAY
}
const TIMEOUT_MS = 12_000
/** 本机时间和分享通道差多少秒才算「时间不准」：通道收签名允许差 300 秒（relay/share/worker.js SKEW），留一截给网络来回 */
export const CLOCK_SKEW_S = 240

/** 为什么不能用：format 口令格式不对（没认出）；invalid 没有这个口令（抄错了，或对方换了新口令）；revoked 对方停了；expired 过期；kicked 被移出；
 *  full 人数满了；used_up 额度用完；later 尝试太频繁 / 通道忙；clock 本机日期时间不准（签名被拒）；network 连不上分享通道 */
export type ShareFail = 'format' | 'invalid' | 'revoked' | 'expired' | 'kicked' | 'full' | 'used_up' | 'later' | 'clock' | 'network'
export type ShareCheck =
  | { ok: true; /** 对方的称呼（分享方设的标签） */ label: string; ownerOnline: boolean; /** 通道没有预检接口（旧版）：没验，照常往下走 */ skipped?: boolean; /** skipped 时：问的是哪个通道（只有来源地址，不含口令）和它回的状态码，排查「预检没生效」用 */ from?: string; status?: number }
  | { ok: false; kind: ShareFail }

/** 通道响应头 Date 减本机现在的秒数（正 = 本机慢）；没有 / 认不出返回 null（没法证明是时钟，就不说是时钟） */
export function clockSkewSeconds(date: string | null | undefined, now: number): number | null {
  const t = date ? Date.parse(date) : NaN
  return Number.isFinite(t) ? (t - now) / 1000 : null
}

/** 中继错误码 → 原因（bad_signature 在这里只是「候选」：通道对时间差过大、nonce 重复、签名不对都回它，checkShare 用响应头 Date 核实后才真的说 clock）；owner_offline 不算口令有问题（分享存在，只是对方现在没开 Familiar，装好后的确认框会说） */
export function failKind(code: string, status: number): ShareFail | null {
  switch (code) {
    case 'bad_code': return 'format'
    case 'wrong_code': return 'invalid'
    case 'revoked': return 'revoked'
    case 'expired': return 'expired'
    case 'kicked': return 'kicked'
    case 'redeemers_full': return 'full'
    case 'total_limit': case 'daily_limit': case 'device_daily_limit': return 'used_up'
    case 'rate_limited': case 'busy': return 'later'
    case 'bad_signature': return 'clock'
    case 'owner_offline': return null
    default: return status === 429 ? 'later' : 'network'
  }
}

const B32 = 'abcdefghijklmnopqrstuvwxyz234567'
function base32(bytes: Uint8Array): string {
  let bits = 0, v = 0, out = ''
  for (const x of bytes) { v = (v << 8) | x; bits += 8; while (bits >= 5) { out += B32[(v >>> (bits - 5)) & 31]; bits -= 5 } }
  if (bits) out += B32[(v << (5 - bits)) & 31]
  return out
}

const PKCS8_ED25519 = Buffer.from('302e020100300506032b657004220420', 'hex')

/** 读（没有就生成并存下）设备密钥种子；读写不了就用只在内存里的 */
export function loadSeed(keyFile: string | undefined): Buffer {
  try {
    if (keyFile && existsSync(keyFile)) {
      const b = readFileSync(keyFile)
      if (b.length === 32) return b
    }
  } catch { /* 读不了：换一把 */ }
  const seed = randomBytes(32)
  if (keyFile) {
    try {
      mkdirSync(path.dirname(keyFile), { recursive: true })
      writeFileSync(keyFile, seed, { mode: 0o600 })
    } catch { /* 存不了：这次用内存里的 */ }
  }
  return seed
}

export function signedHeaders(priv: KeyObject, method: string, signPath: string, body: Buffer, now = Date.now()): Record<string, string> {
  const pub = createPublicKey(priv).export({ format: 'der', type: 'spki' }).subarray(-32)
  const ts = String(Math.floor(now / 1000)), nonce = randomBytes(16).toString('hex')
  const msg = `familiar-share-v1\n${method.toUpperCase()}\n${signPath}\n${ts}\n${nonce}\n${createHash('sha256').update(body).digest('hex')}`
  return {
    'X-Familiar-Device': base32(createHash('sha256').update(pub).digest().subarray(0, 10)),
    'X-Familiar-Pub': pub.toString('base64url'),
    'X-Familiar-Ts': ts,
    'X-Familiar-Nonce': nonce,
    'X-Familiar-Sig': edSign(null, Buffer.from(msg), priv).toString('base64url'),
  }
}

export interface CheckOptions {
  fetch: (url: string, init: { method: string; headers: Record<string, string>; body: Buffer; signal: AbortSignal }) => Promise<{ status: number; text(): Promise<string>; headers?: { get(name: string): string | null } }>
  keyFile?: string
  relay?: string
  now?: () => number
  /** 预检被跳过时记一行（来源地址 + 状态码），不含口令 */
  log?: (line: string) => void
}

export async function checkShare(input: unknown, o: CheckOptions): Promise<ShareCheck> {
  const code = shareCode(input)
  if (!code) return { ok: false, kind: 'format' }
  const relay = (o.relay || OFFICIAL_SHARE_RELAY).replace(/\/+$/, '')
  const priv = createPrivateKey({ key: Buffer.concat([PKCS8_ED25519, loadSeed(o.keyFile)]), format: 'der', type: 'pkcs8' })
  const body = Buffer.from(JSON.stringify({ code }), 'utf8')
  const signPath = new URL(relay).pathname.replace(/\/+$/, '') + '/share/peek'
  for (let attempt = 0; attempt < 2; attempt++) {
    const ac = new AbortController()
    const timer = setTimeout(() => ac.abort(), TIMEOUT_MS)
    try {
      const r = await o.fetch(relay + '/share/peek', {
        method: 'POST', body, signal: ac.signal,
        headers: { 'Content-Type': 'application/json', ...signedHeaders(priv, 'POST', signPath, body, o.now?.()) },
      })
      let j: any = null
      try { j = JSON.parse(await r.text()) } catch { /* 不是 JSON：下面按状态码处理 */ }
      if (r.status < 400 && j?.share_id) {
        if (overLimit(j)) return { ok: false, kind: 'used_up' }
        return { ok: true, label: String(j.label || ''), ownerOnline: j.owner_online !== false }
      }
      if (r.status < 400) return { ok: false, kind: 'network' }
      const err = j?.error
      const c = typeof err?.code === 'string' ? err.code : ''
      // 旧分享通道没有预检接口（404 / 405）：没法验，照常往下走，装好后的确认框再验
      // 放行不变（不阻断），但把问的是哪个通道、它回了什么记下来：线上通道还没发带预检的版本、或配到了别的通道，都是这个现象
      if ((!c && (r.status === 404 || r.status === 405)) || c === 'not_found') {
        o.log?.(`share peek skipped: ${relay}/share/peek -> HTTP ${r.status}${c ? ' ' + c : ''} (通道没有预检接口，照常往下走)`)
        return { ok: true, label: '', ownerOnline: true, skipped: true, from: relay, status: r.status }
      }
      if (c === 'bad_signature') {
        // 11-15 sunny：电脑时间只差 2 秒也被说成「日期和时间不准」。通道的 Date 头和本机差得多才是时钟问题；否则当网络抖动，新 nonce 重签再试一次，还不行说连不上
        const skew = clockSkewSeconds(r.headers?.get('date'), o.now?.() ?? Date.now())
        if (skew !== null && Math.abs(skew) > CLOCK_SKEW_S) return { ok: false, kind: 'clock' }
        o.log?.(`share peek bad_signature: 本机与通道时间差 ${skew === null ? '未知' : Math.round(skew)} 秒，不当作时钟问题`)
        if (attempt === 0) continue
        return { ok: false, kind: 'network' }
      }
      const kind = failKind(c, r.status)
      if (kind === null) return { ok: true, label: '', ownerOnline: false }
      if (kind === 'network' && attempt === 0 && r.status >= 500) continue
      return { ok: false, kind }
    } catch {
      if (attempt === 0) continue
      return { ok: false, kind: 'network' }
    } finally {
      clearTimeout(timer)
    }
  }
  return { ok: false, kind: 'network' }
}

function overLimit(j: any): boolean {
  const total = Number(j?.limits?.total_tokens), used = Number(j?.usage?.total)
  return total > 0 && used >= total
}
