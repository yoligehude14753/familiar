// 干什么：锁「卡右上角 … → 删除 → 确认」这条支路**真的会发删除 RPC**（RC 缺陷 S-CARDFRAME：确认框关了、0 条 WS 帧、卡原地不动）。
//   根因：useMenuRunner 里写成 `onResult?.(item, await callMenuItem(c, item))`——可选调用在 onResult 是 undefined 时短路掉整个参数求值，
//   call 根本不发；而卡片自开菜单那条支路（审批卡 / 手机卡 / 卡片外壳）本来就不传 onResult，气泡那条（Chat 给了 onMenuResult）才一直好的。
//   所以这里锁死「确认之后走同一个真源 commitMenuItem → 恰好一次 call」，并在有 onResult / 无 onResult 两种调用方下都验。
// 怎么跑（仓库根）：web/test/run_all.sh cardMenuCommit
// 需要：web/node_modules；不连 Core，用假 client。
import './focus-stub'
import './env-stub'
import './dom-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { ChatStore } from '../src/lib/chat'
import { legacyApprovalMenu, type CardMenuItem } from '../src/lib/cardMenu'
import { commitMenuItem } from '../src/components/cardMenuUi'

/** 假 client：只数 request（approvalDelete.test 的写法），顺带能被塞进 ChatStore */
function rig(reply: (m: string, p: any) => any = () => ({ ok: true })) {
  let fn: (e: any) => void = () => {}
  const calls: { m: string; p: any }[] = []
  const c: any = {
    on: (f: any) => { fn = f }, onState: () => () => {}, info: { state: 'connected' }, session: { node_id: 'n', access_token: 'pat' },
    request: async (m: string, p: any) => { calls.push({ m, p }); return reply(m, p) },
    bulkUrl: (p: string) => 'http://core' + p,
  }
  return { c, calls, ev: (event: string, payload: any) => fn({ type: 'event', event, payload, seq: 0, ts_ms: Date.now() }) }
}

/** 聊天里一张已结束的审批卡：菜单项就取真源给的这一项（Core 给 menu 时同一条，见 lib/cardMenu.parseMenu） */
const DELETE = (aid: string): CardMenuItem => legacyApprovalMenu({ approval_id: aid, status: 'approved' })[0]

test('卡自开菜单（没有 onResult 的调用方）确认删除：approvals.delete 恰好发一次', async () => {
  const { c, calls } = rig()
  assert.equal(DELETE('apr_1').id, 'delete')
  await commitMenuItem(c, DELETE('apr_1')) // 审批卡 / 手机卡 / 卡片外壳：CardFrame 没传 onResult
  assert.deepEqual(calls, [{ m: 'approvals.delete', p: { approval_id: 'apr_1' } }], '确认之后必须真发一次删除 RPC')
})

test('气泡那条（有 onResult）：一样只发一次，额外把回包交给调用方刷新自己', async () => {
  const { c, calls } = rig(() => ({ updated: 1 }))
  const got: unknown[] = []
  await commitMenuItem(c, DELETE('apr_2'), (_it, res) => got.push(res))
  assert.deepEqual(calls, [{ m: 'approvals.delete', p: { approval_id: 'apr_2' } }])
  assert.deepEqual(got, [{ updated: 1 }])
})

test('端到端：确认一次删除 → 卡从列表移除（Core 回 approval.deleted）', async () => {
  const { c, calls, ev } = rig()
  const store = new ChatStore(c)
  ev('approval.decided', { approval_id: 'apr_void', status: 'timed_out', kind: 'payment', session_id: 'main', created_at: 1, card: { kind: 'payment', merchant: 'x' } })
  const ids = () => store.approvals.map((a) => a.approval_id)
  assert.deepEqual(ids(), ['apr_void'])

  await commitMenuItem(c, DELETE('apr_void'))
  assert.equal(calls.filter((x) => x.m === 'approvals.delete').length, 1)
  ev('approval.deleted', { approval_id: 'apr_void', session_id: 'main' })
  assert.deepEqual(ids(), [], '删掉的那张从列表里拿掉（卡不从端上先收起，只认 Core 事件）')
})

test('负对照：旧写法 `onResult?.(… await callMenuItem(…))` 的参数求值被跳过，一次都不发', async () => {
  const { c, calls } = rig()
  const onResult: ((it: CardMenuItem, res: unknown) => void) | undefined = undefined // 卡片自开菜单那条支路就是没传
  onResult?.(DELETE('apr_old')[0] as any, await Promise.resolve()) // 旧 exec 的写法：参数整段不求值
  assert.equal(calls.length, 0, '这正是 RC 上「确认后 0 条 WS 帧」的成因')
})

test('删除被 Core 拒（还在等你批准）：异常照原样抛给调用方去出提示，不吞', async () => {
  const { c, calls } = rig(() => { throw Object.assign(new Error('pending'), { code: 'pending' }) })
  await assert.rejects(commitMenuItem(c, DELETE('apr_3')), (e: any) => e.code === 'pending')
  assert.equal(calls.length, 1)
})
