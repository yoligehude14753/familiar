// 用真实 Chromium 检查换地址保留草稿、取消重置及确认重置后冷启，凭据全是测试值。
// 在 web 下执行 PW=/path/to/playwright-core CHROME=/path/to/chrome node test/browserReset_e2e.mjs。
// 需要 web/node_modules、Playwright 和 Chromium。只在回环启动 Vite，所有 Core 请求在页面内拦截。
import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import { createServer } from 'vite'

const { chromium } = createRequire(import.meta.url)(process.env.PW || 'playwright-core')
const server = await createServer({ server: { host: '127.0.0.1', port: 0, hmr: false }, logLevel: 'error' })
let browser
try {
  await server.listen()
  const base = `http://127.0.0.1:${server.httpServer.address().port}/`
  browser = await chromium.launch({ executablePath: process.env.CHROME || undefined })
  const ctx = await browser.newContext({ serviceWorkers: 'block' })
  const calls = []
  await ctx.addCookies([{ name: 'pam_device', value: 'fixture', url: base, httpOnly: true }])
  await ctx.route('**/*', (route) => {
    const url = route.request().url()
    if (!url.startsWith(base)) return route.abort()
    if (!url.startsWith(base + 'v1/')) return route.continue()
    calls.push(new URL(url).pathname)
    if (url.endsWith('/v1/health')) return route.fulfill({ json: { ok: true, core_id: 'fixture', new_device: 'auto' } })
    return route.fulfill({ status: 503, json: {} })
  })
  const page = await ctx.newPage()
  await page.goto(base)
  const reset = page.getByRole('button', { name: '重置本机设置' })
  await reset.waitFor({ timeout: 25000 })
  assert.ok(calls.includes('/v1/auth/device') && calls.includes('/v1/auth/login'))
  await page.evaluate(async () => {
    const { saveDeviceSecret, loadDeviceSecret } = await import('/src/lib/deviceSecret.ts')
    saveDeviceSecret('fixture-secret')
    localStorage.removeItem('pam.device_secret')
    if (await loadDeviceSecret() !== 'fixture-secret') throw new Error('测试未能恢复 IndexedDB 副本')
    sessionStorage.setItem('pam.draft.__main__', 'draft')
  })
  page.once('dialog', (d) => d.dismiss())
  await reset.click()
  assert.equal(await page.evaluate(() => localStorage.getItem('pam.device_secret')), 'fixture-secret')
  page.once('dialog', (d) => d.accept())
  await reset.click()
  const first = (p) => p.getByRole('button', { name: '连接我已有的 Agent Computer' })
  await first(page).waitFor()
  assert.equal(await page.evaluate(() => sessionStorage.getItem('pam.draft.__main__')), null)
  assert.equal(await page.evaluate(() => localStorage.getItem('pam.device_secret')), null)
  await page.waitForFunction(async () => {
    const db = await new Promise((resolve, reject) => {
      const req = indexedDB.open('pam', 1)
      req.onsuccess = () => resolve(req.result)
      req.onerror = () => reject(req.error)
    })
    return new Promise((resolve, reject) => {
      const req = db.transaction('kv').objectStore('kv').get('device_secret')
      req.onsuccess = () => resolve(req.result === undefined)
      req.onerror = () => reject(req.error)
      db.close()
    })
  })
  assert.ok((await ctx.cookies(base)).some(c => c.name === 'pam_device' && c.httpOnly))
  await page.close()
  calls.length = 0
  const cold = await ctx.newPage()
  await cold.goto(base)
  await first(cold).click({ timeout: 10000 })
  await cold.getByRole('textbox', { name: '粘贴加入链接' }).fill('input')
  assert.deepEqual(calls, [], '冷启不探测旧 Core、不用 HttpOnly cookie 回登、不自动登录')
  await cold.evaluate(async () => {
    const { finishBrowserSetup } = await import('/src/lib/deviceSecret.ts')
    const { goOtherEntry } = await import('/src/components/OtherEntry.tsx')
    finishBrowserSetup()
    localStorage.setItem('pam.session', JSON.stringify({ host_id: 'host-a', base: location.origin, access_token: 'fixture-a' }))
    sessionStorage.setItem('pam.draft.__main__', 'draft')
    goOtherEntry()
  })
  assert.equal(await cold.evaluate(() => sessionStorage.getItem('pam.draft.__main__')), 'draft')
  assert.equal(await cold.evaluate(() => JSON.parse(localStorage.getItem('pam.session')).host_id), 'host-a')
  console.log('PASS browser-reset: IndexedDB cleared, HttpOnly present, cold auth calls 0, input editable, draft preserved on change')
} finally {
  await browser?.close()
  await server.close()
}
