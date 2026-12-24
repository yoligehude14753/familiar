// 干什么：chat.history 合并（mergeHistory）不许用 undefined 覆写已有的真实工具耗时，也不能丢掉本地实时耗时。
// 怎么跑（web/ 下）：npx rolldown test/chatHistoryToolTiming.test.ts --file /tmp/chatHistoryToolTiming.test.mjs --platform node --module-types .css=empty && node --test --test-force-exit /tmp/chatHistoryToolTiming.test.mjs
// 需要：web/node_modules；不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { mergeHistory } from '../src/lib/chat'
import type { Message } from '../src/lib/types'

const msg = (id: string, tools: any[]): Message => ({ message_id: id, role: 'assistant', text: '', presentations: [], created_at: 1, tools })

test('mergeHistory：页里带回的真实工具耗时不被本地 undefined 覆写', () => {
  const page = msg('a1', [{ tool_call_id: 't1', name: 'exec.run', status: 'ok', started_at: 1000, ended_at: 4500 }])
  const local = msg('a1', [{ tool_call_id: 't1', name: 'exec.run', status: 'ok' }])
  const out = mergeHistory([local], [page])
  assert.equal(out[0].tools![0].started_at, 1000)
  assert.equal(out[0].tools![0].ended_at, 4500)
})

test('mergeHistory：本地实时收到的真实工具耗时仍覆盖旧页，不被 undefined 擦掉', () => {
  const page = msg('a1', [{ tool_call_id: 't1', name: 'exec.run', status: 'ok' }])
  const local = msg('a1', [{ tool_call_id: 't1', name: 'exec.run', status: 'ok', started_at: 2000, ended_at: 5000 }])
  const out = mergeHistory([local], [page])
  assert.equal(out[0].tools![0].started_at, 2000)
  assert.equal(out[0].tools![0].ended_at, 5000)
})
