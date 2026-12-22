// 干什么：真浏览器 + 真 Core（临时数据目录）+ 真模型，复现并验证「已结束的审批卡（已作废的付款卡等）在聊天里能删，待批的不能」：
//   往临时 Core 的库里放 4 张卡（已作废付款 / 已拒绝付款 / 已批准付款 / 待批付款）→ 开两个浏览器窗口（两个「端」）→
//   断言：待批卡没有「⋯」、已结束的三张有；点已作废那张的「⋯ → 删除 → 确认」后它在本窗口和另一个窗口都消失；
//   刷新后不回来；聊天里发一句话让真模型回复，删卡前后普通消息条数不变。
// 怎么跑（daheng 上，Core 已按 e2e/first_run/core_tmp.sh up 起好，web/dist 已构建）：
//   PW=<playwright-core 目录> CHROME=/usr/bin/chromium-browser node web/test/approval_delete_e2e.mjs <Core 地址> <Core 数据目录> <输出目录>
// 需要：playwright-core + 完整 Chromium、python3（往库里放卡）。只连回环地址的临时 Core，不连线上。
import { createRequire } from 'node:module'
import { execFileSync } from 'node:child_process'
import fs from 'node:fs'
import assert from 'node:assert/strict'

const { chromium } = createRequire(import.meta.url)(process.env.PW || 'playwright-core')
const [url, home, out] = process.argv.slice(2)
assert(url && home && out, '用法：node approval_delete_e2e.mjs <Core 地址> <Core 数据目录> <输出目录>')
assert(['127.0.0.1', 'localhost'].includes(new URL(url).hostname), '只能连回环地址的临时 Core')
fs.mkdirSync(out, { recursive: true })

// 往临时 Core 的库里放卡（Core 开着，WAL 并发写没问题；approvals.list 读库，页面一打开就看到）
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

const browser = await chromium.launch({ executablePath: process.env.CHROME || undefined, args: ['--no-sandbox'] })
const login = async (ctx, nodeId) => {
  const r = await ctx.request.post(new URL('/v1/auth/login', url).href, { data: { passphrase: '', node_id: nodeId, platform: 'web' } })
  assert.equal(r.status(), 200, '登录临时 Core 失败：' + r.status())
  const session = { ...(await r.json()), base: url.replace(/\/$/, ''), node_id: nodeId, saved_at: Date.now() }
  await ctx.addInitScript((s) => { localStorage.setItem('pam.disclosure_v1', '1'); localStorage.setItem('pam.session', JSON.stringify(s)) }, session)
}
const open = async (nodeId) => {
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 860 }, locale: 'zh-CN' })
  await login(ctx, nodeId)
  const page = await ctx.newPage()
  await page.goto(url)
  const skip = page.getByText('跳过，用默认') // 新库第一次进来的「先认识一下」：跳过
  if (await skip.waitFor({ timeout: 8000 }).then(() => true, () => false)) await skip.click()
  await page.waitForSelector('section.approval', { timeout: 30000 }).catch(async (e) => { await page.screenshot({ path: `${out}/fail-${nodeId}.png` }); throw e })
  return { ctx, page }
}
const card = (page, aid) => page.locator(`#apr-${aid}`)
const results = []
const ok = (name) => { results.push(name); console.log('PASS', name) }

try {
  const A = await open('e2e-client-a')
  const B = await open('e2e-client-b') // 另一个端：只看同步
  const a = A.page, b = B.page
  for (const id of ['apr_e2e_void', 'apr_e2e_deny', 'apr_e2e_ok', 'apr_e2e_wait']) await card(a, id).waitFor({ timeout: 15000 })
  await a.screenshot({ path: out + '/1-before.png' })

  // 1) 入口：已结束的三张有「⋯」，待批的没有
  for (const id of ['apr_e2e_void', 'apr_e2e_deny', 'apr_e2e_ok']) assert.equal(await card(a, id).locator('.apr-del').count(), 1, id + ' 应有删除入口')
  assert.equal(await card(a, 'apr_e2e_wait').locator('.apr-del').count(), 0, '待批的卡不该有删除入口')
  ok('已结束的卡有「⋯」入口，待批的没有')

  // 「⋯」在卡的右上角里面，不飘到比卡宽的聊天列边上
  const cb = await card(a, 'apr_e2e_void').locator('section.approval').boundingBox()
  const db = await card(a, 'apr_e2e_void').locator('.apr-del button').boundingBox()
  assert(cb && db && db.x >= cb.x && db.x + db.width <= cb.x + cb.width + 1 && db.y >= cb.y && db.y + db.height <= cb.y + cb.height, '「⋯」应在卡片范围内：' + JSON.stringify({ cb, db }))
  ok('桌面宽度：「⋯」在卡片右上角范围内')

  // 2) 真模型回一句话（普通消息，用来对比删卡前后条数不变）
  const msgs = () => a.locator('.thread-inner .msg').count()
  await a.locator('.composer textarea').fill('你好，用一句话回答：1 加 1 等于几？')
  await a.keyboard.press('Enter')
  await a.waitForFunction(() => [...document.querySelectorAll('.thread-inner .msg.assistant .bubble')].some((x) => x.innerText.trim().length > 0), null, { timeout: 180000 })
  await a.waitForFunction(() => !document.querySelector('button.send.stop'), null, { timeout: 180000 })
  const before = await msgs()
  assert(before >= 2, '聊天里应有用户和助手各一条')
  ok(`真模型回复了（聊天里 ${before} 条消息）`)

  // 3) 删已作废的付款卡：⋯ → 删除 → 确认
  const target = card(a, 'apr_e2e_void')
  await target.hover()
  await target.locator('.apr-del button').click()
  await a.getByRole('menuitem', { name: '删除' }).click()
  await a.locator('.overlay').waitFor({ timeout: 5000 })
  await a.waitForTimeout(900)
  await a.screenshot({ path: out + '/2-confirm.png' })
  await a.locator('.overlay button.danger').click()
  await target.waitFor({ state: 'detached', timeout: 10000 })
  await a.screenshot({ path: out + '/3-after.png' })
  ok('已作废的付款卡：⋯ → 删除 → 确认，本窗口立刻消失')

  // 4) 另一个端收到 approval.deleted，同样消失；其余三张不动
  await card(b, 'apr_e2e_void').waitFor({ state: 'detached', timeout: 10000 })
  for (const id of ['apr_e2e_deny', 'apr_e2e_ok', 'apr_e2e_wait']) { await card(a, id).waitFor({ timeout: 5000 }); await card(b, id).waitFor({ timeout: 5000 }) }
  await b.screenshot({ path: out + '/4-other-client.png' })
  ok('另一个窗口同步消失，别的卡不受影响')

  // 5) 普通消息条数不变
  assert.equal(await msgs(), before, '删卡不该动聊天里的消息')
  ok('聊天里的普通消息条数不变')

  // 6) 刷新后不回来（approvals.list 与补推都不再带它）
  await a.reload(); await a.waitForSelector('section.approval', { timeout: 30000 })
  await a.waitForTimeout(1500)
  assert.equal(await card(a, 'apr_e2e_void').count(), 0, '刷新后已删的卡不该回来')
  for (const id of ['apr_e2e_deny', 'apr_e2e_ok', 'apr_e2e_wait']) assert.equal(await card(a, id).count(), 1, id + ' 刷新后应还在')
  await a.screenshot({ path: out + '/5-reloaded.png' })
  ok('刷新后已删的卡不回来，其余三张还在')

  // 7) 手机宽度：触屏上「⋯」常显、点得到
  const M = await browser.newContext({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true, locale: 'zh-CN' })
  await login(M, 'e2e-client-m')
  const m = await M.newPage(); await m.goto(url); if (await m.getByText('跳过，用默认').waitFor({ timeout: 8000 }).then(() => true, () => false)) await m.getByText('跳过，用默认').click(); await m.waitForSelector('section.approval', { timeout: 30000 })
  const btn = card(m, 'apr_e2e_deny').locator('.apr-del button')
  assert.equal(await btn.count(), 1)
  const box = await btn.boundingBox()
  assert(box && box.width >= 32 && box.height >= 32, '触屏上的「⋯」太小：' + JSON.stringify(box))
  assert(Number(await card(m, 'apr_e2e_deny').locator('.apr-del').evaluate((e) => getComputedStyle(e).opacity)) === 1, '触屏上「⋯」应常显')
  await card(m, 'apr_e2e_deny').scrollIntoViewIfNeeded()
  await m.screenshot({ path: out + '/6-mobile.png' })
  ok(`手机宽度：「⋯」常显（${Math.round(box.width)}×${Math.round(box.height)}）`)

  fs.writeFileSync(out + '/result.md', '# 审批卡删除 真浏览器验证\n\n' + results.map((x) => `- PASS ${x}`).join('\n') + '\n')
  console.log('APPROVAL_DELETE_E2E_OK')
} finally {
  await browser.close()
}
