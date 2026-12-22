// 干什么：检视任务流（异步）在 web 侧的三件事 ——
//   ① 6 态渲染：queued / running / done / failed / timeout / cancelled（真 SSR，用 queryCache 喂回执）；
//   ② review.updated 驱动刷新：事件过滤认得出「是不是这一版」，报告页把三条检视事件都登记成重拉触发条件，
//      且不再用定时轮询顶上；
//   ③ 全局检视设置失效：project.updated（project_id="*", change="review_settings"）要连带继承全局的项目页一起刷。
//   外加两条守卫：IterationDetail 不再用 630s 超时补丁等报告落盘，发起成功就转报告页看进度。
// 怎么跑（web/ 下）：bash test/run_all.sh reviewTask
// 需要：web/node_modules；服务端渲染（渲染不跑 effect，回执按 useGroupQuery 成功后的样子放进 queryCache）；不连 Core。
import './env-stub'
import './dom-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { CoreCtx } from '../src/lib/core'
import { cacheKey, queryCache } from '../src/lib/jobs'
import {
  asReviewEnvelopeState, asReviewState, groupRpc,
  type Iteration, type ReviewEnvelope, type ReviewEnvelopeState, type ReviewState,
} from '../src/lib/group'
import {
  isItId, isOrdinalRef, itRefKey, reviewEventFor, reviewInFlight, reviewItFor, reviewStateOf, reviewStopped,
  reviewUiBranch, reviewUpdateOf, sameItRef,
} from '../src/lib/reviewTask'
import { reviewSettingsChanged } from '../src/lib/reviewGate'
import { reviewStateLabel, reviewStoppedText } from '../src/lib/groupI18n'
import { unknownOutcome } from '../src/lib/errors'
import { ReviewReport } from '../src/pages/ReviewReport'
import { IterationDetail } from '../src/pages/IterationDetail'

const PID = 'proj_review_a'
const IT = 'it_0002'
const KEY = cacheKey('reviews.get', JSON.stringify({ project_id: PID, iteration: IT }))
/** 这一版页面（IterationDetail）的两份取数：iterations.get 的行走一版没有检视存根的样子 */
const IT_KEY = cacheKey('iterations.get', JSON.stringify({ project_id: PID, it_id: IT }))
const itRow: Iteration = { it_id: IT, project_id: PID, version: 'v0.2', summary: '第二版', changes: [] }

/** 假 Core：SSR 不跑 effect，替换 RPC 只为了「万一有人真发请求」时有个确定答复 */
const fakeCore = () => ({
  info: { state: 'connected' },
  session: { owner_id: 'own_owner' },
  on: () => () => {},
  onState: () => () => {},
  request: async () => ({}),
})

/** 渲染报告页：把 reviews.get 的回执按 useGroupQuery 成功后的样子放进 queryCache（effect 不跑，请求不会真发） */
function render(env: ReviewEnvelope): string {
  queryCache.set(KEY, env)
  const html = renderToStaticMarkup(h(CoreCtx.Provider, { value: fakeCore() } as never, h(ReviewReport, { pid: PID, it: IT })))
  queryCache.delete(KEY)
  return html
}
const textOf = (html: string) => html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ')

/** 渲染这一版页面：两份回执按 useGroupQuery 成功后的样子放进 queryCache（effect 不跑，请求不真发） */
function renderIteration(env: ReviewEnvelope | null, row: Iteration = itRow): string {
  queryCache.set(IT_KEY, row)
  if (env) queryCache.set(KEY, env)
  const html = renderToStaticMarkup(h(CoreCtx.Provider, { value: fakeCore() } as never, h(IterationDetail, { pid: PID, it: IT })))
  queryCache.delete(IT_KEY)
  queryCache.delete(KEY)
  return html
}

/** 一版已经出结论的回执（review.json 的真心字段：verdict / findings / iteration） */
const doneEnv: ReviewEnvelope = {
  iteration: IT,
  state: 'done',
  review: {
    review_id: 'rev_0001',
    project_id: PID,
    iteration: IT,
    verdict: 'pass',
    score: 0.9,
    findings: [{
      id: 'f_1', severity: 'minor', axis: 'data_provenance', claim: '第三页那个数字没有出处',
      evidence: [{ type: 'source_absent', path: 'draft.md', loc: 'L12' }], fix_suggestion: '把出处补在脚注里',
    }],
    cost: { wall_ms: 1200, tokens: 30 },
    created_at: '2026-12-14T00:00:00Z',
  },
}

// ---------------------------------------------------------------------------
// ① 6 态渲染
// ---------------------------------------------------------------------------

test('running：说清正在检视这一版，给取消入口，不给半截结论', () => {
  const html = render({ review: null, iteration: IT, state: 'running' })
  const txt = textOf(html)
  assert.match(txt, /正在检视这一版…/)
  assert.match(txt, /正在检视/, '状态词上屏（reviewStateLabel）')
  assert.match(txt, /取消检视/, 'running 态要有可取消入口（走 reviews.cancel）')
  assert.doesNotMatch(txt, /结论是/, '在跑的时候不显示半截结论')
})

test('queued：排队中，同样给取消入口', () => {
  const txt = textOf(render({ review: null, iteration: IT, state: 'queued' }))
  assert.match(txt, /检视已排队，马上开始。/)
  assert.match(txt, /排队中/)
  assert.match(txt, /取消检视/)
})

test('done：出结论就渲染报告（结论徽标 + findings），不再有取消入口', () => {
  const html = render(doneEnv)
  const txt = textOf(html)
  assert.match(txt, /通过/)
  assert.match(txt, /第三页那个数字没有出处/)
  assert.match(txt, /把出处补在脚注里/)
  assert.doesNotMatch(txt, /取消检视/)
  assert.doesNotMatch(txt, /正在检视这一版…/)
})

test('failed / timeout / cancelled：三种「跑完没报告」各说各的，都指回这一版重来', () => {
  const failed = textOf(render({ review: null, iteration: IT, state: 'failed' }))
  assert.match(failed, /检视失败/)
  assert.match(failed, /这次没跑完，没有生成报告。回到这一版可以重新发起。/)
  assert.match(failed, /回到这一版/)
  assert.doesNotMatch(failed, /取消检视/)

  const timeout = textOf(render({ review: null, iteration: IT, state: 'timeout' }))
  assert.match(timeout, /检视超时/)
  assert.match(timeout, /这一轮等太久了，没有拿到完整结论。回到这一版可以重新发起。/)

  const cancelled = textOf(render({ review: null, iteration: IT, state: 'cancelled' }))
  assert.match(cancelled, /检视已取消/)
  assert.match(cancelled, /这次没有生成报告。回到这一版可以重新发起检视。/)
})

test('not_reviewed：没检视过是合法空态，不是错误态', () => {
  const txt = textOf(render({ review: null, iteration: IT, state: 'not_reviewed' }))
  assert.match(txt, /这一版还没检视/)
  assert.match(txt, /回到这一版可以发起检视/)
  assert.doesNotMatch(txt, /没加载出来/)
  assert.doesNotMatch(txt, /取消检视/)
})

test('六态的状态词只有一套（报告页与这一版页面共用 reviewStateLabel）', () => {
  const table: [ReviewState, string][] = [
    ['queued', '排队中'], ['running', '正在检视'], ['done', '已完成'],
    ['failed', '检视失败'], ['timeout', '检视超时'], ['cancelled', '已取消'],
  ]
  for (const [state, label] of table) assert.equal(reviewStateLabel(state), label)
  assert.equal(reviewStateLabel('not_reviewed'), '未检视')
  assert.equal(reviewStateLabel(undefined), '未检视')
  // 三种「跑完没报告」有标题有说明；done / 还没检视 没有这一套
  assert.ok(reviewStoppedText('failed') && reviewStoppedText('timeout') && reviewStoppedText('cancelled'))
  assert.equal(reviewStoppedText('done'), null)
  assert.equal(reviewStoppedText('running'), null)
  assert.equal(reviewStoppedText('not_reviewed'), null)
})

test('在跑 / 跑完没报告 的判定（页面靠这两个函数分叉，不在页面里各写一遍）', () => {
  assert.deepEqual((['queued', 'running'] as const).map(reviewInFlight), [true, true])
  assert.deepEqual((['done', 'failed', 'timeout', 'cancelled', 'not_reviewed', undefined] as const).map(reviewInFlight), [false, false, false, false, false, false])
  assert.deepEqual((['failed', 'timeout', 'cancelled'] as const).map(reviewStopped), [true, true, true])
  assert.deepEqual((['queued', 'running', 'done', 'not_reviewed'] as const).map(reviewStopped), [false, false, false, false])
})

// ---------------------------------------------------------------------------
// ② review.updated 驱动刷新（事件过滤）
// ---------------------------------------------------------------------------

test('review.updated：四个字段齐全才认，认不出的状态词不猜成任何一态', () => {
  assert.deepEqual(reviewUpdateOf({ project_id: PID, iteration: IT, review_id: 'rev_1', state: 'running' }),
    { project_id: PID, iteration: IT, review_id: 'rev_1', state: 'running' })
  for (const state of ['done', 'failed', 'timeout', 'cancelled', 'queued']) {
    assert.equal(reviewUpdateOf({ project_id: PID, iteration: IT, review_id: 'rev_1', state })?.state, state)
  }
  assert.equal(reviewUpdateOf({ project_id: PID, iteration: IT, review_id: 'rev_1', state: 'not_reviewed' }), null,
    'not_reviewed 不是任务流状态（只有 reviews.get 会回它）')
  assert.equal(reviewUpdateOf({ project_id: PID, iteration: IT, review_id: 'rev_1', state: 'half_done' }), null)
  assert.equal(reviewUpdateOf({ project_id: PID, iteration: IT, review_id: 'rev_1' }), null, '缺 state 不算一条迁移')
  assert.equal(reviewUpdateOf({ project_id: PID, iteration: IT, state: 'running' }), null, '缺 review_id 不认')
  assert.equal(reviewUpdateOf({ project_id: PID, state: 'running' }), null, '缺 iteration 不认')
  assert.equal(reviewUpdateOf(null), null)
  assert.equal(reviewUpdateOf('running'), null)
})

test('事件过滤：只有「这个项目的这一版」的事件才让这一页重拉', () => {
  const u = { project_id: PID, iteration: IT, review_id: 'rev_1', state: 'running' }
  assert.equal(reviewEventFor(u, PID, IT), true)
  assert.equal(reviewEventFor({ ...u, iteration: 'it_0003' }, PID, IT), false, '别的版本不惊动这一页')
  assert.equal(reviewEventFor({ ...u, project_id: 'proj_b' }, PID, IT), false, '别的项目不惊动这一页')
  assert.equal(reviewEventFor({ project_id: PID }, PID, IT), false)
  assert.equal(reviewEventFor(undefined, PID, IT), false)
})

test('状态词解析：认不出来的值一律 undefined（不猜成 done / running）', () => {
  assert.equal(asReviewState('running'), 'running')
  assert.equal(asReviewState('not_reviewed'), undefined)
  assert.equal(asReviewState('weird'), undefined)
  assert.equal(asReviewState(3), undefined)
  assert.equal(asReviewEnvelopeState('not_reviewed'), 'not_reviewed')
  assert.equal(asReviewEnvelopeState('done'), 'done')
  assert.equal(asReviewEnvelopeState('weird'), undefined)
})

test('源码守卫：报告页订阅 review.updated 并按这一版过滤，事件驱动刷新而不是定时轮询', () => {
  const src = readFileSync('src/pages/ReviewReport.tsx', 'utf8')
  assert.match(src, /'review\.started', 'review\.done', 'review\.updated'/, '三条检视事件都要登记成重拉触发条件')
  // 断言更新（P1-3）：过滤函数多了一个 alias 实参（reviews.get 解出来的权威 it_id），用来在版序地址（i/2）上
  // 认出 it_id 事件；过滤这件事本身没变，仍然是 reviewEventFor(payload, pid, 地址段, 权威段)。
  assert.match(src, /\(e\) => reviewEventFor\(e\.payload, pid, it, itRef\.current\)/, '事件必须按 pid + iteration 过滤')
  assert.match(src, /const running = reviewInFlight\(state\)/, '在跑 / 跑完的分叉走 reviewInFlight')
  assert.match(src, /reviewStoppedText\(state\)/, '三种「跑完没报告」的文案走 reviewStoppedText')
  assert.match(src, /groupRpc\.cancelReview/, '取消走既有 reviews.cancel 封装')
  assert.doesNotMatch(src, /setTimeout\(q\.refetch, 3000\)/, '不再用 3 秒轮询顶事件')
})

test('源码守卫：取数 hook 支持事件过滤（不传就还是老行为）', () => {
  const src = readFileSync('src/lib/group.ts', 'utf8')
  assert.match(src, /accept\?: \(e: EventFrame\) => boolean/, 'useGroupQuery 要有可选的 accept')
  assert.match(src, /if \(!accept \|\| accept\(e\)\) void run\(true\)/, '事件到了先问 accept 再重拉')
})

// ---------------------------------------------------------------------------
// P1-1：这一版页面读 reviews.get、订阅 review.started、按四支渲染（在跑就不给发起）
// ---------------------------------------------------------------------------

test('状态 → 渲染分支真值表：六态 + 还没检视 + 没拿到，一支不多一支不少', () => {
  const table: [ReviewEnvelopeState | null | undefined, string][] = [
    ['queued', 'running'], ['running', 'running'],
    ['done', 'done'],
    ['failed', 'stopped'], ['timeout', 'stopped'], ['cancelled', 'stopped'],
    ['not_reviewed', 'idle'], [null, 'idle'], [undefined, 'idle'],
  ]
  for (const [state, branch] of table) assert.equal(reviewUiBranch(state), branch, `state=${String(state)}`)
})

test('页面按哪一态渲染：实时事件 > reviews.get > iterations.get 的 done 存根；都没有 = 不知道', () => {
  const env: ReviewEnvelope = { review: null, iteration: IT, state: 'running' }
  assert.equal(reviewStateOf(env, { project_id: PID, iteration: IT, review_id: 'rev_1', state: 'done' }, null), 'done',
    '最新一条 review.updated 说了算')
  assert.equal(reviewStateOf(env, null, null), 'running', '没有事件就用 reviews.get 的 state（首次进页面的初值）')
  assert.equal(reviewStateOf(null, null, { verdict: 'pass' }), 'done',
    'iterations.get 的 review 只 Join done 那一条：有存根就是出了结论')
  assert.equal(reviewStateOf(null, null, null), null, '三处都没有 = 不知道（页面走 idle）')
})

test('在跑（queued / running）：这一版页面不给发起入口，只给看进度', () => {
  for (const state of ['queued', 'running'] as const) {
    const html = renderIteration({ review: null, iteration: IT, state })
    const txt = textOf(html)
    assert.match(txt, /正在检视|排队中/, `${state} 要有状态徽标`)
    assert.match(txt, /已发起检视，正在后台跑/, `${state} 要说清在后台跑`)
    assert.match(txt, /查看检视进度|看检视进度/, `${state} 要给去报告页的入口`)
    // 按按钮的标签判（散文里也有「已发起检视」这几个字，不能拿子串当守卫）
    assert.doesNotMatch(html, />发起检视</, `${state} 不能有「发起检视」按钮`)
    assert.doesNotMatch(html, />重新发起检视</, `${state} 也不能有「重新发起检视」按钮`)
  }
})

test('还没检视：给发起入口（既不是在跑，也不是错误态）', () => {
  const txt = textOf(renderIteration({ review: null, iteration: IT, state: 'not_reviewed' }))
  assert.match(txt, /这一版还没检视/)
  assert.match(txt, /发起检视/)
})

test('出了结论：摆结论 + 看原因（终态上再来一轮是另一件事，不受 P1-1 限制）', () => {
  const env: ReviewEnvelope = { review: { review_id: 'rev_1', iteration: IT, verdict: 'pass' }, iteration: IT, state: 'done' }
  const txt = textOf(renderIteration(env))
  assert.match(txt, /结论是「通过」。/)
  assert.match(txt, /看原因/)
  assert.doesNotMatch(txt, /已发起检视，正在后台跑/, '出了结论就不该再说「在跑」')
  assert.doesNotMatch(txt, /这一版还没检视/, '出了结论不是「还没检视」')
})

test('跑完没报告（failed / timeout / cancelled）：终态文案 + 重新发起，不再说「还没检视」', () => {
  for (const state of ['failed', 'timeout', 'cancelled'] as const) {
    const stopped = reviewStoppedText(state)
    assert.ok(stopped)
    const txt = textOf(renderIteration({ review: null, iteration: IT, state }))
    assert.match(txt, new RegExp(reviewStateLabel(state)), `${state} 要上状态词`)
    assert.ok(txt.includes(stopped.text), `${state} 要说这一轮的终态理由：${stopped.text}`)
    assert.match(txt, /重新发起检视/, `${state} 允许重新来一轮（终态，不是重复点）`)
    assert.doesNotMatch(txt, /这一版还没检视/, `${state} 不是「还没检视」`)
  }
})

test('源码守卫：这一版页面挂载时读 reviews.get、订阅 review.started，并按 reviewUiBranch 四支渲染', () => {
  const src = readFileSync('src/pages/IterationDetail.tsx', 'utf8')
  assert.match(src, /useGroupQuery<ReviewEnvelope>\('reviews\.get'/,
    '这一版页面要读 reviews.get（iterations.get 的 review 只 Join done，分不清「没检视过」和「在跑」）')
  assert.match(src, /\['review\.started', 'review\.done', 'review\.updated'\]/, '三件检视事件都要订着（含 review.started）')
  assert.match(src, /const branch = reviewUiBranch\(state\)/, '四支渲染的分叉只认 reviewUiBranch')
  assert.match(src, /branch === 'running' \|\| busy === 'review'/, '在跑时不渲染发起按钮（点两次就是两条并发 job）')
})

// ---------------------------------------------------------------------------
// P1-3：版序地址（i/2）与事件里的 it_id（it_0002）归一后比较，不再严比字符串
// ---------------------------------------------------------------------------

test('一版引用的归一：it_0002 / 2 / 02 是同一版；认不出的写法只跟自己相等', () => {
  assert.equal(sameItRef('it_0002', '2'), true)
  assert.equal(sameItRef('it_0002', '02'), true)
  assert.equal(sameItRef('2', 'it_0002'), true)
  assert.equal(sameItRef('it_0002', 'it_0003'), false)
  assert.equal(sameItRef('it_ab12', 'it_ab12'), true)
  assert.equal(sameItRef('it_ab12', 'ab12'), false, '非数字 id 不走版序归一')
  assert.equal(sameItRef('', 'it_0002'), false)
  assert.equal(sameItRef(undefined, undefined), false, '两个「不知道」不算同一版')
  assert.equal(itRefKey(' it_0002 '), 'ord:2')
  assert.equal(itRefKey('it_ab12'), 'id:it_ab12')
})

test('P1-3 反例转正例：路由 i/2 + 事件 iteration "it_0002" → 刷新', () => {
  const ev = { project_id: PID, iteration: 'it_0002', review_id: 'rev_1', state: 'running' }
  assert.equal(reviewEventFor(ev, PID, '2'), true, '版序地址要认得出 it_id 事件（不认就是「三事件全判假、永不再刷新」）')
  assert.equal(reviewEventFor(ev, PID, 'it_0002'), true)
  assert.equal(reviewEventFor({ ...ev, iteration: 'it_0003' }, PID, '2'), false, '别的版本不惊动这一页')
  // 稀疏 it_id（第 2 版其实是 it_0007）靠 reviews.get 的权威 it_id 当别名对上
  assert.equal(reviewEventFor({ ...ev, iteration: 'it_0007' }, PID, '2'), false)
  assert.equal(reviewEventFor({ ...ev, iteration: 'it_0007' }, PID, '2', 'it_0007'), true)
})

test('事件里的 iteration 不是字符串：明确忽略，不猜成第 N 版', () => {
  const ev = { project_id: PID, iteration: 2, review_id: 'rev_1', state: 'running' }
  // 选择「忽略」而不是「按数字归一」：契约里 payload 的 iteration 是 it_id 字符串（rpc.py 的 bus.emit），
  // 收到数字说明对端不是这个契约 —— 按数字猜版序会把「哪个项目第 2 版」这种解释塞进总线事件，
  // 稀疏 it_id / 派生线的项目上一定猜错；宁可少刷一次（页面还有手刷入口），也不把别版状态摆到这一版上。
  assert.equal(reviewEventFor(ev, PID, '2'), false)
  assert.equal(reviewEventFor(ev, PID, 'it_0002'), false)
  assert.equal(reviewUpdateOf(ev), null, 'review.updated 也只认字符串 iteration')
})

test('reviewItFor：版序地址上服务端解出来的 iteration 就是这一版；it_id 地址上必须与地址同一版', () => {
  const env: ReviewEnvelope = { review: null, iteration: 'it_0002', state: 'not_reviewed' }
  assert.equal(reviewItFor(env, '2'), 'it_0002', '同一个参数、同一处 iteration_of：不是猜')
  assert.equal(reviewItFor(env, 'it_0002'), 'it_0002')
  assert.equal(reviewItFor(env, 'it_0003'), null, '回执写着别版 → 不认（错页防线）')
  assert.equal(reviewItFor({ review: null, iteration: 'nonsense' }, '2'), null, '解出来的不像 it_id → 不当权威')
  assert.equal(reviewItFor(null, '2'), null)
  assert.equal(isOrdinalRef('2'), true)
  assert.equal(isOrdinalRef('it_0002'), false)
  assert.equal(isItId('it_0002'), true)
  assert.equal(isItId('2'), false)
})

test('源码守卫：两个页面都用权威 it_id 过滤，并把版序地址 replace 成 it_id', () => {
  const detail = readFileSync('src/pages/IterationDetail.tsx', 'utf8')
  assert.match(detail, /reviewEventFor\(e\.payload, pid, it, itRef\.current\)/, '过滤要带权威 it_id 当别名')
  assert.match(detail, /replaceRoute\(groupLink\.iteration\(pid, canonical\)\)/,
    '版序地址要换成 it_id：iterations.get / iterations.fork 只认 it_id')
  const report = readFileSync('src/pages/ReviewReport.tsx', 'utf8')
  assert.match(report, /reviewEventFor\(e\.payload, pid, it, itRef\.current\)/)
  assert.match(report, /replaceRoute\(groupLink\.review\(pid, itId\)\)/)
})

// ---------------------------------------------------------------------------
// P1-2：fork 形状不符要带 code；没拿到确定的码一律按 unknown（不给「重试」）
// ---------------------------------------------------------------------------

test('fork 回执形状不对：抛错带 code=bad_shape（不再是一个没 code 的 Error）', async () => {
  const e: unknown = await groupRpc.fork(async () => ({ nothing: true }), PID, IT).then(() => null, (x: unknown) => x)
  assert.ok(e instanceof Error)
  assert.equal((e as Error).message, 'bad_shape', 'message 照旧：lib/core.tsx 与 lib/teamInvite.ts 按 message 认它')
  assert.equal((e as { code?: string }).code, 'bad_shape', 'code 必须有：页面靠它区分「明确失败」与「结果未知」')
  assert.equal(unknownOutcome((e as { code?: string }).code), true, '形状不符 = 结果未知（原线可能已经冻了）')
})

test('判 unknown 的口径：没 code 或 timeout / disconnected / bad_shape / in_progress；明确的失败码不算', () => {
  for (const code of [null, undefined, 'timeout', 'disconnected', 'bad_shape', 'in_progress']) {
    assert.equal(unknownOutcome(code), true, `code=${String(code)} 应判 unknown`)
  }
  for (const code of ['forbidden', 'project_frozen', 'not_found', 'not_implemented', 'bad_request']) {
    assert.equal(unknownOutcome(code), false, `code=${code} 是明确的失败，可以重试`)
  }
})

test('源码守卫：fork 的未知结果不给「重试」，先查一次真实状态再说', () => {
  const src = readFileSync('src/pages/IterationDetail.tsx', 'utf8')
  assert.match(src, /const unknownFork = forkUnknown \|\| !!landed/, 'unknown = 没拿到确定码，或查出已经建成')
  assert.match(src, /unknownOutcome\(code\)/, '判定走 lib/errors 的 unknownOutcome（!code 也算 unknown）')
  assert.match(src, /forked_to === pid/, '查真实状态按 forked_to 对上（fork 成功会冻原线并记它）')
  assert.match(src, /disabled=\{busy \|\| unknownFork\}/, '未知结果时「准备重跑」不可点（不许盲目再写一次）')
  assert.doesNotMatch(src, /const unknownFork = !!errorCode &&/, '旧的「有 code 才算 unknown」写法拆掉')
})

// ---------------------------------------------------------------------------
// ③ 全局检视设置失效
// ---------------------------------------------------------------------------

test('全局改检视设置（project_id="*"）：继承全局的项目页也要刷', () => {
  assert.equal(reviewSettingsChanged({ project_id: '*', change: 'review_settings' }, PID), true)
  // 全局设置卡自己（pid = ''）
  assert.equal(reviewSettingsChanged({ project_id: '*', change: 'review_settings' }, ''), true)
})

test('项目自己的检视设置变了：刷自己；别的项目、别的 change 不动这一页', () => {
  assert.equal(reviewSettingsChanged({ project_id: PID, change: 'review_settings' }, PID), true)
  assert.equal(reviewSettingsChanged({ project_id: 'proj_b', change: 'review_settings' }, PID), false)
  assert.equal(reviewSettingsChanged({ project_id: PID, change: 'members' }, PID), false)
  assert.equal(reviewSettingsChanged({ project_id: PID }, PID), false)
  assert.equal(reviewSettingsChanged(null, PID), false)
  // 全局卡不因为某个项目的设置变化而重取
  assert.equal(reviewSettingsChanged({ project_id: 'proj_b', change: 'review_settings' }, ''), false)
})

test('源码守卫：检视设置卡按 reviewSettingsChanged 过滤 project.updated', () => {
  const src = readFileSync('src/pages/ProjectSettings.tsx', 'utf8')
  assert.match(src, /reviewSettingsChanged\(e\.payload, pid\)/, '设置卡要用 reviewSettingsChanged 过滤事件')
  assert.match(src, /\['project\.updated', 'models\.updated'\]/, '两类事件都还要订着')
})

// ---------------------------------------------------------------------------
// 拆除 630s 超时补丁（发起 → 跳报告页看进度）
// ---------------------------------------------------------------------------

test('源码守卫：这一版页面不再为等报告落盘把 RPC 超时抬到 630s', () => {
  const src = readFileSync('src/pages/IterationDetail.tsx', 'utf8')
  assert.doesNotMatch(src, /630_000/, '630s 超时补丁要拆掉，走常规 RPC 超时')
  assert.doesNotMatch(src, /c\.request\(m, p,\s*[0-9_]{4,}/, '发起检视不再点名一个超长超时')
  assert.match(src, /await groupRpc\.startReview\(\(m, p\) => c\.request\(m, p\) as Promise<unknown>, pid, it\)/,
    'reviews.start 按默认超时发（异步任务流，只等前置校验）')
  assert.match(src, /if \(started\) go\(groupLink\.review\(pid, it\)\)/, '发起成功就转报告页看进度')
  // 断言更新（P1-1）：从前这里断言的是 `const live = progress && reviewInFlight(progress.state) ? progress : null`
  // —— 只看 review.updated，所以进页面时（还没有事件）不知道有一轮在跑，屏上照样是「未检视 + 发起检视」。
  // 现在状态由 reviewStateOf 合成（review.updated > reviews.get > iterations.get 的 done 存根），
  // 仍在跑的分支照样只认 queued / running（reviewUiBranch）。守卫的意图不变：在跑状态必须来自状态本身，不是猜的。
  assert.match(src, /const state = reviewStateOf\(env, progress, stub\)/,
    '在跑 / 出结论 / 跑完没报告的分叉来自合成后的状态（首次进页面也有初值）')
  assert.match(src, /const branch = reviewUiBranch\(state\)/, '四支渲染走 reviewUiBranch（不在页面里各写一遍状态判断）')
  assert.doesNotMatch(src, /检视已完成，可查看报告。/, '不再假装「发起就已完成」')
})
