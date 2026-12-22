// 截图并检查长标题旁聊在三种视口和两种主题下的布局；只连本机 mock。告知三行并进了称呼引导页，由 desktop-shot.mjs 与 allpages 的 onboard-naming 检查。
// 用法：PW=/path/to/playwright-core node web/mock/layout-shot.mjs [输出目录]（浏览器与 playwright-core 不配套时 CHROME=<浏览器路径>）
// 桌面（鼠标 + >760 宽，lib/hover.ts DESKTOP_Q）：旁聊标题在顶栏工具栏里（没有单独的标题行）
// 需要：中/英 mock 已在 MOCK_ZH_URL/MOCK_EN_URL 启动，已构建两种语言；口令 MOCK_PASS 默认 muse。
import { createRequire } from 'node:module'
import fs from 'node:fs'
import path from 'node:path'
import assert from 'node:assert/strict'

const { chromium } = createRequire(import.meta.url)(process.env.PW || 'playwright-core')
const out = process.argv[2] || 'web/screenshots/layout/after'
const bases = {
  zh: process.env.MOCK_ZH_URL || 'http://127.0.0.1:18911/',
  en: process.env.MOCK_EN_URL || 'http://127.0.0.1:18912/',
}
for (const base of Object.values(bases)) assert(['127.0.0.1', 'localhost'].includes(new URL(base).hostname), '只能使用本机 mock')
fs.mkdirSync(out, { recursive: true })
const browser = await chromium.launch(process.env.CHROME ? { executablePath: process.env.CHROME } : {})
let shots = 0
try {
  for (const [lang, base] of Object.entries(bases)) {
    for (const theme of ['light', 'dark']) {
      for (const [vp, width, height] of [['w1280', 1280, 800], ['w900', 900, 700], ['m375', 375, 812]]) {
        const ctx = await browser.newContext({ viewport: { width, height }, colorScheme: theme })
        try {
          const login = await ctx.request.post(new URL('/v1/auth/login', base).href, { data: { passphrase: process.env.MOCK_PASS ?? 'muse' } })
          assert.equal(login.status(), 200, 'mock 登录失败')
          const session = { ...await login.json(), base: base.replace(/\/$/, ''), node_id: 'layout-qa', saved_at: Date.now() }
          await ctx.addInitScript(({ theme, session }) => {
            localStorage.setItem('pam.theme', theme)
            localStorage.setItem('pam.session', JSON.stringify(session))
          }, { theme, session })
          const page = await ctx.newPage()
          const errors = []
          page.on('pageerror', (e) => errors.push(e.message))
          await page.goto(new URL('#/chat?s=ses_side1', base).href)
          await page.locator(width > 760 ? '.topbar h1' : '.side-title-row h1').waitFor()
          await page.locator('.thread .bubble').first().waitFor()
          await page.waitForTimeout(500) // 等待页面与消息进入动效完成后再截图
          const chat = await page.evaluate(() => {
            const row = document.querySelector('.side-title-row, .topbar').getBoundingClientRect()
            const composer = document.querySelector('.composer').getBoundingClientRect()
            const info = document.querySelector('.side-title-row .comm-info, .topbar .comm-info')?.getBoundingClientRect()
            const h1 = document.querySelector('.side-title-row h1, .topbar h1')
            return { right: Math.max(row.right, composer.right, info?.right ?? 0, h1.getBoundingClientRect().right), width: innerWidth, rows: document.querySelectorAll('.side-title-row').length }
          })
          assert(chat.right <= chat.width + 1, '旁聊标题或输入框横向溢出')
          assert.equal(chat.rows, width > 760 ? 0 : 1, width > 760 ? '桌面旁聊仍另起一行标题' : '手机旁聊标题行没了')
          assert.deepEqual(errors, [], '页面出现运行时异常')
          await page.screenshot({ path: path.join(out, `chat-side__${vp}__${theme}__${lang}.png`) })
          shots++
        } finally { await ctx.close() }
      }
    }
  }
  console.log(`PASS: ${shots} screenshots; side chat title placement and overflow checked in 12 combinations`)
} finally { await browser.close() }
