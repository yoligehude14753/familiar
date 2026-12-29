// 付款卡要显示的文字（MEITUAN-RUN-1824 第 6 条：两端卡片信息一致）：卡名、顶上提示、逐行（Core card.rows 拼好）、批后状态。
// 两端照同一份 card 排版：Android ui/PayCardView.kt 是同一套规则；跨端契约样例 proto/fixtures/approval_cards/cards.json（web/test/payCard.test.ts）。
// 纯函数，不引 React：ApprovalCard.tsx 渲染用。
import { t as tr } from './i18n'
import { payStageText } from './approvalOptions'
import type { Approval, ApprovalCardData, PayRow } from './types'

/** 行标签按 key 换成界面语言；认不出的 key 照 Core 给的 label */
export function rowLabel(r: PayRow): string {
  switch (r.key) {
    case 'items': return tr('商品')
    case 'amount': return tr('金额@@pay')
    case 'address': return tr('地址@@pay')
    case 'eta': return tr('时效')
    case 'charge': return tr('扣款')
    case 'page_total': return tr('页面合计')
    case 'shop': return tr('店铺')
    case 'count': return tr('数量')
    case 'field':
      if (r.label === '商品') return tr('商品')
      if (r.label === '金额') return tr('金额@@pay')
      return r.label
    default: return r.label
  }
}

/** 老 Core 没给 rows 时按原来的字段拼（商品 / 金额 / fields），不猜地址时效 */
function legacyRows(c: ApprovalCardData, fmt: (minor: number | null | undefined, cur: string, amount?: number | null) => string): PayRow[] {
  const out: PayRow[] = []
  if (c.items?.length && !c.screenshot_url) out.push({ key: 'items', label: tr('商品'), value: c.items.join(tr('，')), ...(c.items_partial ? { note: tr('只读到这些，请在手机上核对全部商品') } : {}) })
  const total = fmt(c.amount_minor, c.currency || '', c.amount)
  if (total) out.push({ key: 'amount', label: tr('金额@@pay'), value: total })
  for (const f of c.fields ?? []) if (f.value) out.push({ key: 'field', label: f.label, value: f.value, ...(c.amount_missing && f.label === '金额' ? { tone: 'warn' as const } : {}) })
  return out
}

export interface PayView { title: string; notice: string; rows: PayRow[]; lines: string[]; status: string }

export function payView(a: Approval, name: string, fmt: (minor: number | null | undefined, cur: string, amount?: number | null) => string = () => ''): PayView {
  const c = a.card
  const m = c.domain || c.merchant || ''
  const s = payStageText(c.stage, name, m)
  const rows = (c.rows ?? legacyRows(c, fmt)).map((r) => ({ ...r, label: rowLabel(r) }))
  const status = a.status === 'approved' ? s.allowed : a.status === 'denied' ? s.denied : a.status === 'timed_out' ? s.expired : ''
  return {
    title: `${s.cat} · ${s.head}`,
    notice: c.review_on === 'phone' ? tr('批准前，请在手机上核对这一单的商品、金额和地址。') : tr('批准前，请在商户网站上仔细核对订单详情和条款。'),
    rows, lines: (c.lines ?? []).map((l) => l.name), status,
  }
}

/** 改了留哪几样 / 几件时金额行下的小字（Android apr_line_changed_note） */
export const linesChangedNote = () => tr('批准后会先回购物车按这里改好，核对合计后再付款。')
