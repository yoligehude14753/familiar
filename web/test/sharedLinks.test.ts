// 验证数据控制页的分享状态、复制和停止分享按钮。
// 在 web 下运行 bash test/run_all.sh sharedLinks。
// 需要 web/node_modules，使用 React 服务端渲染。
import './env-stub'
import './dom-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { SharedLinks } from '../src/components/SharedLinks'
import { CoreCtx } from '../src/lib/core'
import { cacheKey, queryCache } from '../src/lib/jobs'

test('分享列表只显示对应原因，不能复制时仍可停止分享', () => {
  const key = cacheKey('artifacts.shares', '{}')
  const core = { info: { state: 'connected' } } as any
  const row = { artifact_id: 'a1', title: '我的 2026 AI 年报', shared_at: 1798464000000 }
  for (const [status, note, copyable] of [
    [{ unavailable: 'no_public_base' }, '暂时无法复制链接', false],
    [{ unavailable: 'stale' }, '内容已更新，请重新分享', false],
    [{ copyable: false }, '分享链接暂不可用', false],
    [{ unavailable: 'no_public_base', visitor_url: 'http://127.0.0.1:28957/v1/shared/a' }, '有链接即可免登录查看', true],
    [{ unavailable: 'no_public_base', share_url: 'http://192.168.1.20/v1/shared/a' }, '有链接即可免登录查看', true],
    [{ unavailable: 'no_public_base', copyable: false, share_url: 'http://localhost/v1/shared/a' }, '暂时无法复制链接', false],
    [{ visitor_url: 'https://example.invalid/a' }, '有链接即可免登录查看', true],
  ] as const) {
    queryCache.set(key, { shares: [{ ...row, ...status }] })
    try {
      const html = renderToStaticMarkup(h(CoreCtx.Provider, { value: core }, h(SharedLinks)))
      assert.ok(html.includes(note), html)
      assert.equal(html.includes('disabled="" aria-label="复制链接"'), !copyable)
      assert.match(html, /<button class="btn sm">停止分享<\/button>/)
      assert.equal(html.split('停止分享').length - 1, 1)
    } finally {
      queryCache.delete(key)
    }
  }
})
