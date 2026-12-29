// 干什么：RC6 年报访客链路的跨层契约：链接四参数严格解析、查看器先清 fragment 再联网、
//         Noise 握手只发定向 hello、Core 拒绝（撤销/过期/删除/未知）时保持不可读、重试后只载入获授权的一份报告，
//         以及隔离 iframe / 不合成下载 / 只认自己 iframe 消息的静态回归。
// 怎么跑（仓库根）：web/test/run_all.sh rc6AnnualContract。
// 需要：web/node_modules；不联网（WebSocket 用 rc6AnnualViewerHarness 的真实 Noise 对端桩）。
import {
  ANNUAL_CORE_PUB, ANNUAL_HOST, ANNUAL_PATH, ANNUAL_PUBLIC, ANNUAL_RELAY, ANNUAL_SEARCH, ANNUAL_TOKEN,
  viewerHarness, waitUntil,
} from './rc6AnnualViewerHarness'
// 必须在 harness 安装完 DOM/WebSocket 之后执行；静态 import 顺序即求值顺序。
import '../src/annual-report-viewer'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { existsSync, readFileSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { sha256 } from '@noble/hashes/sha2.js'
import { base32, b64uEncode } from '../src/lib/bytes'
import {
  annualReportNoiseUrl, parseAnnualReportViewerFragment,
} from '../src/lib/annualReportViewerProtocol'

const ROOT = existsSync('web/src/annual-report-viewer.ts') ? process.cwd() : resolve(process.cwd(), '..')
const ZERO_PUB = new Uint8Array(32)
const PUBLIC = b64uEncode(ZERO_PUB) // 32 个零字节的 canonical base64url
const HOST = base32(sha256(ZERO_PUB).subarray(0, 10))
const TOKEN = 'T'.repeat(24)
const params = (over: Record<string, string | null> = {}, extra: Record<string, string> = {}, duplicate: string[] = []) => {
  const base: Record<string, string | null> = {
    relay: 'https://relay.example',
    host_id: HOST,
    core_pub: PUBLIC,
    token: TOKEN,
    ...over,
  }
  const p = new URLSearchParams()
  for (const key of ['relay', 'host_id', 'core_pub', 'token']) {
    const v = base[key]
    if (v != null) p.append(key, v)
    if (duplicate.includes(key) && v != null) p.append(key, v)
  }
  for (const [k, v] of Object.entries(extra)) p.append(k, v)
  return p.toString()
}

test('四参数协议：四个键各恰好一次；空、缺键、重复键、额外键都拒绝', () => {
  assert.equal(parseAnnualReportViewerFragment(''), null)
  assert.equal(parseAnnualReportViewerFragment(params({}, { extra: '1' })), null)
  for (const key of ['relay', 'host_id', 'core_pub', 'token']) {
    assert.equal(parseAnnualReportViewerFragment(params({ [key]: null })), null, `缺 ${key}`)
    assert.equal(parseAnnualReportViewerFragment(params({}, {}, [key])), null, `重复 ${key}`)
    assert.equal(parseAnnualReportViewerFragment(params({ [key]: '' })), null, `空 ${key}`)
  }
  // leading # 可以剥；四个键的 URLSearchParams 编码形式用真实 relay origin 接受。
  const link = parseAnnualReportViewerFragment(`#${new URLSearchParams({
    relay: 'https://relay.example:8443/', host_id: HOST, core_pub: PUBLIC, token: TOKEN,
  }).toString()}`)
  assert.ok(link)
  assert.equal(link.relay, 'https://relay.example:8443')
  assert.equal(link.hostId, HOST)
  assert.equal(link.token, TOKEN)
  assert.equal(link.corePub.length, 32)
  assert.equal(annualReportNoiseUrl(link.relay, link.hostId), `wss://relay.example:8443/h/${HOST}/v1/noise`)
})

test('四参数协议：host_id 必须匹配 32 字节公钥哈希，公钥 base64url 必须 canonical，token 必须 24 字符', () => {
  // 用真实公钥验证“正确三件套”会通过，再逐项改坏。
  const good = new URLSearchParams({ relay: ANNUAL_RELAY, host_id: ANNUAL_HOST, core_pub: ANNUAL_CORE_PUB, token: ANNUAL_TOKEN }).toString()
  assert.ok(parseAnnualReportViewerFragment(good))
  assert.equal(parseAnnualReportViewerFragment(good.replace(ANNUAL_HOST, 'a'.repeat(16))), null)
  assert.equal(parseAnnualReportViewerFragment(good.replace(ANNUAL_HOST, ANNUAL_HOST.toUpperCase())), null)
  assert.equal(parseAnnualReportViewerFragment(good.replace(ANNUAL_CORE_PUB, 'A'.repeat(42) + 'B')), null)
  assert.equal(parseAnnualReportViewerFragment(good.replace(ANNUAL_CORE_PUB, ANNUAL_CORE_PUB.slice(0, 42))), null)
  assert.equal(parseAnnualReportViewerFragment(good.replace(ANNUAL_TOKEN, ANNUAL_TOKEN.slice(0, 23))), null)
  assert.equal(parseAnnualReportViewerFragment(good.replace(ANNUAL_TOKEN, ANNUAL_TOKEN + 'x')), null)
  assert.equal(parseAnnualReportViewerFragment(good.replace(ANNUAL_TOKEN, ANNUAL_TOKEN.slice(0, 23) + '/')), null)
  assert.equal(parseAnnualReportViewerFragment(params({ host_id: 'a'.repeat(16) })), null) // 全零公钥的 host 不是 16 个 a
  assert.equal(parseAnnualReportViewerFragment(params({ host_id: 'A'.repeat(16) })), null)
  assert.equal(parseAnnualReportViewerFragment(params({ host_id: 'a'.repeat(15) })), null)
  assert.equal(parseAnnualReportViewerFragment(params({ core_pub: 'A'.repeat(42) + 'B' })), null)
  assert.equal(parseAnnualReportViewerFragment(params({ token: 'T'.repeat(23) })), null)
  assert.equal(parseAnnualReportViewerFragment(params({ token: 'T'.repeat(25) })), null)
  assert.equal(parseAnnualReportViewerFragment(params({ token: 'T'.repeat(23) + '%' })), null)
})

test('四参数协议：relay 只接受无 userinfo/query/fragment/路径的 HTTPS origin；Noise 路径只由 host_id 拼', () => {
  for (const relay of [
    'http://relay.example', 'wss://relay.example', 'relay.example', 'ftp://relay.example',
    'https://user@relay.example', 'https://user:pass@relay.example',
    'https://relay.example?x=1', 'https://relay.example/#x', 'https://relay.example/other',
    `https://relay.example/h/${HOST}`,
  ]) assert.equal(parseAnnualReportViewerFragment(params({ relay })), null, relay)
  assert.equal(parseAnnualReportViewerFragment(params({ relay: 'https://relay.example:8443/' }))?.relay, 'https://relay.example:8443')
  assert.equal(annualReportNoiseUrl('http://relay.example', HOST), null)
  assert.equal(annualReportNoiseUrl('https://relay.example', 'a'.repeat(15)), null)
  assert.equal(annualReportNoiseUrl('https://relay.example', HOST.toUpperCase()), null)
  const link = parseAnnualReportViewerFragment(params())
  assert.ok(link)
  assert.equal(annualReportNoiseUrl(link.relay, link.hostId)?.includes(TOKEN), false)
})

test('查看器源码：先 replaceState 清 fragment 再校验/建连；iframe 只允许脚本、不合成下载，且只认自己 iframe 的消息', () => {
  const script = readFileSync(join(ROOT, 'web/src/annual-report-viewer.ts'), 'utf8')
  const reader = script.slice(script.indexOf('function readLinkAndClearFragment'), script.indexOf('function showState'))
  assert.ok(reader.length > 0, '找不到 readLinkAndClearFragment')
  const clearAt = reader.indexOf('window.history.replaceState')
  const parseAt = reader.indexOf('parseAnnualReportViewerFragment(fragment)')
  assert.ok(clearAt >= 0 && parseAt > clearAt, '必须先从地址栏移除 bearer fragment，再做解析/联网')
  assert.ok(script.indexOf('let linkData = readLinkAndClearFragment()') < script.indexOf('connect()\n', script.indexOf('let linkData')), '读取/清 fragment 先于首次 connect')
  assert.doesNotMatch(script, /URL\.createObjectURL|\.download\s*=|new Blob\(/) // F 的隔离保存方案：不把 dataUrl 转 Blob 合成下载
  assert.match(script, /event\.source !== reportFrame\.contentWindow/)
  assert.match(script, /reportFrame\.srcdoc = reportDocument\(html\)/)
  assert.match(script, /connect-src \\'none\\'/)
  const html = readFileSync(join(ROOT, 'web/annual-report-viewer.html'), 'utf8')
  assert.match(html, /<iframe[^>]*\bid="report-frame"[^>]*\bsandbox="allow-scripts"/)
  assert.doesNotMatch(html, /allow-same-origin|allow-downloads|\sdownload(?=\s|>|=)/)
  assert.doesNotMatch(html, /id="download-entry"/)
})

test('查看器运行时：先清 fragment 再建 Noise 连接，Core 对撤销/过期/删除/未知一律拒读，获授权后只载入这一份报告', async (t) => {
  const h = viewerHarness
  const statusMark = h.elements['status-mark']
  const statusTitle = h.elements['status-title']
  const statusDetail = h.elements['status-detail']
  const retry = h.elements.retry
  const frame = h.elements['report-frame']
  const downloadApp = h.elements['download-app']

  await t.test('建连前清 fragment；保留 query；URL 只含 host_id，令牌只进 Noise 加密 hello', async () => {
    assert.equal(h.historyCalls.length, 1)
    assert.equal(h.historyCalls[0].url, `${ANNUAL_PATH}${ANNUAL_SEARCH}`)
    assert.equal(h.historyCalls[0].url.includes('#'), false)
    assert.equal(h.historyCalls[0].url.includes(ANNUAL_TOKEN), false)
    assert.equal(h.historyCalls[0].connectionsAtCall, 0, 'replaceState 必须先于 WebSocket 构造')
    assert.equal((globalThis as any).location.hash, '')
    await waitUntil(() => h.connections.length === 1 && h.connections[0].hello)
    const c = h.connections[0]
    assert.equal(c.url, `wss://relay.example:8443/h/${ANNUAL_HOST}/v1/noise`)
    assert.equal(c.url.includes(ANNUAL_TOKEN), false)
    assert.equal(c.url.includes('lang=zh'), false)
    assert.deepEqual(c.hello, { type: 'hello', mode: 'annual_view', token: ANNUAL_TOKEN })
    assert.equal(c.helloText.includes('req'), false)
    assert.equal(statusMark.dataset.state, 'loading')
    assert.equal(frame.hidden, true)
    assert.equal(retry.hidden, true)
    assert.equal(downloadApp.hidden, true)
  })

  for (const reason of ['revoked', 'expired', 'deleted']) {
    await t.test(`Core 拒读（${reason} → not_found）：保持错误、不显示 iframe，重试重新握手`, async () => {
      const index = h.connections.length - 1
      const c = h.connections[index]
      assert.ok(c?.hello, '当前这一轮必须有已完成 Noise 握手的连接')
      c.reply({ type: 'error', error: { code: 'not_found' } })
      await waitUntil(() => statusMark.dataset.state === 'error' && c.closed)
      assert.equal(statusTitle.textContent, '暂时无法读取报告')
      assert.equal(frame.hidden, true)
      assert.equal(frame.srcdoc, '')
      assert.equal(retry.hidden, false)
      assert.equal(downloadApp.hidden, true)
      const before = h.connections.length
      retry.click()
      await waitUntil(() => h.connections.length === before + 1 && h.connections[h.connections.length - 1].hello)
      const next = h.connections[h.connections.length - 1]
      assert.deepEqual(next.hello, { type: 'hello', mode: 'annual_view', token: ANNUAL_TOKEN })
      assert.equal(statusMark.dataset.state, 'loading')
      assert.equal(frame.hidden, true)
      assert.equal(frame.srcdoc, '')
    })
  }

  await t.test('重试后只载入获授权的一份报告：隔离 srcdoc、清空外层下载、继续拒绝其他来源和第二条报告', async () => {
    const c = h.connections[h.connections.length - 1]
    const html = '<!doctype html><html lang="en"><head><title>Annual</title></head><body><p>SECRET-ONE</p></body></html>'
    c.reply({ type: 'annual_view', html })
    await waitUntil(() => statusMark.dataset.state === 'ready')
    const nav = downloadApp.children[0]
    const [prev, count, next] = nav.children
    const messages: unknown[] = []
    frame.contentWindow.postMessage = (m: unknown) => messages.push(m)
    h.dispatchMessage({ pam: 'annual-report-page', screen: 1, total: 6 }, {})
    assert.equal(nav.style.display, 'none')
    h.dispatchMessage({ pam: 'annual-report-page', screen: 1, total: 6 }, frame.contentWindow)
    assert.equal(nav.style.display, 'inline-flex')
    assert.equal(count.textContent, '1 / 6')
    assert.equal(prev.disabled, true)
    assert.equal(next.disabled, false)
    next.click()
    h.dispatchMessage({ pam: 'annual-report-page', screen: 6, total: 6 }, frame.contentWindow)
    assert.equal(next.disabled, true)
    assert.equal(prev.disabled, false)
    prev.click()
    assert.deepEqual(messages, [{ pam: 'annual-report-screen', screen: 2 }, { pam: 'annual-report-screen', screen: 5 }])
    assert.equal(statusTitle.textContent, '报告已安全载入')
    assert.equal(statusDetail.textContent, '报告内容在隔离视图中显示。')
    assert.equal(frame.hidden, false)
    assert.equal(retry.hidden, true)
    assert.ok(frame.srcdoc.includes('<p>SECRET-ONE</p>'))
    assert.match(frame.srcdoc, /Content-Security-Policy/)
    assert.match(frame.srcdoc, /connect-src 'none'/)
    assert.match(frame.srcdoc, /frame-src 'none'/)
    assert.doesNotMatch(frame.srcdoc, /SECRET-TWO/)
    assert.equal(downloadApp.hidden, false)
    assert.equal(downloadApp.href, 'https://site.example/download?lang=en')
    assert.equal(downloadApp.textContent, 'Download Familiar')
    assert.equal(c.closed, true, '读到一份后立即关掉访客连接，不保留通用通道')
    assert.equal(h.connections.length, 4)

    // 已关闭连接上再塞一条 annual_view 不得改写报告。
    c.reply({ type: 'annual_view', html: '<p>SECRET-TWO</p>' })
    assert.equal(frame.srcdoc.includes('SECRET-TWO'), false)

    // 只有当前 iframe 发来的 9:16 PNG 完成通知能更新保存提示；别的来源不生效，也没有任何合成下载动作。
    h.dispatchMessage({ pam: 'annual-report-png', ratio: '9:16' }, {})
    assert.equal(statusDetail.textContent, '报告内容在隔离视图中显示。')
    h.dispatchMessage({ pam: 'annual-report-png', ratio: '1:1' }, frame.contentWindow)
    assert.equal(statusDetail.textContent, '报告内容在隔离视图中显示。')
    h.dispatchMessage({ pam: 'annual-report-png', ratio: '9:16' }, frame.contentWindow)
    assert.equal(statusDetail.textContent, '图片已生成。请在报告中长按或右键图片，保存原图。')
    assert.equal(h.connections.length, 4)
    assert.equal(downloadApp.href, 'https://site.example/download?lang=en')
    assert.equal(downloadApp.textContent, 'Download Familiar')
  })
})
