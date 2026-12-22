// 截设置 IA 第 3 步的三页：设置根页（按 B 方案分组）、设置 › 管理、管理 › 动态 › 详情页，Mac 窗口 1440 和手机 390 各一张；只连本机 mock。
// 用法：PW=/path/to/playwright-core CHROME=<完整 Chromium> BASE=http://127.0.0.1:18951/ node web/mock/settings-ia-shot.mjs <输出目录>
// 需要：mock 用 MOCK_MODULES=full node web/mock/server.mjs 启动（口令 MOCK_PASS 默认 muse），已构建 dist。
import { createRequire } from 'node:module'
import fs from 'node:fs'
import path from 'node:path'
import assert from 'node:assert/strict'

const { chromium } = createRequire(import.meta.url)(process.env.PW || 'playwright-core')
const base = process.env.BASE || 'http://127.0.0.1:18951/'
const out = process.argv[2] || 'web/screenshots/settings-ia'
assert(['127.0.0.1', 'localhost'].includes(new URL(base).hostname), '只能使用本机 mock')
fs.mkdirSync(out, { recursive: true })
const browser = await chromium.launch(process.env.CHROME ? { executablePath: process.env.CHROME } : {})
const shots = []

for (const [vp, mobile] of [[{ width: 1440, height: 1000 }, false], [{ width: 390, height: 844 }, true]]) {
  const ctx = await browser.newContext({ viewport: vp, colorScheme: 'light', ...(mobile ? { hasTouch: true, isMobile: true, deviceScaleFactor: 2 } : {}) })
  const login = await ctx.request.post(new URL('/v1/auth/login', base).href, { data: { passphrase: process.env.MOCK_PASS ?? 'muse' } })
  assert.equal(login.status(), 200, 'mock 登录失败')
  const session = { ...await login.json(), base: base.replace(/\/$/, ''), node_id: 'settings-ia', saved_at: Date.now() }
  await ctx.addInitScript(({ session }) => { localStorage.setItem('pam.theme', 'light'); localStorage.setItem('pam.session', JSON.stringify(session)) }, { session })
  const page = await ctx.newPage()
  const go = async (h) => {
    await page.goto(new URL(h, base).href); await page.waitForTimeout(1500)
    const b = page.locator('.first-run-foot button')
    if (await b.count()) { await b.click(); await page.goto(new URL(h, base).href); await page.waitForTimeout(1500) }
  }
  const tag = mobile ? 'm390' : 'w1440'
  for (const [name, hash] of [['settings-root', '#/settings'], ['admin', '#/admin'], ['feature-feed', '#/admin?p=feature&id=feed']]) {
    await go(hash)
    const file = path.join(out, `${name}-${tag}.png`)
    await page.screenshot({ path: file, fullPage: true })
    shots.push(file)
    if (name === 'admin') { // 页面在内层容器里滚动，fullPage 截不到下面的功能开关：滚到功能开关再截一张
      await page.locator('.mod-groups').evaluate((el) => el.scrollIntoView({ block: 'start' })); await page.waitForTimeout(400)
      const f2 = path.join(out, `admin-switches-${tag}.png`)
      await page.screenshot({ path: f2 })
      shots.push(f2)
    }
  }
  await ctx.close()
}
await browser.close()
console.log(shots.join('\n'))
