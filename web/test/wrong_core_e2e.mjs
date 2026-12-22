// 干什么：真 Core + 真浏览器验证「一台设备一个绑定」（docs/design/one-core-per-user.md §3.3）。起两个互相独立的 Core（A = 设备加入的，B = 误连上的，各自数据目录、host_id 不同），
//   Playwright 开 B 托管的页面，把「加入 A 的会话」放进 localStorage（等于原生壳把旧会话交给页面、而这个源的地址指向 B）：
//   1 B 的页面带着 A 的绑定握手 → Core 回 wrong_core → 页面整屏「要换到另一个 Familiar 吗？」+ 两个固定按钮，不自动重连、不登录到 B；
//   2 点「继续用原来的 Familiar」→ 这条地址记成不是它，页面回到 A 的聊天（名册里 A 的地址）；
//   3 点「换到这个 Familiar」→ 在 B 上重新登录、之后绑到 B（会话 host_id = B）。
//   另有：A 自己的页面带 A 的会话正常进聊天（不误伤）。
// 怎么跑（daheng 上，已 remote_test.sh web 构建过 web/dist，core 已 uv sync）：
//   REPO=~/pam-remote-test/<分支> PW=<playwright-core 目录> CHROME=/usr/bin/chromium-browser OUT=/tmp/wrong-core-e2e node web/test/wrong_core_e2e.mjs
//   端口 WC_PORT_A / WC_PORT_B（默认 19101 / 19102）。不碰线上 Core（临时数据目录、回环端口、关掉自动连中继）。退出码 0 = 全过。
// 需要：node、playwright-core、Chromium、core/.venv。
import { spawn } from 'node:child_process'
import fs from 'node:fs'
import path from 'node:path'
import { createRequire } from 'node:module'

const REPO = process.env.REPO || path.resolve(import.meta.dirname, '..', '..')
const OUT = process.env.OUT || '/tmp/wrong-core-e2e'
const PA = Number(process.env.WC_PORT_A || 19101), PB = Number(process.env.WC_PORT_B || 19102)
const require = createRequire(import.meta.url)
const { chromium } = require(path.join(process.env.PW || 'playwright-core'))
fs.mkdirSync(OUT, { recursive: true })

const results = []
const check = (name, ok, extra = '') => { results.push({ name, ok }); console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${extra ? '  ' + extra : ''}`) }
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

function startCore(tag, port) {
  const dir = `/tmp/wc-e2e-${tag}`
  fs.rmSync(dir, { recursive: true, force: true })
  fs.mkdirSync(dir, { recursive: true })
  fs.writeFileSync(path.join(dir, 'config.toml'), '[gateway]\nrelay_auto = false\n') // 不去登记真的中继
  const log = fs.openSync(path.join(OUT, `core-${tag}.log`), 'w')
  const p = spawn(path.join(REPO, 'core/.venv/bin/pam'), ['--data-dir', dir, 'serve', '--host', '127.0.0.1', '--port', String(port), '--web-dir', path.join(REPO, 'web/dist')], {
    cwd: path.join(REPO, 'core'), stdio: ['ignore', log, log], env: { ...process.env, PAM__ENGINES__AUTOSETUP: 'false', PAM_MIN_DISK_GB: '0' },
  })
  return p
}
async function health(port) {
  for (let i = 0; i < 60; i++) {
    try { const r = await fetch(`http://127.0.0.1:${port}/v1/health`); if (r.ok) return await r.json() } catch { /* 还没起来 */ }
    await sleep(500)
  }
  throw new Error(`Core :${port} 没起来`)
}
async function login(port) {
  const r = await fetch(`http://127.0.0.1:${port}/v1/auth/login`, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ passphrase: '', node_id: 'e2e-web', platform: 'web', display_name: 'e2e' }) })
  if (!r.ok) throw new Error(`login :${port} ${r.status}`)
  return r.json()
}

const procs = [startCore('a', PA), startCore('b', PB)]
const cleanup = () => { for (const p of procs) { try { p.kill('SIGTERM') } catch { /* ignore */ } } }
process.on('exit', cleanup)
let browser
try {
  const [ha, hb] = [await health(PA), await health(PB)]
  check('两个 Core 互相独立：host_id 不同', ha.host_id && hb.host_id && ha.host_id !== hb.host_id, `${ha.host_id} / ${hb.host_id}`)
  check('两个 Core 的 core_id 一样（都叫 local）——这正是认不出的原因', ha.core_id === hb.core_id, ha.core_id)

  const sessA = { ...(await login(PA)), base: `http://127.0.0.1:${PA}`, node_id: 'e2e-web', saved_at: Date.now() }
  check('A 的登录响应带 host_id', sessA.host_id === ha.host_id)

  browser = await chromium.launch({ executablePath: process.env.CHROME || '/usr/bin/chromium-browser', args: ['--no-sandbox'] })
  const mk = async (vp = { width: 1200, height: 800 }) => { const ctx = await browser.newContext({ viewport: vp, locale: 'zh-CN' }); return [ctx, await ctx.newPage()] }
  const seed = (s) => `localStorage.setItem('pam.session', ${JSON.stringify(JSON.stringify(s))}); localStorage.setItem('pam.node_id', 'e2e-web')`
  const text = async (page) => (await page.evaluate(() => document.body.innerText)).replace(/\s+/g, ' ')
  const stored = (page) => page.evaluate(() => JSON.parse(localStorage.getItem('pam.session') || 'null'))

  // 0 不误伤：A 自己的页面 + A 的会话
  {
    const [ctx, page] = await mk()
    await page.addInitScript(seed({ ...sessA, base: `http://127.0.0.1:${PA}` }))
    await page.goto(`http://127.0.0.1:${PA}/`)
    await sleep(4000)
    const t = await text(page)
    check('A 的页面 + A 的会话：正常进聊天，没有选择页', !t.includes('要换到另一个 Familiar 吗'), t.slice(0, 80))
    await page.screenshot({ path: path.join(OUT, '0-A-normal.png') })
    await ctx.close()
  }

  // 1 B 的页面 + A 的会话：停在选择页
  const [ctx, page] = await mk()
  if (process.env.WC_DEBUG) {
    page.on('console', (m) => console.log('   [console]', m.text().slice(0, 200)))
    page.on('pageerror', (e) => console.log('   [pageerror]', String(e).slice(0, 300)))
    page.on('requestfailed', (rq) => console.log('   [reqfailed]', rq.url(), rq.failure()?.errorText))
    page.on('request', (rq) => { if (!rq.url().includes('/assets/')) console.log('   [req]', rq.method(), rq.url().slice(0, 100)) })
    page.on('requestfinished', async (rq) => { if (rq.url().includes('/v1/auth/')) console.log('   [http]', rq.method(), rq.url(), (await rq.response())?.status(), String(rq.postData()).slice(0, 160)) })
    page.on('websocket', (ws) => { console.log('   [ws]', ws.url()); ws.on('close', () => console.log('   [ws close]', ws.url())) })
  }
  // 名册里有 A 的地址（登录 A 时拿到的），但先让它连不上：选路只剩 B，才能稳定走到「落到了另一台」这一步；点「继续用原来的 Familiar」前再放开
  await page.route(`http://127.0.0.1:${PA}/**`, (r) => r.abort())
  await page.addInitScript(seed({ ...sessA, base: `http://127.0.0.1:${PB}` }))
  await page.goto(`http://127.0.0.1:${PB}/`)
  await page.waitForFunction(() => document.body.innerText.includes('要换到另一个 Familiar 吗'), null, { timeout: 20000 }).catch(() => {})
  let t = await text(page)
  check('B 的页面带 A 的绑定：整屏「要换到另一个 Familiar 吗？」', t.includes('要换到另一个 Familiar 吗？'), t.slice(0, 100))
  check('固定按钮文本：继续用原来的 Familiar / 换到这个 Familiar', t.includes('继续用原来的 Familiar') && t.includes('换到这个 Familiar'))
  check('选择页上没有解释 / 隐私文案（只有标题和两个按钮）', t.replace('要换到另一个 Familiar 吗？', '').replace('继续用原来的 Familiar', '').replace('换到这个 Familiar', '').trim().length < 12, JSON.stringify(t))
  await sleep(800) // 等整屏淡入完
  await page.screenshot({ path: path.join(OUT, '1-wrong-core.png') })
  const s1 = await stored(page)
  check('会话没被 B 覆盖：host_id 还是 A', s1?.host_id === ha.host_id && s1?.access_token === sessA.access_token, `host=${s1?.host_id}`)
  await sleep(2500)

  // 2 继续用原来的 Familiar → 回 A
  await page.unroute(`http://127.0.0.1:${PA}/**`)
  await page.getByText('继续用原来的 Familiar').click()
  await page.waitForFunction(() => !document.body.innerText.includes('要换到另一个 Familiar 吗'), null, { timeout: 20000 }).catch(() => {})
  await sleep(3000)
  t = await text(page)
  const rej = await page.evaluate(() => localStorage.getItem('pam.rejected'))
  check('点「继续用原来的 Familiar」：B 这条地址记成不是它', !!rej && rej.includes(String(PB)) && rej.includes(ha.host_id), String(rej))
  const s2 = await stored(page)
  check('会话仍绑 A，base 换成 A 的地址', s2?.host_id === ha.host_id && String(s2?.base).includes(String(PA)), `base=${s2?.base}`)
  await page.screenshot({ path: path.join(OUT, '2-keep-bound.png') })
  console.log('   页面文字：' + t.slice(0, 120))
  await ctx.close()

  // 3 换到这个 Familiar → 在 B 上重新登录并绑到 B
  const [ctx3, page3] = await mk()
  if (process.env.WC_DEBUG) {
    page3.on('console', (m) => console.log('   [console3]', m.text().slice(0, 200)))
    page3.on('requestfinished', async (rq) => { if (rq.url().includes('/v1/')) console.log('   [http3]', rq.method(), rq.url(), (await rq.response())?.status(), String(rq.postData()).slice(0, 120)) })
    page3.on('websocket', (ws) => { console.log('   [ws3]', ws.url()); ws.on('close', () => console.log('   [ws3 close]', ws.url())) })
  }
  await page3.addInitScript(seed({ ...sessA, base: `http://127.0.0.1:${PB}`, roster: [] }))
  await page3.goto(`http://127.0.0.1:${PB}/`)
  await page3.waitForFunction(() => document.body.innerText.includes('换到这个 Familiar'), null, { timeout: 20000 }).catch(() => {})
  await page3.getByText('换到这个 Familiar').click()
  await page3.waitForFunction(() => !document.body.innerText.includes('要换到另一个 Familiar 吗'), null, { timeout: 20000 }).catch(() => {})
  await sleep(3000)
  const s3 = await page3.evaluate(() => JSON.parse(localStorage.getItem('pam.session') || 'null'))
  check('点「换到这个 Familiar」：会话换成 B（host_id = B、令牌是 B 签的）', s3?.host_id === hb.host_id && s3?.access_token && s3.access_token !== sessA.access_token, `host=${s3?.host_id}`)
  check('换完之后选择页消失', !(await text(page3)).includes('要换到另一个 Familiar 吗'))
  await page3.screenshot({ path: path.join(OUT, '3-switched.png') })
  await ctx3.close()
} catch (e) {
  check('脚本运行', false, String(e?.stack || e))
} finally {
  await browser?.close().catch(() => {})
  cleanup()
}
const failed = results.filter((r) => !r.ok).length
console.log(`\n${results.length - failed}/${results.length} 通过，截图在 ${OUT}`)
process.exit(failed ? 1 : 0)
