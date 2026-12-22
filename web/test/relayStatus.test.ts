// 干什么：设备页中继开关下面的状态字：开着没连上写「已打开，正在连接…」，连上以后换成「已连上」，关着不写（lib/relayStatus.ts）。
//   设备页读 relay.get 的 connected，Core 在中继连上 / 断开时发 network.updated（core/tests/test_relay_link_state_event.py），页面靠它重读。
// 怎么跑（web/ 下）：npx rolldown test/relayStatus.test.ts --file /tmp/relayStatus.test.mjs --platform node && node --test /tmp/relayStatus.test.mjs
// 需要：web/node_modules；不连网。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { relayStatusLine } from '../src/lib/relayStatus'

test('开着没连上 = 正在连接；连上 = 已连上；关着不写', () => {
  assert.equal(relayStatusLine(true, false), '已打开，正在连接…')
  assert.equal(relayStatusLine(true, true), '已连上')
  assert.equal(relayStatusLine(false, false), '')
  assert.equal(relayStatusLine(false, true), '')
})
