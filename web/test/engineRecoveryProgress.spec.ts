// @vitest-environment jsdom
// 在 Node 内验证恢复进度、结果提示和未刷新的发现行，不启动浏览器。
// 在 web 下运行 npx -p vitest -p jsdom vitest run test/engineRecoveryProgress.spec.ts
import './env-stub'
import './dom-stub'
import { afterEach, expect, test, vi } from 'vitest'
import { act, createElement as h, type ReactNode } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { CoreCtx } from '../src/lib/core'
import { EngineList, startEngine } from '../src/components/NoModelEntry'
import { AnnualReader } from '../src/components/AnnualReader'
import { ConcRows, type Source } from '../src/pages/Models'
import { RecoveryPanel, SourceRowActions } from '../src/components/ModelRecovery'
import { clearAllToasts, currentToasts, Toasts } from '../src/components/ui'
import type { Engine } from '../src/lib/engineSetup'
import type { ModelRecoveryView } from '../src/lib/modelRecovery'

vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
const local: Engine = {
  engine_id: 'e:llamacpp:127.0.0.1:9931', kind: 'llamacpp', name: 'llama.cpp', where: 'local', host: '127.0.0.1',
  base_url: 'http://127.0.0.1:9931/v1', state: 'running', models: ['Muse'], model: 'Muse', chat_capable: true,
  actions: ['verify_and_use'], registered: false, source_id: null, n_ctx: null, note: '',
}
const idle: ModelRecoveryView = { chat_state: 'blocked', recovery: { version: 2, state: 'idle' }, sources: [] }
const source = { id: 's1', model: local.model!, base_url: local.base_url, availability: 'ready', actions: ['verify_and_use'] }
const running = { version: 2, state: 'running', operation_id: 'op', stage: 'verifying', engine_id: local.engine_id }
const ready = { ...idle, chat_state: 'ready', active_id: source.id, sources: [source],
  recovery: { ...running, state: 'ready', stage: 'done', source_id: source.id } }
let root: Root
const host = document.createElement('div')
function setup(reply: object) {
  root = createRoot(host)
  const request = vi.fn().mockResolvedValue(reply)
  const client = { request, on: () => () => {} }
  const render = (...children: ReactNode[]) => act(async () => {
    root.render(h(CoreCtx.Provider, { value: client as never }, ...children, h(Toasts)))
  })
  const submit = (selector = 'button') => act(async () => { host.querySelector<HTMLButtonElement>(selector)!.click() })
  return { render, submit, request }
}
afterEach(async () => {
  await act(async () => root.unmount())
  clearAllToasts()
  vi.useRealTimers()
})

test.each([
  ['verify_and_use', 'verifying', '正在验证模型'],
  ['start_and_use', 'starting', '正在启动引擎'],
  ['install_and_use', 'installing', '正在安装引擎和模型'],
])('引擎行受理 %s 到服务端推进阶段，只显示一份进度，完成后保留回执', async (action, stage, label) => {
  const row: Engine = { ...local, actions: [action], state: action === 'start_and_use' ? 'stopped' : action === 'install_and_use' ? 'failed' : 'running' }
  const op = { ...running, action, stage }
  const { render, submit, request } = setup(op)
  const show = (view: ModelRecoveryView) => render(h(RecoveryPanel, { view, visibleEngines: [row] }), h(EngineList, { view, engines: [row] }))
  await show({ ...idle, chat_reason: 'no_source' })
  await submit('.dev-row button')
  expect(request.mock.calls[0][1].action).toBe(action)
  expect(host.querySelector('.chip')?.textContent).toBe(label)
  expect(host.querySelector('.toast-pane')?.textContent).toBe('')
  await show({ ...idle, recovery: { ...op, stage: 'saving' } })
  expect(host.textContent?.split('正在保存并接入来源')).toHaveLength(2)
  expect(currentToasts()).toHaveLength(0)
  await show(ready)
  expect(currentToasts().map(t => t.tone)).toEqual(['ok'])
})

test('恢复卡片自己显示受理阶段，失败时仍显示具体原因', async () => {
  const { render, submit } = setup({ ...running, stage: 'inspecting' })
  await render(h(RecoveryPanel, { view: idle }))
  await submit()
  expect(host.textContent?.split('正在检查模型配置')).toHaveLength(2)
  expect(currentToasts()).toHaveLength(0)
  await render(h(RecoveryPanel, { view: { ...idle, recovery: { ...running, state: 'failed', error: '模型连接失败' } } }))
  expect(host.textContent).toContain('模型连接失败')
})

test('单步启动在引擎行展示进度，不另弹一条启动提示', async () => {
  const { render, submit } = setup({ ok: true, starting: true })
  await render(h(EngineList, { view: idle, engines: [{ ...local, state: 'stopped', actions: ['start'] }] }))
  await submit()
  expect(host.querySelector('.chip')?.textContent).toBe('正在启动引擎')
  expect(currentToasts()).toHaveLength(0)
  await render(null)
  await act(async () => { await startEngine({ request: async () => ({ ok: true, starting: true }) } as never, local) })
  expect(currentToasts().map(t => t.text)).toEqual(['正在启动「llama.cpp · 本机」'])
})

test('探测已确认启动失败时，旧的 starting 行不能盖住失败原因或重新轮询', async () => {
  vi.useFakeTimers()
  const row = { ...local, state: 'starting' as const, chat_capable: false, actions: ['wait'] }
  const { render, request } = setup({ engines: [{ ...row, state: 'stopped', start_error: 'Address already in use' }] })
  await render(h(EngineList, { view: idle, engines: [row] }))
  await act(async () => { await vi.advanceTimersByTimeAsync(2500) })
  expect(host.textContent).toContain('这个端口被别的程序占着')
  expect(host.textContent).not.toContain('正在启动')
  await act(async () => { await vi.advanceTimersByTimeAsync(2500) })
  expect(request).toHaveBeenCalledTimes(1)
})

test('独立来源行收到 running 快照后，没有卡片或引擎行时仍保留进度', async () => {
  const op = { ...running, source_id: source.id }
  const { render, submit } = setup(op)
  await render(h(SourceRowActions, { view: ready, source }))
  await submit()
  await render(h(SourceRowActions, { view: { ...ready, recovery: op }, source }))
  expect(host.querySelector('.toast-pane')?.textContent).toBe('正在验证模型')
})

test('来源行没有内联阶段时保留进度，恢复卡片接手同一操作即撤下提示', async () => {
  const op = { ...running, source_id: source.id }
  const { render, submit } = setup(op)
  const show = (view: ModelRecoveryView) => render(h(SourceRowActions, { view, source }), h(RecoveryPanel, { view }))
  await show(ready)
  await submit()
  expect(host.querySelector('.toast-pane')?.textContent).toBe('正在验证模型')
  await show({ ...ready, recovery: op })
  expect(host.querySelector('.model-recovery')?.textContent).toContain('正在验证模型')
  expect(currentToasts()).toHaveLength(0)
})

test('引擎行先收到阶段推送时，晚到的来源受理回复不再补弹进度', async () => {
  const op = { ...running, source_id: source.id }
  const reply = Promise.withResolvers<object>()
  const { render, submit } = setup(reply.promise)
  const show = (view: ModelRecoveryView) => render(h(SourceRowActions, { view, source }), h(EngineList, { view, engines: [local] }))
  await show(ready)
  await submit()
  await show({ ...ready, recovery: op })
  await act(async () => reply.resolve(op))
  expect(host.querySelector('.chip')?.textContent).toBe('正在验证模型')
  expect(currentToasts()).toHaveLength(0)
})

test('LAN 扫描未返回时按已就绪的精确实例或地址更新本机行，重新验证提交正确来源', async () => {
  const { render, submit, request } = setup(running)
  const other = { ...local, where: 'lan' as const, engine_id: 'lan', host: '192.168.199.141', base_url: 'http://192.168.199.141:8000/v1' }
  const show = (view: ModelRecoveryView) => render(h(EngineList, { view, engines: [local, other] }))
  for (const view of [{ ...ready, sources: [{ ...source, base_url: undefined }] }, { ...ready, recovery: idle.recovery },
    { ...ready, recovery: idle.recovery, sources: [{ ...source, base_url: 'http://localhost:9931/' }] }]) {
    await show(view)
    expect(Array.from(host.querySelectorAll('button'), b => b.textContent)).toEqual(['重新验证', '接入并使用'])
  }
  await submit()
  expect(request.mock.calls[0][1]).toMatchObject({ source_id: source.id, engine_id: local.engine_id, model: local.model })
})

test('同址其他模型、未就绪来源或冲突实例不能抢占发现行', async () => {
  const { render } = setup({})
  for (const view of [
    { ...ready, sources: [{ ...source, model: 'other' }] },
    { ...ready, sources: [{ ...source, enabled: false }] },
    { ...ready, sources: [{ ...source, availability: 'offline' }] },
    { ...ready, recovery: idle.recovery, sources: [{ ...source, base_url: 'http://localhost:9931/proxy/v1' }] },
    { ...ready, recovery: { ...ready.recovery, engine_id: 'other' } },
    { ...ready, active_id: null },
  ]) {
    await render(h(EngineList, { view, engines: [local] }))
    expect(host.querySelector('button')?.textContent).toBe('接入并使用')
  }
  await render(h(EngineList, { view: ready, engines: [{ ...local, state: 'stopped', source_id: 's2', actions: ['start'] }] }))
  expect(host.textContent).not.toContain('正在使用')
})

test('旧版仅支持接入时，活动来源不能再显示接入按钮', async () => {
  const { render } = setup({})
  await render(h(EngineList, { view: { ...ready, recovery: null }, engines: [{ ...local, actions: ['adopt'] }] }))
  expect(host.textContent).toContain('已登记')
  expect(host.textContent).not.toContain('接入并使用')
})

test('同一来源的旧就绪回执不能覆盖已停机的发现结果，点击启动提交实际实例', async () => {
  const { render, submit, request } = setup({ ...running, stage: 'starting' })
  const row = { ...local, state: 'stopped' as const, registered: true, source_id: source.id, actions: ['start_and_use'] }
  await render(h(EngineList, { view: ready, engines: [row] }))
  expect(host.textContent).not.toContain('正在使用')
  expect(host.querySelector('.chip.ok')).toBeNull()
  expect(host.querySelector('button')?.textContent).toBe('启动并使用')
  await submit()
  expect(request.mock.calls[0][1]).toMatchObject({ action: 'start_and_use', engine_id: local.engine_id })
})

test('发现仍在启动时保留启动进度，不用同一实例的旧就绪状态报成功', async () => {
  const { render } = setup({})
  await render(h(EngineList, { view: ready, engines: [{ ...local, state: 'starting', actions: ['wait'] }] }))
  expect(host.querySelector('[role="status"]')?.textContent).toBe('正在启动引擎')
  expect(host.textContent).not.toContain('正在使用')
  expect(host.querySelector('.chip.ok')).toBeNull()
})

test('并发数使用数字输入，失焦只提交一次，非法值不提交，清空恢复自动', async () => {
  const { render, request } = setup({})
  const s = { ...source, resource: { resource_id: 'engine', max_inflight: 4, auto: false },
    concurrency: { set: 2, value: null, now: 2, auto: 2, why: null, max: 4096 } } as Source
  await render(h(ConcRows, { s, v: { main: source.id, background: 1, friends: 1, max: 4096, editable: { background: true, friends: true } } }))
  expect(host.querySelectorAll('option')).toHaveLength(0)
  expect(host.querySelectorAll('input[type=number]')).toHaveLength(4)
  expect(host.textContent).not.toMatch(/合计最多|自动调整|一半自动分配|后台和朋友的请求也计入/)
  const input = host.querySelector<HTMLInputElement>('[aria-label="该来源并发上限"]')!
  expect([input.min, input.max, input.value]).toEqual(['1', '4096', '4'])
  const change = (value: string) => act(async () => {
    input.value = value
    input.dispatchEvent(new FocusEvent('focusout', { bubbles: true }))
  })
  for (const bad of ['4097', '0', '1.5']) await change(bad)
  expect(request).not.toHaveBeenCalled()
  await change('4096')
  expect(request).toHaveBeenCalledExactlyOnceWith('models.prefs.set', { id: source.id, max_inflight: 4096 })
  await change('')
  expect(request).toHaveBeenLastCalledWith('models.prefs.set', { id: source.id, max_inflight: null })
  await render(h(ConcRows, { s: { ...s, resource: { ...s.resource!, auto: true } } }))
  expect(host.querySelector<HTMLInputElement>('[aria-label="该来源并发上限"]')?.value).toBe('4')
})

test('年报的分享按钮及其子元素保留空格默认行为，正文空格才翻页', async () => {
  const { render } = setup({})
  const share = vi.fn()
  await render(h(AnnualReader, { title: '年报', html: '<head></head><div>annual-report-screen</div>', share }))
  const paper = host.querySelector<HTMLElement>('.annual-paper')!
  const send = host.querySelector<HTMLButtonElement>('button[aria-label="分享年报"]')!
  const space = async (el: Element) => {
    const key = new KeyboardEvent('keydown', { key: ' ', bubbles: true, cancelable: true })
    await act(async () => { el.dispatchEvent(key) })
    return key.defaultPrevented
  }
  for (const el of [send, send.querySelector('span')!, ...['a', 'input', 'textarea', 'select', 'div', 'p'].map(tag => {
    const control = document.createElement(tag)
    if (tag === 'div') control.setAttribute('role', 'button')
    if (tag === 'p') control.setAttribute('contenteditable', 'true')
    paper.append(control)
    return control
  })]) {
    expect(await space(el)).toBe(false)
    expect(paper.getAttribute('aria-label')).toMatch(/^1\/6/)
  }
  const match = vi.spyOn(window, 'matchMedia').mockReturnValue({ matches: true } as MediaQueryList)
  try {
    expect(await space(paper)).toBe(true)
    expect(paper.getAttribute('aria-label')).toMatch(/^2\/6/)
  } finally { match.mockRestore() }
})
