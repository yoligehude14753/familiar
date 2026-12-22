// 干什么：工作流运行的停止原因——按 Core 给的 stop_reason 码取文案，不再匹配 error 里的中文（unify-structured-fields）。
// 怎么跑（web/ 下）：npx rolldown test/workflowStop.test.ts --file /tmp/workflowStop.test.mjs --platform node --module-types .css=empty && node --test --test-force-exit /tmp/workflowStop.test.mjs
// 需要：web/node_modules；不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { stopReason } from '../src/lib/workflows'

test('stop_reason 码 → 文案；与 error 原文无关', () => {
  assert.equal(stopReason('user_stop', 'x'), '你停止了这次运行。')
  assert.equal(stopReason('user_cancel'), '你取消了这次运行。')
  assert.equal(stopReason('approval_timeout'), '确认超时，没有运行。')
  assert.equal(stopReason('module_off'), '工作流功能已关闭。')
  assert.equal(stopReason('core_restart'), 'Familiar 重启时中断了。')
})

test('带「重启 / 用户停止」字样的失败说明不再被当成对应原因；other / 旧 Core 没给码就显示原文', () => {
  assert.equal(stopReason('other', '请重启浏览器后重试'), '请重启浏览器后重试')
  assert.equal(stopReason(undefined, '用户停止'), '用户停止')
  assert.equal(stopReason(null, null), '这次运行已停止。')
})
