// 多 Bot / 群聊的数据（proto/CONTRACT.md「多 Bot（bots）」「群聊（groups）」）：useBots / useGroups 列表；模块开关只问 lib/modules 的 useModule。
// 合并显示（抽屉里「Bot」和「群聊」并成一区）是本机偏好，存 localStorage，开关在开发者选项 › 功能模块。
import { useCallback, useEffect, useState, useSyncExternalStore } from 'react'
import { useConn, useCore, useEvents } from './core'
import { useModule } from './modules'

export interface Bot {
  bot_id: string; name: string; avatar?: string | null; label?: string | null; model?: string | null; tools?: string[]
  purpose?: string | null; is_main: boolean; archived: boolean; session_id: string; created_at?: number
}
export interface GroupMember { bot_id: string; name: string; avatar?: string | null; label?: string | null; is_main?: boolean }
export interface Group {
  group_id: string; session_id: string; name: string; display_name: string; avatar?: string | null
  members: GroupMember[]; typing?: string[]; snippet?: string; unread_count?: number; updated_at?: number; archived?: boolean
}

/** 列表数据：模块关着时为空，不发请求 */
function useList<T>(on: boolean, method: string, key: string, params: Record<string, unknown>, events: string[]) {
  const c = useCore()
  const conn = useConn()
  const online = conn.state === 'connected' || conn.state === 'local'
  const [data, setData] = useState<T[] | null>(null)
  const pkey = JSON.stringify(params)
  const run = useCallback(() => {
    if (!on) { setData(null); return }
    c.request<Record<string, T[]>>(method, JSON.parse(pkey)).then((r) => setData(r[key] ?? [])).catch(() => {})
  }, [c, on, method, key, pkey])
  useEffect(() => { if (online) run() }, [online, run])
  useEvents(events, () => run())
  return { data: on ? data : null, refetch: run }
}

export function useBots(includeArchived = false) {
  const on = useModule('bots')
  return { on, ...useList<Bot>(on, 'bots.list', 'bots', includeArchived ? { include_archived: true } : {}, ['bots.updated', 'identity.updated']) }
}

/** 群聊列表：archived=true 只取归档的（已归档页单列一栏），默认只取没归档的 */
export function useGroups(archived = false) {
  const on = useModule('groups')
  return { on, ...useList<Group>(on, 'groups.list', 'groups', archived ? { archived: true } : {}, ['groups.updated', 'sessions.updated', 'bots.updated']) }
}

// ---- 合并显示（本机偏好）
const MERGE_KEY = 'pam.bots_groups_merged'
const mergeSubs = new Set<() => void>()
export function useMerged(): [boolean, (v: boolean) => void] {
  const v = useSyncExternalStore((f) => { mergeSubs.add(f); return () => { mergeSubs.delete(f) } }, () => localStorage.getItem(MERGE_KEY) === '1')
  return [v, (on: boolean) => { if (on) localStorage.setItem(MERGE_KEY, '1'); else localStorage.removeItem(MERGE_KEY); mergeSubs.forEach((f) => f()) }]
}

/** 群聊用量提示：每台设备关一次就不再显示 */
const USAGE_KEY = 'pam.group_usage_notice'
export const usageNoticeSeen = () => localStorage.getItem(USAGE_KEY) === '1'
export const dismissUsageNotice = () => localStorage.setItem(USAGE_KEY, '1')

/** 新建群聊页的路由（#/newgroup） */
export const NEW_GROUP = 'newgroup'
