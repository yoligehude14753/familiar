// 目标列表卡片、详情页顶部用的「看得懂的」视图：状态、一句话标题、一句话摘要、「差一步」短步骤卡。
// 后端字段不变（goals.get / goals.list 的 title / summary / momentum / description / status / loop.last_step），这里只从现有字段推导，不新增字段、不改数据。
// 两端同一套规则：Android 见 ui/GoalView.kt；跨端契约用同一份 proto/fixtures/goal_view/goals.json（web/test/goalView.test.ts、android GoalViewTest）。
// 不依赖 DOM，只有标签文案走 tr。
import { t as tr } from './i18n'
import { displayTitle } from './labelText'
import type { Goal } from './types'
import { goalText, loopOn, loopTone, waitingConfirm, waitingYou, type LastStep } from './goalLoop'

export type GoalState = 'waiting' | 'confirm' | 'doing' | 'done' | 'closed'
export type Tone = '' | 'ok' | 'warn' | 'bad' | 'accent'

/** 一个字的宽度（以一个汉字为 1）：拉丁字母、数字、空格算 0.55，代理对两半各 0.5 */
const wOf = (c: number) => (c >= 0xd800 && c <= 0xdfff ? 0.5 : c >= 0x2e80 ? 1 : 0.55)
export const widthOf = (s: string): number => { let w = 0; for (let i = 0; i < s.length; i++) w += wOf(s.charCodeAt(i)); return w }

const collapse = (s: string) => s.replace(/\s+/g, ' ').trim()
const PAREN = /（[^（）]*）|\([^()]*\)/g
const stripParens = (s: string) => { let t = s; for (;;) { const n = t.replace(PAREN, ''); if (n === t) break; t = n } return collapse(t) }
const TAIL = /[\s，,、：:；;。.！!？?]+$/
const WORD = /[A-Za-z0-9_.\-/]/

/** 截成不超过 maxEm 宽的一句话：先去括号里的补充，去掉「你点头后：」这类短引子，取第一句，仍太长就在逗号处断（加「…」），再不行硬截加「…」（不把英文词、路径从中间截开） */
export function oneLine(text: string | null | undefined, maxEm: number): string {
  let t = collapse(text ?? '')
  if (!t || widthOf(t) <= maxEm) return t
  const sp = stripParens(t); if (sp) t = sp
  const ci = t.search(/[：:]/)
  if (ci > 0 && ci <= 8) { const rest = t.slice(ci + 1).trim(); if (widthOf(rest) >= 6) t = rest }
  const si = t.search(/[。！？!?；;]/)
  if (si > 0) t = t.slice(0, si)
  t = t.replace(TAIL, '')
  if (widthOf(t) <= maxEm) return t
  let best = -1
  for (let i = 0; i < t.length; i++) {
    if (!/[，,、：:]/.test(t[i])) continue
    const w = widthOf(t.slice(0, i)); if (w > maxEm - 1) break
    if (w >= 6) best = i
  }
  if (best > 0) return t.slice(0, best).replace(TAIL, '') + '…'
  let k = 0, w = 0
  while (k < t.length && w + wOf(t.charCodeAt(k)) <= maxEm - 1) { w += wOf(t.charCodeAt(k)); k++ }
  const code = t.charCodeAt(k)
  if (code >= 0xdc00 && code <= 0xdfff) k--
  if (k < t.length && WORD.test(t[k - 1] ?? '') && WORD.test(t[k] ?? '')) {
    let j = k; while (j > 0 && WORD.test(t[j - 1])) j--
    if (widthOf(t.slice(0, j)) >= 6) k = j
  }
  return t.slice(0, k).replace(TAIL, '') + '…'
}

export const TITLE_EM = 26
export const CARD_EM = 18

/** 旧版接手的目标可能用工作目录作为项目前缀。只简化自动生成的前缀，重命名仍读取原值。 */
export function goalTitle(g: Pick<Goal, 'title' | 'origin'>): string {
  const title = goalText(displayTitle(g.title)) || tr('目标')
  if (!g.origin) return title
  return title.replace(/^((?:\/(?:Users|home)\/|(?:Users|home)-)[^:：]+)(?=[:：])/, path => {
    if (path.startsWith('/')) return path.split('/').filter(Boolean).at(-1) || tr('项目')
    return path.replace(/^(?:Users|home)-[^-]+-/, '').replace(/^(?:documents|desktop|downloads|projects|code|src|dev|work)-/i, '') || tr('项目')
  })
}

/** 详情页顶部的一句话标题；本来就短的原样 */
export const headline = (title: string): string => oneLine(title, TITLE_EM)

/** 摘要里模型带的「（on_track）」状态尾巴不给人看 */
export const cleanMomentum = (m: string | null | undefined): string => collapse((m ?? '').replace(/\s*[（(]\s*(on_track|at_risk|behind)\s*[）)]\s*$/, ''))

export function goalState(g: Pick<Goal, 'status' | 'loop'>): GoalState {
  if (g.status === 'completed') return 'done'
  const ls = g.loop?.last_step
  if (waitingYou(g.loop)) return 'waiting'
  if (waitingConfirm(g.loop)) return 'confirm' // 自己的目标到点 / 做完：等你确认
  if (ls?.state === 'declined' || g.status === 'retired') return 'closed'
  return 'doing'
}
export const STATE_ICON: Record<GoalState, string> = { waiting: 'hand', confirm: 'hand', doing: 'refresh', done: 'check', closed: 'close' }
export const stateLabel = (s: GoalState): string => (s === 'waiting' ? tr('等你定') : s === 'confirm' ? tr('待确认') : s === 'done' ? tr('已完成') : s === 'closed' ? tr('已结束') : tr('进行中'))
/** 状态配色（chip / lp-mark 的 ok / warn / bad，空 = 灰）：进行中的持续推进出错、卡住时跟着变色 */
export function stateTone(g: Pick<Goal, 'status' | 'loop'>): Tone {
  const s = goalState(g)
  if (s === 'waiting' || s === 'confirm') return 'warn'
  if (s === 'done') return 'ok'
  if (s === 'closed') return ''
  const l = g.loop
  return loopOn(l) ? (loopTone(l) || 'accent') : 'accent'
}

/** 一句话摘要：目标自己的 summary，没有就取进展（momentum），再没有取描述第一行；more = 展开后多出来的进展 */
export function blurb(g: Pick<Goal, 'summary' | 'momentum' | 'description'>): { text: string; more: string } {
  const sum = collapse(goalText(g.summary ?? ''))
  const mom = cleanMomentum(goalText(g.momentum ?? ''))
  if (sum) return { text: sum, more: mom && mom !== sum ? mom : '' }
  if (mom) return { text: mom, more: '' }
  const first = (g.description ?? '').split('\n').map(collapse).find(Boolean) ?? ''
  return { text: oneLine(goalText(first), 60), more: '' }
}

/** 描述：不长（一行、≤60 字）直接放；长的折叠成「查看全文」 */
export function descFold(desc: string | null | undefined): { inline: string; folded: boolean } {
  const d = goalText(desc ?? '').trim()
  if (!d) return { inline: '', folded: false }
  return d.length <= 60 && !d.includes('\n') ? { inline: d, folded: false } : { inline: '', folded: true }
}

export type CardKey = 'did' | 'where' | 'step' | 'effect'
/** status：did 做完了 / ready 备好了 / waiting 等你定 / after_yes 点了才做 / declined 你说不要 / text:<Core 写好的进度> */
export interface StepCard { key: CardKey; icon: string; title: string; detail: string; status: string; tone: Tone }

const fileName = (where: string): string => {
  const tok = /^\s*([^\s（(]+)/.exec(where)?.[1] ?? ''
  const base = tok.slice(tok.lastIndexOf('/') + 1)
  return base && widthOf(base) <= 24 ? base : oneLine(where, CARD_EM)
}

/** 「差一步」：接过来的目标停在最后一步时，做了什么 / 产物 / 最后一步 / 点了会发生什么各一张短卡（标题一行，细节折叠）；点了「替我做」之后只留前三张 */
export function stepCards(ls: LastStep | null | undefined): StepCard[] {
  if (!ls) return []
  ls = { ...ls, did: goalText(ls.did || ''), where: goalText(ls.where || ''), step: goalText(ls.step || ''), effect: goalText(ls.effect || '') }
  const out: StepCard[] = []
  if (ls.did?.trim()) out.push({ key: 'did', icon: 'check', title: oneLine(ls.did, CARD_EM), detail: ls.did.trim(), status: 'done', tone: 'ok' })
  if (ls.where?.trim()) out.push({ key: 'where', icon: 'file', title: fileName(ls.where), detail: ls.where.trim(), status: 'ready', tone: 'ok' })
  if (ls.step?.trim()) {
    const p = ls.progress
    const [icon, status, tone]: [string, string, Tone] =
      ls.state === 'declined' ? ['close', 'declined', ''] :
      ls.state === 'taken' ? [p?.state === 'done' ? 'check' : p?.state === 'failed' ? 'warn' : 'refresh', 'text:' + (p?.label || ''), p?.state === 'done' ? 'ok' : p?.state === 'failed' ? 'bad' : 'accent'] :
      ['hand', 'waiting', 'warn']
    out.push({ key: 'step', icon, title: oneLine(ls.step, CARD_EM), detail: ls.step.trim(), status, tone })
  }
  if (ls.state === 'waiting' && ls.effect?.trim()) out.push({ key: 'effect', icon: 'info', title: oneLine(ls.effect, CARD_EM), detail: ls.effect.trim(), status: 'after_yes', tone: '' })
  return out
}
/** 卡上状态那一行的字：taken 但 Core 还没写进度时写「在做」 */
export function cardStatus(c: StepCard): string {
  if (c.status.startsWith('text:')) return goalText(c.status.slice(5)) || tr('在做')
  return c.status === 'done' ? tr('做完了') : c.status === 'ready' ? tr('备好了') : c.status === 'waiting' ? tr('等你定') : c.status === 'after_yes' ? tr('点了才做') : tr('你说不要')
}
