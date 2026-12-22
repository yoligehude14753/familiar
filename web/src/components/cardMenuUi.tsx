// 卡「…」菜单的两个共用件（lib/cardMenu 是规则，这里是界面）：
//  · CardMenuCtx：气泡外壳（MessageShell）把「打开我这份菜单」递给里面的 CardFrame，卡上那个常显的「…」点开的就是右键 / 长按的同一个菜单；
//  · useMenuRunner：点菜单项的唯一执行处——有 confirm 先弹 Core 给的确认框，确认后只调 call（callMenuItem），不改本地状态；失败说一句话，收起等 Core 事件。
import { createContext, useState, type ReactNode } from 'react'
import { useCore } from '../lib/core'
import { callMenuItem, menuError, menuGone, type CardMenuItem } from '../lib/cardMenu'
import { t } from '../lib/i18n'
import { Dialog, toast } from './ui'

/** MessageShell 提供：把菜单开在这个元素旁（卡上的「…」点它）。没有这一层的卡（审批卡、手机卡、列表条目）由 CardFrame 自己开 */
export const CardMenuCtx = createContext<{ open: (el: HTMLElement) => void } | null>(null)

/** callMenuItem 要的那个 client（只用到 request） */
type MenuCaller = Parameters<typeof callMenuItem>[0]

/** 「这一项已经做过」那一句（mute 点过之后菜单里写它，不再是按钮） */
export const muteDoneNote = () => t('好，这类事我以后不管了。想恢复，到设置里的主动消息。')

/** 确认之后唯一要做的事：只调这一项的 call（callMenuItem 是删除 / 不再提醒共用的真源），调用方给了 onResult 才把回包交出去 —— 没有也必须调。
 *  不能写成 `onResult?.(item, await callMenuItem(c, item))`：可选调用在 onResult 是 undefined 时**短路掉整个参数求值**，
 *  call 根本不会发（卡片自开菜单那条支路没有 onResult，于是「确认后什么都没发生」——RC 缺陷 S-CARDFRAME）。 */
export async function commitMenuItem(c: MenuCaller, item: CardMenuItem, onResult?: (item: CardMenuItem, res: unknown) => void): Promise<void> {
  const res = await callMenuItem(c, item)
  onResult?.(item, res)
}

/** 点菜单项：返回 run（点了调它）和 dialog（要放进树里的确认框）。onResult 拿到 call 的回包（比如主动卡 act 回的最新一项），仍不是「先收起」。 */
export function useMenuRunner(onResult?: (item: CardMenuItem, res: unknown) => void): { run: (item: CardMenuItem) => void; dialog: ReactNode; busy: boolean } {
  const c = useCore()
  const [asking, setAsking] = useState<CardMenuItem | null>(null)
  const [busy, setBusy] = useState(false)
  const exec = async (item: CardMenuItem) => {
    setBusy(true)
    try { await commitMenuItem(c, item, onResult) }
    catch (e: any) { if (!menuGone(e?.code)) toast(menuError(item, e?.code), { tone: 'bad' }) }
    finally { setBusy(false); setAsking(null) }
  }
  const run = (item: CardMenuItem) => {
    if (busy || item.done) return
    if (item.confirm) setAsking(item); else void exec(item)
  }
  const dialog = asking && (
    <Dialog title={asking.confirm!.title} onClose={() => setAsking(null)}>
      <p className="t-body">{asking.confirm!.body}</p>
      <div className="row" style={{ justifyContent: 'flex-end' }}>
        <button className="btn" onClick={() => setAsking(null)}>{t('取消')}</button>
        <button className={`btn ${asking.danger ? 'danger' : 'primary'}`} disabled={busy} onClick={() => { void exec(asking) }}>{asking.label}</button>
      </div>
    </Dialog>
  )
  return { run, dialog, busy }
}
