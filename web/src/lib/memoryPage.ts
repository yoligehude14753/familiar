// 记忆页条目的推断 / 出处图片 / 最近的变化 / 「我了解的你」卡片的纯逻辑（pages/Memory.tsx；docs/design/portrait.md §D.2、§D.4，Core memory.page）。单测 test/memoryPage.test.ts
import { t } from './i18n'
import { mergeGroups } from './memoryPaging'

/** 条目出处里的图片：id 是观察 id（GET /v1/ingest/image/{id}），shot = 截图（否则照片），available = 原图还点得开 */
export type ClaimImage = { id: string; at?: number | null; type?: string | null; shot?: boolean; available?: boolean }
/** memory.page 顶层 changes 的一条：display 是给人看的那句，reason 是原因（可空），claim_id 还在时能定位到那一条 */
export type Change = { at?: number | null; action: string; display?: string; reason?: string | null; claim_id?: string | null }

/** 推断旁边的「只在一个地方看到过」/「在好几个地方看到过」（不写份数）；字段不存在（旧 Core）或不是正数就不写 */
export function evidenceLabel(n: unknown): string {
  if (typeof n !== 'number' || !Number.isFinite(n) || n < 1) return ''
  return n === 1 ? t('只在一个地方看到过') : t('在好几个地方看到过')
}

/** 来自图片的条目的出处：「来自截图 · 日期」/「来自照片 · 日期」（多张写张数，日期取最近一张）；open 是还点得开的图的 id，空 = 原图都不在了 */
export function imageOrigin(images: ClaimImage[] | undefined, fmtDay: (ms: number) => string): { label: string; open: string[] } | null {
  const list = (images ?? []).filter((x) => x && x.id)
  if (!list.length) return null
  const shots = list.filter((x) => x.shot !== false).length
  const n = list.length
  const what = n === 1 ? (shots ? t('来自截图') : t('来自照片'))
    : shots === n ? t('来自 {0} 张截图', n) : shots === 0 ? t('来自 {0} 张照片', n) : t('来自 {0} 张截图和照片', n)
  const at = Math.max(0, ...list.map((x) => x.at ?? 0))
  return { label: [what, at ? fmtDay(at) : ''].filter(Boolean).join(' · '), open: list.filter((x) => x.available).map((x) => x.id) }
}

/** memory.page 一节里的一组：同一个材料来源的多条（屏幕记录一天好几条这类）。latest 是最新那条的句子，claims 按新到旧。
 *  Core 只按一页内的条目分组，跨页的同一来源在 appendState 里按 key 合成一组（lib/memoryPaging.ts） */
export type ClaimGroup = { key: string; from?: string; count: number; latest: string; at?: number | null; claims: string[] }
export type SectionRow<T> = { kind: 'item'; item: T } | { kind: 'group'; group: ClaimGroup; items: T[] }
/** 一节怎么排：成组的条目收成一行放在组里最新那条的位置，其余照原顺序；旧 Core 没有 groups 就全是单条。
 *  组按 g.key 聚合：同一来源跨页回来两次（每页各一组）也只收成一行，组里是两页里都属于它的条目 */
export function sectionRows<T extends { claim_id: string }>(items: T[], groups: ClaimGroup[] | undefined): SectionRow<T>[] {
  const byKey = new Map<string, ClaimGroup>()
  const of = new Map<string, string>()
  for (const g of groups ?? []) {
    const have = byKey.get(g.key)
    byKey.set(g.key, have ? mergeGroups(have, g) : g)
    for (const id of g.claims) of.set(id, g.key)
  }
  const out: SectionRow<T>[] = []
  const placed = new Set<string>()
  for (const it of items) {
    const key = of.get(it.claim_id)
    if (!key) { out.push({ kind: 'item', item: it }); continue }
    if (placed.has(key)) continue
    placed.add(key)
    const members = items.filter((x) => of.get(x.claim_id) === key)
    out.push(members.length > 1 ? { kind: 'group', group: byKey.get(key)!, items: members } : { kind: 'item', item: it })
  }
  return out
}
/** 一节收起时标题下面那一行：前两行（组按「最新那句」算）的句子，用「；」连起来 */
export function sectionPreview<T extends { display?: string; text: string }>(rows: SectionRow<T>[]): string {
  return rows.slice(0, 2).map((r) => (r.kind === 'group' ? r.group.latest : r.item.display || r.item.text)).join(t('；'))
}

const ACTION: Record<string, string> = {
  corroborated: t('又在别处看到了'), promoted: t('我现在确定了'), demoted: t('新看到的对不上，我又不确定了'), stale: t('我觉得已经过时了'),
  superseded: t('换成了新的说法'), expired: t('很久没再看到，我先放下了'), extended: t('又看到了，我接着记着'), merged: t('和重复的合成了一条'),
}
/** 「最近的变化」卡片里的一行，两层：title 是那句话；下面小字是 action（「我现在确定了」，不认识的动作为空，不把动作名露出来）和 reason（原因，可空）。
 *  那句话是空的返回 null（这一行不显示） */
export function changeRow(c: Change): { title: string; action: string; reason: string } | null {
  const title = (c.display ?? '').trim()
  if (!title) return null
  return { title, action: ACTION[c.action] ?? '', reason: (c.reason ?? '').trim() }
}

/** 画像的一句：text 是那句话，claims 是它依据的条目 */
export type PortraitSentence = { text: string; claims?: string[] }
export type PortraitTheme = { key: string; label: string; sentences: PortraitSentence[] }
/** 「我了解的你」的一张卡：label 是主题名（在做的事、常联系的人…），text 是那几句话连起来，claims 是这张卡依据的、还在页面上的条目 */
export type PortraitCard = { key: string; label: string; text: string; claims: string[] }
/** 句子连起来：上一句以英文字母、数字或半角标点结尾时中间补一个空格，中文句子直接相连（同 Android MemLogic.sentenceSep） */
export function joinSentences(texts: string[]): string {
  let out = ''
  for (const raw of texts) {
    const s = raw.trim()
    if (!s) continue
    const last = out.charCodeAt(out.length - 1)
    out += (out && last < 0x80 ? ' ' : '') + s
  }
  return out
}
/** 「我了解的你」分成几张卡：Core 按主题分好了就一个主题一张；只有按句或整段（旧 Core）时合成一张不带主题名的卡；还没写过返回空数组。
 *  known 是页面上现有条目的 id：已经删掉的条目不算依据 */
export function portraitCards(p: { text?: string; sentences?: PortraitSentence[]; themes?: PortraitTheme[] } | null | undefined, known: Set<string>): PortraitCard[] {
  const ids = (xs: PortraitSentence[]) => [...new Set(xs.flatMap((x) => x.claims ?? []))].filter((id) => known.has(id))
  const themes = (p?.themes ?? []).filter((x) => x?.sentences?.length)
  if (themes.length) {
    return themes.map((th) => ({ key: th.key, label: th.label, text: joinSentences(th.sentences.map((x) => x.text ?? '')), claims: ids(th.sentences) })).filter((c) => c.text)
  }
  const sents = (p?.sentences ?? []).filter((x) => x?.text)
  const text = sents.length ? joinSentences(sents.map((x) => x.text)) : (p?.text ?? '').trim()
  return text ? [{ key: 'all', label: '', text, claims: ids(sents) }] : []
}
