// 产物「转发」与「停止分享」（T-144，DEC-30 / DEC-111）：转发直接生成只读链接（artifacts.share link=true，不另外确认），
// 有系统分享就弹系统分享，没有就复制；已分享的菜单里显示「已分享 · 停止分享」（artifacts.unshare）。产物列表、预览页、设置 › 备份与重置共用。
// 「复制链接」仍是应用内地址，给自己别的设备用（artifacts.share 不带 link）。
import { copyNow } from './clipboard'
import { ANNUAL_REPORT_SHARE_NO_LINK, shareLinkErrorState, shareLinkState } from './annualReportShare'
import { t } from './i18n'

type Rpc = { request<T = unknown>(method: string, params?: Record<string, unknown>): Promise<T> }
export type ForwardResult = 'shared' | 'copied' | 'cancelled' | 'gone' | 'failed' | 'stale' | 'no_public_base'
type Version = { expectedSha256?: string; presentationId?: string }

export async function forwardLink(c: Rpc, id: string, opts?: Version): Promise<string> {
  const r = await c.request<{ error?: string }>('artifacts.share', {
    artifact_id: id, link: true,
    ...(opts?.presentationId ? { presentation_id: opts.presentationId } : {}),
    ...(opts?.expectedSha256 ? { expected_sha256: opts.expectedSha256 } : {}),
  })
  const st = shareLinkState(r)
  if (st.kind === 'ready') return st.url
  const code = st.kind === 'no-link' ? 'no_public_base' : st.kind === 'stale' ? 'stale' : r?.error
  throw Object.assign(new Error('no share_url'), { code })
}

function forwardFailure(e: unknown): ForwardResult {
  const st = shareLinkErrorState(e)
  if (st.kind === 'no-link') return 'no_public_base'
  if (st.kind === 'stale') return 'stale'
  return (e as { code?: string })?.code === 'not_found' ? 'gone' : 'failed'
}

/** 链接还没取到时：ClipboardItem 接受 Promise，点击当下就登记写入，Safari 允许之后再兑现 */
function copyPending(url: Promise<string>): Promise<void> | null {
  const CI = (globalThis as unknown as { ClipboardItem?: typeof ClipboardItem }).ClipboardItem
  if (!CI || typeof navigator === 'undefined' || !navigator.clipboard?.write) return null
  return navigator.clipboard.write([new CI({ 'text/plain': url.then((u) => new Blob([u], { type: 'text/plain' })) })])
}

/** 转发：带可见版本时先向 Core 重新核对，只使用当前版本签发的有效链接；旧版本返回 stale，绝不复制新内容地址。 */
export async function forward(c: Rpc, id: string, title: string, known?: string, opts?: Version): Promise<ForwardResult> {
  const nav = typeof navigator !== 'undefined' ? navigator : undefined
  if (opts?.expectedSha256 || opts?.presentationId) {
    let url: string
    try { url = await forwardLink(c, id, opts) } catch (e) { return forwardFailure(e) }
    if (nav?.share) {
      try { await nav.share({ title, url }); return 'shared' } catch (e) { if ((e as Error)?.name === 'AbortError') return 'cancelled' }
    }
    try {
      const navAny = typeof navigator !== 'undefined' ? navigator as unknown as { clipboard?: { write?: (items: unknown[]) => Promise<void> } } : undefined
      const CI = (globalThis as unknown as { ClipboardItem?: new (d: Record<string, Blob>) => unknown }).ClipboardItem
      if (CI && navAny?.clipboard?.write) await navAny.clipboard.write([new CI({ 'text/plain': new Blob([url], { type: 'text/plain' }) })])
      else await copyNow(url)
      return 'copied'
    } catch { return 'failed' }
  }
  if (known) {
    if (nav?.share) {
      try { await nav.share({ title, url: known }); return 'shared' } catch (e) { if ((e as Error)?.name === 'AbortError') return 'cancelled' }
    }
    return copyNow(known).then(() => 'copied' as const, () => 'failed' as const)
  }
  const p = forwardLink(c, id)
  const w = copyPending(p)
  try {
    const u = await p
    await (w ?? copyNow(u))
    return 'copied'
  } catch (e) {
    w?.catch((x) => console.warn('[pam] Could not open share sheet:', x))
    return forwardFailure(e)
  }
}

export const stopSharing = (c: Rpc, id: string) => c.request('artifacts.unshare', { artifact_id: id }).then(() => true, () => false)

/** 转发结果的提示：弹了系统分享、取消的不提示 */
export function forwardNote(r: ForwardResult): { text: string; tone: 'ok' | 'bad' } | null {
  return r === 'copied' ? { text: t('已复制只读链接，拿到的人不用登录就能看'), tone: 'ok' }
    : r === 'gone' ? { text: t('这个产物已删除'), tone: 'bad' }
    : r === 'no_public_base' ? { text: ANNUAL_REPORT_SHARE_NO_LINK, tone: 'bad' }
    : r === 'stale' ? { text: t('这份年报已经更新，请刷新或打开最新报告后再分享'), tone: 'bad' }
    : r === 'failed' ? { text: t('没能生成链接，稍后再试'), tone: 'bad' }
    : null
}

export const stopNote = (ok: boolean) => ok ? { text: t('已停止分享，之前发出去的链接打不开了'), tone: 'ok' as const } : { text: t('没能停止分享，稍后再试'), tone: 'bad' as const }
