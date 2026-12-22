// 联网步骤的界面（冒烟 M6）：活动行后面的搜索词 / 网址（WebTarget），回复下面可展开的步骤清单（WebSteps）。规则在 lib/webSteps
import { useState } from 'react'
import { Icon } from './Icon'
import { t as tr } from '../lib/i18n'
import type { ToolCall } from '../lib/types'
import { hasSteps, hostOf, shortUrl, sourceCount, summarize, webStep, type WebSource } from '../lib/webSteps'

/** 活动行上跟在「正在搜索…」「正在打开网页…」后面的搜索词或网址（网址可点开）；不是联网工具不画 */
export function WebTarget({ tool }: { tool: ToolCall }) {
  const w = webStep(tool)
  if (w?.query) return <span className="ta-target">{tr('“{0}”', w.query)}</span>
  if (w?.url) return <a className="ta-target ta-link" href={w.url} target="_blank" rel="noopener noreferrer" title={w.url}>{shortUrl(w.url)}</a>
  return null
}

const SOURCES_SHOWN = 5 // 每个搜索词下面先列几个来源，其余收在「还有 N 个」里

/** 一个搜索词搜到的来源：标题链接 + 域名，多的点「还有 N 个」展开 */
function Found({ list }: { list: WebSource[] }) {
  const [all, setAll] = useState(false)
  if (!list.length) return null
  const shown = all ? list : list.slice(0, SOURCES_SHOWN)
  return (
    <ul className="ws-found">
      {shown.map((x) => (
        <li key={x.url}>
          <a className="ws-main" href={x.url} target="_blank" rel="noopener noreferrer" title={x.url}>{x.title || shortUrl(x.url)}</a>
          {x.title && <span className="ws-host">{hostOf(x.url)}</span>}
        </li>
      ))}
      {list.length > shown.length && <li><button className="link-btn ws-more" onClick={() => setAll(true)}>{tr('还有 {0} 个', list.length - shown.length)}</button></li>}
    </ul>
  )
}

/** 一轮回复下面的联网步骤清单：收起时一行汇总，展开列出搜了什么（每次搜到的来源）、打开了哪些来源、哪些没打开 */
export function WebSteps({ tools, initialOpen = false }: { tools: ToolCall[]; initialOpen?: boolean }) {
  const [open, setOpen] = useState(initialOpen)
  const w = summarize(tools)
  if (!hasSteps(w)) return null
  const parts = [
    w.searches.length ? tr('搜索 {0} 次', w.searches.length) : '',
    sourceCount(w) ? tr('找到 {0} 个来源', sourceCount(w)) : '',
    w.opened.length ? tr('看了 {0} 个网页', w.opened.length) : '',
    w.failed.length ? tr('{0} 个没打开', w.failed.length) : '',
  ].filter(Boolean)
  return (
    <div className="web-steps">
      <button className="link-btn ws-toggle t-caption" aria-expanded={open} onClick={() => setOpen(!open)}>
        {parts.join(tr('，'))}<span className={open ? 'ws-chev open' : 'ws-chev'} aria-hidden><Icon name="expand" size={12} /></span>
      </button>
      {open && (
        <ul className="ws-list t-caption">
          {w.searches.map((q, i) => (
            <li key={'s' + i} className="ws-search">
              <div className="ws-row"><span className="ws-kind">{tr('搜索')}</span><span className="ws-main">{q}</span>
                {w.found[q]?.length === 0 && <span className="ws-host">{tr('没有来源')}</span>}</div>
              <Found list={w.found[q] ?? []} />
            </li>
          ))}
          {w.opened.map((s, i) => (
            <li key={'o' + i}><span className="ws-kind">{tr('打开')}</span>
              {s.url ? <a className="ws-main" href={s.url} target="_blank" rel="noopener noreferrer" title={s.url}>{s.title || shortUrl(s.url)}</a> : <span className="ws-main">{s.title || tr('网页')}</span>}
              {s.url && s.title && <span className="ws-host">{hostOf(s.url)}</span>}
            </li>
          ))}
          {w.failed.map((s, i) => (
            <li key={'f' + i} className="ws-failed"><span className="ws-kind">{tr('没打开')}</span>
              {s.url ? <a className="ws-main" href={s.url} target="_blank" rel="noopener noreferrer" title={s.url}>{shortUrl(s.url)}</a> : <span className="ws-main">{tr('网页')}</span>}
              {s.error && <span className="ws-host">{failReason(s.error)}</span>}
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

/** 与 Android 一致，无正文就停止时只显示状态，不把未完成的工具参数或来源带到界面。 */
export function StoppedNote(_props: { tools: ToolCall[] }) {
  return <div className="t-caption status-note">{tr('已停止')}</div>
}

const failReason = (e: string) => (e === 'denied' ? tr('没获批') : e === 'error' ? tr('出错了') : e.replace(/^抓取失败：/, ''))
