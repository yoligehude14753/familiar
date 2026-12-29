// @vitest-environment jsdom
// 验证真实引导组件在页面延迟挂载、顶栏变高和反复翻步时的事件与几何。
// 在 web 下运行 vitest run test/firstRunGuide.spec.ts，依赖 jsdom 和 React。
import './env-stub'
import './dom-stub'
import { afterEach, expect, test, vi } from 'vitest'
import { act, createElement as h, Fragment } from 'react'
import { createPortal } from 'react-dom'
import { createRoot, type Root } from 'react-dom/client'
import { FirstRunGuide } from '../src/components/FirstRunGuide'
import { resetTour, TOUR_SETTLE_MS, TOUR_STEPS, tourState } from '../src/lib/onboarding'
import { CoreCtx, replaceRoute, useRoute } from '../src/lib/core'
import { DataSources } from '../src/pages/DataSources'
import { cacheKey, queryCache } from '../src/lib/jobs'
import { flight } from '../src/lib/queryFlight'
import { LIST_PARAMS, SOURCES_REFRESH_DEBOUNCE_MS, SOURCES_UPDATED } from '../src/lib/sources'
import type { EventFrame } from '../src/lib/types'

const get = (s: string) => document.querySelector<HTMLElement>(s)!
const press = (label: string, detail = 1) => act(async () => {
  const buttons = Array.from(document.querySelectorAll<HTMLButtonElement>('.tour-actions button'))
  buttons.find(button => button.textContent === label)!.dispatchEvent(new MouseEvent('click', { bubbles: true, detail }))
})
let root: Root
let header = 33
const observed = new Set<Element>()
let resize: () => void

async function open(loadSources?: () => Promise<unknown>, previousHost = false) {
  const key = cacheKey('sources.list', JSON.stringify(LIST_PARAMS))
  queryCache.delete(key)
  flight.forget(key)
  vi.useFakeTimers()
  if (previousHost) {
    queryCache.set(key, { sources: [{ source: 'agent.codex', platform: 'core', label: 'A 的会话' }] })
    flight.touch(key)
  }
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  vi.stubGlobal('ResizeObserver', class {
    constructor(measure: () => void) { resize = measure }
    observe(el: Element) { observed.add(el) }
    disconnect() { observed.clear() }
  })
  replaceRoute('chat')
  if (!location.hash) history.replaceState(history.state, '', '#/chat')
  document.body.innerHTML = '<main id="page"></main><div id="layer"></div>'
  root = createRoot(get('#layer'))
  header = 33
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
    if (this.id === 'page') return new DOMRect(0, header, 800, 740 - header)
    if (this.classList.contains('tour-anchor')) return new DOMRect(0, 0, 648, 94)
    return new DOMRect(100, header + 120, 600, Number(this.dataset.height ?? 200))
  })
  const request = vi.fn(async (method: string, _params?: unknown) =>
    method === 'sources.list' ? loadSources ? loadSources() : { sources: [] } : { version: 2, completed: false })
  const listeners = new Set<(frame: EventFrame) => void>()
  const on = (fn: (frame: EventFrame) => void) => {
    listeners.add(fn)
    return () => listeners.delete(fn)
  }
  const emitUpdates = () => act(async () => {
    for (const event of SOURCES_UPDATED) {
      for (const fn of listeners) fn({ type: 'event', event, payload: {}, seq: 1, ts_ms: Date.now() })
    }
    await vi.advanceTimersByTimeAsync(SOURCES_REFRESH_DEBOUNCE_MS + 1)
  })
  const client = { session: { host_id: 'host-b' }, info: { state: 'connected' }, on, onState: () => () => {}, request }
  function SourcesRoute() {
    const route = useRoute()
    return route.page === 'settings' && route.q.get('p') === 'data-sources'
      ? createPortal(h(CoreCtx.Provider, { value: client as never }, h(DataSources)), get('#page')) : null
  }
  await act(async () => { root.render(h(Fragment, null, h(FirstRunGuide, { client: client as never }), loadSources && h(SourcesRoute))) })
  await act(async () => { await vi.advanceTimersByTimeAsync(TOUR_SETTLE_MS) })
  return { request, emitUpdates }
}

afterEach(async () => {
  await act(async () => root.unmount())
  resetTour()
  document.body.replaceChildren()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

async function mountTarget(i: number, height = 200) {
  const step = TOUR_STEPS[i]
  expect(location.hash).toBe(step.route)
  expect(get('.tour-progress').textContent).toBe(step.progress)
  expect(get('.tour-card-note').textContent).toBe(step.body)
  expect(get('.tour-card-points')).toBeNull()
  expect(get('.tour-card').textContent).not.toMatch(/示例|演示|Sample|preview/i)
  const target = document.createElement('section')
  target.dataset.tour = step.anchor
  target.dataset.height = String(height)
  await act(async () => { get('#page').replaceChildren(target) })
  expect(observed.has(target)).toBe(true)
  expect(observed.has(get('#page'))).toBe(true)
  expect(get('.tour-root').classList.contains('has-hole')).toBe(true)
  expect(get('.tour-hole').style.top).toBe(header + 100 + 'px')
  expect(get('.tour-hole').style.left).toBe('76px')
  expect(get('.tour-anchor').style.left).toBe(get('.tour-hole').style.left)
  expect(get('.tour-anchor').style.width).toBe('648px')
  expect(document.activeElement).toBe(get('.tour-actions .primary'))
  return target
}

const sources = ['claude_code', 'codex', 'cursor', 'gemini_cli', 'workbuddy', 'openclaw'].map(name => ({
  source: 'agent.' + name, platform: 'core', label: '本机 ' + name, observations: 12, read_enabled: true,
  state: 'idle', permission: 'not_required', last_synced_at: null,
}))

function expectPreview() {
  expect(location.hash).toBe(TOUR_STEPS[0].route)
  expect(get('.tour-progress').textContent).toBe('1/3')
  expect(get('.tour-root').classList.contains('has-hole')).toBe(true)
  expect(get('.frg-retry')).toBeNull()
  const target = get('[data-tour="ds-agents"]')
  expect(target.querySelector('h2')?.textContent).toBe('这台电脑上的 Familiar')
  expect(Array.from(target.querySelectorAll('.ds-name'), el => el.firstChild?.textContent))
    .toEqual(['Claude Code 会话', 'DSH 会话', 'Antigravity 会话', 'Codex 会话'])
  expect(document.querySelectorAll('.ds-row')).toHaveLength(4)
  expect(document.querySelectorAll('.ds [role="switch"]')).toHaveLength(4)
  expect(target.querySelectorAll('[role="switch"]:disabled')).toHaveLength(4)
  expect(get('.ds-danger')).toBeNull()
  expect(get('.ds').textContent).not.toMatch(/删除读到的内容|A 的会话|本机 /)
}

test.each([0, 1, 6])('有 %i 条真实来源时，第一步始终只读四行，退出再取真实列表', async count => {
  const live = sources.slice(0, count)
  const load = vi.fn(async () => ({ sources: live, agent_ingest: { agents: [] } }))
  const { request, emitUpdates } = await open(load, true)
  expectPreview()
  await emitUpdates()
  expectPreview()
  expect(load).not.toHaveBeenCalled()
  expect(request.mock.calls.map(([method]) => method)).not.toContain('agents.ingest.status')
  await press('跳过')
  expect(location.hash).toBe('#/chat')
  expect(get('.tour-root')).toBeNull()
  expect(load).not.toHaveBeenCalled()
  await act(async () => replaceRoute('settings', { p: 'data-sources' }))
  expect(load).toHaveBeenCalledTimes(1)
  expect(request).toHaveBeenCalledWith('sources.list', LIST_PARAMS)
  expect(get('[data-tour="ds-agents"]')).toBeNull()
  expect(Array.from(document.querySelectorAll('.ds section .ds-name'), el => el.textContent)).toEqual(live.map(s => s.label))
  expect(document.querySelectorAll('.ds section [role="switch"]:enabled')).toHaveLength(count)
  expect(document.querySelectorAll('.ds-danger:enabled')).toHaveLength(count)
  if (!count) expect(get('.ds').textContent).toContain('还没有数据源')
  await emitUpdates()
  expect(load).toHaveBeenCalledTimes(2)
})

test('来源列表一直不返回也能前进和返回第一步，全程不取来源', async () => {
  const load = vi.fn(() => new Promise<never>(() => {}))
  await open(load)
  expectPreview()
  expect(load).not.toHaveBeenCalled()
  await press('下一步')
  expect(location.hash).toBe(TOUR_STEPS[1].route)
  expect(load).not.toHaveBeenCalled()
  await press('上一步')
  expectPreview()
  expect(load).not.toHaveBeenCalled()
})

test('来源故障不阻塞导览，退出后真实页面保留手动重试', async () => {
  const load = vi.fn().mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce({ sources, agent_ingest: null })
  await open(load, true)
  await act(async () => { await vi.advanceTimersByTimeAsync(5000) })
  expectPreview()
  expect(load).not.toHaveBeenCalled()
  await press('跳过')
  await act(async () => replaceRoute('settings', { p: 'data-sources' }))
  expect(get('.ds [role="alert"]').textContent).toContain('没能读到数据源')
  expect(get('.frg-retry')).toBeNull()
  expect(document.body.textContent).not.toContain('A 的会话')
  await act(async () => { await vi.advanceTimersByTimeAsync(5000) })
  expect(load).toHaveBeenCalledTimes(1)
  await act(async () => get('.ds [role="alert"] button').click())
  expect(get('.ds [role="alert"]')).toBeNull()
  expect(document.querySelectorAll('.ds section .ds-row')).toHaveLength(6)
  expect(load).toHaveBeenCalledTimes(2)
})

test('末组限高不缩短页面滚程，孔内滚动不触发外层定位', async () => {
  await open(async () => ({ sources }))
  expectPreview()
  const page = get('#page'), target = get('[data-tour="ds-agents"]'), hole = get('.tour-hole')
  expect(target.querySelector('.ds-danger')).toBeNull()

  // 模拟浏览器在末组缩短时把 scrollTop 夹到新的最大值。顶部已有 300px 内容，页尾留白 80px。
  const px = (key: string) => parseFloat(target.style.getPropertyValue(key)) || 0
  let offset = 0
  const move = vi.fn((value: number) => { offset = value })
  Object.defineProperties(target, {
    scrollHeight: { value: 900 },
    clientHeight: { get: () => px('--tour-available') || 900 },
  })
  Object.defineProperties(page, {
    clientHeight: { value: 740 - header },
    scrollHeight: { get: () => 300 + target.clientHeight + px('--tour-overflow') + 80 },
    scrollTop: { get: () => Math.min(offset, page.scrollHeight - page.clientHeight), set: move },
  })
  const bounds = vi.fn(() => new DOMRect(100, header + 300 - page.scrollTop, 600, target.clientHeight))
  target.getBoundingClientRect = bounds
  resize()
  page.dispatchEvent(new Event('scroll'))
  resize()
  expect([page.scrollHeight, page.scrollTop, hole.style.top, get('.tour-anchor').style.top]).toEqual([1280, 272, '41px', '638px'])
  expect([px('--tour-available'), px('--tour-overflow')]).toEqual([541, 359])
  expect(move).toHaveBeenCalledTimes(1)
  bounds.mockClear()
  hole.scrollTop = 120
  hole.dispatchEvent(new Event('scroll'))
  target.dispatchEvent(new Event('scroll'))
  expect(target.scrollTop).toBe(120)
  expect(bounds).not.toHaveBeenCalled()
})

test('延迟挂载期间不展示错误落点，快速往返不退出、不压历史、不复用旧节点或高度', async () => {
  const { request } = await open()
  const pop = vi.fn()
  window.addEventListener('popstate', pop)
  const depth = history.length
  try {
    let prev = await mountTarget(0, 1100)
    expect(prev.style.getPropertyValue('--tour-available')).toBe('449px')
    for (const i of [1, 2, 1, 0, 1, 2, 1, 2]) {
      const oldLayer = get('.tour-root')
      await press(i > tourState().at ? '下一步' : '上一步')
      expect(get('.tour-root')).not.toBe(oldLayer)
      expect(get('.tour-root').classList.contains('is-measuring')).toBe(true)
      expect(get('.tour-hole').style.top).toBe('')
      expect(prev.style.cssText).toBe('')
      expect(observed.has(prev)).toBe(false)
      prev = await mountTarget(i, 210 + i)
      expect(get('.tour-anchor').style.top).toBe(header + 120 + 210 + i + 36 + 'px')
      expect(get('.tour-root').classList.contains('auto-focus')).toBe(true)
      expect(history.length).toBe(depth)
    }
    expect(pop).not.toHaveBeenCalled()
    const answers = request.mock.calls.filter(([method, params]: any[]) => method === 'onboarding.state' && params.answer)
    expect(answers.map(([, params]: any[]) => params.answer)).toEqual(['data_sources', 'goals'])
    await press('开始使用')
    expect(tourState().outcome).toBe('used')
    expect(get('.tour-root')).toBeNull()
    expect(observed.size).toBe(0)
    expect(request.mock.calls.filter(([method]: any[]) => method === 'onboarding.complete')).toHaveLength(1)
  } finally { window.removeEventListener('popstate', pop) }
})

test('仅页面改变高度也更新位置，替换真实数据后不保留旧限高，Tab 与 Esc 正常', async () => {
  await open()
  const old = await mountTarget(0, 900)
  header = 0
  resize()
  expect(get('.tour-hole').style.top).toBe('100px')
  expect(old.style.getPropertyValue('--tour-available')).toBe('482px')
  await mountTarget(0)
  expect(old.style.cssText).toBe('')
  expect(observed.has(old)).toBe(false)
  expect(get('.tour-root').classList.contains('auto-focus')).toBe(true)
  await act(async () => { window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', cancelable: true })) })
  expect(document.activeElement?.textContent).toBe('跳过')
  expect(get('.tour-root').classList.contains('auto-focus')).toBe(false)
  await act(async () => { window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', shiftKey: true, cancelable: true })) })
  expect(document.activeElement?.textContent).toBe('下一步')
  await press('下一步', 0)
  await mountTarget(1)
  expect(get('.tour-root').classList.contains('auto-focus')).toBe(false)
  await act(async () => { window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', cancelable: true })) })
  expect(tourState().outcome).toBe('skipped')
  expect(location.hash).toBe('#/chat')
  expect(get('.tour-root')).toBeNull()
})
