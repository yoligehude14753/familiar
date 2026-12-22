// 自选入口（web 设置 › 用我自己的机器配对成功后的 <relay>/h/<host_id>）：页面经桥 entry.custom.set 交壳存，壳在 __PAM_NATIVE__.custom_entry 注入。
// 同 macOS Store.customEntry：只收 http(s) 地址，url 去掉首尾空格和斜杠，空 = 清掉；重新配置本设备不清（同 Mac）。
// 不依赖 Electron，测试里直接调。
import { rmSync } from 'node:fs'
import { readPrivateJson, writePrivateJson } from './private-json'

export interface CustomEntry { url: string; host_id?: string; core_pub?: string; saved_at?: number }

const str = (v: unknown) => (typeof v === 'string' && v ? v : undefined)

/** 页面传来的或文件里读出的值 → 合法的入口；不合法返回 null */
export function cleanCustomEntry(raw: unknown): CustomEntry | null {
  if (!raw || typeof raw !== 'object') return null
  const o = raw as Record<string, unknown>
  const url = typeof o.url === 'string' ? o.url.trim().replace(/^\/+|\/+$/g, '') : ''
  if (!/^https?:\/\//.test(url)) return null
  const out: CustomEntry = { url }
  if (str(o.host_id)) out.host_id = str(o.host_id)
  if (str(o.core_pub)) out.core_pub = str(o.core_pub)
  if (typeof o.saved_at === 'number' && Number.isFinite(o.saved_at)) out.saved_at = o.saved_at
  return out
}

export function readCustomEntry(file: string): CustomEntry | null {
  return readPrivateJson(file, (raw) => cleanCustomEntry(raw) ?? undefined) ?? null
}

/** entry 为 null 清掉；不是合法入口的拒绝（返回 false，原文件不动） */
export function writeCustomEntry(file: string, entry: unknown): boolean {
  if (entry === null || entry === undefined) {
    rmSync(file, { force: true })
    rmSync(`${file}.bak`, { force: true })
    return true
  }
  const e = cleanCustomEntry(entry)
  if (!e) return false
  writePrivateJson(file, e)
  return true
}
