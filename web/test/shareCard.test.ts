// 干什么：分享卡 / 兑换确认框的对外文案（components/ShareCard.tsx cardLine、giftTitle）：额度写数量，不写「约几次对话」「算力」「随时可能收回」。
// 怎么跑（web/ 下）：npx rolldown test/shareCard.test.ts --file /tmp/shareCard.test.mjs --platform node --module-types .css=empty && node --test --test-force-exit /tmp/shareCard.test.mjs
// 需要：web/node_modules；不依赖 Core。
import './env-stub'
import './dom-stub'
import './purify-stub'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { CoreCtx } from '../src/lib/core'
import { router } from '../src/lib/router'
import { cacheKey, queryCache } from '../src/lib/jobs'
import { setModuleTable } from '../src/lib/modules'
import { ShareCompute } from '../src/pages/ShareCompute'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { cardLine, giftTitle, saveCardImage } from '../src/components/ShareCard'

test('额度行写 token 数', () => {
  assert.equal(cardLine('quota', {}), '额度未提供')
  assert.equal(cardLine(null, {}), '额度未提供')
  assert.equal(cardLine('quota', { until: '12-31' }), '额度未提供 · 到 12-31')
  assert.match(cardLine('quota', { total: 10e9 }), /10B/)
  assert.match(cardLine('quota', { total: 10e6, until: '12-31' }), /10M.*12-31/)
  assert.match(cardLine('quota', { daily: 10e6 }), /每天.*10M/)
  assert.match(cardLine('unlimited', {}), /无限/)
  assert.equal(cardLine('seat', { seats: 2 }), cardLine('unlimited', {}))
  for (const s of [cardLine('quota', { total: 1e8 }), cardLine('unlimited', {})]) assert.ok(!/次对话|算力|收回/.test(s))
})

test('标题：有署名带名字，拿不到额度退回「送了你额度」', () => {
  assert.equal(giftTitle('X', 'quota', { total: 10e9 }), 'Hi，你的朋友X送了你 10B 的额度')
  assert.equal(giftTitle(null, 'quota', { total: 10e9 }), 'Hi，你的朋友送了你 10B 的额度')
  assert.equal(giftTitle('', 'quota', { daily: 10e6 }), 'Hi，你的朋友送了你每天 10M 的额度')
  assert.equal(giftTitle('X', 'unlimited', {}), 'Hi，你的朋友X给你分享了无限额度')
  assert.equal(giftTitle(null, 'seat', {}), 'Hi，你的朋友给你分享了无限额度')
  assert.equal(giftTitle(null, null, {}), 'Hi，你的朋友送了你额度')
})

test('分享卡图片渲染额度与口令，不添加自建服务器页脚', async () => {
  const g = globalThis as any
  const before = { createElement: document.createElement, body: document.body, getComputedStyle: g.getComputedStyle, setTimeout: g.setTimeout }
  const drawn: string[] = []
  const ctx = { measureText: (s: string) => ({ width: s.length * 5 }), fillText: (s: string) => drawn.push(s), scale() {}, beginPath() {}, roundRect() {}, fill() {} }
  const canvas = { getContext: () => ctx, toBlob: (cb: (b: Blob) => void) => cb(new Blob(['png'], { type: 'image/png' })) }
  const links: any[] = []
  g.document.createElement = (tag: string) => {
    if (tag === 'canvas') return canvas
    const a = { click() { links.push(this) }, remove() {} }
    return a
  }
  g.document.body = { appendChild() {} }
  g.getComputedStyle = () => ({ getPropertyValue: () => 'sans-serif' })
  // 图片写完即释放测试 blob；避免真实 10 秒计时器。
  g.setTimeout = (f: () => void) => { f(); return 0 }
  try {
    for (const kind of ['card', 'ok'] as const) {
      drawn.length = 0
      await saveCardImage({ kind, mode: 'quota', who: '测试朋友', total: 10e9, line: cardLine('quota', { total: 10e9 }), code: 'FAMILIAR-TEST-CODE' }, `${kind}.png`)
      const text = drawn.join('')
      assert.ok(text.includes('10B') && text.includes('FAMILIAR-TEST-CODE'), '必须真正画出额度和口令')
      assert.doesNotMatch(text, /住在你自己服务器|your personal AI, on your own server/)
      assert.equal(links.at(-1).download, `${kind}.png`)
    }
  } finally {
    g.document.createElement = before.createElement
    g.document.body = before.body
    g.getComputedStyle = before.getComputedStyle
    g.setTimeout = before.setTimeout
  }
})

test('P0-31：无模式按已有额度推断，缺总量不显示无限，过期链接不显示长期有效', () => {
  const key = cacheKey('share.list', '{}')
  const core = { info: { state: 'connected' } } as never
  setModuleTable({ compute_share: { enabled: true } })
  router.replace('settings', { p: 'share', s: 'a' })
  const render = (row: object) => {
    queryCache.set(key, { shares: [{ share_id: 'a', label: '示例', status: 'active', limits: {}, ...row }] })
    const html = renderToStaticMarkup(h(CoreCtx.Provider, { value: core }, h(ShareCompute)))
    assert.doesNotMatch(html, /—/)
    return html.replace(/<[^>]*>/g, '')
  }
  try {
    const legacy = render({ limits: { total_tokens: 10000000 }, total_tokens: 2000000 })
    assert.match(legacy, /方式按额度/)
    assert.match(legacy, /剩余8M 额度/)
    assert.match(render({ limits: { daily_tokens: 5000 }, today_tokens: 2000 }), /今天剩余3K 额度/)
    const missing = render({ mode: 'quota' })
    assert.match(missing, /剩余额度未提供/)
    assert.doesNotMatch(missing, /无限额度|总量不限/)
    assert.match(render({}), /方式未设置/)
    assert.match(render({ mode: 'unlimited' }), /剩余无限额度/)
    const expired = render({ status: 'expired' })
    assert.match(expired, /已过期/)
    assert.doesNotMatch(expired, /长期有效| 到期/)
  } finally {
    queryCache.delete(key)
    router.replace('chat')
    setModuleTable({})
  }
})
