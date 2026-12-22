// 验证临时流 UTF-8 偏移、快照恢复和删除终态围栏。
// 怎么跑（仓库根）：web/test/run_all.sh streamV2
// 需要：web/node_modules，不连 Core。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { StreamV2State, type StreamIdentity, type StreamFrame, type StreamSnapshot } from '../src/lib/streamV2'

const identity: StreamIdentity = { epoch: 'e', session_id: 's', turn_id: 't', message_id: 'm', generation: 'g1' }
const frame = (text: string, start = 0, channel = 'text'): StreamFrame => ({ ...identity, type: 'stream.frame', channel, text, start, end: start + new TextEncoder().encode(text).length })
const snapshot = (changes: Partial<StreamSnapshot> = {}): StreamSnapshot => ({ ...identity, type: 'stream.snapshot', request_id: 'r1', state: 'streaming', channels: { text: { text: '你好', end: 6 } }, ...changes })

test('持久开始之后才接收临时帧；按 UTF-8 字节去重，通道独立', () => {
  const state = new StreamV2State()
  assert.equal(state.frame(frame('你')), 'ignored')
  state.start(identity)
  assert.equal(state.frame(frame('你')), 'applied')
  assert.equal(state.frame(frame('你')), 'ignored')
  assert.equal(state.frame(frame('好', 3)), 'applied')
  assert.equal(state.frame(frame('想', 0, 'reasoning:r')), 'applied')
  state.start(identity)
  assert.deepEqual(state.get('m')?.channels, { text: { text: '你好', end: 6 }, 'reasoning:r': { text: '想', end: 3 } })
})

test('缺口和重叠要求快照且不修改现有内容', () => {
  const state = new StreamV2State(); state.start(identity); state.frame(frame('你'))
  assert.equal(state.frame(frame('好', 6)), 'snapshot')
  assert.equal(state.frame(frame('你好', 1)), 'snapshot')
  assert.equal(state.get('m')?.channels.text.text, '你')
  assert.equal(state.snapshot(snapshot(), 'other-request'), false)
  assert.equal(state.snapshot(snapshot(), 'r1'), true)
  assert.equal(state.frame(frame('呀', 6)), 'applied')
  assert.equal(state.get('m')?.channels.text.text, '你好呀')
})

test('快照不倒退，跨代只有当前请求的快照可确认，旧代帧丢弃', () => {
  const state = new StreamV2State(); state.start(identity); state.frame(frame('你好'))
  assert.equal(state.snapshot(snapshot({ channels: { text: { text: '你', end: 3 } } }), 'r1'), false)
  assert.equal(state.frame({ ...frame('新'), generation: 'g2' }), 'snapshot')
  state.start({ ...identity, generation: 'g2' })
  assert.equal(state.get('m')?.identity.generation, 'g1')
  assert.equal(state.snapshot(snapshot({ generation: 'g2', channels: { text: { text: '新', end: 3 } } }), 'r1'), true)
  assert.equal(state.frame(frame('旧', 6)), 'ignored')
  assert.equal(state.snapshot(snapshot(), 'r1'), false)
  assert.equal(state.get('m')?.channels.text.text, '新')
})

test('不同消息身份不能覆盖；终态和删除阻止迟到帧、快照与开始事件', () => {
  const state = new StreamV2State(); state.start(identity)
  assert.equal(state.frame({ ...frame('错'), turn_id: 'other' }), 'ignored')
  assert.equal(state.snapshot(snapshot({ session_id: 'other' }), 'r1'), false)
  state.frame(frame('你')); state.finish('m')
  assert.equal(state.frame(frame('好', 3)), 'ignored')
  assert.equal(state.snapshot(snapshot(), 'r1'), false)
  state.start(identity)
  assert.equal(state.get('m')?.state, 'complete')
  state.delete('m'); state.finish('m', 'error')
  assert.equal(state.get('m')?.state, 'deleted')
  assert.deepEqual(state.list(), [])
  assert.deepEqual(state.get('m')?.channels, {})
})

test('终态快照清除临时内容，清空后可进入新数据纪元', () => {
  const state = new StreamV2State(); state.start(identity); state.frame(frame('你'))
  assert.equal(state.snapshot(snapshot({ state: 'deleted', channels: {} }), 'r1'), true)
  assert.equal(state.get('m')?.state, 'deleted')
  assert.deepEqual(state.get('m')?.channels, {})
  state.clear(); state.start({ ...identity, epoch: 'new' })
  assert.equal(state.list()[0].epoch, 'new')
})

