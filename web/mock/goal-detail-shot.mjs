// 截目标列表 / 目标详情（回收站功能缺口收尾那类长文本目标）的前后对照：三个视口（1280×800 桌面、768×1024 平板、375×812 手机）浅色，桌面和手机再加深色。
// 样例目标来自 proto/fixtures/goal_view/goals.json（真实目标 goal_174426dcaae3 的形状 + 长标题 / 已完成 / 只有描述 / 摘要带进展）；
// mock 要用 MOCK_GOAL_SAMPLES=1 启动才会把它们种进去。只连本机 mock，不碰任何 Core。
// 用法：PW=/path/to/playwright-core BASE=http://127.0.0.1:18931/ node web/mock/goal-detail-shot.mjs <输出目录>   例：web/screenshots/goal-detail/after
// 需要：MOCK_GOAL_SAMPLES=1 MOCK_DIST=<dist> PORT=18931 node web/mock/server.mjs 已起；口令 MOCK_PASS 默认 muse。
// 报告：<输出目录>/report.json（每个视口有没有横向溢出、详情标题几行、摘要是否 2 行截断、差一步卡是否一行标题、底部按钮是否在视口内可点）。
import { createRequire } from 'node:module'
import fs from 'node:fs'
import path from 'node:path'
import assert from 'node:assert/strict'

const { chromium } = createRequire(import.meta.url)(process.env.PW || 'playwright-core')
const base = process.env.BASE || 'http://127.0.0.1:18931/'
const out = process.argv[2] || 'web/screenshots/goal-detail/after'
assert(['127.0.0.1', 'localhost'].includes(new URL(base).hostname), '只能使用本机 mock')
fs.mkdirSync(out, { recursive: true })
const browser = await chromium.launch(process.env.CHROME ? { executablePath: process.env.CHROME } : {})
const report = {}

const REAL = 'goal_174426dcaae3'
const VPS = [
  ['light', { width: 1280, height: 800 }, 'w1280', false],
  ['light', { width: 768, height: 1024 }, 'w768', false],
  ['light', { width: 375, height: 812 }, 'm375', true],
  ['dark', { width: 1280, height: 800 }, 'w1280', false],
  ['dark', { width: 375, height: 812 }, 'm375', true],
]

async function open(theme, vp, mobile) {
  const ctx = await browser.newContext({ viewport: vp, colorScheme: theme, ...(mobile ? { hasTouch: true, isMobile: true, deviceScaleFactor: 2 } : {}) })
  const login = await ctx.request.post(new URL('/v1/auth/login', base).href, { data: { passphrase: process.env.MOCK_PASS ?? 'muse' } })
  assert.equal(login.status(), 200, 'mock 登录失败')
  const session = { ...await login.json(), base: base.replace(/\/$/, ''), node_id: 'goal-detail', saved_at: Date.now() }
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
const shot = (page, name, full = false) => page.screenshot({ path: path.join(out, `${name}.png`), fullPage: full })
const overflowX = (page) => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)
/** 详情页滚到底，让底部按钮条贴在视口底；返回它和视口的关系 */
async function scrollEnd(page) {
  await page.evaluate(() => { for (const e of document.querySelectorAll('.page, .content-col, main')) e.scrollTop = e.scrollHeight; window.scrollTo(0, document.body.scrollHeight) })
  await page.waitForTimeout(300)
}
const cta = (page) => page.evaluate(() => {
  const b = document.querySelector('.gd-cta .btn.primary'); if (!b) return null
  const r = b.getBoundingClientRect(); const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2)
  return { text: b.textContent.trim(), top: Math.round(r.top), bottom: Math.round(r.bottom), vh: innerHeight, clickable: !!hit && (hit === b || b.contains(hit)) }
})
const lines = (page, sel) => page.evaluate((sel) => [...document.querySelectorAll(sel)].map((e) => {
  const lh = parseFloat(getComputedStyle(e).lineHeight) || 20; return Math.round(e.getBoundingClientRect().height / lh)
}), sel)

try {
  for (const [theme, vp, tag, mobile] of VPS) {
    const key = `${tag}__${theme}`
    const { ctx, page, go } = await open(theme, vp, mobile)
    const r = (report[key] = {})
    // 列表
    await go('#/goals'); await page.waitForTimeout(500)
    await shot(page, `01-list__${key}`)
    r.list = { overflowX: await overflowX(page), rows: await page.locator('.goal-row').count(), titleLines: await lines(page, '.goal-row .goal-title'), stateLines: await page.locator('.goal-state').count() }
    // 详情：真实目标（等你定）
    await go(`#/goals?g=${REAL}`); await page.waitForTimeout(500)
    await shot(page, `02-detail-top__${key}`)
    r.detail = { overflowX: await overflowX(page), titleLines: await lines(page, '.gd-title'), blurbLines: await lines(page, '.gd-clamp'), cardTitleLines: await lines(page, '.gd-card-title'), cards: await page.locator('.gd-card').count(), cta: await cta(page) }
    await scrollEnd(page)
    await shot(page, `03-detail-bottom__${key}`)
    r.detail.ctaAtEnd = await cta(page)
    // 展开：摘要、第一张卡、查看全文
    await go(`#/goals?g=${REAL}`); await page.waitForTimeout(400)
    const more = page.locator('.gd-more'); if (await more.count()) await more.first().click()
    const card = page.locator('.gd-card-head'); if (await card.count()) await card.first().click()
    const full = page.locator('.gd-full .link-btn'); if (await full.count()) await full.first().click()
    await page.waitForTimeout(300)
    await shot(page, `04-detail-expanded__${key}`)
    // 其余样例：长标题（进行中）、已完成、只有描述
    for (const [id, name] of [['g_long', '05-detail-long-title'], ['g_done', '06-detail-done'], ['g_plain', '07-detail-plain']]) {
      await go(`#/goals?g=${id}`); await page.waitForTimeout(400)
      await shot(page, `${name}__${key}`)
      r[name] = { overflowX: await overflowX(page), titleLines: await lines(page, '.gd-title'), cta: await cta(page) }
    }
    await ctx.close()
  }
  fs.writeFileSync(path.join(out, 'report.json'), JSON.stringify(report, null, 1))
  console.log(JSON.stringify(report))
} finally { await browser.close() }
