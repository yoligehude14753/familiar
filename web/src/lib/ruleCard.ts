// 「规则确认卡」（Core 的 permissions.grant 不再直接写授权：先出这张待批卡，用户点了才由 decide 记下）：
// 卡上带 card.rule = {effect: allow/deny, scope_kind: recipient/channel/domain/connector_all_actions/danger_class,
// scope_value, what}，另有 rule_effect / subject。有它就是「以后……不用问 / 以后都不做」的卡，端上按规则说，
// 不能当普通发送卡拼「发送给…」（卡片标题会文不对题）；决定只回传那个选项的 id（option_id），范围 / 寿命由 Core 按卡解析。
// 纯函数，不引 React：components/RuleApprovalCard.tsx 渲染、test/rule-approval.test.ts 单测。
import { t as tr } from './i18n'
import type { Approval, ApprovalCardData, ApprovalOption } from './types'
import { optionsOf } from './approvalOptions'
import { withOutcome } from './approvalOutcome'

export interface RuleInfo { effect: 'allow' | 'deny'; scope_kind: string; scope_value: string; what: string }

/** 这张卡在问「要不要记下这条规则」：有 card.rule 且方向认得（老 Core 不带这个字段 = 普通卡） */
export function ruleOf(c: ApprovalCardData | null | undefined): RuleInfo | null {
  const r = c?.rule
  if (!r || (r.effect !== 'allow' && r.effect !== 'deny')) return null
  return {
    effect: r.effect, scope_kind: String(r.scope_kind || ''), scope_value: String(r.scope_value || ''),
    what: String(r.what || c?.subject || '').trim(),
  }
}

/** 渠道名（规则范围里只说「所有邮件」这种，不出现 email 这类内部词） */
const CHANNEL: Record<string, string> = {
  email: tr('邮件'), sms: tr('短信'), message: tr('消息'), call: tr('电话'), notification: tr('通知回复'),
  connector: tr('服务'), web: tr('网站'), app: tr('手机 App'), device: tr('设备'), local_net: tr('内网'),
}

/** 卡名 + 一句话：允许的规则说「以后……不用再问你」，拒绝的规则说「以后都不做」；what 是 Core 给的这件事（如「给 bob 发邮件」） */
export function ruleTitle(r: RuleInfo): [string, string] {
  if (r.effect === 'deny') return [tr('以后都不做'), r.what ? tr('以后都不做「{0}」', r.what) : tr('以后都不做这类事')]
  return [tr('以后不用问'), r.what ? tr('以后「{0}」不用再问你', r.what) : tr('以后这类事不用再问你')]
}

/** 这条规则管到哪儿（范围一行）：说清是只对某个人 / 所有某个渠道 / 某个网站 / 某个服务 / 某一类危险命令 */
export function ruleScope(r: RuleInfo): string {
  const v = r.scope_value.trim()
  switch (r.scope_kind) {
    case 'recipient': return v ? tr('只对 {0}', v) : ''
    case 'channel': return v ? tr('所有{0}', CHANNEL[v] ?? v) : ''
    case 'domain': return v ? tr('只在 {0}', v) : ''
    case 'connector_all_actions': return v ? tr('「{0}」的所有操作', v) : ''
    case 'danger_class': return tr('这一类的命令')
    default: return v
  }
}

/** 卡上的一句小字：点了才记下，之后可以撤掉（允许 / 拒绝两种说法不同） */
export function ruleNote(r: RuleInfo): string {
  return r.effect === 'deny'
    ? tr('点了才记下这条规则：以后同类的事都不做，也不再问你。之后可以在 设置 › 权限 的「记住的选择」里撤掉。')
    : tr('点了才记下这条规则：以后同类的事直接做，不再问你。之后可以在 设置 › 权限 的「记住的选择」里撤掉。')
}

/** 决定后的状态行：按「这条规则记没记下」说，不说「已发送 / 没有发送」（规则卡背后没有在等执行的动作） */
export function ruleDecided(a: Approval, r: RuleInfo): { icon: string; text: string } | null {
  if (a.status === 'pending') return null
  const granted = a.granted?.text || null
  if (a.status === 'timed_out' && a.stop_reason) return { icon: 'clock', text: a.stop_reason } // 关掉功能时作废的卡：Core 写好的原因
  if (a.status === 'timed_out') return { icon: 'clock', text: tr('已过期，这条规则没有记下。') }
  if (a.status === 'denied') {
    if (a.decision === 'deny_always') return { icon: 'close', text: granted ? tr('已拒绝 · {0}', granted) : r.what ? tr('已拒绝 · 以后都不做「{0}」', r.what) : tr('已拒绝 · 以后都不做这类事') }
    return { icon: 'close', text: tr('没有记下这条规则，以后照常问你。') }
  }
  if (a.decision === 'deny_always') return { icon: 'check', text: granted ? tr('已记下 · {0}', granted) : r.what ? tr('已记下 · 以后都不做「{0}」', r.what) : tr('已记下 · 以后都不做这类事') }
  if (a.decision === 'allow_always') return { icon: 'check', text: granted ? tr('已记下 · {0}', granted) : r.what ? tr('已记下 · 以后「{0}」不用再问', r.what) : tr('已记下 · 以后这类事不用再问') }
  return { icon: 'check', text: tr('这次没有记下规则，以后还会问你。') }
}

/** 卡上显示的状态行：再补上「谁在哪儿定的」和批准后的结果（同 ApprovalCard.statusLine 的两句附加，规则卡自己那不按渠道说） */
export function ruleStatusLine(a: Approval, r: RuleInfo): { icon: string; text: string; sub?: string } | null {
  const st = ruleDecided(a, r)
  return withOutcome(a, st && a.decided_where && a.status !== 'timed_out' ? { ...st, text: `${st.text} · ${a.decided_where}` } : st)
}

/** 卡上的按钮怎么摆（文字全来自卡上下发的那几个选项，端上不补）：
 *  primary = 和 rule.effect 同向的那一条（用户要的正是这条规则），当主按钮；
 *  grants = 其余建立规则的选项（别的范围 / 反向那一档），做成下面一行的放权按钮；
 *  more = 不建立规则的（allow_once / deny / 会话级的），放在再下面一行小按钮。
 *  一条规则选项都没有（Core 没下发文字）时退回用剩下的当主按钮，卡不至于点不了。 */
export function ruleButtons(a: Approval, r: RuleInfo): { primary: ApprovalOption | null; grants: ApprovalOption[]; more: ApprovalOption[] } {
  const all = optionsOf(a)
  const rules = all.filter((o) => o.decision === 'allow_always' || o.decision === 'deny_always')
  const want = r.effect === 'deny' ? 'deny_always' : 'allow_always'
  const primary = rules.find((o) => o.decision === want) ?? rules[0] ?? all[0] ?? null
  const grants = rules.filter((o) => o !== primary)
  const more = all.filter((o) => o !== primary && !grants.includes(o))
  return { primary, grants, more }
}

/** 「全部允许 / 全部拒绝」批量行只收普通待批发送卡：规则确认卡（card.rule）是「要不要记下这条规则」，
 *  被批量行用 allow_once 处理等于悄悄不记，用户看不见（Chat.tsx 的 pendingSends 用它过滤） */
export const batchable = (a: Approval): boolean => a.status === 'pending' && a.kind === 'send' && !ruleOf(a.card)
