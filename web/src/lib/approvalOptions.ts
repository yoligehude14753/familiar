// 审批卡上直接给出的放权按钮与决定后的说法（design.md §6.5「同意原则」，proto/CONTRACT.md approval.decide）。
// 默认发送前问；卡上一次点击就能放权：「以后发给 X 都直接发」(scope=recipient)、「以后所有邮件 / 短信…都直接发」(scope=channel)、
// 「以后在这个网站都直接提交」(scope=domain)、「以后这个服务的操作都直接做」(scope=connector)。付款卡没有（每笔都确认）。
// 手机 App 里的发送 / 删除卡（channel=app）只有三档：这件事里同类的 (scope=batch)、这个 App (scope=app)、手机上所有 App (scope=kind)。
// 纯函数，不引 React：ApprovalCard.tsx 渲染、test/approvalOptions.test.ts 单测。
import { t as tr } from './i18n'
import type { Approval, ApprovalCardData, ApprovalOption } from './types'

/** 待批卡上的选项（Core 的 options[]，文字只来自模型）：模型没给 label 的 Core 不下发，端上也不补默认文字 */
export const optionsOf = (a: Approval): ApprovalOption[] => (a.options ?? []).filter((o) => !!o.label?.trim())
/** 按 id 取一个选项（allow_once / deny / allow_session / …）；没有文字就是没有 */
export const optionOf = (a: Approval, id: string): ApprovalOption | undefined => optionsOf(a).find((o) => o.id === id)
/** 一次点击放权的选项（decision=allow_always，scope 来自 Core） */
export const grantOptions = (a: Approval): ApprovalOption[] => optionsOf(a).filter((o) => o.decision === 'allow_always')
/** 批量行（同一会话 ≥2 张待批的发送卡）上「全部 X」的字：只用各卡自己（模型写的）同一个选项的 label，且每张卡的字一致才显示；
 *  不一致 / 有一张没给，就没有这个批量按钮（各卡自己点），端上不写死「全部允许 / 全部拒绝」。 */
export function batchLabel(items: Approval[], id: 'allow_once' | 'deny'): string | null {
  const ls = items.map((x) => optionOf(x, id)?.label?.trim() ?? '')
  return ls.length > 0 && ls[0] && ls.every((l) => l === ls[0]) ? ls[0] : null
}
/** 放进「更多选项」的：这一类来源 / 这个范围的允许和拒绝，不含主按钮、放权按钮、不用了 */
export const moreOptions = (a: Approval): ApprovalOption[] => optionsOf(a).filter((o) => !['allow_once', 'deny', 'allow_always', 'dismiss'].includes(o.decision))

/** 点卡时回传的 option_id（同意原则的唯一来源）：卡上「这个决定 + 这个范围」那一条的 id。
 *  approval.decide 带 option_id 时 Core 按卡解析决定 / 范围 / 寿命，端上另填的 scope 只当待核对的声明；不认识的组合给 undefined（只发 decision，老 Core 照旧） */
export function optionIdOf(a: Approval, decision: string, scope?: string): string | undefined {
  const opts = optionsOf(a)
  return (scope ? opts.find((o) => o.decision === decision && o.scope === scope) : opts.find((o) => o.decision === decision))?.id
}

/** 付款卡的说法按这一下实际做的事（card.stage：review 进结算页核对 / order 下单 / pay 付款）；没有 stage（网页结账 / 老 Core）沿用原来的说法 */
export function payStageText(stage: ApprovalCardData['stage'], name: string, where: string) {
  const s = {
    review: { cat: tr('进结算页核对'), head: where ? tr('{0} 想在 {1} 进结算页核对', name, where) : tr('{0} 想进结算页核对', name),
      expired: tr('已过期，没有进结算页。'), denied: tr('已拒绝，没有进结算页'), allowed: tr('已批准进结算页核对') },
    order: { cat: tr('下单'), head: where ? tr('{0} 想在 {1} 下单', name, where) : tr('{0} 想下单', name),
      expired: tr('已过期，没有下单。'), denied: tr('已拒绝，没有下单'), allowed: tr('已批准下单') },
    pay: { cat: tr('付款'), head: where ? tr('{0} 想在 {1} 付款', name, where) : tr('{0} 想付款', name),
      expired: tr('已过期，没有付款。'), denied: tr('已拒绝，没有付款'), allowed: tr('已批准付款') },
  }
  return stage ? s[stage] : { ...s.order, cat: tr('结账'), allowed: tr('已批准付款') }
}

/** 手机 App 里的发送 / 删除放权（权限页「记住的选择」也用）；app 为 null = 手机上所有 App；不认识的 risk 返回空串 */
export function phoneGrantText(app: string | null, risk: string, effect: 'allow' | 'deny'): string {
  if (risk !== 'outbound' && risk !== 'destructive') return ''
  const del = risk === 'destructive'
  if (effect === 'allow') return app ? (del ? tr('以后在 {0} 里删除都直接做', app) : tr('以后在 {0} 里发送都直接做', app))
    : del ? tr('以后手机上删除都直接做') : tr('以后手机上发送都直接做')
  return app ? (del ? tr('以后在 {0} 里不再删除', app) : tr('以后在 {0} 里不再发送', app))
    : del ? tr('以后手机上不再删除') : tr('以后手机上不再发送')
}

/** 决定后状态行里「· 以后…」那一段：Core 在 granted.text 里按界面语言拼好，端上直接显示；没有就返回 null */
export const grantedText = (a: Approval): string | null => a.granted?.text || null
