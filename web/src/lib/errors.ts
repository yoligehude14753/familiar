// 错误码 → 用户文案（onboarding-empty §7）：界面不显示 Core 原文、方法名、异常类名；原文只进 console.warn
// 用法：userError(e) 取一句给用户看的话；CoreError 构造时已用它生成 message，页面直接用 e.message 也安全
// 依赖：./i18n 的 t（构建期替换成目标语言）
import { t as tr } from './i18n'
import { shareFailKind, shareFailText } from './shareFail'

/** 传输层断开 / 流空闲超时的原始错误特征：Core 有时只能拿到 httpx / 系统异常文本，
 *  界面不能把这类栈噪声直接丢给用户，统一换成「连接中断了」+ 重试指引。 */
const TRANSPORT_NOISE = /stream idle timeout|EPIPE|Connection error|RemoteProtocolError|ReadError|WriteError|ConnectError|ConnectTimeout|ReadTimeout|WriteTimeout|broken pipe|connection reset|connection aborted|socket hang up|ECONNRESET|ECONNREFUSED|ETIMEDOUT|peer closed connection|httpx\.|Traceback \(most recent call last\)|asyncio\.|UnexpectedDisconnect/i

export function isTransportNoise(raw: unknown): boolean {
  if (typeof raw === 'string') return TRANSPORT_NOISE.test(raw)
  const e = raw as { name?: unknown; message?: unknown; raw?: unknown } | null
  if (!e || typeof e !== 'object') return false
  return (typeof e.message === 'string' && TRANSPORT_NOISE.test(e.message))
    || (typeof e.raw === 'string' && TRANSPORT_NOISE.test(e.raw))
    || (typeof e.name === 'string' && TRANSPORT_NOISE.test(e.name))
}

export const transportDisconnectText = (kind: 'send' | 'turn' = 'turn') =>
  kind === 'send' ? tr('连接中断了，没发出去。请点「重发」再试一次。') : tr('连接中断了，这条没有回复完。请点「重试」再试一次。')

/** 回合失败说明的唯一清洗入口：raw transport noise 换成可操作的连接中断说明，原文只保留在详情里。 */
export function cleanTurnFailure(reason?: unknown, detail?: unknown): { reason?: string; detail?: string } {
  const r = typeof reason === 'string' ? reason.trim() : ''
  const d = typeof detail === 'string' ? detail.trim() : ''
  if (isTransportNoise(r) || (!r && isTransportNoise(d))) {
    return { reason: transportDisconnectText('turn'), ...(d || r ? { detail: d || r } : {}) }
  }
  return { ...(r ? { reason: r } : {}), ...(d ? { detail: d } : {}) }
}

/** 共享算力 / 通道的码里，shareFail.ts 明说「不归它管」的那几个（shareFail.test.ts 断言 shareFailKind 回 null）：
 *  它们没有「算力链接本身不能用」这种归类的说法，只在通道 / 对方电脑这一侧，自己一句话放这里。
 *  能归类的（wrong_code / revoked / kicked / redeemers_full / rate_limited / clock / unreachable / relay_down）
 *  一律走 shareFailText，不在这里抄第二份文案。 */
const SHARE_CODE_ONELINE: Readonly<Record<string, string>> = {
  no_relay: tr('还没设置通道，先填一个通道地址再试。'),
  bad_response: tr('通道回的答复看不懂，过一会儿再试。'),
  no_peek: tr('这个通道的版本对不上，换一个通道地址再试。'),
  owner_offline: tr('对方的电脑现在没开 Familiar，等对方打开后再试。'),
  owner_timeout: tr('对方的电脑这次没有及时回应，过一会儿再试。'),
  // 审查 12-15：这三个码以前全落进「出了点问题，再试一次。」。shareFail.ts 明说不管它们（不在那条归类的语义里），
  // 但这三种情况都得说清是谁的事、下一步做什么：invalid_token 要重新输链接，owner_* 是对方那边的事，等一会儿就行。
  invalid_token: tr('共享已失效，需要重新输入算力链接'),
  owner_error: tr('分享方那边出错了，过一会儿再试'),
  owner_limit: tr('分享方那边现在接不了这次请求'),
}

export function userErrorByCode(code: string | undefined): string {
  switch (code) {
    case 'offline': return tr('现在连不上 Familiar，连上后会自动刷新。')
    case 'disconnected': return tr('连接断了，正在重新连接。')
    case 'timeout': case 'too_large': case 'overloaded': return tr('等了太久没有回应，再试一次。') // Core 回的三个「稍后重试」码（M58）：同一个现有的通用状态，不新写文案
    case 'busy': return tr('还在回复上一条，稍等一下。')
    case 'not_found': return tr('找不到这项内容，可能已经删掉了。')
    case 'disk_full': return tr('Agent Computer 空间不足，请到设置 › 备份与重置 › 自动备份查看占用。')
    case 'forbidden': case 'denied': case 'refused': return tr('这件事现在不允许做。')
    case 'module_disabled': case 'module_off': return tr('这个功能现在是关着的，打开后再试。')
    case 'unavailable': case 'not_available': case 'not_configured': case 'not_supported': return tr('这个功能现在用不了。')
    case 'verify_failed': case 'verify_required': return tr('验证没通过，再试一次。')
    case 'too_many': case 'quota_exceeded': return tr('次数或额度到上限了，稍后再试。')
    case 'conflict': case 'changed': case 'owner_changed': case 'in_progress': return tr('刚才内容有变化，刷新后再试。')
    case 'unsupported_archive': return tr('这个压缩包不是 Familiar 导出的数据。')
    case 'backup_failed': case 'store_failed': case 'no_space': return tr('没能保存，检查一下 Familiar 那台机器的空间后再试。')
    case 'name_taken': return tr('这个名字已经有了，换一个。')
    case 'secret_rejected': return tr('里面像是有密码或密钥，没有发送。')
    case 'text_too_long': return tr('内容太长了，缩短一些再试。')
    case 'gone': case 'expired': return tr('这项内容已经过期或不在了。')
    // P16：read_only 挡位下的 file.write / file.edit / 写命令被拦（W02 的码）。这不是临时故障，重试一百次也一样，
    // 所以不能落进「出了点问题，再试一次」——直接告诉用户去切挡位。
    case 'read_only_mode': return tr('当前为仅可查看模式，请切到工作区内修改或完全权限')
    default: {
      // 共享算力 / 通道的码：按原因说（shareFail.ts 是唯一文案真源），别掉进「出了点问题」
      const k = shareFailKind(code)
      if (k) return shareFailText(k).title
      return SHARE_CODE_ONELINE[code ?? ''] ?? tr('出了点问题，再试一次。')
    }
  }
}

/** 契约（proto/CONTRACT.md 通用错误码）写明「message 是给用户看的话、客户端直接显示」的码；用例 proto/vectors/error_text_raw_shown.json，Android ErrorText 同一份 */
export const RAW_SHOWN: ReadonlySet<string> = new Set(['backup_failed', 'rolled_back', 'text_too_long', 'disk_full', 'internal'])

/** 页面上一个操作失败时给用户的那一句（唯一入口）：
 *  1. 契约说直接显示原话的码、且 Core 给了原话 → 原话；
 *  2. 这个页面语境下有专门说法的码（page，如删除时的 streaming / not_deletable）→ 那一句；
 *  3. 其余 → 调用方给的 fallback（页面语境，如「没能删除，稍后再试」）。原文不上屏。 */
export function errorText(e: unknown, fallback: string, page: Record<string, string> = {}): string {
  const x = e as { code?: string; raw?: string } | null
  const code = x?.code ?? ''
  if (RAW_SHOWN.has(code) && x?.raw) return x.raw
  return page[code] ?? fallback
}

export function userError(e: unknown): string {
  const code = (e as { code?: string })?.code
  return userErrorByCode(code)
}

/** 「可能已经做成了，只是没拿到确定答复」的码：带这些码的写动作（iterations.fork、发任务）**不能顺手给「重试」**——
 *  重试就是再来一次写。fork 第二次会把原线的 forked_to 指到新的那条线上，第一次建的那条就成了孤儿（P1-2）。
 *
 *  **没有 code 也算 unknown**：这一条是 P1-2 的正题。回来的是 `new Error('bad_shape')`（形状不符）、原生
 *  TypeError、或被包装丢掉了 code 的异常时，前端从前一律当「失败 → 让用户再点一次」，而那次点击很可能是重复创建。
 *  所以判定只看「有没有一个明确的失败码」，没有就按未知处理（去查一次真实状态，而不是再写一次）。 */
const UNKNOWN_OUTCOME_CODES: ReadonlySet<string> = new Set(['timeout', 'disconnected', 'bad_shape', 'in_progress'])

export function unknownOutcome(code: string | null | undefined): boolean {
  return !code || UNKNOWN_OUTCOME_CODES.has(code)
}

/** toast / 行内提示统一用这个：CoreError（带 raw）的 message 已是用户文案；其他异常（TypeError 'Failed to fetch'、
 *  new Error('copy')、HTTP 码等）一律换成通用文案，原文只进 console.warn（§7） */
export function userMessage(e: unknown, fallback?: string): string {
  const m = e instanceof Error && 'raw' in e && 'code' in e ? e.message : ''
  if (m) return isTransportNoise(m) ? tr('连接中断了，请检查网络后再重试。') : m
  if (isTransportNoise(e)) return tr('连接中断了，请检查网络后再重试。')
  console.warn('[pam]', e)
  const out = fallback ?? userError(e)
  return isTransportNoise(out) ? tr('连接中断了，请检查网络后再重试。') : out
}
