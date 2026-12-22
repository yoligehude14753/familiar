// 干什么：甲用户首次配置（docs/design/onboarding.md）涉及的页面截图：首次打开分流页、接上我的服务器、我已经有入口、主聊天「还没有可用的模型」条、
//         设置 › 模型、设置 › 用我自己的机器的就绪检查；桌面 1280 宽和手机 390 宽各一张，文件名 web-<页面>-<视口>.png。
// 怎么跑（web/ 下，已 build:zh；--stage=after 还要 build:en）：PW=<playwright-core 目录> CHROME=<浏览器> node mock/onboard-shot.mjs <输出目录> [--stage=before|after] [--grep=片段] [--vp=w1280,m390]
//   --stage=before 只拍改前就有的页面（含只有「生成加入码」的起始页）；after（默认）再加自动找引擎的各个状态。
// 需要：web/node_modules、playwright-core。自己起 mock（端口 OB_PORT 起连续 3 个，默认 18981–18983，被占用直接退出），只连本机，不连线上 Core；中继 /join /wait 在页面里用假 fetch。
// 退出码：没拍出来的张数。
import { createRequire } from 'node:module'
import { spawn } from 'node:child_process'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const { chromium } = createRequire(import.meta.url)(process.env.PW || 'playwright-core')
const args = process.argv.slice(2)
const out = args.find((a) => !a.startsWith('--')) || 'screenshots/onboard'
const opt = (k) => args.find((a) => a.startsWith(`--${k}=`))?.slice(k.length + 3)
const stage = opt('stage') || 'after', grep = opt('grep')
const P = Number(process.env.OB_PORT || 18981)
const HERE = path.dirname(fileURLToPath(import.meta.url))
fs.mkdirSync(out, { recursive: true })

// mock：main 有可用模型；nm 开场没有来源，autosetup 给什么结果每张图前用 /mock/no-model?… 定；en 同 nm，英文版
const MOCKS = { main: {}, nm: { MOCK_NO_MODEL: '1' }, ...(stage === 'before' ? {} : { en: { MOCK_NO_MODEL: '1', MOCK_LANG: 'en' } }) }
const URLS = {}, procs = []
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))
const stop = () => procs.forEach((p) => p.kill())
process.on('exit', stop)
const names = Object.keys(MOCKS)
for (const [i, name] of names.entries()) {
  URLS[name] = `http://127.0.0.1:${P + i}`
  if (await fetch(URLS[name] + '/v1/health').then(() => true, () => false)) { console.error(`端口 ${P + i} 已被占用，换 OB_PORT=`); process.exit(99) }
}
for (const [i, name] of names.entries()) {
  const p = spawn(process.execPath, [path.join(HERE, 'server.mjs')], { env: { ...process.env, ...MOCKS[name], PORT: String(P + i) }, stdio: 'ignore' })
  p.on('exit', (code) => { if (code) { console.error(`mock ${name} 退出了（${code}）`); process.exit(99) } })
  procs.push(p)
}
for (const u of Object.values(URLS)) { let up = false; for (let i = 0; i < 60 && !up; i++) { try { up = (await fetch(u + '/v1/health')).ok } catch { await sleep(200) } } if (!up) { console.error('mock 没起来', u); process.exit(99) } }

const UA_PHONE = 'Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Mobile Safari/537.36'
const ALL_VPS = { w1280: { viewport: { width: 1280, height: 800 } }, m390: { viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true, deviceScaleFactor: 2, userAgent: UA_PHONE } }
const VPS = (opt('vp')?.split(',') || Object.keys(ALL_VPS))
const HOST = 'abcdefghijklmnop' // 就绪检查：自选入口和会话是同一台机器才算「已连上」

// 假中继 + 当前网址不是 Core（/v1/health 回 404）→ 分流页
const FIRST_OPEN = `(() => { const of = window.fetch; window.fetch = async (u, o) => { u = String(u && u.url || u)
  if (u.endsWith('/v1/health')) return new Response('<html></html>', { status: 404 })
  if (u.endsWith('/join')) return window.__joinFail ? new Response('', { status: 500 }) : Response.json({ code: 'J-7f3a91c2', expires_in: 1800 })
  if (u.includes('/wait?')) return new Promise(() => {})
  return of(u, o) } })()`

async function open(browser, mock, vp, o = {}) {
  const base = URLS[mock]
  if (mock !== 'main') { const r = await (await fetch(`${base}/mock/no-model?${o.cfg || ''}`)).json(); if (!r.mock) throw new Error('不是 mock') } // 清掉上一张图接上的来源，换这张图要的 autosetup 结果
  const ctx = await browser.newContext({ ...ALL_VPS[vp], colorScheme: 'light', reducedMotion: 'reduce' })
  let session = null
  if (!o.firstOpen) {
    const r = await fetch(base + '/v1/auth/login', { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ passphrase: process.env.MOCK_PASS ?? 'muse' }) })
    session = { ...await r.json(), base, node_id: `onboard-${vp}`, saved_at: Date.now(), ...(o.ownEntry ? { host_id: HOST } : {}) }
  }
  await ctx.addInitScript(({ session, entry }) => {
    localStorage.setItem('pam.theme', 'light'); localStorage.setItem('pam.disclosure_v1', '1'); localStorage.setItem('pam.naming_asked', '1')
    if (session) localStorage.setItem('pam.session', JSON.stringify(session))
    if (entry) localStorage.setItem('pam.custom_entry', JSON.stringify(entry))
  }, { session, entry: o.ownEntry ? { url: base, host_id: HOST, saved_at: Date.now() } : null })
  if (o.firstOpen) await ctx.addInitScript(FIRST_OPEN)
  const page = await ctx.newPage()
  await page.goto(base + '/' + (o.hash || ''))
  return { ctx, page }
}
const has = (page, text, ms = 15000) => page.getByText(text, { exact: false }).first().waitFor({ timeout: ms })
const gone = (page, text) => page.getByText(text, { exact: false }).first().waitFor({ state: 'detached', timeout: 15000 })
const click = (page, name) => page.getByRole('button', { name, exact: false }).first().click({ timeout: 15000 })
const rowBtn = (page, text) => page.locator('.set-row', { hasText: text }).getByRole('button').click({ timeout: 15000 })
const show = (page, text) => page.getByText(text).first().scrollIntoViewIfNeeded()

// [名字, 阶段（both / before / after）, mock, open 的选项, 页面出来后做什么]
const firstOpen = { firstOpen: true }, chat = { hash: '#/chat' }, model = { hash: '#/settings?p=model' }, ready = { hash: '#/settings?p=own-machine', ownEntry: true }
const OLD = 'engines=off' // 旧 Core：没有自动找引擎这套
const noModelStates = (prefix, o) => [
  [`${prefix}-searching`, 'after', 'nm', { ...o, cfg: 'autosetup=none&ms=600000' }, (p) => has(p, '正在找这台机器上的模型引擎')],
  [`${prefix}-core-searching`, 'after', 'nm', { ...o, cfg: 'autosetup=choose1&running=4000' }, async (p) => { await has(p, '正在找这台机器上的模型引擎'); await has(p, '192.168.1.20', 30000) }], // Core 自己先找了 4 秒：等它找完再问一次
  [`${prefix}-choose`, 'after', 'nm', { ...o, cfg: 'autosetup=choose' }, (p) => has(p, '局域网里找到 2 个模型引擎')],
  [`${prefix}-choose1`, 'after', 'nm', { ...o, cfg: 'autosetup=choose1' }, (p) => has(p, '192.168.1.20')],
  [`${prefix}-none`, 'after', 'nm', { ...o, cfg: 'autosetup=none' }, (p) => has(p, '让 Familiar 帮我配')],
  [`${prefix}-failed`, 'after', 'nm', { ...o, cfg: 'autosetup=failed' }, (p) => has(p, '没通过检查')],
  [`${prefix}-oldcore`, 'after', 'nm', { ...o, cfg: OLD }, async (p) => { await has(p, '还没有可用的模型'); await p.waitForTimeout(1500) }],
  [`${prefix}-en-none`, 'after', 'en', { ...o, cfg: 'autosetup=none' }, (p) => has(p, 'Let Familiar set it up')],
  [`${prefix}-en-choose1`, 'after', 'en', { ...o, cfg: 'autosetup=choose1' }, (p) => has(p, '192.168.1.20')],
  [`${prefix}-en-failed`, 'after', 'en', { ...o, cfg: 'autosetup=failed' }, (p) => has(p, 'pass the checks')],
]
const before = stage === 'before'
const SHOTS = [
  ['firstopen-choose', 'both', 'main', firstOpen, (p) => has(p, '开始使用 Familiar')],
  ['firstopen-server-start', 'before', 'main', firstOpen, async (p) => { await click(p, '接上我的服务器'); await has(p, '生成加入码') }],
  ['firstopen-server-command', 'both', 'main', firstOpen, async (p) => { await click(p, '接上我的服务器'); if (before) await click(p, '生成加入码'); await has(p, '复制命令') }],
  ['firstopen-server-error', 'after', 'main', firstOpen, async (p) => { await p.evaluate(() => { window.__joinFail = true }); await click(p, '接上我的服务器'); await has(p, '重试') }],
  ['firstopen-server-badlink', 'after', 'main', firstOpen, async (p) => { await click(p, '接上我的服务器'); await has(p, '复制命令'); await p.locator('input').last().fill('familiar://join#abc'); await click(p, '用链接加入'); await has(p, '这不是 Familiar 的加入链接') }],
  ['firstopen-entry', 'both', 'main', firstOpen, async (p) => { await click(p, '我已经有 Familiar 的地址'); await p.locator('input').first().waitFor() }],
  ['firstopen-entry-unknown', 'after', 'main', firstOpen, async (p) => { await click(p, '我已经有 Familiar 的地址'); await p.locator('input').first().fill('我的服务器'); await click(p, '连接'); await has(p, '认不出') }],
  ['firstopen-en-server-command', 'after', 'en', firstOpen, async (p) => { await click(p, 'Connect my server'); await has(p, 'Copy command') }],
  ['firstopen-en-entry', 'after', 'en', firstOpen, async (p) => { await click(p, 'I already have a Familiar address'); await p.locator('input').first().waitFor() }],
  // 改前只有一种样子；改后同名的那张是「什么都没找到」（两个入口都在）
  ['chat-nomodel', 'both', 'nm', { ...chat, cfg: before ? OLD : 'autosetup=none' }, (p) => has(p, before ? '还没有可用的模型' : '让 Familiar 帮我配')],
  ...noModelStates('chat-nomodel', chat),
  ['chat-nomodel-lan-choose', 'after', 'nm', { ...chat, cfg: 'autosetup=none&lan=choose' }, async (p) => { await click(p, '让 Familiar 帮我配'); await has(p, '局域网里找到 2 个模型引擎') }],
  ['chat-nomodel-adopt-error', 'after', 'nm', { ...chat, cfg: 'autosetup=choosebad' }, async (p) => { await click(p, '接上'); await has(p, '不支持工具调用') }],
  ['chat-nomodel-adopted', 'after', 'nm', { ...chat, cfg: 'autosetup=choose1' }, async (p) => { await click(p, '接上'); await has(p, '接上了「vLLM'); await gone(p, '还没有可用的模型') }],
  ['chat-nomodel-auto-ok', 'after', 'nm', { ...chat, cfg: 'autosetup=ok' }, async (p) => { await has(p, '接上了「Ollama'); await gone(p, '还没有可用的模型') }],
  ['chat-nomodel-go-models', 'after', 'nm', { ...chat, cfg: 'autosetup=choose' }, async (p) => { await click(p, '去看看'); await has(p, '自动查找'); await has(p, '192.168.1.35'); await show(p, '192.168.1.35') }],
  ['models-empty', 'both', 'nm', { ...model, cfg: before ? OLD : 'autosetup=none' }, (p) => has(p, '添加模型来源')],
  ['models-oldcore', 'after', 'nm', { ...model, cfg: OLD }, (p) => has(p, '添加模型来源')],
  ['models-discover-searching', 'after', 'nm', { ...model, cfg: 'ms=600000' }, async (p) => { await click(p, '查找模型引擎'); await has(p, '正在找这台机器和局域网里的模型引擎') }],
  ['models-discover', 'after', 'main', model, async (p) => { await click(p, '查找模型引擎'); await has(p, '192.168.1.20'); await show(p, '这台机器：') }],
  ['models-discover-adopt-error', 'after', 'main', model, async (p) => { await click(p, '查找模型引擎'); await rowBtn(p, '192.168.1.35'); await has(p, '不支持工具调用'); await show(p, '这台机器：') }],
  ['models-empty-discover-adopted', 'after', 'nm', model, async (p) => { await click(p, '查找模型引擎'); await rowBtn(p, 'Ollama · 本机'); await has(p, '已接上'); await has(p, '正在使用') }],
  ['models-empty-help-choose', 'after', 'nm', { ...model, cfg: 'autosetup=none&lan=choose' }, async (p) => { await click(p, '让 Familiar 帮我配'); await has(p, '192.168.1.20'); await show(p, '192.168.1.35') }],
  ['models-empty-help-none', 'after', 'nm', { ...model, cfg: 'autosetup=none' }, async (p) => { await click(p, '让 Familiar 帮我配'); await has(p, '没找到在运行的模型引擎') }],
  ['models-en-discover', 'after', 'en', model, async (p) => { await click(p, 'Find model engines'); await has(p, '192.168.1.20'); await show(p, 'This machine:') }],
  ['ownmachine-ready-nomodel', 'both', 'nm', { ...ready, cfg: before ? OLD : 'autosetup=none' }, async (p) => { await has(p, '就绪检查'); await has(p, '还没有可用的模型'); if (!before) await has(p, '让 Familiar 帮我配') }],
  ...noModelStates('ownmachine-ready', ready),
  ['ownmachine-ready-lan-searching', 'after', 'nm', { ...ready, cfg: 'autosetup=none&ms=3000' }, async (p) => { await click(p, '让 Familiar 帮我配'); await has(p, '正在找这台机器和局域网里的模型引擎') }],
  ['ownmachine-ready-adopt-error', 'after', 'nm', { ...ready, cfg: 'autosetup=choose' }, async (p) => { await rowBtn(p, '192.168.1.35'); await has(p, '不支持工具调用') }],
  ['ownmachine-ready-adopted', 'after', 'nm', { ...ready, cfg: 'autosetup=choose' }, async (p) => { await rowBtn(p, '192.168.1.20'); await gone(p, '还没有可用的模型') }],
  // 放最后：会往 main 的主聊天里发一条
  ['chat-help-sent', 'after', 'main', model, async (p) => { await click(p, '让 Familiar 帮我配'); await p.locator('.composer').first().waitFor(); await has(p, '帮我检查这台机器的模型配置') }],
].filter(([n, st]) => (st === 'both' || st === stage) && (!grep || grep.split(',').some((g) => n.includes(g))))

const browser = await chromium.launch(process.env.CHROME ? { executablePath: process.env.CHROME } : {})
let fails = 0
for (const [name, , mock, o, run] of SHOTS) for (const vp of VPS) {
  const file = `web-${name}-${vp}.png`
  const { ctx, page } = await open(browser, mock, vp, o)
  try { await run(page); await page.waitForTimeout(700); console.log('ok  ', file) }
  catch (e) { fails++; console.log('FAIL', file, e.message.split('\n')[0]) }
  await page.screenshot({ path: path.join(out, file) }).catch(() => {})
  await ctx.close()
}
await browser.close(); stop()
console.log(`截图 ${SHOTS.length * VPS.length} 张，没拍出来 ${fails}，在 ${out}`)
process.exit(fails)
