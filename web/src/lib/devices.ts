// 设备页的纯函数（不碰 DOM / DOMPurify，node 单测可直接 import）：经哪条路连着、30 天没在线的折叠
import { EDGE_CORE_URL, urlKind } from './client'
import { t } from './i18n'
import type { Device } from './types'

/** 设备上报的 build 号（Core 记的，比较新旧用）；本机那一行再带上 App 自己的版本号：「0.3.9.73（458143）」，用户在「关于」里看到的是 0.3.9.73，
 *  设备页只剩一串数字会对不上（11-15 sunny）。版本号没有、或和 build 一样、或这行不是本机的，原样用 build */
export function buildText(d: Pick<Device, 'build'>, app?: { version?: string; build?: string } | null): string | null {
  if (!d.build || d.build === 'unknown') return null  // unknown = 端没报（Core 照实记）：不显示版本行，同 0.6.1 之前的样子
  const v = app?.version
  return v && app?.build && String(d.build) === String(app.build) && v !== String(d.build) ? t('{0}（{1}）', v, d.build) : String(d.build)
}

/** 设备详情的「版本」行：没跟上时写明最新是哪一版（Core 的 behind / latest_version）；没报 build 不显示。app：这行是本机时传 appVersion() */
export function versionOf(d: Device, app?: { version?: string; build?: string } | null): string | null {
  const txt = buildText(d, app)
  if (!txt) return null
  const b = behindOf(d)
  return b ? t('{0}，{1}', txt, b) : txt
}

/** 设备列表那一行的落后标记（四端同一句：Android dev_behind_latest_fmt）；跟上了或判断不了为 null */
export function behindOf(d: Pick<Device, 'behind' | 'latest_version'>): string | null {
  if (d.behind !== true) return null
  return d.latest_version ? t('不是最新版（最新是 {0}）', d.latest_version) : t('不是最新版')
}

/** 设置 › 关于：这台设备自己落后时说一句（Android update_behind_fmt 同一句）；iPhone 标准版另说去 TestFlight 更新 */
export function aboutBehind(list: { this_node_id?: string; devices?: Device[] } | null | undefined): string | null {
  const me = list?.devices?.find((x) => x.node_id === list.this_node_id)
  if (!me || me.behind !== true) return null
  const v = me.latest_version
  if (me.platform === 'ios') return v ? t('这台手机还不是最新版，最新是 {0}。打开 TestFlight 就能更新。', v) : t('这台手机还不是最新版。打开 TestFlight 就能更新。')
  if (me.device_family === 'phone' || me.platform === 'android') return v ? t('这台手机还不是最新版，最新是 {0}。', v) : t('这台手机还不是最新版。')
  return v ? t('这台电脑还不是最新版，最新是 {0}。', v) : t('这台电脑还不是最新版。')
}

export const STALE_DAYS = 30
export function splitStale(list: Device[], nowMs: number): { recent: Device[]; stale: Device[] } {
  const cut = nowMs - STALE_DAYS * 864e5
  // 时间换算同 format.toDate（format 引了 DOMPurify，node 单测加载不了）
  const at = (v: Device['last_seen_at']) => (v == null ? null : new Date(typeof v === 'number' && v < 1e12 ? v * 1000 : v))
  const old = (d: Device) => { if (d.online) return false; const a = at(d.last_seen_at); return !!a && !isNaN(+a) && +a < cut }
  return { recent: list.filter((d) => !old(d)), stale: list.filter(old) }
}

/** devices.removed：已移除但还留着数据的设备（devices.list 不列已移除的） */
export type RemovedDevice = { node_id: string; name: string; device_family?: 'phone' | 'computer'; platform?: string; removed_at: number; observations: number; sessions: number }
type Cat = { count: number; samples: string[] }
/** devices.purge_data 不带 confirm 的预览 */
export type PurgePreview = { node_id: string; delete: Record<string, Cat>; keep: Record<string, Cat>; observations_by_source: Record<string, number>; total: number }

const PURGE_DELETE: [string, string][] = [
  ['observations', t('采集到的记录')], ['raw_files', t('截图等原始文件')], ['agent_ingest_files', t('AI 工具会话')], ['memory_items', t('还没整理进记忆的条目')],
  ['history_projects', t('理出来的项目')], ['history_candidates', t('待接的事')], ['goals', t('拉进来的目标')],
]
const PURGE_KEEP: [string, string][] = [
  ['memory_items_mixed', t('也来自别的设备的记忆条目')], ['memory_items_merged', t('已整理进长期记忆的条目')],
  ['memory_claims_listed', t('长期记忆里引用了它的')], ['goals_kept', t('你聊过或有产物的目标')],
]
/** 预览里条数不为 0 的类，按固定顺序；不认识的类（Core 新加的）排在后面、用原名 */
export function purgeRows(pv: PurgePreview, side: 'delete' | 'keep'): { key: string; label: string; count: number; samples: string[] }[] {
  const known = side === 'delete' ? PURGE_DELETE : PURGE_KEEP
  const cats = pv[side] ?? {}
  const keys = [...known.map(([k]) => k).filter((k) => k in cats), ...Object.keys(cats).filter((k) => !known.some(([x]) => x === k))]
  return keys.filter((k) => cats[k]?.count > 0).map((k) => ({ key: k, label: known.find(([x]) => x === k)?.[1] ?? k, count: cats[k].count, samples: cats[k].samples ?? [] }))
}
/** 确认时带上预览的每类条数：预览之后数据变了 Core 回 changed 不删 */
export const purgeExpect = (pv: PurgePreview) => Object.fromEntries(Object.entries(pv.delete).map(([k, v]) => [k, v.count]))

/** 这台设备现在经哪条路连着（launch-plan §7.4「已连接 · 局域网 38 ms」） */
export function viaOf(base: string) {
  const o = (() => { try { return new URL(base).origin } catch { return '' } })()
  if (o === EDGE_CORE_URL) return t('互联网（备用线路）') // 出厂备用入口单独标出来；其余按地址类型，不认具体主机
  switch (urlKind(base)) {
    case 'relay': return t('远程连接')
    case 'tailscale': return 'Tailscale'
    case 'local': return t('本机')
    case 'public': return t('互联网')
    default: return t('局域网')
  }
}
