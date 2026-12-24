// 干什么：设置 › 数据源的后台推送刷新调度（lib/sources.ts 的 createSourcesRefresh）——在途 single-flight + 尾部防抖。
//         模拟 50 次连续 ingest.updated 突发推送：sources.list RPC 次数 <= 2，且最终拿到最新数据；手动刷新仍立即执行。
// 怎么跑（web/ 下）：bash test/run_all.sh dataSourcesRefresh
// 需要：web/node_modules；不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { SOURCES_REFRESH_DEBOUNCE_MS, createSourcesRefresh } from '../src/lib/sources'

function fakeClock() {
  let now = 0
  let seq = 0
  const timers = new Map<number, { at: number; fn: () => void }>()
  return {
    setTimeout: (fn: () => void, ms: number) => { const id = ++seq; timers.set(id, { at: now + ms, fn }); return id },
    clearTimeout: (id: unknown) => { timers.delete(id as number) },
    advance(ms: number) {
      now += ms
      for (;;) {
        const due = [...timers.entries()].filter(([, t]) => t.at <= now).sort((a, b) => a[1].at - b[1].at)
        if (!due.length) break
        for (const [id, t] of due) {
          if (!timers.has(id)) continue
          timers.delete(id)
          t.fn()
        }
      }
    },
    pending: () => timers.size,
  }
}

const settle = async () => {
  await new Promise<void>((resolve) => setImmediate(resolve))
  await new Promise<void>((resolve) => setImmediate(resolve))
}

test('50 次连续 ingest.updated 突发推送：只发 1 次 sources.list，最终拿到最新数据', async () => {
  assert.ok(SOURCES_REFRESH_DEBOUNCE_MS >= 500 && SOURCES_REFRESH_DEBOUNCE_MS <= 800, '尾部防抖窗口应在 500–800ms')
  const clock = fakeClock()
  let serverVersion = 0
  let rpc = 0
  let latest: number | null = null
  const refresh = createSourcesRefresh(async () => {
    rpc++
    latest = serverVersion
  }, { debounceMs: SOURCES_REFRESH_DEBOUNCE_MS, setTimeout: clock.setTimeout, clearTimeout: clock.clearTimeout })
  try {
    for (let i = 1; i <= 50; i++) {
      serverVersion = i
      refresh.notify() // 每次 ingest.updated 只通知调度器，不直接发 RPC
    }
    assert.equal(rpc, 0, '突发推送期间不应立刻发请求')
    clock.advance(SOURCES_REFRESH_DEBOUNCE_MS)
    await settle()
    assert.ok(rpc <= 2, `突发推送发出了 ${rpc} 个 sources.list RPC`)
    assert.equal(rpc, 1)
    assert.equal(latest, 50)
  } finally {
    refresh.dispose()
  }
})

test('已有 sources.list 在途时收到 50 次突发推送：只记 dirty，当前完成后至多补发 1 次并拿到最新数据', async () => {
  const clock = fakeClock()
  const pendingRuns: (() => void)[] = []
  let serverVersion = 1
  let rpc = 0
  let latest: number | null = null
  const refresh = createSourcesRefresh(() => {
    rpc++
    const seen = serverVersion
    return new Promise<void>((resolve) => {
      pendingRuns.push(() => { latest = seen; resolve() })
    })
  }, { debounceMs: SOURCES_REFRESH_DEBOUNCE_MS, setTimeout: clock.setTimeout, clearTimeout: clock.clearTimeout })
  try {
    const first = refresh.refresh() // 首屏/手动刷新正在途
    await settle()
    assert.equal(rpc, 1)
    for (let i = 2; i <= 51; i++) {
      serverVersion = i
      refresh.notify()
    }
    clock.advance(SOURCES_REFRESH_DEBOUNCE_MS)
    await settle()
    assert.equal(rpc, 1, '在途期间不得并发再发 sources.list')
    pendingRuns.shift()!() // 旧请求回包
    await settle()
    assert.ok(rpc <= 2, `在途 + 突发推送共发出 ${rpc} 个 sources.list RPC`)
    assert.equal(rpc, 2, '当前请求结束后只补发 1 次')
    pendingRuns.shift()!() // 补发请求回包
    await first
    assert.equal(latest, 51, '补发请求拿到最新数据')
    clock.advance(SOURCES_REFRESH_DEBOUNCE_MS * 2)
    await settle()
    assert.equal(rpc, 2)
  } finally {
    refresh.dispose()
  }
})

test('手动刷新立即执行，不等防抖窗口，并取消待触发的尾部刷新', async () => {
  const clock = fakeClock()
  let serverVersion = 7
  let rpc = 0
  const seen: number[] = []
  const refresh = createSourcesRefresh(async () => { rpc++; seen.push(serverVersion) }, {
    debounceMs: SOURCES_REFRESH_DEBOUNCE_MS, setTimeout: clock.setTimeout, clearTimeout: clock.clearTimeout,
  })
  try {
    refresh.notify()
    refresh.notify()
    assert.equal(clock.pending(), 1)
    await refresh.refresh()
    assert.equal(rpc, 1)
    assert.deepEqual(seen, [7])
    clock.advance(SOURCES_REFRESH_DEBOUNCE_MS * 2)
    await settle()
    assert.equal(rpc, 1, '已被手动刷新覆盖的尾部防抖不再发请求')
  } finally {
    refresh.dispose()
  }
})

test('手动刷新遇到在途请求也不并发：当前完成后立即补发一次，不经过防抖窗口', async () => {
  const clock = fakeClock()
  const pendingRuns: (() => void)[] = []
  let serverVersion = 1
  let rpc = 0
  let latest: number | null = null
  const refresh = createSourcesRefresh(() => {
    rpc++
    const seen = serverVersion
    return new Promise<void>((resolve) => { pendingRuns.push(() => { latest = seen; resolve() }) })
  }, { debounceMs: SOURCES_REFRESH_DEBOUNCE_MS, setTimeout: clock.setTimeout, clearTimeout: clock.clearTimeout })
  try {
    const first = refresh.refresh()
    await settle()
    assert.equal(rpc, 1)
    serverVersion = 2
    const manual = refresh.refresh()
    await settle()
    assert.equal(rpc, 1)
    pendingRuns.shift()!()
    await settle()
    assert.equal(rpc, 2, '不推进防抖时钟也要立即补发')
    pendingRuns.shift()!()
    await first
    await manual
    assert.equal(latest, 2)
  } finally {
    refresh.dispose()
  }
})

test('卸载 dispose 清理定时器并阻止在途结束后的补发，不再泄露请求', async () => {
  const clock = fakeClock()
  let rpc = 0
  const timerOnly = createSourcesRefresh(async () => { rpc++ }, {
    debounceMs: SOURCES_REFRESH_DEBOUNCE_MS, setTimeout: clock.setTimeout, clearTimeout: clock.clearTimeout,
  })
  timerOnly.notify()
  timerOnly.dispose()
  clock.advance(SOURCES_REFRESH_DEBOUNCE_MS * 2)
  await settle()
  assert.equal(rpc, 0)
  assert.equal(clock.pending(), 0)

  let release!: () => void
  const inflight = createSourcesRefresh(() => {
    rpc++
    return new Promise<void>((resolve) => { release = resolve })
  }, { debounceMs: SOURCES_REFRESH_DEBOUNCE_MS, setTimeout: clock.setTimeout, clearTimeout: clock.clearTimeout })
  const done = inflight.refresh()
  await settle()
  assert.equal(rpc, 1)
  inflight.notify()
  inflight.dispose()
  clock.advance(SOURCES_REFRESH_DEBOUNCE_MS * 2)
  await settle()
  release()
  await done
  await settle()
  assert.equal(rpc, 1)
  assert.equal(clock.pending(), 0)
})
