// 干什么：解析年报访客链接并构造 Noise WebSocket 地址。
// 怎么跑：web/test/run_all.sh annualReportViewerProtocol。
// 需要：标准 URL API；不连网、不访问浏览器状态。

import { b64u } from './noise'
import { sha256 } from '@noble/hashes/sha2.js'
import { base32, b64uEncode } from './bytes'

export type AnnualReportViewerLink = { relay: string; hostId: string; corePub: Uint8Array; token: string }

const KEYS = ['relay', 'host_id', 'core_pub', 'token']

/** 只接受四个键各一次。relay 只接受 HTTPS origin，Noise 路径由 host_id 唯一确定。 */
export function parseAnnualReportViewerFragment(fragment: string): AnnualReportViewerLink | null {
  const params = new URLSearchParams(String(fragment || '').replace(/^#/, ''))
  const hostId = params.get('host_id') ?? ''
  if ([...params.keys()].some((key) => !KEYS.includes(key))
      || KEYS.some((key) => params.getAll(key).length !== 1)
      || !/^[a-z2-7]{16}$/.test(hostId)) return null

  const relay = params.get('relay') ?? ''
  const corePubText = params.get('core_pub') ?? ''
  const token = params.get('token') ?? ''
  if (!/^[A-Za-z0-9_-]{43}$/.test(corePubText) || !/^[A-Za-z0-9_-]{24}$/.test(token)) return null

  let corePub: Uint8Array
  try { corePub = b64u(corePubText) } catch { return null }
  if (corePub.length !== 32 || b64uEncode(corePub) !== corePubText
      || base32(sha256(corePub).subarray(0, 10)) !== hostId) return null
  const origin = relayOrigin(relay)
  if (!origin) return null
  return { relay: origin, hostId, corePub, token }
}

/** 公开查看页只用现有中继 Noise 路径，HTTP 直连分享沿 Core 的 /v1/shared/<token> 独立页面处理。 */
export function annualReportNoiseUrl(relay: string, hostId: string): string | null {
  if (!/^[a-z2-7]{16}$/.test(hostId)) return null
  const origin = relayOrigin(relay)
  return origin ? `wss://${new URL(origin).host}/h/${hostId}/v1/noise` : null
}

function relayOrigin(relay: string): string | null {
  let url: URL
  try { url = new URL(relay) } catch { return null }
  if (url.protocol !== 'https:' || !url.hostname || url.username || url.password || url.search || url.hash
      || (url.pathname !== '' && url.pathname !== '/')) return null
  return url.origin
}
