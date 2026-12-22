// 云电脑页「项目与网页」（MVP T7-8，lib/cloudProjects）：浏览器任务下面列出 Core 所在机器上的托管网页和 projects/ 项目。
// 每行：名称、类型 · 版本数 · 最近修改；网页给完整地址（手机能开）和「打开 / 复制链接 / 转发 / 换地址」：完整地址能改网页里存的数据，只给自己的设备用，
// 「转发」给别人的是只读分享链接（lib/artifactShare，T-144），「换地址」（projects.rekey）让旧的完整地址打不开；「版本历史」就地展开，每版能打开、复制那一版的只读地址，
// 网页另有「在历史版本页查看」进 #/artifacts?a=<id>&v=all（恢复旧版在那里做）。数据：projects.list / projects.versions，artifacts.updated 时刷新。
import { useId, useState } from 'react'
import { go, useCore, useQuery } from '../lib/core'
import { copyNow } from '../lib/clipboard'
import { forward, forwardNote } from '../lib/artifactShare'
import { linkOf, projectCaption, projectVersionLine, type CloudProject, type CloudProjects, type ProjectVersions } from '../lib/cloudProjects'
import { versionTime } from '../lib/artifactVersions'
import { locale, t } from '../lib/i18n'
import { Icon } from './Icon'
import { Menu, toast } from './ui'

function copyLink(u: string) {
  copyNow(u).then(() => toast(t('已复制链接'), { tone: 'ok' }), () => toast(t('没能复制，长按链接手动复制'), { tone: 'bad' }))
}


function openLink(u: string) { window.open(u, '_blank', 'noopener,noreferrer') }

type ProjectAddress = Pick<CloudProject, 'id' | 'url' | 'open_url'>

export function CloudProjectsSection() {
  const q = useQuery<CloudProjects>('projects.list', {}, ['artifacts.updated'])
  const [open, setOpen] = useState<string | null>(null)
  const list = q.data?.projects
  // 换址成功时旧地址已经失效，不能等 artifacts.updated 刷新完才更新复制和打开按钮。
  const updateAddress = ({ id, url, open_url }: ProjectAddress) => q.setData(data => data && ({
    ...data, projects: data.projects.map(p => p.id === id ? { ...p, url, open_url } : p),
  }))
  return (
    <section className="cp-sec" aria-labelledby="cp-h">
      <div className="cp-head">
        <h2 id="cp-h" className="t-section">{t('项目与网页')}</h2>
        {q.data?.where && <span className="t-caption">{q.data.where}</span>}
      </div>
      {!q.data ? (q.error ? (
        <div className="cp-state" role="alert"><span className="t-body">{t('项目列表没加载出来')}</span><button className="btn sm ghost" onClick={q.refetch}>{t('重试@@加载')}</button></div>
      ) : <div className="cp-rows" aria-hidden="true">{[0, 1].map((i) => <div key={i} className="av-skel"><i className="skel" style={{ width: '45%' }} /><i className="skel" style={{ width: '70%' }} /></div>)}</div>)
        : !list?.length ? <div className="cp-state t-body muted">{t('还没有内容')}</div>
        : (
          <div className="cp-rows" role="list">
            {list.map((p) => <ProjectRow key={p.id} p={p} open={open === p.id} toggle={() => setOpen(open === p.id ? null : p.id)} updateAddress={updateAddress} />)}
          </div>
        )}
    </section>
  )
}

function ProjectRow({ p, open, toggle, updateAddress }: { p: CloudProject; open: boolean; toggle: () => void; updateAddress: (address: ProjectAddress) => void }) {
  const c = useCore()
  const link = linkOf(p, c.httpUrl.bind(c))
  const vid = useId()
  const [changing, setChanging] = useState(false)
  const fwd = async (aid: string) => {
    const n = forwardNote(await forward(c, aid, p.name))
    if (n) toast(n.text, { tone: n.tone })
  }
  const rekey = async () => {
    setChanging(true)
    try {
      updateAddress(await c.request<ProjectAddress>('projects.rekey', { id: p.id }))
      toast(t('已换成新地址，旧地址打不开了，转发出去的只读链接不受影响'), { tone: 'ok' })
    }
    catch { toast(t('没能换地址，稍后再试'), { tone: 'bad' }) }
    finally { setChanging(false) }
  }
  return (
    <div className="cp-row" role="listitem">
      <div className="cp-main">
        <span className="cp-ic" aria-hidden="true"><Icon name={p.type === 'site' ? 'globe' : 'folder'} size={22} /></span>
        <span className="grow" style={{ minWidth: 0 }}>
          <div className="bt-kind" title={p.name}>{p.name}</div>
          <div className="bt-cap">{projectCaption(p, new Date(), locale)}</div>
          {link && <div className="cp-url" title={link}>{link}</div>}
        </span>
        {link && p.artifact_id && <Menu label={t('「{0}」的更多操作', p.name)} items={[
          { label: t('转发'), onSelect: () => void fwd(p.artifact_id!) },
          !changing && { label: t('换地址'), onSelect: () => void rekey() },
        ]} />}
      </div>
      <div className="cp-acts" aria-busy={changing}>
        {link && <button className="btn sm primary" disabled={changing} onClick={() => openLink(link)}><Icon name="ext" size={14} />{t('打开')}</button>}
        {link && <button className="btn sm" disabled={changing} onClick={() => copyLink(link)}><Icon name="copy" size={14} />{t('复制链接')}</button>}
        {p.versions_total > 0 && (
          <button className={`btn sm ghost cp-vbtn${open ? ' on' : ''}`} aria-expanded={open} aria-controls={open ? vid : undefined} onClick={toggle}>
            {t('版本历史')}<Icon name="expand" size={16} />
          </button>
        )}
      </div>
      {open && <Versions id={vid} p={p} />}
    </div>
  )
}

function Versions({ id, p }: { id: string; p: CloudProject }) {
  const c = useCore()
  const q = useQuery<ProjectVersions>('projects.versions', { id: p.id }, ['artifacts.updated'])
  const vs = q.data?.versions ?? []
  return (
    <div id={id} className="cp-vers" role="region" aria-label={t('{0} 的版本历史', p.name)}>
      {!q.data ? (q.error ? <div className="cp-state"><span className="t-caption">{t('版本没加载出来')}</span><button className="btn sm ghost" onClick={q.refetch}>{t('重试@@加载')}</button></div>
        : <div className="av-skel" aria-hidden="true"><i className="skel" style={{ width: '60%' }} /></div>)
        : (
          <ol className="cp-vlist">
            {vs.map((v) => {
              const u = linkOf(v, c.httpUrl.bind(c))
              const line = projectVersionLine(v)
              return (
                <li key={v.version} className="cp-vrow">
                  <span className="grow" style={{ minWidth: 0 }}>
                    <span className="av-line"><span className="t-body cp-vname">{t('第 {0} 版', v.version)}</span>{v.current && <span className="av-badge">{t('当前@@版本')}</span>}</span>
                    <span className="t-caption av-sub">{[versionTime(v.at, new Date(), locale), line].filter(Boolean).join(' · ')}</span>
                  </span>
                  {u && <span className="cp-vacts">
                    <button className="btn sm" onClick={() => openLink(u)} aria-label={t('打开第 {0} 版', v.version)}><Icon name="ext" size={14} />{t('打开')}</button>
                    <button className="btn sm cp-sq" onClick={() => copyLink(u)} aria-label={t('复制第 {0} 版的链接', v.version)} title={t('复制链接')}><Icon name="copy" size={14} /></button>
                  </span>}
                </li>
              )
            })}
          </ol>
        )}
      {q.data && q.data.total > vs.length && <p className="t-caption av-more">{t('只列出最近 {0} 版', vs.length)}</p>}
      {p.type === 'site' && p.artifact_id && <button className="link-btn cp-more" onClick={() => go('artifacts', { a: p.artifact_id, v: 'all' })}>{t('预览各版、恢复旧版')}</button>}
    </div>
  )
}
