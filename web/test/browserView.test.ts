// 干什么：云浏览器查看器连接提示（lib/browserView.ts connNote）：vnc 页 conn / reason → 显示哪句话。
//   0.3.7 A7：慢公网链路上握手完成后很久没画面，以前 conn 一到 connected 提示就没了、画面纯黑；现在 connected 以第一帧为准，
//   多了 slow（垫截图）和 failed/no_frame（明说「实时画面一直没传过来」）。
// 怎么跑（web/ 下）：npx rolldown test/browserView.test.ts --file /tmp/browserView.test.mjs --platform node && node --test /tmp/browserView.test.mjs
// 需要：web/node_modules；不依赖 React、Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { canTakeover, connNote } from '../src/lib/browserView'

test('握手完成前后都是 connecting，提示不消失', () => {
  assert.equal(connNote('connecting'), '正在连接…')
  assert.equal(connNote('reconnecting'), '正在重新连接…')
})

test('slow：画面还没到，先显示截图', () => {
  assert.equal(connNote('slow'), '实时画面还没传过来，先显示截图…')
})

test('failed 分「一直没传过来」和普通断开', () => {
  assert.equal(connNote('failed', 'no_frame'), '实时画面一直没传过来，可能是网络太慢')
  assert.equal(connNote('failed'), '连接已断开')
  assert.equal(connNote('failed', ''), '连接已断开')
})

test('connected / gone / 未知', () => {
  assert.equal(connNote('connected'), undefined)
  assert.equal(connNote(undefined), undefined)
  assert.equal(connNote('gone'), '这个浏览器已经关闭')
})

// bugs-0.3.9 A2：任务做完、窗口还开着时查看器里找不到接管入口
test('接管入口：已完成但窗口还在的任务也给；Core 不允许、窗口已关、没有实时画面、已在控制中不给', () => {
  const bt = (o: object) => ({ browser_task_id: 'browser-task:x', session_id: 's', title: 't', display_status: 'completed', preview_available: true,
    takeover_allowed: true, vnc_available: true, control_owner: 'agent', owner_kind: 'main_agent', ...o }) as any
  assert.equal(canTakeover(bt({})), true)
  for (const ds of ['working', 'waiting', 'needs_you', 'paused', 'failed']) assert.equal(canTakeover(bt({ display_status: ds })), true, ds)
  for (const ds of ['queued', 'starting', 'stopped']) assert.equal(canTakeover(bt({ display_status: ds })), false, ds)
  assert.equal(canTakeover(bt({ takeover_allowed: false })), false)   // 老 Core / 后台任务
  assert.equal(canTakeover(bt({ preview_available: false })), false)  // 窗口已关
  assert.equal(canTakeover(bt({ vnc_available: false })), false)
  assert.equal(canTakeover(bt({ control_owner: 'user' })), false)
  assert.equal(canTakeover(bt({ display_status: '', owner_kind: 'user' })), true)  // 手动窗口不看显示态
})
