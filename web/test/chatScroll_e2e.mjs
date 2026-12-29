// 测短聊天长出首屏时的跟随和已读，再测历史分页、30 Hz 状态更新与流式回复中的上滚和回底。
// 运行：MOCK_DIST=/path/to/dist PW=/path/to/playwright-core node web/test/chatScroll_e2e.mjs chromium
// 需要已构建的 Web 和 Playwright。只启动本机临时端口的 web/mock/server.mjs，WebKit 可用 WEBKIT 指定。
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'
import { setTimeout as delay } from 'node:timers/promises'

const engine = process.argv[2] || 'chromium'
const pw = createRequire(import.meta.url)(process.env.PW || 'playwright-core')
const server = spawn(process.execPath, [fileURLToPath(new URL('../mock/server.mjs', import.meta.url))], {
  env: { ...process.env, PORT: '0', MOCK_PASS: '', MOCK_THINK_MS: '100' }, stdio: ['ignore', 'pipe', 'inherit'],
})
let browser, tick
try {
  const [line] = await once(server.stdout, 'data')
  const base = String(line).match(/http:\/\/127\.0\.0\.1:\d+/)[0]
  const executablePath = engine === 'webkit' ? process.env.WEBKIT : process.env.CHROME
  browser = await pw[engine].launch({ executablePath, headless: !(engine === 'webkit' && executablePath) })
  console.log(new Date().toISOString(), engine, browser.version(), base)
  const context = await browser.newContext({ viewport: { width: 1280, height: 760 }, locale: 'zh-CN', serviceWorkers: 'block' })
  const errors = []
  context.on('page', p => p.on('pageerror', e => { console.error(e.message); errors.push(e.message) }))
  await context.route(/\/v1\/auth\/login/, async route => {
    const response = await route.fetch({ postData: { ...route.request().postDataJSON(), passphrase: '' } })
    const login = await response.json()
    login.roster[0].url = base
    await route.fulfill({ response, json: login })
  })
  // 从另一窗口的输入框发送同一条回复。两个阅读窗口都没有本地发送触发的强制贴底。
  const shortUrl = base + '/#/chat?s=ses_side1'
  const sender = await context.newPage()
  await sender.goto(shortUrl)
  await sender.locator('#msg-s2').waitFor()
  const openReader = async (anchor = '') => {
    const p = await context.newPage()
    let seen = 0
    p.on('websocket', ws => ws.on('framesent', ({ payload }) => {
      const req = JSON.parse(payload)
      if (req.method === 'chat.mark_seen' && req.params.session_id === 'ses_side1') seen++
    }))
    await p.goto(shortUrl + anchor)
    await p.locator(anchor ? '.reply-hl' : '#msg-s2').waitFor()
    const thread = p.locator('.thread')
    const snap = () => thread.evaluate(el => ({
      top: el.scrollTop, max: el.scrollHeight - el.clientHeight, gap: el.scrollHeight - el.clientHeight - el.scrollTop,
      jump: !!document.querySelector('.jump-btn'), foreground: document.visibilityState === 'visible' && document.hasFocus(),
    }))
    assert.equal((await snap()).max, 0)
    assert.equal(seen, 1, '短会话首次加载应已读')
    return { p, thread, snap, seen: () => seen }
  }
  const history = await openReader('&m=s2')
  const short = await openReader()
  const prompt = sender.locator('.composer textarea')
  await prompt.fill('请比较这几项\n降噪\n音质\n舒适度\n价格')
  await prompt.press('Enter')
  await short.p.bringToFront()
  await short.p.locator('.thread-inner[aria-busy="true"]').waitFor()
  await short.thread.hover()
  await short.thread.evaluate(el => {
    el.addEventListener('wheel', e => { el.dataset.up = String(e.deltaY < 0 && el.scrollTop === 0 && el.scrollHeight === el.clientHeight) }, { once: true })
  })
  await short.p.mouse.wheel(0, -20)
  await short.p.locator('.thread[data-up="true"]').waitFor()
  await short.p.waitForFunction(() => {
    const el = document.querySelector('.thread')
    return el.scrollHeight > el.clientHeight && el.querySelector('[aria-busy="true"]') && el.innerText.includes('收到：')
  })
  assert.ok((await short.snap()).gap <= 1, '回复长出首屏时应跟随')
  for (const reader of [short, history]) {
    await reader.p.bringToFront()
    await reader.p.locator('.thread-inner[aria-busy="false"]').waitFor()
    await reader.p.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))))
    const end = await reader.snap()
    console.log('short', reader === short ? 'wheel' : 'located', end, 'seen', reader.seen())
    assert.ok(end.foreground && end.max > 80)
    if (reader === short) {
      assert.ok(end.gap <= 1 && !end.jump, '短会话上滚后没有跟到回复末尾')
      assert.equal(reader.seen(), 2)
    } else {
      assert.ok(end.top === 0 && end.jump, '定位旧消息后，内容增高应显示跳到最新')
      assert.equal(reader.seen(), 1, '屏幕外的回复被误标已读')
      await reader.p.locator('.jump-btn').click()
      await reader.p.waitForFunction(() => {
        const el = document.querySelector('.thread')
        return el.scrollHeight - el.clientHeight - el.scrollTop <= 1 && !document.querySelector('.jump-btn')
      })
      assert.equal(reader.seen(), 2, '回底后应标为已读')
    }
    await reader.p.close()
  }
  await sender.close()
  const page = await context.newPage()
  // 暂扣真正的分页响应。将 mock 每 25ms 输出的帧按 30 Hz 送达，同时发出状态行变化。
  let release, frames = 0, statuses = 0
  const chunks = []
  await page.routeWebSocket('**/v1/ws*', ws => {
    const peer = ws.connectToServer()
    let historyId
    ws.onMessage(raw => {
      const req = JSON.parse(raw)
      if (req.method === 'chat.history' && req.params.before) historyId = req.id
      peer.send(raw)
    })
    peer.onMessage(raw => {
      const f = JSON.parse(raw)
      if (historyId && f.id === historyId) {
        historyId = null
        release = () => ws.send(raw)
        return
      }
      if (f.type === 'stream.frame') { chunks.push(raw); return }
      if (f.event === 'delta.tool_started' && !tick) {
        tick = setInterval(() => {
          ws.send(JSON.stringify({ type: 'event', event: 'turn.status', ts_ms: Date.now(), seq: 0,
            payload: { session_id: 'ses_long', phase: 'writing', text: '正在整理第 ' + (++statuses) + ' 行' } }))
          if (chunks.length) { ws.send(chunks.shift()); frames++ }
        }, 1000 / 30)
      }
      ws.send(raw)
    })
  })
  await page.goto(base + '/#/chat?s=ses_long')
  const thread = page.locator('.thread')
  await page.locator('#msg-L110').waitFor()
  await thread.hover()
  // 在真实滚动容器上旁听 DOM 写入和浏览器的自然滚动，逐帧检查中间是否回吸。
  await thread.evaluate(el => {
    const prop = Object.getOwnPropertyDescriptor(Element.prototype, 'scrollTop')
    window.events = []
    window.snap = kind => {
      const top = el.scrollTop, height = el.scrollHeight, max = height - el.clientHeight
      return { kind, t: Math.round(performance.now()), top, height, max, gap: max - top }
    }
    Object.defineProperty(el, 'scrollTop', { ...prop, set(value) {
      window.events.push(window.snap('write'))
      prop.set.call(this, value)
    } })
    el.addEventListener('wheel', e => window.events.push(window.snap('wheel' + e.deltaY)), { passive: true })
    el.addEventListener('scroll', () => window.events.push(window.snap('scroll')))
  })
  const snap = () => page.evaluate(() => window.snap('read'))
  const rowTop = id => page.locator('#msg-L' + id).evaluate(el => el.getBoundingClientRect().top)
  const bottom = () => page.waitForFunction(() => window.snap().gap <= 1)
  const spin = thread.locator('.older-spin')
  await page.mouse.wheel(0, -12000)
  await spin.waitFor()
  await page.mouse.wheel(0, 390)
  await page.waitForFunction(() => window.snap().top > 300)
  await delay(200)
  const down = await snap(), row = await rowTop(116)
  release()
  await page.locator('#msg-L60').waitFor()
  await spin.waitFor({ state: 'detached' })
  await delay(200)
  const loaded = await snap(), drift = (await rowTop(116)) - row
  console.log('pagination', { down: down.top, loaded: loaded.top, drift })
  assert.ok(loaded.top >= down.top && Math.abs(drift) <= 2, '翻页覆盖了等待期间的下滚')

  // 再翻一页，这次留在顶部；以滚动触发加载时的原首条消息为锚点。
  await page.mouse.wheel(0, -12000)
  await spin.waitFor()
  await delay(350)
  const waiting = await snap(), spinHeight = await spin.evaluate(el => el.clientHeight)
  const original = (await rowTop(60)) - Math.max(0, spinHeight - waiting.top)
  release()
  await page.locator('#msg-L10').waitFor()
  await spin.waitFor({ state: 'detached' })
  await delay(200)
  const moved = (await rowTop(60)) - original
  console.log('near top', { waiting: waiting.top, spinHeight, drift: moved })
  assert.ok(Math.abs(moved) <= 2, '加载更早消息后丢失原阅读位置')
  await page.mouse.wheel(0, 20000)
  await bottom()

  const input = page.locator('.composer textarea')
  await input.fill('请逐行检查以下记录\n' + Array.from({ length: 85 }, (_, i) => '记录 ' + (i + 1) + ' 正常').join('\n'))
  await input.press('Enter')
  await page.locator('.thread-inner[aria-busy="true"]').waitFor()
  await thread.hover()
  await delay(420)
  const still = await snap(), k = statuses
  await page.evaluate(() => { window.events = [] })
  await delay(380)
  const statusWrites = await page.evaluate(() => window.events.filter(e => e.kind === 'write').length)
  console.log('status', { updates: statuses - k, height: still.height, writes: statusWrites })
  assert.ok(statuses - k >= 10 && (await snap()).height === still.height && statusWrites === 0)
  await page.mouse.wheel(0, -20)
  await delay(320)
  const command = await snap()
  console.log('command', { up: still.top - command.top, gap: command.gap })
  assert.ok(command.top < still.top && command.gap < 80 && frames === 0)
  await page.mouse.wheel(0, 500)
  await bottom()

  await page.waitForFunction(() => document.querySelector('.thread-inner').innerText.includes('收到：'))
  await delay(230)
  await bottom()
  await page.evaluate(() => {
    window.events = []
    const sample = () => { window.events.push(window.snap('raf')); window.raf = requestAnimationFrame(sample) }
    sample()
  })
  const startFrames = frames
  await page.mouse.wheel(0, -20)
  await delay(1150)
  const held = await snap()
  const events = await page.evaluate(() => { cancelAnimationFrame(window.raf); return window.events })
  const index = events.findIndex(e => e.kind === 'wheel-20')
  assert.ok(index >= 0)
  const wheel = events[index], after = events.slice(index)
  const first = after.find(e => e.kind === 'scroll' && e.top < wheel.max)
  assert.ok(first && first.gap > 0 && first.gap < 80)
  const away = after.slice(after.indexOf(first))
  const snaps = away.filter(e => e.gap <= 0 || e.top > first.top).length
  const writes = after.filter(e => e.kind === 'write').length
  console.log('stream', { up: wheel.max - held.top, firstGap: first.gap, ms: held.t - first.t, frames: frames - startFrames,
    growth: held.height - wheel.height, samples: away.length, snaps, writes })
  assert.ok(held.t - first.t >= 1000 && frames - startFrames >= 30 && held.height > wheel.height)
  assert.ok(held.top < wheel.max && snaps === 0 && writes === 0, '流式输出打断了上滚')
  await page.mouse.wheel(0, 10000)
  await bottom()
  const back = await snap()
  await delay(480)
  const end = await snap()
  console.log('back', { growth: end.height - back.height, gap: end.gap })
  assert.ok(end.height > back.height && end.gap <= 1)
  for (const key of ['ArrowUp', 'PageUp']) {
    await thread.focus()
    const before = await snap()
    await page.keyboard.press(key)
    await delay(350)
    assert.ok((await snap()).top < before.top, key)
    await page.locator('.jump-btn').click()
    await bottom()
  }
  assert.deepEqual(errors, [])
  console.log('PASS', engine, 'ArrowUp, PageUp, jump')
} finally {
  clearInterval(tick)
  await browser?.close()
  server.kill()
}
