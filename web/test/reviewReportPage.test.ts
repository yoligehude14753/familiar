// 干什么：检视报告页的「错页」防线（FIX-06 / Review §2.3 / WP-06 ①）。
//   错页有两种来源，都在取数层：① 同一页切了参数（it_0002 → it_0003），useState 里还躺着上一个 key 的数据；
//   ② 回来的回执写的是别的 iteration（缓存串了 / 后端回了别的版本）。两种都必须让页面显示「还没加载出来」，
//   而不是把上一版 / 别版的结论、分数、findings 摆在这一版的报告页上。
// 怎么跑（web/ 下）：bash test/run_all.sh reviewReportPage
// 需要：web/node_modules；纯函数 + 源码守卫，SSR 不参与（不连 Core）。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { keyedData, sameReviewIteration, type ReviewEnvelope } from '../src/lib/group'

const env = (it: string | undefined, reviewIt?: string): ReviewEnvelope => ({
  review: { review_id: `rev_${it ?? "x"}`, iteration: reviewIt },
  iteration: it,
  state: 'done',
})

test('回执就是这一版：认（页面照常渲染）', () => {
  assert.equal(sameReviewIteration(env('it_0003', 'it_0003'), 'it_0003'), true)
})

test('回执写着别的版本：不认（错页），哪怕 review 里没写 iteration', () => {
  assert.equal(sameReviewIteration(env('it_0002'), 'it_0003'), false)
})

test('review.json 里写着别的版本：不认（信封对了、正文是别版的）', () => {
  assert.equal(sameReviewIteration(env('it_0003', 'it_0002'), 'it_0003'), false)
})

test('缺字段不算错页（产品没存这个键是「没记」，不是「错」）', () => {
  assert.equal(sameReviewIteration({ review: null }, 'it_0003'), true)
  assert.equal(sameReviewIteration({ review: { review_id: 'rev_a' } }, 'it_0003'), true)
})

test('还没检视过（review=null，iteration 对得上）：认，页面走空态而不是错误态', () => {
  const e: ReviewEnvelope = { review: null, iteration: 'it_0003', state: 'not_reviewed' }
  assert.equal(sameReviewIteration(e, 'it_0003'), true)
})

test('切参数：上一个 key 的数据一律不认（这就是错页本身）', () => {
  const stale = { review: { review_id: 'rev_old' }, iteration: 'it_0002' }
  // state 里那份属于 it_0002 的 key，现在要的是 it_0003 —— 缓存里也没有 → 只能给 null（加载态）
  assert.equal(keyedData('reviews.get {"iteration":"it_0002"}', 'reviews.get {"iteration":"it_0003"}',
    stale, () => null), null)
})

test('切参数：新 key 命中缓存就用缓存那份（来回切页不闪空）', () => {
  const fresh = { review: { review_id: 'rev_new' }, iteration: 'it_0003' }
  const got = keyedData('k_it2', 'k_it3', { review: null }, (k) => (k === 'k_it3' ? fresh : null))
  assert.deepEqual(got, fresh)
})

test('key 没变：原样用 state 那份（不多查一次缓存）', () => {
  const same = { review: { review_id: 'rev_same' } }
  let asked = 0
  const got = keyedData('k', 'k', same, () => { asked++; return null })
  assert.deepEqual(got, same)
  assert.equal(asked, 0)
})

test('源码守卫：报告页必须先过 sameReviewIteration 才敢用回执（不许直接把 q.data 当 env）', () => {
  const src = readFileSync('src/pages/ReviewReport.tsx', 'utf8')
  // 断言更新（P1-3）：从前这里是 `sameReviewIteration(q.data, it)` —— 版序地址（i/2/review）上回执写着 it_0002，
  // 严比直接判成「错页」，页面永远停在加载态。现在先经 reviewItFor 把地址解析成权威 it_id（版序只有
  // reviews.* 认，服务端按同一个参数解出来的 iteration 就是这一版），再用同一个 sameReviewIteration 对账。
  // 守卫的意图不变：用回执之前必须过 sameReviewIteration，绝不把 q.data 直接当 env。
  assert.match(src, /const env = q\.data && itId && sameReviewIteration\(q\.data, itId\) \? q\.data : null/,
    'ReviewReport.tsx 的 env 必须过 sameReviewIteration（错页防线）')
  assert.match(src, /const itId = reviewItFor\(q\.data, it\)/, 'it_id 由 reviews.get 的 iteration 落地（reviewItFor）')
  assert.doesNotMatch(src, /const env = q\.data\s*$/m, 'ReviewReport.tsx 里不许有「直接把 q.data 当 env」的写法')
})

test('源码守卫：取数 hook 在参数变了之后必须换掉 state 里那份数据', () => {
  const src = readFileSync('src/lib/group.ts', 'utf8')
  assert.match(src, /if \(dataKey !== key\) \{/, 'useGroupQuery 必须在 key 变化时重置 state（否则新地址先摆着上一版）')
  assert.match(src, /keyedData\(dataKey, key, data,/, 'useGroupQuery 的渲染数据必须经 keyedData 对账')
})
