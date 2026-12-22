// 检查衣橱的跨日、换装回执、离线和重连行为。
// 运行 bash web/test/run_all.sh wardrobe.test.ts
// 依赖仓库的 Node 测试桩，使用可控日期和 RPC。
import './env-stub'
import './dom-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { setImmediate as tick } from 'node:timers/promises'
import { createWardrobeStore, dailyLook } from '../src/components/soul/wardrobe'
import type { CoreClient } from '../src/lib/client'

function setup(host: string) {
  let date = new Date(2026, 11, 21, 12)
  let event: (e: any) => void, status: (s: any) => void
  const pending: { method: string; args: any; resolve: (x: any) => void; reject: (e: unknown) => void }[] = []
  const c = {
    info: { state: 'connected' },
    session: { host_id: host, owner_id: 'owner' },
    on: (cb: typeof event) => { event = cb; return () => {} },
    onState: (cb: typeof status) => { status = cb; cb(c.info); return () => {} },
    request: (method: string, args: any) => new Promise((resolve, reject) => pending.push({ method, args, resolve, reject })),
  }
  const store = createWardrobeStore(c as unknown as CoreClient, () => date)
  const sub = store.subscribe(() => {})
  return { ...store, sub, pending,
    connect(state: string) { c.info.state = state; status(c.info) },
    update(payload: any) { event({ event: 'wardrobe.updated', payload }) },
    tomorrow() { date = new Date(2026, 11, 22, 1) },
  }
}
const look = (outfit: string, rev: number) => ({ outfit, rev, mood: 'happy', manual: true, date: '2026-12-21' })

test('所有头像共用一次读取，连续选衣只显示最后一款，旧推送不会覆盖', async t => {
  const s = setup('rapid')
  t.after(s.sub)
  t.after(s.subscribe(() => {}))
  assert.equal(s.pending.length, 1)
  s.wear('02-dots')
  s.wear('05-stars')
  assert.equal(s.get().outfit, '05-stars')
  assert.equal(s.pending[1].method, 'wardrobe.wear')
  s.pending[1].resolve(look('02-dots', 2))
  await tick()
  assert.equal(s.pending[2].args.outfit, '05-stars')
  s.pending[2].resolve(look('05-stars', 3))
  s.pending[0].resolve(look('00-white', 1))
  await tick()
  s.update(look('04-gingham', 2))
  assert.equal(s.get().outfit, '05-stars')
  assert.equal(s.get().saving, false)
  s.update(look('01-bare', 4))
  assert.equal(s.get().outfit, '01-bare')
})

test('跨天恢复自动穿搭，昨日回执不覆盖今天，节日按当地日期计算', async t => {
  const s = setup('next-day')
  t.after(s.sub)
  s.wear('00-white')
  s.tomorrow()
  s.connect('reconnecting')
  s.connect('connected')
  s.pending[1].resolve(look('00-white', 8))
  await tick()
  assert.equal(s.get().date, '2026-12-22')
  assert.equal(s.get().manual, false)
  assert.equal(dailyLook(new Date(2026, 11, 25, 0, 15)).outfit, '11-christmas')
  assert.equal(dailyLook(new Date(2027, 0, 1, 0, 15)).outfit, '12-new-year')
})

test('重连后以 Core 的新快照为准，换装失败恢复到已确认款式', async t => {
  const s = setup('reset')
  t.after(s.sub)
  s.update(look('04-gingham', 9))
  s.connect('reconnecting')
  s.connect('connected')
  s.pending[1].resolve(look('00-white', 1))
  await tick()
  assert.equal(s.get().outfit, '00-white')
  s.wear('01-bare')
  s.pending[2].reject(new Error('timeout'))
  await tick()
  assert.equal(s.get().outfit, '00-white')
  assert.ok(s.get().error)
  s.wear('../unknown')
  assert.equal(s.pending.length, 3)
})
