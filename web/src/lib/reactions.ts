// 心情（表情回应）与引用的客户端常量和纯函数（B:react-ui，specs/agent-react-ui.md RU-E1 RU-E2 RU-Q3 RU-C1 RU-M4）
// 快捷 6 个照 Muse；完整选择器数据自己整理（Unicode 14 以内），与 Android ui/Reactions.kt 同一份，core/tests/test_reactions_ui.py 比对
// 改这里的列表要同时改 Android；不进 policies/（不影响模型行为，改了要发版）
import { createContext } from 'react'
import { t } from './i18n'
import { hhmm, toDate } from './clock'
import type { Message, Reaction, ReactionSummary, ReactionTone } from './types'

/** 快捷心情：以 core.status.reactions.tray 为准（按 policy 下发，CONTRACT）；Core 没给（旧版、未连上）时用 Muse 的 6 个兜底 */
export const QUICK_REACTIONS: readonly string[] = ['👍', '❤️', '😂', '😮', '😢', '🙏']
/** 聊天页从 core.status 取：tray = 快捷心情，on = features.reactions（false 时隐藏心情入口） */
export const TrayCtx = createContext<{ tray: readonly string[]; on: boolean; tones: Record<string, ReactionTone> }>({ tray: QUICK_REACTIONS, on: true, tones: {} })
export const trayOf = (s: { features?: { reactions?: boolean }; reactions?: { tray?: unknown; tones?: unknown } } | null | undefined) => {
  const raw = s?.reactions?.tray
  const tray = Array.isArray(raw) ? raw.filter((e): e is string => typeof e === 'string' && !!e.trim()) : []
  const rt = s?.reactions?.tones
  const tones = rt && typeof rt === 'object' ? rt as Record<string, ReactionTone> : {} // 托盘里每个表情的色组，Core 给（core.status.reactions.tones），点托盘表情时当场做动画用
  return { tray: tray.length ? tray : QUICK_REACTIONS, on: s?.features?.reactions !== false, tones }
}
/** 快捷按钮的无障碍名：6 个有专名，policy 加的其余表情读「留下心情{e}」 */
export const quickName = (e: string) => QUICK_NAMES[e] ?? t('留下心情{0}', e)
/** 快捷按钮的无障碍名（§9 react_with_{e}） */
export const QUICK_NAMES: Record<string, string> = {
  '👍': t('回个大拇指'), '❤️': t('回个爱心'), '😂': t('回个大笑脸'), '😮': t('回个惊讶脸'), '😢': t('回个哭脸'), '🙏': t('回个双手合十'),
}

/** 窄屏阈值（Muse B7）：聊天区 ≤480 收成 ⋯，≥496 退出 */
export const COMPACT_ENTER = 480
export const COMPACT_EXIT = 496
/** 长按（Muse B8） */
export const LONG_PRESS_MS = 700
export const LONG_PRESS_MOVE_PX = 6
export const COLLISION_PAD = 8

const split = (s: string) => s.match(/\p{Extended_Pictographic}\uFE0F?/gu) ?? []
// EMOJI-DATA-START（两端同一份；改动后跑 core/tests/test_reactions_ui.py）
export const EMOJI_CATEGORIES: { id: string; icon: string; emojis: string[] }[] = [
  { id: 'smileys', icon: '😀', emojis: split('😀😃😄😁😆😅🤣😂🙂🙃😉😊😇🥰😍🤩😘😗😚😙😋😛😜🤪😝🤑🤗🤭🤫🤔🤐🤨😐😑😶😏😒🙄😬🤥😌😔😪🤤😴😷🤒🤕🤢🤮🤧🥵🥶🥴😵🤯🤠🥳😎🤓🧐😕😟🙁😮😯😲😳🥺😦😧😨😰😥😢😭😱😖😣😞😓😩😫🥱😤😡😠🤬😈👿💀💩🤡👻👽🤖😺😸😹😻😼😽🙀😿😾🙈🙉🙊👶🧒👦👧🧑👨👩🧓👴👵') },
  { id: 'gestures', icon: '👍', emojis: split('👋🤚🖐️✋🖖👌🤌🤏✌️🤞🤟🤘🤙👈👉👆👇☝️👍👎✊👊🤛🤜👏🙌👐🤲🤝🙏✍️💅🤳💪🦾👂👃🧠👀👁️👅👄') },
  { id: 'hearts', icon: '❤️', emojis: split('❤️🧡💛💚💙💜🖤🤍🤎💔❣️💕💞💓💗💖💘💝💟💌💋😻') },
  { id: 'animals', icon: '🐶', emojis: split('🐶🐱🐭🐹🐰🦊🐻🐼🐨🐯🦁🐮🐷🐸🐵🐔🐧🐦🐤🦆🦅🦉🐺🐴🦄🐝🐛🦋🐌🐞🐢🐍🐙🦀🐠🐬🐳🦈🌸🌷🌹🌻🌼🌱🌲🍀🍁🍂🌈🌙⭐🔥💧🌊') },
  { id: 'food', icon: '🍎', emojis: split('🍏🍎🍐🍊🍋🍌🍉🍇🍓🍈🍒🍑🥭🍍🥥🥝🍅🥑🥦🥕🌽🌶️🥔🍞🥐🧀🥚🍳🥞🥓🍗🍖🌭🍔🍟🍕🥪🌮🍜🍝🍣🍱🍤🍙🍚🍰🎂🧁🍦🍩🍪🍫🍬🍿☕🍵🥤🍺🍷🥂') },
  { id: 'activities', icon: '⚽', emojis: split('⚽🏀🏈⚾🎾🏐🏉🎱🏓🏸🥊🎯⛳🎣🎿🏂🏋️🚴🏊🧘🏆🥇🎮🎲🧩🎨🎬🎤🎧🎸🎹🥁🎉🎊🎁🎈') },
  { id: 'travel', icon: '✈️', emojis: split('🚗🚕🚌🚓🚑🚒🚲🛵🚄🚇✈️🚀🛸🚢⛵🏠🏢🏥🏫🏰🗼🗽⛰️🏔️🏖️🏝️🌋🌅🌃🎡🗺️🧭') },
  { id: 'symbols', icon: '💯', emojis: split('💯✅❌❓❗‼️⁉️⚠️🚫⭕✔️➕➖💤💢💥💫💦💨🎵🎶💡🔔📌📎🔒🔑⏰⌛📅🆗🆕🆒🔝♻️🔴🟢🔵⚡') },
]
// EMOJI-DATA-END

export const CATEGORY_NAMES: Record<string, string> = {
  smileys: t('笑脸和人物'), gestures: t('手势'), hearts: t('爱心'), animals: t('动物与自然'),
  food: t('美食饮品'), activities: t('活动'), travel: t('旅行与地点'), symbols: t('符号'),
}

/** 「每人每条最多一个」：点同一个撤销，点别的替换（Muse B10） */
export const nextReaction = (current: string | null | undefined, picked: string): string | null => (current === picked ? null : picked)

export const userReaction = (m: Message) => m.reaction_summary ? m.reaction_summary.user : m.reactions?.find((r) => r.by === 'user')?.emoji ?? null
export const assistantReaction = (m: Message) => m.reaction_summary ? m.reaction_summary.assistant : m.reactions?.find((r) => r.by === 'assistant')?.emoji ?? null
/** 落地动画色组：只用 Core 给的（reactions[].tone）；没有（乐观更新里托盘外的表情）按默认 accent，不在端上按 emoji 猜 */
export const userTone = (m: Message): ReactionTone => m.reactions?.find((r) => r.by === 'user')?.tone ?? 'accent'
export const assistantTone = (m: Message): ReactionTone => m.reactions?.find((r) => r.by === 'assistant')?.tone ?? 'accent'

/** 本地改了 reactions 列表后的摘要：以 Core 给的为准；Core 没给时只按列表同步每方的表情，色组留空（等 Core 的值覆盖），不在端上推导 */
export function summaryOf(list: Reaction[], core?: ReactionSummary | null): ReactionSummary {
  if (core) return core
  const by = (who: 'user' | 'assistant') => list.find((r) => r.by === who)
  return { user: by('user')?.emoji ?? null, assistant: by('assistant')?.emoji ?? null }
}

// ---- 引用 ----
export interface Quote { message_id: string | null; role: 'user' | 'assistant' | null; text: string; missing?: boolean; presentation_id?: string } // presentation_id：引用的是一张卡（F27），message_id 仍是宿主消息（跳转用）

/** 预览文字：去 markdown 记号，压成一行，取前 200 字；代码块写「[代码]」、图片写「图片」 */
export const quotePreview = (s: string) => s
  .replace(/```[\s\S]*?```/g, t('[代码]')).replace(/!\[[^\]]*\]\([^)]*\)/g, t('图片')).replace(/\[([^\]]*)\]\([^)]*\)/g, '$1')
  .replace(/\[\[[^\]]*\]\]/g, '').replace(/<message_break\s*\/>/g, ' ')
  .replace(/^\s*(?:[-*+]|\d+\.|>|#+)\s+/gm, '').replace(/[*_`~]/g, '').replace(/\s+/g, ' ').trim().slice(0, 200)

/** 旧格式：正文以「> 引用\n\n」开头、没有 reply_to（RU-Q3-5）；拆出来画引用条，不可点 */
export function legacyQuote(text: string): { quote: string; body: string } | null {
  const m = text.match(/^((?:> ?[^\n]*\n)+)\n([\s\S]*)$/)
  if (!m) return null
  return { quote: m[1].split('\n').map((l) => l.replace(/^> ?/, '')).join(' ').trim(), body: m[2] }
}

/** 这条消息引用的目标：本地乐观值（quote）、react-core 的 reply_to 对象；旧版 Core 的字符串 reply_to（本轮对应的用户消息）不算引用 */
export function quoteOf(m: Message): Quote | null {
  if (m.quote) return m.quote
  const r = m.reply_to
  if (r && typeof r === 'object') {
    if (r.missing) return { message_id: null, role: null, text: t(r.deleted ? '消息已删除' : '原消息不可用'), missing: true } // 删掉的（deleted）写「消息已删除」；行还在但不可见的写「原消息不可用」
    const text = (r.excerpt ?? r.text ?? '').trim()
    if (!text) return null
    return { message_id: r.message_id ?? null, role: r.role === 'user' || r.role === 'assistant' ? r.role : null, text, ...(r.presentation_id ? { presentation_id: r.presentation_id } : {}) }
  }
  if (m.role === 'user') { const l = legacyQuote(m.text); if (l?.quote) return { message_id: null, role: null, text: l.quote } }
  return null
}
/** 显示用正文：旧格式的引用前缀去掉 */
export const bodyOf = (m: Message) => (m.role === 'user' && !m.quote && !(m.reply_to && typeof m.reply_to === 'object') ? legacyQuote(m.text)?.body ?? m.text : m.text)

/** 眉标（§9）：你回复了 Familiar / 你回复了你自己 / Familiar 回复了你 / Familiar 回复了自己的消息；目标角色未知（旧格式）不写眉标 */
export function eyebrow(from: 'user' | 'assistant', target: Quote['role'], name: string): string | null {
  if (!target) return null
  if (from === 'user') return t('你回复了 {0}', target === 'assistant' ? name : t('你自己'))
  return target === 'user' ? t('{0} 回复了 {1}', name, t('你@@reply')) : t('{0} 回复了自己的消息', name)
}
/** 预览卡第一行：正在回复 Familiar / 正在回复你自己 */
export const replyingTo = (role: 'user' | 'assistant', name: string) => t('正在回复 {0}', role === 'assistant' ? name : t('你自己'))

// ---- 复制 ----
/** 纯文本：去 markdown 记号，不截断，保留换行，列表符号换成「• 」；去卡片 token 和分气泡标记（RU-C1） */
// 代码外转义的 markdown 符号先换成私用区占位，去完格式再还原成符号本身（\*不是斜体\* → *不是斜体*）；\( \[ 是公式定界符，照规格保留
const ESC = '\\`*_{}#+-.!>~|'
export const copyPlain = (s: string) => s
  .replace(/(```[\s\S]*?(?:```|$)|`[^`\n]+`)|\\([\\`*_{}#+\-.!>~|])/g, (all, code?: string, c?: string) => code ?? String.fromCharCode(0xe000 + ESC.indexOf(c!))) // 代码里的反斜杠不动
  .replace(/\[\[[^\]]*\]\]/g, '').replace(/[ \t]*<message_break\s*\/>[ \t]*/g, '\n\n')
  .replace(/```[^\n]*\n([\s\S]*?)```/g, '$1')
  .replace(/!\[([^\]]*)\]\([^)]*\)/g, '$1').replace(/\[([^\]]*)\]\(([^)]*)\)/g, '$1')
  .replace(/^#{1,6}\s+/gm, '').replace(/^\s*(?:>\s?)+/gm, '')
  .replace(/^(\s*)[-*+]\s+(?:\[[ xX]\]\s+)?/gm, '$1• ')
  .replace(/(\*\*|__)(.+?)\1/g, '$2').replace(/(^|[^\w*])\*(?!\s)([^*\n]+?)\*(?!\w)/g, '$1$2').replace(/(^|[^\w_])_(?!\s)([^_\n]+?)_(?![\w_])/g, '$1$2').replace(/~~(.+?)~~/g, '$1').replace(/`([^`\n]+)`/g, '$1')
  .replace(/[\ue000-\ue00f]/g, (c) => ESC[c.charCodeAt(0) - 0xe000])
  .replace(/\n{3,}/g, '\n\n').trim()

// ---- 菜单时间行（RU-M4） ----
export function menuTime(v: string | number) {
  const d = toDate(v); if (!d || isNaN(+d)) return ''
  const now = new Date()
  const day = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime()
  const diff = Math.round((day(now) - day(d)) / 864e5)
  const hm = hhmm(d) // 今天 14:05 / Today at 01:05：中英都 24 小时制补零（MC16）
  if (diff === 0) return t('今天 {0}@@at', hm)
  if (diff === 1) return t('昨天 {0}@@at', hm)
  const date = d.getFullYear() === now.getFullYear() ? t('{0}月{1}日@@md', d.getMonth() + 1, d.getDate(), MONTHS[d.getMonth()]) : t('{0}年{1}月{2}日@@ymd', d.getFullYear(), d.getMonth() + 1, d.getDate(), MONTHS[d.getMonth()])
  return t('{0} {1}@@at', date, hm)
}
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

// ---- 删除 / 无正文消息的引用摘录（react-ui 审查第三轮；Android ChatLogic 同一份规则） ----
/** 能不能出「删除」：稳定 id、不在流式、没出错，且有正文或（用户的）附件；只有卡片、没有正文的消息、挂了选项卡的不给删（那是这一轮的问题）；主动消息（source=proactive）的选项卡不是在等回合，照样能删。
 *  option / proactive 是旧 Core 的判断（端上猜）；新 Core 由卡上 menu 有没有删除项决定，调用方传的 option 就是「有卡不能删」、proactive 恒 false。入口：正文气泡、用户附件；卡 / 图片的删除在它们的 menu 里 */
export const canDeleteMsg = (m: { stable: boolean; streaming?: boolean; failed?: boolean; body: string; attachments?: number; option?: boolean; proactive?: boolean }) =>
  m.stable && !m.streaming && !m.failed && (!m.option || !!m.proactive) && (!!m.body.trim() || (m.attachments ?? 0) > 0)

/** 只发了附件、没有文字时引用条写什么：文件名用「、」连起来（与 Core reactions.att_names 同，刷新前后一样），都没有名字才写「图片」 */
export const attachmentsPreview = (list: { name: string }[]) => quotePreview(list.map((a) => a.name).filter(Boolean).join(t('、'))) || t('图片')
