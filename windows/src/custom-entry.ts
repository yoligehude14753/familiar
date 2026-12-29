// 自选路线必须属于当前绑定，随会话一起存。旧版独立文件仅迁移时读取。
// 同 macOS Store.customEntry：只收 http(s) 地址，url 去掉首尾空格和斜杠，空 = 清掉；重新配置本设备时清除。
// 不依赖 Electron，测试里直接调。
import { rmSync } from 'node:fs'
import { readPrivateJson, writePrivateJson } from './private-json'
import type { StoredSession } from './session-store'
import { coreBaseKey } from './transport/route'

export interface CustomEntry { url: string; host_id?: string; core_pub?: string; saved_at?: number }

export function validCoreUrl(value: unknown): value is string {
  if (typeof value !== 'string' || !/^https?:\/\//i.test(value) || /[\s?#\\]/.test(value)) return false
  try {
    const u = new URL(value)
    return !!u.hostname && !u.username && !u.password
  } catch { return false }
}

/** 不把另一台主机的旧自选路线或公钥带入新会话。没有主机标识的旧记录只能匹配同一地址。 */
export function customEntryFor(session: StoredSession, raw: unknown): CustomEntry | null {
  if (!raw || typeof raw !== 'object') return null
  const o = raw as Record<string, unknown>
  const url = typeof o.url === 'string' ? o.url.trim().replace(/\/+$/, '') : ''
  if (!validCoreUrl(url)) return null
  if (o.host_id && o.host_id !== session.host_id) return null
  if (o.core_pub && o.core_pub !== session.core_pub) return null
  if (coreBaseKey(url) !== coreBaseKey(session.base) && (!o.host_id || !o.core_pub)) return null
  const result: CustomEntry = { url }
  if (typeof session.host_id === 'string' && session.host_id) result.host_id = session.host_id
  if (typeof session.core_pub === 'string' && session.core_pub) result.core_pub = session.core_pub
  if (typeof o.saved_at === 'number' && Number.isFinite(o.saved_at)) result.saved_at = o.saved_at
  return result
}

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
