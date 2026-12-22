// 干什么：本机核依赖没装上的提示（hello_ok.deps / deps.status）单测：只有 ok === false 才出一句，旧 Core 没这个字段不出；后台补装好了提示收起。
// 怎么跑（web/ 下）：npx rolldown test/deps.test.ts --file /tmp/deps.test.mjs --platform node && node --test /tmp/deps.test.mjs
// 需要：web/node_modules；不依赖 React、Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import type { CoreClient } from '../src/lib/client'
import { attachDeps, currentDepsOk, depsHint, depsOk } from '../src/lib/deps'

test('depsOk: 只有明确 ok=false 才算没装上；缺字段（旧 Core）、ok=true 都算装好了', () => {
  assert.equal(depsOk({ ok: false, missing: ['mcp==1.0'] }), false)
  assert.equal(depsOk({ ok: true, missing: [] }), true)
  assert.equal(depsOk(undefined), true)
  assert.equal(depsOk(null), true)
})

test('depsHint: 装好了不出条，没装上一句', () => {
  assert.equal(depsHint(true), null)
  assert.equal(depsHint(false), '更新依赖没装上，部分功能暂不可用。')
})

test('attachDeps: hello_ok 带 ok=false 出提示，Core 后台补装好了发 deps.status 收起', () => {
  const subs: ((e: { event: string; payload: unknown }) => void)[] = []
  attachDeps({ on: (f: (e: { event: string; payload: unknown }) => void) => { subs.push(f); return () => {} } } as unknown as CoreClient)
  const send = (event: string, payload: unknown) => subs.forEach((f) => f({ event, payload }))
  send('_connected', { deps: { ok: false, missing: ['mcp==1.0'] } })
  assert.equal(currentDepsOk(), false)
  send('deps.status', { ok: true, missing: [] })
  assert.equal(currentDepsOk(), true)
  assert.equal(depsHint(currentDepsOk()), null)
})
