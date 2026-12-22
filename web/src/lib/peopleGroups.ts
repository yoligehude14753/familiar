// 记忆页「圈子」「人物」两节的数据形状和「接着往后取」的拼接（纯函数，web/test/peopleGroups.test.ts；Android 同一套：ui/PeopleGroups.kt）。
//   名单由 Core 排好序、一页页给（people.page，几百个人也不一次取回）：第一屏 home = 前几个圈子（各带前几个人）+ 前几个不在圈子里的人，每一处都带总数；
//   点「更多」带 offset 接着取，拼到已有的后面。分组（圈子页成员行链到谁）、排序（最近来往 → 来往条数 → 你提到的次数 → 亲近度）、搜索都在 Core 做。
export type PKind = 'person' | 'group'
export type RosterRow = { kind: PKind; slug: string; display_name: string; nickname: string; first_name: string; summary: string; last_at?: string }
export type Paged<T> = { rows: T[]; total: number }
/** 圈子：size 成员行数（含还没有页的人），members 它的人（先给前几个） */
export type CircleRow = RosterRow & { size?: number; members: Paged<RosterRow> }
/** 等你确认是不是同一个人的一对（Core people.page.ask 真实形状）：id 与 pair_id 同值（people.same 入参仍传 pair_id），why 非空，a/b 是人物行 */
export type Ask = { id: string; pair_id: string; a: RosterRow; b: RosterRow; why: string }
/** folded：默认状态下有没有东西收在「更多」里（有才显示节里的搜索框） */
export type Home = { circles: Paged<CircleRow>; loose: Paged<RosterRow>; folded: boolean; ask: Ask[]; step?: number }

/** 还收着几个 */
export const rest = (p?: Paged<unknown>) => (p ? Math.max(0, p.total - p.rows.length) : 0)

/** 把接着取回来的一页拼到后面：已经有的不重复放；总数用新取回来的（中间名单变了以新的为准）；什么都没取回来就当到头了 */
export function append<T extends { slug: string }>(have: Paged<T>, more: Paged<T>): Paged<T> {
  const seen = new Set(have.rows.map((r) => r.slug))
  const fresh = more.rows.filter((r) => !seen.has(r.slug))
  const rows = [...have.rows, ...fresh]
  return { rows, total: fresh.length ? Math.max(more.total, rows.length) : rows.length }
}

/** 第一屏上某个圈子的人接着取回来一页之后的样子 */
export function appendMembers(home: Home, slug: string, more: Paged<RosterRow>): Home {
  return { ...home, circles: { ...home.circles, rows: home.circles.rows.map((c) => (c.slug === slug ? { ...c, members: append(c.members, more) } : c)) } }
}

/** 首页顶上那一条「是不是同一个人」：只认 Core 给的第一条，且要有 pair_id、两个人、非空理由——理由说不清就不问（不出没有依据的问句）。
 *  多出来的直接忽略，不排队、不轮流展示：第一条点掉了就空着，等 people.updated 校正。
 *  dismissed：本机已经点掉的那些 pair_id——点了「不是」立刻从页上消失，重拉回来的旧数据也不能把它顶回来。 */
export function askSlot(asks: readonly Ask[] | undefined, dismissed: Iterable<string> = []): { ask: Ask; why: string } | null {
  const first = asks?.[0]
  if (!first) return null
  const gone = new Set(dismissed)
  if (gone.has(first.pair_id)) return null
  const why = typeof first.why === 'string' ? first.why.trim() : ''
  if (!first.pair_id || !first.a || !first.b || !why) return null
  return { ask: first, why }
}

/** 点掉这一条之后的首页数据：只关掉第一条，后面多出来的那些不顶上来 */
export function withoutAsk(home: Home, pair_id: string): Home {
  return home.ask[0]?.pair_id === pair_id ? { ...home, ask: [] } : home
}
