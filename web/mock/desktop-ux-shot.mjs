// 桌面版式层与键盘交互（Mac 第四轮 MC3–MC7、MC13、MC14）：版式网格、页头、Esc / ⌘[ 返回、⌘K 命令面板、选中唯一、⌘A 只选正文。只连本机 mock。
// 用法：PW=/path/to/playwright-core [CHROME=<完整 Chromium>] MOCK_URL=http://127.0.0.1:18931/ node web/mock/desktop-ux-shot.mjs <输出目录> [--check]
// 需要：已 npm run build，mock 以 MOCK_APPROVAL=1 启动在 MOCK_URL；口令 MOCK_PASS 默认 muse。web/test/visual_all.sh 会一起跑。
// 每个宽度（1200 / 1440，深色）断言：
//   网格  同一版式的标题左缘与内容列宽一致，一级设置页使用主区标准边距，设置目录整行可点
//   页头  非聊天页没有形象和「Familiar」；设置子页滚到底返回键仍在页头（吸顶）
//   返回  设置子页 Esc 回设置、⌘[ 回上一级（设备详情 → 设备列表）；输入框里按 Esc 不跳页
//   ⌘K    居中浮层（不换页），选中只有一行（方向键、鼠标交替也只有一行有底色），结果里没有 HTML 标签，Esc 收起、焦点回原处、再按 ⌘K 接着上次的词
//   选择  侧栏 / 按钮不可选；⌘A 只选光标所在的那条消息
import { createRequire } from 'node:module'
import fs from 'node:fs'
import path from 'node:path'
import assert from 'node:assert/strict'

const { chromium } = createRequire(import.meta.url)(process.env.PW || 'playwright-core')
const out = process.argv.slice(2).find((a) => !a.startsWith('--')) || 'web/screenshots/desktop-ux'
const check = process.argv.includes('--check')
const base = process.env.MOCK_URL || 'http://127.0.0.1:18931/'
assert(['127.0.0.1', 'localhost'].includes(new URL(base).hostname), '只能使用本机 mock')
fs.mkdirSync(out, { recursive: true })
const VPS = [['w1200', { width: 1200, height: 800 }], ['w1440', { width: 1440, height: 900 }]]
const LAYOUT = {
  list: ['#/feed', '#/goals', '#/artifacts', '#/inspiration', '#/trash', '#/archived'],
  detail: ['#/goals?g=g1', '#/ideas?i=i1', '#/search?q=跑步'],
  settings: ['#/settings?p=permissions', '#/settings?p=appearance', '#/settings?p=about', '#/settings?p=devices', '#/settings?p=connectors', '#/settings?p=report-issue'],
}
const MAX = { list: 960, detail: 720 }
const fails = []
let shots = 0
const bad = (vp, msg) => { fails.push(`${vp}：${msg}`); console.log(`  ✗ ${msg}`) }
const ok = (msg) => console.log(`  ✓ ${msg}`)
const near = (a, b, d = 2) => Math.abs(a - b) <= d

const r = await fetch(new URL('/v1/auth/login', base), { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ passphrase: process.env.MOCK_PASS ?? 'muse' }) })
assert.equal(r.status, 200, 'mock 登录失败')
const login = await r.json()
const browser = await chromium.launch(process.env.CHROME ? { executablePath: process.env.CHROME } : {})
const mod = 'Meta' // 页面只认 metaKey || ctrlKey；Meta 在 Linux 上同样派发 metaKey

/** 测量内容列、吸顶标题及设置目录的点击区域。 */
const measure = () => {
  const page = document.getElementById('page'), pr = page.getBoundingClientRect(), root = page.querySelector('.page-anim')
  const pane = root.querySelector('.set-pane[data-top]')
  const queue = [...root.children]
  let col = pane?.querySelector(':scope > .page-inner')
  while (!col && queue.length) { const e = queue.shift(); const cs = getComputedStyle(e); if (cs.maxWidth !== 'none' && e.getBoundingClientRect().width > 0) { col = e; break } queue.push(...e.children) }
  const h = [...page.querySelectorAll('h1, .t-page-title, .as-field')].find((e) => e.getBoundingClientRect().width > 0)
  if (!col || !h) return null
  const head = [...root.querySelectorAll('*')].find((e) => getComputedStyle(e).position === 'sticky' && e.getBoundingClientRect().width > 0) || h
  const cs = getComputedStyle(col), cr = col.getBoundingClientRect()
  const dir = document.querySelector('.sb-set-dir')
  let settings
  if (pane && dir) {
    const box = pane.getBoundingClientRect(), style = getComputedStyle(dir)
    const target = dir.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight)
    const rows = [...dir.querySelectorAll('.sb-row')]
    settings = {
      left: cr.left - box.left, right: box.right - cr.right, gutter: parseFloat(cs.getPropertyValue('--ui-gutter')),
      fullRows: rows.length > 0 && rows.every(row => Math.abs(row.getBoundingClientRect().width - target) < 1),
    }
  }
  // 设置页初次打开时标题有标准上边距，滚动后的吸顶位置另测。
  const inset = pane ? parseFloat(cs.getPropertyValue('--ui-page-top')) : 0
  return { left: Math.round(cr.left + parseFloat(cs.paddingLeft) - pr.left), top: Math.round(head.getBoundingClientRect().top - pr.top - inset),
    width: Math.round(cr.width - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight)), layout: root.getAttribute('data-layout'), settings }
}

for (const [vp, viewport] of VPS) {
  console.log(`== ${vp}`)
  const ctx = await browser.newContext({ viewport, colorScheme: 'dark' })
  const session = { ...login, base: base.replace(/\/$/, ''), node_id: `desktop-ux-${vp}`, saved_at: Date.now() }
  await ctx.addInitScript(({ session }) => {
    if (sessionStorage.getItem('dux')) return
    sessionStorage.setItem('dux', '1')
    localStorage.setItem('pam.theme', 'dark'); localStorage.setItem('pam.disclosure_v1', '1'); localStorage.setItem('pam.naming_asked', '1')
    localStorage.setItem('pam.session', JSON.stringify(session))
  }, { session })
  const page = await ctx.newPage()
  const shot = async (n) => { await page.waitForTimeout(250); await page.screenshot({ path: path.join(out, `${n}__${vp}.png`) }); shots++ }
  const open = async (h) => { await page.goto(new URL(h, base).href); await page.locator('.page-anim').first().waitFor(); await page.waitForTimeout(900) }
  const hash = () => page.evaluate(() => location.hash)
  await open('#/chat'); await page.locator('.composer').first().waitFor()

  // ---- 网格：同版式同左缘、同宽，标题同高 ----
  const tops = new Set()
  for (const [kind, hs] of Object.entries(LAYOUT)) {
    const ms = []
    for (const h of hs) {
      await open(h)
      const m = await page.evaluate(measure)
      if (!m) { bad(vp, `${h} 没找到标题或内容列`); continue }
      if (m.layout !== kind) bad(vp, `${h} 版式是 ${m.layout}，应为 ${kind}`)
      if (kind === 'settings') {
        const s = m.settings
        if (!s) bad(vp, `${h} 缺少一级设置页或目录`)
        else {
          if (!near(s.left, s.gutter) || !near(s.right, s.gutter)) bad(vp, `${h} 左右边距 ${s.left}/${s.right}，应为 ${s.gutter}`)
          if (!s.fullRows) bad(vp, `${h} 设置目录未整行可点`)
        }
      }
      ms.push([h, m]); tops.add(m.top)
    }
    const [h0, m0] = ms[0] ?? []
    for (const [h, m] of ms.slice(1)) {
      if (!near(m.left, m0.left)) bad(vp, `${kind}：${h} 标题左缘 ${m.left}，${h0} 是 ${m0.left}`)
      if (!near(m.width, m0.width, 4)) bad(vp, `${kind}：${h} 内容列宽 ${m.width}，${h0} 是 ${m0.width}`)
    }
    if (m0 && kind in MAX && m0.width > MAX[kind] + 2) bad(vp, `${kind} 内容列 ${m0.width} 超过 ${MAX[kind]}`)
    if (m0) ok(`${kind}：${ms.length} 页标题左缘 ${m0.left}、内容列 ${m0.width}`)
  }
  if ([...tops].some((t) => !near(t, 0, 2))) bad(vp, `各页页头不都在顶上：${[...tops].join(' / ')}`); else ok('各页页头都在同一高度')

  // ---- 页头：非聊天页无形象；聊天有 ----
  for (const h of ['#/feed', '#/goals', '#/artifacts']) {
    await open(h)
    const has = await page.evaluate(() => [...document.querySelectorAll('.tb-avatar, .tb-pill')].some((e) => e.getBoundingClientRect().width > 0))
    if (has) bad(vp, `${h} 页头还挂着 Familiar 形象`)
  }
  await open('#/chat')
  if (!await page.locator('.topbar .tb-avatar').count()) bad(vp, '聊天页工具栏没有形象')
  await open('#/feed'); await shot('feed')
  await open('#/goals'); await shot('goals')
  ok('非聊天页页头无形象')

  // ---- 吸顶页头 ----
  await open('#/settings?p=permissions')
  await page.evaluate(() => { const p = document.getElementById('page'); p.scrollTop = p.scrollHeight })
  await page.waitForTimeout(300)
  const backTop = await page.evaluate(() => { const b = [...document.querySelectorAll('#page .cn-head')][0]; const r = b?.getBoundingClientRect(); return r ? Math.round(r.top - document.getElementById('page').getBoundingClientRect().top) : null })
  if (backTop == null || backTop < -1 || backTop > 4) bad(vp, `权限页滚到底后页头不在顶上（top=${backTop}）`); else ok('设置子页页头吸顶')
  await shot('perm-bottom')

  // ---- Esc / ⌘[ 返回 ----
  await open('#/settings?p=permissions'); await page.mouse.click(viewport.width - 40, viewport.height - 40)
  await page.keyboard.press('Escape'); await page.waitForTimeout(500)
  if ((await hash()) !== '#/settings') bad(vp, `权限页按 Esc 没回设置（${await hash()}）`); else ok('Esc 返回设置')
  await open('#/settings?p=devices&d=pixel-9'); await page.mouse.click(viewport.width - 40, viewport.height - 40)
  await page.keyboard.press(`${mod}+BracketLeft`); await page.waitForTimeout(500)
  if (!(await hash()).includes('p=devices') || (await hash()).includes('d=')) bad(vp, `设备详情按 ⌘[ 没回设备列表（${await hash()}）`); else ok('⌘[ 返回上一级')
  await open('#/goals?g=g1'); await page.mouse.click(viewport.width - 40, viewport.height - 40)
  await page.keyboard.press('Escape'); await page.waitForTimeout(500)
  if ((await hash()).includes('g=')) bad(vp, `目标详情按 Esc 没返回（${await hash()}）`); else ok('目标详情 Esc 返回')
  await open('#/settings?p=connectors')
  const field = page.locator('#page input').first()
  if (await field.count()) {
    await field.focus(); await page.keyboard.press('Escape'); await page.waitForTimeout(400)
    if (!(await hash()).includes('p=connectors')) bad(vp, '输入框里按 Esc 跳走了页面')
  }

  // ---- ⌘K 面板 ----
  await open('#/feed')
  await page.mouse.click(viewport.width - 40, 200)
  await page.keyboard.press(`${mod}+k`); await page.waitForTimeout(500)
  const pal = page.locator('.cmdk')
  if (!await pal.count()) bad(vp, '⌘K 没打开命令面板')
  else {
    if ((await hash()) !== '#/feed') bad(vp, `⌘K 换了页（${await hash()}）`)
    const b = await pal.boundingBox()
    if (!near(b.x + b.width / 2, viewport.width / 2, 2)) bad(vp, `命令面板没居中：中心 ${Math.round(b.x + b.width / 2)}，窗口中线 ${viewport.width / 2}`)
    if (b.width > 660 || b.y > viewport.height * 0.3) bad(vp, `命令面板不像浮层：宽 ${b.width}、顶 ${b.y}`)
    if (!await page.evaluate(() => document.activeElement?.matches('.cmdk input'))) bad(vp, '⌘K 后焦点不在面板输入框')
    await page.keyboard.type('跑步'); await page.waitForTimeout(1200)
    await shot('cmdk')
    const lit = () => page.evaluate(() => {
      const rows = [...document.querySelectorAll('.cmdk [role=option]')]
      const bg = rows.filter((e) => { const c = getComputedStyle(e).backgroundColor; return c && c !== 'rgba(0, 0, 0, 0)' && c !== 'transparent' })
      return { n: rows.length, selected: rows.filter((e) => e.getAttribute('aria-selected') === 'true').map((e) => e.id), lit: bg.map((e) => e.id) }
    })
    let s = await lit()
    if (s.n < 2) bad(vp, `「跑步」结果只有 ${s.n} 条，测不了选中`)
    else {
      if (s.selected.length !== 1 || s.selected[0] !== 'as-opt-0') bad(vp, `结果出来后应先选中第一条：${JSON.stringify(s)}`)
      const third = page.locator('.cmdk [role=option]').nth(2 % s.n)
      const tb = await third.boundingBox(); await page.mouse.move(tb.x + 40, tb.y + tb.height / 2); await page.waitForTimeout(200)
      s = await lit()
      if (s.selected.length !== 1 || s.lit.length !== 1 || s.lit[0] !== s.selected[0]) bad(vp, `鼠标移上去后高亮不唯一：${JSON.stringify(s)}`)
      await page.keyboard.press('ArrowUp'); await page.waitForTimeout(200)
      s = await lit()
      if (s.selected.length !== 1 || s.lit.length !== 1 || s.lit[0] !== s.selected[0]) bad(vp, `鼠标停在一行上再按 ↑，出现两处高亮：${JSON.stringify(s)}`)
      else ok(`⌘K 选中唯一（${s.n} 条结果）`)
      await shot('cmdk-keys')
    }
    const html = await page.evaluate(() => [...document.querySelectorAll('.cmdk [role=option]')].map((e) => e.textContent).filter((x) => /<\/?[a-z][a-z0-9]*[\s>]/i.test(x)))
    if (html.length) bad(vp, `⌘K 结果露出 HTML 源码：${html[0].slice(0, 60)}`); else ok('⌘K 结果没有 HTML 标签')
    await page.keyboard.press('Escape'); await page.waitForTimeout(400)
    if (await pal.count()) bad(vp, 'Esc 关不掉命令面板')
    if ((await hash()) !== '#/feed') bad(vp, `关面板时换了页（${await hash()}）`)
    await page.keyboard.press(`${mod}+k`); await page.waitForTimeout(500)
    const again = await page.evaluate(() => { const i = document.querySelector('.cmdk input'); return i ? { v: i.value, all: i.selectionStart === 0 && i.selectionEnd === i.value.length } : null })
    if (!again || again.v !== '跑步' || !again.all) bad(vp, `再按 ⌘K 没接着上次的词并全选：${JSON.stringify(again)}`); else ok('⌘K 再开接着上次的词')
    await page.keyboard.press('Enter'); await page.waitForTimeout(800)
    if (await pal.count()) bad(vp, '回车打开结果后面板没收起')
    else if ((await hash()) === '#/feed') bad(vp, '回车没打开选中的结果')
    else ok(`回车打开结果（${await hash()}）`)
  }

  // ---- 选择 ----
  await open('#/chat'); await page.locator('.thread .bubble').first().waitFor()
  const us = await page.evaluate(() => ({ side: getComputedStyle(document.querySelector('.sidebar .sb-row')).userSelect, bubble: getComputedStyle(document.querySelector('.thread .bubble')).userSelect }))
  if (us.side !== 'none') bad(vp, `侧栏文字可选（user-select: ${us.side}）`)
  if (us.bubble === 'none') bad(vp, '消息正文不可选')
  const bubble = page.locator('.thread .msg.assistant .bubble:not(.card-host)').last()
  await bubble.click({ position: { x: 12, y: 10 } })
  await page.keyboard.press(`${mod}+a`); await page.waitForTimeout(200)
  const sel = await page.evaluate(() => {
    const s = getSelection(), b = [...document.querySelectorAll('.thread .msg.assistant .bubble:not(.card-host)')].pop()
    const r = s.rangeCount ? s.getRangeAt(0) : null
    return { n: s.toString().trim().length, inside: !!r && b.contains(r.startContainer) && b.contains(r.endContainer), whole: !!r && r.toString().trim().length >= b.innerText.trim().length - 2 }
  })
  if (!sel.inside || !sel.whole) bad(vp, `⌘A 选中的不是这条消息：${JSON.stringify(sel)}`); else ok('⌘A 只选当前消息')
  await page.mouse.click(viewport.width / 2, 30)
  await page.keyboard.press(`${mod}+a`); await page.waitForTimeout(200)
  const none = await page.evaluate(() => getSelection().toString().trim().length)
  if (none > 0) bad(vp, `在空白处 ⌘A 选中了 ${none} 字`)
  await shot('select')
  await ctx.close()
}
await browser.close()
console.log(`桌面版式与键盘：${shots} 张图，失败 ${fails.length} 项`)
fs.writeFileSync(path.join(out, 'report.txt'), fails.length ? fails.join('\n') + '\n' : '全部通过\n')
if (check && fails.length) process.exit(1)
