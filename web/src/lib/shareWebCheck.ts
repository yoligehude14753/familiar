// 网页里的朋友口令预检：用户在浏览器里打开朋友发的口令链接，装 Familiar 之前先问分享通道的 /share/peek
// （只查这份分享：在不在、撤没撤、过没过期、人满没满；不建成员、不发令牌、不占名额，也不算一次口令尝试），错口令直接在页面给原因，不再把人带去下载页。
// 做法和 Windows 壳同一套（windows/src/share-check.ts）：Ed25519 设备签名，签名串 familiar-share-v1\n{METHOD}\n{path}\n{ts}\n{nonce}\n{sha256hex(body)}；
// 浏览器跨域调通道靠通道只对 /share/peek 开的 CORS（relay/share/worker.js，来源看 PEEK_ORIGINS）。
// 设备密钥：浏览器里现生成、只放在这一页的内存里（不可导出，不写 localStorage / IndexedDB，关页面就没了），所以没有什么要告诉用户、也没有什么要用户管的东西；
//   这把密钥只是「这一页」的临时身份，和以后装好的 Familiar 的设备身份无关。
// 不确定就不拦：浏览器不支持 WebCrypto 的 Ed25519（Chrome / Edge 137+、Firefox 129+、Safari 17+ 才有；非 https 页面没有 crypto.subtle）、连不上通道、
//   通道还没发带 CORS 的版本、超时、通道回了认不出的错误 → 返回 null，页面照旧「直接走下载页」，不报错。只有通道明确说了这个口令的原因才返回 { ok: false }。
// 用法：const r = await webShareCheck(code)；r === null 不知道；r.ok 可以用；!r.ok 看 r.kind（lib/shareFail.ts 说话）。测试：web/test/shareWebCheck.test.ts
import { shareRelayUrl } from './endpoints'
import { shareFailKind, type ShareFailKind } from './shareFail'
import { b64uEncode, base32 } from './bytes'

export type WebShareCheck = { ok: true } | { ok: false; kind: ShareFailKind } | null

const TIMEOUT_MS = 12_000
/** 本机时间和通道差多少秒才算「时间不准」：通道收签名允许差 300 秒（relay/share/worker.js SKEW），留一截给网络来回 */
export const CLOCK_SKEW_S = 240

export interface WebCheckDeps {
  fetch?: typeof fetch
  subtle?: SubtleCrypto | null
  relay?: string
  now?: () => number
  timeoutMs?: number
  random?: (n: number) => Uint8Array
}

const hex = (b: Uint8Array) => Array.from(b, (x) => x.toString(16).padStart(2, '0')).join('')

/** 通道响应头 Date 减本机现在的秒数（正 = 本机慢）；没有 / 认不出返回 null（没法证明是时钟，就不说是时钟） */
export function clockSkewSeconds(date: string | null | undefined, now: number): number | null {
  const t = date ? Date.parse(date) : NaN
  return Number.isFinite(t) ? (t - now) / 1000 : null
}

// 这一页的临时设备密钥（按 subtle 实例记，测试里换实例就换密钥）：生成失败 = 浏览器不支持，记成 null，不再试
const keys = new WeakMap<object, Promise<CryptoKeyPair | null>>()
async function pageKey(subtle: SubtleCrypto): Promise<CryptoKeyPair | null> {
  let p = keys.get(subtle)
  if (!p) {
    p = (async () => {
      try { return (await subtle.generateKey({ name: 'Ed25519' }, false, ['sign', 'verify'])) as CryptoKeyPair } catch { return null }
    })()
    keys.set(subtle, p)
  }
  return p
}

export function webCryptoSubtle(): SubtleCrypto | null {
  try { return typeof crypto !== 'undefined' && crypto.subtle && typeof crypto.subtle.generateKey === 'function' ? crypto.subtle : null } catch { return null }
}

/** 这个浏览器能不能做预检（有 WebCrypto 且认 Ed25519）；不能就是 false，调用方照旧走下载页 */
export async function canWebCheck(subtle: SubtleCrypto | null = webCryptoSubtle()): Promise<boolean> {
  return !!subtle && !!(await pageKey(subtle))
}

async function signedHeaders(subtle: SubtleCrypto, pair: CryptoKeyPair, path: string, body: BufferSource, now: number, rnd: (n: number) => Uint8Array): Promise<Record<string, string>> {
  const pub = new Uint8Array(await subtle.exportKey('raw', pair.publicKey))
  const ts = String(Math.floor(now / 1000)), nonce = hex(rnd(16))
  const digest = new Uint8Array(await subtle.digest('SHA-256', body))
  const msg = new TextEncoder().encode(`familiar-share-v1\nPOST\n${path}\n${ts}\n${nonce}\n${hex(digest)}`)
  const sig = new Uint8Array(await subtle.sign({ name: 'Ed25519' }, pair.privateKey, msg))
  return {
    'X-Familiar-Device': base32(new Uint8Array(await subtle.digest('SHA-256', pub)).subarray(0, 10)),
    'X-Familiar-Pub': b64uEncode(pub), 'X-Familiar-Ts': ts, 'X-Familiar-Nonce': nonce, 'X-Familiar-Sig': b64uEncode(sig),
  }
}

const overLimit = (j: any): boolean => {
  const total = Number(j?.limits?.total_tokens), used = Number(j?.usage?.total)
  return total > 0 && used >= total
}

export async function webShareCheck(code: string, d: WebCheckDeps = {}): Promise<WebShareCheck> {
  try {
    const relay = (d.relay ?? shareRelayUrl()).replace(/\/+$/, '')
    const subtle = d.subtle === undefined ? webCryptoSubtle() : d.subtle
    if (!relay || !subtle || !code) return null
    const pair = await pageKey(subtle)
    if (!pair) return null
    const doFetch = d.fetch ?? (typeof fetch === 'function' ? fetch.bind(globalThis) : null)
    if (!doFetch) return null
    const now = d.now ?? Date.now
    const rnd = d.random ?? ((n: number) => crypto.getRandomValues(new Uint8Array(n)))
    const body = new TextEncoder().encode(JSON.stringify({ code }))
    const signPath = new URL(relay).pathname.replace(/\/+$/, '') + '/share/peek'
    for (let attempt = 0; attempt < 2; attempt++) {
      const ac = new AbortController()
      const timer = setTimeout(() => ac.abort(), d.timeoutMs ?? TIMEOUT_MS)
      try {
        const r = await doFetch(relay + '/share/peek', {
          method: 'POST', body, signal: ac.signal, credentials: 'omit', cache: 'no-store',
          headers: { 'Content-Type': 'application/json', ...(await signedHeaders(subtle, pair, signPath, body, now(), rnd)) },
        })
        let j: any = null
        try { j = JSON.parse(await r.text()) } catch { /* 不是 JSON：下面按状态码处理 */ }
        if (r.status < 400) return j?.share_id ? (overLimit(j) ? { ok: false, kind: 'used_up' } : { ok: true }) : null
        const c = typeof j?.error?.code === 'string' ? j.error.code : ''
        if (c === 'bad_signature') {
          // 本机时间和通道差得多才是时钟问题；否则当抖动，新 nonce 重签一次，还不行就当不知道（不拦）
          const skew = clockSkewSeconds(r.headers?.get('date'), now())
          if (skew !== null && Math.abs(skew) > CLOCK_SKEW_S) return { ok: false, kind: 'clock' }
          if (attempt === 0) continue
          return null
        }
        if (c === 'owner_offline') return { ok: true }  // 分享在，只是对方现在没开 Familiar：口令本身没问题
        if (!c && r.status === 429) return { ok: false, kind: 'later' }
        const kind = shareFailKind(c)
        // 认不出的错误（通道 5xx、旧通道没有预检接口、被别的东西拦了）：不知道，不拦
        if (!kind || kind === 'network' || kind === 'clock') {
          if (r.status >= 500 && attempt === 0) continue
          return null
        }
        return { ok: false, kind }
      } catch {
        // 连不上 / 被浏览器的跨域规则拦下（通道还没发带 CORS 的版本、来源不在允许名单）/ 超时：不拦
        if (attempt === 0 && !ac.signal.aborted) continue
        return null
      } finally {
        clearTimeout(timer)
      }
    }
  } catch { /* 任何意外都当不知道 */ }
  return null
}
