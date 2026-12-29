// 验证首次引导在长数据源列表上的鼠标与键盘操作，退出后应恢复聊天页。
// 运行：CORE_URL=http://127.0.0.1:20300/ PW=/path/to/playwright-core node web/test/firstRunGuide_e2e.mjs
// 需要：隔离测试 Core 托管中或英文构建、本机自动登录、启用引导和超过一屏的真实数据源，Chromium 可用 CHROME 指定路径。
import assert from 'node:assert/strict'
import { createRequire } from 'node:module'

const { chromium } = createRequire(import.meta.url)(process.env.PW || 'playwright-core')
const base = new URL(process.env.CORE_URL || process.env.MOCK_URL)
assert(['localhost', '127.0.0.1'].includes(base.hostname), '只连本机测试服务')
const browser = await chromium.launch({ headless: true, executablePath: process.env.CHROME || undefined })
try {
  const page = await browser.newPage({ viewport: { width: 1200, height: 800 }, serviceWorkers: 'block' })
  // 两个独立浏览器会话从网页登录。第二端收到真实完成事件后也必须撤下引导。
  const peer = await browser.newPage({ viewport: { width: 1200, height: 800 }, serviceWorkers: 'block' })
  const chat = new URL('/#/chat', base).href
  const response = await page.goto(chat)
  assert.equal(response?.status(), 200)
  await peer.goto(chat)
  await peer.locator('.app-root').waitFor()
  const peerTour = peer.locator('.tour-root:not(.is-measuring)')
  // 只计第二端实际解除的阻塞，一次退出应只触发一次。
  await peer.locator('.app-root').evaluate(root => {
    window.tourCompletions = 0
    new MutationObserver(changes => {
      for (const change of changes) if (change.oldValue !== null && !root.inert) window.tourCompletions++
    }).observe(root, { attributes: true, attributeFilter: ['inert'], attributeOldValue: true })
  })
  const tour = page.locator('.tour-root:not(.is-measuring)')
  const buttons = tour.locator('.tour-actions button')
  const focused = () => buttons.evaluateAll(nodes => nodes.indexOf(document.activeElement))
  for (const [i, action] of ['next', 'skip', 'escape', 'enter'].entries()) {
    await page.locator('.app-root:not([inert]) .sb-settings').or(tour).waitFor()
    if (!await tour.isVisible()) {
      await page.locator('.sb-settings').click()
      await page.getByRole('button', { name: /^(关于|About)$/ }).click()
      await page.getByRole('button', { name: /^(重新看一遍引导|Show the intro again)$/ }).click()
    }
    await peerTour.waitFor()
    assert.equal(await peer.locator('.app-root[inert]').count(), 1)
    await tour.locator('.primary:focus').waitFor({ timeout: 10000 })
    const sources = page.locator('[data-tour="ds-agents"]')
    await page.waitForFunction(() => document.querySelector('[data-tour="ds-agents"]')?.scrollHeight > innerHeight)
    const list = await sources.boundingBox()
    const hole = await tour.locator('.tour-hole.scrollable').boundingBox()
    const card = await tour.locator('.tour-card').boundingBox()
    assert.equal(hole.y, list.y - 20)
    assert.equal(hole.height, list.height + 40)
    assert.equal(hole.x, list.x - 24)
    assert.equal(hole.width, list.width + 48)
    assert.equal(card.y - hole.y - hole.height, 16)
    assert.ok(card.y + card.height <= page.viewportSize().height)
    await page.keyboard.press('PageDown')
    await page.waitForFunction(() => document.querySelector('[data-tour="ds-agents"]').scrollTop > 0)
    assert.equal(await focused(), 1)
    await page.keyboard.press('Tab')
    assert.equal(await focused(), 0)
    await page.keyboard.press('Shift+Tab')
    assert.equal(await focused(), 1)
    if (action === 'next') {
      await buttons.last().click()
      await page.waitForURL('**/#/goals?v=handoff')
      await tour.locator('.primary:focus').waitFor()
      assert.equal(await focused(), 2)
      await page.keyboard.press('Escape')
    } else if (action === 'skip') await buttons.first().click()
    else if (action === 'escape') await page.keyboard.press('Escape')
    else {
      await page.keyboard.press('Tab')
      await page.keyboard.press('Enter')
    }
    await page.waitForURL('**/#/chat')
    await page.locator('.app-root:not([inert]) .composer').first().waitFor()
    assert.equal(await page.locator('.tour-root').count(), 0)
    await peer.locator('.app-root:not([inert])').waitFor()
    assert.equal(await peer.locator('.tour-root').count(), 0)
    assert.equal(await peer.evaluate(() => window.tourCompletions), i + 1)
    console.log(`PASS ${action}`)
  }
} finally { await browser.close() }
