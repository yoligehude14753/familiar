// 浏览器任务卡上的「选文件」一段（N11）：Familiar 操作时网页弹出文件选择框，专家调 ask_files 后记录里带 card。
// 说明、每个选项、不传的字全部来自 card（lib/fileCard.ts viewOf），这个文件里没有任何固定文字；没有 label 的选项不画。
// 产物 / 传过的文件：browser_task.file_candidates 出列表，选好调 browser.set_upload_files；本设备：弹系统文件选择，分块续传（lib/browserUpload.ts）后同样调它；
// 不传：带空 files。Core 把这次点击交主模型，文件由主模型交给网页，选好后记录里的 file_chooser 变 null、这一段随之收起。
import { useEffect, useRef, useState } from 'react'
import { locale } from '../lib/i18n'
import { useCore } from '../lib/core'
import { Icon } from './Icon'
import type { BrowserTaskRecord } from '../lib/types'
import { cancelUploads, newUp, runUploads, type UpState } from '../lib/browserUpload'
import { candidates, failNote, fileOf, sendPick, tooLargeNote, uploadFailNote, viewOf, type Candidate, type FileSource, type PickFile } from '../lib/fileCard'
import { toast } from './ui'
import { fmtSize } from './FileCard'

type Listing = { source: 'artifact' | 'upload'; items: Candidate[]; next: string | null; picked: Candidate[]; loading: boolean }

export function BrowserFileCard({ bt }: { bt: BrowserTaskRecord }) {
  const c = useCore()
  const v = viewOf(bt.file_chooser)
  const id = bt.browser_task_id
  const [list, setList] = useState<Listing | null>(null)
  const [busy, setBusy] = useState(false)
  const [up, setUp] = useState<UpState | null>(null)
  const dev = useRef<HTMLInputElement>(null)
  const upRef = useRef<UpState | null>(null)
  upRef.current = up
  const upAbort = useRef<AbortController | null>(null)
  const stopUp = (ids?: (string | undefined)[]) => {
    upAbort.current?.abort(); upAbort.current = null
    if (ids?.length) void cancelUploads(c, ids)
  }
  useEffect(() => {
    if (!v) { stopUp(upRef.current?.ids); setList(null); setUp(null); setBusy(false) }
    return undefined
  }, [!v]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => () => { upAbort.current?.abort(); if (upRef.current?.ids.length) void cancelUploads(c, upRef.current.ids) }, [c])
  if (!v) return null

  const submit = async (source: FileSource | null, files: PickFile[]) => {
    setBusy(true)
    try { await sendPick(c, id, source, files); setList(null) } catch { toast(failNote(), { tone: 'bad' }) } finally { setBusy(false) }
  }
  const load = async (source: 'artifact' | 'upload', cursor?: string | null, keep: Candidate[] = []) => {
    setList((x) => ({ source, items: cursor && x?.source === source ? x.items : [], next: null, picked: keep, loading: true }))
    try {
      const r = await candidates(c, id, source, cursor)
      setList((x) => (x && x.source === source ? { ...x, items: [...(cursor ? x.items : []), ...r.items], next: r.next_cursor, loading: false } : x))
    } catch { setList(null); toast(failNote(), { tone: 'bad' }) }
  }
  const sendDevice = async (st: UpState) => {
    setBusy(true)
    upAbort.current?.abort()
    const ac = new AbortController()
    upAbort.current = ac
    const r = await runUploads(c, st, setUp, { sessionId: bt.session_id, signal: ac.signal })
    if (upAbort.current === ac) upAbort.current = null
    if (r === 'cancelled') { setBusy(false); return }
    if (r !== 'ok') { setBusy(false); return toast(r === 'too_large' ? tooLargeNote() : uploadFailNote(), { tone: 'bad' }) }
    setBusy(false)
    if (ac.signal.aborted) return
    await submit('device', st.done.map((file_id) => ({ kind: 'upload' as const, file_id: file_id! })))
    setUp(null)
  }
  const choose = (source: FileSource) => {
    if (busy) return
    if (source === 'device') return up?.failed ? sendDevice(up) : dev.current?.click()
    if (list?.source === source) return setList(null)
    load(source)
  }
  const toggle = (it: Candidate) => {
    if (!list || busy) return
    if (!v.multiple) return submit(list.source, [fileOf(it)])
    setList({ ...list, picked: list.picked.some((p) => p.id === it.id) ? list.picked.filter((p) => p.id !== it.id) : [...list.picked, it] })
  }
  const stop = { onClick: (e: React.MouseEvent) => e.stopPropagation(), onKeyDown: (e: React.KeyboardEvent) => e.stopPropagation() }
  const label = (s: FileSource) => v.options.find((o) => o.source === s)?.label

  return (
    <div className="bt-filecard" data-file-card {...stop}>
      <div className="bt-filecard-text">{v.text}</div>
      <input ref={dev} type="file" hidden multiple={v.multiple} accept={v.accept || undefined}
        onChange={(ev) => { const l = Array.from(ev.currentTarget.files || []); ev.currentTarget.value = ''; if (l.length) sendDevice(newUp(l)) }} />
      <div className="bt-filecard-actions">
        {v.options.map((o) => <button key={o.source} className={`btn sm ${list?.source === o.source ? 'primary' : ''}`} disabled={busy && !up?.failed} onClick={() => choose(o.source)}>{o.label}</button>)}
        {v.cancel && <button className="btn sm" disabled={busy && !up?.failed} onClick={() => { if (up) stopUp(up.ids); setUp(null); submit(null, []) }}>{v.cancel.label}</button>}
      </div>
      {up && !up.failed && <progress className="bt-filecard-progress" value={up.progress} max={1} />}
      {list && (
        <div className="bt-filecard-list" role="listbox" aria-multiselectable={v.multiple}>
          {list.items.map((it) => (
            <button key={it.id} className="bt-filecard-row" role="option" aria-selected={list.picked.some((p) => p.id === it.id)} disabled={busy} onClick={() => toggle(it)}>
              <span className="bt-filecard-name">{it.name}</span>
              <span className="bt-filecard-meta">{[fmtSize(it.size), new Date(it.updated_ms).toLocaleString(locale)].filter(Boolean).join(' · ')}</span>
            </button>
          ))}
          {list.next && <button className="btn sm" disabled={list.loading} aria-label={label(list.source)} title={label(list.source)} onClick={() => load(list.source, list.next, list.picked)}><Icon name="more" /></button>}
          {v.multiple && list.picked.length > 0 && <button className="btn sm primary" disabled={busy} onClick={() => submit(list.source, list.picked.map(fileOf))}>{label(list.source)}</button>}
        </div>
      )}
    </div>
  )
}
