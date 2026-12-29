// 验证两种传输的回合忙态，以及原生 WebSocket 打开失败后的清理。
// 在 web 下执行 bash test/run_all.sh nativeTransportBusy。
// 只用 node:test、模拟原生桥和 WebSocket，不访问网络。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { CoreClient } from '../src/lib/client'
import { NativeTransport } from '../src/lib/transport/nativeTransport'

const g = globalThis as any
const session = { base: 'https://core.invalid', node_id: 'mac-test', access_token: 'a', saved_at: 1 } as any

for (const [failure, code, raw] of [
  ['denied', 'offline', 'open_failed'],
  ['rejected', 'offline', 'offline'],
  ['error', 'offline', 'handshake_failed'],
  ['close', 'disconnected', 'forbidden'],
] as const) {
  test(`原生 WebSocket 在 open 前收到 ${failure}，连续 20 次失败后不保留连接记录`, async (t) => {
    const transport = new NativeTransport(session)
    t.after(() => { transport.dispose(); delete g.webkit })
    const ids = new Set<string>()
    g.webkit = { messageHandlers: { pam: { postMessage: ({ id }: { id: string }) => {
      ids.add(id)
      if (failure === 'denied') return { ok: false }
      if (failure === 'rejected') return Promise.reject(new Error('bridge rejected'))
      g.pamNative.onTransportWs(failure === 'error'
        ? { type: 'transport.ws.error', id, code: 'handshake_failed' }
        : { type: 'transport.ws.close', id, code: 4403, reason: 'forbidden' })
      return { ok: true }
    } } } }
    for (let i = 0; i < 20; i++) {
      await assert.rejects(transport.openWs('/v1/ws'), { code, raw })
    }
    assert.equal(ids.size, 20)
    assert.equal(transport['ws'].size, 0)
  })
}

for (const mode of ['native', 'web'] as const) {
  test(mode + ' 请求、回合终态、并发、取消和断线共享壳忙态', async (t) => {
    delete g.__pamBusy
    const replies: ((reply: any) => void)[] = []
    let push: (frame: any) => void, drop: () => void
    const rpc = (m: any) => m.method.startsWith('chat.')
      ? new Promise<any>((resolve) => replies.push(resolve))
      : Promise.resolve({ ok: true, result: {} })
    if (mode === 'native') {
      g.__PAM_NATIVE__ = { platform: 'macos', node_id: session.node_id, capabilities: ['native_transport'],
        transport: { protocol: 1, mode: 'native', auth: ['login', 'device', 'refresh', 'join'] } }
      g.webkit = { messageHandlers: { pam: { postMessage: (m: any) => m.type === 'transport.rpc' ? rpc(m) : Promise.resolve({ ok: true }) } } }
      push = (f) => g.pamNative.onTransportEvent(f)
      drop = () => g.pamNative.onTransportState({ state: 'reconnecting', seq: 2 })
    } else {
      g.fetch = async () => new Response('{}')
      g.WebSocket = class {
        readyState = 1
        onopen: any; onmessage: any; onclose: any
        constructor() {
          push = (f) => this.onmessage({ data: JSON.stringify(f) })
          drop = () => { this.readyState = 3; this.onclose({ code: 1006 }) }
          queueMicrotask(() => this.onopen())
        }
        send(data: string) {
          const m = JSON.parse(data)
          if (m.type === 'hello') queueMicrotask(() => push({ type: 'hello_ok', core_id: 'c', seq: 0, role: 'primary' }))
          if (m.type === 'req') void rpc(m).then((r) => push({ type: 'res', id: m.id, ...r }))
        }
        close() { this.readyState = 3 }
      }
    }
    const c = new CoreClient({ ...session }, { mode })
    t.after(() => { c.destroy(); delete g.webkit; delete g.__PAM_NATIVE__ })
    const busy = () => g.__pamBusy()
    assert.equal(typeof g.__pamBusy, 'function')
    assert.equal(busy(), false)
    const connected = new Promise<void>((resolve) => c.onState((s) => { if (s.state === 'connected') resolve() }))
    c.start()
    if (mode === 'native') g.pamNative.onTransportState({ state: 'connected', seq: 1 })
    await connected
    const ack = (id: string | null, extra = {}) => replies.shift()!({ ok: true, result: { session_id: 's', message_id: id, ...extra } })
    const done = (turn_id: string, status: string) => push({ type: 'event', event: 'delta.turn_done', payload: { session_id: 's', turn_id, status }, seq: 0 })
    const send = (method = 'chat.stream') => c.request(method, { session_id: 's' })

    const a = send()
    assert.equal(busy(), true)
    ack('a'); await a
    assert.equal(busy(), true)
    push!({ type: 'event', event: 'delta.turn_done', payload: { session_id: 's', status: 'done', origin: 'schedule' }, seq: 0 })
    assert.equal(busy(), true, '后台轮次不能结束正在回复的聊天')
    const b = send('chat.option.select')
    ack('b'); await b
    done('a', 'done')
    assert.equal(busy(), true, '一轮结束不能打断同会话里另一轮')
    done('b', 'cancelled')
    assert.equal(busy(), false)
    const duplicate = send()
    ack('b', { duplicate: true }); await duplicate
    assert.equal(busy(), false)
    const queued = send()
    ack('q', { queued: true }); await queued
    assert.equal(busy(), false)
    const main = c.request('chat.stream', { session_id: null, client_message_id: 'm' })
    const sibling = c.request('chat.stream', { session_id: null, client_message_id: 'other' })
    push!({ type: 'event', event: 'delta.turn_done', payload: { session_id: 'main', status: 'cancelled' }, seq: 0 })
    ack('m', { session_id: 'main' }); await main
    ack('other', { session_id: 'main' }); await sibling
    assert.equal(busy(), true, '一条提前到达的无轮次号终态只能结束一轮')
    push!({ type: 'event', event: 'delta.turn_done', payload: { session_id: 'main', turn_id: 'other', status: 'done' }, seq: 0 })
    assert.equal(busy(), false, '主聊提前结束时可能还没有会话号和轮次号')
    const error = send()
    ack('e'); await error
    done('e', 'error')
    assert.equal(busy(), false)
    const rejected = send()
    replies.shift()!({ ok: false, error: { code: 'bad_request' } })
    await assert.rejects(rejected, { code: 'bad_request' })
    assert.equal(busy(), false)
    const command = send()
    ack(null); await command
    assert.equal(busy(), false)
    const late = send()
    done('late', 'done')
    ack('late'); await late
    assert.equal(busy(), false, '迟到的回执不能重启已结束的回合')
    const stream = send()
    ack('drop'); await stream
    const pending = send()
    drop!()
    assert.equal(busy(), false)
    if (mode === 'native') {
      ack('stale'); await pending
      assert.equal(busy(), false)
      g.pamNative.onTransportState({ state: 'connected', seq: 3 })
      const next = send()
      ack('next'); await next
      assert.equal(busy(), true)
      c.stop()
      assert.equal(busy(), false)
    } else await assert.rejects(pending, { code: 'disconnected' })
  })
}
