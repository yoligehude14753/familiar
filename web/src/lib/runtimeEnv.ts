// 运行中心「占着的环境」栏的人话（runs.status 的 envs 字段，Core 开关 runtime.ui 开着才有；术语表第 11 条）。
// 四种东西固定叫：浏览器窗口、后台命令、手机后台屏、朋友的云电脑；不出现「沙箱」「租约」「登记」。
import { t as tr } from './i18n'
import { waitedText } from './goalLoop'

export interface EnvRow {
  rt_id: string | null
  kind: string // browser_window / bg_command / phone_screen / friend_pc
  ref: string | null
  title: string
  by: 'you' | 'schedule' | 'familiar' | null
  since: number | null // 秒
  state: 'using' | 'paused' | 'closing' | 'reclaimed'
  reason?: string | null
  usage: { rss_mb: number | null; procs: number | null } | null
  limits: { ok: boolean | null; why: string[] }
  stoppable: boolean
  run: { kind: string; key: string } | null
}
export interface EnvsStatus { rows: EnvRow[]; kinds: string[]; residue: { count: number; kinds: string[] }; registry: boolean }

const KIND: Record<string, string> = {
  browser_window: tr('浏览器窗口'), bg_command: tr('后台命令'), phone_screen: tr('手机后台屏'), friend_pc: tr('朋友的云电脑'),
}
export const envKind = (kind: string): string => KIND[kind] ?? tr('其他@@env')

/** 现在什么状态：重启后列回来、进程早已回收的窗口不能写「在用」 */
export function envState(r: Pick<EnvRow, 'state' | 'reason'>): string {
  if (r.state === 'reclaimed') return tr('进程已回收，只剩记录')
  if (r.state === 'closing') return tr('正在关')
  if (r.state === 'paused') return r.reason === 'disk_readonly' ? tr('已暂停（磁盘快满了）') : tr('已暂停')
  return tr('在用')
}
/** 谁要的 */
export const envBy = (by: EnvRow['by']): string => (by === 'you' ? tr('你交办的') : by === 'schedule' ? tr('定时任务') : by === 'familiar' ? tr('mili 自己') : '')
/** 开了多久；不知道开始时间返回空 */
export const envSince = (since: number | null, nowMs: number = Date.now()): string => (since ? tr('开了 {0}', waitedText(Math.max(0, nowMs / 1000 - since))) : '')
/** 占多少：采不到写「—」（不写 0） */
export function envUsage(u: EnvRow['usage']): string {
  if (!u || (u.rss_mb == null && u.procs == null)) return tr('占用 —')
  return [u.rss_mb != null ? tr('占内存 {0} MB', Math.round(u.rss_mb)) : '', u.procs != null ? tr('{0} 个进程', u.procs) : ''].filter(Boolean).join(tr('，'))
}
/** 限额写了但没生效要直说；没问题或不知道返回空 */
export const envLimit = (l: EnvRow['limits']): string => (l.ok === false ? tr('限额没生效：{0}', l.why.join(tr('、')) || tr('原因不明')) : '')
/** 一行的补充：谁要的 · 开了多久 · 占多少 · 状态 */
export const envMeta = (r: EnvRow, nowMs?: number): string => [envBy(r.by), envSince(r.since, nowMs), envUsage(r.usage), envState(r)].filter(Boolean).join(' · ')
export const residueLine = (n: number): string => tr('有 {0} 处没人用的临时文件', n)
export const residueDone = (n: number): string => (n ? tr('清理了 {0} 处残留', n) : tr('没有需要清理的'))
