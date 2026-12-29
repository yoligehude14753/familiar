// 朋友算力链接不能用时，对用户说的话和下一步（纯函数，测试：web/test/shareFail.test.ts）。
// 两处用同一套：① Windows 壳在装本机服务之前先问分享通道（bridge share.check，windows/src/share-check.ts），算力链接一粘贴就知道；
// ② 装好之后「接受分享」确认框里 Core 回的错误码（core share_receive.py refine 后的 code）。
// 用户可见的话不出现 token、中继、Core 这类内部词；每种原因给一句不同的话和一个下一步。
import { t } from './i18n'

export type ShareFailKind = 'format' | 'invalid' | 'revoked' | 'expired' | 'kicked' | 'full' | 'used_up' | 'later' | 'clock' | 'network'

/** Core / 壳给的错误码 → 原因；认不出的（对方没开 Familiar、对方那边出错等有各自的话）返回 null */
export function shareFailKind(code: string | null | undefined): ShareFailKind | null {
  switch (code) {
    case 'bad_code': case 'format': return 'format'
    case 'wrong_code': case 'invalid': return 'invalid'
    case 'revoked': return 'revoked'
    case 'expired': return 'expired'
    case 'kicked': return 'kicked'
    case 'redeemers_full': case 'full': return 'full'
    case 'total_limit': case 'daily_limit': case 'device_daily_limit': case 'used_up': return 'used_up'
    case 'rate_limited': case 'busy': case 'later': return 'later'
    case 'bad_signature': case 'clock': return 'clock'
    case 'unreachable': case 'timeout': case 'relay_down': case 'network': return 'network'
    default: return null
  }
}

/** 这一类失败重试有没有用：网络 / 太频繁 / 时间不准，改好或等一会儿再试能成；其余算力链接本身不能用，要换一个 */
export const retryable = (k: ShareFailKind): boolean => k === 'network' || k === 'later' || k === 'clock'

export function shareFailText(k: ShareFailKind): { title: string; next: string } {
  switch (k) {
    case 'format': return { title: t('没认出这个算力链接'), next: t('请核对有没有复制完整，也可以请朋友再发一次。') }
    case 'invalid': return { title: t('这个算力链接用不了'), next: t('可能抄错了，也可能朋友已经换了新算力链接。请核对一遍，或请朋友重新发一个。') }
    case 'revoked': return { title: t('朋友已经停止分享这个算力链接'), next: t('请向朋友重新要一个算力链接。') }
    case 'expired': return { title: t('这个算力链接已经过期'), next: t('请向朋友重新要一个算力链接。') }
    case 'kicked': return { title: t('朋友已经把你移出了这次分享'), next: t('想继续用的话，请联系朋友重新分享给你。') }
    case 'full': return { title: t('这次分享的名额已经满了'), next: t('请联系朋友增加名额，或请他重新发一个算力链接。') }
    case 'used_up': return { title: t('这次分享的额度已经用完'), next: t('请联系朋友增加额度，或请他重新发一个算力链接。') }
    case 'later': return { title: t('试得太频繁了'), next: t('请过几分钟再试。') }
    case 'clock': return { title: t('Agent Computer 的日期和时间不准'), next: t('请在 Agent Computer 上开启自动设置日期和时间，然后重试。') }
    case 'network': return { title: t('连不上通道，请检查网络后重试'), next: '' }
  }
}

/** 「加入使用顺序」点了以后最长等多久（毫秒）：比 Core 兑换的 24 秒窗口（share_receive.py INTERACTIVE_S）长一点，让 Core 的话先到，不是端上先超时 */
export const ADD_TIMEOUT_MS = 40_000

/** 点「加入使用顺序」（models.share_add）没成：Core 带上来分享通道的原因码（model_sources.ShareAddError → RpcError.code：timeout / unreachable / clock / revoked …）。
 *  kind 认得出的按原因说话（shareFailText）；认不出的（对方没开 Familiar 等）用 raw（Core 的原话）。
 *  retry：这份预览还留着、再点一次就行（网络 / 通道忙 / 时间不准 / 等了太久没回，和认不出的原因）；算力链接本身不能用（撤销、满员…）不重试。
 *  preview_expired：预览放太久过期了，调用方重新预览，不让用户重新粘贴 */
export function addFailure(e: unknown): { code: string; kind: ShareFailKind | null; raw: string; retry: boolean } {
  const code = (e as { code?: string })?.code || 'internal'
  const kind = shareFailKind(code === 'internal' ? 'timeout' : code)
  const raw = String((e as { raw?: unknown })?.raw ?? '')
  return { code, kind, raw, retry: kind ? retryable(kind) : code !== 'pending' && code !== 'preview_expired' }
}
