// 浏览器任务（specs/browser-ui.md）：状态文案表、按钮显示条件、缩略图、聊天里的任务卡（BU-01…BU-08）、运行中横幅（BU-21）、computer.context 订阅
// 用法：<BrowserTaskCard bt={record} />；<BrowserBanner same={...} />；useComputer() 拿全部任务（自动 computer.subscribe + computer.updated 整份替换）
import { useEffect, useRef, useState } from 'react'
import { go, useConn, useCore, useEvents } from '../lib/core'
import type { BrowserTaskRecord } from '../lib/types'
import { Icon } from './Icon'
import { BrowserFileCard } from './BrowserFileCard'
import { toast } from './ui'
import { t } from '../lib/i18n'
import { canTakeover } from '../lib/browserView'
import { useTicketSrc } from '../lib/client'

export { canTakeover }

/** 显示态 → 文案（§3）；working 只在列表 caption 用 */
export const BROWSER_STATUS: Record<string, string> = {
  queued: t('排队中'), starting: t('正在启动'), working: t('进行中@@browser'), waiting: t('等你处理@@browser'), needs_you: t('等你处理@@browser'),
  paused: t('已暂停@@browser'), completed: t('已完成'), failed: t('失败'), stopped: t('已停止'),
}
const ACTIVE = new Set(['queued', 'starting', 'working', 'waiting', 'needs_you', 'paused'])
const BANNER = new Set(['working', 'waiting', 'needs_you', 'paused'])

export const ds = (bt: BrowserTaskRecord) => bt.display_status || ''
export const isUserWindow = (bt: BrowserTaskRecord) => bt.owner_kind === 'user'
/** 第二行：当前动作，没有就任务标题，再没有就“正在准备…” */
export const activityOf = (bt: BrowserTaskRecord) => bt.activity_title || bt.title || t('正在准备…')
/** 状态 caption：working 不显示（动作本身就是进行时）；手动窗口不显示；认不出的不显示；浏览器还在下载时不写「失败」 */
export const captionOf = (bt: BrowserTaskRecord, withWorking = false) =>
  isUserWindow(bt) || (!withWorking && ds(bt) === 'working') ? ''
    : ds(bt) === 'failed' && bt.unavailable?.kind === 'preparing' ? t('正在准备@@browser') : BROWSER_STATUS[ds(bt)] || ''
export const canHandBack = (bt: BrowserTaskRecord) => bt.control_owner === 'user' && !!bt.takeover_id
export const canStop = (bt: BrowserTaskRecord) => !isUserWindow(bt) && ACTIVE.has(ds(bt))
/** 关闭浏览器 / 从列表移除：手动窗口或已结束的任务；窗口已关（preview_available=false）时文案是「从列表移除」，同样调 end_and_release */
export const canCloseBrowser = (bt: BrowserTaskRecord) => isUserWindow(bt) || !ACTIVE.has(ds(bt))
export const closeLabel = (bt: BrowserTaskRecord) => (bt.preview_available ? t('关闭浏览器') : t('从列表移除'))
export const needsYou = (bt: BrowserTaskRecord) => ds(bt) === 'waiting' || ds(bt) === 'needs_you'
export const valid = (bt: any): bt is BrowserTaskRecord => !!(bt && bt.browser_task_id && bt.title && bt.session_id)

/** 打开查看器（push 一条历史；返回键回到打开它的地方：聊天或列表页） */
export function openViewer(id: string, takeover = false) { go('browser', { task: id, takeover: takeover ? '1' : undefined, from: 'app' }) }

export function Thumb({ bt, className = 'thumb' }: { bt: BrowserTaskRecord; className?: string }) {
  const c = useCore()
  const shot = bt.latest_screenshot?.url
  // Relative screenshots need a short-lived ticket URL in native mode (httpUrl is tokenless there).
  const ticket = useTicketSrc(c, shot && !/^https?:/.test(shot) ? shot : '')
  const src = shot ? (/^https?:/.test(shot) ? shot : ticket) : ''
  return <span className={className}>{src ? <img src={src} alt="" /> : <Icon name="globe" />}</span>
}

/** 窗口用不了时的原因和建议（record.unavailable）：卡片、列表、查看器共用 */
export function UnavailableNote({ bt }: { bt: BrowserTaskRecord }) {
  const u = bt.unavailable
  if (!u?.message) return null
  return (
    <div className="bt-unavail" role="status" data-reason={u.reason}>
      <div className="bt-unavail-msg">{u.message}{u.cause ? t('（{0}）', u.cause) : ''}</div>
      {u.hint && <div className="bt-unavail-hint">{u.hint}</div>}
    </div>
  )
}

/** 停止任务：先按 Muse 本地补丁成 stopped，失败回滚 */
export async function stopTask(c: ReturnType<typeof useCore>, bt: BrowserTaskRecord, patch: (r: BrowserTaskRecord) => void) {
  const prev = bt
  patch({ ...bt, display_status: 'stopped', status: 'stopped', preview_available: false })
  try { await c.request('browser_task.stop', { browser_task_id: bt.browser_task_id }); toast(t('已停止任务'), { tone: 'ok' }) }
  catch { patch(prev); toast(t('没能完成，请稍后再试'), { tone: 'bad' }) }
}

export async function closeBrowser(c: ReturnType<typeof useCore>, bt: BrowserTaskRecord) {
  await c.request('browser_task.end_and_release', { browser_task_id: bt.browser_task_id }, 120_000)
}

export async function handBack(c: ReturnType<typeof useCore>, bt: BrowserTaskRecord) {
  const r = await c.request<{ lease?: { control_owner?: string } }>('browser_task.release', { browser_task_id: bt.browser_task_id, takeover_id: bt.takeover_id }).catch(() => null)
  if (r?.lease?.control_owner !== 'agent') toast(t('没能交还控制权'), { tone: 'bad' })
}

/** 切到某个 tab（查看器 tab 条）：成功后用返回的 task 补丁本地记录 */
export async function tabSelect(c: ReturnType<typeof useCore>, id: string, tab: string, patch: (r: BrowserTaskRecord) => void) {
  try {
    const r = await c.request<{ task: BrowserTaskRecord; tabs: BrowserTaskRecord['tabs'] }>('browser_task.tab_select', { browser_task_id: id, tab })
    if (r.task) patch(r.task); else if (r.tabs) patch({ browser_task_id: id, tabs: r.tabs } as BrowserTaskRecord)
  } catch { toast(t('没能完成，请稍后再试'), { tone: 'bad' }) }
}
/** 关掉某个 tab：成功后用返回的 task 补丁；最后一个 tab 关掉后运行时会另开一个空 tab */
export async function tabClose(c: ReturnType<typeof useCore>, id: string, tab: string, patch: (r: BrowserTaskRecord) => void) {
  try {
    const r = await c.request<{ task: BrowserTaskRecord; tabs: BrowserTaskRecord['tabs'] }>('browser_task.tab_close', { browser_task_id: id, tab })
    if (r.task) patch(r.task); else if (r.tabs) patch({ browser_task_id: id, tabs: r.tabs } as BrowserTaskRecord)
  } catch { toast(t('没能完成，请稍后再试'), { tone: 'bad' }) }
}

/** 聊天流里的浏览器任务卡（BU-01）：缩略图 +「浏览器」+ 当前动作 + 状态；右侧「接管」「停止任务」；整卡点击 = 只看 */
export function BrowserTaskCard({ bt: initial }: { bt: BrowserTaskRecord }) {
  const c = useCore()
  const [bt, setBt] = useState(initial)
  const [busy, setBusy] = useState(false)
  useEffect(() => setBt(initial), [initial])
  // 专家出了选文件卡：让这张任务卡进入视野（和「等你处理」同一种表现，不另造提示）
  useEvents(['browser.file_chooser'], (e) => {
    if ((e.payload as any)?.browser_task_id === initial.browser_task_id) document.querySelector(`[data-browser-task="${CSS.escape(initial.browser_task_id)}"]`)?.scrollIntoView({ block: 'nearest' })
  })
  if (!valid(bt)) return null
  const id = bt.browser_task_id
  const cap = captionOf(bt)
  // 没有实时画面也没有截图（排队、准备中，或停止后还没截过图）时没有可看的，整卡不作按钮，和 Android 不给「打开浏览器」一致
  const openable = !!(bt.preview_available || bt.latest_screenshot)
  const open = () => { if (openable) openViewer(id) }
  const stop = (e: React.MouseEvent) => { e.stopPropagation(); setBusy(true); stopTask(c, bt, setBt).finally(() => setBusy(false)) }
  const take = (e: React.MouseEvent) => { e.stopPropagation(); openViewer(id, true) }
  const back = (e: React.MouseEvent) => { e.stopPropagation(); setBusy(true); handBack(c, bt).finally(() => setBusy(false)) }
  return (
    <div className={`pcard sq browser-task ${openable ? '' : 'static'}`} data-browser-task={id} {...(openable ? { role: 'button', tabIndex: 0, onClick: open,
      onKeyDown: (e: React.KeyboardEvent) => { if (e.target === e.currentTarget && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); open() } } } : {})}>
      <Thumb bt={bt} />
      <span className="grow" style={{ minWidth: 0 }}>
        <div className="bt-kind">{t('浏览器')}</div>
        <div className="bt-act">{activityOf(bt)}</div>
        {cap && <div className="bt-cap">{cap}</div>}
        <UnavailableNote bt={bt} />
        <BrowserFileCard bt={bt} />
      </span>
      {canHandBack(bt) && <button className="btn sm" disabled={busy} onClick={back}>{t('交还给 mili')}</button>}
      {canTakeover(bt) && <button className={`btn sm ${needsYou(bt) ? 'primary' : ''}`} disabled={busy} onClick={take}>{t('我来操作')}</button>}
      {canStop(bt) && <button className="btn sm danger" disabled={busy} aria-label={t('停止任务')} onClick={stop}>{t('停止任务')}</button>}
    </div>
  )
}

/** 全部浏览器任务：进页 computer.subscribe + computer.context，之后 computer.updated 整份替换；按 updated_at_ms 倒序 */
export function useComputer() {
  const c = useCore()
  const conn = useConn()
  const [tasks, setTasks] = useState<BrowserTaskRecord[] | null>(null)
  const [failed, setFailed] = useState(false)
  const [attempt, setAttempt] = useState(0)
  const revision = useRef(0)
  const [vnc, setVnc] = useState(true)  // 本机能不能出实时画面（computer.context.vnc_available），不能时不给「新浏览器」
  const online = conn.state === 'connected' || conn.state === 'local'
  const sort = (l: BrowserTaskRecord[]) => [...l].filter(valid).sort((a, b) => (b.updated_at_ms || 0) - (a.updated_at_ms || 0))
  useEffect(() => {
    if (!online) return
    // computer.updated 是完整快照。晚到的首次请求不能覆盖较新的窗口列表。
    const request = ++revision.current
    setFailed(false)
    // 订阅失败不挡界面（下面照常轮询状态），但留一行 warn 以便排障：以前这里是空 catch，吞错棘轮计数只增不减
    c.request('computer.subscribe').catch((e) => console.warn('[pam] computer.subscribe failed, switching to polling:', e))
    c.request<{ tasks: BrowserTaskRecord[]; vnc_available?: boolean }>('computer.context').then((r) => {
      if (request !== revision.current) return
      setTasks(sort(r.tasks || [])); setVnc(r.vnc_available !== false)
    }).catch(() => { if (request === revision.current) setFailed(true) })
    return () => { revision.current++ }
  }, [c, online, attempt])
  useEvents(['computer.updated'], (e) => {
    const p = e.payload as { tasks?: BrowserTaskRecord[]; vnc_available?: boolean }
    if (Array.isArray(p?.tasks)) { revision.current++; setFailed(false); setTasks(sort(p.tasks)) }
    if (typeof p?.vnc_available === 'boolean') setVnc(p.vnc_available)
  })
  return { tasks, setTasks, vnc, failed, retry: () => setAttempt((n) => n + 1) }
}

/** 运行中横幅（BU-21）：当前会话有进行中、可看的任务，且它的卡片不在可视区时显示 */
/** same：这个任务是不是当前会话的（主聊天 id 在 Core 侧是 main，前端有占位键，由调用方归一化） */
export function BrowserBanner({ same }: { same: (sessionId: string) => boolean }) {
  const { tasks } = useComputer()
  const [hidden, setHidden] = useState<Set<string>>(new Set())
  const list = (tasks || []).filter((bt) => same(bt.session_id) && bt.preview_available && BANNER.has(ds(bt)))
  const key = list.map((b) => b.browser_task_id).join(',')
  useEffect(() => {
    if (!key) return
    const tick = () => {
      const out = new Set<string>()
      for (const id of key.split(',')) {
        const el = document.querySelector(`[data-browser-task="${CSS.escape(id)}"]`)
        const r = el?.getBoundingClientRect()
        if (!r || r.bottom < 60 || r.top > window.innerHeight) out.add(id)
      }
      setHidden((p) => (p.size === out.size && [...out].every((x) => p.has(x)) ? p : out))
    }
    tick()
    const iv = window.setInterval(tick, 800)
    return () => window.clearInterval(iv)
  }, [key])
  const show = list.filter((b) => hidden.has(b.browser_task_id))
  if (!show.length) return null
  if (list.length > 1) return (
    <button type="button" className="browser-banner" onClick={() => go('browser', { from: 'app' })}><Icon name="globe" size={16} /><span className="grow">{t('{0} 个浏览器任务进行中', list.length)}</span><Icon name="chev" size={14} /></button>
  )
  const bt = show[0]
  const need = needsYou(bt)
  return (
    <button type="button" className={`browser-banner ${need ? 'need' : ''}`} onClick={() => openViewer(bt.browser_task_id)}>
      <Icon name="globe" size={16} /><span className="grow">{need ? t('浏览器需要你处理') : t('浏览器 · {0}', activityOf(bt))}</span><Icon name="chev" size={14} />
    </button>
  )
}
