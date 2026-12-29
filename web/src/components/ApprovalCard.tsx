// 聊天里的审批卡（specs/cards-approval.md）：只有两类，对外发送（send）和付款（payment）；只渲染 Core 给的 card，不读原始参数。
// 卡插在发起它的那条助手消息后面（Chat.tsx）；待批：拒绝 / 这次允许，下面直接列放权按钮（以后发给 X 都直接发 / 以后所有邮件都直接发…，
// 一次点击，design.md §6.5 同意原则），更多选项里是始终拒绝和按定时任务 / 点子的范围；决定后原位收成一行状态；超时显示已过期。
// 卡上带 card.rule 的是「规则确认卡」（Core 的 permissions.grant 只出卡、点了才记下授权）：走 RuleApprovalCard，不按渠道拼「发送给…」。
// 触屏：主按钮两列等宽、放权按钮整行；鼠标设备（styles.css「审批卡 · 桌面」）：卡宽同气泡，主按钮靠右并排，放权按钮缩成一行小按钮，仍然一次点击。
import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { HISTORIC_PREFIXES } from '../lib/codes.generated'
import { Icon } from './Icon'
import { ImageViewer } from './ChatMedia'
import { Menu, toast } from './ui'
import { CoreError, useTicketSrc } from '../lib/client'
import { useCore, useIdentity } from '../lib/core'
import { locale, t as tr } from '../lib/i18n'
import type { Approval, ApprovalCardData } from '../lib/types'
import { useModule } from '../lib/modules'
import { WorkflowApproval } from './WorkflowCards'
import { ModuleAskCard } from './ModuleSwitchCards'
import { DangerApprovalCard } from './DangerApprovalCard'
import { RuleApprovalCard } from './RuleApprovalCard'
import { DoneRow } from './DoneRow'
import { batchLabel, grantOptions, grantedText, moreOptions, optionIdOf, optionOf, payStageText } from '../lib/approvalOptions'
import { withOutcome } from '../lib/approvalOutcome'
import { ruleOf, ruleStatusLine, ruleTitle } from '../lib/ruleCard'
import { linesChangedNote, payView } from '../lib/payCard'
import { canChangeQty, canDrop, canUncheck, defaultPicks, keepOf, lineSubtotal, picksTotal, QTY_MAX, QTY_MIN, sameAsDefault, setLineQty, toggleLine, type LinePick } from '../lib/payLines'
import { useEscapeConsumer } from '../lib/useLayer'

const CHANNEL: Record<string, string> = { email: tr('邮件'), sms: tr('短信'), message: tr('消息'), call: tr('电话'), notification: tr('通知回复'), connector: tr('服务') }

/** 金额：minor 按币种的小数位换算（JPY / KRW 是 0 位）；没给币种时只显示数字、最多两位小数（两端一致，不猜币种） */
export const money = (minor: number | null | undefined, cur: string, amount?: number | null) => {
  if (minor == null && amount == null) return ''
  let f: Intl.NumberFormat
  try { f = new Intl.NumberFormat(locale, cur ? { style: 'currency', currency: cur } : { maximumFractionDigits: 2 }) } catch { f = new Intl.NumberFormat(locale, { maximumFractionDigits: 2 }) }
  const digits = cur ? (f.resolvedOptions().maximumFractionDigits ?? 2) : 2
  const v = minor != null ? minor / 10 ** digits : amount!
  return f.format(v)
}

const isSchedule = (c: ApprovalCardData) => c.category === '定时任务' || c.category === 'Scheduled task'
const LEGACY_BRAND_ALT = HISTORIC_PREFIXES.map(p => p[0] + p.slice(1).toLowerCase()).join('|')
const LEGACY_BRAND_RE = new RegExp(`(?<![A-Za-z0-9_./@+\\\\-])(?:${LEGACY_BRAND_ALT})(?=\\.(?:\\s|$)|[^A-Za-z0-9_./@+\\\\-]|$)`, 'g')
const FOLLOWUP_PREFIX_RE = new RegExp(`^\\s*这是\\s+(?:${LEGACY_BRAND_ALT}|Familiar)\\s+自己建的跟进：.*?不写提醒、问候、汇总。\\s*`, 'is')

// 历史审批读的是建卡时的快照。对齐 schedule_card.py 的品牌边界和跟进指令，只处理展示文字。
function scheduleText(value: string): string {
  const text = value.replace(LEGACY_BRAND_RE, 'Familiar')
    .replace(FOLLOWUP_PREFIX_RE, '')
    .replace(/日志出现\s*\[(\d+)\/\1\]\s*全部跑完/g, '全部 $1 项跑完')
    .replace(/读到某项\s*rc\s*非\s*0\s*并已告诉他/gi, '有一项执行失败且已通知你')
  if (!/nothing_to_do|device_id\s*=|\btail\s|\.log\b/i.test(text)) return text
  return text.split(/(?<=[。！？!?;；])|(?<=\.)\s+|\r?\n+/)
    // 有些快照把路径写在命令前（…上看 /tmp/xxx.log：tail 看最后几行…）。
    .filter(part => !/\bnothing_to_do\b|\.log\s*[:：]\s*tail\b/i.test(part))
    .map(part => part.trim()
      .replace(/(?:\bon\s+|在\s*)?\bdevice_id\s*=\s*[^\s,，;；。!?）)]+(?:\s*上)?/gi, '')
      .replace(/(?:^|(?:执行|运行|run|execute)\s+)tail\s+(?:-\S+\s+|\d+\s+)*(?:[~/.]|[A-Za-z]:[\\/])[^\s。！？!?;；]*/gi, '')
      .replace(/(?:[A-Za-z]:[\\/]|~?\/|\.\.?\/)[^\s。！？!?;；，,]*?\.log\b/gi, tr('日志'))
      .trim())
    .filter(part => !/^(?:执行|运行|run|execute|check|inspect)?[\s。！？!?;.；]*$/i.test(part))
    .join(' ').replace(/\s+/g, ' ').trim()
}

/** 卡片标题：(类别, 一句话)。取不到收件人 / 商户 / 站点时换成不带对象的句子，不出现残缺句 */
export function titleOf(c: ApprovalCardData, name: string): [string, string] {
  if (c.kind === 'payment') {
    const m = c.domain || c.merchant // 照 Muse ios-02：标题里写域名，商户名在商户行
    const s = payStageText(c.stage, name, m || '')
    return [s.cat, s.head]
  }
  if (c.headline) return [c.category || tr('服务操作'), isSchedule(c) ? scheduleText(c.headline) : c.headline]
  const who = c.recipient_display || c.recipient || ''
  switch (c.channel) {
    case 'email': return [tr('发邮件'), who ? tr('{0} 想给 {1} 发一封邮件', name, who) : tr('{0} 想发一封邮件', name)]
    case 'sms': return [tr('发短信'), who ? tr('{0} 想给 {1} 发短信', name, who) : tr('{0} 想发短信', name)]
    case 'call': return [tr('打电话'), who ? tr('{0} 想打给 {1}', name, who) : tr('{0} 想打电话', name)]
    // 网页提交 / 上传也属于「对外发送」（只有发送、付款两类）；类别统一，一句话里说清是提交还是上传
    case 'web': return [tr('对外发送@@approval'), c.attachments?.length
      ? (who ? tr('{0} 想把文件上传到 {1}', name, who) : tr('{0} 想把文件上传到网站', name))
      : (who ? tr('{0} 想在 {1} 替你提交', name, who) : tr('{0} 想在网站上替你提交', name))]
    case 'notification': return [tr('回复通知'), who ? tr('{0} 想回复 {1} 的通知', name, who) : tr('{0} 想回复一条通知', name)]
    case 'connector': return [tr('服务操作'), who ? tr('{0} 想在 {1} 上执行一项操作', name, who) : tr('{0} 想执行一项服务操作', name)]
    // 手机操作器在某个 App 里要点会对外生效的按钮（Core phone.task.tap）：写清哪个 App、哪个按钮
    case 'device': return [tr('移除设备'), tr('{0} 想移除设备「{1}」', name, who)]
    // 读过外来内容的这一轮里，命令要访问内网 / 本机地址（Core lan_guard）
    case 'local_net': return [tr('访问内网'), who ? tr('{0} 想用命令访问 {1}', name, who) : tr('{0} 想用命令访问内网 / 本机地址', name)]
    case 'app': return [tr('在手机 App 里操作'), who ? tr('{0} 想在「{1}」点「{2}」', name, who, c.intent || '') : tr('{0} 想在手机上点「{1}」', name, c.intent || '')]
    default: return [tr('发消息'), who ? tr('{0} 想给 {1} 发消息', name, who) : tr('{0} 想发消息', name)]
  }
}

/** 卡上改写过、还没决定的正文（「全部允许」也按它发，CA-14） */
export const drafts = new Map<string, string>()

function sourceLine(a: Approval): string | null {
  const via = a.card?.via
  if (via?.kind === 'workflow') return via.title ? tr('工作流步骤「{0}」在等你确认这一步', via.title) : tr('工作流步骤在等你确认这一步')
  if (via) return via.title ? tr('后台子任务「{0}」在等你确认这一步', via.title) : tr('后台子任务在等你确认这一步')
  const s = a.source
  if (!s) return null
  if (s.kind === 'schedule') return s.title ? tr('来自定时任务「{0}」', s.title) : tr('来自定时任务')
  if (s.kind === 'idea') return s.title ? tr('来自点子「{0}」', s.title) : tr('来自点子')
  if (s.kind === 'feed') return tr('来自动态')
  if (s.kind === 'proactive') return tr('来自主动提醒')
  return null
}

/** 决定后的状态行（CA-15/CA-16）；Core 给了 decided_where（在哪儿、谁定的）就接在后面。
 *  规则确认卡（card.rule）按「这条规则记没记下」说，不按渠道说「已发送 / 没有发送」（lib/ruleCard） */
export function statusLine(a: Approval, name = 'mili'): { icon: string; text: string } | null {
  const r = ruleOf(a.card)
  if (r) return ruleStatusLine(a, r)
  const st = decidedLine(a, name)
  return withOutcome(a, st && a.decided_where && a.status !== 'timed_out' ? { ...st, text: `${st.text} · ${a.decided_where}` } : st)
}

function decidedLine(a: Approval, name: string): { icon: string; text: string } | null {
  const c = a.card, pay = a.kind === 'payment', who = c.recipient_display || c.recipient || ''
  const src = a.source?.kind
  // 网页卡（channel=web）：提交 / 上传，不说“发送”（tools-subagent-prompts §6.3）
  const web = c.channel === 'web', upload = web && !!c.attachments?.length, inApp = c.channel === 'app', device = c.channel === 'device', localNet = c.channel === 'local_net'
  const granted = grantedText(a)
  const done = payStageText(c.stage, name, '')
  if (a.status === 'timed_out' && a.stop_reason) return { icon: 'clock', text: a.stop_reason } // 关掉功能时作废的卡：Core 写好「因功能关闭停止」
  if (a.status === 'timed_out') return { icon: 'clock', text: pay ? done.expired : device ? tr('已过期，没有移除。') : localNet ? tr('已过期，没有执行。') : inApp ? tr('已失效，没有点。这次手机任务已经结束或审批过期。')
    : upload ? tr('已过期，没有上传。需要的话让 {0} 再试一次。', name) : web ? tr('已过期，没有提交。需要的话让 {0} 再试一次。', name)
      : tr('已过期，没有发送。需要的话让 {0} 再试一次。', name) }
  if (a.status === 'denied') {
    if (pay) return { icon: 'close', text: done.denied }
    if (a.decision === 'deny_always' && granted) return { icon: 'close', text: tr('已拒绝 · {0}', granted) }
    if (a.decision === 'deny_always' && who) return { icon: 'close', text: web ? tr('已拒绝 · 始终拒绝这个网站') : tr('已拒绝 · 以后不再发给 {0}', who) }
    if (a.decision === 'deny_session' && src === 'schedule') return { icon: 'close', text: tr('已拒绝 · 这个定时任务以后不再发送') }
    return { icon: 'close', text: device ? tr('已拒绝，设备保留') : localNet ? tr('已拒绝，没有执行') : upload ? tr('已拒绝，没有上传') : web ? tr('已拒绝，没有提交') : inApp ? tr('已拒绝，没有点') : tr('已拒绝，没有发送') }
  }
  if (a.status === 'approved') {
    if (pay) return { icon: 'check', text: done.allowed }
    let t = tr('已批准@@approval')
    if (a.decision === 'allow_always' && granted) t = tr('已批准 · {0}', granted)
    else if (a.decision === 'allow_always' && inApp) t = tr('已批准 · {0}', tr('这件事里同类的都不再问')) // batch 只在这次任务里有效，Core 不回 granted
    else if (a.decision === 'allow_always' && who) t = web ? tr('已批准 · 始终允许这个网站') : tr('已批准 · 始终允许发给 {0}', who)
    else if (a.decision === 'allow_session') t = src === 'schedule' ? tr('已批准 · 这个定时任务以后不再询问') : src === 'idea' ? tr('已批准 · 这个点子以后不再询问')
      : src === 'feed' ? tr('已批准 · 动态以后不再询问') : tr('已批准 · 只对这个任务')
    return { icon: 'check', text: a.edited ? t + tr(' · 按你改写的内容') : t }
  }
  return null
}

function Body({ text }: { text: string }) {
  const [open, setOpen] = useState(false)
  const [over, setOver] = useState(false)
  const ref = useRef<HTMLDivElement>(null)
  useLayoutEffect(() => { const el = ref.current; if (el && !open) setOver(el.scrollHeight > el.clientHeight + 1) }, [text, open])
  return (
    <dd>
      <div ref={ref} className={`ap-text ${open ? '' : 'clamp'}`}>{text}</div>
      {(over || open) && <button className="link-btn" onClick={() => setOpen(!open)}>{open ? tr('收起@@approval') : tr('展开')}</button>}
    </dd>
  )
}

type Keep = { index: number; qty: number }[]
/** optionId：这次点的那个选项的 id（Core 按它取决定 / 范围 / 寿命，端上不自己拼；老 Core 不认就忽略，scope 照旧带着当声明） */
type OnDecide = (decision: string, body?: string, scope?: string, keep?: Keep, optionId?: string) => Promise<void>

export function ApprovalCard({ a, onDecide }: { a: Approval; onDecide: OnDecide }) {
  const wfOn = useModule('workflows')
  if (a.card?.kind === 'module') return <ModuleAskCard a={a} onDecide={(d) => onDecide(d)} />
  if ((a.card as any)?.kind === 'workflow') return wfOn ? <WorkflowApproval a={a} onDecide={(d, scope) => onDecide(d, undefined, scope)} /> : null // 工作流模块关着不显示
  // 规则确认卡（card.rule）：「以后……不用问 / 以后都不做」，危险命令的类也在这一支（它记的是这一类，不是执行这一次）
  if (ruleOf(a.card)) return <RuleApprovalCard a={a} onDecide={onDecide} />
  if (a.card?.kind === 'danger') return <DangerApprovalCard a={a} onDecide={onDecide} /> // 危险命令卡（T-041）
  return <SendApprovalCard a={a} onDecide={onDecide} />
}

/** 付款卡的逐样商品行：可改时每行勾选 + 数量加减；只读时（不可改 / 已决定）去掉的行划掉 */
function PayLines({ c, picks, setPicks, editable, disabled }: { c: ApprovalCardData; picks: LinePick[]; setPicks: (p: LinePick[]) => void; editable: boolean; disabled: boolean }) {
  const lines = c.lines!, cur = c.currency || ''
  return (
    <ul className="ap-lines" aria-label={tr('商品')}>
      {lines.map((l, i) => {
        const p = picks[i] ?? { keep: l.keep, qty: l.qty }
        const sub = lineSubtotal(l, p)
        const lock = !canDrop(l) ? tr('这一样没有价格，不能去掉或改数量') : p.keep && !canUncheck(lines, picks, i) ? tr('至少要留一样') : undefined
        return (
          <li key={i} className={p.keep ? '' : 'off'}>
            {editable && <input type="checkbox" checked={p.keep} disabled={disabled || !!lock} title={lock} aria-label={tr('留下「{0}」', l.name)} onChange={() => setPicks(toggleLine(lines, picks, i))} />}
            <div className="grow">
              <div className="ap-line-name">{l.name}</div>
              {!!l.spec && <div className="t-caption">{l.spec}</div>}
              {!!l.note && <div className="t-caption ap-line-note">{l.note}</div>}
            </div>
            <div className="ap-line-side">
              {editable && canChangeQty(l) && p.keep ? (
                <span className="ap-qty">
                  <button type="button" disabled={disabled || p.qty! <= QTY_MIN} aria-label={tr('「{0}」少一件', l.name)} onClick={() => setPicks(setLineQty(lines, picks, i, p.qty! - 1))}>−</button>
                  <span aria-live="polite">{p.qty}</span>
                  <button type="button" disabled={disabled || p.qty! >= QTY_MAX} aria-label={tr('「{0}」多一件', l.name)} onClick={() => setPicks(setLineQty(lines, picks, i, p.qty! + 1))}>+</button>
                </span>
              ) : p.qty != null && <span className="t-caption">×{p.qty}</span>}
              {sub != null && <span className="ap-line-sub">{money(sub, cur)}</span>}
            </div>
          </li>
        )
      })}
    </ul>
  )
}

function SendApprovalCard({ a, onDecide }: { a: Approval; onDecide: OnDecide }) {
  const c = a.card
  const core = useCore()
  const { name } = useIdentity()
  const pay = a.kind === 'payment'
  const pending = a.status === 'pending'
  const original = c.edited_body ?? c.body ?? ''
  const [body, setBodyRaw] = useState(drafts.get(a.approval_id) ?? original)
  const setBody = (v: string) => { setBodyRaw(v); if (v !== (c.body ?? '') && v.trim()) drafts.set(a.approval_id, v); else drafts.delete(a.approval_id) }
  const [view, setView] = useState(false)
  const [editing, setEditing] = useState(false)
  // 编辑态先于浮层栈消费 Esc（spec §2.1 的 P1）：只收起编辑、保留改写，不当成拒绝，也不穿透去关外层浮层 / 退页
  useEscapeConsumer(editing, () => { setEditing(false); return true })
  const [busy, setBusy] = useState<string | null>(null)
  const ta = useRef<HTMLTextAreaElement>(null)
  const changed = body !== (c.body ?? '')
  const lines = pay && c.lines?.length ? c.lines : null
  const linesEditable = !!lines && pending && !!c.lines_editable
  const linesKey = lines ? JSON.stringify(lines) : ''
  const [picks, setPicks] = useState<LinePick[]>(() => defaultPicks(lines ?? []))
  useEffect(() => { setPicks(defaultPicks(lines ?? [])) }, [linesKey]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { if (editing) { const el = ta.current!; el.focus(); el.setSelectionRange(el.value.length, el.value.length) } }, [editing])
  useLayoutEffect(() => { const el = ta.current; if (el) { el.style.height = 'auto'; el.style.height = Math.min(el.scrollHeight + 2, 320) + 'px' } }, [body, editing])
  const decide = async (d: string, scope?: string) => {
    const allow = d.startsWith('allow')
    if (allow && changed && !body.trim()) { toast(tr('正文不能为空'), { tone: 'bad' }); return }
    setBusy(scope ? d + ':' + scope : d)
    // 付款卡改了留哪几样 / 几件才带 keep（不可改的卡带 keep Core 会拒）；从不发金额
    const keep = allow && linesEditable && !sameAsDefault(lines!, picks) ? keepOf(lines!, picks) : undefined
    try { await onDecide(d, allow && changed ? body : undefined, scope, keep, optionIdOf(a, d, scope)); drafts.delete(a.approval_id) }
    catch (e) { if (!(e instanceof CoreError && e.code === 'not_pending')) toast(tr('没能提交，请再试一次'), { tone: 'bad' }) }
    finally { setBusy(null) }
  }
  const [cat, head] = titleOf(c, name)
  const who = c.recipient_display || c.recipient || ''
  const st = statusLine(a, name)
  const schedule = isSchedule(c)
  const fields = schedule ? c.fields?.filter(f => pending || (f.label !== '下一次' && f.label !== 'Next run'))
    .map(f => ({ ...f, value: scheduleText(f.value) })).filter(f => f.value) : c.fields
  // 放权按钮直接摆在卡上（一次点击）：以后发给这个人 / 以后这个渠道 / 这个网站 / 这个服务都直接做；付款没有。
  // 「这次允许」本身就覆盖这件事余下的部分（这一轮、这个浏览器任务、和同一个人的连续往来），所以聊天来源不再有「只对这个任务允许」。
  // 更多选项：定时任务 / 点子 / 动态来源的「对这个…始终允许」，以及始终拒绝（与允许共存时拒绝优先）。
  const web = c.channel === 'web'
  const grants = pay ? [] : grantOptions(a)
  // 更多选项的文字、哪些存在都由 Core 的 options 给；没有文字的选项不显示
  const more = pay || !pending ? [] : moreOptions(a).map((o, i, all) => ({ label: o.label, danger: o.decision.startsWith('deny'), sep: o.decision.startsWith('deny') && (i === 0 || !all[i - 1].decision.startsWith('deny')), onSelect: () => decide(o.decision, o.scope) }))
  const optDeny = optionOf(a, 'deny'), optAllow = optionOf(a, 'allow_once'), optDismiss = optionOf(a, 'dismiss')
  // B8 收尾：商户页截图走一次性票据（地址里没有令牌）；外站截图原样；看图器拿路径自己再换一张
  const shotPath = c.screenshot_url && !/^https?:/.test(c.screenshot_url) ? c.screenshot_url : ''
  const shotTicket = useTicketSrc(core, shotPath)
  const shot = shotPath ? shotTicket || null : (c.screenshot_url || null)
  const canEdit = pending && !pay && c.editable && !!c.body
  const pv = pay ? payView(a, name, money) : null
  const edited = linesEditable && !sameAsDefault(lines!, picks)
  const total = edited ? money(picksTotal(c, picks) ?? c.amount_minor, c.currency || '', c.amount) : ''
  return (
    <section className={`approval sq ${pending ? '' : 'decided'}`} aria-label={`${cat} · ${head}`}
      onKeyDown={(e) => {
        // 快捷键只按卡上真有的那个「这次允许」：Core 没下发这个选项就什么也不做，不发一个必被拒的请求（S10-F4）
        // Esc 不在元素上处理（会漏出编辑态，也拦不住层）：编辑态交给上面的 useEscapeConsumer
        if (editing && e.key === 'Enter' && (e.metaKey || e.ctrlKey)) { e.preventDefault(); if (optAllow) decide('allow_once') }
      }}>
      <div className="head">
        <Icon name={pay ? 'cart' : 'plane'} size={24} />
        <div className="grow">
          <h3 className="t-card-title">{cat} · {head}</h3>
          {sourceLine(a) && <div className="t-caption">{sourceLine(a)}</div>}
        </div>
      </div>
      {pay ? (
        <>
          <p className="t-caption ap-note">{pv!.notice}</p>
          {/* 照 Muse ios-02：截图右下角叠「核对订单 ↗」回商户页；没有截图时单独一行 */}
          {shot ? (
            <div className="ap-shot-wrap">
              <button type="button" className="ap-shot" onClick={() => setView(true)} aria-label={tr('查看大图')}><img src={shot} alt={tr('商户页面截图')} /></button>
              {!!c.url && <a className="ap-review" href={c.url} target="_blank" rel="noopener noreferrer">{tr('核对订单')}<Icon name="ext" size={14} /></a>}
            </div>
          ) : !!c.url && <a className="link-btn ap-review-line" href={c.url} target="_blank" rel="noopener noreferrer">{tr('核对订单')}<Icon name="ext" size={14} /></a>}
          {view && shot && <ImageViewer img={{ url: shotPath || shot, alt: tr('商户页面截图') }} onClose={() => setView(false)} />}
          {/* 逐行照 Core 的 card.rows 排（商品 / 金额 / 地址 / 时效…，lib/payCard.ts），和 Android 同一套；有逐样商品行时商品那一行画成可改的列表 */}
          <dl className="ap-fields ap-pay-rows">
            {pv!.rows.map((r, i) => {
              const live = r.key === 'amount' && edited
              return (
                <div key={i} className={r.tone === 'warn' ? 'warn' : undefined}>
                  <dt>{r.label}</dt>
                  <dd>
                    {r.key === 'items' && lines
                      ? <PayLines c={c} picks={linesEditable ? picks : defaultPicks(lines)} setPicks={setPicks} editable={linesEditable} disabled={!!busy} />
                      : r.key === 'amount' ? <strong className="ap-amount" aria-live="polite">{live ? total || r.value : r.value}</strong>
                        : <span className="ap-text clamp3">{r.value}</span>}
                    {!!r.note && <div className="t-caption ap-row-note">{r.note}</div>}
                    {live && <div className="t-caption ap-row-note">{linesChangedNote()}</div>}
                  </dd>
                </div>
              )
            })}
          </dl>
        </>
      ) : (
        <dl className="ap-fields">
          {!!who && !c.headline && <div><dt>{c.channel === 'web' ? tr('网站@@approval') : c.channel === 'connector' ? tr('服务') : c.channel === 'app' ? 'App' : c.channel === 'device' ? tr('设备') : c.channel === 'local_net' ? tr('地址') : tr('收件人')}</dt><dd>{who}{c.channel !== 'app' && c.channel !== 'device' && c.channel !== 'local_net' && c.recipient && c.recipient !== who && <span className="t-caption"> &lt;{c.recipient}&gt;</span>}</dd></div>}
          {c.parties?.map((f, i) => <div key={'p' + i}><dt>{f.label}</dt><dd className="ap-text">{f.value}</dd></div>)}
          {c.channel === 'app' && !!c.body && <div><dt>{tr('屏幕上写好的内容')}</dt><Body text={c.body} /></div>}
          {c.channel === 'local_net' && !!c.body && <div><dt>{tr('命令')}</dt><Body text={c.body} /></div>}
          {!web && c.channel !== 'connector' && c.channel !== 'app' && c.channel !== 'device' && c.channel !== 'local_net' && <div><dt>{tr('渠道')}</dt><dd>{CHANNEL[c.channel || 'message'] ?? CHANNEL.message}</dd></div>}
          {c.channel === 'email' && !!c.subject && <div><dt>{tr('主题')}</dt><dd>{c.subject}</dd></div>}
          {/* 浏览器提交：要做的事和每一项分行显示（tools-subagent-prompts §6.3），有了就不再显示拼好的 body */}
          {!!c.intent && <div><dt>{tr('要做的事')}</dt><dd>{c.intent}</dd></div>}
          {fields?.map((f, i) => <div key={i}><dt>{f.label}</dt><dd className="ap-text">{f.value}</dd></div>)}
          {!c.fields?.length && !c.intent && !!(c.body || c.edited_body) && (
            <div>
              <dt>{tr('正文')}{changed && pending && <span className="ap-edited">{tr('已改写')}</span>}</dt>
              {editing
                ? <dd><textarea ref={ta} className="textarea sq" value={body} onChange={(e) => setBody(e.target.value)} aria-label={tr('改写要发送的正文')} /></dd>
                : <Body text={schedule ? scheduleText(body) : body} />}
            </div>
          )}
          {!!c.attachments?.length && <div><dt>{tr('附件')}</dt><dd>{c.attachments.map((x) => x.name).join(tr('，'))}</dd></div>}
        </dl>
      )}
      {canEdit && (
        <div className="ap-edit">
          <button className="link-btn" aria-pressed={editing} onClick={() => setEditing(!editing)}>{editing ? tr('完成') : tr('改写')}</button>
          {changed && <button className="link-btn" onClick={() => setBody(c.body ?? '')}>{tr('恢复原文@@approval')}</button>}
        </div>
      )}
      {pending ? (
        <>
          {a.later && <div className="ap-later t-caption" role="note">{a.later_label || tr('待你批准：到点时你不在，这一步还没做')}</div>}
          <div className="acts">
            {optDeny && <button className="btn" disabled={!!busy} onClick={() => decide('deny')}>{busy === 'deny' ? tr('正在处理…@@approval') : optDeny.label}</button>}
            {optAllow && <button className="btn primary" disabled={!!busy} onClick={() => decide('allow_once')}>{busy === 'allow_once' ? tr('正在处理…@@approval') : optAllow.label}</button>}
          </div>
          {a.later && optDismiss && <div className="ap-more"><button className="link-btn muted" disabled={!!busy} title={tr('这一步不做了，卡片收起')} onClick={() => decide('dismiss')}>{busy === 'dismiss' ? tr('正在处理…@@approval') : optDismiss.label}</button></div>}
          {(grants.length > 0 || more.some(Boolean)) && (
            <div className="ap-extra">
              {grants.length > 0 && (
                <div className="ap-grants">
                  {grants.map((g) => (
                    <button key={g.id} className="btn" disabled={!!busy} onClick={() => decide('allow_always', g.scope)}>
                      {busy === 'allow_always:' + g.scope ? tr('正在处理…@@approval') : g.label}
                    </button>
                  ))}
                </div>
              )}
              {more.some(Boolean) && <div className="ap-more"><Menu label={tr('更多选项')} text={tr('更多选项')} icon="chev" btnClass="link-btn" items={more} /></div>}
            </div>
          )}
        </>
      ) : st && <div className={`ap-status ${a.status}`} role="status"><Icon name={st.icon} size={16} /><span>{st.text}</span></div>}
    </section>
  )
}

/** 批过 / 拒过 / 过期的审批卡收成一行（嵌在手机任务卡里那种）：标题 + 结果，点开是整张卡原样（要发的原文、要付的金额和对象、结果），是「我批准过什么」的凭据 */
export function DecidedApprovalRow({ a }: { a: Approval }) {
  const { name } = useIdentity()
  const r = ruleOf(a.card) // 规则卡收成一行也按规则说（「以后……不用问」），不按渠道拼「发送给…」
  const [cat, head] = r ? ruleTitle(r) : titleOf(a.card, name)
  return (
    <DoneRow title={`${cat} · ${head}`} note={statusLine(a, name)?.text}>
      <ApprovalCard a={a} onDecide={async () => {}} />
    </DoneRow>
  )
}

/** 同一会话 ≥2 张待批的发送卡：批量行（CA-14）；付款卡不参与 */
export function ApprovalBatch({ items, onDecide }: { items: Approval[]; onDecide: (a: Approval, d: string, body?: string) => Promise<void> }) {
  const [busy, setBusy] = useState(false)
  const run = async (d: string) => {
    setBusy(true)
    // 全部允许：卡上改写过的按改写后的正文发（drafts）
    const one = async (a: Approval) => {
      const body = d === 'allow_once' ? drafts.get(a.approval_id) : undefined
      await onDecide(a, d, body).catch((e) => { if (!(e instanceof CoreError && e.code === 'not_pending')) throw e })
      drafts.delete(a.approval_id)
    }
    // 和 Android 一致：每张都处理，失败的不打断后面的，最后只提示一次
    let failed = 0
    try { for (const a of items) await one(a).catch(() => { failed++ }) }
    finally { setBusy(false) }
    if (failed) toast(failed === items.length ? tr('没能提交，请再试一次') : tr('有 {0} 项没能提交，请再试一次', failed), { tone: 'bad' })
  }
  const denyAll = batchLabel(items, 'deny'), allowAll = batchLabel(items, 'allow_once')  // 字来自各卡自己的选项（模型写），不写死
  return (
    <div className="ap-batch">
      <span className="t-caption grow">{tr('{0} 项待批准@@approval', items.length)}</span>
      {denyAll && <button className="link-btn muted" disabled={busy} onClick={() => run('deny')}>{denyAll}</button>}
      {allowAll && <button className="link-btn accent" disabled={busy} onClick={() => run('allow_once')}>{allowAll}</button>}
    </div>
  )
}
