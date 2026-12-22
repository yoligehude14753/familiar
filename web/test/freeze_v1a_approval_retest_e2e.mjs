// 干什么：V1a 复测——「已结束的审批卡能删、待批的不能删」这条**行为**在新 UI（统一卡片外壳 CardFrame）下还成不成立。
// 为什么单独写：仓库既有的 web/test/approval_delete_e2e.mjs 断言的是 `.apr-del`，这个类在 RC 0d63539b 的
//   web/src 里已经不存在（删除入口搬进统一外壳右上角 `…` 的菜单，lib/cardMenu.ts:115 / components/CardFrame.tsx:70-75），
//   所以那条脚本现在一进页面就停在「apr_e2e_void 应有删除入口 0 !== 1」。这里按新选择器把同一批断言重跑一遍，
//   用来判断是「产品回归」还是「脚本过期」。
// 怎么跑：node web/test/freeze_v1a_approval_retest_e2e.mjs <Core 地址> <Core 数据目录> <输出目录>（回环、临时 Core、真模型）
import { createRequire } from 'node:module'
import { execFileSync } from 'node:child_process'
import fs from 'node:fs'
import assert from 'node:assert/strict'

const { chromium } = createRequire(import.meta.url)(process.env.PW || 'playwright-core')
const [url, home, out] = process.argv.slice(2)
assert(url && home && out, '用法：node freeze_v1a_approval_retest_e2e.mjs <Core 地址> <Core 数据目录> <输出目录>')
assert(['127.0.0.1', 'localhost'].includes(new URL(url).hostname), '只能连回环地址的临时 Core')
fs.mkdirSync(out, { recursive: true })

const SEED = `
import json, sqlite3, sys, time
db = sqlite3.connect(sys.argv[1] + '/pam.db', timeout=30)
now = time.time()
pay = lambda m, amt: json.dumps({"kind": "payment", "merchant": m, "domain": "", "url": "", "amount_minor": amt, "currency": "CNY", "items": ["示例商品"], "summary": "付款", "stage": "pay", "editable": False}, ensure_ascii=False)
rows = [
  ("apr_e2e_void", "timed_out", None, json.dumps({"via": "stopped"}), pay("示例店 · 已作废", 1650), now - 900),
  ("apr_e2e_deny", "denied", "deny", None, pay("示例店 · 已拒绝", 2400), now - 800),
  ("apr_e2e_ok", "approved", "allow_once", None, pay("示例店 · 已批准", 3300), now - 700),
  ("apr_e2e_wait", "pending", None, None, pay("示例店 · 待批准", 4400), now - 600),
]
for aid, st, dec, by, card, at in rows:
    db.execute("DELETE FROM approvals WHERE approval_id=?", (aid,))
    db.execute("INSERT INTO approvals(approval_id,tool,payload,scope,origin,session_id,status,decision,created_at,decided_at,card,audit,decided_by) VALUES(?,?,?,?,?,?,?,?,?,?,?,0,?)",
               (aid, "phone.pay", "{}", "{}", "chat", "main", st, dec, at, None if st == "pending" else at + 5, card, by))
db.commit()
print("seeded", len(rows))
`
console.log(execFileSync('python3', ['-c', SEED, home], { encoding: 'utf8' }).trim())

const checks = []
const check = (name, ok, extra = '') => { checks.push({ name, ok, extra }); console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${extra ? '  ' + extra : ''}`) }

const browser = await chromium.launch({ executablePath: process.env.CHROME || undefined, args: ['--no-sandbox'] })
const login = async (ctx, nodeId) => {
  const r = await ctx.request.post(new URL('/v1/auth/login', url).href, { data: { passphrase: '', node_id: nodeId, platform: 'web' } })
  assert.equal(r.status(), 200, '登录临时 Core 失败：' + r.status())
  const session = { ...(await r.json()), base: url.replace(/\/$/, ''), node_id: nodeId, saved_at: Date.now() }
  await ctx.addInitScript((s) => { localStorage.setItem('pam.disclosure_v1', '1'); localStorage.setItem('pam.session', JSON.stringify(s)) }, session)
}
const open = async (nodeId) => {
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 860 }, locale: 'zh-CN', serviceWorkers: 'block' })
  await login(ctx, nodeId)
  const page = await ctx.newPage()
  await page.goto(url)
  const skip = page.getByText('跳过，用默认')
  if (await skip.waitFor({ timeout: 4000 }).then(() => true, () => false)) await skip.click()
  // 有可用模型时首次打开导览（FirstRunGuide，3 步 Spotlight 会把路由推到数据源页）：Esc 收尾，回到干净的 #/chat
  const tour = page.locator('.tour-root')
  if (await tour.waitFor({ timeout: 5000 }).then(() => true, () => false)) {
    await page.keyboard.press('Escape')
    await tour.waitFor({ state: 'detached', timeout: 8000 }).catch(() => {})
  }
  await page.goto(url + '/#/chat')
  await page.waitForSelector('section.approval', { timeout: 30000 })
  return { ctx, page }
}
const card = (page, aid) => page.locator(`#apr-${aid}`)
const dots = (page, aid) => card(page, aid).locator('.card-dots button, button.card-dots').first()
/** 卡右上角 `…` 的菜单：点开 → 读菜单项文字 → 关掉 */
const menuItems = async (page, aid) => {
  await card(page, aid).hover()
  await dots(page, aid).click()
  await page.waitForTimeout(350)
  const items = (await page.locator('[role="menuitem"]').allTextContents()).map((s) => s.trim()).filter(Boolean)
  await page.keyboard.press('Escape')
  await page.waitForTimeout(250)
  return items
}

let bad = 0
try {
  const A = await open('v1a-retest-a')
  const B = await open('v1a-retest-b')
  const a = A.page, b = B.page
  for (const id of ['apr_e2e_void', 'apr_e2e_deny', 'apr_e2e_ok', 'apr_e2e_wait']) await card(a, id).waitFor({ timeout: 15000 })
  await a.screenshot({ path: out + '/r1-before.png' })
  check('4 张卡都渲染出来（真 Core 真库、真浏览器）', true)

  // 1) 右上角 `…`：统一外壳恒可见（待批的也有 `…`）
  const hasDots = {}
  for (const id of ['apr_e2e_void', 'apr_e2e_deny', 'apr_e2e_ok', 'apr_e2e_wait']) hasDots[id] = (await dots(a, id).count()) === 1
  check('已结束的三张卡有右上角 `…`（统一外壳 .card-dots）', hasDots.apr_e2e_void && hasDots.apr_e2e_deny && hasDots.apr_e2e_ok, JSON.stringify(hasDots))
  check('待批的卡也有 `…`（新口径：外壳恒可见，能不能删看菜单项）', hasDots.apr_e2e_wait, JSON.stringify(hasDots))

  // 2) 菜单项：已结束的能删、待批的不能
  const mVoid = await menuItems(a, 'apr_e2e_void')
  check('已作废的卡菜单里有「删除」', mVoid.includes('删除'), JSON.stringify(mVoid))
  await a.screenshot({ path: out + '/r2-menu-void.png' })
  const mWait = await menuItems(a, 'apr_e2e_wait')
  check('待批的卡菜单里没有「删除」（不能删）', !mWait.includes('删除'), JSON.stringify(mWait))
  await a.screenshot({ path: out + '/r3-menu-pending.png' })

  // 3) `…` 在卡片范围内（不飘到比卡宽的聊天列边上）
  const cb = await card(a, 'apr_e2e_void').locator('section.approval').boundingBox()
  const db = await dots(a, 'apr_e2e_void').boundingBox()
  check('`…` 在卡片范围内', !!cb && !!db && db.x >= cb.x && db.x + db.width <= cb.x + cb.width + 1 && db.y >= cb.y && db.y + db.height <= cb.y + cb.height, JSON.stringify({ cb, db }))

  // 4) 真模型回一句话
  const msgs = () => a.locator('.thread-inner .msg').count()
  const msgIds = async () => (await a.locator('.thread-inner .msg').evaluateAll((els) => els.map((e) => (e.id || e.className).slice(0, 60))))
  await a.locator('.composer textarea').fill('你好，用一句话回答：1 加 1 等于几？')
  await a.keyboard.press('Enter')
  await a.waitForFunction(() => [...document.querySelectorAll('.thread-inner .msg.assistant .bubble')].some((x) => x.innerText.trim().length > 0), null, { timeout: 180000 })
  await a.waitForFunction(() => !document.querySelector('button.send.stop'), null, { timeout: 180000 })
  // 状态行（停一下 / 失败提示 / 步骤太多）会自己出现又消失：等条数稳住了再记 before，否则数的是噪声
  let stable = -1
  for (let i = 0; i < 20; i++) { const n = await msgs(); if (n === stable) break; stable = n; await a.waitForTimeout(600) }
  const before = await msgs()
  const beforeIds = await msgIds()
  check(`真模型回复了（聊天里 ${before} 条消息）`, before >= 2, `msgs=${before}`)
  await a.screenshot({ path: out + '/r4-model-reply.png' })

  // 5) ⋯ → 删除 → 确认 → 本窗口消失
  await card(a, 'apr_e2e_void').hover()
  await dots(a, 'apr_e2e_void').click()
  await a.getByRole('menuitem', { name: '删除' }).click()
  await a.locator('.overlay').waitFor({ timeout: 5000 })
  await a.waitForTimeout(800)
  await a.screenshot({ path: out + '/r5-confirm.png' })
  await a.locator('.overlay button.danger').click()
  const gone = await card(a, 'apr_e2e_void').waitFor({ state: 'detached', timeout: 10000 }).then(() => true, () => false)
  check('已作废的付款卡：⋯ → 删除 → 确认，本窗口立刻消失', gone)
  await a.screenshot({ path: out + '/r6-after-delete.png' })

  // 6) 另一个端同步消失，别的卡不动
  const goneB = await card(b, 'apr_e2e_void').waitFor({ state: 'detached', timeout: 12000 }).then(() => true, () => false)
  const othersOk = (await card(b, 'apr_e2e_deny').count()) === 1 && (await card(b, 'apr_e2e_ok').count()) === 1 && (await card(b, 'apr_e2e_wait').count()) === 1
  check('另一个窗口同步消失（approval.deleted）', goneB)
  check('其余三张卡两边都还在', othersOk && (await card(a, 'apr_e2e_deny').count()) === 1 && (await card(a, 'apr_e2e_ok').count()) === 1 && (await card(a, 'apr_e2e_wait').count()) === 1)
  await b.screenshot({ path: out + '/r7-other-client.png' })

  // 7) 普通消息条数不变
  const after = await msgs()
  const afterIds = await msgIds()
  check('删卡不改聊天里的普通消息条数', after === before, `before=${before} after=${after} beforeIds=${JSON.stringify(beforeIds)} afterIds=${JSON.stringify(afterIds)}`)

  // 8) 刷新后不回来
  await a.reload()
  await a.waitForSelector('section.approval', { timeout: 30000 })
  await a.waitForTimeout(1500)
  const stillGone = (await card(a, 'apr_e2e_void').count()) === 0
  const restBack = (await card(a, 'apr_e2e_deny').count()) === 1 && (await card(a, 'apr_e2e_ok').count()) === 1 && (await card(a, 'apr_e2e_wait').count()) === 1
  check('刷新后已删的卡不回来（approvals.list 不再给）', stillGone)
  check('刷新后其余三张还在', restBack)
  await a.screenshot({ path: out + '/r8-reloaded.png' })

  // 8b) 换一种「已结束」状态再走一遍同一条支路：已批准的付款卡（同一个源：卡片自开菜单 → 确认 → approvals.delete）
  await card(a, 'apr_e2e_ok').hover()
  await dots(a, 'apr_e2e_ok').click()
  await a.getByRole('menuitem', { name: '删除' }).click()
  await a.locator('.overlay').waitFor({ timeout: 5000 })
  await a.waitForTimeout(600)
  await a.screenshot({ path: out + '/r8b-confirm-approved.png' })
  await a.locator('.overlay button.danger').click()
  check('已批准的付款卡（另一种已结束状态）：⋯ → 删除 → 确认，同样立刻消失', await card(a, 'apr_e2e_ok').waitFor({ state: 'detached', timeout: 10000 }).then(() => true, () => false))
  check('已批准那张也在另一个窗口同步消失（approval.deleted）', await card(b, 'apr_e2e_ok').waitFor({ state: 'detached', timeout: 12000 }).then(() => true, () => false))
  await a.screenshot({ path: out + '/r8c-after-approved.png' })

  // 9) 手机宽度：`…` 常显且点得到
  const M = await browser.newContext({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true, locale: 'zh-CN', serviceWorkers: 'block' })
  await login(M, 'v1a-retest-m')
  const m = await M.newPage()
  await m.goto(url)
  const skipM = m.getByText('跳过，用默认')
  if (await skipM.waitFor({ timeout: 4000 }).then(() => true, () => false)) await skipM.click()
  const tourM = m.locator('.tour-root')
  if (await tourM.waitFor({ timeout: 5000 }).then(() => true, () => false)) {
    await m.keyboard.press('Escape')
    await tourM.waitFor({ state: 'detached', timeout: 8000 }).catch(() => {})
  }
  await m.goto(url + '/#/chat')
  await m.waitForSelector('section.approval', { timeout: 30000 })
  const btn = dots(m, 'apr_e2e_deny')
  const box = await btn.boundingBox()
  const op = Number(await btn.evaluate((e) => getComputedStyle(e.closest('.card-dots') || e).opacity))
  check('触屏上 `…` 常显（不需要悬停）', op > 0, `opacity=${op}`)
  check('触屏上 `…` 点得到（≥ 24×24）', !!box && box.width >= 24 && box.height >= 24, JSON.stringify(box))
  await card(m, 'apr_e2e_deny').scrollIntoViewIfNeeded()
  await m.screenshot({ path: out + '/r9-mobile.png' })
  await M.close()
  await A.ctx.close(); await B.ctx.close()
} finally {
  bad = checks.filter((c) => !c.ok).length
  console.log(`\n===== V1a 审批卡删除复测（新选择器）：${checks.length - bad}/${checks.length} PASS =====`)
  for (const c of checks) console.log(`${c.ok ? 'PASS' : 'FAIL'}  ${c.name}${c.extra ? '  ' + c.extra : ''}`)
  fs.writeFileSync(out + '/result.md', '# V1a 审批卡删除复测（统一外壳新选择器）\n\n' + checks.map((c) => `- ${c.ok ? 'PASS' : 'FAIL'} ${c.name}${c.extra ? ` — ${c.extra}` : ''}`).join('\n') + '\n')
  await browser.close()
}
process.exit(bad ? 1 : 0)
