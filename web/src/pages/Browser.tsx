// 浏览器页（specs/browser-ui.md）：#/browser = 多窗口列表（BU-18），下面是云电脑上的「项目与网页」（components/CloudProjects，MVP T7-8）；#/browser?task=<id>[&takeover=1] = 查看器（BU-16，内嵌 Core vnc 页 embed=1）
// 查看器：进页 browser_task.present，尺寸变化 browser_task.viewer（节流 1 s），离开一律 browser_task.close；接管 / 交还经 postMessage 交给 vnc 页
// 返回：回到应用内的来源页（聊天 / 列表 / 设置）；深链没有应用内历史时，查看器回列表页、列表页回主要聊天
import { useEffect, useRef, useState } from 'react'
import { useCore, useRoute } from '../lib/core'
import { router } from '../lib/router'
import type { BrowserTaskRecord } from '../lib/types'
import { Icon } from '../components/Icon'
import { Loading, Menu, toast } from '../components/ui'
import { activityOf, canCloseBrowser, canStop, canTakeover, captionOf, closeBrowser, closeLabel, needsYou, openViewer, stopTask, tabSelect, tabClose, Thumb, UnavailableNote, useComputer } from '../components/Browser'
import type { CoreError } from '../lib/client'
import { lang, t } from '../lib/i18n'
import { cancelUploads, newUp, runUploads, type UpState } from '../lib/browserUpload'
import { copyNow } from '../lib/clipboard'
import { hasWsTunnel, openTunnelWs } from '../lib/tunnel'
import { connNote } from '../lib/browserView'
import { CloudProjectsSection } from '../components/CloudProjects'
import './browser.css'

export function Browser() {
  const { q } = useRoute()
  const task = q.get('task')
  return task ? <Viewer key={task} id={task} takeover={q.get('takeover') === '1'} back={() => router.back({ page: 'browser' })} />
    : <BrowserList back={() => router.back({ page: 'chat' })} />
}

function rowMenu(c: ReturnType<typeof useCore>, bt: BrowserTaskRecord, patch: (r: BrowserTaskRecord) => void, after?: () => void) {
  return [
    canStop(bt) && { label: t('停止任务'), danger: true, onSelect: () => { stopTask(c, bt, patch) } },
    canCloseBrowser(bt) && { label: closeLabel(bt), danger: true, onSelect: () => {
      const origin = router.getLocation()
      closeBrowser(c, bt).then(() => { if (router.getLocation() === origin) after?.() }).catch(() => toast(t('没能完成，请稍后再试'), { tone: 'bad' }))
    } },
  ]
}

function BrowserList({ back }: { back: () => void }) {
  const c = useCore()
  const { tasks, setTasks, vnc, failed, retry } = useComputer()
  const [busy, setBusy] = useState(false)
  const patch = (r: BrowserTaskRecord) => setTasks((l) => (l || []).map((x) => (x.browser_task_id === r.browser_task_id ? r : x)))
  const drop = (id: string) => setTasks((l) => (l || []).filter((x) => x.browser_task_id !== id))
  const lease = async () => {
    const origin = router.getLocation()
    setBusy(true)
    try {
      const r = await c.request<BrowserTaskRecord>('browser.lease', {}, 120_000)
      if (router.getLocation() === origin) openViewer(r.browser_task_id, true)
    }
    catch (e) {  // 云电脑没起来：Core 的 message 里有原因和该怎么办，照原样给用户看
      const ce = e as CoreError
      toast(ce?.code === 'browser_unavailable' && ce.raw ? ce.raw : t('没能完成，请稍后再试'), { tone: 'bad' })
    } finally { setBusy(false) }
  }
  // 没有实时画面（macOS / headless）时手动窗口拿不到控制权，不给「新浏览器」（BU-12）
  const newBtn = !vnc ? null : <button className="btn primary browser-new" aria-label={busy ? t('正在启动') : t('新浏览器')} title={busy ? t('正在启动') : t('新浏览器')} aria-busy={busy} disabled={busy} onClick={lease}>{busy ? <span className="spin xs" aria-hidden /> : <Icon name="plus" size={16} />}<span className="browser-new-label">{t('新浏览器')}</span></button>
  return (
    <div className="page-inner browser-page">
      <div className="content-col">
      <div className="cn-head">
        <button className="set-back" onClick={back} aria-label={t('返回')} title={t('返回')}><Icon name="back" /></button>
        <h1 className="t-card-title">{t('浏览器')}</h1>{(tasks && tasks.length > 0 && newBtn) || <span aria-hidden />}
      </div>
      {failed && <div role="alert" className="cp-state"><span>{t('加载失败')}</span><button className="btn" onClick={retry}>{t('重试@@加载')}</button></div>}
      {tasks == null ? (failed ? null : <Loading />) : tasks.length === 0 ? (
        <div className="browser-empty">
          <div className="t-card-title">{t('现在没有在用的浏览器。')}</div>
          {newBtn && <div>{newBtn}</div>}
        </div>
      ) : (
        <div className="browser-rows">
          {tasks.map((bt) => {
            const cap = [bt.current_site?.domain, captionOf(bt, true)].filter(Boolean).join(' · ')
            const items = rowMenu(c, bt, patch, () => drop(bt.browser_task_id))
            return (
              <div key={bt.browser_task_id} className={`browser-row ${bt.preview_available ? '' : 'dim'}`}>
                <button type="button" className="browser-row-main" onClick={() => openViewer(bt.browser_task_id)}>
                  <Thumb bt={bt} />
                  <span className="grow" style={{ minWidth: 0 }}>
                    <div className="bt-kind">{bt.title}</div>
                    <div className="bt-act">{activityOf(bt)}</div>
                    {cap && <div className="bt-cap">{cap}</div>}
                    <UnavailableNote bt={bt} />
                  </span>
                </button>
                {items.some(Boolean) && <Menu label={t('「{0}」的更多操作', bt.title || t('浏览器'))} items={items} />}
              </div>
            )
          })}
        </div>
      )}
      <CloudProjectsSection />
      </div>
    </div>
  )
}

type HostMsg = { conn?: string; reason?: string; control_owner?: string; display_status?: string; title?: string; domain?: string; live?: boolean; takeover_allowed?: boolean; preview_available?: boolean; ended?: boolean; notice?: string }
const NOTICE: Record<string, [string, 'ok' | 'bad' | undefined]> = {
  takeoverOk: [t('你在控制这个浏览器'), 'ok'], releaseFail: [t('没能交还控制权'), 'bad'], conflict: [t('别处正在控制这个浏览器'), 'bad'],
  lost: [t('控制时间已到，已交还给 mili'), undefined], error: [t('没能完成，请稍后再试'), 'bad'],
  pasted: [t('已粘贴到云端'), 'ok'], pasteFail: [t('没能粘贴到云端'), 'bad'], copyEmpty: [t('云端剪贴板是空的'), undefined], copyFail: [t('没能从云端复制'), 'bad'],
}

/** 查看器 tab 条（specs/browser-ui.md §1-8 一个窗口可多 tab）：横向排列，点切、× 关。只在窗口有 tab 时显示 */
function TabBar({ bt, c, patch, busy, setBusy }: { bt: BrowserTaskRecord; c: ReturnType<typeof useCore>; patch: (r: BrowserTaskRecord) => void; busy: boolean; setBusy: (b: boolean) => void }) {
  const tabs = bt.tabs || []
  const bar = useRef<HTMLDivElement>(null)
  const activeTab = tabs.find((x) => x.active)?.tab
  useEffect(() => {
    bar.current?.querySelector('.bv-tab.on')?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  }, [activeTab])
  if (tabs.length === 0) return null
  const labelOf = (tb: { title?: string; url?: string }) => {
    if (tb.title) return tb.title
    if (tb.url) { try { return new URL(tb.url).hostname.replace(/^www\./, '') || t('新标签页') } catch { return tb.url } }
    return t('新标签页')
  }
  const sel = (tab: string) => { if (busy || tab === activeTab) return; setBusy(true); tabSelect(c, bt.browser_task_id, tab, patch).finally(() => setBusy(false)) }
  const focusTab = (index: number) => bar.current?.querySelectorAll<HTMLButtonElement>('.bv-tab-title')[(index + tabs.length) % tabs.length]?.focus()
  const close = (index: number) => {
    if (busy) return
    // 关闭后把键盘焦点留在同一工具栏，不强制切换到相邻窗口。
    focusTab(index === tabs.length - 1 && index > 0 ? index - 1 : index + 1)
    setBusy(true)
    tabClose(c, bt.browser_task_id, tabs[index].tab, patch).finally(() => setBusy(false))
  }
  return (
    <div className="bv-tabs" role="group" aria-label={t('浏览器')} aria-busy={busy} ref={bar}>
      {tabs.map((tb, i) => (
        <div key={tb.tab} className={`bv-tab ${tb.active ? 'on' : ''}`}>
          <button className="bv-tab-title" title={labelOf(tb)} aria-pressed={!!tb.active} aria-disabled={busy} onClick={() => sel(tb.tab)}
            onKeyDown={(e) => {
              const index = e.key === 'ArrowRight' ? i + 1 : e.key === 'ArrowLeft' ? i - 1
                : e.key === 'Home' ? 0 : e.key === 'End' ? tabs.length - 1 : null
              if (index !== null) { e.preventDefault(); focusTab(index) }
            }}>{labelOf(tb)}</button>
          <button className="bv-tab-x" aria-label={`${t('关闭标签页')} · ${labelOf(tb)}`} disabled={busy} onClick={() => close(i)}><Icon name="close" size={16} /></button>
        </div>
      ))}
    </div>
  )
}

function Viewer({ id, takeover, back }: { id: string; takeover: boolean; back: () => void }) {
  const c = useCore()
  const { tasks, setTasks } = useComputer()
  const [m, setM] = useState<HostMsg>({ conn: 'connecting' })
  const [tabBusy, setTabBusy] = useState(false)
  const frame = useRef<HTMLIFrameElement>(null)
  const box = useRef<HTMLDivElement>(null)
  const rec = tasks?.find((x) => x.browser_task_id === id)
  // host=：告诉 vnc 页宿主的 origin（Core 地址和前端页面不同源时，消息才不会被丢掉）
  // tunnel=1：经中继连着时，vnc 页的两条 WebSocket（RPC、画面）交给本页走 Noise 隧道（中继不转普通 WS；HTTP 部分 Service Worker 本来就转进隧道）
  // B8：令牌走 `#fragment`（httpUrl 默认就是），不进查询串——noVNC 页自己 `location.hash` 取（browser/vnc.html 已是 hash 优先），
  // 片段不会被发给服务端，也不会进 Referer / 历史记录 / 代理日志。
  const [src] = useState(() => {
    const path = `/v1/browser/vnc?task=${encodeURIComponent(id)}&embed=1&lang=${lang}${takeover ? '&takeover=1' : ''}${c.viaRelay() && hasWsTunnel() ? '&tunnel=1' : ''}&host=${encodeURIComponent(location.origin)}`
    const token = c.session?.access_token
    // 原生壳的 httpUrl 不带长期令牌（不走浏览器同源 / 服务端注入）；noVNC 页自己从 #fragment 读令牌（LAN 直连鉴权用）
    return c.httpUrl(token ? `${path}#access_token=${encodeURIComponent(token)}` : path)
  })
  const origin = new URL(src).origin

  useEffect(() => {
    const on = (ev: MessageEvent) => {
      if (ev.origin !== origin || ev.source !== frame.current?.contentWindow) return
      if (ev.data?.type === 'pam-browser-ws' && ev.ports[0]) { openTunnelWs(ev.ports[0], ev.data); return }
      if (ev.data?.type !== 'pam-browser') return
      const { notice, clipboard_write, written, ...rest } = ev.data as HostMsg & { type: string; clipboard_write?: string; written?: boolean }
      if (typeof clipboard_write === 'string') {  // 云端复制的文字：vnc 页自己写不了（http 局域网、WKWebView）时这里写进设备剪贴板
        if (written) toast(t('已复制到本机'), { tone: 'ok' })
        else copyNow(clipboard_write).then(() => toast(t('已复制到本机'), { tone: 'ok' }), () => toast(t('没能从云端复制'), { tone: 'bad' }))
        return
      }
      setM(rest)
      if (notice && NOTICE[notice]) toast(NOTICE[notice][0], { tone: NOTICE[notice][1] })
    }
    window.addEventListener('message', on)
    return () => window.removeEventListener('message', on)
  }, [origin])

  // present / viewer / close（BU-15、BU-16）
  useEffect(() => {
    const size = () => ({ width: box.current?.clientWidth || innerWidth, height: box.current?.clientHeight || innerHeight })
    c.request('browser_task.present', { browser_task_id: id, viewer: size() }).catch(() => {})
    let last = 0, timer = 0
    const ro = new ResizeObserver(() => {
      window.clearTimeout(timer)
      timer = window.setTimeout(() => { last = Date.now(); c.request('browser_task.viewer', { browser_task_id: id, viewer: size() }).catch(() => {}) }, Math.max(0, 1000 - (Date.now() - last)))
    })
    if (box.current) ro.observe(box.current)
    return () => { ro.disconnect(); window.clearTimeout(timer); c.request('browser_task.close', { browser_task_id: id }).catch(() => {}) }
  }, [c, id])

  const cmd = (name: string) => frame.current?.contentWindow?.postMessage({ type: 'pam-browser-cmd', cmd: name }, origin)
  // 网页弹出文件选择框（Core 已拦下）：弹本机选择框，分块续传到 Core（/v1/uploads），再 browser_task.set_files 填进网页；取消也告诉 Core。
  // 传失败留着已选的文件和各自的 uploadId：点「重试」从 Core 已收到的位置接着传，不从头来
  const fc = m.control_owner === 'user' ? rec?.file_chooser : null
  const pick = useRef<HTMLInputElement>(null)
  const [up, setUp] = useState<UpState | null>(null)
  const upRef = useRef<UpState | null>(null)
  upRef.current = up
  const upAbort = useRef<AbortController | null>(null)
  const stopUp = (ids?: (string | undefined)[]) => {
    upAbort.current?.abort(); upAbort.current = null
    if (ids?.length) void cancelUploads(c, ids)
  }
  useEffect(() => {
    if (fc) pick.current?.click()
    else { stopUp(upRef.current?.ids); setUp(null) }
    return undefined
  }, [!!fc]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => () => { upAbort.current?.abort(); if (upRef.current?.ids.length) void cancelUploads(c, upRef.current.ids) }, [c])
  const sendFiles = async (files: File[], prev?: UpState | null) => {
    if (!files.length) { if (prev) stopUp(prev.ids); setUp(null); return c.request('browser_task.set_files', { browser_task_id: id, file_ids: [] }).catch(() => {}) }
    const st = prev ?? newUp(files)
    upAbort.current?.abort()
    const ac = new AbortController()
    upAbort.current = ac
    const r = await runUploads(c, st, setUp, { signal: ac.signal })
    if (upAbort.current === ac) upAbort.current = null
    if (r === 'cancelled') return
    if (r !== 'ok') return toast(r === 'too_large' ? t('文件太大，单个不能超过 4 GB') : t('没传上去，点一下重试'), { tone: 'bad' })
    try {
      if (ac.signal.aborted) return
      await c.request('browser_task.set_files', { browser_task_id: id, file_ids: st.done })
      setUp(null)
    } catch { toast(t('没传上去，点一下重试'), { tone: 'bad' }); setUp({ ...st, progress: 1, failed: true }) }
  }
  const gone = m.conn === 'gone'
  // vnc 页发来的是它最近一次拿到的状态（computer.updated / 卡片推送都会更新它），优先于本页列表里的记录
  const bt: BrowserTaskRecord | undefined = rec && !gone ? {
    ...rec, display_status: m.display_status || rec.display_status, control_owner: m.control_owner || rec.control_owner,
    takeover_allowed: m.takeover_allowed ?? rec.takeover_allowed, preview_available: m.preview_available ?? rec.preview_available,
    vnc_available: m.live === false ? false : rec.vnc_available,
  } : undefined
  const title = m.title || rec?.title || t('浏览器')
  const domain = m.domain || rec?.current_site?.domain
  const controlling = m.control_owner === 'user' && m.conn !== 'failed'  // 断开时不再说「你在控制」
  const status = bt && !controlling ? captionOf(bt) : ''  // 和卡片一致：working 不显示（BU-04）
  const showTake = !!bt && !controlling && canTakeover(bt)  // 和卡片同一个条件（BU-06、BU-12）
  const items = bt ? rowMenu(c, bt, (r) => setTasks((l) => (l || []).map((x) => (x.browser_task_id === r.browser_task_id ? r : x))), back) : []
  const conn = connNote(m.conn, m.reason)
  return (
    <div className="browser-viewer">
      <header className="bv-head">
        <button className="icon-btn" onClick={back} aria-label={t('返回')} title={t('返回')}><Icon name="back" /></button>
        <div className="grow" style={{ minWidth: 0 }}>
          <div className="bv-title">{title}</div>
          {(domain || status) && <div className="bt-cap">{[domain, status].filter(Boolean).join(' · ')}</div>}
        </div>
        {controlling && <button className="btn sm" onClick={() => cmd('release')}>{t('交还给 mili')}</button>}
        {showTake && <button className={`btn sm ${bt && needsYou(bt) ? 'primary' : ''}`} onClick={() => cmd('takeover')}>{t('我来操作')}</button>}
        {items.some(Boolean) && <Menu label={t('更多')} items={items} />}
      </header>
      {controlling && <div className="bv-note">{t('你在控制，mili 已暂停')}</div>}
      {rec?.unavailable && <div className="bv-note"><UnavailableNote bt={rec} /></div>}
      <input ref={pick} type="file" hidden multiple={!!fc?.multiple} accept={fc?.accept || undefined}
        onChange={(ev) => { const l = Array.from(ev.currentTarget.files || []); ev.currentTarget.value = ''; sendFiles(l) }} />
      {fc && <div className="bv-note" role="status">
        {up && !up.failed ? `${t('正在上传…')} ${Math.round(up.progress * 100)}%` : up?.failed ? t('没传上去，点一下重试') : t('网页在等你选文件')}
        {up?.failed && <button className="btn sm" onClick={() => sendFiles(up.files, up)}>{t('重试')}</button>}
        {!up && <button className="btn sm" onClick={() => pick.current?.click()}>{t('选择文件')}</button>}
        {(!up || up.failed) && <button className="btn sm" onClick={() => sendFiles([], up)}>{t('取消')}</button>}</div>}
      {!gone && m.ended && <div className="bv-note">{t('任务已结束，这是最后的画面')}</div>}
      {!gone && !m.ended && m.live === false && <div className="bv-note">{t('暂时看不到实时画面，先显示截图')}</div>}
      {conn && <div className="bv-note" role="status">{conn}{m.conn === 'failed' && <button className="btn sm" onClick={() => cmd('reconnect')}>{t('重新连接')}</button>}</div>}
      {bt && <TabBar bt={bt} c={c} patch={(r) => setTasks((l) => (l || []).map((x) => (x.browser_task_id === r.browser_task_id ? { ...x, ...r } : x)))} busy={tabBusy} setBusy={setTabBusy} />}
      <div className="bv-screen" ref={box}>
        {/* B9：云浏览器 iframe 的最小必需 sandbox。放开的每一项都是 noVNC 页真实需要的：
            allow-scripts（它整个是 JS）、allow-same-origin（它的 WS 要带本站 Origin、要能拿到 allow="clipboard-*" 与
            同源 /v1/browser/* 的 HTTP / WebSocket，否则 Origin 变 null 会被 Core 的准入挡下）、
            allow-downloads / allow-modals（页面里的另存为、alert/confirm 由 Core 拦成任务，但不能让它抛异常）。
            没放开的：top-navigation、popups、forms、pointer-lock、presentation —— 这个页不该导航宿主、不该弹窗、
            不该把宿主的表单提交走。 */}
        <iframe ref={frame} title={t('浏览器')} src={src} allow="clipboard-read; clipboard-write"
          sandbox="allow-scripts allow-same-origin allow-downloads allow-modals" />
      </div>
      {rec?.downloads && rec.downloads.length > 0 && (
        <div className="bv-note bv-downloads" role="region" aria-label={t('已下载文件')}>
          <span className="bv-dl-label">{t('已下载：')}</span>
          {rec.downloads.map((dl: { name: string; workspace_path: string }) => (
            <Download key={dl.workspace_path} task={id} name={dl.name} path={dl.workspace_path} />
          ))}
        </div>
      )}
    </div>
  )
}

function Download({ task, name, path }: { task: string; name: string; path: string }) {
  const c = useCore()
  const [busy, setBusy] = useState(false)
  const save = async () => {
    setBusy(true)
    try {
      // B8：地址里不带令牌，身份只走 Authorization 头；顺带走全局 401/403（含 403 device_limit）分流
      const resp = await c.httpFetchAuth(`/v1/browser/file?task=${encodeURIComponent(task)}&path=${encodeURIComponent(path)}`, { cache: 'no-store' })
      if (!resp.ok) throw new Error(String(resp.status))
      const a = document.createElement('a')
      a.href = URL.createObjectURL(await resp.blob())
      a.download = name
      document.body.appendChild(a)
      try { a.click() } finally { a.remove(); URL.revokeObjectURL(a.href) }
    } catch { toast(t('没能下载，请重试。'), { tone: 'bad' }) }
    finally { setBusy(false) }
  }
  return <button className="btn sm" title={name} aria-busy={busy} disabled={busy} onClick={save}><span>{busy ? t('正在下载 {0}…', name) : name}</span></button>
}
