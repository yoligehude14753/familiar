// 人物页（docs/design/relationships.md「人物页界面需求」，交 memory-ui）：记忆页里的「人物」分区 + #/memory?person=<slug> / ?group=<slug> 详情。
// 用 Core people.page / people.get / people.forget / people.same / people.merge / people.split，事件 people.updated。界面不出现 slug、rank、路径、evidence、计数。
// 人多的时候（lib/peopleGroups）：先看到圈子，每个圈子下面露出最近有来往的几个人，其余收在「更多」里，点一次向 Core 再取一页；不在圈子里的人列在「人物」下面，同样有「更多」；节里能搜。
// 同一个人：Core 拿不准的一对在两节顶上问一句（不推送）；详情页可以把另一个人并进来，并进来的可以拆开。
// Muse 人物页界面未取证，按 Pally 人物卡和我们的数据结构取最简做法（自定）。
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { go, useCore, useQuery, useRoute } from '../lib/core'
import { md } from '../lib/format'
import { familiarName } from '../lib/goalLoop'
import { useEscapeConsumer } from '../lib/useLayer'
import { router } from '../lib/router'
import { lang, locale, t } from '../lib/i18n'
import { Icon } from '../components/Icon'
import { Dialog, ErrorState, toast } from '../components/ui'
import { append, appendMembers, askSlot, rest, withoutAsk, type Ask, type CircleRow, type Home, type PKind, type Paged, type RosterRow } from '../lib/peopleGroups'

import './memory.css'

export type { PKind, RosterRow } from '../lib/peopleGroups'
type Page = { kind: PKind; slug: string; meta: { display_name?: string; nickname?: string; summary?: string; updated?: string }; sections: Record<string, string>
  /** 圈子页的成员行（Core 拆好的） */
  member_rows?: Member[]
  /** 并进这一页的那些页（可以拆开） */
  merged?: { pair_id: string; display_name: string }[] }
const UPDATED = ['people.updated']

const SECTIONS: Record<PKind, [string, string][]> = {
  person: [['facts', t('基本情况')], ['history', t('往事')], ['relationship', t('关系@@people')], ['in_common', t('共同点')], ['open_threads', t('未了的事')], ['strengthening', t('可以做的事')]],
  group: [['purpose', t('是什么@@people')], ['members', t('成员')], ['dynamics', t('怎么相处')], ['themes', t('常聊的')], ['open_threads', t('未了的事')]],
}

/** 更新日期：Core 写的是不带时区的 YYYY-MM-DD，按本地日期取（new Date('YYYY-MM-DD') 按 UTC 解析，负时区会少一天）；解析不了就不显示 */
const date = (s?: string) => {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(s ?? ''); const d = m ? new Date(+m[1], +m[2] - 1, +m[3]) : null
  return d && !isNaN(+d) ? d.toLocaleDateString(locale, { year: 'numeric', month: 'short', day: 'numeric' }) : ''
}
/** 名字：Core 名单没有名字时给空（不露 slug），这里显示「未命名」 */
const nameOf = (m: { display_name?: string; nickname?: string; first_name?: string }) => familiarName(m.display_name || m.nickname || m.first_name || t('未命名@@people'))
// 旧页有时用真名作标题，只在摘要开头标明本人。其他人的描述中提到「你本人」仍保留。
const selfEntry = (name: string, summary: string) => name.trim() === '你本人' || /^你本人(?:[（(，,。:：\s]|是|$)/.test(summary.trim())
export const visibleRosterRow = (r: RosterRow) => r.kind !== 'person' || !selfEntry(nameOf(r), r.summary)

// 旧页常把取证旁白附在事实后或括号内。只删这一分句，保留同一行的其他内容。
export function peopleText(text: string) {
  text = familiarName(text)
  // 日期、主语可在旁白之前。命中后保留外层括号，旁白内部的括注随整句删除。
  const audit = /(^[ \t]*(?:[-*+][ \t]+|\d+\.[ \t]+)?|[，,；;。！？（(：:])(?:[^，,；;。！？（）()：:\n]*?(?:没有证据显示|暂无证据表明)|[ \t]*(?:目前|暂时)?(?:(?:没有|暂无|尚无|未找到|未见)证据|证据不足|无法确认(?=是否|与|用户|关系|[。；;）)]|$)))(?:（[^（）\n]*）|\([^()\n]*\)|[^，,。！？；;\n（）()])*/gm
  // “证据”在分句末尾时，只匹配否定取证的句式，保留“无法提交证据”“补交证据材料”等事实。
  const noEvidence = /(^[ \t]*(?:[-*+][ \t]+|\d+\.[ \t]+)?|[，,；;。！？（(：:])[ \t]*(?:截至[ \t\d./年月日-]+)?(?:目前|暂时|也|都)?(?:没有任何|(?:暂|尚|并)?无(?!法|需|论|关))[^，,；;。！？（）()：:\n]*?证据(?:(?:显示|表明)[^，,；;。！？（）()\n]*)?[ \t]*(?=[，,；;。！？）)]|$)/gm
  const drop = (clause: string, prefix: string, offset: number, source: string) => {
    if (/^[；;]$/.test(prefix) && /[，,]/.test(source.charAt(offset + clause.length))) return prefix
    return /^[，,；;]$/.test(prefix) ? '' : prefix
  }
  const clean = text.replace(audit, drop).replace(noEvidence, drop)
  if (clean === text) return text.trim()
  return clean
    .replace(/([；;])[，,]/g, '$1')
    .replace(/[（(][ \t]*[）)]/g, '')
    .replace(/^[^，,；;。！？：:\n]+[：:][。！？][ \t]*$/gm, '')
    .replace(/(^[ \t]*(?:[-*+][ \t]+|\d+\.[ \t]+)?|[（(。！？：:])[，,；;。]+[ \t]*/gm, '$1')
    .replace(/^[ \t]*(?:[-*+]|\d+\.)[ \t]*$/gm, '').trim()
}

// 圈子成员：Core 在 people.get 的 member_rows 里按行拆好（名字、链到人物页的 slug、说明），端上不拆 markdown
type Member = { name: string; slug?: string; sub: string }
// 无链接时整行都在 name 里，开头的本人称呼后面还可能列着其他成员。
export function memberName(name: string) {
  return peopleText(name).replace(/^你本人(?:（[^）]+）)?(?:——|：)/, '你').replace(/^你本人(?=（)/, '你')
}
const profileText = (s: string) => peopleText(s).replace(/\bUSER\.md\b/gi, lang === 'en' ? 'your profile' : '个人资料')
// GFM 会把同一段里两个 ~/ 的波浪号配成删除线。只转义路径开头，保留真正的删除线和行内代码。
export const personMarkdown = (s: string) => profileText(s).replace(/(?<![~\\`])~(?=\/)/g, '\\~')

/** 「未了的事」只显示仍未完成的条目；去掉任务框，避免列表圆点和复选框重复。 */
export const openThreads = (s: string) => personMarkdown(s.split('\n')
  .filter((line) => !/^\s*[-*+]\s+\[[xX]\]\s*/.test(line))
  .map((line) => line.replace(/^(\s*[-*+]\s+)\[ \]\s*/, '$1'))
  .join('\n'))

/** 输入停下来一会儿再用（搜索时不每敲一个字问一次 Core） */
function useSettled(v: string, ms = 250) {
  const [out, setOut] = useState(v)
  useEffect(() => { const id = setTimeout(() => setOut(v), ms); return () => clearTimeout(id) }, [v, ms])
  return out
}
/** 记忆及人物的搜索框共用图标槽和清空动作，清空后仍可直接输入。 */
export function MemorySearch({ value, onChange, label, className = '', autoFocus }: { value: string; onChange: (s: string) => void; label: string; className?: string; autoFocus?: boolean }) {
  const input = useRef<HTMLInputElement>(null)
  const clear = () => { onChange(''); input.current?.focus() }
  useEscapeConsumer(!!value, () => {
    if (!input.current || document.activeElement !== input.current) return false
    clear(); return true
  })
  return <div className={`search-box mem-search ${className}`}>
    <span className="search-ic" aria-hidden><Icon name="search" size={20} /></span>
    <input ref={input} className="input" type="search" autoFocus={autoFocus} placeholder={label} aria-label={label} value={value}
      onChange={(e) => onChange(e.target.value)} />
    {value && <button type="button" className="cn-clear" aria-label={t('清除')} title={t('清除')} onClick={clear}><Icon name="close" size={16} /></button>}
  </div>
}

/** 记忆页顶上的搜索：搜到的人和圈子（Core 那边搜名字、昵称、并进来的名字、描述） */
export function usePeopleFind(q: string, on = true) {
  const k = useSettled(q.trim())
  const enabled = on && !!k && k === q.trim()
  const r = useQuery<Paged<RosterRow>>('people.page', { part: 'find', q: k, limit: 50 }, UPDATED, enabled)
  const loading = on && !!q.trim() && (!enabled || r.loading)
  return { rows: enabled && !loading && !r.error ? r.data?.rows.filter(visibleRosterRow) ?? [] : [], loading, error: enabled && !loading && r.error, retry: r.refetch }
}

function summaryLine(summary: string) {
  const text = peopleText(summary)
  return text && <span className="t-caption mem-sub pp-clamp">{text}</span>
}

function NavRow({ name, nick, sub, onClick }: { name: string; nick?: string; sub?: string; onClick: () => void }) {
  return (
    <button className="set-row mem-person" onClick={onClick}>
      <span className="grow mem-text">
        <span className="t-body">{name}{nick && nick !== name && <span className="mem-nick">{nick}</span>}</span>
        {sub && sub !== name && sub !== nick && summaryLine(sub)}
      </span>
      <span className="set-chev"><Icon name="chev" /></span>
    </button>
  )
}
/** q：从搜索结果进详情时带上搜索词，返回时搜索框还在 */
const Row = ({ r, q }: { r: RosterRow; q?: string }) => <NavRow name={nameOf(r)} nick={familiarName(r.nickname)} sub={r.summary} onClick={() => go('memory', { [r.kind]: r.slug, q })} />

/** 「更多」：还收着 rest 个，点一次多露出一批 */
function More({ rest, unit, busy, onClick }: { rest: number; unit: 'people' | 'circles'; busy?: boolean; onClick: () => void }) {
  if (rest <= 0) return null
  return <button className="set-row pp-more" disabled={busy} onClick={onClick}>
    <span className="grow t-body">{unit === 'people' ? t('更多（还有 {0} 人）', rest) : t('更多（还有 {0} 个圈子）', rest)}</span>
    <span className="set-chev pp-more-chev"><Icon name="chev" /></span>
  </button>
}

/** 「是不是同一个人」那一问的理由标签：en.ts 不归这条 UI 改，中英成对写在组件里（i18n 构建期仍按 lang 取一种） */
const WHY_LABEL = lang === 'en' ? 'Why: ' : '理由：'

/** Core 拿不准是不是同一个人的一对：问一句，两个按钮。是 → 合成一页（之后在那个人的页上可以拆开）；不是 → 之后不再问。
 *  页上最多一条（lib/peopleGroups askSlot：只认第一条、必须有理由，多出来的忽略不排队）；动作交给 onAnswer，本地立刻移除由调用方做。
 *  导出给 web/test/peopleGroups.test.ts 直接渲染断言「只出一条」「点掉就没了」，不碰 Core。 */
export function AskSlot({ asks, dismissed, busy, onAnswer }: { asks?: readonly Ask[]; dismissed?: string[]; busy?: boolean; onAnswer: (ask: Ask, same: boolean) => void }) {
  const slot = askSlot(asks, dismissed)
  if (!slot || !visibleRosterRow(slot.ask.a) || !visibleRosterRow(slot.ask.b)) return null
  const { ask, why } = slot
  return <div className="list-rows sq set-group pp-ask pp-ask-slot">
    <div className="mem-row"><span className="grow t-body">{t('「{0}」和「{1}」是同一个人吗？', nameOf(ask.a), nameOf(ask.b))}</span></div>
    <div className="mem-row"><span className="grow t-caption pp-ask-why"><span className="pp-ask-why-label">{WHY_LABEL}</span>{why}</span></div>
    <div className="mem-row pp-ask-btns">
      <button className="btn" disabled={busy} onClick={() => onAnswer(ask, false)}>{t('不是')}</button>
      <button className="btn primary" disabled={busy} onClick={() => onAnswer(ask, true)}>{t('是同一个人')}</button>
    </div>
  </div>
}

/** 记忆页「圈子」「人物」两节：圈子在前，每个圈子一张卡（圈子自己一行 + 最近有来往的几个人 + 「更多」）；不在任何圈子里的人列在「人物」下面。
 *  每一处先只有 Core 给的前几个，点「更多」再取一页拼上；有东西收着时节里出一个搜索框，搜的时候 Core 只给命中的。一个都没有时只出「人物」和一行空态；没拉到时显示失败和重试 */
export function PeopleSection() {
  const c = useCore()
  const [find, setFind] = useState('')
  const k = useSettled(find.trim())
  const q = useQuery<Home>('people.page', k ? { part: 'home', q: k } : { part: 'home' }, UPDATED)
  const [view, setView] = useState<Home | null>(q.data)
  useEffect(() => { if (q.data) setView(q.data) }, [q.data])  // 第一屏换了（搜索词变了、名单更新了）：从头来
  const [busy, setBusy] = useState('')
  // 顶上那一问：本地已经点掉的 pair_id（点了「不是」立刻消失，不等 Core 回来；people.updated 到了再校正）
  const [dismissed, setDismissed] = useState<string[]>([])
  const [answering, setAnswering] = useState(false)
  if (!view && q.error) return <section aria-label={t('人物')}><h2 className="t-section">{t('人物')}</h2><ErrorState compact onRetry={() => q.refetch()} /></section>
  if (!view) return null
  const searching = k !== ''
  const keepOut = (pair_id: string, back = false) => setDismissed((d) => (back ? d.filter((x) => x !== pair_id) : d.includes(pair_id) ? d : [...d, pair_id]))
  const answerAsk = async (a: Ask, same: boolean) => {
    keepOut(a.pair_id)                         // 本地立刻移除：按钮不再挂在页上等 Core
    setAnswering(true)
    try {
      await c.request('people.same', { pair_id: a.pair_id, same })
      if (same) toast(t('已合成一页'), { tone: 'ok' })
      setView((v) => (v ? withoutAsk(v, a.pair_id) : v))   // 数据里也拿掉；随后的 people.updated 照旧整体校正
    }
    catch { toast(t('没能保存，稍后再试'), { tone: 'bad' }); keepOut(a.pair_id, true); q.refetch() }
    finally { setAnswering(false) }
  }
  const more = async (part: 'circles' | 'loose' | 'members', slug = '') => {
    const have = part === 'circles' ? view.circles.rows.length : part === 'loose' ? view.loose.rows.length : view.circles.rows.find((x) => x.slug === slug)?.members.rows.length ?? 0
    setBusy(part + slug)
    try {
      const r = await c.request<Paged<RosterRow> | Paged<CircleRow>>('people.page', { part, offset: have, ...(slug ? { slug } : {}), ...(k ? { q: k } : {}) })
      setView((v) => !v ? v : part === 'circles' ? { ...v, circles: append(v.circles, r as Paged<CircleRow>) }
        : part === 'loose' ? { ...v, loose: append(v.loose, r as Paged<RosterRow>) } : appendMembers(v, slug, r as Paged<RosterRow>))
    }
    catch { toast(t('没加载出来，稍后再试'), { tone: 'bad' }) }
    finally { setBusy('') }
  }
  const { circles, loose } = view
  // 翻页仍按收到的原始行数取 offset，不能让过滤掉的本人占用下一页的名额。
  const contacts = loose.rows.filter(visibleRosterRow)
  const hasContacts = contacts.length > 0 || rest(loose) > 0
  const search = (view.folded || searching || find !== '') && (
    <MemorySearch className="pp-find" label={t('找人或圈子')} value={find} onChange={setFind} />
  )
  if (searching && !circles.total && !hasContacts) return <section aria-label={t('人物')}>
    <div className="pp-head"><h2 className="t-section">{t('人物')}</h2>{search}</div>
    <p className="t-body mem-muted">{t('没有找到「{0}」', k)}</p>
  </section>
  // 只有这一处：不在两节里各画一遍，也不按数组挨个画（旧 Core 的历史 ask 行会堆满首页）
  const ask = !searching && <AskSlot asks={view.ask} dismissed={dismissed} busy={answering} onAnswer={(a, same) => void answerAsk(a, same)} />
  return <>
    {ask}
    {circles.total > 0 && <section aria-label={t('圈子')}>
      <div className="pp-head"><h2 className="t-section">{t('圈子')}</h2>{search}</div>
      {circles.rows.map((row) => <div key={row.slug} className="list-rows sq set-group pp-circle">
        <button className="set-row mem-person pp-circle-head" onClick={() => go('memory', { group: row.slug })}>
          <span className="grow mem-text"><span className="t-body pp-circle-name">{nameOf(row)}</span>{summaryLine(row.summary)}</span>
          <span className="set-chev"><Icon name="chev" /></span>
        </button>
        {row.members.rows.filter(visibleRosterRow).map((r) => <Row key={r.slug} r={r} />)}
        <More rest={rest(row.members)} unit="people" busy={busy === 'members' + row.slug} onClick={() => void more('members', row.slug)} />
      </div>)}
      {rest(circles) > 0 && <div className="list-rows sq set-group"><More rest={rest(circles)} unit="circles" busy={busy === 'circles'} onClick={() => void more('circles')} /></div>}
    </section>}
    {(hasContacts || !circles.total) && <section aria-label={t('人物')}>
      <div className="pp-head"><h2 className="t-section">{t('人物')}</h2>{!circles.total && search}</div>
      {!hasContacts ? <p className="t-body mem-muted">{t('暂无人物')}</p>
        : <div className="list-rows sq set-group">{contacts.map((r) => <Row key={r.slug} r={r} />)}<More rest={rest(loose)} unit="people" busy={busy === 'loose'} onClick={() => void more('loose')} /></div>}
    </section>}
  </>
}

/** 搜索结果与记忆首页一样，圈子、人物各有自己的标题。 */
export function PeopleHits({ rows, q }: { rows: RosterRow[]; q: string }) {
  return (['group', 'person'] as const).map((kind) => {
    const hits = rows.filter((r) => r.kind === kind)
    return hits.length > 0 && <section key={kind}>
      <h2 className="t-section">{kind === 'group' ? t('圈子') : t('人物')}</h2>
      <div className="list-rows sq set-group">{hits.map((r) => <Row key={r.slug} r={r} q={q} />)}</div>
    </section>
  })
}

/** 「TA 和另一个人是同一个人」：搜出那个人，点一下把那一页并进这一页（不调模型，之后可以拆开） */
function MergePick({ slug, onClose, onDone }: { slug: string; onClose: () => void; onDone: () => void }) {
  const c = useCore()
  const [s, setS] = useState('')
  const [busy, setBusy] = useState(false)
  const people = usePeopleFind(s)
  const rows = people.rows.filter((r) => r.kind === 'person' && r.slug !== slug)
  const pick = async (src: string) => {
    setBusy(true)
    try { await c.request('people.merge', { src, dst: slug }); toast(t('已合成一页'), { tone: 'ok' }); onDone() }
    catch { toast(t('没能保存，稍后再试'), { tone: 'bad' }); setBusy(false) }
  }
  return <Dialog title={t('把哪个人并进来？')} onClose={() => !busy && onClose()}>
    <MemorySearch autoFocus label={t('搜名字')} value={s} onChange={setS} />
    {s.trim() !== '' && (people.loading ? <p role="status">{t('加载中…')}</p> : people.error ? <ErrorState compact onRetry={people.retry} /> : rows.length ? <div className="list-rows sq set-group pp-pick">{rows.map((r) => (
      <button key={r.slug} className="set-row mem-person" disabled={busy} onClick={() => void pick(r.slug)}>
        <span className="grow mem-text"><span className="t-body">{nameOf(r)}{r.nickname && familiarName(r.nickname) !== nameOf(r) && <span className="mem-nick">{familiarName(r.nickname)}</span>}</span>
          {summaryLine(r.summary)}</span>
      </button>))}</div> : <p className="t-body mem-muted">{t('没有找到「{0}」', s.trim())}</p>)}
  </Dialog>
}

/** 详情页：名字 + 摘要 + 更新于；各节（空节不显示）；底部「忘掉这个人 / 圈子」 */
export function PersonPage({ kind, slug, head }: { kind: PKind; slug: string; head: (title: string, back: () => void) => ReactNode }) {
  const c = useCore()
  const { q: rq } = useRoute()
  const from = rq.get('from') ?? '', sq = rq.get('q') ?? undefined
  const q = useQuery<{ page: Page | null }>('people.get', { kind, slug }, UPDATED)
  const [ask, setAsk] = useState(false)
  const [busy, setBusy] = useState(false)
  const [picking, setPicking] = useState(false)
  const split = async (pair_id: string) => {
    setBusy(true)
    try { await c.request('people.split', { pair_id }); toast(t('已拆开'), { tone: 'ok' }); q.refetch() }
    catch { toast(t('没能保存，稍后再试'), { tone: 'bad' }) }
    finally { setBusy(false) }
  }
  // 返回：从圈子成员进来回那个圈子，从搜索进来回搜索结果，否则回记忆页
  const back = () => router.back({ page: 'memory', q: { group: from.startsWith('group:') ? from.slice(6) : undefined, q: sq } })
  const p = q.data?.page
  const title = p ? nameOf(p.meta) : kind === 'person' ? t('人物') : t('圈子')
  const nick = familiarName(p?.meta.nickname ?? '')
  const nickname = nick !== title ? nick : ''
  const description = profileText(p?.meta.summary ?? '')
  const summary = description !== title && description !== nickname ? description : ''
  const updated = date(p?.meta.updated)
  const forget = async () => {
    setBusy(true)
    try {
      // 人：Core 复查过还有没有提到 TA（verified_clean）才说「已忘掉」；目标、提醒、点子里的不会自动改，照实告诉用户
      const r = await c.request<{ verified_clean?: boolean; followups?: boolean }>('people.forget', { kind, slug })
      if (kind === 'person' && r?.verified_clean === false) toast(t('页已删掉，但还有地方提到 TA，可以在聊天里让我再找找'))
      else if (kind === 'person' && r?.followups) toast(t('已忘掉。目标、提醒或点子里还提到 TA，可以去那里改'), { tone: 'ok' })
      else toast(t('已忘掉'), { tone: 'ok' })
      back()
    }
    catch { toast(t('没能忘掉，稍后再试'), { tone: 'bad' }); setBusy(false); setAsk(false) }
  }
  const mem = (p && kind === 'group' ? p.member_rows ?? [] : [])
    .map((m) => ({ ...m, name: m.slug ? familiarName(m.name) : memberName(m.name) }))
    .filter((m) => m.name && !selfEntry(m.name, m.sub))
  const section = (k: string) => personMarkdown(p?.sections[k] ?? '')
  const sectionText = (k: string) => k === 'open_threads' ? openThreads(p?.sections[k] ?? '') : section(k)
  const secs = p ? SECTIONS[kind].filter(([k]) => (k === 'members' ? mem.length > 0 : sectionText(k).trim())) : []
  return (
    <div className="page-inner settings cn mem">
      {head(title, back)}
      {!q.data && q.loading ? <div className="list-rows sq set-group" aria-hidden><div className="mem-row"><i className="skel" style={{ width: '60%' }} /></div></div>
        : !q.data && q.error ? <ErrorState page onRetry={() => q.refetch()} />
        : !p ? <p className="t-body mem-muted">{kind === 'person' ? t('这个人的记录已经不在了。') : t('这个圈子的记录已经不在了。')}</p>
        : <>
          {(nickname || summary || updated) && <div className="pp-overview">
            {nickname && <span className="t-list">{nickname}</span>}
            {summary && <p className="t-body mem-person-sum">{summary}</p>}
            {updated && <div className="t-caption">{t('更新于 {0}', updated)}</div>}
          </div>}
          {secs.map(([k, label]) => (
            <section key={k} aria-label={label}>
              <h2 className="t-section">{label}</h2>
              {k === 'members' ? (
                <div className="list-rows sq set-group">{mem.map((m, i) => m.slug
                  ? <NavRow key={i} name={m.name} sub={m.sub} onClick={() => go('memory', { person: m.slug, from: 'group:' + slug, q: sq })} />
                  : <div key={i} className="mem-row"><div className="grow mem-text md t-body mem-person-md" dangerouslySetInnerHTML={{ __html: md(m.name) }} /></div>)}</div>
              ) : (
                <div className="list-rows sq set-group mem-card"><div className="mem-card-in md t-body mem-person-md"
                  dangerouslySetInnerHTML={{ __html: md(sectionText(k)) }} /></div>
              )}
            </section>
          ))}
          {kind === 'person' && (p.merged?.length ?? 0) > 0 && <section aria-label={t('合并进来的')}>
            <h2 className="t-section">{t('合并进来的')}</h2>
            <div className="list-rows sq set-group">{p.merged!.map((m) => <div key={m.pair_id} className="mem-row">
              <span className="grow t-body">{nameOf(m)}</span>
              <button className="btn" disabled={busy} onClick={() => void split(m.pair_id)}>{t('拆开')}</button>
            </div>)}</div>
          </section>}
          <div className="list-rows sq set-group">
            {kind === 'person' && <button className="set-row" onClick={() => setPicking(true)}><span className="grow t-body">{t('TA 和另一个人是同一个人')}</span><span className="set-chev"><Icon name="chev" /></span></button>}
            <button className="set-row mem-danger" onClick={() => setAsk(true)}><span className="grow t-body">{kind === 'person' ? t('忘掉这个人') : t('忘掉这个圈子')}</span></button>
          </div>
        </>}
      {picking && <MergePick slug={slug} onClose={() => setPicking(false)} onDone={() => { setPicking(false); q.refetch() }} />}
      {ask && (
        <Dialog title={kind === 'person' ? t('忘掉这个人？') : t('忘掉这个圈子？')} onClose={() => !busy && setAsk(false)}>
          <p className="t-body" style={{ margin: '0 0 16px' }}>{kind === 'person' ? t('忘掉后，TA 的页会删掉，记忆、日记、待办、答应过的事和我对你的了解里提到 TA 的内容也一起删掉，以后整理时不会再记回来。目标、提醒和点子里提到 TA 的不会自动改，聊天记录也还在。') : t('忘掉后，这个圈子的页会删掉，以后整理时也不会再建。圈子里的人和记忆里的其他内容不受影响，聊天记录也还在。')}</p>
          <div className="row" style={{ justifyContent: 'flex-end' }}>
            <button className="btn" onClick={() => setAsk(false)} disabled={busy}>{t('取消')}</button>
            <button className="btn danger" onClick={forget} disabled={busy}>{t('忘掉')}</button>
          </div>
        </Dialog>
      )}
    </div>
  )
}
