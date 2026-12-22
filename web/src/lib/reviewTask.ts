// 检视任务流（异步）在界面侧的那一半：`reviews.start` 前置校验通过就立即回执，终态由 `review.updated` 推送。
// 为什么单独一份：
//   ① 事件过滤要「认得出这一条事件是不是这一版检视的」——报告页、这一版页面、项目设置三处都按 pid / iteration 过滤，
//      写在一处才不会出现「A 项目的检视变了，B 项目的页面跟着重拉」这种放大请求的写法；
//   ② 状态词只有六个（queued / running / done / failed / timeout / cancelled）+「还没检视过」，
//      哪几个算「还在跑」必须一处定义，页面不要各写一遍 `state === 'running' || state === 'queued'`。
// 契约（后端 review/job_store.py + review/rpc.py）：
//   reviews.get   → {review, iteration, state, report_md}，state 与事件同名同义；
//   reviews.start → {project_id, iteration, review_id, state:'running'}，**不等终态**；
//   review.updated→ {project_id, iteration, review_id, state}（每次状态迁移一条）；
//   review.started / review.done 仍然照发（带 project_id + iteration），报告页一并按这一版过滤。
import { useState } from 'react'
import { useEvents } from './core'
import {
  asReviewState, isReviewStopped, type ReviewEnvelope, type ReviewEnvelopeState, type ReviewState, type ReviewStub,
} from './group'

/** `review.updated` 的 payload（字段名照后端；这里只认这四个） */
export interface ReviewUpdate {
  project_id: string
  iteration: string
  review_id: string
  state: ReviewState
}

/** payload → 四个字段齐全才算一条状态迁移；缺字段 / 认不出的状态词 / 别的同名事件返回 null */
export function reviewUpdateOf(payload: unknown): ReviewUpdate | null {
  if (!payload || typeof payload !== 'object') return null
  const o = payload as Record<string, unknown>
  if (typeof o.project_id !== 'string' || typeof o.iteration !== 'string' || typeof o.review_id !== 'string') return null
  const state = asReviewState(o.state)
  if (!state) return null
  return { project_id: o.project_id, iteration: o.iteration, review_id: o.review_id, state }
}

// ---------------------------------------------------------------------------
// 「这一版」的两种写法：it_id / 版序（P1-3）
// ---------------------------------------------------------------------------
// 地址栏里的一版可以写成 it_id（`it_0002`），也可以写成从 1 起的版序（`2`）：后端 rpc.py 的 iteration_of 两种都收，
// reviews.get / reviews.start / reviews.cancel 同语义。但**事件里发出来的永远是 it_id**
// （job_store 入队时就解成了 it_id，rpc.py 的 bus.emit 带的就是 it_id）。
// 所以过滤不能严比字符串：`i/2` 的地址配 `iteration:"it_0002"` 的事件，三件检视事件会全判假，这一页就再也不刷新
// ——正是 formal/web/FINDINGS.md P1-3 的反例轨迹（用版序地址进页面，检视跑完了屏上还停在「未检视」）。
// 归一口径只有两种可比值：`ord:<数字>`（it_NNNN 与纯数字都走这条，吃掉前导零）和 `id:<小写串>`。

/** 一版引用 → 可比较的键；空串 / 非字符串回 null（null 一律「不匹配」，不猜） */
export function itRefKey(ref: string | null | undefined): string | null {
  if (typeof ref !== 'string') return null
  const s = ref.trim()
  if (!s) return null
  const m = /^it_0*(\d+)$/i.exec(s) ?? /^0*(\d+)$/.exec(s)
  return m ? 'ord:' + m[1] : 'id:' + s.toLowerCase()
}

/** 两个一版引用说的是不是同一版：`it_0002` / `2` / `02` 互相相等；非数字 id 只跟字面相同的自己相等 */
export function sameItRef(a: string | null | undefined, b: string | null | undefined): boolean {
  const ka = itRefKey(a)
  return ka != null && ka === itRefKey(b)
}

/** 地址里是不是「纯数字版序」（`2` / `02`）。两种写法的取数语义不同：
 *  reviews.* 认版序，iterations.get / iterations.fork 只认 it_id。 */
export function isOrdinalRef(ref: string | null | undefined): boolean {
  return typeof ref === 'string' && /^0*\d+$/.test(ref.trim())
}

/** 看起来就是 it_id（`it_0002` / `it_ab12`）：只用来判「这个值值不值得当权威用」，不是格式校验 */
export function isItId(ref: string | null | undefined): boolean {
  return typeof ref === 'string' && /^it_[0-9a-z]+$/i.test(ref.trim())
}

/** 这条检视事件说的是不是「这个项目的这一版」：review.started / review.done / review.updated 的 payload 都带这两项。
 *  页面用它当 refetch 的过滤条件 —— 别的项目的检视进度不该把这一版页面的请求打出去。
 *
 *  `alias` = 已经拿到的权威 it_id（reviews.get 回的 `iteration`）：版序地址 + 稀疏 it_id 的项目（第 2 版其实是
 *  `it_0007`）靠它才对得上；拿不到别名时按数字段归一（`2` ↔ `it_0002`），常见情况不漏。
 *
 *  payload 里的 `iteration` **不是字符串就明确忽略**（回 false）：契约里它是 it_id 字符串（rpc.py 的 bus.emit），
 *  收到数字说明对端不是这个契约 —— 不把它猜成「第 N 版」，宁可少刷一次，也不把别版的状态摆到这一版上。 */
export function reviewEventFor(payload: unknown, project_id: string, iteration: string, alias?: string | null): boolean {
  if (!payload || typeof payload !== 'object') return false
  const o = payload as Record<string, unknown>
  if (o.project_id !== project_id) return false
  if (typeof o.iteration !== 'string') return false
  if (sameItRef(o.iteration, iteration)) return true
  return alias != null && sameItRef(o.iteration, alias)
}

/** reviews.get 回执里那一版到底是谁（it_id）：版序地址上服务端按同一个参数解出来的 `iteration` 就是答案
 *  （同一个 route param、同一处 iteration_of，不是猜）；it_id 地址上必须与地址是同一版。
 *  对不上回 null —— 页面按「还没加载出来」处理，绝不把别版的结论摆在这一版上（错页防线，见 sameReviewIteration）。 */
export function reviewItFor(env: ReviewEnvelope | null | undefined, routeIt: string): string | null {
  const got = env?.iteration
  if (!isItId(got)) return null
  if (isOrdinalRef(routeIt)) return String(got).trim()
  return sameItRef(got, routeIt) ? String(got).trim() : null
}

/** 还在跑：这两种态要给「取消」入口，也不给半截结论 */
export const reviewInFlight = (state: ReviewEnvelopeState | null | undefined): boolean =>
  state === 'queued' || state === 'running'

/** 跑完了但没有报告：这三种态说明本次没出结论（不是「没检视过」）。
 *  词表在 lib/group.ts 的 REVIEW_STOPPED 一处维护（六态：queued / running / done / failed / timeout / cancelled），
 *  这里只转一手——认不出来的词（含 not_reviewed）按「不知道」处理，不猜。 */
export const reviewStopped = (state: ReviewEnvelopeState | null | undefined): boolean => isReviewStopped(state)

/** 这一版页面按状态分的那四支（P1-1）：还没检视 / 在跑 / 出了结论 / 跑完没报告。
 *  为什么收在一处：分叉散在页面里就会各写一遍 `state === 'running' || state === 'queued'`，
 *  错一处就是「在跑的时候还给发起按钮」——用户点两次，后端 enqueue 不去重，两条并发 job 一起跑。 */
export type ReviewBranch = 'idle' | 'running' | 'done' | 'stopped'

export function reviewUiBranch(state: ReviewEnvelopeState | null | undefined): ReviewBranch {
  if (reviewInFlight(state)) return 'running'
  if (state === 'done') return 'done'
  if (reviewStopped(state)) return 'stopped'
  return 'idle' // not_reviewed / 没拿到 / 认不出的词：按「还没检视」渲染，发起按钮照给
}

/** 页面该按哪一态渲染：实时事件（review.updated，最新一次迁移）优先，其次 reviews.get 的 state，
 *  最后才看 iterations.get 的检视存根 —— 那个 Join 只连 `done` 那一条（core/src/pam/iteration/rpc.py 的
 *  iterations_get），有存根就等于「出过结论」。三处都没有 = null（还没检视 / 不知道），页面走 idle。 */
export function reviewStateOf(
  env: ReviewEnvelope | null,
  update: ReviewUpdate | null,
  stub: ReviewStub | null | undefined,
): ReviewEnvelopeState | null {
  if (update) return update.state
  if (env?.state) return env.state
  if (stub) return 'done'
  return null
}

/**
 * 这一版检视的最新状态（来自 review.updated）。进页面那一次 `reviews.get` 才是权威初值，
 * 这里只负责「任务在页面上跑着的时候」把状态推到 UI —— 所以初值是 null（还没收到任何事件）。
 * 换了 pid / it：上一版的事件不能带到新的一版上（错页），seen.key 对不上就当没收到。
 * 过滤走 sameItRef：版序地址（`2`）也要认得出 `it_0002` 的事件（P1-3）。
 */
export function useReviewProgress(project_id: string, iteration: string): ReviewUpdate | null {
  const key = project_id + '\u0000' + (itRefKey(iteration) ?? iteration)
  const [seen, setSeen] = useState<{ key: string; update: ReviewUpdate } | null>(null)
  useEvents(['review.updated'], (e) => {
    const u = reviewUpdateOf(e.payload)
    if (!u || u.project_id !== project_id || !sameItRef(u.iteration, iteration)) return
    setSeen({ key, update: u })
  })
  return seen && seen.key === key ? seen.update : null
}
