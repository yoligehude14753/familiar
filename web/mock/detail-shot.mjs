// 截 UI 细节修复的对照场景（侧栏旁聊菜单、长按浮层、旁聊信息浮层、动态、灵感库、记忆页头、输入框焦点）；只连本机 mock。
// 用法：PW=/path/to/playwright-core BASE=http://127.0.0.1:18921/ node web/mock/detail-shot.mjs <输出目录>
// 需要：mock 已用 web/mock/server.mjs 启动（口令 MOCK_PASS 默认 muse），已构建 dist。
import { createRequire } from 'node:module'
import fs from 'node:fs'
import path from 'node:path'
import assert from 'node:assert/strict'

const { chromium } = createRequire(import.meta.url)(process.env.PW || 'playwright-core')
const base = process.env.BASE || 'http://127.0.0.1:18921/'
const out = process.argv[2] || 'web/screenshots/ui-details/after'
assert(['127.0.0.1', 'localhost'].includes(new URL(base).hostname), '只能使用本机 mock')
fs.mkdirSync(out, { recursive: true })
const browser = await chromium.launch()
const report = {}

async function open(theme, vp, mobile = false) {
  const ctx = await browser.newContext({ viewport: vp, colorScheme: theme, ...(mobile ? { hasTouch: true, isMobile: true, deviceScaleFactor: 2 } : {}) })
  const login = await ctx.request.post(new URL('/v1/auth/login', base).href, { data: { passphrase: process.env.MOCK_PASS ?? 'muse' } })
  assert.equal(login.status(), 200, 'mock 登录失败')
  const session = { ...await login.json(), base: base.replace(/\/$/, ''), node_id: 'ui-details', saved_at: Date.now() }
  await ctx.addInitScript(({ theme, session }) => {
    localStorage.setItem('pam.theme', theme)
    localStorage.setItem('pam.session', JSON.stringify(session))
  }, { theme, session })
  const page = await ctx.newPage()
  const go = async (h) => {
    await page.goto(new URL(h, base).href); await page.waitForTimeout(1200)
    const b = page.locator('.first-run-foot button')
    if (await b.count()) { await b.click(); await page.goto(new URL(h, base).href); await page.waitForTimeout(1200) }
  }
  return { ctx, page, go }
}
const shot = (page, name) => page.screenshot({ path: path.join(out, `${name}.png`) })
const visible = (page, sel) => page.evaluate((sel) => [...document.querySelectorAll(sel)].map((e) => {
  const r = e.getBoundingClientRect(); const x = r.left + r.width / 2, y = r.top + r.height / 2
  const hit = document.elementFromPoint(x, y)
  return [e.textContent.trim(), !!hit && (hit === e || e.contains(hit))]
}), sel)

try {
  { // 1 侧栏旁聊 ⋯ 菜单：第一行、最后一行
    const { ctx, page, go } = await open('light', { width: 1280, height: 800 })
    await go('#/chat')
    const rows = page.locator('.sb-side-row'); const n = await rows.count()
    for (const [i, tag] of [[0, 'first'], [n - 1, 'last']]) {
      await rows.nth(i).hover(); await rows.nth(i).locator('.sb-row-more button').click(); await page.waitForTimeout(300)
      report[`side-menu-${tag}`] = await visible(page, '.menu [role^=menuitem]')
      await shot(page, `01-side-menu-${tag}__w1280__light`)
      await page.keyboard.press('Escape'); await page.waitForTimeout(200)
    }
    await ctx.close()
  }
  { // 2 375 触屏长按最后一条消息
    const { ctx, page, go } = await open('light', { width: 375, height: 812 }, true)
    await go('#/chat')
    report['longpress-last'] = await page.evaluate(async () => {
      const all = document.querySelectorAll('.bubble-row .bubble-wrap'); const el = all[all.length - 1]
      const r = el.getBoundingClientRect(); const o = { bubbles: true, pointerType: 'touch', clientX: r.left + 20, clientY: r.top + r.height / 2, pointerId: 7, isPrimary: true }
      el.dispatchEvent(new PointerEvent('pointerdown', o)); await new Promise((f) => setTimeout(f, 800)); el.dispatchEvent(new PointerEvent('pointerup', o))
      await new Promise((f) => setTimeout(f, 300))
      const q = (s) => [...document.querySelectorAll(s)].map((e) => { const b = e.getBoundingClientRect(); return [Math.round(b.top), Math.round(b.bottom)] })
      return { pop: q('.floating.pop'), pill: q('.floating.pill') }
    })
    await shot(page, '02-longpress-last__m375__light')
    await ctx.close()
  }
  { // 3 旁聊信息浮层深色
    const { ctx, page, go } = await open('dark', { width: 1280, height: 800 })
    await go('#/chat?s=ses_side1')
    const info = page.locator('.side-title-row .comm-info button, .topbar .comm-info button').first()
    if (await info.count()) { await info.click(); await page.waitForTimeout(400) }
    await shot(page, '03-comm-info__w1280__dark')
    await ctx.close()
  }
  for (const [theme, vp, tag, mobile] of [['light', { width: 1280, height: 800 }, 'w1280', false], ['light', { width: 375, height: 812 }, 'm375', true]]) {
    const { ctx, page, go } = await open(theme, vp, mobile)
    for (const [h, name] of [['#/feed', '04-feed'], ['#/inspiration', '05-inspiration'], ['#/goals', '06-goals']]) {
      await go(h); await page.waitForTimeout(400)
      report[`${name}-${tag}-title`] = await page.evaluate(() => { const e = document.querySelector('main h1, .page h1, h1'); if (!e) return null; const r = e.getBoundingClientRect(); return { x: Math.round(r.left), size: getComputedStyle(e).fontSize } })
      await shot(page, `${name}__${tag}__${theme}`)
    }
    await ctx.close()
  }
  { // 7 记忆页头（深色）
    const { ctx, page, go } = await open('dark', { width: 1280, height: 800 })
    await go('#/memory'); await page.waitForTimeout(400)
    await shot(page, '07-memory__w1280__dark')
    await go('#/workflows'); await page.waitForTimeout(400)
    await shot(page, '07-workflows__w1280__dark')
    await ctx.close()
  }
  { // 8 输入框焦点（浅色）
    const { ctx, page, go } = await open('light', { width: 1280, height: 800 })
    await go('#/chat')
    await page.keyboard.press('Tab'); await page.locator('.composer textarea').first().focus(); await page.waitForTimeout(300)
    await shot(page, '08-composer-focus__w1280__light')
    await ctx.close()
  }
  fs.writeFileSync(path.join(out, 'report.json'), JSON.stringify(report, null, 1))
  console.log(JSON.stringify(report))
} finally { await browser.close() }
