// 桌面宽屏适配截图：审批卡在 1280×800 / 1440×900（鼠标）和 390×844（触屏）下的样子，--audit 再把主要页面按桌面宽度各截一张。只连本机 mock。
// 用法：PW=/path/to/playwright-core node web/mock/desktop-shot.mjs <输出目录> [--audit] [--check]
// 浏览器版本与 playwright-core 不配套时用 CHROME=<chrome-headless-shell 路径> 指定。
// 需要：已 npm run build，mock 以 MOCK_APPROVAL=1 启动在 MOCK_URL（默认 http://127.0.0.1:18913/）；口令 MOCK_PASS 默认 muse。
// --check：断言桌面卡宽不超过气泡、主按钮同一行靠右、放权按钮可见；手机卡仍是两列等宽主按钮 + 整行放权按钮。
// 桌面结构（每次都截，--check 时断言；桌面 = 鼠标 + 宽度，同 lib/hover.ts DESKTOP_Q）：
//   设置：桌面左右分栏（左分类常驻、当前项高亮）、页头标题居左、第一层不画返回键、深一层保留返回键；手机仍是根页列表 + 圆形返回 + 居中标题
//   聊天顶栏：桌面一行工具栏（左小头像 + 会话名 / 状态，右工具 + ⋯，旁聊标题进顶栏、不再另起标题行）；手机仍是居中大头像 + 胶囊
//   卡片：一键选项按文字宽度换行，手机触控区至少 44px，点子卡底部按钮仍占整行
//   告知三行（并在称呼引导页底部，要 MOCK_NAMING_URL 指向 MOCK_NAMING=1 的 mock，不设就不截）：桌面主按钮按文字宽、靠左；手机仍整行
import { createRequire } from 'node:module'
import fs from 'node:fs'
import path from 'node:path'
import assert from 'node:assert/strict'

const { chromium } = createRequire(import.meta.url)(process.env.PW || 'playwright-core')
const out = process.argv[2] || 'web/screenshots/desktop-ui'
const audit = process.argv.includes('--audit'), check = process.argv.includes('--check')
const base = process.env.MOCK_URL || 'http://127.0.0.1:18913/'
const namingBase = process.env.MOCK_NAMING_URL || ''
for (const u of [base, namingBase].filter(Boolean)) assert(['127.0.0.1', 'localhost'].includes(new URL(u).hostname), '只能使用本机 mock')
fs.mkdirSync(out, { recursive: true })
const VPS = [['w1280', { viewport: { width: 1280, height: 800 } }], ['w1440', { viewport: { width: 1440, height: 900 } }],
  ['m390', { viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true, deviceScaleFactor: 2 }]]
const PAGES = ['#/feed', '#/goals', '#/artifacts', '#/ideas', '#/search', '#/diaries', '#/browser', '#/memory', '#/trash', '#/archived',
  '#/settings', '#/settings?p=permissions', '#/settings?p=model', '#/settings?p=notifications', '#/settings?p=appearance', '#/settings?p=devices',
  '#/settings?p=connectors', '#/settings?p=about', '#/settings?p=data-controls', '#/settings?p=app-lock', '#/settings?p=proactive', '#/settings?p=bots', '#/settings?p=own-machine']
const shot = async (page, name, vp) => { await page.screenshot({ path: path.join(out, `${name}__${vp}.png`) }); shots++ }
const box = (page, sel) => page.evaluate((sel) => [...document.querySelectorAll(sel)].map((e) => {
  const r = e.getBoundingClientRect(), cs = getComputedStyle(e)
  return { left: r.left, right: r.right, top: r.top, bottom: r.bottom, width: r.width, height: r.height, align: cs.textAlign, text: e.textContent.trim(), current: e.getAttribute('aria-current') }
}), sel)
const one = async (page, sel) => (await box(page, sel))[0]
const near = (a, b, d = 2) => Math.abs(a - b) <= d

async function structural(page, vp, ctx) {
  const desk = vp.startsWith('w')
  const open = async (h, wait) => { await page.goto(new URL(h, base).href); await page.locator(wait).first().waitFor(); await page.waitForTimeout(600) }
  // 设置
  await open('#/settings', '.set-account'); await shot(page, 'settings-root', vp)
  const root = { nav: await one(page, '.set-nav'), main: await one(page, '.main') }
  await open('#/settings?p=permissions', '.cn-head h1'); await shot(page, 'settings-sub', vp)
  const sub = { nav: await one(page, '.set-nav'), cur: await box(page, '.set-nav-row[aria-current=page]'), pane: await one(page, '.set-pane'), h1: await one(page, '.cn-head h1'), back: await one(page, '.cn-head .set-back'), main: await one(page, '.main') }
  await open('#/settings?p=share', '.cn-head h1'); await shot(page, 'settings-deep', vp)
  const deep = { cur: await box(page, '.set-nav-row[aria-current=page]'), back: await one(page, '.cn-head .set-back'), h1: await one(page, '.cn-head h1') }
  if (check) {
    if (desk) {
      assert(root.nav && root.nav.width >= 180 && root.nav.left >= root.main.left, '桌面设置根页没有左侧分类列表')
      assert(sub.nav && sub.nav.right <= sub.pane.left + 1, '桌面设置没有左右分栏')
      assert.deepEqual(sub.cur.map((x) => x.text), ['权限'], '左侧分类没有高亮当前项')
      assert(sub.h1.align === 'left' && sub.h1.left - sub.pane.left < 80, `桌面设置标题没有居左：${sub.h1.align} ${sub.h1.left - sub.pane.left}`)
      assert(sub.back.width === 0, '分栏第一层仍画了返回键')
      assert(deep.back.width > 0 && deep.back.width <= 32 && deep.back.right <= deep.h1.left, '深一层没有保留居左的返回键')
      assert.deepEqual(deep.cur.map((x) => x.text), ['模型'], '分享算力没有挂在「模型」下')
    } else {
      assert(!root.nav && !sub.nav, '手机设置出现了分栏')
      assert(sub.h1.align === 'center' && sub.back.width >= 40, '手机设置页头变了（应为圆形返回 + 居中标题）')
    }
  }
  // 聊天顶栏：主要聊天、旁聊
  await open('#/chat', '.topbar'); await shot(page, 'chat-main', vp)
  const main = { bar: await one(page, '.topbar'), av: await one(page, '.topbar .tb-avatar'), head: await one(page, '.topbar .tb-head'), who: await one(page, '.topbar .tb-who'), menu: (await box(page, '.topbar .tb-right button')).at(-1), main: await one(page, '.main') }
  await open('#/chat?s=ses_side1', '.thread .bubble'); await shot(page, 'chat-side', vp)
  const side = { h1: await one(page, '.topbar h1'), row: await one(page, '.side-title-row'), info: await one(page, '.topbar .comm-info'), bar: await one(page, '.topbar'), main: await one(page, '.main') }
  if (check) {
    if (desk) {
      assert(main.bar.height <= 56 && main.av.width >= 40 && main.av.width <= main.bar.height, `桌面顶栏或人偶尺寸异常：高 ${main.bar.height}、头像 ${main.av.width}`)
      assert(main.head && main.head.left - main.main.left < 72 && main.head.text.includes('Familiar'), '桌面顶栏标题没有放在左侧')
      assert(main.menu && main.main.right - main.menu.right < 24, '桌面顶栏右侧没有工具栏按钮')
      assert(side.h1?.text === '比较两款降噪耳机' && !side.row, '旁聊标题没有进桌面顶栏')
      assert(side.info && side.info.right <= side.main.right, '旁聊信息按钮没有进顶栏工具槽')
    } else {
      assert(main.av.width >= 56 && near(main.who.left + main.who.width / 2, main.main.left + main.main.width / 2, 2), '手机顶栏不再是居中大头像')
      assert(side.row && !side.h1, '手机旁聊标题行变了')
    }
  }
  // 卡片：一键选项、点子卡 / 简报卡底部按钮
  await open('#/chat?s=ses_report', '.composer textarea')
  // mock 状态在三个视口间共用：按数量等新的一组出来，不认上一轮留下的卡
  const say = async (text, wait) => {
    const n = await page.locator(wait).count(), t = page.locator('.composer textarea').first()
    await t.fill(text); await t.press('Enter')
    await page.waitForFunction(([s, n]) => document.querySelectorAll(s).length > n, [wait, n], { timeout: 15000 }); await page.waitForTimeout(800)
  }
  await say('选项', '.options .opt:not(:disabled)')
  const opts = page.locator('.options').last(); await opts.scrollIntoViewIfNeeded(); await opts.screenshot({ path: path.join(out, `cards-options__${vp}.png`) }); shots++
  const o = await page.evaluate(() => {
    const g = [...document.querySelectorAll('.options')].at(-1), r = (e) => { const b = e.getBoundingClientRect(); return { left: b.left, top: b.top, width: b.width, height: b.height } }
    return { group: r(g), opts: [...g.querySelectorAll('.opt')].map(r) }
  })
  await say('卡片', '.pcard.idea-card .pc-action')
  const idea = page.locator('.pcard.idea-card').last(); await idea.scrollIntoViewIfNeeded(); await page.waitForTimeout(300)
  await idea.screenshot({ path: path.join(out, `cards-idea__${vp}.png`) }); shots++
  await shot(page, 'cards-chat', vp)
  const ic = { card: (await box(page, '.pcard.idea-card')).at(-1), acts: (await box(page, '.pcard.idea-card .pc-action')).slice(-2) }
  if (check) {
    const last3 = o.opts
    if (desk) {
      assert(last3.every((b) => b.width < o.group.width * 0.7 && b.height <= 34), '桌面一键选项仍是整行大按钮')
      assert(near(last3[0].left, o.group.left, 1) && near(last3[0].top, last3[1].top, 1), '桌面一键选项没有靠左成行')
      assert(ic.acts.every((b) => b.width < ic.card.width - 60 && b.height <= 34), '桌面卡片按钮仍是整行大按钮')
      assert(ic.acts[0].left - ic.card.left < 24, '桌面卡片按钮没有靠左')
    } else {
      assert(last3.every((b) => b.height >= 44 && b.width >= 44 && b.left >= o.group.left - 1 &&
        b.left + b.width <= o.group.left + o.group.width + 1), '手机快捷回复触控区太小或超出可用宽度')
      assert(last3.some((b, i) => i > 0 && near(last3[i - 1].top, b.top) &&
        last3[i - 1].left + last3[i - 1].width <= b.left), '短选项未能并排显示')
      assert(ic.acts.every((b) => b.width > ic.card.width - 40 && b.height >= 44), '手机卡片按钮不再整行')
    }
  }
}

async function disclosure(vp, opts) {
  if (!namingBase) return
  const ctx = await browser.newContext({ ...opts, colorScheme: 'dark' })
  try {
    const login = await ctx.request.post(new URL('/v1/auth/login', namingBase).href, { data: { passphrase: process.env.MOCK_PASS ?? 'muse' } })
    assert.equal(login.status(), 200, '称呼引导 mock 登录失败')
    const session = { ...await login.json(), base: namingBase.replace(/\/$/, ''), node_id: 'desktop-qa', saved_at: Date.now() }
    await ctx.addInitScript((session) => { localStorage.setItem('pam.theme', 'dark'); localStorage.setItem('pam.session', JSON.stringify(session)) }, session)
    const page = await ctx.newPage()
    await page.goto(namingBase); await page.locator('.naming .nm-scroll').waitFor(); await page.waitForTimeout(500)
    await shot(page, 'disclosure', vp)
    if (check) {
      const b = await one(page, '.first-run-foot button'), list = await one(page, '.nm-scroll'), m = await one(page, '.first-run.naming')
      if (vp.startsWith('w')) assert(b.width < 240 && b.height <= 40 && near(b.left, list.left, 2), `桌面告知页按钮仍整行：${b.width}×${b.height}`)
      else assert(b.width >= list.width - 2 && b.width > m.width - 60, '手机告知页按钮不再整行')
    }
  } finally { await ctx.close() }
}

const browser = await chromium.launch(process.env.CHROME ? { executablePath: process.env.CHROME } : {})
let shots = 0
try {
  for (const [vp, opts] of VPS) {
    const ctx = await browser.newContext({ ...opts, colorScheme: 'dark' })
    try {
      const login = await ctx.request.post(new URL('/v1/auth/login', base).href, { data: { passphrase: process.env.MOCK_PASS ?? 'muse' } })
      assert.equal(login.status(), 200, 'mock 登录失败')
      const session = { ...await login.json(), base: base.replace(/\/$/, ''), node_id: 'desktop-qa', saved_at: Date.now() }
      await ctx.addInitScript(({ session }) => {
        localStorage.setItem('pam.theme', 'dark'); localStorage.setItem('pam.disclosure_v1', '1'); localStorage.setItem('pam.session', JSON.stringify(session))
      }, { session })
      const page = await ctx.newPage()
      const errors = []
      page.on('pageerror', (e) => errors.push(e.message))
      await page.goto(new URL('#/chat', base).href)
      const card = page.locator('section.approval').first()
      await card.waitFor(); await page.waitForTimeout(400)
      await card.scrollIntoViewIfNeeded().catch(async () => { await card.waitFor(); await card.scrollIntoViewIfNeeded() })
      await page.waitForTimeout(600)
      await card.screenshot({ path: path.join(out, `approval-card__${vp}.png`) }); shots++
      await page.screenshot({ path: path.join(out, `approval-chat__${vp}.png`) }); shots++
      if (check) {
        const m = await card.evaluate((el) => {
          const r = (s) => [...el.querySelectorAll(s)].map((x) => x.getBoundingClientRect())
          const bubble = document.querySelector('.msg.assistant .bubble-wrap')?.getBoundingClientRect()
          const col = el.parentElement.getBoundingClientRect()
          return { card: el.getBoundingClientRect(), col, bubble, acts: r('.acts .btn'), grants: r('.ap-grants .btn'), more: r('.ap-more button') }
        })
        assert.equal(m.grants.length, 2, '放权按钮没显示')
        assert(m.grants.every((g) => g.width > 0 && g.height > 0), '放权按钮不可见')
        if (vp.startsWith('w')) {
          assert(m.card.width <= 546, `桌面审批卡过宽：${m.card.width}`)
          assert(Math.abs(m.acts[0].top - m.acts[1].top) < 1, '拒绝 / 这次允许 不在同一行')
          assert(m.card.right - m.acts[1].right < 24 && m.acts[1].left > m.acts[0].right, '主按钮没有靠右并排')
          assert(m.acts.every((b) => b.height <= 34 && b.width < 160), '桌面主按钮仍是触屏尺寸')
          assert(m.grants.every((g) => g.height <= 32), '放权按钮仍是整行大按钮')
        } else {
          assert(Math.abs(m.acts[0].width - m.acts[1].width) < 1 && m.acts[0].height >= 36, '手机主按钮变了')
          assert(m.grants.every((g) => Math.abs(g.width - m.grants[0].width) < 1 && g.width > m.card.width - 40), '手机放权按钮不再整行')
        }
      }
      await structural(page, vp, ctx)
      if (audit) {
        // 聊天里的各类卡片：mock 输入「卡片」会推一组 presentation
        await page.goto(new URL('#/chat?s=ses_side1', base).href)
        const box = page.locator('.composer textarea').first()
        await box.waitFor(); await box.fill('卡片'); await box.press('Enter')
        await page.waitForTimeout(3500)
        await page.screenshot({ path: path.join(out, `audit-cards__${vp}.png`), fullPage: true }); shots++
        for (const h of PAGES) {
          await page.goto(new URL(h, base).href); await page.waitForTimeout(900)
          await page.screenshot({ path: path.join(out, `audit-${h.replace(/[#/?=]+/g, '_').replace(/^_|_$/g, '')}__${vp}.png`) }); shots++
        }
      }
      assert.deepEqual(errors, [], '页面出现运行时异常')
    } finally { await ctx.close() }
    await disclosure(vp, opts)
  }
  console.log(`PASS: ${shots} screenshots${check ? '; approval card + settings / chat top bar / card buttons / disclosure desktop-vs-mobile layout checked' : ''}`)
} finally { await browser.close() }
