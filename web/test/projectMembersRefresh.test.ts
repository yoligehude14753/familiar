// 干什么：两处「凭空订阅 / 旧状态词比较」的门禁，在单测这一层也钉住 ——
//   ① 项目成员页不再订 `member.updated`：proto/events.json 里没有这个事件、Core 里也没有发布点
//      （modules/REGISTRY.toml 里那条假登记已经删了，team/directory.py 的 MemberDirectory.bind 是唯一的订阅方），
//      刷新只靠 `project.updated{change:"members"}`（projects.members.add / remove / role + member.join 兑换后都发它）；
//   ② 检视六态里「跑完了但没有报告」只有 failed / timeout / cancelled 三个，词表只许在 lib/group.ts 维护一份：
//      timeout 在运行状态表是旧词、在检视六态是新词，散着比就会读错那一套（ratchet_stale_status.py 的 P3）。
// 怎么跑（web/ 下）：bash test/run_all.sh projectMembersRefresh
// 需要：web/node_modules；纯函数 + 源码守卫，不连 Core、不 SSR。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { asReviewState, isReviewStopped, projectMembersChanged } from '../src/lib/group'
import { reviewInFlight, reviewStopped } from '../src/lib/reviewTask'

const PID = 'proj_mem_a'

// ---------------------------------------------------------------------------
// ① 成员页的事件订阅
// ---------------------------------------------------------------------------

test('project.updated 里只有「这个项目的成员变了」才重拉成员表', () => {
  assert.equal(projectMembersChanged({ project_id: PID, change: 'members' }, PID), true)
})

test('别的项目的成员变了：不重拉（这条事件全项目共用一条总线）', () => {
  assert.equal(projectMembersChanged({ project_id: 'proj_b', change: 'members' }, PID), false)
})

test('全局检视设置（project_id="*"）与成员名单无关：不重拉', () => {
  assert.equal(projectMembersChanged({ project_id: '*', change: 'review_settings' }, PID), false)
})

test('同一个项目的别的 change（created / updated / deleted / review_settings）：不重拉', () => {
  for (const change of ['created', 'updated', 'deleted', 'review_settings']) {
    assert.equal(projectMembersChanged({ project_id: PID, change }, PID), false, change)
  }
})

test('缺 change / 缺 project_id / payload 不是对象：一律不重拉（不猜）', () => {
  assert.equal(projectMembersChanged({ project_id: PID }, PID), false)
  assert.equal(projectMembersChanged({ change: 'members' }, PID), false)
  assert.equal(projectMembersChanged(null, PID), false)
  assert.equal(projectMembersChanged('members', PID), false)
})

test('源码守卫：成员页订 project.updated 并按 pid + change 过滤，不再把 member.updated 当事件名', () => {
  const src = readFileSync('src/pages/ProjectMembers.tsx', 'utf8')
  // 只查字符串字面量（注释里点名这桩历史是可以的，那正是 E1 的由来）：真有人再订回去，这里先红。
  assert.doesNotMatch(src, /['"]member\.updated['"]/, 'member.updated 在 proto/events.json 里不存在（contract_scan 的 E1）')
  assert.match(src, /\['project\.updated'\]/, '只订 project.updated 一条')
  assert.match(src, /projectMembersChanged\(e\.payload, pid\)/, '事件必须按 pid + change 过滤')
})

// ---------------------------------------------------------------------------
// ② 检视六态：「跑完了但没有报告」只有一份词表
// ---------------------------------------------------------------------------

test('六态判定：在跑 = queued / running，跑完没报告 = failed / timeout / cancelled', () => {
  assert.deepEqual((['queued', 'running'] as const).map(reviewInFlight), [true, true])
  assert.deepEqual((['done', 'failed', 'timeout', 'cancelled', 'not_reviewed', undefined] as const).map(reviewInFlight),
    [false, false, false, false, false, false])
  assert.deepEqual((['failed', 'timeout', 'cancelled'] as const).map(reviewStopped), [true, true, true])
  assert.deepEqual((['queued', 'running', 'done', 'not_reviewed', undefined] as const).map(reviewStopped),
    [false, false, false, false, false])
})

test('认不出来的词一律「不知道」：不猜成 done，也不猜成 failed', () => {
  for (const weird of ['weird', 'half_done', 'stopped', 'pending', '', 3, null, undefined, {}]) {
    assert.equal(isReviewStopped(weird), false, String(weird))
    assert.equal(asReviewState(weird), undefined, String(weird))
  }
})

test('源码守卫：六态词表只有 lib/group.ts 一处，取数层只转一手', () => {
  const group = readFileSync('src/lib/group.ts', 'utf8')
  assert.match(group, /const REVIEW_STATES: readonly ReviewState\[\] = \['queued', 'running', 'done', 'failed', 'timeout', 'cancelled'\]/,
    '六态词表照 review/job_store.py 的 STATUSES 一字不差')
  assert.match(group, /const REVIEW_STOPPED: readonly ReviewState\[\] = \['failed', 'timeout', 'cancelled'\]/,
    '跑完没报告的三个在这里定义')
  assert.match(group, /export function isReviewStopped\(v: unknown\): boolean/, '判定只许问这个函数')
  const task = readFileSync('src/lib/reviewTask.ts', 'utf8')
  assert.match(task, /export const reviewStopped = .*=> isReviewStopped\(state\)/, '取数层不再自己比词')
})
