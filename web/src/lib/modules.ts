// 功能模块（docs/design/modules.md、proto/CONTRACT.md「功能模块」）：hello_ok.modules 读一次，modules.updated 整体替换；
// 表已知且非空时表里没有的 id 当关着（个人核 PAM_GROUP=0 不下发 team，不能被当成开着）；空表是旧 Core 全开语义；
// 表未知（无缓存且服务端未回）时默认关的模块当关着。
// 页面只用 useModule(id) / moduleOn(id) 判断，不自己读 core.status；关着的模块入口隐藏，深链进来显示 <ModuleOff />（components/ui.tsx）。
import { useSyncExternalStore } from 'react'
import { groupEnabled } from '../config/group'
import type { CoreClient } from './client'

/** hidden：没做完且关着的模块，Core 只下发 {enabled:false, hidden:true, core, name}。判开关照常读它（关着），管理页不列。
 *  sensitive：高敏手机能力（短信、通话…），默认关但不是实验项，照 group 显示；旧 Core 不带 */
export type ModuleInfo = { enabled: boolean; core: boolean; name: string; summary: string; requires: string[]; platforms?: string[]; default: boolean; sensitive?: boolean; client?: Record<string, string[]>; hidden?: boolean }
export type ModuleTable = Record<string, ModuleInfo>

export const MODULES_KEY = 'pam.modules'
type Store = { getItem(k: string): string | null; setItem(k: string, v: string): void }

/** 只留值为非数组对象的条目；输入不是对象或一条合格的都没有 → null（当未知 / 忽略）。截断、手改坏的缓存不进表 */
export function cleanTable(v: unknown): ModuleTable | null {
  if (!v || typeof v !== 'object' || Array.isArray(v)) return null
  const out: ModuleTable = {}
  let n = 0
  for (const [k, m] of Object.entries(v)) if (m && typeof m === 'object' && !Array.isArray(m)) { out[k] = m as ModuleInfo; n++ }
  return n || !Object.keys(v).length ? out : null
}

/** 模块表状态（可注入 storage，单测见 test/modules.test.ts）。
 *  known：启动读到了合格缓存，或 replace 过（服务端 / 本地开关）。
 *  缓存是 {}（服务端明确回了空表 = 旧 Core 全开）也算已知；缓存坏 / 不是对象 / 条目全坏 / storage 不可用 → 未知 */
export function createModuleStore(storage: Store | null) {
  let known = false
  let table: ModuleTable = {}
  try {
    const raw = storage?.getItem(MODULES_KEY)
    const v = raw ? cleanTable(JSON.parse(raw)) : null
    if (v) { table = v; known = true }
  } catch { /* storage 不可用或内容坏了：当未知 */ }
  const subs = new Set<() => void>()
  return {
    get: () => table,
    known: () => known,
    /** 整体替换并写缓存；非对象忽略，坏条目丢掉 */
    replace(t: unknown) {
      const v = cleanTable(t)
      if (!v) return
      table = v
      known = true
      try { storage?.setItem(MODULES_KEY, JSON.stringify(table)) } catch { /* 存不上就算了 */ }
      subs.forEach((f) => f())
    },
    subscribe(f: () => void) { subs.add(f); return () => { subs.delete(f) } },
  }
}

const store = createModuleStore((() => { try { return typeof localStorage !== 'undefined' ? localStorage : null } catch { return null } })())
const replace = store.replace
const attached = new WeakSet<CoreClient>()

/** 挂到连接上（App 里调一次）：hello_ok 带 modules；旧 Core 没有就用 core.status.modules，再没有就全当开着 */
export function attachModules(c: CoreClient) {
  if (attached.has(c)) return
  attached.add(c)
  c.on((e) => {
    const p: any = e.payload
    if (e.event === '_connected') {
      if (p?.modules) replace(p.modules)
      else c.request<any>('core.status').then((s) => replace(s?.modules ?? {})).catch((e) => { if ((e as { code?: string })?.code === 'unknown_method') replace({}) }) // 更旧的 Core 连 core.status 都没有：全当开着，也算已知；断线、超时不算，下次连上再拉
    } else if (e.event === 'modules.updated') replace(p?.modules)
  })
}

/** 与 Core group_variant.GROUP_MODULES 一致。构建裁剪优先于本地缓存和旧服务端的空表。 */
const GROUP_MODULES = new Set(['project', 'iteration', 'review', 'team', 'share_sync', 'bots', 'groups'])
/** 表未知时默认关闭的模块（test/modules.test.ts 与 REGISTRY.toml 对账）。 */
export const DEFAULT_OFF = new Set(['companion', 'diaries', 'feed_stream', 'pupu_persona', 'pupu_avatar', 'session_comm', 'workflows', 'hooks', 'accounts', 'mail_send', 'desk_hybrid', 'ideas', 'app_lock', 'default_assistant', 'inspiration_demo_run',
  ...GROUP_MODULES,
  'phone_sms', 'phone_calls', 'phone_calendar_write', 'phone_geofence', 'phone_notifications', 'phone_usage', 'phone_health', 'phone_control'])
/** 只在安卓上有用的模块：旧 Core 不下发 platforms 时按这份名单（REGISTRY.toml platforms = ["android"]，test/modules.test.ts 核对） */
export const ANDROID_ONLY = new Set(['default_assistant'])
/** 管理页列不列这个模块：platforms 非空时要包含本端（Mac 壳 = macos、iPhone 壳 = ios、浏览器 = web）；没有 platforms 的旧 Core 用 ANDROID_ONLY */
export function forPlatform(id: string, m: Pick<ModuleInfo, 'platforms'>, platform: 'macos' | 'ios' | 'web'): boolean {
  if (!groupEnabled && GROUP_MODULES.has(id)) return false
  const ps = Array.isArray(m.platforms) ? m.platforms : ANDROID_ONLY.has(id) ? ['android'] : []
  return !ps.length || ps.includes(platform)
}
export type ModuleState = 'on' | 'off' | 'unknown'
/** 纯判定：表已知且非空时表里没有的 id 当关着（未下发 = 这台核没有这个模块）；只有空表（旧 Core 全开）照旧当开着；未知时返回 unknown */
export function stateOf(t: ModuleTable, isKnown: boolean, id: string, group = groupEnabled): ModuleState {
  if (!group && GROUP_MODULES.has(id)) return 'off'
  if (t[id]) return t[id].enabled === false ? 'off' : 'on'
  if (!isKnown) return 'unknown'
  return Object.keys(t).length === 0 ? 'on' : 'off'
}
export const onOf = (t: ModuleTable, isKnown: boolean, id: string, group = groupEnabled) => { const s = stateOf(t, isKnown, id, group); return s === 'unknown' ? !DEFAULT_OFF.has(id) : s === 'on' }
export const moduleState = (id: string) => stateOf(store.get(), store.known(), id)
export const moduleOn = (id: string) => onOf(store.get(), store.known(), id)
/** 本地先改（开发者选项的开关），等 modules.set 的回包 / modules.updated 再整体替换 */
export const setModuleTable = replace

export function useModules(): ModuleTable { return useSyncExternalStore(store.subscribe, store.get, store.get) }
/** 模块表是否已知（缓存或服务端）；replace 时 table 引用一定变，订阅 table 就够触发重渲染 */
export const modulesKnown = store.known
export function useModulesKnown(): boolean { useModules(); return store.known() }
export function useModule(id: string): boolean { useModules(); return moduleOn(id) }
/** 关着的模块拥有的聊天卡片类型（client.cards）：Cards 渲染器不画 */
export const cardOffIn = (t: ModuleTable, kind: string) => Object.entries(t).some(([id, m]) => m?.client?.cards?.includes(kind) && stateOf(t, true, id) === 'off')
export const cardOff = (kind: string) => cardOffIn(store.get(), kind)
