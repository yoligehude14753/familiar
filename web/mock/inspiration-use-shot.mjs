// 灵感「直接用」走查（11-11 用户定：直接用和看演示并排在卡片上，想用就能直接用，不用先进详情）。只连本机 mock。
// 用法：PW=/path/to/playwright-core [CHROME=<完整 Chromium>] MOCK_URL=http://127.0.0.1:18933/ node web/mock/inspiration-use-shot.mjs <输出目录> [--check]
// 需要：已 npm run build，mock 起在 MOCK_URL；口令 MOCK_PASS 默认 muse。会在 mock 里新建旁聊，web/test/visual_all.sh 把它排在最后跑。
// 每个宽度（手机 390、桌面 1200 / 1440）× 深浅色断言：
//   卡片  每张都有「直接用」，有公开录屏的另有「看演示」，两颗并排同高、不折行、不伸出卡片；手机上两颗都 ≥ 44 高
//   搜索  搜索结果里的卡片同样有「直接用」
//   键盘  Tab 能走到「直接用」，回车触发
//   详情  点卡片其余区域仍进详情，详情里也是这一对按钮
//   直接用  对一条写着「需要：…」且没添加过的条目点「直接用」：不弹确认框、不进详情，按钮进入加载态，
//           随即到新旁聊，第一条已发出（chat.stream 带 side:true 和 inspiration_ids），Familiar 开始回复
import { createRequire } from 'node:module'
import fs from 'node:fs'
import path from 'node:path'
import assert from 'node:assert/strict'

const { chromium } = createRequire(import.meta.url)(process.env.PW || 'playwright-core')
const out = process.argv.slice(2).find((a) => !a.startsWith('--')) || 'web/screenshots/inspiration-use'
const check = process.argv.includes('--check')
const base = process.env.MOCK_URL || 'http://127.0.0.1:18933/'
assert(['127.0.0.1', 'localhost'].includes(new URL(base).hostname), '只能使用本机 mock')
fs.mkdirSync(out, { recursive: true })
const UA_PHONE = 'Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Mobile Safari/537.36'
const VPS = [['m390', { viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true, deviceScaleFactor: 2, userAgent: UA_PHONE }],
  ['w1200', { viewport: { width: 1200, height: 800 } }], ['w1440', { viewport: { width: 1440, height: 900 } }]]
const SCHEMES = ['light', 'dark']
const NEEDS = '发票整理' // mock 里带 required 前置（需要连上邮箱）、有公开录屏、还没添加的那条
const fails = []
let shots = 0
const bad = (at, msg) => { fails.push(`${at}：${msg}`); console.log(`  ✗ ${msg}`) }
const ok = (msg) => console.log(`  ✓ ${msg}`)

const r = await fetch(new URL('/v1/auth/login', base), { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ passphrase: process.env.MOCK_PASS ?? 'muse' }) })
assert.equal(r.status, 200, 'mock 登录失败')
const login = await r.json()
const browser = await chromium.launch(process.env.CHROME ? { executablePath: process.env.CHROME } : {})

/** 页面里量每张卡片的操作行 */
const measure = () => [...document.querySelectorAll('.insp-card')].map((card) => {
  const cr = card.getBoundingClientRect()
  const btns = [...card.querySelectorAll('.insp-card-actions .btn')].map((b) => { const q = b.getBoundingClientRect(); return { text: b.textContent.trim(), primary: b.classList.contains('primary'), h: Math.round(q.height), top: Math.round(q.top), left: q.left, right: q.right, wraps: b.scrollWidth > b.clientWidth + 1 || [...b.childNodes].some((n) => { if (n.nodeType !== 3) return false; const g = document.createRange(); g.selectNode(n); return g.getClientRects().length > 1 }) } })
  const title = card.querySelector('.insp-card-title')
  return { name: title?.textContent.trim(), btns, inside: btns.every((b) => b.left >= cr.left - 0.5 && b.right <= cr.right + 0.5), cut: title ? title.scrollWidth > title.clientWidth + 1 && getComputedStyle(title).textOverflow !== 'ellipsis' : false }
})

try {
  for (const scheme of SCHEMES) for (const [vp, opts] of VPS) {
    const at = `${vp}-${scheme}`
    console.log(`== ${at}`)
    const ctx = await browser.newContext({ ...opts, colorScheme: scheme })
    const session = { ...login, base: base.replace(/\/$/, ''), node_id: `insp-use-${at}`, saved_at: Date.now() }
    await ctx.addInitScript(({ session, scheme }) => {
      if (sessionStorage.getItem('iuse')) return
      sessionStorage.setItem('iuse', '1')
      localStorage.setItem('pam.theme', scheme); localStorage.setItem('pam.disclosure_v1', '1'); localStorage.setItem('pam.naming_asked', '1')
      localStorage.setItem('pam.session', JSON.stringify(session))
    }, { session, scheme })
    const page = await ctx.newPage()
    const errors = []
    page.on('pageerror', (e) => errors.push(e.message))
    const sent = [] // 这一页发出的 chat.stream 参数
    page.on('websocket', (ws) => ws.on('framesent', (f) => { try { const m = JSON.parse(f.payload); if (m.method === 'chat.stream') sent.push(m.params) } catch {} }))
    const shot = async (n) => { await page.waitForTimeout(300); await page.screenshot({ path: path.join(out, `${n}__${at}.png`) }); shots++ }
    const hash = () => page.evaluate(() => location.hash)
    const phone = vp.startsWith('m')
    try {
      await page.goto(new URL('#/inspiration', base).href); await page.locator('.insp-card').first().waitFor(); await page.waitForTimeout(700)

      // ---- 卡片：直接用 + 看演示并排 ----
      const cards = await page.evaluate(measure)
      await shot('list')
      const noUse = cards.filter((c) => !c.btns.some((b) => b.primary))
      if (noUse.length) bad(at, `有 ${noUse.length} 张卡片没有「直接用」：${noUse.map((c) => c.name).join('、')}`)
      else ok(`${cards.length} 张卡片都有「直接用」`)
      const both = cards.filter((c) => c.btns.length === 2)
      if (!both.length) bad(at, 'mock 里没有带「看演示」的卡片，没法看并排')
      const apart = both.filter((c) => c.btns[0].top !== c.btns[1].top || c.btns[0].h !== c.btns[1].h || !c.btns[0].primary)
      if (apart.length) bad(at, `「直接用」「看演示」没有并排同高（直接用在前）：${apart.map((c) => c.name).join('、')}`)
      else if (both.length) ok(`${both.length} 张带录屏的卡片「直接用」「看演示」并排同高`)
      const squeezed = cards.filter((c) => !c.inside || c.cut || c.btns.some((b) => b.wraps))
      if (squeezed.length) bad(at, `按钮伸出卡片 / 折行 / 标题被硬截：${squeezed.map((c) => c.name).join('、')}`)
      else ok('按钮不伸出卡片、不折行，标题不硬截')
      if (phone) {
        const low = Math.min(...cards.flatMap((c) => c.btns.map((b) => b.h)))
        if (low < 44) bad(at, `手机上卡片按钮高 ${low} < 44`); else ok(`手机上卡片按钮高 ${low} ≥ 44`)
      }

      // ---- 搜索结果同样能直接用；键盘能到 ----
      await page.locator('.insp-search input').fill(NEEDS); await page.waitForTimeout(300)
      const found = await page.evaluate(measure)
      if (found.length !== 1 || !found[0].btns.some((b) => b.primary)) bad(at, `搜「${NEEDS}」的结果里没有「直接用」（${found.length} 张）`)
      else ok('搜索结果的卡片有「直接用」')
      await shot('search')
      await page.locator('.insp-search input').focus()
      let reached = false
      for (let i = 0; i < 4 && !reached; i++) { await page.keyboard.press('Tab'); reached = await page.evaluate(() => !!document.activeElement?.matches('.insp-card-actions .btn.primary')) }
      if (!reached) bad(at, 'Tab 走不到「直接用」'); else ok('Tab 能走到「直接用」')

      // ---- 点卡片其余区域仍进详情，详情也是这一对按钮 ----
      await page.locator('.insp-card-intro').first().click(); await page.waitForTimeout(700)
      if (!(await hash()).includes('i=')) bad(at, '点卡片其余区域没进详情')
      else {
        // 加过的灵感详情多一个幽灵「移除」（a5c6dc059），主操作仍是「直接用」「看演示」一对，不把「移除」算进去
        const acts = (await page.locator('.insp-detail-actions .btn').allTextContents()).map((x) => x.trim()).filter((x) => x !== '移除' && x !== 'Remove')
        if (acts.length !== 2) bad(at, `详情页按钮不是「直接用」「看演示」一对：${acts.join(' / ')}`); else ok('点卡片其余区域进详情，详情里也是这一对按钮')
        const need = await page.locator('.insp-detail-need').count()
        if (!need) bad(at, `mock 的「${NEEDS}」详情没有「需要：…」，下面验不了“不拦”`)
        await shot('detail')
      }
      await page.goBack(); await page.locator('.insp-card').first().waitFor(); await page.waitForTimeout(400)

      // ---- 直接用：需要材料 / 授权的条目也不拦、不弹确认，加载态 → 新旁聊并已发出第一条 ----
      await page.locator('.insp-search input').fill(NEEDS); await page.waitForTimeout(300)
      await page.evaluate(() => {
        window.__busySeen = false
        new MutationObserver(() => { if (document.querySelector('.insp-card-actions .btn[aria-busy="true"] .spin')) window.__busySeen = true }).observe(document.body, { subtree: true, childList: true, attributes: true, attributeFilter: ['aria-busy'] })
      })
      const use = page.locator('.insp-card-actions .btn.primary').first()
      await use.focus(); await page.keyboard.press('Enter') // 键盘触发
      const busySeen = await page.evaluate(() => window.__busySeen)
      await page.waitForFunction(() => /^#\/chat\?s=/.test(location.hash), null, { timeout: 5000 }).catch(() => {})
      const h1 = await hash()
      if (!h1.startsWith('#/chat?s=')) bad(at, `点「直接用」没到旁聊（停在 ${h1}）`)
      else {
        if (await page.locator('.dialog, [role=dialog], [role=alertdialog]').count()) bad(at, '点「直接用」弹了确认框')
        await page.waitForFunction(() => /^#\/chat\?s=(?!new$)/.test(location.hash), null, { timeout: 5000 }).catch(() => {})
        const h2 = await hash()
        if (h2 === '#/chat?s=new') bad(at, '第一条没发出去：还停在草稿页'); else ok('点「直接用」直接到新旁聊（没进详情、没弹确认）')
        const p = sent[sent.length - 1]
        if (!p || p.side !== true || !Array.isArray(p.inspiration_ids) || p.inspiration_ids.length !== 1 || !String(p.text).includes(NEEDS)) bad(at, `chat.stream 参数不对：${JSON.stringify(p)}`)
        else ok(`第一条已发出：side + inspiration_ids=${JSON.stringify(p.inspiration_ids)}`)
        if (!busySeen) bad(at, '点「直接用」后按钮没进入加载态'); else ok('按钮先进入加载态')
        const mine = await page.locator('.thread, #page').first().textContent()
        if (!mine.includes(NEEDS)) bad(at, '旁聊里没看到替用户发出的第一条')
        await page.waitForTimeout(2600) // mock 首字延迟 1.5s：等 Familiar 开始回
        await shot('started')
        await page.goBack(); await page.waitForTimeout(500)
        if (!(await hash()).startsWith('#/inspiration')) bad(at, `从旁聊返回没回到灵感页（${await hash()}）`); else ok('返回回到灵感页')
      }
      if (errors.length) bad(at, `运行时异常：${[...new Set(errors)].join(' | ').slice(0, 200)}`)
    } catch (e) { bad(at, `走不下去：${e.message.split('\n')[0]}`); await shot('fail').catch(() => {}) }
    finally { await ctx.close() }
  }
} finally { await browser.close() }

console.log(`灵感「直接用」：${shots} 张图，失败 ${fails.length} 项`)
if (fails.length) console.log(fails.map((f) => `- ${f}`).join('\n'))
if (check && fails.length) process.exit(1)
