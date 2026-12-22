// 检查中英文构建的 mili 角色、换装持久化、动作和窄屏布局，截图写入指定目录。
// 在 web 下运行 PORT=18961 MOCK_PASS='' node mock/server.mjs 后运行 node mock/avatar-shot.mjs <输出目录>。
// 依赖 playwright-core（PW 可指定路径）和本机 mock（MOCK_URL 可换端口），不连接真实服务。
import { createRequire } from 'node:module'
import fs from 'node:fs'
import path from 'node:path'
import assert from 'node:assert/strict'
const { chromium } = createRequire(import.meta.url)(process.env.PW || 'playwright-core')
const out = process.argv[2] || 'screenshots/mili'
const base = new URL(process.env.MOCK_URL || 'http://127.0.0.1:18961/')
assert(['127.0.0.1', 'localhost'].includes(base.hostname) && !['18810', '18820'].includes(base.port))
const errors = []
const browser = await chromium.launch(process.env.CHROME ? { executablePath: process.env.CHROME } : {})
fs.mkdirSync(out, { recursive: true })
try {
  for (const [width, height] of [[1280, 800], [390, 844], [320, 640]]) {
    const ctx = await browser.newContext({ viewport: { width, height }, colorScheme: 'dark', reducedMotion: width === 320 ? 'reduce' : 'no-preference' })
    const login = await ctx.request.post(new URL('/v1/auth/login', base).href, { data: { passphrase: process.env.MOCK_PASS || '' } })
    assert.equal(login.status(), 200, 'mock login failed')
    await ctx.addInitScript((session) => {
      localStorage.setItem('pam.theme', 'dark')
      localStorage.setItem('pam.disclosure_v1', '1')
      localStorage.setItem('pam.session', JSON.stringify(session))
    }, { ...await login.json(), base: base.origin, node_id: 'avatar-qa', saved_at: Date.now() })
    const page = await ctx.newPage()
    page.setDefaultTimeout(7500)
    page.on('pageerror', (e) => errors.push(e.message))
    page.on('response', (r) => { if (r.url().includes('/mili/') && !r.ok()) errors.push(new URL(r.url()).pathname) })
    await page.goto(base.href + '#/chat')
    const trigger = page.locator('.tb-who')
    const open = async () => {
      await trigger.click()
      await page.locator('.agent-panel h2').filter({ hasText: /^mili$/ }).waitFor()
      await page.locator('.mili-closet-toggle').click()
      assert.equal(await page.locator('.mili-swatch').count(), 13)
    }
    await open()
    const lang = await page.locator('html').getAttribute('lang')
    const outfit = width === 1280 ? '05-stars' : width === 390 ? '04-gingham' : '01-bare'
    if (width < 500) await page.locator('.dialog.companion-profile').evaluate(el => { el.scrollTop = 160 })
    await page.locator('.mili-swatch[data-outfit="' + outfit + '"]').click()
    await page.locator('.mili-outfit [aria-busy=false]').waitFor()
    const hero = page.locator('.agp-portrait .soul[data-outfit="' + outfit + '"]')
    await hero.locator('img.soul-sheet').evaluate((img) => img.decode())
    assert.equal(await page.locator('.mili-swatch[aria-pressed=true]').getAttribute('data-outfit'), outfit)
    assert.equal(await page.locator('.dialog.companion-profile').evaluate(el => el.scrollWidth <= el.clientWidth + 1), true)
    assert.equal(await page.evaluate(() => document.documentElement.classList.contains('dark')), false)
    const preview = await hero.boundingBox()
    assert.ok(preview && preview.y >= 0 && preview.y + preview.height <= height, '换装后应完整看见 mili')
    await page.screenshot({ path: path.join(out, lang + '-' + width + '.png') })
    if (width === 1280) {
      await ctx.request.get(new URL('/mock/soul?mood=thinking', base).href)
      await page.locator('.agp-portrait .soul[data-action="01-think"]').waitFor()
      await page.reload()
      await page.locator('.tb-avatar .soul[data-outfit="' + outfit + '"]').waitFor()
      await open()
      await hero.waitFor()
    }
    if (width === 320) assert.equal(await hero.getAttribute('data-tier'), 'static')
    console.log(lang, width, outfit, 'OK')
    await ctx.close()
  }
  assert.deepEqual(errors, [])
} finally {
  await browser.close()
}
