// 称呼引导截图：首次引导（默认 / 点过随机）、设置 › 称呼、设置根页那一行、「<署名> 送了你算力」确认框，各在 1280×800 / 1440×900（鼠标）和 390×844（触屏）、浅色 / 深色下截。只连本机 mock。
// 用法：PW=/path/to/playwright-core node web/mock/naming-shot.mjs <输出目录> [--check]
// 需要：已 npm run build，mock 以 MOCK_NAMING=1 启动在 MOCK_URL（默认 http://127.0.0.1:18913/）；口令 MOCK_PASS 默认 muse。
// --check：随机钮和输入框同一行同高、「跳过，用默认」可见；桌面两个按钮同一行，手机整行；Enter 从第一项跳到第二项。
import { createRequire } from 'node:module'
import fs from 'node:fs'
import path from 'node:path'
import assert from 'node:assert/strict'

const { chromium } = createRequire(import.meta.url)(process.env.PW || 'playwright-core')
const out = process.argv[2] || 'web/screenshots/naming'
const check = process.argv.includes('--check')
const base = process.env.MOCK_URL || 'http://127.0.0.1:18913/'
assert(['127.0.0.1', 'localhost'].includes(new URL(base).hostname), '只能使用本机 mock')
fs.mkdirSync(out, { recursive: true })
const VPS = [['w1280', { viewport: { width: 1280, height: 800 } }], ['w1440', { viewport: { width: 1440, height: 900 } }],
  ['m390', { viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true, deviceScaleFactor: 2 }]]
const rect = (page, sel) => page.evaluate((sel) => { const r = document.querySelector(sel)?.getBoundingClientRect(); return r && { left: r.left, top: r.top, width: r.width, height: r.height, bottom: r.bottom } }, sel)
let shots = 0
const shot = async (page, name) => { await page.screenshot({ path: path.join(out, `${name}.png`) }); shots++ }

const browser = await chromium.launch(process.env.CHROME ? { executablePath: process.env.CHROME } : {})
try {
  for (const [vp, opts] of VPS) for (const theme of ['light', 'dark']) {
    const ctx = await browser.newContext({ ...opts, colorScheme: theme })
    try {
      const login = await ctx.request.post(new URL('/v1/auth/login', base).href, { data: { passphrase: process.env.MOCK_PASS ?? 'muse' } })
      assert.equal(login.status(), 200, 'mock 登录失败')
      const session = { ...await login.json(), base: base.replace(/\/$/, ''), node_id: 'naming-qa', saved_at: Date.now() }
      await ctx.addInitScript(({ session, theme }) => {
        localStorage.setItem('pam.theme', theme); localStorage.setItem('pam.disclosure_v1', '1'); localStorage.setItem('pam.session', JSON.stringify(session))
      }, { session, theme })
      const page = await ctx.newPage()
      const errors = []
      page.on('pageerror', (e) => errors.push(e.message))
      const tag = `${vp}-${theme}`
      // 首次引导
      await page.goto(base); await page.locator('.naming .nm-foot .btn.ghost').waitFor(); await page.waitForTimeout(700)
      await shot(page, `onboard__${tag}`)
      if (check) {
        const inp = await rect(page, '.nm-field .nm-input'), roll = await rect(page, '.nm-field .nm-roll')
        assert(Math.abs(inp.top - roll.top) < 1 && Math.abs(inp.height - roll.height) < 1, `${tag} 随机钮和输入框不在同一行或不同高`)
        const ok = await rect(page, '.nm-foot .btn.primary'), skip = await rect(page, '.nm-foot .btn.ghost')
        assert(skip.bottom <= opts.viewport.height + 400 && skip.width > 60, `${tag} 跳过按钮不可见`)
        if (vp.startsWith('w')) assert(Math.abs(ok.top - skip.top) < 1, `${tag} 桌面按钮不在同一行`)
        else assert(skip.top > ok.top && skip.width > 300, `${tag} 手机按钮不是整行`)
        await page.locator('.nm-field .nm-input').first().focus(); await page.keyboard.press('Enter')
        assert.equal(await page.evaluate(() => document.activeElement === document.querySelectorAll('.nm-input')[1]), true, `${tag} Enter 没跳到第二项`)
      }
      await page.locator('.nm-field .nm-roll').first().click(); await page.locator('.nm-field .nm-roll').nth(1).click(); await page.waitForTimeout(250)
      await page.locator('.nm-field .nm-roll').first().focus()
      await shot(page, `onboard-random__${tag}`)
      if (check) {
        const v = await page.locator('.nm-input').first().inputValue()
        assert(v.length > 0, `${tag} 点随机后没有填名字`)
        assert.match(await page.locator('.nm-preview').textContent(), new RegExp(v), `${tag} 预览没跟着变`)
      }
      // 设置（本机标记问过，绕过引导；mock 里仍算没问过，所以每个视口都能再看一遍引导）
      await page.evaluate(() => localStorage.setItem('pam.naming_asked', '1'))
      await page.goto(new URL('#/settings', base).href); await page.reload(); await page.locator('.set-account').first().waitFor(); await page.waitForTimeout(600)
      await shot(page, `settings-root__${tag}`)
      await page.goto(new URL('#/settings?p=naming', base).href); await page.locator('.nm-settings .nm-input').first().waitFor(); await page.waitForTimeout(600)
      await shot(page, `settings-naming__${tag}`)
      // 兑换确认框：口令链接带 &from=
      await page.goto(new URL('#/chat', base).href); await page.waitForTimeout(800)
      await page.evaluate(() => window.dispatchEvent(new CustomEvent('pam-share-code', { detail: 'FAMILIAR-AB12-CD34-EF56-GH78&from=%E9%98%BF%E5%AE%9D' })))
      await page.waitForTimeout(700)
      await shot(page, `redeem-dialog__${tag}`)
      assert.deepEqual(errors, [], `${tag} 页面报错：${errors.join('; ')}`)
    } finally { await ctx.close() }
  }
} finally { await browser.close() }
console.log(`naming-shot：${shots} 张 → ${out}${check ? '，检查通过' : ''}`)
