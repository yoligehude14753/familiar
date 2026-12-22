// 磁盘低水位档（docs/design/storage.md、proto/CONTRACT.md hello_ok.disk / storage.level）：每次 hello_ok 读 disk.level，storage.level 事件整体替换；旧 Core 没有这个字段按 ok。
import { useSyncExternalStore } from 'react'
import type { CoreClient } from './client'
import { t } from './i18n'

export type DiskLevel = 'ok' | 'low' | 'critical' | 'readonly'
const LEVELS: DiskLevel[] = ['ok', 'low', 'critical', 'readonly']

let level: DiskLevel = 'ok'
const subs = new Set<() => void>()
const attached = new WeakSet<CoreClient>()

/** {level} → 档位；不认识的值当 ok（不因为新 Core 多一档就误报） */
export const levelOf = (d: unknown): DiskLevel => {
  const v = (d as { level?: unknown } | null)?.level
  return LEVELS.includes(v as DiskLevel) ? (v as DiskLevel) : 'ok'
}

export function setDiskLevel(v: DiskLevel) {
  if (v === level) return
  level = v
  subs.forEach((f) => f())
}

/** 挂到连接上（main.tsx 里和 attachModules 一起） */
export function attachDisk(c: CoreClient) {
  if (attached.has(c)) return
  attached.add(c)
  c.on((e) => {
    const p = e.payload as { disk?: unknown } | null
    if (e.event === '_connected') setDiskLevel(levelOf(p?.disk))
    else if (e.event === 'storage.level') setDiskLevel(levelOf(p))
  })
}

const subscribe = (f: () => void) => { subs.add(f); return () => { subs.delete(f) } }
export function useDiskLevel(): DiskLevel { return useSyncExternalStore(subscribe, () => level) }

/** 每档一句提示；ok 不出条 */
export function diskHint(l: DiskLevel): string | null {
  if (l === 'low') return t('磁盘空间不多了，已暂停备份和大批量导入。')
  if (l === 'critical') return t('磁盘空间很紧，已暂停所有导入和后台任务。')
  if (l === 'readonly') return t('磁盘快满了，还能聊天，但新内容暂不记录。请清理空间。')
  return null
}
