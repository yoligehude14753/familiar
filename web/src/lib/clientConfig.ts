// 客户端下发配置（docs/design/hotcfg.md §2、proto/CONTRACT.md hello_ok.client_config / config.updated）：Core 在 policies/client.toml 写了的链接、阈值、文案，
// 每次 hello_ok 整份替换、config.updated 推来也整份替换，存 localStorage（没连上时也用上次的）；缺的键一律用这里调用方给的本地默认值。
// 旧 Core 的 hello_ok 没这个字段：清掉缓存，全用本地默认值，行为和以前一样。
import { useSyncExternalStore } from 'react'
import type { CoreClient } from './client'
import { lang } from './i18n'

export interface ClientConfig {
  links?: { download?: string }
  route?: { switch_down_max_ratio?: number; switch_down_max_cost_ms?: number }
  /** 大文件直连阈值（MB）与并行数（lib/bulkRoute.ts）；产物预取两项只有 Android 认 */
  media?: { bulk_min_mb?: number; bulk_parallel?: number; prefetch_max_mb?: number; prefetch_off?: boolean }
  text?: Partial<Record<'zh' | 'en', Record<string, string>>>
}

const KEY = 'pam.client_config'
const subs = new Set<() => void>()
const attached = new WeakSet<CoreClient>()

function load(): ClientConfig {
  try {
    const v = JSON.parse(localStorage.getItem(KEY) || 'null')
    return v && typeof v === 'object' ? v as ClientConfig : {}
  } catch { return {} }
}

let cur: ClientConfig = load()

/** {values, rev} 里取 values；不是对象（旧 Core 没带、坏数据）当空 */
export const valuesOf = (p: unknown): ClientConfig => {
  const v = (p as { values?: unknown } | null)?.values
  return v && typeof v === 'object' && !Array.isArray(v) ? v as ClientConfig : {}
}

export function setClientConfig(v: ClientConfig) {
  cur = v
  try { if (Object.keys(v).length) localStorage.setItem(KEY, JSON.stringify(v)); else localStorage.removeItem(KEY) } catch { /* 存不了就只在内存里 */ }
  subs.forEach((f) => f())
}

/** 挂到连接上（main.tsx 里和 attachModules 一起） */
export function attachClientConfig(c: CoreClient) {
  if (attached.has(c)) return
  attached.add(c)
  c.on((e) => {
    const p = e.payload as { client_config?: unknown } | null
    if (e.event === '_connected') setClientConfig(valuesOf(p?.client_config))
    else if (e.event === 'config.updated') setClientConfig(valuesOf(p))
  })
}

export const onClientConfig = (f: () => void) => { subs.add(f); return () => { subs.delete(f) } }
export const clientConfig = (): ClientConfig => cur
/** 组件里用：下发的配置变了就重画 */
export const useClientConfig = (): ClientConfig => useSyncExternalStore(onClientConfig, clientConfig)

/** 文案：Core 下发了这一端语言的这条就用它，否则用本地的（调用方传 t(...) 的结果） */
export function ccText(id: string, local: string): string {
  const v = cur.text?.[lang]?.[id]
  return typeof v === 'string' && v.trim() ? v : local
}

/** 链接：只认 http(s)，其余用本地的 */
export function ccLink(id: 'download', local: string): string {
  const v = cur.links?.[id]
  return typeof v === 'string' && /^https?:\/\//.test(v) ? v : local
}

/** 数值阈值：正数才用 */
export function ccNum(id: 'switch_down_max_ratio' | 'switch_down_max_cost_ms', local: number): number {
  const v = cur.route?.[id]
  return typeof v === 'number' && Number.isFinite(v) && v > 0 ? v : local
}
