// 截图并检查「回复下面不标来源」：正常回复下面没有「来自 …」那一行；来源在消息菜单里一行；只有换了来源（model_source.instead_of）时回复下面说一句。只连本机 mock。
// 用法：PW=/path/to/playwright-core MOCK_URL=http://127.0.0.1:18933/ node web/mock/source-line-shot.mjs [输出目录] [--check]
//   不带 --check 只截图（拿改动前的版本对照用）。会往 mock 的主会话发两条消息。口令 MOCK_PASS 默认 muse；CHROME=<浏览器路径>。
import { createRequire } from 'node:module'
import fs from 'node:fs'
import path from 'node:path'
import assert from 'node:assert/strict'

const { chromium } = createRequire(import.meta.url)(process.env.PW || 'playwright-core')
const args = process.argv.slice(2)
const check = args.includes('--check')
const out = args.find((a) => !a.startsWith('--')) || 'web/screenshots/source-line'
const base = process.env.MOCK_URL || 'http://127.0.0.1:18933/'
assert(['127.0.0.1', 'localhost'].includes(new URL(base).hostname), '只能使用本机 mock')
fs.mkdirSync(out, { recursive: true })
const browser = await chromium.launch(process.env.CHROME ? { executablePath: process.env.CHROME } : {})
let shots = 0
try {
  for (const [vp, width, height] of [['w1280', 1280, 800], ['m390', 390, 844]]) {
    const ctx = await browser.newContext({ viewport: { width, height } })
    try {
      const login = await ctx.request.post(new URL('/v1/auth/login', base).href, { data: { passphrase: process.env.MOCK_PASS ?? 'muse' } })
      assert.equal(login.status(), 200, 'mock 登录失败')
      const session = { ...await login.json(), base: base.replace(/\/$/, ''), node_id: 'source-line-qa', saved_at: Date.now() }
      await ctx.addInitScript(({ session }) => {
        localStorage.setItem('pam.theme', 'light'); localStorage.setItem('pam.disclosure_v1', '1'); localStorage.setItem('pam.session', JSON.stringify(session))
      }, { session })
      const page = await ctx.newPage()
      const errors = []
      page.on('pageerror', (e) => errors.push(e.message))
      await page.goto(new URL('#/chat', base).href)
      const box = page.locator('.composer textarea')
      await box.waitFor()
      const shot = async (name) => { await page.screenshot({ path: path.join(out, `${name}__${vp}.png`) }); shots++ }
      // 发一条，等这轮回复写完（mock 的 message_done 带 model_source）
      const ask = async (text, mark) => {
        await box.fill(text); await box.press('Enter')
        await page.locator('.msg.assistant .bubble', { hasText: mark }).last().waitFor({ timeout: 30000 })
        await page.waitForFunction(() => !document.querySelector('.composer .send.stop'), null, { timeout: 30000 }).catch(() => {})
        await page.waitForTimeout(1200)
      }
      const notes = () => page.evaluate(() => [...document.querySelectorAll('.thread .status-note')].map((e) => e.textContent.trim()))

      await ask('你好，看看来源', '逐字追加')
      await shot('reply-normal')
      if (check) assert.deepEqual((await notes()).filter((t) => /^来自|^From /.test(t) || /改用/.test(t)), [], '正常回复下面还有来源行 / 来源说明')
      // 来源的去处：消息菜单（右键 / 「⋯」/ 长按同一份）里一行
      await page.locator('.msg.assistant .bubble', { hasText: '逐字追加' }).last().click({ button: 'right' })
      await page.locator('.msg-menu').waitFor()
      await page.waitForTimeout(300)
      await shot('reply-menu')
      if (check) assert.equal((await page.locator('.msg-menu .mm-source').textContent()).trim(), '来自 平台模型', '消息菜单里没有这条用的来源')
      await page.keyboard.press('Escape')
      // 没用上本该用的来源：回复下面说一句人话，仍然没有「来自 …」标签
      await ask('换来源试试', '换来源试试')
      await shot('reply-fallback')
      if (check) {
        const n = await notes()
        assert.deepEqual(n.filter((t) => /改用/.test(t)), ['共享来源「老王」今天的额度用完了，这条改用「平台模型」回答'], '换了来源的那条回复下面没有说明')
        assert.deepEqual(n.filter((t) => /^来自/.test(t)), [], '换了来源的回复下面还有来源行')
        assert.deepEqual(errors, [], '页面出现运行时异常')
      }
    } finally { await ctx.close() }
  }
  console.log(`PASS: ${shots} screenshots${check ? '; 回复下不标来源 / 菜单里有来源 / 换来源时说一句 checked' : ''}`)
} finally { await browser.close() }
