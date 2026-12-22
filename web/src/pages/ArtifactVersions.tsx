// 产物「历史版本」（bugs-0.3.9.1 M7；MVP T7 / T8 第 7 阶段「拿得出旧版 / 新版出来旧版还在」）：#/artifacts?a=<id>&v=all 列出各版，v=<n> 看第 n 版。
// 每版一行：第 n 版（当前）+ 时间 · 一句话变化（lib/artifactVersions）。点开预览那一版（网页开 @n/ 只读预览，office 用那一版的预览页，其余同预览页），
// 「恢复为这一版」= artifacts.revert，记成新的一版，不弹确认，toast 给「撤销」（再恢复到之前那一版）。
// 手机：列表一页、预览一页（底部整行按钮）。桌面（docs/design/desktop-layout.md，同设置分栏的 961px 门槛）：左边版本列表常驻，右边预览，按钮按文字宽靠左。
import { useEffect, useState, useSyncExternalStore } from 'react'
import { go, useConn, useCore, useQuery } from '../lib/core'
import { router } from '../lib/router'
import type { CoreError } from '../lib/client'
import { download } from '../components/FileCard'
import { Icon } from '../components/Icon'
import { ErrorState, PageState, toast, transition } from '../components/ui'
import { locale, t } from '../lib/i18n'
import { versionLine, versionTime, type ArtifactVersion } from '../lib/artifactVersions'
import { leaveVersions, seedTitle, usePreviewEscape, VersionBody } from './ArtifactView'

const SPLIT_Q = '(hover: hover) and (pointer: fine) and (min-width: 961px)'
const mq = typeof window !== 'undefined' && window.matchMedia ? window.matchMedia(SPLIT_Q) : null
const sub = (f: () => void) => { mq?.addEventListener('change', f); return () => mq?.removeEventListener('change', f) }
const useSplit = () => useSyncExternalStore(sub, () => !!mq?.matches, () => false)

type Res = { artifact_id: string; title: string; total: number; versions: ArtifactVersion[]; no_history?: 'too_large' }

export function ArtifactVersions({ id, sel }: { id: string; sel: string }) {
  const c = useCore()
  const conn = useConn()
  const online = conn.state === 'connected' || conn.state === 'local'
  const split = useSplit()
  const q = useQuery<Res>('artifacts.versions', { artifact_id: id }, ['artifacts.updated'])
  const vs = q.data?.versions ?? []
  const urlN = /^\d+$/.test(sel) ? Number(sel) : 0
  const [pick, setPick] = useState(0)  // 桌面分栏里点选的版本（不进地址栏历史）
  useEffect(() => { setPick(0) }, [urlN])
  const n = split ? (pick || urlN || vs[0]?.version || 0) : urlN
  const cur = vs.find((v) => v.version === n)
  const [busy, setBusy] = useState(false)
  const title = q.data?.title || seedTitle(id)
  const gone = (q.error && !q.data) || null

  const open = (v: ArtifactVersion) => {
    if (split) setPick(v.version)
    else transition(() => go('artifacts', { a: id, v: String(v.version) }))
  }
  const back = () => {
    if (!split && urlN) router.back({ page: 'artifacts', q: { a: id, v: 'all' } })
    else leaveVersions(id)
  }
  usePreviewEscape(back)
  const restore = async (v: ArtifactVersion) => {
    if (busy) return
    const origin = router.getLocation()
    setBusy(true)
    try {
      // 按 commit 认这一版（稳定标识）；version 只给还不认 commit 的旧 Core（r2 S30-F2）
      const r = await c.request<{ version: number; previous: number; previous_commit?: string; version_error?: string }>('artifacts.revert', { artifact_id: id, commit: v.commit, version: v.version })
      await q.refetch()
      if (split) setPick(r.version)
      // 换回了但没记进历史版本（版本库出错、磁盘满）：照实说，不给「撤销」（没有那一版可以退回）
      if (r.version_error) toast(t('已恢复为第 {0} 版，但{1}', v.version, r.version_error), { tone: 'bad' })
      else toast(t('已恢复为第 {0} 版', v.version), {
        tone: 'ok', action: {
          label: t('撤销'), run: () => {
            c.request('artifacts.revert', { artifact_id: id, commit: r.previous_commit, version: r.previous })
              .then(async () => { if (split) setPick(0); await q.refetch(); toast(t('已撤销'), { tone: 'ok' }) }, () => toast(t('没能撤销，稍后再试'), { tone: 'bad' }))
          },
        },
      })
      if (!split && router.getLocation() === origin) back()
    } catch (e) {
      toast((e as CoreError).code === 'not_found' ? t('这一版已经拿不到了') : t('没能恢复，稍后再试'), { tone: 'bad' })
    } finally { setBusy(false) }
  }

  const heading = !split && urlN ? t('第 {0} 版', urlN) : t('历史版本')
  let list: React.ReactNode
  if (!q.data) {
    list = !online && (conn.fails ?? 0) > 0 ? <PageState kind="offline" title={t('现在连不上 Familiar，连上后会自动刷新。')} />
      : gone ? <ErrorState page onRetry={q.refetch} />
      : <div className="av-rows" aria-hidden="true">{[0, 1, 2].map((i) => <div key={i} className="av-skel"><i className="skel" style={{ width: '40%' }} /><i className="skel" style={{ width: '70%' }} /></div>)}</div>
  } else if (!vs.length) {
    list = <div className="art-state t-body muted">{q.data.no_history ? t('这个文件太大，不留历史版本') : t('这个产物没有记下历史版本')}</div>
  } else {
    list = (
      <div className="av-rows" role="list">
        {vs.map((v) => (
          <div key={v.version} role="listitem">
            <button className={`av-row${split && v.version === n ? ' on' : ''}`} aria-current={split && v.version === n ? 'true' : undefined} onClick={() => open(v)}>
              <span className="av-line"><span className="t-card-title">{t('第 {0} 版', v.version)}</span>{v.current && <span className="av-badge">{t('当前@@版本')}</span>}</span>
              <span className="t-caption av-sub">{[versionTime(v.at, new Date(), locale), versionLine(v)].filter(Boolean).join(' · ')}</span>
            </button>
          </div>
        ))}
        {q.data.total > vs.length && <p className="t-caption av-more">{t('只列出最近 {0} 版', vs.length)}</p>}
      </div>
    )
  }

  const pane = cur && (
    <section className="av-pane" aria-label={t('第 {0} 版', cur.version)}>
      <div className="av-pane-head">
        {split && <div className="av-pane-title"><span className="t-card-title">{t('第 {0} 版', cur.version)}</span>{cur.current && <span className="av-badge">{t('当前@@版本')}</span>}</div>}
        <span className="t-caption av-sub">{[versionTime(cur.at, new Date(), locale), versionLine(cur)].filter(Boolean).join(' · ')}</span>
        <div className="av-acts">
          {!cur.current && <button className="btn primary" onClick={() => void restore(cur)} disabled={busy}><Icon name="undo" size={16} />{t('恢复为这一版')}</button>}
          <button className="btn" onClick={() => download(c.httpUrl.bind(c), cur.file)}><Icon name="down" size={16} />{t('下载这一版')}</button>
        </div>
      </div>
      <VersionBody key={`${id}:${cur.version}:${cur.at}`} id={id} n={cur.version} />
    </section>
  )

  return (
    <div className={`ap-page av-page${split ? ' split' : urlN ? ' one' : ''}`}>
      <header className="ap-top">
        <button className="icon-btn ap-round" onClick={back} aria-label={t('返回')} title={t('返回')}><Icon name="back" /></button>
        <h1 className="t-card-title ap-title ell" title={title}>{heading}{title && <span className="t-caption av-of"> · {title}</span>}</h1>
        <span />
      </header>
      {split ? (
        <div className="av-split">
          <aside className="av-list">{list}</aside>
          {pane || <div className="av-pane av-empty t-caption">{q.data && vs.length ? t('选一个版本看看') : ''}</div>}
        </div>
      ) : urlN ? (pane || (q.data ? <PageState kind="info" graceMs={0} title={t('这一版已经拿不到了')} action={t('返回')} onAction={back} /> : list))
        : <div className="ap-body col">{list}</div>}
    </div>
  )
}
