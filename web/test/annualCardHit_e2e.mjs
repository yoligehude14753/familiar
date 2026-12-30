// 从真实主聊天逐页检查年报、按钮命中、切换全屏和两条阅读路径。
// web 下运行 AR_URL=http://127.0.0.1:5173 AR_ID=msg-msg_... PW=/path/to/playwright-core node test/annualCardHit_e2e.mjs
// 仅用于隔离测试实例。AR_GENERATE=1 冷扫新卡，AR_LEGACY_ID 同测 v0.6.3 五页卡，AR_OUT 保存整窗截图，AR_SHARE=1 测本机分享面板。
import assert from 'node:assert/strict'
import { createRequire } from 'node:module'

const { AR_URL, AR_ID, AR_LEGACY_ID, AR_OUT, CHROME, PW, AR_PREFIX = '', AR_BROWSER = 'chromium' } = process.env
const engine = createRequire(import.meta.url)(PW || 'playwright-core')[AR_BROWSER]
assert.ok(AR_URL, '请指定带有年报卡的测试实例 AR_URL')
const browser = await engine.launch({ headless: process.env.AR_HEADED !== '1', executablePath: CHROME || undefined,
  channel: AR_BROWSER === 'chromium' && !CHROME ? 'chromium' : undefined })
const sizes = [[1440, 900], [1280, 800], [1440, 860], [1920, 1080], [1100, 720], [407, 904], [393, 852], [375, 812], [1024, 700], [393, 851]]
let id = AR_ID

// 整个 44 × 44 区域（包括四角）都应命中同一按钮。
function targets(buttons) {
  return buttons.map(button => {
    const r = button.getBoundingClientRect()
    let misses = 0
    for (let i = .5; i < r.width; i++) for (let j = .5; j < r.height; j++) {
      if (document.elementFromPoint(r.x + i, r.y + j)?.closest('button') !== button) misses++
    }
    const face = button.querySelector('.annual-turn-face')
    const circle = face?.getBoundingClientRect()
    return { x: r.x, y: r.y, width: r.width, height: r.height, misses,
      round: !!face && circle.width === 44 && circle.height === 44 && circle.x === r.x && circle.y === r.y &&
        face.checkVisibility({ opacityProperty: true, visibilityProperty: true }) &&
        getComputedStyle(face).backgroundColor !== 'rgba(0, 0, 0, 0)' && getComputedStyle(face).borderRadius === '50%' }
  })
}

function measure(el) {
  const box = selector => el.querySelector(selector).getBoundingClientRect()
  const thread = el.closest('.thread'), H = thread?.clientHeight
  const rect = el.getBoundingClientRect(), paper = box('.annual-paper'), bar = box('.annual-strip')
  const count = box('.annual-count'), title = el.querySelector('.annual-head strong, .dialog-head h2')
  return { H, x: rect.x, y: rect.y, width: rect.width, height: rect.height,
    top: thread && rect.top - thread.getBoundingClientRect().top, bottom: thread && thread.getBoundingClientRect().bottom - rect.bottom,
    paper: [paper.x, paper.y, paper.width, paper.height], bar: bar.height, head: box('.annual-head, .dialog-head').height,
    offset: Math.abs(count.x + count.width / 2 - paper.x - paper.width / 2),
    row: Math.max(...[...el.querySelectorAll('.annual-turn')].map(b => Math.abs(b.getBoundingClientRect().y + 22 - count.y - count.height / 2))),
    clipped: [el, title, el.querySelector('.annual-strip'), document.documentElement].some(n => n.scrollWidth > n.clientWidth + 1),
    scroll: el.scrollHeight - el.clientHeight }
}

// 子文档可以已经翻到第 2 页，宿主 iframe 却仍然隐藏。两层都要检查。
async function checkPageTwo(inline, full, total, click, capture) {
  const show = async (root, stage) => {
    const iframe = root.locator('iframe')
    const deck = root.frameLocator('iframe').locator('#deck')
    const active = deck.locator('.slide.active')
    await deck.locator('#p2.active[aria-hidden="false"]').waitFor()
    await iframe.waitFor({ state: 'visible' })
    await iframe.evaluate(el => Promise.all(el.getAnimations().map(a => a.finished)))
    const style = await iframe.evaluate(el => [getComputedStyle(el).visibility, getComputedStyle(el).opacity])
    assert.deepEqual(style, ['visible', '1'])
    assert.equal(await deck.locator('.slide').count(), total)
    assert.equal(await active.count(), 1)
    assert.equal(await root.locator('.annual-count > [aria-hidden]').textContent(), '2/' + total)
    const title = active.locator(total === 5 ? '#art2 text' : '#p2-title').first()
    assert.ok(await title.isVisible() && (await title.textContent()).trim())
    await capture(total + 'pages_p2_' + stage)
    console.log(new Date().toISOString(), total, stage, 'p2', ...style)
  }
  await show(inline, 'inline')
  const before = await inline.evaluate(measure)
  assert.equal(await inline.frameLocator('iframe').locator('#pam-wrapped-render')
    .evaluate(el => el.textContent.includes('annual-report-page')), total === 6)
  await click(inline.locator('.annual-expand'))
  await show(full, 'full')
  assert.ok(Math.abs((await inline.boundingBox()).height - before.height) < 1)
  await click(full.locator('.dialog-close'))
  await show(inline, 'back')
  const after = await inline.evaluate(measure)
  assert.ok(Math.abs(after.top - before.top) < 1 && Math.abs(after.bottom - before.bottom) < 1)
}

async function checkPage(root, n, start) {
  const frame = root.frameLocator('iframe')
  const active = frame.locator('#deck .slide.active')
  await frame.locator('#p' + n + '.active').waitFor()
  await root.locator('iframe').evaluate(el => Promise.all(el.getAnimations().map(a => a.finished)))
  await active.evaluate(async el => {
    await document.fonts.ready
    await Promise.all([...el.querySelectorAll('img[src]')].map(img => img.decode()))
  })
  assert.equal(await active.count(), 1)
  assert.equal(await active.getAttribute('data-screen'), String(n))
  assert.equal(await active.locator('.foot > b').isVisible(), false)
  assert.ok(await active.locator('.foot-left').isVisible())
  assert.equal(await root.locator('.annual-count > [aria-hidden]').textContent(), n + '/6')
  assert.equal(await root.locator('.annual-live').textContent(), n + '/6 · ' + await active.locator('.brand .group').textContent())
  assert.equal(await root.locator('nav [role=status]').count(), 1)
  assert.equal(await root.locator('.annual-stop').count(), 0)
  const box = await root.evaluate(measure)
  assert.equal(box.bar, 52)
  assert.equal(box.head, 52)
  assert.ok(box.offset <= 1 && box.row <= 1 && !box.clipped && box.scroll <= 1, JSON.stringify(box))
  assert.ok(Math.abs(box.paper[2] / box.paper[3] - 9 / 16) < .005, JSON.stringify(box))
  if (start) for (const [i, value] of box.paper.entries()) {
    // 滚轮测试会改变纵向位置，翻页本身不改变纸面尺寸。
    if (!box.H || i !== 1) assert.ok(Math.abs(value - start.paper[i]) <= 1, JSON.stringify(box))
  }
  const view = await active.locator('.card').evaluate(el => {
    const r = el.getBoundingClientRect()
    const clipped = [...el.querySelectorAll('.bill, .row span, .sum b, .pname span, .pname small, .facts b, .top, .panel, .explain, .foot-left, .paper p')]
      .filter(n => n.clientWidth && (n.scrollWidth > n.clientWidth + 1 || n.scrollHeight > n.clientHeight + 1))
      .map(n => n.id || n.className || n.tagName)
    const title = el.querySelector('.top').getBoundingClientRect()
    const data = el.querySelector('.bill, .chart, .heat, .explain, .panel, .env').getBoundingClientRect()
    const bottom = el.querySelector('.foot').getBoundingClientRect().top
    const bill = el.querySelector('.bill')
    const scale = new DOMMatrix(getComputedStyle(el).transform)
    return { w: r.width, h: r.height, canvas: [el.offsetWidth, el.offsetHeight], scale: [scale.a, scale.d],
      tilt: bill && new DOMMatrix(getComputedStyle(bill).transform).b,
      overscroll: [...document.querySelectorAll('html,body,#stage')].map(n => getComputedStyle(n).overscrollBehavior),
      overlaps: title.bottom > data.top + 1 || data.bottom > bottom + 1, clipped }
  })
  assert.ok(!view.overlaps && !view.clipped.length, JSON.stringify({ n, view }))
  assert.ok(Math.abs(view.w - box.paper[2]) <= 1 && Math.abs(view.h - box.paper[3]) <= 1, JSON.stringify(view))
  assert.deepEqual(view.canvas, [405, 720])
  assert.deepEqual(view.overscroll, ['auto', 'auto', 'auto'])
  assert.ok(Math.abs(view.w / view.h - 9 / 16) < .002 && view.scale[0] === view.scale[1])
  if (n === 1) assert.ok(Math.abs(view.tilt - Math.sin(-Math.PI / 60)) < .0001)
  assert.equal(await root.locator('iframe').evaluate(el => getComputedStyle(el).pointerEvents), box.H ? 'none' : 'auto')
  if (n === 3) {
    assert.equal(await active.locator('.grid i').count(), 371)
    assert.equal(await active.locator('.months span').count(), 12)
    const quoteNode = active.locator('#p3-quote')
    assert.equal(await quoteNode.count(), 1)
    const quote = await quoteNode.evaluate(q => {
      const cs = getComputedStyle(q)
      const r = q.getBoundingClientRect()
      let expectQuote = false
      try {
        const boot = JSON.parse(document.getElementById('pam-wrapped-data')?.textContent || '{}')
        const raw = boot?.census?.activity?.latest_night || {}
        const clock = String(raw.local_time || boot?.semantics?.latest_night?.local_time || '')
        const h = Number(clock.slice(0, 2))
        expectQuote = /^\d{2}:\d{2}$/.test(clock) && h >= 0 && h < 6 && String(raw.text || '').trim().length > 0
      } catch {}
      return {
        expectQuote,
        text: (q.textContent || '').trim(),
        height: q.clientHeight,
        visible: cs.display !== 'none' && cs.visibility !== 'hidden' && parseFloat(cs.opacity) > 0,
        boxW: r.width,
        boxH: r.height,
      }
    })
    if (quote.expectQuote || quote.text) {
      assert.ok(
        quote.text.length > 0 && quote.text !== '「…」' && quote.text !== '“…”' && quote.visible && quote.height > 0 && quote.boxW > 0 && quote.boxH > 0,
        JSON.stringify(quote),
      )
    }
  }
  return box
}

async function scrollCard(frame, block) {
  await frame.evaluate(async (el, block) => {
    el.scrollIntoView({ block, behavior: 'instant' })
    // 先提交滚动后的布局，再取下一次 wheel 的命中坐标。
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))
  }, block)
}

async function wheel(page, target, n) {
  const at = await target.evaluate(el => {
    const t = el.closest('.thread'), r = el.getBoundingClientRect(), b = t.getBoundingClientRect()
    const x = r.left + r.width / 2, y = (Math.max(b.top, r.top) + Math.min(b.bottom, r.bottom)) / 2
    const hit = document.elementFromPoint(x, y)
    delete t.dataset.wheel
    t.addEventListener('wheel', e => { t.dataset.wheel = e.target.className }, { once: true, passive: true })
    // Chromium 可先滚动再派发被动事件。短按钮上使用小幅手势，始终命中同一按钮。
    const delta = Math.min(120, Math.floor(r.height / 3))
    return { x, y, delta, top: t.scrollTop, hit: hit?.className, type: getComputedStyle(t).containerType }
  })
  assert.equal(at.type, 'normal')
  assert.equal(at.hit, await target.getAttribute('class'))
  await page.mouse.move(at.x, at.y)
  await page.mouse.wheel(0, -at.delta)
  await page.waitForFunction(() => document.querySelector('.thread[data-wheel]'))
  assert.equal(await target.evaluate(el => el.closest('.thread').dataset.wheel), at.hit)
  await page.waitForFunction(top => document.querySelector('.thread[data-wheel]').scrollTop < top - 5, at.top)
  const end = await target.evaluate(el => el.closest('.thread').scrollTop)
  console.log('wheel', n, at.hit, at.top, end)
}

async function controls(root) {
  const buttons = await root.locator('.annual-strip button').evaluateAll(targets)
  assert.equal(buttons.length, 2)
  for (const b of buttons) {
    assert.deepEqual([b.width, b.height, b.misses], [44, 44, 0])
    assert.ok(b.round)
  }
}

async function checkLetter(page, root, click, capture, full) {
  const iframe = root.locator('iframe')
  const handle = await iframe.elementHandle()
  const f = await handle.contentFrame()
  const open = full ? f.locator('#letter-open') : root.locator('.annual-read')
  const dialog = page.locator('.dialog.annual-letter')
  const close = dialog.locator('.dialog-close')
  const width = page.viewportSize().width
  const paragraphs = await f.locator('#letter-body > p').evaluateAll(els => els.map(p => [
    [...p.childNodes].map(n => n.nodeName === 'BR' ? '\n' : n.textContent).join(''), p.classList.contains('by')]))
  assert.equal(await iframe.getAttribute('tabindex'), full ? '0' : '-1')
  if (!full) {
    const native = f.locator('#letter-open')
    const a = await open.boundingBox(), b = await native.boundingBox()
    assert.equal(await open.getAttribute('aria-label'), await native.getAttribute('aria-label'))
    assert.ok(a.height >= 44 && Math.abs(a.x - b.x) < 1 && Math.abs(a.width - b.width) < 1 &&
      Math.abs(a.y + a.height / 2 - b.y - b.height / 2) < 1, JSON.stringify({ a, b }))
  }
  const returned = async () => {
    await dialog.waitFor({ state: 'hidden' })
    await (full ? f.locator('#p6.active #letter-open:focus') : root.locator('.annual-read:focus')).waitFor()
    assert.ok(await handle.evaluate(el => el.isConnected))
    assert.equal(await root.locator('.annual-count > [aria-hidden]').textContent(), '6/6')
  }
  await click(open)
  await dialog.waitFor()
  await dialog.evaluate(() => new Promise(resolve => requestAnimationFrame(() => resolve())))
  assert.equal(await page.getByRole('dialog').count(), 1)
  assert.equal(await page.locator('.dialog-close:visible').count(), 1)
  assert.equal(await dialog.locator('.annual-strip:visible, .annual-send:visible, .annual-paper:visible').count(), 0)
  assert.equal(await f.locator('#letter[open]').count(), 0)
  assert.equal(await dialog.locator('h2').textContent(), await f.locator('#p6-title').textContent())
  // 旧版年报只有 <b>FAMILIAR / 日期</b>，没有内层 <time>；两版都要能打开并回传同一日期
  const timeNode = f.locator('#letter-body > b > time')
  const frameDate = await timeNode.count()
    ? await timeNode.textContent()
    : (await f.locator('#letter-body > b').textContent()).replace(/^FAMILIAR\s*\/\s*/i, '').trim()
  assert.equal(await dialog.locator('time').textContent(), frameDate)
  assert.deepEqual(await dialog.locator('article > p').evaluateAll(els => els.map(p => [p.textContent, p.classList.contains('by')])), paragraphs)
  const metrics = await dialog.evaluate(el => {
    const s = getComputedStyle(el.querySelector('article'))
    return { width: el.clientWidth, body: el.clientWidth - parseFloat(s.paddingLeft) - parseFloat(s.paddingRight),
      size: s.fontSize, overflow: el.scrollHeight - el.clientHeight, atStart: el.scrollTop === 0, focused: el === document.activeElement, active: document.activeElement.tagName,
      paper: getComputedStyle(el).backgroundColor, outline: getComputedStyle(el.querySelector('.dialog-close')).outlineStyle }
  })
  console.log('letter', { full, ...metrics })
  assert.equal(metrics.paper, 'rgb(255, 250, 240)')
  if (width === 375) {
    assert.equal(metrics.width, 351)
    assert.ok(Math.abs(metrics.body - 320.25) < 1 && Math.abs(parseFloat(metrics.size) - 15.375) < .01)
  } else assert.deepEqual([metrics.width, metrics.body, metrics.size], width <= 640 ? [width - 24, width - 56, '16px'] : [600, 552, '16px'])
  assert.ok(metrics.atStart && metrics.focused && metrics.outline === 'none')
  if (!full) await capture('letter')
  if (metrics.overflow > 0) {
    await dialog.evaluate(el => { el.scrollTop = (el.scrollHeight - el.clientHeight) / 2 })
    assert.ok(await dialog.evaluate(el => el.scrollTop > 0 && el.scrollTop + el.clientHeight < el.scrollHeight))
    await dialog.evaluate(el => { el.scrollTop = el.scrollHeight })
  }
  assert.ok(await dialog.evaluate(el => el.getBoundingClientRect().bottom - el.querySelector('article p:last-child').getBoundingClientRect().bottom >= 24))
  if (!full) await capture('letter_end')
  await click(close)
  await returned()
  await root.locator('.annual-paper').focus()
  // macOS WebKit 默认用 Option+Tab 将按钮纳入顺序，普通 Tab 会停在 iframe 文档。
  await page.keyboard.press(AR_BROWSER === 'webkit' ? 'Alt+Tab' : 'Tab')
  await (full ? f.locator('#letter-open:focus') : root.locator('.annual-read:focus')).waitFor()
  await page.keyboard.press('Enter')
  await dialog.waitFor()
  assert.ok(await dialog.evaluate(el => !el.scrollTop && el === document.activeElement))
  await page.keyboard.press('Tab')
  assert.ok(await close.evaluate(el => el.matches(':focus-visible') && getComputedStyle(el).outlineWidth === '2px'))
  if (!full) await capture('letter_tab')
  await page.keyboard.press('Escape')
  await returned()
  assert.ok(await open.evaluate(el => el.matches(':focus-visible')))
  if (!full) {
    await page.keyboard.press('Space')
    await dialog.waitFor()
    await page.mouse.click(4, 4)
    await returned()
    await capture('return')
  }
}

try {
  const contexts = new Map()
  const selected = sizes.filter(([w, h]) => !process.env.AR_SIZE || process.env.AR_SIZE.split(',').includes(w + 'x' + h))
  assert.ok(selected.length, '没有匹配的视口')
  // Playwright 的移动 WebKit 不提供 wheel。相同尺寸另开触屏桌面上下文测滚轮。
  for (const [width, height] of selected) {
    const mobile = width <= 760
    const touchOnly = mobile && AR_BROWSER === 'webkit'
    if (!contexts.has(mobile)) contexts.set(mobile, await browser.newContext({
      hasTouch: mobile, isMobile: mobile, deviceScaleFactor: mobile ? 2 : 1,
    }))
    const page = await contexts.get(mobile).newPage()
    await page.setViewportSize({ width, height })
    if (height === 851) await page.emulateMedia({ reducedMotion: 'reduce' })
    const errors = []
    page.on('pageerror', error => errors.push(error.message))
    const click = button => mobile ? button.tap() : button.click()
    const capture = async name => {
      const file = [AR_PREFIX, name, width + 'x' + height].filter(Boolean).join('_')
      if (AR_OUT) await page.screenshot({ path: AR_OUT + '/' + file + '.png', animations: 'disabled' })
    }
    await page.goto(AR_URL)
    await page.locator('.thread-inner').first().waitFor()
    await page.waitForLoadState('networkidle')
    const cards = page.locator('.card-frame:has(.annual-reader)')
    if (!id && process.env.AR_GENERATE === '1') {
      const prior = await cards.evaluateAll(els => els.map(e => e.closest('.msg').id))
      const msg = page.getByRole('textbox', { name: '消息', exact: true })
      await msg.fill('生成2026AI年报')
      await click(page.getByRole('button', { name: '发送', exact: true }))
      console.log('sent', new Date().toISOString())
      const fresh = await page.waitForFunction(ids => [...document.querySelectorAll('.annual-reader .annual-expand')]
        .map(e => e.closest('.msg').id).find(value => !ids.includes(value)), prior, { timeout: 240000 })
      id = await fresh.jsonValue()
    }
    if (!id) id = await cards.last().evaluate(e => e.closest('.msg').id)
    const frame = page.locator('#' + id + ' .card-frame:has(.annual-reader)')
    const inline = frame.locator('.annual-reader')
    const full = page.locator('.dialog.annual-viewer')
    const expand = inline.locator('.annual-expand')
    const menu = frame.locator('button.card-dots')
    await page.evaluate(() => document.fonts.ready)
    if (AR_LEGACY_ID) {
      const legacy = page.locator('#' + AR_LEGACY_ID + ' .annual-reader')
      await scrollCard(legacy, 'center')
      await legacy.frameLocator('iframe').locator('#p1.active').waitFor()
      await click(legacy.locator('.annual-turn').last())
      await checkPageTwo(legacy, full, 5, click, capture)
    }
    await scrollCard(frame, 'start')
    await expand.waitFor()
    const first = await checkPage(inline, 1)
    console.log(new Date().toISOString(), browser.version(), id, width, height, await inline.locator('strong').textContent(),
      await inline.frameLocator('iframe').locator('#p1 .foot-left').textContent(), first)
    const cap = mobile ? Math.min(367, width - 40) : width >= 1360 ? 367 : 340
    const paperWidth = Math.min(cap - 16, (first.H - 132) * 9 / 16)
    assert.ok(Math.abs(first.paper[2] - paperWidth) < 1 && Math.abs(first.width - Math.max(288, paperWidth + 16)) < 1)
    assert.ok(Math.abs(first.paper[0] + paperWidth / 2 - first.x - first.width / 2) < 1)
    assert.ok(first.top >= 0 && first.bottom >= 0 && first.height <= first.H - 27, JSON.stringify(first))
    if (mobile) assert.equal(first.x, 20)
    const left = await frame.evaluate(el => el.closest('.msg').querySelector('.bubble-row .bubble').getBoundingClientRect().left)
    assert.ok(Math.abs(left - first.x) <= 1)
    await scrollCard(frame, 'start')
    if (!touchOnly) await wheel(page, inline.locator('.annual-paper'), 'header')
    const [fullscreen, more] = await frame.locator('.annual-expand, button.card-dots').evaluateAll(targets)
    assert.ok(more.x - fullscreen.x - fullscreen.width >= 4)
    for (const hit of [fullscreen, more]) assert.deepEqual([hit.width, hit.height, hit.misses], [44, 44, 0])
    await capture('top')
    await click(menu)
    await page.getByRole('menu').waitFor()
    await page.keyboard.press('Escape')
    await page.getByRole('menu').waitFor({ state: 'hidden' })
    if (process.env.AR_SHARE === '1') {
      await click(inline.locator('.annual-send'))
      await page.locator('.annual-share-dialog').waitFor()
      await page.keyboard.press('Escape')
      await page.locator('.annual-share-dialog').waitFor({ state: 'hidden' })
    }
    await scrollCard(frame, 'end')
    await capture('bottom')
    await controls(inline)
    for (const n of [1, 2, 3, 4, 5, 6, 6, 5, 4, 3, 2, 1]) {
      const prev = Number(await inline.locator('.annual-count b').textContent())
      const delta = n === prev ? (n === 1 ? -1 : 1) : n - prev
      const arrow = inline.locator('.annual-turn').nth(delta < 0 ? 0 : 1)
      if (n === prev) {
        assert.equal(await arrow.getAttribute('aria-disabled'), 'true')
        const { x, y } = await arrow.boundingBox()
        if (mobile) await page.touchscreen.tap(x + 22, y + 22)
        else await page.mouse.click(x + 22, y + 22)
      } else await click(arrow)
      await checkPage(inline, n, first)
      if (n > prev || (n === 1 && prev === 1)) {
        const visible = await inline.evaluate(measure)
        assert.ok(visible.top >= 0 && visible.bottom >= 0, JSON.stringify(visible))
        await capture('p' + n)
        if (!touchOnly) await wheel(page, inline.locator('.annual-paper'), n)
        await scrollCard(frame, 'start')
      }
      if (n === prev) {
        const paper = inline.locator('.annual-paper')
        const point = { x: n === 1 ? 12 : first.paper[2] - 12, y: first.paper[3] / 2 }
        if (mobile) await paper.tap({ position: point })
        else await paper.click({ position: point })
        await checkPage(inline, n, first)
      }
      if (n === 2 && prev === 1) await checkPageTwo(inline, full, 6, click, capture)
      if (n === 3 && prev === 2) {
        await click(expand)
        const poster = await checkPage(full, 3)
        console.log('full', poster)
        const fit = Math.min(432, (height - 128) * 9 / 16, width - 16)
        assert.ok(Math.abs(poster.paper[2] - fit) < 1 && Math.abs(poster.paper[3] - fit * 16 / 9) < 1)
        assert.ok(Math.abs(poster.paper[0] * 2 + poster.paper[2] - width) < 1 && Math.abs(poster.paper[1] * 2 + poster.paper[3] - height) < 1)
        await controls(full)
        await capture('fullscreen_p3')
        await click(full.locator('.dialog-close'))
        await checkPage(inline, 3, first)
      }
      if (n === 6 && prev === 5) {
        await scrollCard(frame, 'end')
        await checkLetter(page, inline, click, capture, false)
        if (!touchOnly) {
          await scrollCard(frame, 'end')
          await wheel(page, inline.locator('.annual-read'), n)
        }
        await click(expand)
        const poster = await checkPage(full, 6)
        await click(full.locator('.annual-turn').first())
        await checkPage(full, 5, poster)
        await click(full.locator('.annual-turn').last())
        await checkPage(full, 6, poster)
        await capture('fullscreen_p6')
        await checkLetter(page, full, click, capture, true)
        for (const i of [5, 4, 3, 2, 1]) {
          await click(full.locator('.annual-turn').first())
          await checkPage(full, i, poster)
          await capture('fullscreen_p' + i)
        }
        await full.locator('.annual-paper').press('End')
        await checkPage(full, 6, poster)
        await page.keyboard.press('Escape')
        await checkPage(inline, 6, first)
      }
      await scrollCard(frame, 'end')
      await controls(inline)
    }
    {
      await inline.locator('.annual-turn').last().press('Space')
      await checkPage(inline, 2, first)
      const paper = inline.locator('.annual-paper')
      for (const [key, n] of [['ArrowRight', 3], ['End', 6], ['Home', 1], ['4', 4], ['ArrowLeft', 3]]) {
        await paper.press(key)
        await checkPage(inline, n, first)
      }
      await scrollCard(frame, 'center')
      const { x, y, width: w, height: h } = await paper.boundingBox()
      const cy = y + h / 2
      if (mobile && AR_BROWSER === 'chromium') {
        const session = await page.context().newCDPSession(page)
        const swipe = async (dx, dy) => {
          for (let i = 0; i <= 6; i++)
            await session.send('Input.dispatchTouchEvent', { type: i ? 'touchMove' : 'touchStart',
              touchPoints: [{ x: x + w / 2 + dx * i / 6, y: cy + dy * i / 6 }] })
          await session.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] })
        }
        await swipe(-100, 0)
        await checkPage(inline, 4, first)
        await swipe(100, 0)
        await checkPage(inline, 3, first)
        await swipe(0, 100)
        await page.waitForFunction(y => Math.abs(document.getElementById(y.id).querySelector('.annual-paper').getBoundingClientRect().top - y.top) > 5, { id, top: y })
        assert.equal(await inline.locator('.annual-count b').textContent(), '3')
      } else if (!mobile) {
        await page.mouse.move(x + w * .65, cy)
        await page.mouse.down()
        await page.mouse.move(x + w * .35, cy, { steps: 6 })
        await page.mouse.up()
        await checkPage(inline, 4, first)
      }
    }
    assert.deepEqual(errors, [])
    await page.close()
    if (touchOnly) {
      const desktop = await browser.newPage({ viewport: { width, height }, hasTouch: true, deviceScaleFactor: 2 })
      await desktop.goto(AR_URL)
      const card = desktop.locator('#' + id + ' .annual-reader')
      await scrollCard(card, 'center')
      const paper = card.locator('.annual-paper')
      for (let n = 1; n <= 6; n++) {
        await scrollCard(card, 'end')
        if (n > 1) await card.locator('.annual-turn').last().tap()
        await checkPage(card, n, first)
        await wheel(desktop, paper, n)
      }
      await scrollCard(card, 'end')
      await wheel(desktop, card.locator('.annual-read'), 6)
      await desktop.close()
    }
    console.log(width, height, 'OK')
  }
} finally {
  await browser.close()
}
