// @ts-nocheck
// @vitest-environment jsdom
// Regression coverage for Android native transport reconnect UX.
import React, { act } from 'react'
import { createRoot } from 'react-dom/client'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { CoreClient } from '../client'
import { CoreCtx } from '../core'
import { ChatStore } from '../chat'
import { ExecModeSwitch } from '../../components/ExecModeSwitch'

const g = globalThis as any
const session = () => ({
  transport_protocol: 1,
  base: 'https://core.example',
  node_id: 'node-1',
  access_token: 'tok-1',
  owner_id: 'owner-1',
  host_id: 'host-1',
  roster: [{ core_id: 'core-1', url: 'https://core.example', priority: 0 }],
  saved_at: 1,
})

function defaultRpc(method, params) {
  if (method === 'permissions.execution_mode.get') return { execution_mode: 'workspace', read_only_message: '' }
  if (method === 'core.status') return { role: 'primary' }
  if (method === 'sessions.list') return { sessions: [] }
  if (method === 'approvals.list') return { approvals: [] }
  if (method === 'chat.history') return { messages: [], has_more: false }
  if (method === 'client.register_capabilities') return {}
  return {}
}

function installNative() {
  const posted = []
  const handler = (m) => {
    if (m.type === 'transport.rpc') return { ok: true, result: defaultRpc(m.method, m.params) }
    return { ok: true }
  }
  g.webkit = {
    messageHandlers: {
      pam: {
        postMessage: (m) => {
          posted.push(m)
          return Promise.resolve(handler(m))
        },
      },
    },
  }
  g.__PAM_NATIVE__ = {
    platform: 'android',
    node_id: 'node-1',
    session: session(),
    capabilities: ['native_transport'],
    transport: { protocol: 1, mode: 'native', auth: ['login', 'device', 'refresh', 'join'], relay_tunnel: true, ws_tunnel: true },
  }
  return posted
}

async function mountSwitch(c) {
  const container = document.createElement('div')
  document.body.appendChild(container)
  let root
  await act(async () => {
    root = createRoot(container)
    root.render(React.createElement(CoreCtx.Provider, { value: c }, React.createElement(ExecModeSwitch)))
  })
  return {
    container,
    trigger: () => container.querySelector('.exec-mode-trigger'),
    wrap: () => container.querySelector('.exec-mode-wrap'),
    unmount: async () => {
      await act(async () => root.unmount())
      container.remove()
    },
  }
}

async function waitFor(condition, timeout = 2000) {
  const start = Date.now()
  while (!condition()) {
    if (Date.now() - start > timeout) throw new Error('timed out waiting for condition')
    await act(async () => new Promise((resolve) => setTimeout(resolve, 10)))
  }
}

let cleanup

beforeEach(() => {
  g.IS_REACT_ACT_ENVIRONMENT = true
  if (typeof g.matchMedia !== 'function') {
    g.matchMedia = () => ({ matches: false, addEventListener: () => {}, removeEventListener: () => {} })
  }
  cleanup = null
})

afterEach(async () => {
  if (cleanup) await cleanup()
  delete g.webkit
  delete g.__PAM_NATIVE__
})

test('ExecModeSwitch mounts while disconnected and resolves mode when onState reports connected without _connected', async () => {
  const posted = installNative()
  const c = new CoreClient(session())
  c.start()
  const ui = await mountSwitch(c)
  cleanup = async () => {
    await ui.unmount()
    c.stop()
  }
  expect(ui.wrap().getAttribute('data-state')).toBe('loading')
  expect(ui.trigger().disabled).toBe(false)
  expect(ui.trigger().textContent).toBe('正在读取执行模式…')
  expect(posted.some((m) => m.type === 'transport.rpc' && m.method === 'permissions.execution_mode.get')).toBe(false)

  await act(async () => {
    g.pamNative.onTransportState({
      state: 'connected', coreId: 'core-1', via: 'https://core.example',
      via_relay: false, uses_relay_http: false, http_base: 'https://core.example', seq: 1,
    })
  })
  await waitFor(() => ui.wrap()?.getAttribute('data-state') === 'ready')
  expect(ui.trigger().textContent).toBe('工作区修改')
  expect(posted.filter((m) => m.type === 'transport.rpc' && m.method === 'permissions.execution_mode.get')).toHaveLength(1)
})

test('A throwing _connected listener and a hello without active_streams still let ExecModeSwitch resolve', async () => {
  const posted = installNative()
  const c = new CoreClient(session())
  c.start()
  const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
  let badCalls = 0
  const offBad = c.on((e) => {
    if (e.event === '_connected') {
      badCalls++
      throw new Error('listener boom')
    }
  })
  const store = new ChatStore(c)
  const seen = []
  const offSpy = c.on((e) => { if (e.event === '_connected') seen.push(e.event) })
  const ui = await mountSwitch(c)
  cleanup = async () => {
    offSpy()
    offBad()
    store.stop()
    warn.mockRestore()
    await ui.unmount()
    c.stop()
  }

  await act(async () => {
    g.pamNative.onTransportHello({ coreId: 'core-1', seq: 1, last_seq: 0, role: 'primary' })
  })
  await waitFor(() => ui.wrap()?.getAttribute('data-state') === 'ready')
  await waitFor(() => posted.some((m) => m.type === 'transport.rpc' && m.method === 'client.register_capabilities'))
  expect(badCalls).toBe(1)
  expect(seen).toEqual(['_connected'])
  expect(ui.trigger().textContent).toBe('工作区修改')
  expect(posted.some((m) => m.type === 'transport.rpc' && m.method === 'sessions.list')).toBe(true)
})

test('bridge module initialization flushes pushes queued before JS boot', async () => {
  vi.resetModules()
  const prevFlush = g.__pamFlushPushes
  const prevWebkit = g.webkit
  const prevNative = g.__PAM_NATIVE__
  const prevPamNative = g.pamNative
  let flushed = 0
  g.__pamFlushPushes = () => { flushed++ }
  delete g.webkit
  g.__PAM_NATIVE__ = {
    platform: 'android', node_id: 'node-1', session: null, capabilities: ['native_transport'],
    transport: { protocol: 1, mode: 'native', auth: ['login', 'device', 'refresh', 'join'], relay_tunnel: true, ws_tunnel: true },
  }
  try {
    await import('../bridge')
    expect(flushed).toBe(1)
    expect(typeof g.pamNative?.onTransportHello).toBe('function')
  } finally {
    g.pamNative = prevPamNative
    if (prevFlush === undefined) delete g.__pamFlushPushes
    else g.__pamFlushPushes = prevFlush
    if (prevWebkit === undefined) delete g.webkit
    else g.webkit = prevWebkit
    if (prevNative === undefined) delete g.__PAM_NATIVE__
    else g.__PAM_NATIVE__ = prevNative
  }
})
