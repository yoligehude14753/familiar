// 卡的「…」菜单（docs/design/unified-card-shell.md，proto/CONTRACT.md「卡的菜单 menu」）：菜单有哪些项只听 Core 声明的 `menu` 数组，
// 端上不再各写一份「能不能删 / 有没有不再提醒」的规则。每项 {id, label, danger?, done?, confirm?:{title,body}, call:{method,params}}：
//   id 固定词表 delete / mute（copy / details 预留：认得但先不画）；文字（label、confirm）全是 Core 按语言给的；
//   call 是点了要调的**现有** RPC，端上有一份白名单（MENU_CALLS，与 Core card_menu.CALLS 同一份），不在里面的一律不调、也不画；
//   点了之后卡怎么变只看 Core 事件（message.deleted / presentation.deleted / approval.deleted / proactive.card.updated），这里不做本地先收起。
// 连旧 Core（卡上没有 menu 字段）时回退到下面「旧 Core 回退」那一节的规则（这是仅有的一份，不在各组件里再写）；有 menu 就完全不看回退（cardMenu.test）。
import { t as tr } from './i18n'
import { errorText } from './errors'

export type CardMenuId = 'delete' | 'mute'
export interface CardMenuCall { method: string; params: Record<string, unknown> }
export interface CardMenuItem {
  id: CardMenuId
  label: string
  danger?: boolean
  /** 这一项已经做过且还生效（mute：他点过「不再提醒」）：画成一句说明而不是按钮 */
  done?: boolean
  confirm?: { title: string; body: string }
  call: CardMenuCall
  /** 仅端上拼装用（一组图片要连删几张）：同一项点下去依次再调的 call；Core 给的 menu 里不会有，解析时丢掉 */
  then?: CardMenuCall[]
}

/** 菜单项固定词表；copy / details 先预留，Core 给了也不画 */
export const MENU_IDS: readonly string[] = ['delete', 'mute']
export const MENU_RESERVED: readonly string[] = ['copy', 'details']
/** menu.call 白名单：只允许已有的这几个方法（Core 误给别的也不调） */
export const MENU_CALLS: readonly string[] = ['approvals.delete', 'messages.delete', 'proactive.card.act', 'proactive.mute']
/** 点了之后线路断了 / 没等到回包补发一次的方法（对已处理的再点 Core 是幂等的）；删除不补发（再删一次只会得到 not_found） */
const RESEND = new Set(['proactive.card.act', 'proactive.mute'])

export const isAllowedCall = (c: unknown): c is CardMenuCall => {
  const x = c as CardMenuCall | null
  return !!x && typeof x === 'object' && typeof x.method === 'string' && MENU_CALLS.includes(x.method) && !!x.params && typeof x.params === 'object' && !Array.isArray(x.params)
}

/** 读 Core 给的 menu：不是数组 = 旧 Core 没这个字段，返回 undefined（调用方走回退）；是数组就只留认识的 id、白名单内的 call、有字的项。空数组 = 这张卡没有菜单项 */
export function parseMenu(raw: unknown): CardMenuItem[] | undefined {
  if (!Array.isArray(raw)) return undefined
  const out: CardMenuItem[] = []
  for (const x of raw) {
    if (!x || typeof x !== 'object') continue
    const it = x as Record<string, unknown>
    if (typeof it.id !== 'string' || !MENU_IDS.includes(it.id) || typeof it.label !== 'string' || !it.label.trim() || !isAllowedCall(it.call)) continue
    const cf = it.confirm as { title?: unknown; body?: unknown } | undefined
    out.push({
      id: it.id as CardMenuId, label: it.label, call: { method: it.call.method, params: it.call.params },
      ...(it.danger ? { danger: true } : {}), ...(it.done ? { done: true } : {}),
      ...(cf && typeof cf.title === 'string' && typeof cf.body === 'string' ? { confirm: { title: cf.title, body: cf.body } } : {}),
    })
  }
  return out
}

/** 一张卡的菜单：Core 给了 menu 就用它（回退函数不会被调用）；旧 Core 没给就用回退 */
export const resolveMenu = (raw: unknown, legacy: () => CardMenuItem[]): CardMenuItem[] => parseMenu(raw) ?? legacy()

/** 一组卡（一排图片）合成一个菜单：以第一张的为准，其余张的同 id 项挂在 then 上，点一下连着调 */
export function mergeMenus(menus: CardMenuItem[][]): CardMenuItem[] {
  const [first = [], ...rest] = menus
  return first.map((it) => {
    const more = rest.map((m) => m.find((x) => x.id === it.id)).filter((x): x is CardMenuItem => !!x)
    // 别的张里缺这一项（比如 Core 没给它删除）= 这一组整体不能做这件事：不画
    return more.length === rest.length ? { ...it, ...(more.length ? { then: more.map((x) => x.call) } : {}) } : null
  }).filter((x): x is CardMenuItem => !!x)
}

type Requester = { request: <T = unknown>(method: string, params?: Record<string, unknown>) => Promise<T> }

/** 点一项：只调它的 call（先过白名单），不改任何本地状态；线路断了 / 没等到回包的补发一次，收起交给 Core 事件。返回最后一个 call 的回包 */
export async function callMenuItem<T = unknown>(c: Requester, item: Pick<CardMenuItem, 'call' | 'then'>): Promise<T | undefined> {
  let res: T | undefined
  for (const call of [item.call, ...(item.then ?? [])]) {
    if (!isAllowedCall(call)) throw Object.assign(new Error('menu call not allowed: ' + String((call as { method?: unknown })?.method)), { code: 'menu_call_denied' })
    const send = () => c.request<T>(call.method, call.params)
    res = await send().catch((e: { code?: string }) => { if (RESEND.has(call.method) && (e?.code === 'disconnected' || e?.code === 'timeout')) return send(); throw e })
  }
  return res
}

/** 点菜单项失败时那一句话（按这一项是什么事说；不认识的错都说「没成功」） */
export function menuError(item: Pick<CardMenuItem, 'id'>, code?: string): string {
  if (item.id === 'mute') return tr('操作没成功，再试一次')
  return errorText({ code }, tr('没能删除，稍后再试'), deleteText())
}

/** 删除（消息、卡片、审批）语境下各码的说法；和 Android ChatLogic.deleteError 同一组码 */
export const deleteText = (): Record<string, string> => ({
  streaming: tr('这条还在生成，稍后再删'),
  in_progress: tr('这件事还在进行，先停下或处理完再删'),
  pending: tr('这张卡还在等你批准，先批准或拒绝'),
  not_deletable: tr('这条消息不能删除'),
})
/** 已经不在了（别的端先删了）：不报错，卡本来就要被 Core 事件拿掉 */
export const menuGone = (code?: string) => code === 'not_found'

// ---------------- 旧 Core 回退（仅旧 Core：卡上没有 menu 字段时才用；有 menu 一律不看，见 resolveMenu） ----------------
// 这是规则「只一份」的位置：原来 reactions.ts（canDeleteCard / UNDELETABLE_CARDS）、approvalDelete.ts（canDeleteApproval）、
// 各卡组件里的「不再提醒」按钮判断都收到这里；Core 全量升级后整节可以删。文字沿用端上已有的界面文案表。
const del = (call: CardMenuCall, body: string): CardMenuItem => ({ id: 'delete', label: tr('删除'), danger: true, confirm: { title: tr('删除这张卡片？'), body }, call })
const CARD_BODY = () => tr('只从聊天里删掉这张卡。')

/** 旧 Core：这些 kind 的卡不能单删（同旧 tools.toml widgets.undeletable_cards 默认值，选项卡是这条消息的问题本身） */
const LEGACY_UNDELETABLE = ['option']
/** 旧 Core：聊天里一张 presentations 卡 */
export function legacyCardMenu(c: { assistant: boolean; stable: boolean; streaming?: boolean; pid?: string; kind: string; messageId: string }): CardMenuItem[] {
  if (!c.assistant || !c.stable || c.streaming || !c.pid || LEGACY_UNDELETABLE.includes(c.kind)) return []
  return [del({ method: 'messages.delete', params: { message_id: c.messageId, presentation_id: c.pid } }, CARD_BODY())]
}
/** 聊天里一张 presentations 卡的菜单（Core 给了 menu 用它，没给走上面的回退） */
export const presentationMenu = (p: { menu?: unknown; presentation_id?: string; kind: string }, ctx: { assistant: boolean; stable: boolean; streaming?: boolean; messageId: string }): CardMenuItem[] =>
  resolveMenu(p.menu, () => legacyCardMenu({ ...ctx, pid: p.presentation_id, kind: p.kind }))
/** 旧 Core：审批卡（已有结果的才能删） */
export const legacyApprovalMenu = (a: { approval_id: string; status: string }): CardMenuItem[] =>
  a.status === 'pending' ? [] : [del({ method: 'approvals.delete', params: { approval_id: a.approval_id } }, CARD_BODY())]
/** 旧 Core：发现列表 / 目标页的一条（原来摆在条目上的「不再提醒」按钮，文字 Core 在 item.mute.label 里给） */
export const legacyItemMenu = (it: { item_id: string; status?: string; mute?: { label: string } | null }): CardMenuItem[] =>
  it.mute?.label && (it.status ?? 'new') === 'new' ? [{ id: 'mute', label: it.mute.label, call: { method: 'proactive.card.act', params: { item_id: it.item_id, action: 'mute' } } }] : []
/** 没有卡的 Familiar 自己发起的消息（目标推进的话等）：Core 在消息标签上给的 label.mute 变成同一种菜单项（Core 一直这么给，不是回退） */
export const labelMute = (messageId: string, mute: { label: string; done: boolean } | null | undefined): CardMenuItem[] =>
  mute ? [{ id: 'mute', label: mute.label, ...(mute.done ? { done: true } : {}), call: { method: 'proactive.mute', params: { message_id: messageId } } }] : []
/** 旧 Core：手机任务卡没有菜单 */
export const legacyPhoneMenu = (): CardMenuItem[] => []

/** 两份菜单按 id 合并：先到的留下（Core 声明的卡菜单排在消息标签那一项前面，同一件事只出一项） */
export const uniqueMenu = (...lists: CardMenuItem[][]): CardMenuItem[] => {
  const seen = new Set<string>()
  return lists.flat().filter((x) => (seen.has(x.id) ? false : (seen.add(x.id), true)))
}
