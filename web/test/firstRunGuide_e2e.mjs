// 验证首次引导在长数据源列表上的鼠标与键盘操作，退出后应恢复聊天页。
// 运行：MOCK_URL=http://127.0.0.1:18811/ PW=/path/to/playwright-core node web/test/firstRunGuide_e2e.mjs
// 需要：本机 mock/server.mjs 托管中或英文构建，Chromium 可用 CHROME 指定路径。
import assert from 'node:assert/strict'
import { createRequire } from 'node:module'

const { chromium } = createRequire(import.meta.url)(process.env.PW || 'playwright-core')
const base = new URL(process.env.MOCK_URL || 'http://127.0.0.1:18811/')
assert(['localhost', '127.0.0.1'].includes(base.hostname), '只连本机 mock')
const browser = await chromium.launch({ executablePath: process.env.CHROME || undefined })
try {
  const page = await browser.newPage({ viewport: { width: 1200, height: 800 }, serviceWorkers: 'block' })
  const login = await page.request.post(new URL('/v1/auth/login', base).href, { data: { passphrase: process.env.MOCK_PASS ?? 'muse' } })
  assert.equal(login.status(), 200)
  await page.addInitScript(session => {
    localStorage.setItem('pam.session', JSON.stringify(session))
    localStorage.setItem('pam.disclosure_v1', '1')
    localStorage.setItem('pam.naming_asked', '1')
  }, { ...await login.json(), base: base.origin, node_id: 'tour-test', saved_at: Date.now() })

  // 通用 mock 仍使用 v1 引导。只在此页面模拟 v2 首次打开，以及超过视口的真实来源分组。
  let completed = 0
  await page.routeWebSocket(/\/v1\//, socket => {
    const server = socket.connectToServer()
    socket.onMessage(message => {
      const f = JSON.parse(message.toString())
      if (f.type !== 'req' || !['onboarding.state', 'onboarding.complete', 'sources.list'].includes(f.method)) return server.send(message)
      if (f.method === 'onboarding.complete') completed++
      const result = f.method === 'sources.list' ? {
        sources: Array.from({ length: 14 }, (_, i) => ({
          source: `agent.${i}`, platform: 'core', label: `Agent ${i} sessions`, observations: 10, read_enabled: true,
        })),
      } : { version: 2, completed: f.method === 'onboarding.complete', answered: [] }
      socket.send(JSON.stringify({ type: 'res', id: f.id, ok: true, result }))
    })
  })
  const tour = page.locator('.tour-root:not(.is-measuring)')
  const buttons = tour.locator('.tour-actions button')
  const focused = () => buttons.evaluateAll(nodes => nodes.indexOf(document.activeElement))
  for (const [i, action] of ['next', 'skip', 'escape', 'enter'].entries()) {
    await page.goto(new URL('/#/chat', base).href)
    if (i) await page.reload()
    await tour.locator('.primary:focus').waitFor({ timeout: 10000 })
    await page.waitForFunction(() => document.querySelector('[data-tour="ds-agents"]')?.clientHeight > innerHeight)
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
    assert.equal(completed, i + 1)
    console.log(`PASS ${action}`)
  }
} finally { await browser.close() }
