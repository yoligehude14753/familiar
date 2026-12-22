// 干什么：phone.use 跑的过程中，Core 每走一步发 delta.tool_progress，工具卡活动行换成「第 N 步 · 哪个 App · 刚做了什么」；工具结束后不再改。
// 怎么跑（web/ 下）：npx rolldown test/toolProgress.test.ts --file /tmp/toolProgress.test.mjs --platform node && node --test /tmp/toolProgress.test.mjs
// 需要：web/node_modules；不连 Core，用假 client 喂事件。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { ChatStore } from '../src/lib/chat'

function make() {
  let fn: (e: any) => void = () => {}
  const c: any = { on: (f: any) => { fn = f }, request: async () => ({}), session: { node_id: 'n' } }
  const store = new ChatStore(c)
  return { store, ev: (event: string, payload: any) => fn({ event, payload, ts_ms: Date.now() }) }
}

test('每步进展换掉工具卡的活动行；结束后的进展不再改', () => {
  const { store, ev } = make()
  ev('_connected', { active_streams: [], status: [] })
  ev('delta.message_start', { session_id: 'main', message_id: 'a1', role: 'assistant' })
  ev('delta.tool_started', { session_id: 'main', message_id: 'a1', tool_call_id: 't1', name: 'phone.use', args: {} })
  const tool = () => store.get('main').messages.find((m) => m.message_id === 'a1')!.tools![0]
  assert.equal(tool().doing, undefined)
  ev('delta.tool_progress', { session_id: 'main', message_id: 'a1', tool_call_id: 't1', name: 'phone.use', doing: '第 1 步 · 美团 · 打开「美团」', step: 1 })
  assert.equal(tool().doing, '第 1 步 · 美团 · 打开「美团」')
  ev('delta.tool_progress', { session_id: 'main', message_id: 'a1', tool_call_id: 't1', name: 'phone.use', doing: '第 2 步 · 美团 · 点了「我的」', step: 2 })
  assert.equal(tool().doing, '第 2 步 · 美团 · 点了「我的」')
  ev('delta.tool_completed', { session_id: 'main', message_id: 'a1', tool_call_id: 't1', name: 'phone.use', status: 'ok' })
  ev('delta.tool_progress', { session_id: 'main', message_id: 'a1', tool_call_id: 't1', name: 'phone.use', doing: '第 3 步 · 美团 · 返回上一页', step: 3 })
  assert.equal(tool().doing, '第 2 步 · 美团 · 点了「我的」')
})

