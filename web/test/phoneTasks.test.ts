// 干什么：设置 › 设备 里「手机上的任务」每行的状态字（phone.tasks.list 的 status / position）。
// 怎么跑：web/node_modules/.bin/rolldown web/test/phoneTasks.test.ts --file /tmp/pam-phoneTasks.test.cjs --platform node --format cjs && node --test /tmp/pam-phoneTasks.test.cjs
// 需要：web/node_modules；不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { phoneTaskStatus } from '../src/lib/phoneTasks'

test('每种状态一句人话，排队的写第几个', () => {
  assert.equal(phoneTaskStatus({ run_id: 'a', status: 'running' }), '在做')
  assert.equal(phoneTaskStatus({ run_id: 'a', status: 'waiting_user' }), '等你回答')
  assert.equal(phoneTaskStatus({ run_id: 'a', status: 'waiting_approval' }), '等你批准')
  assert.equal(phoneTaskStatus({ run_id: 'a', status: 'done_waiting' }), '做完了，等你下一句')
  assert.equal(phoneTaskStatus({ run_id: 'a', status: 'paused' }), '让路中')
  assert.equal(phoneTaskStatus({ run_id: 'a', status: 'queued', position: 2 }), '排队中 · 第 2 个')
  assert.equal(phoneTaskStatus({ run_id: 'a', status: 'stopping' }), '正在停')
})
