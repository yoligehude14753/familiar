// 干什么：RC6 年报访客页在公开站点 Worker 的精确转发与响应头契约：
//         只有精确 /annual-report-viewer.html 回源，query 原样保留，安全头覆盖上游旧头且与页面 meta CSP 完全一致；
//         近似路径/编码变体一律 404，普通 /v1/shared/<token> 不被套上查看器 CSP。
// 怎么跑（仓库根）：node --test site/test/rc6AnnualContract.test.mjs。
// 需要：无外部依赖；不联网、不连 Core。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import worker, { routeOf } from '../worker.js'

const viewerHtml = readFileSync(new URL('../../web/annual-report-viewer.html', import.meta.url), 'utf8')
const metaCsp = /<meta http-equiv="Content-Security-Policy" content="([^"]+)"/.exec(viewerHtml)?.[1]
const EXPECTED_CSP = "default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; connect-src wss:; frame-src 'self'; base-uri 'none'; object-src 'none'; form-action 'none'; frame-ancestors 'none'"
const VIEWER_PATH = '/annual-report-viewer.html'
const env = {
  ASSETS: {
    async fetch(request) {
      if (new URL(request.url).pathname === '/404.html') return new Response('<a href="/download">下载页</a>', { status: 200 })
      return new Response('not found', { status: 404 })
    },
  },
}

test('入口页 meta CSP 与 Worker 固定策略逐字一致，且只允许专用页内联脚本、禁外源脚本和 framing', () => {
  assert.equal(metaCsp, EXPECTED_CSP)
  assert.match(EXPECTED_CSP, /^default-src 'none'; /)
  assert.match(EXPECTED_CSP, /script-src 'self' 'unsafe-inline';/)
  assert.doesNotMatch(EXPECTED_CSP, /unsafe-eval|script-src[^;]*(?:https:|data:|blob:|\*)/)
  assert.match(EXPECTED_CSP, /connect-src wss:;/)
  assert.match(EXPECTED_CSP, /frame-src 'self';/)
  assert.match(EXPECTED_CSP, /base-uri 'none'; object-src 'none'; form-action 'none'; frame-ancestors 'none'/)
})

test('精确路径 + query 回源：保留方法与查询串，安全头覆盖上游旧头且页面正文/状态不变', async () => {
  const seen = []
  const orig = globalThis.fetch
  globalThis.fetch = async (request) => {
    seen.push({ url: request.url, method: request.method, body: request.method === 'POST' ? await request.text() : '' })
    return new Response('<!doctype html><title>Annual</title>', {
      status: 201,
      headers: {
        'Content-Type': 'text/html; charset=utf-8',
        'Content-Security-Policy': "default-src * 'unsafe-inline' 'unsafe-eval'",
        'Referrer-Policy': 'unsafe-url',
        'X-Content-Type-Options': 'sniff',
        'Cache-Control': 'public, max-age=3600',
      },
    })
  }
  try {
    const r = await worker.fetch(new Request('https://site.example/annual-report-viewer.html?lang=en&v=1', {
      method: 'POST', body: 'probe', headers: { 'Content-Type': 'text/plain' },
    }), env)
    assert.deepEqual(seen, [{ url: 'https://site.example/annual-report-viewer.html?lang=en&v=1', method: 'POST', body: 'probe' }])
    assert.equal(r.status, 201)
    assert.equal(await r.text(), '<!doctype html><title>Annual</title>')
    assert.equal(r.headers.get('Content-Type'), 'text/html; charset=utf-8')
    assert.equal(r.headers.get('Content-Security-Policy'), EXPECTED_CSP)
    assert.equal(r.headers.get('Referrer-Policy'), 'no-referrer')
    assert.equal(r.headers.get('X-Content-Type-Options'), 'nosniff')
    assert.equal(r.headers.get('Cache-Control'), 'no-store')
  } finally { globalThis.fetch = orig }
})

test('近似路径和编码变体不命中年报查看器：统一 404，不请求源站也不调用静态资源以外的东西', async () => {
  const variants = [
    '/annual-report-viewer.html/', '/annual-report-viewer.html/x', '/annual-report-viewer',
    '/ANNUAL-REPORT-VIEWER.HTML', '/x/annual-report-viewer.html', '//annual-report-viewer.html',
    '/annual-report-viewer.html%2F', '/annual-report-viewer%2Ehtml', '/annual-report-viewer.html%00',
  ]
  for (const p of variants) assert.equal(routeOf(p), 'none', p)
  assert.equal(routeOf(VIEWER_PATH), 'core')
  const seen = []
  const orig = globalThis.fetch
  globalThis.fetch = async (request) => { seen.push(request.url); return new Response('core') }
  try {
    for (const p of variants) {
      const r = await worker.fetch(new Request(`https://site.example${p}`), env)
      assert.equal(r.status, 404, p)
      assert.match(await r.text(), /href="\/download"/)
    }
    assert.deepEqual(seen, [])
  } finally { globalThis.fetch = orig }
})

test('普通公网只读分享走 /v1/shared/<token>，不误套年报查看器 CSP/缓存头', async () => {
  const upstreamCsp = "default-src 'self'"
  const orig = globalThis.fetch
  const seen = []
  globalThis.fetch = async (request) => {
    seen.push(new URL(request.url).pathname)
    return new Response('shared page', {
      headers: { 'Content-Security-Policy': upstreamCsp, 'Cache-Control': 'private, max-age=10' },
    })
  }
  try {
    const r = await worker.fetch(new Request('https://site.example/v1/shared/AbCdEfGh_123456'), env)
    assert.equal(r.status, 200)
    assert.equal(await r.text(), 'shared page')
    assert.deepEqual(seen, ['/v1/shared/AbCdEfGh_123456'])
    assert.equal(r.headers.get('Content-Security-Policy'), upstreamCsp)
    assert.equal(r.headers.get('Cache-Control'), 'private, max-age=10')
    assert.equal(r.headers.get('X-Content-Type-Options'), null)
  } finally { globalThis.fetch = orig }
})
