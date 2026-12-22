// 清空对话（chat.clear，docs/design/chat-clear.md）：主聊天「更多」里的入口、确认框、撤销提示条（时长同归档的撤销）。
// 用法：const c = useClearChat(store, sid, name); 菜单项 onSelect: c.open；把 c.dialog 渲染出来。
import { useState } from 'react'
import type { ChatStore } from '../lib/chat'
import { clearLines, type ClearPreview } from '../lib/chatClear'
import type { CoreError } from '../lib/client'
import { t as tr } from '../lib/i18n'
import { Dialog, toast } from './ui'

export function useClearChat(store: ChatStore, sid: string, name: string) {
  const [shown, setShown] = useState(false)
  const [preview, setPreview] = useState<ClearPreview | null>(null)
  const [working, setWorking] = useState(false)
  const open = () => {
    setPreview(null); setShown(true)
    store.clearPreview(sid).then(setPreview).catch(() => {})
  }
  const run = async () => {
    setWorking(true)
    try {
      const r = await store.clearChat(sid)
      setShown(false)
      toast(tr('已清空对话'), { action: { label: tr('撤销'), run: () => { if (r.clear_id) store.undoClear(sid, r.clear_id).catch(() => toast(tr('没能撤销，稍后再试'), { tone: 'bad' })) } } })
    } catch (e) {
      toast((e as CoreError)?.code === 'busy' ? tr('正在回复的这一轮没停下来，稍后再清空') : tr('没能清空，稍后再试'), { tone: 'bad' })
    } finally { setWorking(false) }
  }
  const dialog = shown && (
    <Dialog title={tr('清空对话？')} onClose={() => { if (!working) setShown(false) }}>
      <ul className="t-body clear-chat-lines">{clearLines(name, preview).map((x) => <li key={x}>{x}</li>)}</ul>
      <div className="row" style={{ justifyContent: 'flex-end' }}>
        <button className="btn" onClick={() => setShown(false)} disabled={working} data-autofocus>{tr('取消')}</button>
        <button className="btn danger" onClick={run} disabled={working}>{working ? tr('正在清空…') : tr('清空')}</button>
      </div>
    </Dialog>
  )
  return { open, dialog }
}
