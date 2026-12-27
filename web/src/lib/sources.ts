// 设置 › 数据源（pages/DataSources.tsx）和记忆页「正在读」（pages/Memory.tsx）的数据与纯函数：docs/design/portrait.md §D.1、§D.3。
// Core：sources.list / sources.set / sources.forget（proto/CONTRACT.md「数据摄取」），事件 ingest.updated 收到就重拉。单测 test/dataSources.test.ts。
// 移植自分支 claude/mvp-c0-7-ui 的 lib/sources.ts；名字改用 Core 给的 label，图片源的进度用 progress。
import { t } from './i18n'
import { brandIdForAgent } from './brandMarks'

export type Permission = 'granted' | 'denied' | 'not_determined' | 'restricted' | 'not_required'
export type SourceState = 'idle' | 'syncing' | 'error' | 'unavailable'
/** 图片源的阅读进度（设备报过才有）：done 已读张数（含跳过的）、total 一共多少张、skipped 因敏感没读的张数 */
export type Progress = { done: number; total: number; skipped: number; oldest_at?: number | null; state: string; wait?: string | null }
export type Source = {
  source: string; platform: string; origin?: string; label?: string
  state: SourceState; permission: Permission; read_enabled: boolean; sync_enabled?: boolean
  last_synced_at: number | null; items_count?: number; observations?: number; pending?: number; error?: string | null; progress?: Progress | null
  /** Core 拼好的进度（其他 AI 工具的会话：「已读 N 个会话，最早到 X」）；有就只显示它 */
  progress_text?: string | null
  /** 这个来源在哪几台设备上有数据：每台各自的进度和读取开关（sources.set 带 device_id） */
  devices?: SourceDevice[]
  /** Core 给的常驻提示（消息巡检：哪个 App 的通知不显示内容、哪个常用会话设了免打扰），一条一行 */
  notes?: string[] | null
}
export type SourceDevice = { device_id: string; name: string; platform?: string | null; observations: number; last_at?: number | null; read_enabled: boolean; progress_text?: string | null }

/** 收到就重拉 sources.list 的事件（新读到内容、开关变了、状态变了、整源删除） */
export const SOURCES_UPDATED = ['ingest.updated', 'models.updated', 'config.updated']
export const LIST_PARAMS = { include_agent_ingest: true }

/** 后台推送触发 sources.list 刷新的尾部防抖窗口（ms）：突发推送合并到窗口结束只刷一次。 */
export const SOURCES_REFRESH_DEBOUNCE_MS = 600

export interface SourcesRefreshOptions {
  debounceMs?: number
  setTimeout?: (fn: () => void, ms: number) => unknown
  clearTimeout?: (id: unknown) => void
  onError?: (err: unknown) => void
}

export interface SourcesRefresh {
  /** 后台事件（ingest.updated / models.updated / config.updated）：尾部防抖；已有在途时只记 dirty，结束后至多补一次 */
  notify(): void
  /** 用户手动操作（开关 / 删除 / 重试）：立即刷新不等待防抖；已有在途时等当前结束后立即补一次 */
  refresh(): Promise<void>
  /** 组件卸载时清理定时器，之后不再触发刷新 */
  dispose(): void
  /** 有在途请求、待触发的防抖或待补发的 dirty */
  busy(): boolean
}

/** 数据源页 sources.list 的刷新调度：在途 single-flight + 高频推送 trailing debounce。
 *  突发 50 次事件若没有在途请求 → 防抖结束后只发 1 次；若已有在途 → 只记一次 dirty，
 *  当前请求结束后至多补发 1 次，绝不并发堆出上百个请求。手动 refresh() 立即执行。 */
export function createSourcesRefresh(run: () => unknown, opts: SourcesRefreshOptions = {}): SourcesRefresh {
  const debounceMs = opts.debounceMs ?? SOURCES_REFRESH_DEBOUNCE_MS
  const setT: (fn: () => void, ms: number) => unknown = opts.setTimeout ?? ((fn, ms) => setTimeout(fn, ms))
  const clearT: (id: unknown) => void = opts.clearTimeout ?? ((id) => clearTimeout(id as ReturnType<typeof setTimeout>))
  let timer: unknown = null
  let running = false
  let dirty = false
  let disposed = false
  let idle: Promise<void> | null = null
  let idleResolve: (() => void) | null = null

  const clearTimer = () => {
    if (timer === null) return
    clearT(timer)
    timer = null
  }
  const finishIfIdle = () => {
    if (running || dirty || timer !== null || !idleResolve) return
    const resolve = idleResolve
    idleResolve = null
    idle = null
    resolve()
  }
  const waitIdle = () => {
    if (!running && !dirty && timer === null) return Promise.resolve()
    if (!idle) idle = new Promise<void>((resolve) => { idleResolve = resolve })
    return idle
  }
  const kick = () => {
    if (disposed) return
    if (running) { dirty = true; return }
    clearTimer()
    running = true
    dirty = false
    Promise.resolve()
      .then(() => run())
      .then(() => {}, (err) => { opts.onError?.(err) })
      .then(() => {
        running = false
        if (disposed) { finishIfIdle(); return }
        if (dirty) { dirty = false; kick() } else finishIfIdle()
      })
  }

  return {
    notify() {
      if (disposed) return
      clearTimer()
      timer = setT(() => {
        timer = null
        if (disposed) return
        if (running) dirty = true
        else kick()
      }, debounceMs)
    },
    refresh() {
      if (disposed) return Promise.resolve()
      clearTimer()
      if (running) dirty = true
      else kick()
      return waitIdle()
    },
    dispose() {
      disposed = true
      clearTimer()
      dirty = false
      finishIfIdle()
    },
    busy: () => running || dirty || timer !== null,
  }
}

/** 给人看的名字：Core 按实例语言给的 label，没有就显示源 id */
export const sourceTitle = (s: Pick<Source, 'source' | 'label'>) => s.label?.trim() || s.source

/** 行首图标（Icon.tsx 现有的）：先看是哪类内容，再按 origin 大类 */
export function sourceIcon(s: Pick<Source, 'origin' | 'source'>): string {
  const kind = (s.origin ?? '').split(':')[0]
  const tail = s.source.split('.').pop() ?? ''
  if (/contacts/.test(tail)) return 'people'
  if (/calendar|reminders/.test(tail)) return 'calendar'
  if (/location/.test(tail)) return 'map-pin'
  if (/^apps$/.test(tail)) return 'grid'
  return ({ image: 'image', browser: 'globe', mail: 'letter', message: 'discuss', agent_runtime: 'code', file: 'folder', screen: 'monitor', import: 'down', app: 'grid', device: 'phone' } as Record<string, string>)[kind] ?? 'file'
}

/** 其他 AI 助手的数据源行（agent.claude_code* / origin agent_runtime:*）→ agent brand_id；非 agent 行返回 null（保留原 Icon）。 */
export function sourceAgentBrand(s: Pick<Source, 'platform' | 'source' | 'origin'>): string | null {
  const source = String(s.source ?? '')
  const origin = String(s.origin ?? '')
  const isAgent = source.startsWith('agent.') || source.startsWith('agent:') || origin.startsWith('agent_runtime:')
  if (!isAgent) return null
  return brandIdForAgent(origin.startsWith('agent_runtime:') ? origin : source)
}

/** 分组顺序与标题：按设备所在的平台 */
const PLATFORMS: { key: string; label: string }[] = [
  { key: 'android', label: t('手机') }, { key: 'ios', label: 'iPhone' }, { key: 'macos', label: 'Mac' }, { key: 'windows', label: t('Windows 电脑') }, { key: 'core', label: t('这台电脑上的 Familiar') },
]
/** 按平台分组，组内保持 Core 给的顺序；不认识的平台排最后，标题用原样 */
export function groupSources<S extends Pick<Source, 'platform'>>(list: S[]): { key: string; label: string; items: S[] }[] {
  const rank = (k: string) => { const i = PLATFORMS.findIndex((p) => p.key === k); return i < 0 ? PLATFORMS.length : i }
  const keys = [...new Set(list.map((s) => s.platform))].sort((a, b) => rank(a) - rank(b))
  return keys.map((k) => ({ key: k, label: PLATFORMS.find((p) => p.key === k)?.label ?? k, items: list.filter((s) => s.platform === k) }))
}

/** 授权：granted / not_required 不用管；被拒或还没问 → 要去授权；受限（家长控制等）→ 授权不了 */
export type PermView = 'ok' | 'needed' | 'restricted'
export const permView = (p: Permission): PermView => (p === 'granted' || p === 'not_required' ? 'ok' : p === 'restricted' ? 'restricted' : 'needed')

const WAIT: Record<string, string> = { wifi: t('连上 Wi-Fi 后继续'), charging: t('充电或熄屏时继续'), permission: t('还没给相册权限') }
/** 读了多少、还剩多少（D.1），几小段：图片源「已读 done / total 张」+ 跳过的 + 在等什么 / 读到底了；其他源「读到 N 条」+ 还在整理的。
 *  什么都没读到返回空数组。没有「全部读完」的说法：读到底了也只说有新图会接着读。Core 给了 progress_text 就只用它 */
export function progressParts(s: Pick<Source, 'progress' | 'observations' | 'pending' | 'progress_text'>, fmt: (n: number) => string = String): string[] {
  if (s.progress_text) return [s.progress_text]
  const p = s.progress
  if (p) {
    const out: string[] = []
    if (p.done > 0 || p.total > 0) out.push(p.total > 0 ? t('已读 {0} / {1} 张', fmt(Math.min(p.done, p.total)), fmt(p.total)) : t('已读 {0} 张', fmt(p.done)))
    if (p.skipped > 0) out.push(t('其中 {0} 张因为是验证码、付款码这类没有读', fmt(p.skipped)))
    if (p.state === 'waiting' && p.wait && WAIT[p.wait]) out.push(WAIT[p.wait])
    else if (p.state === 'done') out.push(t('读到底了，有新图会接着读'))
    return out
  }
  const n = s.observations ?? 0, pending = s.pending ?? 0
  return [n > 0 ? t('读到 {0} 条', fmt(n)) : '', pending > 0 ? t('还有 {0} 条在整理', fmt(pending)) : ''].filter(Boolean)
}


/** 读到过东西没有：图片源看已读张数，其他源看现存条数 */
export const hasRead = (s: Pick<Source, 'progress' | 'observations'>) => (s.observations ?? 0) > 0 || (s.progress?.done ?? 0) > 0

// 授权没给时去哪开：手机的在手机上的 Familiar 里，Mac 的在系统设置里；别的平台不写
const GRANT: Record<string, string> = { android: t('还没有授权，在手机上的 Familiar 里允许'), ios: t('还没有授权，在 iPhone 的「设置 › Familiar」里允许'), macos: t('还没有授权，在 Mac 的「系统设置 › 隐私与安全性」里允许') }
/** 数据源页一行下面的状态（D.3）：这台设备没有 / 授权没给 / 读取已关 / 上次没读成 / 正在读，后面接进度；tone=warn 的用提醒色 */
export function sourceStatus(s: Source, fmt: (n: number) => string = String): { text: string; tone?: 'warn' } {
  const join = (head: string, rest = progressParts(s, fmt)) => [head, ...rest].filter(Boolean).join(' · ')
  if (s.state === 'unavailable') return { text: t('这台设备上没有这个来源') }
  const pv = permView(s.permission)
  if (pv === 'restricted') return { text: join(t('被系统限制了，读不了')), tone: 'warn' }
  if (pv === 'needed') return { text: join(GRANT[s.platform] ?? t('还没有授权'), progressParts(s, fmt).filter((x) => x !== WAIT.permission)), tone: 'warn' }  // 已经说了没授权，不再重复「还没给相册权限」
  if (!s.read_enabled) return { text: join(t('读取已关'), hasRead(s) ? [t('之前读到的内容还在')] : []) }
  if (s.state === 'error') return { text: join(t('上次没读成')), tone: 'warn' }
  if (s.state === 'syncing') return { text: join(t('正在读')) }
  return { text: join('') || t('还没读到内容') }
}

/** 同一来源在两台以上设备上时，大行下面每台一行：名字、这台的进度、这台的开关；只有一台时不另列（大行就是它） */
export function deviceRows(s: Pick<Source, 'devices'>, fmt: (n: number) => string = String): { id: string; name: string; text: string; on: boolean }[] {
  const ds = s.devices ?? []
  if (ds.length < 2) return []
  return ds.map((d) => ({
    id: d.device_id, name: d.name || d.device_id, on: d.read_enabled,
    text: !d.read_enabled ? t('这台已关，之前读到的内容还在') : d.progress_text || (d.observations > 0 ? t('读到 {0} 条', fmt(d.observations)) : t('还没读到内容')),
  }))
}

/** 录音和视频转成文字（sources.list 的 media_text，docs/design/media-text.md）；数据源页只用 on，其余给设备端 */
export type MediaTextSettings = { on: boolean; max_seconds?: number; frames?: number; backfill?: boolean; pending?: number }

/** 读图设置（sources.list 的 images，docs/design/portrait.md §A.1「图交给谁读」）：云端默认放行，不问同意；用户可以在数据源页关掉 */
export type ImageSettings = { compute: 'own' | 'cloud' | 'shared' | 'none'; cloud: 'allow' | 'deny'; vision?: boolean | null; waiting?: 'shared' | null }
/** 数据源页 / 记忆页上那一行：只显示需要授权、可调整或受限的状态；自己的模型正常读图时不显示。 */
export function imageSetting(img?: ImageSettings | null): { text: string; toggle: boolean | null } | null {
  if (!img || img.compute === 'none') return null
  if (img.compute === 'shared') return { text: t('你在用朋友分享的算力：后台读图也不占朋友的额度。配了自己的模型或 key 后再开始读图。'), toggle: null }
  if (img.compute === 'own') return img.vision === false ? { text: t('你的模型看不了图，只用设备上取出的文字来读截图和照片'), toggle: null } : null
  if (img.vision === false) return { text: t('你配置的模型看不了图，只用设备上取出的文字来读截图和照片'), toggle: null }
  return { text: img.cloud === 'allow' ? t('截图和照片交给你配置的模型服务来读') : t('截图和照片只用设备上取出的文字来读'), toggle: img.cloud === 'allow' }
}
