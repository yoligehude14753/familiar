// 干什么：截付款卡跨端契约样例（proto/fixtures/approval_cards/cards.json）在 web 上的样子，每张卡一张图（手机 390 宽、桌面 1440 宽），和 Android 导出的图对比（MEITUAN-RUN-1824 第 6 条）。
// 怎么跑（web/ 下，先 npm run build:zh）：
//   PORT=18951 MOCK_PAY_FIXTURES=1 node mock/server.mjs &
//   PW=<playwright-core 目录> CHROME=<浏览器> MOCK_URL=http://127.0.0.1:18951/ node mock/pay-card-shot.mjs [输出目录] [--vp=m390,w1440] [--scheme=light]
// 需要：playwright-core + 完整 Chromium。只连本机 mock，口令 MOCK_PASS 默认 muse。
import { createRequire } from 'node:module'
import fs from 'node:fs'
import path from 'node:path'
import assert from 'node:assert/strict'

const { chromium } = createRequire(import.meta.url)(process.env.PW || 'playwright-core')
const args = process.argv.slice(2)
const opt = (k) => args.find((a) => a.startsWith(`--${k}=`))?.split('=')[1].split(',')
const out = args.find((a) => !a.startsWith('--')) || 'web/screenshots/pay-card'
const VPS = { m390: [390, 844], w1440: [1440, 900] }
const vps = opt('vp') || Object.keys(VPS)
const schemes = opt('scheme') || ['light']
const url = process.env.MOCK_URL || 'http://127.0.0.1:18951/'
assert(['127.0.0.1', 'localhost'].includes(new URL(url).hostname), '只能使用本机 mock')
const cases = JSON.parse(fs.readFileSync(new URL('../../proto/fixtures/approval_cards/cards.json', import.meta.url), 'utf8')).cases
fs.mkdirSync(out, { recursive: true })

const browser = await chromium.launch({ executablePath: process.env.CHROME || undefined })
try {
  for (const scheme of schemes) for (const vp of vps) {
    const [width, height] = VPS[vp]
    const ctx = await browser.newContext({ viewport: { width, height }, colorScheme: scheme, deviceScaleFactor: 2, hasTouch: vp.startsWith('m'), isMobile: vp.startsWith('m') })
    const login = await ctx.request.post(new URL('/v1/auth/login', url).href, { data: { passphrase: process.env.MOCK_PASS ?? 'muse' } })
    assert.equal(login.status(), 200, 'mock 登录失败')
    const session = { ...await login.json(), base: url.replace(/\/$/, ''), node_id: 'pay-card-qa', saved_at: Date.now() }
    await ctx.addInitScript(({ session, scheme }) => {
      localStorage.setItem('pam.theme', scheme); localStorage.setItem('pam.disclosure_v1', '1'); localStorage.setItem('pam.session', JSON.stringify(session))
    }, { session, scheme })
    const page = await ctx.newPage()
    await page.goto(url)
    await page.waitForSelector('section.approval', { timeout: 20000 })
    await page.addStyleTag({ content: '.jump-btn, .insp-fab-row { visibility: hidden !important; }' }) // 浮在聊天上的按钮会盖住卡
    const all = page.locator('section.approval')
    assert.equal(await all.count(), cases.length, '卡的张数和样例数不一致')
    for (const [i, c] of cases.entries()) {
      const card = all.nth(i) // 样例按 created_at 排在 m5 后面，顺序同 cards.json
      await card.scrollIntoViewIfNeeded()
      assert.equal(await card.locator('h3').innerText(), c.expect.title, `${c.name}: 卡名`)
      const text = await card.innerText()
      for (const r of c.expect.rows) assert.ok(text.includes(r.label), `${c.name}: 没有「${r.label}」`)
      if (c.expect.status) assert.ok(text.includes(c.expect.status), `${c.name}: 没有状态「${c.expect.status}」`)
      const file = path.join(out, `web-${vp}-${scheme}-${c.name}.png`)
      await card.screenshot({ path: file })
      console.log('saved', file)
    }
    await ctx.close()
  }
} finally { await browser.close() }
