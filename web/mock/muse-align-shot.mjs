// 截 Muse 对齐（侧栏、消息悬停操作条）的宽屏/窄屏 × 浅色/深色图，并量侧栏与操作条尺寸；只连本机 mock。
// 用法：PW=/path/to/playwright-core BASE=http://127.0.0.1:18962/ node web/mock/muse-align-shot.mjs <输出目录>
// 需要：mock 已用 web/mock/server.mjs 启动（口令 MOCK_PASS 默认 muse），已构建 dist。
import { createRequire } from 'node:module'
import fs from 'node:fs'
import path from 'node:path'
import assert from 'node:assert/strict'

const { chromium } = createRequire(import.meta.url)(process.env.PW || 'playwright-core')
const base = process.env.BASE || 'http://127.0.0.1:18962/'
const out = process.argv[2] || 'design/qa/muse-align/after'
assert(['127.0.0.1', 'localhost'].includes(new URL(base).hostname), '只能使用本机 mock')
fs.mkdirSync(out, { recursive: true })
const browser = await chromium.launch()
const report = {}
try {
  for (const theme of ['light', 'dark']) {
    for (const [vp, width, height, mobile] of [['w1280', 1280, 800, false], ['w900', 900, 700, false], ['m375', 375, 812, true]]) {
      const ctx = await browser.newContext({ viewport: { width, height }, colorScheme: theme, deviceScaleFactor: 2, ...(mobile ? { hasTouch: true, isMobile: true } : {}) })
      const login = await ctx.request.post(new URL('/v1/auth/login', base).href, { data: { passphrase: process.env.MOCK_PASS ?? 'muse' } })
      assert.equal(login.status(), 200, 'mock 登录失败')
      const session = { ...await login.json(), base: base.replace(/\/$/, ''), node_id: 'muse-align', saved_at: Date.now() }
      await ctx.addInitScript(({ theme, session }) => { localStorage.setItem('pam.theme', theme); localStorage.setItem('pam.session', JSON.stringify(session)) }, { theme, session })
      const page = await ctx.newPage()
      const go = async (h) => {
        await page.goto(new URL(h, base).href); await page.waitForTimeout(1200)
        const b = page.locator('.first-run-foot button')
        if (await b.count()) { await b.click(); await page.goto(new URL(h, base).href); await page.waitForTimeout(1200) }
      }
      await go('#/chat')
      const tag = `${vp}__${theme}`
      if (mobile) await page.locator('.tb-hamburger').tap().catch(() => {})
      await page.waitForTimeout(500)
      report[`sidebar-${tag}`] = await page.evaluate(() => {
        const q = (s) => document.querySelector(s); const r = (e) => e && e.getBoundingClientRect()
        const rows = [...document.querySelectorAll('.sb-tabs .sb-row')].map(r)
        const brand = q('.sb-brand'); const ic = q('.sb-tabs .sb-row svg'); const lab = q('.sb-tabs .sb-row .t-body')
        return q('.sidebar') && {
          brand: brand ? getComputedStyle(brand).fontSize : null, selWeight: q('.sb-row[aria-current="page"] .t-body') && getComputedStyle(q('.sb-row[aria-current="page"] .t-body')).fontWeight, rowH: rows[0]?.height, pitch: rows[1] && rows[1].top - rows[0].top,
          icon: r(ic)?.width, iconStroke: ic && getComputedStyle(ic).strokeWidth, label: lab && getComputedStyle(lab).fontSize, hint: !!document.querySelector('.sb-head'), firstRowTop: rows[0]?.top,
          sidebarW: r(q('.sidebar'))?.width, sidebarBg: q('.sidebar') && getComputedStyle(q('.sidebar')).backgroundColor,
          sideRowH: r(q('.sb-sides .sb-row'))?.height, searchH: r(q('.sb-search'))?.height, searchTop: r(q('.sb-search'))?.top,
          composerH: r(q('.composer'))?.height, composerW: r(q('.composer'))?.width, composerBg: q('.composer') && getComputedStyle(q('.composer')).backgroundColor,
          sendW: r(q('.send'))?.width, bubbleFont: q('.msg.assistant .bubble') && getComputedStyle(q('.msg.assistant .bubble')).font,
        }
      })
      await page.screenshot({ path: path.join(out, `sidebar__${tag}.png`) })
      if (mobile) { await page.keyboard.press('Escape'); await page.mouse.click(width - 10, 300); await page.waitForTimeout(400) }
      // 消息操作条：桌面悬停最后一条 Familiar 消息；触屏常显
      const target = page.locator('.msg.assistant .bubble-row').last()
      await target.scrollIntoViewIfNeeded()
      if (!mobile) { await target.hover(); await page.waitForTimeout(400) }
      report[`rail-${tag}`] = await page.evaluate(() => {
        const rows = document.querySelectorAll('.msg.assistant .bubble-row'); const row = rows[rows.length - 1]
        const rail = row?.querySelector('.msg-rail'); const b = row?.querySelector('.bubble-wrap')?.getBoundingClientRect()
        if (!rail) return null
        const btns = [...rail.querySelectorAll('.icon-btn')]
        const rr = rail.getBoundingClientRect()
        return { buttons: btns.map((e) => e.getAttribute('aria-label')), btn: btns[0]?.getBoundingClientRect().width, icon: btns[0]?.querySelector('svg')?.getBoundingClientRect().width,
          gapToBubble: b && Math.round(rr.left - b.right), railCenterVsBubbleCenter: b && Math.round((rr.top + rr.bottom) / 2 - (b.top + b.bottom) / 2) }
      })
      const box = await target.boundingBox()
      await page.screenshot({ path: path.join(out, `rail__${tag}.png`), clip: box ? { x: 0, y: Math.max(0, box.y - 80), width, height: Math.min(height - Math.max(0, box.y - 80), box.height + 160) } : undefined })
      await ctx.close()
    }
  }
  fs.writeFileSync(path.join(out, 'report.json'), JSON.stringify(report, null, 1))
  console.log(JSON.stringify(report, null, 1))
} finally { await browser.close() }
