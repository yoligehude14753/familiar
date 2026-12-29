// @vitest-environment jsdom
// 验证记忆首页两路数据的首次落位和后台刷新。
// 在 web 下用 vitest run test/memoryFirstPaint.spec.ts 运行，需要 jsdom 和 React。
import './env-stub'
import './dom-stub'
import { act, createElement as h } from 'react'
import { createRoot } from 'react-dom/client'
import { afterEach, expect, test, vi } from 'vitest'
import { CoreCtx } from '../src/lib/core'
import { queryCache } from '../src/lib/jobs'
import { flight } from '../src/lib/queryFlight'
import { Memory } from '../src/pages/Memory'

vi.mock('../src/App', () => ({ useChat: () => ({}) }))

afterEach(() => {
  queryCache.clear()
  flight.invalidateAll()
  vi.unstubAllGlobals()
})

test.each(['画像', '关于你'])('%s 晚到时只显示一套骨架，编辑入口随首屏一次出现', async late => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} })
  const list = Promise.withResolvers<unknown>()
  const page = Promise.withResolvers<unknown>()
  const refresh = Promise.withResolvers<unknown>()
  const listeners = new Set<(e: { event: string }) => void>()
  const empty = { rows: [], total: 0 }
  const core = {
    info: { state: 'connected' }, onState: () => () => {},
    on(fn: (e: { event: string }) => void) { listeners.add(fn); return () => listeners.delete(fn) },
    request: async (method: string) => {
      if (method === 'memory.list') return list.promise
      if (method === 'memory.page') return page.promise
      if (method === 'people.page') return { circles: empty, loose: empty }
      return { topics: [] }
    },
  }
  const host = document.createElement('div')
  const root = createRoot(host)
  const edit = () => host.querySelector('.mem-about .mem-card-head button')
  const profile = { profile: { text: '中文', empty: false }, entries: [] }
  const portrait = { portrait: { text: late === '画像' ? '爱读书' : '' }, sections: [], count: 0 }
  try {
    await act(async () => root.render(h(CoreCtx.Provider, { value: core as never }, h(Memory))))
    expect(edit()).toBeNull()
    const skeleton = host.querySelector('section[aria-hidden="true"]')
    expect(skeleton?.querySelector('.mem-sec-head > h2.t-section .skel')).toBeTruthy()
    expect(skeleton?.querySelector('.mem-sec-head > .t-caption .skel')).toBeTruthy()
    const cards = skeleton!.querySelectorAll('.mem-sec-head + .mem-grid > .fcard')
    expect(cards).toHaveLength(4)
    for (const card of cards) {
      expect(card.querySelector('.fcard-title .skel')).toBeTruthy()
      expect(card.querySelectorAll('.fcard-sum .skel')).toHaveLength(3)
      expect(card.querySelector('footer .skel')).toBeTruthy()
    }
    expect(skeleton!.querySelector('button, a')).toBeNull()
    await act(async () => { if (late === '画像') list.resolve(profile); else page.resolve(portrait) })
    expect(host.querySelector('section[aria-hidden="true"]')).toBe(skeleton)
    expect(host.querySelectorAll('.mem-sec-head')).toHaveLength(1)
    expect(host.querySelector('.mem-about, [aria-label="我了解的你"]')).toBeNull()
    await act(async () => { if (late === '画像') page.resolve(portrait); else list.resolve(profile) })
    const button = edit()
    expect(button?.textContent).toBe('编辑')
    expect(host.querySelector('.mem-profile')?.textContent).toContain('中文')
    expect(host.querySelector('[aria-label="我了解的你"] + .mem-about') !== null).toBe(late === '画像')
    expect(host.querySelector('.skel')).toBeNull()
    const request = core.request
    core.request = method => method === 'memory.page' ? refresh.promise : request(method)
    await act(async () => listeners.forEach(fn => fn({ event: 'memory.updated' })))
    expect(edit()).toBe(button)
    await act(async () => refresh.resolve(portrait))
    expect(edit()).toBe(button)
  } finally {
    await act(async () => root.unmount())
  }
})
