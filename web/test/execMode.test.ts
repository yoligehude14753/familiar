// 验证首屏握手、断线重连、读取失败与执行权限变更。
// 怎么跑（web/ 下）：npx rolldown test/execMode.test.ts --file /tmp/execMode.test.mjs --platform node && node --test /tmp/execMode.test.mjs
// 需要：web/node_modules；不连 Core（假 client 只回内存里的应答）。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fullModeConfirmed, fullModeKey, loadExecMode, setExecMode, applyExecModeEvent, modeOf, retryExecMode, watchExecMode } from '../src/lib/execMode'

/** 假 client：按方法名给应答；respond 返回 undefined 表示抛 code（模拟 offline / unknown_method / forbidden） */
function fake(respond: (method: string) => unknown) {
  const calls: { method: string; params: unknown }[] = []
  const err = (code: string) => Object.assign(new Error(code), { code })
  const events = new Set<(e: { event: string }) => void>()
  const stateSubs = new Set<(info: { state: string }) => void>()
  const c = {
    calls,
    info: { state: 'connected' },
    emit(event: string) { events.forEach(fn => fn({ event })) },
    emitState(state: string) { c.info.state = state; stateSubs.forEach(fn => fn(c.info)) },
    request: async (method: string, params: unknown = {}) => {
      calls.push({ method, params })
      const r = respond(method)
      if (r === 'offline') throw err('offline')
      if (r === 'unknown_method') throw err('unknown_method')
      if (r === 'forbidden') throw err('forbidden')
      return r
    },
    on(fn: (e: { event: string }) => void) { events.add(fn); return () => events.delete(fn) },
    onState(fn: (info: { state: string }) => void) { stateSubs.add(fn); fn(c.info); return () => stateSubs.delete(fn) },
  }
  return c as any
}

test('权限菜单逐档解释文件和命令范围，设置行显示当前档位说明', () => {
  const src = readFileSync('src/components/ExecModeSwitch.tsx', 'utf8')
  assert.match(src, /t\('文件与命令权限'\)/)
  assert.doesNotMatch(src, /t\('[^']*Agent|无限模式/)
  assert.match(src, /read_only: t\('只能查看文件、运行只读命令'\)/)
  assert.match(src, /workspace: t\('可修改工作区内的文件，命令访问其他目录前会先问你'\)/)
  assert.match(src, /full: t\('可在工作区外修改文件、运行命令，危险命令仍需确认'\)/)
  assert.match(src, /hint: modeHint\[mode\]/)
  assert.match(src, /\{modeHint\[st.mode\]\}/)
  assert.match(src, /Familiar 将能读写工作区外的文件并运行命令，可能造成数据丢失。/)
})

test('断线（offline）不是「没有这个能力」：还会再问，不会判死', async () => {
  const c = fake(() => 'offline')
  await loadExecMode(c)
  await loadExecMode(c)
  assert.equal(c.calls.filter((x: any) => x.method === 'permissions.execution_mode.get').length, 2)
  assert.ok(c.calls.every((x: any) => x.method === 'permissions.execution_mode.get')) // 没去猜总表，也没判 supported=false
})

test('offline 之后重问一次就能读到（不判死）', async () => {
  let first = true
  const c = fake((m) => {
    if (m !== 'permissions.execution_mode.get') return 'unknown_method'
    if (first) { first = false; return 'offline' }
    return { execution_mode: 'full', read_only_message: '' }
  })
  await loadExecMode(c)
  await retryExecMode(c)
  assert.equal(c.calls.filter((x: any) => x.method === 'permissions.execution_mode.get').length, 2)
})

test('forbidden（不是本人设备 / 混合模式）同样只是「没读到」，继续可重试', async () => {
  const c = fake(() => 'forbidden')
  await loadExecMode(c)
  await loadExecMode(c)
  assert.equal(c.calls.filter((x: any) => x.method === 'permissions.execution_mode.get').length, 2)
})

test('半新 Core：get 通 unknown_method 就退 permissions.index，读到 execution_mode 即止', async () => {
  const c = fake((m) => (m === 'permissions.index' ? { groups: [], execution_mode: 'read_only' } : 'unknown_method'))
  await loadExecMode(c)
  assert.deepEqual(c.calls.map((x: any) => x.method), ['permissions.execution_mode.get', 'permissions.index'])
  assert.equal(modeOf({ groups: [], execution_mode: 'read_only' }), 'read_only')
})

test('老 Core：get / index / list 全 unknown_method 才判「没有这个能力」', async () => {
  const c = fake(() => 'unknown_method')
  await loadExecMode(c)
  assert.deepEqual(c.calls.map((x: any) => x.method), ['permissions.execution_mode.get', 'permissions.index', 'permissions.list'])
})

test('get 成功但回包形状认不出来：不许当成「没有这个能力」，按没读到处理并继续重试', async () => {
  const c = fake((m) => (m === 'permissions.execution_mode.get' ? { something_else: true } : 'unknown_method'))
  await loadExecMode(c)
  await loadExecMode(c) // 重试仍在问 get（没被判成 supported=false）
  assert.equal(c.calls.filter((x: any) => x.method === 'permissions.execution_mode.get').length, 2)
})

test('写挡位：permissions.execution_mode.set 成功即就地采用回包里的挡位', async () => {
  const c = fake((m) => {
    if (m === 'permissions.execution_mode.get') return { execution_mode: 'workspace' }
    if (m === 'permissions.execution_mode.set') return { execution_mode: 'full', previous: 'workspace' }
    return 'unknown_method'
  })
  await loadExecMode(c)
  assert.equal(await setExecMode(c, 'full'), true)
  assert.deepEqual(c.calls.at(-1), { method: 'permissions.execution_mode.set', params: { execution_mode: 'full' } })
})

test('写挡位：老 Core 回 unknown_method 才退 permissions.set_execution_mode', async () => {
  const c = fake((m) => {
    if (m === 'permissions.execution_mode.get') return { execution_mode: 'workspace' }
    if (m === 'permissions.set_execution_mode') return { execution_mode: 'read_only' }
    return 'unknown_method'
  })
  await loadExecMode(c)
  assert.equal(await setExecMode(c, 'read_only'), true)
  assert.deepEqual(c.calls.map((x: any) => x.method).slice(-2), ['permissions.execution_mode.set', 'permissions.set_execution_mode'])
})

test('permissions.updated 事件就地更新（别的端 / 壳改了，这里立刻跟手）', async () => {
  const c = fake(() => 'offline')
  await loadExecMode(c) // 读不到：failed
  applyExecModeEvent(c, { event: 'permissions.updated', payload: { execution_mode: 'full' } } as any)
  assert.equal(await setExecMode(c, 'full'), true) // 已经是 full：直接返回 true 不再写
  assert.equal(c.calls.filter((x: any) => x.method === 'permissions.execution_mode.set').length, 0)
})

test('未声明的权限事件不能让客户端误以为已切换到完全权限', async () => {
  const c = fake(() => ({ execution_mode: 'workspace' }))
  await loadExecMode(c)
  applyExecModeEvent(c, { event: 'permissions.execution_mode.updated', payload: { execution_mode: 'full' } } as any)
  assert.equal(await setExecMode(c, 'full'), false)
  assert.deepEqual(c.calls.at(-1), { method: 'permissions.execution_mode.set', params: { execution_mode: 'full' } })
})


test('挂载时尚未握手不发请求，连接完成后立即读取，重连重新同步，卸载后停止', async () => {
  const c = fake(() => ({ execution_mode: 'workspace' }))
  c.info.state = 'connecting'
  const stop = watchExecMode(c)
  assert.equal(c.calls.length, 0)
  c.info.state = 'connected'
  c.emit('_connected')
  assert.equal(c.calls.length, 1)
  await Promise.resolve()
  c.info.state = 'reconnecting'
  c.emit('_disconnected')
  await retryExecMode(c)
  assert.equal(c.calls.length, 1)
  c.info.state = 'local'
  c.emit('_connected')
  assert.equal(c.calls.length, 2)
  await Promise.resolve()
  stop()
  c.emit('_connected')
  assert.deepEqual(c.calls.map((x: any) => x.method), Array(2).fill('permissions.execution_mode.get'))
})

test('重连不等待旧权限请求，迟到的旧回包不能覆盖重连后的只读状态', async () => {
  let finish!: (raw: unknown) => void
  const pending = new Promise(resolve => { finish = resolve })
  let first = true
  const c = fake(() => {
    if (first) { first = false; return pending }
    return { execution_mode: 'read_only' }
  })
  const stop = watchExecMode(c)
  assert.equal(c.calls.length, 1)
  c.emit('_disconnected')
  c.emit('_connected')
  assert.equal(c.calls.length, 2)
  finish({ execution_mode: 'full' })
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(await setExecMode(c, 'read_only'), true)
  assert.equal(c.calls.length, 2)
  stop()
})

function desktop(t: import('node:test').TestContext, postMessage: (m: { type: string; key: string }) => unknown) {
  const g = window as any
  const { webkit, __PAM_NATIVE__ } = g
  g.webkit = { messageHandlers: { pam: { postMessage } } }
  g.__PAM_NATIVE__ = { platform: 'windows', capabilities: ['exec_mode_confirmation'] }
  t.after(() => Object.assign(g, { webkit, __PAM_NATIVE__ }))
}

test('完全权限切换等待原生写入完成，期间拒绝第二次修改，读取只认原生确认记录', async t => {
  const c = fake(() => ({ execution_mode: 'full' }))
  c.session = { host_id: 'host-a', owner_id: 'owner-a' }
  const key = fullModeKey(c)!
  let finish!: () => void
  let saved = false
  const pending = new Promise(resolve => { finish = () => { saved = true; resolve({ ok: true }) } })
  desktop(t, m => {
    assert.equal(m.key, key)
    if (m.type === 'exec_mode.confirmation.get') return { ok: true, confirmed: saved }
    assert.equal(m.type, 'exec_mode.confirmation.save')
    return pending
  })
  localStorage.setItem(key, '1')
  t.after(() => localStorage.removeItem(key))
  assert.equal(await fullModeConfirmed(key), false)
  let done = false
  const result = setExecMode(c, 'full', key).then(ok => { done = true; return ok })
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(done, false)
  assert.equal(await setExecMode(c, 'workspace'), false)
  assert.equal(c.calls.length, 1)
  finish()
  assert.equal(await result, true)
  assert.equal(await fullModeConfirmed(key), true)
})

test('未确认、Core 拒绝或回包时账号已变更，均不保存确认', async t => {
  let writes = 0
  desktop(t, () => { writes++; return { ok: true } })
  for (const scenario of ['unconfirmed', 'forbidden', 'changed', 'wrong-mode']) {
    const c = fake(() => {
      if (scenario === 'changed') c.session.owner_id = 'new'
      if (scenario === 'forbidden') return 'forbidden'
      return { execution_mode: scenario === 'wrong-mode' ? 'workspace' : 'full' }
    })
    c.session = { host_id: 'host-b', owner_id: 'owner-b' }
    assert.equal(await setExecMode(c, 'full', scenario === 'unconfirmed' ? undefined : fullModeKey(c)), scenario === 'unconfirmed')
  }
  assert.equal(writes, 0)
})

test('落盘失败通知用户，保留 Core 已生效档位，不在浏览器假记成功', async t => {
  desktop(t, () => ({ ok: false, confirmed: true }))
  const c = fake(() => ({ execution_mode: 'full' }))
  c.session = { host_id: 'host-c', owner_id: 'owner-c' }
  const key = fullModeKey(c)!
  let warned = false
  assert.equal(await setExecMode(c, 'full', key, () => { warned = true }), true)
  assert.equal(warned, true)
  assert.equal(await setExecMode(c, 'full'), true)
  assert.equal(c.calls.length, 1)
  assert.equal(await fullModeConfirmed(key), false)
  assert.equal(localStorage.getItem(key), null)
})

test('普通浏览器保留按主机和账号确认的行为', async t => {
  const c = fake(() => ({ execution_mode: 'full' }))
  c.session = { host_id: 'host-d', owner_id: 'owner-d' }
  const key = fullModeKey(c)!
  t.after(() => localStorage.removeItem(key))
  assert.equal(await setExecMode(c, 'full', key), true)
  assert.equal(await fullModeConfirmed(key), true)
  c.session.host_id = 'another'
  assert.equal(await fullModeConfirmed(fullModeKey(c)), false)
})
