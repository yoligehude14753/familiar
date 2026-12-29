// 聊天流里的卡片：presentation 卡、审批卡；工具调用只在运行中显示一行活动提示（ToolActivity）
import { useEffect, useState, type FormEvent, type ReactNode } from 'react'
import { Icon } from './Icon'
import { openIdea } from '../lib/ideaNav'
import { FileCard } from './FileCard'
import { openArtifact } from '../lib/artifactNav'
import { BrowserTaskCard } from './Browser'
import { WorkflowRunCard } from './WorkflowCards'
import { IdeaRowBody, useIdeaHint } from './IdeaRow'
import { CoreError } from '../lib/client'
import { toast } from './ui'
import { go, useCore } from '../lib/core'
import { plainText as mdPlain } from '../lib/feedCard'
import type { Presentation, ToolCall } from '../lib/types'
import { WebTarget } from './WebSteps'
import { silentTool } from '../lib/toolStep'
import { letterTable, optionFreeInput, optionRows } from '../lib/widgetCards'
import { t as tr, lang } from '../lib/i18n'
import { cardOff, moduleOn, useModules } from '../lib/modules'
import { ProactiveCard } from './ProactiveCard'
import { HtmlWidgetCard, ImagePickerCard } from './WidgetCards'
import { ForgetCard } from './ForgetCard'
import { ModuleSwitchCard } from './ModuleSwitchCards'

// 工具运行时的活动提示：按工具映射成一句自然语言，不显示工具名、参数和返回值（三端同一张表：specs/chat-status.md S06；Android ChatMessage.kt toolActivity）
const ACTIVITY: Record<string, string> = {
  'cron.add': tr('正在设置定时任务…'), 'cron.update': tr('正在调整定时任务…'), 'cron.remove': tr('正在取消定时任务…'), 'cron.list': tr('正在查看你的定时任务…'),
  'device.list': tr('正在查看你的设备…'), 'device.invoke': tr('正在查看你的设备…@@one'),
  'phone.use': tr('正在用手机…'), 'browser.search': tr('正在搜索…'), 'browser.browse': tr('正在浏览网页…'), 'browser.open': tr('正在打开网页…'), 'browser.windows': tr('正在查看网页…'),
  // Core 实际发的工具名（browser.search / open 只是给模型的别名）
  'web_search': tr('正在搜索…'), 'web_fetch': tr('正在打开网页…'), 'web_fetch.open': tr('正在打开网页…'),
  'web_fetch.find': tr('正在浏览网页…'), 'web_fetch.cite': tr('正在浏览网页…'),
  'subagent.spawn': tr('正在安排后台处理…'), 'subagent.list': tr('正在查看后台进度…'),
  'pam.memory_search': tr('正在回想…'), 'pam.memory_get': tr('正在回想…'), 'pam.memory_explain': tr('正在回想…'),
  'pam.read': tr('正在查看文件…'), 'pam.write': tr('正在整理笔记…'), 'pam.edit': tr('正在整理笔记…'), 'pam.exec': tr('正在处理…'),
  'pam.skill_search': tr('正在想办法…'), 'pam.connector_search': tr('正在想办法…'), 'pam.context_fetch': tr('正在翻聊天记录…'), 'chat.read_messages': tr('正在翻聊天记录…'),
  'pam.create_options': tr('正在准备选项…'), 'todo.write': tr('正在整理待办…'), 'message.send': tr('正在准备消息…'),
  'artifact.create': tr('正在制作…'), 'artifact.create_letter': tr('正在写信…'),
  'artifact.create_file': tr('正在制作文件…'), 'artifact.create_web_static': tr('正在制作网页…'), 'artifact.edit': tr('正在修改…'),
  'artifact.inspect': tr('正在查看文件…'), 'artifact.list': tr('正在找你的文件…'), 'artifact.delete': tr('正在删除…'), 'widget.create_link': tr('正在准备卡片…'), 'widget.create_list': tr('正在准备清单…'),
  'idea.list': tr('正在查看点子…'), 'idea.present': tr('正在准备点子…'),
  'feed.prompt_get': tr('正在查看动态设置…'), 'feed.prompt_update': tr('正在调整动态…'), 'feed.unit_list': tr('正在查看动态…'),
  'artifact.publish': tr('正在准备文件…'), 'widget.create_image': tr('正在准备图片…'), 'widget.create_map': tr('正在准备地图…'),
  'artifact.status': tr('正在查看文件…'), 'artifact.list_actions': tr('正在查看文件…'), 'artifact.invoke_action': tr('正在处理文件…'),
  'cron.add_artifact_action': tr('正在设置定时任务…'), 'proactive.settings': tr('正在调整主动消息设置…'),
  'cron.runs': tr('正在查看定时任务的运行记录…'), 'pam.memory_note': tr('正在记下来…'), 'pam.run_explain': tr('正在回顾经过…'),
  'forget.plan': tr('正在找要忘掉的内容…'), 'forget.confirm': tr('正在忘掉…'),
  'user_goal.create': tr('正在设定目标…'), 'user_goal.update': tr('正在更新目标…'), 'user_goal.add_update': tr('正在记录目标进展…'), 'user_goal.list': tr('正在查看你的目标…'),
  'user_goal.get': tr('正在查看你的目标…'), 'user_goal.dismiss_lead': tr('正在记下来…'),
}
const ACTIVITY_NS: Record<string, string> = {
  cron: tr('正在设置定时任务…'), tasks: tr('正在设置定时任务…'), device: tr('正在查看你的设备…'), browser: tr('正在浏览网页…'), web: tr('正在浏览网页…'),
  subagent: tr('正在安排后台处理…'), memory: tr('正在回想…'), user_goal: tr('正在查看你的目标…'), feed: tr('正在查看动态…'), idea: tr('正在查看点子…'),
  artifact: tr('正在制作…'), forget: tr('正在忘掉…'),
}
export const toolActivity = (name: string) => {
  const n = name.replace(/^pam__/, 'pam.')
  // 命名空间兜底：先按完整前缀（user_goal），再按第一个 '_' 前（memory_xxx → memory）；与 Android 同规则
  const ns = n.replace(/^pam[._]/, '').split('.')[0]
  return ACTIVITY[n] ?? ACTIVITY_NS[ns] ?? ACTIVITY_NS[ns.split('_')[0]] ?? tr('正在处理…')
}

/** 工具运行中的一行淡色提示；工具结束后由调用方不再渲染。pam.nothing_to_do 不显示。
 *  联网搜索 / 打开网页另写出搜索词和网址（网址可点开，冒烟 M6） */
export function ToolActivity({ name, text, tool }: { name?: string; text?: string; tool?: ToolCall }) {
  const n = tool?.name ?? name
  const label = text ?? (n && silentTool(n) ? '' : toolActivity(n || ''))
  if (!label) return null
  return (
    <div className="tool-activity" role="status">
      <span className="shimmer-text">{label}</span>
      {tool?.doing ? <span className="ta-target" title={tool.doing}>{tool.doing}</span> : tool && <WebTarget tool={tool} />}
    </div>
  )
}


const optText = (o: any) => (o == null ? '' : typeof o === 'string' ? o : o.text)

/** 选项 / 清单 / 点子操作失败：按 Core 错误码出用户文案（cards-widgets §4.4）；already_selected 不提示（卡片按服务端状态刷新） */
export function cardError(e: unknown): string | null {
  const code = e instanceof CoreError ? e.code : ''
  if (code === 'already_selected') return null
  if (code === 'busy') return tr('等我说完再选')
  if (code === 'not_found') return tr('这张卡已经失效了')
  return tr('没选上，再试一次')
}
const fail = (e: unknown) => { const m = cardError(e); if (m) toast(m, { tone: 'bad' }) }

/** 卡片外壳（cards-widgets §3）：agent 气泡同色、无阴影；头部 40×40 图标块 + 标题 / 副标题 / 补充 */
function CardHead({ icon, emoji, title, sub, extra, trail }: { icon?: string; emoji?: string; title?: string; sub?: string; extra?: string; trail?: ReactNode }) {
  return (
    <div className="pc-head">
      <span className={`pc-icon ${emoji ? 'emoji' : ''}`} aria-hidden>{emoji || <Icon name={icon || 'file'} />}</span>
      <span className="grow" style={{ minWidth: 0 }}>
        {title && <span className="pc-title">{title}</span>}
        {sub && <span className="pc-sub">{sub}</span>}
        {extra && <span className="pc-extra">{extra}</span>}
      </span>
      {trail}
    </div>
  )
}

export type CardActions = {
  busy: boolean
  onOption: (pid: string, index: number, text: string, optionId?: string) => Promise<void>
  /** 自由输入（Core 的 data.free_input）：把用户打的字当这次回答回给 Core（chat.option.select 的 text 形态） */
  onOptionText: (pid: string, text: string) => Promise<void>
  onList: (pid: string, index: number, text: string) => Promise<void>
}

export function PresentationCard({ p, busy, onOption, onOptionText, onList }: { p: Presentation } & CardActions) {
  const d = p.data || {}
  useModules()
  if (cardOff(p.kind)) return null // 关着的功能模块的卡片不画（client.cards，docs/design/modules.md）
  switch (p.kind) {
    case 'option':
      return <OptionCard p={p} busy={busy} onOption={onOption} onOptionText={onOptionText} />
    case 'idea':
      return d.idea_id ? <IdeaChatCard d={d} /> : null
    case 'file':
      return <FileCard d={d} presentationId={p.presentation_id} />
    case 'letter':
      return <LetterCard p={p} />
    case 'navigation':
      return <NavCard d={d} />
    case 'generic_list':
      return <ListCard p={p} busy={busy} onList={onList} />
    case 'external_link':
      if (!/^https?:\/\//.test(d.url || '')) return null
      return (
        <a className="pcard sq pc-link" href={d.url} target="_blank" rel="noopener noreferrer">
          <LinkHead d={d} />
        </a>
      )
    case 'local_map':
      return <MapCard d={d} />
    case 'proactive_card':
      return <ProactiveCard p={p} /> // 主动出口卡：做完的 / 差一步的 / 通知（主动性设计 §3）
    case 'workflow_run':
      return <WorkflowRunCard p={p} /> // 模块关着时上面的 cardOff 已经挡掉
    case 'html_widget':
      return <HtmlWidgetCard p={p} />
    case 'image_picker':
      return <ImagePickerCard p={p} busy={busy} />
    case 'forget':
      return <ForgetCard p={p} /> // 「忘掉 X」三类预览卡（T-097）
    case 'module_switch':
      return <ModuleSwitchCard p={p} /> // 助理替你开关功能后的一行结果 +「撤销」（T-325）
    case 'browser_task':
      // Core 发 {browserTask: record}；卡片本体在 Browser.tsx（specs/browser-ui.md BU-01…BU-08）
      return <BrowserTaskCard bt={d.browserTask ?? d} />
    default:
      return null // 不认识的卡片不渲染（不把原始数据露给用户）
  }
}

const hostOf = (u: string) => { try { return new URL(u).hostname.replace(/^www\./, '') } catch { return '' } }

/** 链接卡头部（§6.2）：没有标题时第一行是域名，第三行就不再重复域名 */
function LinkHead({ d }: { d: any }) {
  const host = d.domain || hostOf(d.url)
  const title = (d.title || '').trim()
  return <CardHead icon="globe" title={title || host} sub={d.description} extra={title && title !== host ? host : undefined} trail={<Icon name="ext" size={16} />} />
}

/** 一键选项：选中项显示发送进度或勾选，回答后不再接受第二次点选。
 *  data.free_input：没有可点的选项也留一张卡，下面补一行输入框（打的字当这次回答回 Core，见 lib/chat selectOptionText） */
function OptionCard({ p, busy, onOption, onOptionText }: { p: Presentation; busy: boolean; onOption: CardActions['onOption']; onOptionText: CardActions['onOptionText'] }) {
  const d = p.data || {}
  const st = p.state
  const rows = optionRows(d)
  const free = optionFreeInput(d)
  const [draft, setDraft] = useState('')
  const [sent, setSent] = useState<string | null>(null) // 已经打出去的那句：先本地置灰防连点，失败再清掉
  const [failedPick, setFailedPick] = useState<string | null>(null) // 上一次点选失败留下的服务端乐观态：不拿它永久锁死卡片
  if (!rows.length && !free) return null // 没有可点的选项、也不收自由输入，就不画（不出空卡片 / 占位）
  const rawPicked = st?.selectedText ?? (st?.selectedIndex ? optText(d.options?.[st.selectedIndex - 1]) : undefined)
  const picked = rawPicked && (rawPicked !== failedPick || !!st?.selectedAt) ? rawPicked : undefined
  const pending = !!picked && !st?.selectedAt
  const answered = picked ?? sent ?? ''
  // 已答（点了 / 打了）或正在回复：按钮和输入框都停；自由输入刚打出去、Core 还没回话时按钮只转圈
  const sending = !!answered && (picked ? pending : true)
  const locked = !!answered || busy || !p.presentation_id
  const submit = (e: FormEvent) => {
    e.preventDefault()
    const text = draft.trim()
    if (!text || answered || busy || !p.presentation_id) return
    setDraft('')
    setSent(text)
    onOptionText(p.presentation_id, text).catch((err) => { setSent(null); setDraft(text); fail(err) }) // 失败把字放回输入框，重新可打
  }
  return (
    <div className="options" role="group" aria-label={d.prompt || tr('选项')}>
      {rows.map(({ i, text, optionId }) => {
        const sel = st?.selectedIndex ? st.selectedIndex === i + 1 : picked === text
        return <button key={i} type="button" className={`opt sq ${sel ? 'sel' : ''}`} aria-pressed={sel} aria-busy={sel && pending} disabled={locked}
          onClick={() => {
            if (answered || busy || !p.presentation_id) return
            setFailedPick(null)
            onOption(p.presentation_id, i + 1, text, optionId).catch((err) => { setFailedPick(text); fail(err) })
          }}>
          <span className="grow">{text}</span>
          {sel && <span className="opt-mark">{pending ? <span className="spin xs" aria-label={tr('正在发送')} /> : <Icon name="check" size={16} />}</span>}
        </button>
      })}
      {free && (
        <form className="opt-free" onSubmit={submit}>
          <input className="opt-free-in" type="text" value={draft} placeholder={tr('在这儿回一句…')} aria-label={tr('在这儿回一句…')}
            disabled={locked} onChange={(e) => setDraft(e.target.value)} />
          <button className="opt-free-send" type="submit" aria-label={sending ? tr('正在发送') : tr('发送')}
            disabled={locked || !draft.trim()}>
            {sending ? <span className="spin xs" aria-label={tr('正在发送')} /> : answered ? <Icon name="check" size={16} /> : tr('发送')}
          </button>
        </form>
      )}
    </div>
  )
}

/** 清单卡（§5）：有 title 才显示标题行；每项 标题 + 副标题；send_text 项行尾箭头、点了代发，只能点一项；url 项行尾外链图标。
 *  容量只限展示（agent-execution-contract §2.5）：items 是全量，卡面先画 items_shown 项，其余收在「显示更多（还有 n 条）」后面、点开就都出来——
 *  旧实现静默切掉、连丢了几项都不说。 */
function ListCard({ p, busy, onList }: { p: Presentation; busy: boolean; onList: CardActions['onList'] }) {
  const d = p.data || {}
  const st = p.state
  const [failedPick, setFailedPick] = useState<number | null>(null)
  const rawPicked: number | undefined = st?.selectedIndex
  const picked: number | undefined = rawPicked && (rawPicked !== failedPick || !!st?.selectedAt) ? rawPicked : undefined
  const items: any[] = Array.isArray(d.items) ? d.items : []
  const cap = typeof d.items_shown === 'number' && isFinite(d.items_shown) ? Math.max(0, d.items_shown) : items.length
  const more = typeof d.items_more === 'number' && isFinite(d.items_more) ? Math.max(0, d.items_more) : Math.max(0, items.length - cap)
  const [all, setAll] = useState(false)
  const shown = all || more === 0 ? items : items.slice(0, cap)
  return (
    <div className="pcard sq pc-list">
      {d.title && <div className="pc-title pc-list-title">{d.title}</div>}
      <ul className="pc-items">
        {shown.map((it: any, i: number) => {
          const send = it.sendText || (it.kind === 'send_message' ? it.send_text : '')
          const url = /^https?:\/\//.test(it.url || '') ? it.url : ''
          const body = <><span className="grow" style={{ minWidth: 0 }}><span className="pc-item-title">{it.title}</span>{it.subtitle && <span className="pc-extra">{it.subtitle}</span>}</span></>
          if (url) return <li key={i}><a className="pc-item" href={url} target="_blank" rel="noopener noreferrer">{body}<Icon name="ext" size={16} /></a></li>
          if (send) {
            const sel = picked === i + 1
            const off = (picked != null && !sel) || (picked == null && busy)
            return <li key={i}><button type="button" className={`pc-item ${sel ? 'sel' : ''}`} disabled={off} aria-pressed={sel}
              onClick={() => {
                if (picked != null || busy || !p.presentation_id) return
                setFailedPick(null)
                onList(p.presentation_id, i + 1, send).catch((err) => { setFailedPick(i + 1); fail(err) })
              }}>
              {body}{sel ? (st?.selectedAt ? <Icon name="check" size={16} /> : <span className="spin xs" />) : <Icon name="chev" size={16} />}</button></li>
          }
          return <li key={i}><div className="pc-item static">{body}</div></li>
        })}
      </ul>
      {more > 0 && !all && <button type="button" className="pc-extra pc-more" onClick={() => setAll(true)}
        style={{ background: 'none', border: 0, padding: 0, textAlign: 'left', cursor: 'pointer' }}>{tr('显示更多（还有 {0} 条）', more)}</button>}
    </div>
  )
}

/** 简报卡（§7）：图标块放 emoji；标题、署名、要点 / 预览、来源；底部全宽“打开简报”，进产物预览页并记已打开。
 *  容量只限展示（agent-execution-contract §2.5）：points / table 都是全量，卡面按 points_shown / table_shown_rows 画前几条，
 *  余下的在卡尾一行「显示更多（还有 n 条）」——点它进全文页看全部。存储里一条都不删，旧端没有 *_shown 时照旧全画。 */
function LetterCard({ p }: { p: Presentation }) {
  const c = useCore()
  const d = p.data || {}
  const points: string[] = Array.isArray(d.points) ? d.points.filter(Boolean) : []
  const sources: { title?: string; url?: string }[] = Array.isArray(d.sources) ? d.sources : []
  const table = letterTable(d.table)
  const num = (v: any, fallback: number) => (typeof v === 'number' && isFinite(v) ? Math.max(0, v) : fallback)
  const pointsShown = num(d.points_shown, points.length)
  const pointsMore = num(d.points_more, Math.max(0, points.length - pointsShown))
  const rowsShown = num(d.table_shown_rows, table ? table.rows.length : 0)
  const tableMore = num(d.table_more, table ? Math.max(0, table.rows.length - rowsShown) : 0)
  const tableInPage = d.table_in_page === true  // 列多到卡面放不下：整表在全文页里画
  const hidden = pointsMore + tableMore + (tableInPage ? 1 : 0)  // 卡面没画出来的：全部在全文页里，一条不少
  // 进统一的产物预览页（规格 A1，与 Android Overlay.Artifact(letter) 一致）：⋯ 菜单、代码高亮、任务列表、返回同其他产物
  const show = () => {
    if (d.artifact_id) openArtifact(d.artifact_id, { title: d.title || tr('简报'), ext: d.page ? 'html' : 'md' })
    if (p.presentation_id) c.request('presentations.opened', { presentation_id: p.presentation_id }).catch(() => {})
  }
  return (
    <div className="pcard sq pc-letter">
      <CardHead icon="letter" emoji={d.emoji} title={d.title || tr('简报')} extra={d.byline} />
      {points.length > 0
        ? <ul className="pc-points">{points.slice(0, pointsShown).map((x, i) => <li key={i}>{mdPlain(x)}</li>)}</ul>
        : !table && d.body_preview && <div className="pc-preview">{mdPlain(d.body_preview)}</div>}
      {table && !tableInPage && <div className="pc-table"><table>
        <thead><tr>{table.columns.map((x, i) => <th key={i}>{x}</th>)}</tr></thead>
        <tbody>{table.rows.slice(0, rowsShown).map((r, i) => <tr key={i}>{r.map((x, j) => <td key={j}>{x}</td>)}</tr>)}</tbody>
      </table></div>}
      {hidden > 0 && <button type="button" className="pc-extra pc-more" aria-label={tr('打开全文')} onClick={show}
        style={{ background: 'none', border: 0, padding: 0, textAlign: 'left', cursor: 'pointer' }}>{tr('显示更多（还有 {0} 条）', hidden)}</button>}
      {sources.length > 0 && <div className="pc-sources">
        <span className="pc-extra">{tr('来源')}</span>
        {sources.map((x, i) => x.url && /^https?:\/\//.test(x.url)
          ? <a key={i} href={x.url} target="_blank" rel="noopener noreferrer" className="pc-source">{x.title || hostOf(x.url)}</a>
          : <span key={i} className="pc-source">{x.title}</span>)}
      </div>}
      {d.artifact_id && <button type="button" className="pc-action" onClick={show}>{tr('打开简报')}</button>}
    </div>
  )
}

/** 地点卡（§9，自定）：每个地点一行，点了用系统地图按地址打开；只有一个地点时底部“在地图中打开” */
// 地图链接（自定）：Mac（含 macOS 内嵌）用 Apple 地图，交给系统“地图”；中文渠道其他系统用高德网页版，英文渠道用 Google 地图。
// 都是普通 https 链接，浏览器打开不会失败，所以 web 不需要“没法打开地图”的提示（Android 用 geo: 才可能没有地图应用）
const IS_MAC = typeof navigator !== 'undefined' && /Mac/.test(navigator.platform || navigator.userAgent)
const mapUrl = (pl: { name?: string; address?: string }) => {
  const q = encodeURIComponent([pl.name, pl.address].filter(Boolean).join(' '))
  if (IS_MAC) return `https://maps.apple.com/?q=${q}`
  return lang === 'en' ? `https://www.google.com/maps/search/?api=1&query=${q}` : `https://uri.amap.com/search?keyword=${q}`
}
function MapCard({ d }: { d: any }) {
  const places: { name: string; address: string; note?: string }[] = Array.isArray(d.places) ? d.places.filter((x: any) => x?.name && x?.address) : []
  if (!places.length) return null

  return (
    <div className="pcard sq pc-map">
      <CardHead icon="pin" title={d.title || (places.length === 1 ? places[0].name : tr('{0} 个地点', places.length))} />
      <ul className="pc-items">
        {places.map((pl, i) => <li key={i}><a className="pc-item" href={mapUrl(pl)} target="_blank" rel="noopener noreferrer">
          <span className="grow" style={{ minWidth: 0 }}><span className="pc-item-title">{pl.name}</span><span className="pc-extra">{[pl.address, pl.note].filter(Boolean).join(' · ')}</span></span>
          <Icon name="ext" size={16} /></a></li>)}
      </ul>
      {places.length === 1 && <a className="pc-action" href={mapUrl(places[0])} target="_blank" rel="noopener noreferrer">{tr('在地图中打开')}</a>}
    </div>
  )
}

export { ApprovalCard } from './ApprovalCard' // 审批卡见 ApprovalCard.tsx（cards-approval）


/** navigation 卡（proactive-ui PU-30–32）：主动推送里带人去目标详情、那条动态、那个任务的运行记录；整张卡可点，文字居左。
 *  外壳同本区域其他卡（§3 / E04）：40×40 图标块 + 标题 + 摘要，不放类型小标签；类型名只进无障碍名 */
const NAV_MODULE: Record<string, string> = { goal: 'goals', task: 'goals', feed_unit: 'feed' } // 跳转目标所属的功能模块
const NAV: Record<string, { icon: string; kind: string; open: (d: any) => void }> = {
  goal: { icon: 'goal', kind: tr('目标@@卡片'), open: (d) => go('goals', { g: d.goal_id }) },
  feed_unit: { icon: 'feed', kind: tr('动态'), open: (d) => openFeedUnit(d.unit_id) },
  task: { icon: 'clock', kind: tr('定时任务'), open: (d) => go('goals', { job: d.job_id, run: d.run_id || undefined }) },
}
/** 动态单条（PU-31）：切到动态页，等那条渲染出来（最多 10 秒）后滚到它并闪 2 秒（同聊天落点）；
 *  动态页已经加载完却没有这条（过期、被删），提示「找不到这条动态了」。只读 DOM（Feed.tsx 给每条的标题 id = ut-<unit_id>），不改动态页。 */
function openFeedUnit(unitId?: string) {
  go('feed', unitId ? { unit: unitId } : undefined) // 滚动与高亮由动态页按 ?unit= 做（H-04），与搜索结果同一条路
}

function NavCard({ d }: { d: any }) {
  const n = NAV[d.target]
  if (!n || !d.title || (NAV_MODULE[d.target] && !moduleOn(NAV_MODULE[d.target]))) return null
  return (
    <button type="button" className="pcard sq nav-card" onClick={() => n.open(d)} aria-label={`${n.kind} · ${d.title}`}>
      <CardHead icon={n.icon} title={d.title} sub={d.summary} trail={<Icon name="chev" size={16} />} />
    </button>
  )
}

/** 聊天里的点子卡（specs/ideas-cards.md C1–C3、I4；ideas-detail D21）：结构同点子行；整宽主按钮，点了变成不可点的“正在做…”；主按钮下是次按钮“查看详情”，点卡片其他区域也进详情 */
function IdeaChatCard({ d }: { d: any }) {
  const c = useCore()
  const [doing, setDoing] = useState(false)
  const h = useIdeaHint()
  const bs = d.build_status
  useEffect(() => { setDoing(false) }, [bs, d.session_id]) // Core 推来新状态（delta.presentation update）后按钮按新状态出，不再卡在转圈
  const start = async () => {
    if (doing) return
    setDoing(true)
    try {
      const r = await c.request<{ session_id: string }>('ideas.execute', { idea_id: d.idea_id })
      if (!r?.session_id) throw new Error('bad_shape')
      setDoing(false)
      go('chat', { s: r.session_id })
    } catch (e) {
      setDoing(false)
      const code = e instanceof CoreError ? e.code : ''
      toast(code === 'idea_unavailable' ? tr('这个点子现在不能开始') : code === 'not_found' ? tr('这个点子已经不在了') : tr('没能开始，稍后再试'), { tone: 'bad' })
    }
  }
  // 主按钮文案与状态同点子详情底部（specs/ideas-detail.md D12）；样式按 cards-widgets §3 用全宽浅色胶囊（D21：卡片样式归 cards-widgets）；卡片是消息快照，以详情为准
  const toChat = () => { if (d.session_id) go('chat', { s: d.session_id }) }
  const ended = d.status === 'dismissed' || d.status === 'expired' || d.status === 'retired'
  const main: { label: string; run: () => void } | null = d.show_do_it_button === false && bs !== 'in_progress' && bs !== 'complete' ? null
    : bs === 'in_progress' ? (d.session_id ? { label: d.waiting_approval ? tr('去确认') : tr('查看进度'), run: toChat } : null)
    : bs === 'complete' ? (d.session_id ? { label: tr('查看结果'), run: toChat } : null)
    : ended ? null
    : { label: bs === 'failed' ? tr('再试一次') : tr('就这么办'), run: start }
  // R6：有主按钮表达进行中时，行上不再重复“正在做…”；快照里没有 session_id、按钮出不来时保留这一行，免得整卡看不出在做
  const row = { idea_id: d.idea_id, icon: d.icon, title: d.title || tr('点子@@card'), summary: d.summary, labels: { source: d.source, date: d.date_label }, build_status: bs === 'in_progress' && main ? undefined : bs }
  return (
    <div className="pcard sq idea-card">
      <button type="button" className="idea-row" onClick={() => openIdea(d.idea_id, row)} aria-describedby={h.describedBy}>
        <IdeaRowBody i={row} />
      </button>
      {h.hint}
      {/* C3：点了以后按钮变成不可点的“正在做…”，和 Android 一致，不加转圈 */}
      {main && <button type="button" className="pc-action idea-do" disabled={doing} aria-busy={doing} onClick={main.run}>{doing ? tr('正在做…') : main.label}</button>}
      {/* D21：次按钮“查看详情”，和点子页同一个入口（openIdea） */}
      <button type="button" className="pc-action ghost idea-details" onClick={() => openIdea(d.idea_id, row)}>{tr('查看详情')}</button>
    </div>
  )
}
