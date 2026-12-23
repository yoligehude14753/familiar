// 顶栏：头像、名字和状态共用一个面板入口。宽屏保留原生窗口的拖动区，窄屏居中。
// 用法：App.tsx 挂 <TopBar onMenu activity />；页面用 usePageMenu(items) 往 ⋯ 里放项（规格 specs/shell.md §5 表，Muse 未取证的页不注册）
// 打开面板时，实时表情跟随大头像，后台的顶栏头像暂停动作。
import { createContext, useContext, useEffect, useRef, useState, useSyncExternalStore, type ReactNode } from 'react'
import { Icon } from './Icon'
import { Menu, type MenuItem } from './ui'
import { SoulAvatar, type TaskCue } from './soul/SoulAvatar'
import { moduleOn, useModules } from '../lib/modules'
import { AgentPanel, type Activity } from './AgentPanel'
import { useIdentity } from '../lib/core'
import { nativeUpdateStore } from '../lib/bridge'
import { t } from '../lib/i18n'
import { useCanHover, useDesktop } from '../lib/hover'
import './companion.css'

export type AvatarSlot = (p: { size: number; live: boolean; onTap: () => void; cue?: TaskCue }) => ReactNode
// 形象与情绪模块关着（docs/design/modules.md）：形象停成静帧（live=false 不订阅 soul.state），点头像照样开面板
const defaultAvatar: AvatarSlot = ({ size, live, cue }) => <SoulAvatar size={size} live={live && moduleOn('soul')} className="avatar" cue={cue} />

/** 页面 ⋯ 菜单注册：页面挂载时登记一个取项函数，卸载时清掉；按钮打开时现取，所以项里的勾选状态总是最新的 */
type Getter = () => (MenuItem | null | false | undefined)[]
type Reg = { set: (g: Getter | null) => void; get: () => Getter | null }
export const PageMenuCtx = createContext<Reg | null>(null)
export function usePageMenu(items: (MenuItem | null | false | undefined)[]) {
  const reg = useContext(PageMenuCtx)
  const latest = useRef(items)
  latest.current = items
  useEffect(() => {
    if (!reg) return
    const g: Getter = () => latest.current
    reg.set(g)
    return () => { if (reg.get() === g) reg.set(null) }
  }, [reg])
}

/** 页面标题注册（只桌面工具栏用）：页面报 { title, sub }，返回工具栏右侧的工具槽（桌面工具栏没挂时为 null，页面就照旧画自己的标题行） */
export type PageHead = { title: string; sub?: string | null }
type HeadReg = { tools: HTMLElement | null; set: (h: PageHead | null) => void }
export const PageHeadCtx = createContext<HeadReg | null>(null)
export function usePageHead(head: PageHead | null): HTMLElement | null {
  const reg = useContext(PageHeadCtx)
  const title = head?.title, sub = head?.sub
  useEffect(() => {
    if (!reg || title == null) return
    reg.set({ title, sub })
    return () => reg.set(null)
  }, [reg?.set, title, sub])
  return reg?.tools ?? null
}

export function TopBar({ avatar = defaultAvatar, activity, needsApproval, onMenu, menu, status = 'idle', background = 0, pending = 0, head, toolsRef }: {
  avatar?: AvatarSlot
  /** 状态面板（F54）用：当前工作状态、后台件数、待批准数 */
  status?: Activity
  background?: number
  pending?: number
  /** 胶囊第二行：活动状态（A:chat-status 提供）；null 不占位。不写连接状态（连接状态在下方横幅） */
  activity?: string | null
  needsApproval?: boolean
  /** 窄屏汉堡：打开侧栏抽屉 */
  onMenu?: () => void
  menu?: Getter | null
  /** 桌面工具栏：页面报的标题（usePageHead），没有就写名字 */
  head?: PageHead | null
  /** 桌面工具栏的工具槽（页面 portal 进来） */
  toolsRef?: (el: HTMLElement | null) => void
}) {
  const id = useIdentity()
  useModules() // 模块表变了重画（形象跟着停 / 恢复）
  const canHover = useCanHover()
  const update = !!useSyncExternalStore(nativeUpdateStore.subscribe, nativeUpdateStore.get)
  const menuLabel = update ? t('打开菜单，有新版本') : t('打开菜单')
  const [panel, setPanel] = useState(false)
  // 外部页面（如「设置 › 主动消息 › 在聊天里调整」）跳回聊天后要打开右侧助手面板：
  // 监听全局事件覆盖 TopBar 已挂载的情况；一次性 sessionStorage 标记覆盖 go('chat') 后 TopBar 才挂载、
  // 80ms 事件先于挂载派发的情况。读到标记立刻清掉，避免下次进聊天又自动弹出。
  useEffect(() => {
    let open = false
    try {
      if (sessionStorage.getItem('pam.open_agent_panel') === '1') {
        sessionStorage.removeItem('pam.open_agent_panel')
        open = true
      }
    } catch { /* 存不上就只靠事件 */ }
    if (open) setPanel(true)
    const onOpen = () => setPanel(true)
    window.addEventListener('pam:open-agent-panel', onOpen)
    return () => window.removeEventListener('pam:open-agent-panel', onOpen)
  }, [])
  // 有事等你批准（状态行、读屏文字已经写着）：头像换成等你处理的脸
  const cue: TaskCue | undefined = needsApproval || status === 'needs_approval' || pending > 0 ? 'waiting' : undefined
  const said = id.name + (activity ? t('，{0}', activity) : '') + (needsApproval ? t('，需要你批准') : '')
  const desk = useDesktop()
  const trigger = useRef<HTMLButtonElement>(null)
  const openPanel = () => {
    // Safari 鼠标按下按钮时不一定聚焦。Dialog 以当前焦点为关闭后的返回目标。
    trigger.current?.focus({ preventScroll: true })
    setPanel(true)
  }
  const line = head?.title ? [id.name, head.sub, activity].filter(Boolean).join(' · ') : activity
  // 改变窗口宽度时保留同一个按钮和弹层，关闭后 Dialog 仍能找到原入口。
  return (
    <header className={'topbar companion-bar' + (desk ? ' desk' : '') + (activity ? ' has-activity' : '')}>
      {!desk && <div className="tb-left">
        {onMenu && <button className="tb-round tb-hamburger" onClick={onMenu} aria-label={menuLabel} title={canHover ? menuLabel : undefined}><Icon name="menu" size={24} />{update && <span className="tb-update-dot" aria-hidden="true" />}</button>}
      </div>}
      <div className="tb-identity">
        <button ref={trigger} type="button" className="tb-who" aria-label={said} aria-haspopup="dialog" aria-expanded={panel} onClick={openPanel}>
          <span className="tb-avatar" aria-hidden="true">{avatar({ size: desk ? 44 : 56, live: !panel, onTap: openPanel, cue })}</span>
          {!desk && <span className="tb-pill" aria-hidden="true">
            <b className="t-card-title ellipsis">{id.name}</b>
            {activity && <span className="t-caption tb-activity ellipsis">{activity}</span>}
          </span>}
        </button>
        {desk && <div className="tb-head">
          {head?.title ? <h1 className="t-card-title ellipsis">{head.title}</h1> : <b className="t-card-title ellipsis" aria-hidden="true">{id.name}</b>}
          {line && <span className="t-caption tb-activity ellipsis" aria-hidden="true">{line}</span>}
        </div>}
      </div>
      <span className="sr-only" aria-live="polite">{activity ?? ''}</span>
      <div className="tb-right">
        {desk && <div className="tb-tools" ref={toolsRef} />}
        {menu && <PageMenuButton get={menu} />}
      </div>
      {panel && <AgentPanel onClose={() => setPanel(false)} activity={status} background={background} pending={pending} />}
    </header>
  )
}

/** ⋯：受控打开，打开时重新取项（页面状态变了也是最新勾选）；没有项就不画按钮（不放空菜单） */
function PageMenuButton({ get }: { get: Getter }) {
  const [open, setOpen] = useState(false)
  const items = get()
  if (!items.some(Boolean)) return null
  return <Menu label={t('更多')} btnClass="tb-round" items={items} open={open} onOpenChange={setOpen} />
}
