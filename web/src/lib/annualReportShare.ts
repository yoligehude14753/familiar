// 干什么：年报分享这一块的全部纯逻辑：固定文案、整段内容拼接、平台入口，以及三个判断——
//         「这张卡要不要画分享区」、「Core 的回包算不算真有链接」、「这个浏览器能不能调起系统分享」。
// 怎么用：WidgetCards.tsx 的 HtmlWidgetCard 用 annualReportShareVisible(data) 决定画不画分享按钮；
//         点开时调 artifacts.share，回包交给 shareLinkState()；
//         界面按 sharePanelView() 给出的开关渲染，不在组件里散落条件。
// 需要：无（不碰 DOM、不连 Core、不发网络请求）。
import { urlKind } from './client'
import { lang, t as tr } from './i18n'

/** 固定分享文案：用户没让改就不许改，端上不许自己加「已发布」「分享成功」这类话。 */
export const ANNUAL_REPORT_SHARE_TEXT = tr('这是我和 AI 一起度过的一年。用 Familiar 也给自己做一份年报吧。')

/** 分享区必须露出来的那句：发不发、发到哪是用户的事，Familiar 只递内容。 */
export const ANNUAL_REPORT_SHARE_OWNER_LINE = tr('发不发、发到哪由你决定')

/** Core 说这台没有对外地址时用这一句：明确告诉用户没有链接，不拼假地址、不置「已分享」。 */
export const ANNUAL_REPORT_SHARE_NO_LINK = tr('这台设备还没有可分享的链接')

/** 有链接时的说明：这是只读地址，谁拿到谁能看。 */
export const ANNUAL_REPORT_SHARE_READY_HINT =
  tr('这是只读链接，拿到的人不用登录就能看这条年报。复制链接或整段内容，再去要发的平台粘贴。')

/** 系统分享按钮的说明：按钮只会打开系统面板。 */
export const ANNUAL_REPORT_SHARE_SYSTEM_HINT =
  tr('系统分享只把文案和链接递给系统面板，发不发、发到哪由你决定。')

/** 平台按钮的说明：按钮只负责打开那个 App。 */
export const ANNUAL_REPORT_SHARE_PLATFORM_HINT =
  tr('平台按钮只把文案和链接放进剪贴板，再试着打开那个 App；发不发、发到哪由你决定。')

/** navigator.share 不可用时的降级说明：只复制，手动粘贴。 */
export const ANNUAL_REPORT_SHARE_MANUAL_HINT =
  tr('这个浏览器不能调起系统分享：点「复制分享文案」，自己打开要发的 App 粘贴。')

/** 没有链接时的降级说明：文案还能抄，链接要等 Core 有对外地址。 */
export const ANNUAL_REPORT_SHARE_NO_LINK_HINT =
  tr('链接要等这台设备有对外地址（或远程通道）之后才会出现；现在只能先复制文案。')

export type ShareLocale = 'zh' | 'en'

/** 新增/W29 第二轮文案不依赖尚未同步的 en.ts：按构建语言在纯逻辑里成对提供，中英文都可直接单测。 */
export function annualReportShareCopy(forLang: ShareLocale) {
  const zh = forLang === 'zh'
  return {
    staleTitle: zh ? '这份年报已经更新' : 'This report has been updated',
    staleHint: zh
      ? '请打开最新报告后再分享，旧报告的内容不能当作当前版本发出。'
      : 'Open the latest report before sharing. The previous version cannot be shared as the current report.',
    openLatest: zh ? '打开最新报告' : 'Open latest report',
    platformUnavailableHint: zh
      ? '当前桌面版本不能直接打开目标 App：点「复制分享文案」，自己打开要发的 App 粘贴。'
      : 'This desktop version cannot open those apps directly: choose Copy share message, then open the app and paste it.',
    noPublicBase: zh ? '暂时无法复制链接' : 'Link unavailable for copying',
    staleLink: zh ? '内容已更新，请重新分享' : 'Content updated. Please share it again.',
    sharedLinkUnavailable: zh ? '分享链接暂不可用' : 'Share link temporarily unavailable',
    appLinkRetry: zh ? '没能取得应用内链接，请稍后重试。' : 'Could not get the in-app link. Try again later.',
  }
}

const shareCopy = annualReportShareCopy(lang)
export const ANNUAL_REPORT_SHARE_STALE = shareCopy.staleTitle
export const ANNUAL_REPORT_SHARE_STALE_HINT = shareCopy.staleHint
export const ANNUAL_REPORT_SHARE_OPEN_LATEST = shareCopy.openLatest
export const ANNUAL_REPORT_SHARE_PLATFORM_UNAVAILABLE_HINT = shareCopy.platformUnavailableHint
export function sharedLinkUnavailableNote(reason?: string): string {
  if (reason === 'no_public_base') return shareCopy.noPublicBase
  if (reason === 'stale') return shareCopy.staleLink
  return shareCopy.sharedLinkUnavailable
}
export const APP_LINK_RETRY_NOTE = shareCopy.appLinkRetry

/** 文案 + 完整链接：复制全文就是这一段，链接必须是完整 URL，不截断、不加短链。 */
export const annualReportShareContent = (url: string): string => `${ANNUAL_REPORT_SHARE_TEXT}\n${url}`

/** 平台入口：只用于调起系统分享面板或打开目标 App，发布动作永远在目标 App 里由用户完成。 */
export const ANNUAL_REPORT_SHARE_TARGETS = [
  { label: tr('微信'), url: 'weixin://' },
  { label: tr('朋友圈'), url: 'weixin://' },
  { label: tr('小红书'), url: 'xhsdiscover://' },
  { label: tr('QQ'), url: 'mqq://' },
  { label: tr('飞书'), url: 'feishu://' },
] as const

const asObject = (v: unknown): Record<string, unknown> =>
  v && typeof v === 'object' ? (v as Record<string, unknown>) : {}

/** 只认绝对 http(s) 地址：相对路径、裸 /v1/shared/<tok>、空串都当没有，绝不自己拼。 */
const isShareUrl = (v: unknown): v is string =>
  typeof v === 'string' && /^https?:\/\/[^\s]+$/i.test(v.trim())

const trimmedUrl = (v: unknown): string => (isShareUrl(v) ? v.trim() : '')

/** 卡上自带的地址（Core 若已在卡里给 share_url 就省一次 artifacts.share）；形状不对就当没有。 */
export function shareUrlOf(data: unknown): string {
  const o = asObject(data)
  return trimmedUrl(o.share_url) || trimmedUrl(o.visitor_url)
}

/** 应用内地址（artifacts.share 不带 link 时的 url）：只认绝对 http(s)，不拿 share_url/path 顶替。 */
export function appUrlOf(data: unknown): string {
  return trimmedUrl(asObject(data).url)
}

/** 分享列表行（artifacts.shares）→ 可复制的访客链接；unavailable / copyable=false / 无有效地址都返回空串。 */
export function sharedLinkUrlOf(row: unknown): string {
  const state = shareLinkState(row)
  return state.kind === 'ready' ? state.url : ''
}

/** 只有 annual_report === true 的卡才画分享区：'true'、1、缺字段都不算，普通网页卡一个字都不多。 */
export function annualReportShareVisible(data: unknown): boolean {
  return asObject(data).annual_report === true
}

export type ShareLinkState =
  | { kind: 'ready'; url: string } // Core 给了真地址
  | { kind: 'no-link'; note: string } // Core 明确说这台没有对外地址：不是失败，不给重试
  | { kind: 'stale'; note: string } // 旧聊天卡指向的已不是当前版本：不展示链接，提示打开最新报告
  | { kind: 'expired'; note: string } // 面板打开期间被撤销 / 重做 / 网络模式变化：复制前必须重新向 Core 复核
  | { kind: 'retry'; note: string } // 网络 / 其它错误：可以重试

const STALE_SHARE_CODES = new Set([
  'stale', 'conflict', 'stale_artifact', 'stale_report', 'stale_version', 'version_conflict',
  'artifact_conflict', 'outdated', 'outdated_version',
])

/** Core / RPC 明确的版本冲突码：调用方和响应体共用，不得被带 share_url 的响应绕成成功。 */
export function isStaleShareCode(code: unknown): boolean {
  return typeof code === 'string' && STALE_SHARE_CODES.has(code.toLowerCase())
}

const staleFlag = (o: Record<string, unknown>): boolean => o.stale === true || o.conflict === true

/**
 * artifacts.share 的回包 → 三态。字段名按 core/src/pam/works/artifacts.py 的实际返回：
 * 成功带 share_url / share_path / shared=true；没对外地址时在 works/artifacts.py 的 shares() 里带 unavailable='no_public_base'，
 * share() 里回 {ok: False, error: 'no_public_base', message}。没有 share_url 就一律不算有链接。
 */
export function shareLinkState(r: unknown): ShareLinkState {
  const o = asObject(r)
  const error = typeof o.error === 'string' ? o.error : ''
  const note = typeof o.message === 'string' ? o.message : ''
  if (staleFlag(o) || isStaleShareCode(error) || o.unavailable === 'stale') return { kind: 'stale', note: '' }
  if (o.ok === false) {
    if (error === 'no_public_base' || o.no_public_base === true) return { kind: 'no-link', note: '' }
    return { kind: 'retry', note }
  }
  const url = shareUrlOf(o)
  const disabled = o.available === false || o.copyable === false
  if (error === 'no_public_base' || o.no_public_base === true || o.unavailable === 'no_public_base') {
    // 缺少公网入口不影响已签发的本机或局域网访客链接。失效、撤销和禁止复制仍优先。
    const kind = url && urlKind(url)
    if (!disabled && (kind === 'local' || kind === 'lan')) return { kind: 'ready', url }
    return { kind: 'no-link', note: '' }
  }
  if (disabled) return { kind: 'retry', note }
  if (url) return { kind: 'ready', url }
  return { kind: 'retry', note }
}

/** RPC 抛错（CoreError.code / message）→ 与回包一致的分享状态。 */
export function shareLinkErrorState(e: unknown, fallbackNote = ''): ShareLinkState {
  const o = asObject(e)
  const code = o.code ?? o.error
  if (o.stale === true || o.conflict === true || isStaleShareCode(code)) return { kind: 'stale', note: '' }
  if (code === 'no_public_base') return { kind: 'no-link', note: '' }
  const note = typeof o.code === 'string' && typeof o.message === 'string' && o.message ? o.message : fallbackNote
  return { kind: 'retry', note }
}

export type AppLinkState =
  | { kind: 'ready'; url: string }
  | { kind: 'unavailable'; note: string }
  | { kind: 'stale'; note: string }
  | { kind: 'retry'; note: string }

/** artifacts.share（不带 link）只供产物菜单复制应用内地址：只有明确有效的 url 才可用。 */
export function appLinkState(r: unknown): AppLinkState {
  const o = asObject(r)
  const error = typeof o.error === 'string' ? o.error : ''
  const note = typeof o.message === 'string' ? o.message : ''
  if (staleFlag(o) || isStaleShareCode(error) || o.unavailable === 'stale') return { kind: 'stale', note: '' }
  if (o.ok === false) {
    if (error === 'no_public_base' || o.no_public_base === true) return { kind: 'unavailable', note: '' }
    return { kind: 'retry', note }
  }
  if (o.app_url_available === false || o.copyable === false || o.available === false) return { kind: 'unavailable', note: '' }
  const url = appUrlOf(o)
  if (url) return { kind: 'ready', url }
  if (error === 'no_public_base' || o.no_public_base === true || o.unavailable === 'no_public_base') {
    return { kind: 'unavailable', note: '' }
  }
  // 仅中继的年报有 share_url / annual_view_url 但合法地没有应用内 url：同样标记不可用，不拿其它字段冒充。
  return { kind: 'unavailable', note: '' }
}

export function appLinkErrorState(e: unknown): AppLinkState {
  const o = asObject(e)
  const code = o.code ?? o.error
  if (o.stale === true || o.conflict === true || isStaleShareCode(code)) return { kind: 'stale', note: '' }
  if (code === 'no_public_base') return { kind: 'unavailable', note: '' }
  return { kind: 'retry', note: typeof o.message === 'string' ? o.message : '' }
}

type CopySink = {
  write(text: string): Promise<void>
  onCopied(): void
  onFailed(): void
}

/** 所有分享复制动作唯一的出口：值不是明确可用的绝对 URL 时，不调用 write、不报成功。 */
export async function copyValidatedUrl(value: unknown, kind: 'app' | 'share', sink: CopySink): Promise<boolean> {
  const url = kind === 'app' ? appUrlOf({ url: value }) : shareUrlOf({ share_url: value })
  if (!url) return false
  try {
    await sink.write(url)
    sink.onCopied()
    return true
  } catch {
    sink.onFailed()
    return false
  }
}

/** 复制整段分享内容同样以有效访客链接为前提，避免空值拼成固定文案后假报成功。 */
export async function copyValidatedShareContent(value: unknown, sink: CopySink): Promise<boolean> {
  const url = shareUrlOf({ share_url: value })
  if (!url) return false
  try {
    await sink.write(annualReportShareContent(url))
    sink.onCopied()
    return true
  } catch {
    sink.onFailed()
    return false
  }
}

/** navigator.share 可用性（有的浏览器有 navigator 但没有 share；桌面 Chromium 经常没有）。 */
export function canSystemShare(nav: unknown): boolean {
  return typeof (nav as { share?: unknown } | null | undefined)?.share === 'function'
}

export const PLATFORM_SHARE_UA_TOKEN = 'FamiliarSharePlatforms/1'

export interface PlatformShareHost {
  native: boolean
  platform?: string
  capabilities?: readonly unknown[]
  userAgent?: string
}

/**
 * 平台快捷按钮能否兑现：
 * - 普通浏览器：保持原来的自定义 scheme window.open；
 * - 新版 macOS 壳：显式声明 share_platforms 能力，由 WKWebView 固定白名单交系统打开；
 * - 新版 Windows / Linux Electron 壳：main 设置 UA 能力标记，window.open 由主进程固定白名单交系统打开；
 * - 旧桌面壳 / iOS 等没有对应能力的原生容器：隐藏平台按钮，降级为复制文案后手动粘贴。
 */
export function platformShareAvailable(host: PlatformShareHost): boolean {
  if (!host.native) return true
  if (Array.isArray(host.capabilities) && host.capabilities.includes('share_platforms')) return true
  if (host.platform === 'windows' || host.platform === 'linux') {
    return String(host.userAgent ?? '').split(/\s+/).includes(PLATFORM_SHARE_UA_TOKEN)
  }
  return false
}

export function currentPlatformShareAvailable(win: unknown = typeof window !== 'undefined' ? window : undefined): boolean {
  const w = asObject(win)
  const info = asObject(w.__PAM_NATIVE__)
  const native = !!asObject(asObject(w.webkit).messageHandlers).pam || typeof info.platform === 'string'
  const capabilities = Array.isArray(info.capabilities) ? info.capabilities : []
  const nav = typeof navigator !== 'undefined' ? navigator : undefined
  return platformShareAvailable({
    native,
    platform: typeof info.platform === 'string' ? info.platform : undefined,
    capabilities,
    userAgent: nav?.userAgent ?? '',
  })
}

export interface SharePanelView {
  kind: 'loading' | 'ready' | 'no-link' | 'stale' | 'expired' | 'retry'
  showLink: boolean // 只读链接输入框 + 「复制链接」
  showText: boolean // 固定文案输入框
  showFullCopy: boolean // 「复制分享文案」（文案 + 完整链接）
  showSystemShare: boolean // 调起系统分享面板的按钮
  showPlatforms: boolean // 打开目标 App 的按钮
  showOpenLatest: boolean // 旧卡版本冲突 → 打开最新报告
  showManualHint: boolean // navigator.share 不可用 → 只复制 + 手动粘贴
  showPlatformManualHint: boolean // 桌面壳不能调起平台 → 只复制 + 手动粘贴
}

/** 分享面板画什么：没有真链接时既不出链接按钮也不出「复制全文」，避免假成功。 */
export function sharePanelView(state: ShareLinkState | null, systemShare: boolean, platformShare = true): SharePanelView {
  const kind = state?.kind ?? 'loading'
  if (kind === 'ready') {
    return {
      kind, showLink: true, showText: true, showFullCopy: true, showSystemShare: systemShare,
      showPlatforms: platformShare, showOpenLatest: false, showManualHint: !systemShare,
      showPlatformManualHint: !platformShare,
    }
  }
  if (kind === 'stale') {
    return {
      kind, showLink: false, showText: false, showFullCopy: false, showSystemShare: false,
      showPlatforms: false, showOpenLatest: true, showManualHint: false, showPlatformManualHint: false,
    }
  }
  if (kind === 'no-link') {
    return {
      kind, showLink: false, showText: true, showFullCopy: false, showSystemShare: false,
      showPlatforms: false, showOpenLatest: false, showManualHint: false, showPlatformManualHint: false,
    }
  }
  if (kind === 'expired') {
    return {
      kind, showLink: false, showText: false, showFullCopy: false, showSystemShare: false,
      showPlatforms: false, showOpenLatest: false, showManualHint: false, showPlatformManualHint: false,
    }
  }
  return {
    kind: kind === 'retry' ? 'retry' : 'loading', showLink: false, showText: false, showFullCopy: false,
    showSystemShare: false, showPlatforms: false, showOpenLatest: false, showManualHint: false,
    showPlatformManualHint: false,
  }
}


/** 年报卡片 → Core 可见版本目标：旧卡 hash 或预览卡 presentation_id；普通产物不带版本。 */
export interface CardShareTarget {
  artifact_id: string
  presentation_id?: string
  expected_sha256?: string
}

export function cardShareTarget(data: unknown, presentationId?: string | null): CardShareTarget | null {
  const o = asObject(data)
  const aid = typeof o.artifact_id === 'string' ? o.artifact_id.trim() : ''
  if (!aid) return null
  const sha = typeof o.artifact_sha256 === 'string' && /^[a-f0-9]{64}$/i.test(o.artifact_sha256) ? o.artifact_sha256 : undefined
  return { artifact_id: aid, ...(presentationId ? { presentation_id: presentationId } : {}), ...(sha ? { expected_sha256: sha } : {}) }
}

type ShareRpc = { request<T = unknown>(method: string, params?: Record<string, unknown>): Promise<T> }

/**
 * 已打开分享面板的控制器：绑定打开时的可见版本，不缓存可跨版本复用的 URL。
 * 收到撤销 / 重做 / network.updated 即作废当前状态；每次复制/系统分享/平台动作都先向 Core 重新核对并只用新回包。
 */
export class SharePanelController {
  state: ShareLinkState | null = null
  private target: CardShareTarget | null = null
  private disposed = false
  private seq = 0
  constructor(private api: ShareRpc, private onChange?: (state: ShareLinkState | null) => void) {}

  private set(state: ShareLinkState | null) {
    this.state = state
    this.onChange?.(state)
  }

  async refresh(target: CardShareTarget | null = null, link = true) {
    if (this.disposed) return null
    if (target) this.target = { ...target }
    const t = this.target
    const seq = ++this.seq
    if (!t) { this.set({ kind: 'no-link', note: '' }); return null }
    this.set(null)
    let next: ShareLinkState
    try {
      const r = await this.api.request<unknown>('artifacts.share', {
        artifact_id: t.artifact_id, link,
        ...(t.presentation_id ? { presentation_id: t.presentation_id } : {}),
        ...(t.expected_sha256 ? { expected_sha256: t.expected_sha256 } : {}),
      })
      next = shareLinkState(r)
    } catch (e) {
      next = shareLinkErrorState(e)
    }
    if (this.disposed || seq !== this.seq) return this.state
    this.set(next)
    return next
  }

  onEvent(event: string, payload?: unknown) {
    if (this.disposed || !this.target) return
    const p = asObject(payload)
    if (event === 'network.updated') {
      ++this.seq
      this.set({ kind: 'expired', note: '' })
      return
    }
    if (event === 'artifacts.updated' && (!p.artifact_id || p.artifact_id === this.target.artifact_id)) {
      // 首次签发链接时 Core 会广播 shared 回给发起端；它不代表内容/权限失效，不能杀掉自己的成功回包。
      if (p.change === 'shared' || p.change === 'created') return
      ++this.seq
      this.set({ kind: 'expired', note: '' })
    }
  }

  /** 所有复制/系统分享/打开平台动作的唯一出口：动作只接收刚复核成功的 URL。 */
  async withFreshLink(action: (url: string) => Promise<void> | void): Promise<boolean> {
    if (this.disposed || !this.target) return false
    // 动作前只读复核当前已经签发的分享（link=false）；停止分享或 TTL 到期后点复制不能重新签发一个新链接。
    await this.refresh(null, false)
    if (this.disposed) return false
    const st = this.state
    if (!st || st.kind !== 'ready' || !st.url) return false
    try { await action(st.url); return true } catch { return false }
  }

  dispose() { this.disposed = true; ++this.seq; this.target = null }
}

/** 分享列表复制前重新取权威列表；失效/空地址不调用剪贴板、不报成功。 */
export async function copyFreshSharedLink(
  rpc: ShareRpc, artifactId: string, sink: { write(text: string): Promise<void>; onCopied(): void; onFailed(): void },
): Promise<string> {
  let url = ''
  try {
    const r = await rpc.request<{ shares?: unknown[] }>('artifacts.shares', {})
    const row = (r?.shares || []).find((x) => asObject(x).artifact_id === artifactId)
    url = sharedLinkUrlOf(row)
  } catch {
    sink.onFailed()
    return ''
  }
  if (!url) return ''
  try { await sink.write(url); sink.onCopied(); return url } catch { sink.onFailed(); return '' }
}
