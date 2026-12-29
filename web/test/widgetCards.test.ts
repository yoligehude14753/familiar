// 干什么：网页卡 / 图片选择卡的纯逻辑：iframe 只给 allow-scripts、量高度脚本的插入与高度夹取、只认自己 iframe 的消息、多选上限与切换、选择失败文案。
// 怎么跑（web/ 下）：npx rolldown test/widgetCards.test.ts --file /tmp/widgetCards.test.mjs --platform node --module-types .css=empty && node --test --test-force-exit /tmp/widgetCards.test.mjs
// 需要：web/node_modules；不连 Core。
import './env-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import vm from 'node:vm'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { AnnualReader } from '../src/components/AnnualReader'
import { HtmlWidgetCard } from '../src/components/WidgetCards'
import { ANNUAL_REPORT_SHARE_TEXT } from '../src/lib/annualReportShare'
import { CoreError } from '../src/lib/client'

test('按需年报保留纸张与章节栏高度，普通卡沿用固定高度，旧内联优先', () => {
  const card = (data: object) => renderToStaticMarkup(createElement(HtmlWidgetCard, { p: {
    kind: 'html_widget', presentation_id: 'wgt_1', data: { widget_html_url: '/v1/presentations/wgt_1/html', ...data },
  } }))
  const annual = card({ annual_report: true, title: '2026' })
  assert.match(annual, /annual-reader.*annual-paper.*aria-busy="true".*annual-strip/)
  assert.doesNotMatch(annual, /iframe|<button|\/v1\/|重试/)
  assert.match(card({ height: 410 }), /pc-widget-frame.*height:410px/)
  const inline = card({ html: '<b>旧版</b>', height: 410 })
  assert.match(inline, /iframe.*sandbox="allow-scripts".*旧版/)
  assert.doesNotMatch(inline, /aria-busy|\/v1\//)
})

test('年报只渲染一张海报、两个翻页按钮和一个页码，分享与全屏入口保留', () => {
  const html = '<head></head><div id="deck">annual-report-screen</div>'
  const card = renderToStaticMarkup(createElement(AnnualReader, { title: '2026', html, share() {} }))
  assert.match(card, /annual-reader-host/)
  assert.match(card, /html, body, #stage \{ overscroll-behavior: auto; \}/)
  assert.doesNotMatch(card, /--s:\s*1;|#deck \.card > \.top/)
  assert.equal(card.match(/<iframe/g)?.length, 1)
  assert.match(card, /sandbox="allow-scripts"/)
  assert.equal(card.match(/class="annual-turn"/g)?.length, 2)
  assert.doesNotMatch(card, /annual-stop|aria-current="page"/)
  assert.equal(card.match(/role="status"/g)?.length, 1)
  assert.match(card, /class="annual-count".*aria-hidden="true"><b>1<\/b><span>\/<\/span>6<\/span>/)
  assert.match(card, /class="annual-live">1\/6 · 年度账单<\/span>/)
  for (const label of ['上一页', '下一页', '分享年报', '全屏查看', '年报章节']) assert.ok(card.includes(label), label)
  assert.doesNotMatch(card + ANNUAL_REPORT_SHARE_TEXT, /书桌|书签|估算|示例|仅供参考|不完整账单|estimated|example|pam\.annualReport\.edition/i)
})

test('v0.6.3 五页年报只接收跳页，仍保留翻页和全屏入口，页码止于五页', () => {
  const slides = [1, 2, 3, 4, 5].map(n => `<section class="slide" id="p${n}" data-screen="${n}"></section>`).join('')
  const html = `<head></head><div id="deck">${slides}</div>
    <script id="pam-wrapped-render">window.addEventListener('message', e => {
      if (e.data.pam === 'annual-report-screen') displayCard(e.data.screen)
    })</script>`
  const card = renderToStaticMarkup(createElement(AnnualReader, { title: '2026', html, share() {} }))
  assert.match(card, /data-turnable="true"/)
  assert.match(card, /class="annual-expand"/)
  assert.equal(card.match(/class="annual-turn"/g)?.length, 2)
  assert.match(card, /class="annual-live">1\/5 · 年度账单<\/span>/)
  assert.doesNotMatch(card, /annual-report-page|visibility:hidden/)
})

test('无翻页协议的旧年报和空报告保留原文档，不添加无效翻页按钮', () => {
  for (const html of ['<p>2025</p>', '<head></head><script id="pam-wrapped-data">{"census":{"empty":true}}</script>annual-report-screen']) {
    const card = renderToStaticMarkup(createElement(AnnualReader, { title: '2025', html, share() {} }))
    assert.match(card, /sandbox="allow-scripts"/)
    assert.match(card, /data-turnable="false"/)
    assert.doesNotMatch(card, /annual-strip|annual-turn/)
  }
})

// ---- 旧版年报第 6 页「读完整封信」：旧模板 #letter-body 只有 <b>FAMILIAR / 日期</b>，没有内层 <time> ----

/** 从真实渲染出来的 iframe srcDoc 里取出注入的 letterBridge 脚本（不解源码，跑的就是产物） */
function letterBridgeScript() {
  const rendered = renderToStaticMarkup(createElement(AnnualReader, {
    title: '2026', html: '<head></head><div id="deck">annual-report-screen</div>', share() {},
  }))
  const attr = rendered.match(/\bsrcdoc="([^"]*)"/i)?.[1]
  assert.ok(attr, 'iframe 有 srcdoc')
  const doc = attr
    .replace(/&quot;/g, '"').replace(/&#x27;|&#39;/g, "'")
    .replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&')
  const script = doc.match(/<script>([\s\S]*?)<\/script>/)?.[1]
  assert.ok(script, '注入了 letterBridge 脚本')
  return script
}

function runLetterClick(version: 'legacy' | 'modern', inline: boolean) {
  const timeEl = version === 'modern' ? { textContent: '2026年12月' } : null
  const headerEl = { textContent: 'FAMILIAR / 2026年12月' }
  const paragraph = {
    childNodes: [
      { nodeName: '#text', textContent: '今年辛苦了' },
      { nodeName: 'BR', textContent: '' },
      { nodeName: '#text', textContent: '明年见' },
    ],
    classList: { contains: (name: string) => name === 'by' },
  }
  const letterBody = {
    querySelector: (selector: string) => {
      if (selector === ':scope > p') return paragraph
      if (selector === ':scope > b > time') return timeEl
      if (selector === ':scope > b') return headerEl
      return null
    },
    querySelectorAll: (selector: string) => selector === ':scope > p' ? [paragraph] : [],
  }
  const opener = { hidden: false, getAttribute: (key: string) => key === 'aria-label' ? '读完整封信' : null,
    getClientRects: () => [{}], focus() {} }
  const elements: Record<string, any> = {
    'letter-open': opener,
    'p6-title': { textContent: '写给你的一封信' },
    'letter-body': letterBody,
  }
  const listeners: Record<string, (event: any) => void> = {}
  let active = false
  const document = {
    getElementById: (id: string) => elements[id] ?? null,
    querySelector: (selector: string) => selector === '#p6.active' && active ? {} : null,
    addEventListener: (type: string, fn: (event: any) => void) => { listeners[type] = fn },
  }
  const parent = {}
  const window = {
    addEventListener: (type: string, fn: (event: any) => void) => { listeners['window:' + type] = fn },
  }
  vm.runInNewContext(letterBridgeScript(), {
    window, document, parent, requestAnimationFrame: (fn: () => void) => fn(),
  })
  const posted: any[] = []
  const port = {
    posted,
    close() {},
    postMessage(message: any) { posted.push(message) },
    onmessage: null as ((event: any) => void) | null,
  }
  listeners['window:message']({
    source: parent, data: { pam: 'annual-report-letter-bind' }, ports: [port],
  })
  assert.equal(posted[0]?.canRead, true)
  assert.equal(posted[0].label, '读完整封信')
  if (inline) {
    const open = () => port.onmessage!({ data: 'read-letter' })
    open()
    assert.equal(posted.length, 1, '不在第六页时不能开信')
    active = true
    opener.hidden = true
    open()
    assert.equal(posted.length, 1, '没有完整来信时不能开信')
    opener.hidden = false
    open()
    return JSON.parse(JSON.stringify(posted[1]))
  }
  let prevented = false
  let stopped = false
  // 旧版没有 <time>：这里曾经直接 .textContent 抛 TypeError，点击事件整个中断、对话框打不开
  listeners.click({
    isTrusted: true,
    target: { closest: (selector: string) => selector === '#p6.active #letter-open' ? opener : null },
    preventDefault() { prevented = true },
    stopPropagation() { stopped = true },
  })
  assert.ok(prevented && stopped)
  return JSON.parse(JSON.stringify(posted[1]))
}

test('旧版与新版年报第 6 页点「读完整封信」都回传 title/date/paragraphs，不抛 TypeError', () => {
  const expected = {
    title: '写给你的一封信',
    date: '2026年12月',
    paragraphs: [{ text: '今年辛苦了\n明年见', by: true }],
  }
  for (const inline of [true, false]) {
    assert.deepEqual(runLetterClick('legacy', inline), expected, '旧版没有 <time>，从 <b> 去掉 FAMILIAR / 前缀')
    assert.deepEqual(runLetterClick('modern', inline), expected, '新版有 <time> 照旧读 <time>')
  }
})
import { WIDGET_AUTO_MAX, WIDGET_SANDBOX, WIDGET_START, pickCap, pickError, pickedOf, readHeightMsg, togglePick, widgetDoc, widgetHeight, letterTable, optionRows } from '../src/lib/widgetCards'
import { annualReportShareVisible, shareLinkState, sharePanelView, shareUrlOf } from '../src/lib/annualReportShare'

test('iframe 沙箱只有 allow-scripts：不给 same-origin、弹窗、顶层导航、表单', () => {
  assert.deepEqual(WIDGET_SANDBOX.split(/\s+/), ['allow-scripts'])
})

test('量高度脚本插在 </body> 前；固定高度时原样不动；只往 parent 发高度', () => {
  const html = '<html><head></head><body><p>hi</p></body></html>'
  const out = widgetDoc(html, false)
  assert.ok(out.indexOf('pamWidgetHeight') < out.indexOf('</body>'))
  assert.ok(out.startsWith('<html><head></head><body><p>hi</p>'))
  assert.equal(widgetDoc(html, true), html)
  assert.ok(widgetDoc('<p>x</p>', false).endsWith('</script>'))
  assert.doesNotMatch(out, /addEventListener\("message"|parent\.document|top\./)
})

test('高度：给了 height 用它（80–1200），否则用卡内报的（80–600），都没有用占位', () => {
  assert.equal(widgetHeight(300, 900), 300)
  assert.equal(widgetHeight(5000), 1200)
  assert.equal(widgetHeight(undefined, 420), 420)
  assert.equal(widgetHeight(undefined, 5000), WIDGET_AUTO_MAX)
  assert.equal(widgetHeight(undefined, 10), 80)
  assert.equal(widgetHeight(undefined, null), WIDGET_START)
})

test('只认自己 iframe 发来的数字高度', () => {
  const win = {}
  assert.equal(readHeightMsg({ source: win, data: { pamWidgetHeight: 240 } }, win), 240)
  assert.equal(readHeightMsg({ source: {}, data: { pamWidgetHeight: 240 } }, win), null)
  assert.equal(readHeightMsg({ source: win, data: { pamWidgetHeight: '240' } }, win), null)
  assert.equal(readHeightMsg({ source: win, data: null }, win), null)
  assert.equal(readHeightMsg({ source: null, data: { pamWidgetHeight: 1 } }, null), null)
})

test('已选编号、上限与多选切换', () => {
  assert.deepEqual(pickedOf({ selectedIndexes: [1, 3] }), [1, 3])
  assert.deepEqual(pickedOf(null), [])
  const imgs = [{}, {}, {}]
  assert.equal(pickCap({ images: imgs }), 1)
  assert.equal(pickCap({ images: imgs, multiple: true, max_select: 2 }), 2)
  assert.equal(pickCap({ images: imgs, multiple: true }), 3)
  assert.equal(pickCap({ images: imgs, multiple: true, max_select: 9 }), 3)
  assert.deepEqual(togglePick([], 3, 2), [3])
  assert.deepEqual(togglePick([3], 1, 2), [1, 3])
  assert.deepEqual(togglePick([1, 3], 2, 2), [1, 3]) // 满了不加
  assert.deepEqual(togglePick([1, 3], 3, 2), [1])
})

test('选择失败文案：already_selected 不提示，断线单独说', () => {
  assert.equal(pickError(new CoreError('already_selected')), null)
  assert.match(pickError(new CoreError('offline'))!, /连上/)
  assert.match(pickError(new CoreError('busy'))!, /说完/)
  assert.match(pickError(new Error('x'))!, /再试/)
})

test('简报卡表格：短行补空格、多出的格子不画、格子按文字；形状不对或没有行就不画', () => {
  assert.deepEqual(letterTable({ columns: ['方案', '显存'], rows: [['单卡'], ['双卡', 160, 'x']] }),
    { columns: ['方案', '显存'], rows: [['单卡', ''], ['双卡', '160']] })
  assert.equal(letterTable(null), null)
  assert.equal(letterTable({ columns: [], rows: [['a']] }), null)
  assert.equal(letterTable({ columns: ['a'], rows: ['不是行'] }), null)
})

test('选项卡：文字非空的才画，序号还是原列表里的；一个都没有就不画（不出空卡 / 占位）', () => {
  assert.deepEqual(optionRows({ options: [{ text: '好，去办', option_id: 'o1' }, '先不用', { text: '  ' }, null] }), [{ i: 0, text: '好，去办', optionId: 'o1' }, { i: 1, text: '先不用' }])
  assert.deepEqual(optionRows({ options: [{ text: '' }, '', null, undefined] }), [])
  assert.deepEqual(optionRows({ options: [] }), [])
  assert.deepEqual(optionRows({}), [])
  assert.deepEqual(optionRows(null), [])
  assert.equal(optionRows({ options: ['发给李雷', { text: '改成周六出发' }] })[1].i, 1) // 点了按原序号回 Core
})

// ---- 年报卡的分享区（T-146 年报分享）：只由 data.annual_report === true 决定，普通网页卡一点不受影响 ----

test('只有带 annual_report 标识的网页卡才画分享区', () => {
  assert.equal(annualReportShareVisible({ annual_report: true, artifact_id: 'a1', html: '<p>x</p>' }), true)
  // Core 给的是布尔 true；字符串、数字、缺字段都不算，免得普通卡被旧字段语义带出分享区
  assert.equal(annualReportShareVisible({ annual_report: 'true', artifact_id: 'a1' }), false)
  assert.equal(annualReportShareVisible({ annual_report: 1, artifact_id: 'a1' }), false)
  assert.equal(annualReportShareVisible({ artifact_id: 'a1', html: '<p>x</p>', network: false }), false)
  assert.equal(annualReportShareVisible(null), false)
  assert.equal(annualReportShareVisible(undefined), false)
})

test('普通 html 卡不受影响：沙箱、量高度脚本、高度夹取都还是同一条路，也不会冒出分享地址', () => {
  const plain = { artifact_id: 'a9', title: '网页卡', html: '<html><body><p>hi</p></body></html>', sandbox: 'allow-scripts', network: false }
  const annual = { ...plain, annual_report: true }
  assert.equal(annualReportShareVisible(plain), false)
  assert.equal(annualReportShareVisible(annual), true)
  assert.equal(widgetDoc(annual.html, false), widgetDoc(plain.html, false))
  assert.equal(widgetHeight(annual.height, 300), widgetHeight(plain.height, 300))
  assert.deepEqual(WIDGET_SANDBOX.split(/\s+/), ['allow-scripts']) // 年报卡也不多给 allow-same-origin
  assert.equal(shareUrlOf(plain), '') // 普通卡没有分享地址，也不会顺手编一个
})

test('年报卡没拿到 share_url：分享区只说没有链接，不出链接按钮、不出复制全文、不假成功', () => {
  const core = shareLinkState({ ok: false, error: 'no_public_base', message: '这台电脑还没有对外地址，先在 设置 › 连接 里打开通道' })
  assert.equal(core.kind, 'no-link')
  const v = sharePanelView(core, true)
  assert.equal(v.kind, 'no-link')
  assert.equal(v.showLink, false)
  assert.equal(v.showFullCopy, false)
  assert.equal(v.showPlatforms, false)
  assert.equal(v.showText, true)
  // 有链接时才有的那三样，在年报卡上有 share_url 之后才出现
  const ready = sharePanelView(shareLinkState({ share_url: 'https://familiar.example/v1/shared/tok', shared: true }), false)
  assert.deepEqual([ready.showLink, ready.showFullCopy, ready.showPlatforms], [true, true, true])
  assert.equal(ready.showSystemShare, false) // navigator.share 不在：只复制 + 手动粘贴
  assert.equal(ready.showManualHint, true)
})
