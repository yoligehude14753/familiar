// 干什么：全新浏览器配置打开 Familiar 网页，从打开到收到第一条回复逐步计时（每一屏出现 / 消失的时刻、能输入的时刻、首字、回完），并录屏、逐屏截图。
// 怎么跑：node web_timing.mjs <入口地址> <输出目录> [--approve=<免登录入口，用来替「已登录设备」点允许>] [--naming=skip|answer|none]
//         [--say=第一句话] [--starter]（点首屏第一条示例代替打字）[--no-send] [--label=名字] [--headed]
//         [--approve-delay=毫秒]（看到确认请求后等这么久再点允许，留图时用）
//         [--early]（还没连上 / 等确认时就在聊天页里把第一句话发出去，连上后自动发出）[--wait-doing]（不发消息，等首屏「正在为你做的事」写好再截图）
//         [--shots]（每一屏都截图；截图要 1–2 秒，会把后面的时刻推后，所以计时那一遍不加，另跑一遍带 --shots 的留图）
//         结果：<输出目录>/timeline.json、timeline.md、*.png、video/*.webm；标准输出打印时间线表。
// 需要：Node 22+；playwright（默认 ~/Documents/pam-muse-ref/tools/smoke/node_modules/playwright，PW_DIR 可改）；入口可达（临时 Core 见 core_tmp.sh）。
import { mkdirSync, writeFileSync } from 'node:fs'
import { homedir } from 'node:os'

const args = process.argv.slice(2)
const flag = (k, d) => { const a = args.find((x) => x === '--' + k || x.startsWith('--' + k + '=')); return a ? (a.includes('=') ? a.slice(a.indexOf('=') + 1) : true) : d }
const [URL0, OUT] = args.filter((a) => !a.startsWith('--'))
if (!URL0 || !OUT) { console.error('用法：node web_timing.mjs <入口地址> <输出目录> [--approve=<url>] [--naming=skip|answer|none] [--say=…] [--starter] [--no-send]'); process.exit(2) }
const APPROVE = flag('approve', ''); const NAMING = flag('naming', 'skip'); const SAY = flag('say', '你好，用一句话说说你能帮我做什么'); const LABEL = flag('label', '')
const PW = process.env.PW_DIR || homedir() + '/Documents/pam-muse-ref/tools/smoke/node_modules/playwright'
const { chromium } = await import(PW + '/index.mjs')
mkdirSync(OUT + '/video', { recursive: true })
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

// 页面里的采样器：每 25 ms 看一眼现在是哪一屏、能不能输入，变了就记一行（绝对时间，毫秒）
const sampler = () => {
  const log = (window.__fr = [])
  let last = ''
  const q = (s) => document.querySelector(s)
  const snap = () => {
    const ps = q('.page-state.screen')
    const pre = q('.prechat:not(.out)')
    const screen = pre ? (pre.querySelector('.login-code') ? 'prechat:code' : 'prechat') : q('main.naming-wait') ? 'blank' : q('main.naming') ? 'naming' : q('main.welcome') ? 'welcome' : q('main.first-run.disclosure') ? 'disclosure' : q('main.first-run') ? 'first-open'
      : ps && q('.login-code') ? 'approval' : q('.private-familiar') ? 'private' : ps ? 'cover:' + (ps.querySelector('.page-state-title')?.textContent || '') : q('.shell') ? 'app' : 'blank'
    const ta = q('.composer-row textarea')
    const bubbles = [...document.querySelectorAll('.thread-inner .msg.assistant .bubble')]
    return {
      screen,
      composer: !!ta && !ta.disabled && screen === 'app',
      canType: !!ta && !ta.disabled && (screen === 'app' || screen.startsWith('prechat')),
      line: (q('.prechat-line')?.innerText || '').replace(/\s+/g, ' ').slice(0, 40), queued: !!q('.prechat-queued'),
      doing: q('.fs-doing') ? (q('.fs-doing.working') ? 'working:' + (q('.fs-doing .job-progress-text')?.textContent || q('.fs-doing-progress')?.textContent || '').slice(0, 30) : 'done:' + document.querySelectorAll('.fs-doing-units li').length) : '',
      connbar: (q('.connbar')?.innerText || '').replace(/\s+/g, ' ').slice(0, 40),
      area: q('.page-state.area .page-state-title')?.textContent || '',
      firstScreen: !!q('.first-screen'), starters: document.querySelectorAll('.fs-starter').length,
      nomodel: !!q('.clip-share'), dialog: q('.overlay h2, .overlay .t-card-title')?.textContent || '',
      msgs: document.querySelectorAll('.thread-inner .msg').length,
      replying: !!q('button.send.stop'), replyText: bubbles.some((b) => b.innerText.trim().length > 0),
    }
  }
  const tick = () => { try { const s = snap(); const k = JSON.stringify(s); if (k !== last) { last = k; log.push({ t: performance.timeOrigin + performance.now(), ...s }) } } catch { /* 页面还没好 */ } }
  setInterval(tick, 25); document.addEventListener('DOMContentLoaded', tick)
}

// 自带的 headless shell 在连接页会崩（渲染进程 crash），用本机 Chrome（FR_CHANNEL 可改；远端 Linux 上设 FR_CHROME=<chromium 路径>）
const browser = await chromium.launch({ headless: !flag('headed', false), ...(process.env.FR_CHROME ? { executablePath: process.env.FR_CHROME } : { channel: process.env.FR_CHANNEL || 'chrome' }) })
const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 }, locale: 'zh-CN', recordVideo: { dir: OUT + '/video', size: { width: 1280, height: 800 } } })
await ctx.addInitScript(sampler)
const page = await ctx.newPage()
const net = []
page.on('requestfinished', async (r) => { const tm = r.timing(); if (/\/v1\//.test(r.url())) net.push({ url: r.url().replace(/^https?:\/\/[^/]+/, ''), ms: Math.round(tm.responseEnd) }) })
const actions = [] // 脚本替用户做的动作（越快越好，等的时间都算在界面头上）
const act = (name) => actions.push({ t: Date.now(), name })
let shots = 0
const SHOTS = flag('shots', false)
const shot = async (name, always = false) => { if (!SHOTS && !always) return; try { await page.screenshot({ path: `${OUT}/${String(++shots).padStart(2, '0')}_${name}.png` }) } catch { /* 页面在跳 */ } }
const state = async () => { try { const l = await page.evaluate(() => window.__fr || []); return l[l.length - 1] } catch { return null } }
const waitFor = async (pred, ms, what) => { const end = Date.now() + ms; for (;;) { const s = await state(); if (s && pred(s)) return s; if (Date.now() > end) throw new Error('等不到：' + what + '，现在 ' + JSON.stringify(s)); await sleep(30) } }

// 替「已登录设备」点允许：免登录入口登录后开一条 ws，看到 login.requested 立刻允许
async function approver(base) {
  const nodeId = 'first-run-approver'
  const s = await (await fetch(base + '/v1/auth/login', { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ passphrase: '', node_id: nodeId, platform: 'web', display_name: '计时脚本', device_family: 'computer' }) })).json()
  const ws = new WebSocket(base.replace(/^http/, 'ws') + '/v1/ws'); let n = 0
  const req = (method, params = {}) => ws.send(JSON.stringify({ type: 'req', id: 'a' + n++, method, params }))
  ws.onopen = () => ws.send(JSON.stringify({ type: 'hello', connection_role: 'control', access_token: s.access_token, node_id: nodeId, platform: 'web', last_seq: 0 }))
  ws.onmessage = (m) => {
    let f; try { f = JSON.parse(m.data) } catch { return }
    if (f.type === 'ping') ws.send(JSON.stringify({ type: 'pong' }))
    if (f.type === 'hello_ok' || (f.type === 'event' && f.event === 'login.requested')) req('login_requests.list')
    // 允许要带新设备屏幕上的数字（Core 只给候选 code_choices）：从页面上读；旧 Core 直接给 code
    if (f.type === 'res' && f.ok && Array.isArray(f.result?.requests)) for (const r of f.result.requests) setTimeout(async () => {
      const code = r.code || (await page.locator('.login-code').first().textContent().catch(() => '') || '').replace(/\D/g, '')
      act('已登录设备选出数字、点「允许」'); req('login_requests.decide', { request_id: r.request_id, allow: true, code })
    }, +flag('approve-delay', 0))
  }
  return () => ws.close()
}
const stopApprover = APPROVE ? await approver(APPROVE.replace(/\/$/, '')) : null

const EARLY = flag('early', false); let early = false
const t0 = Date.now()
act('打开网址')
let err = ''
try {
  await page.goto(URL0, { waitUntil: 'commit' })
  let s = await waitFor((x) => x.screen !== 'blank', 20000, '第一屏')
  for (let guard = 0; guard < 12; guard++) {
    s = await waitFor((x) => x.screen !== 'blank' && !x.screen.startsWith('cover:') || x.screen.startsWith('cover:暂时连不上'), 90000, '可操作的一屏')
    await shot(s.screen.replace(/[^\w\u4e00-\u9fa5]/g, '_'))
    if (s.screen === 'disclosure') { act('告知页点「继续」'); await page.click('main.disclosure .btn.primary'); await waitFor((x) => x.screen !== 'disclosure', 5000, '离开告知页'); continue }
    if (s.screen === 'private') { act('说明页点「申请在已登录设备上确认」'); await page.click('.page-state button.page-state-btn'); await waitFor((x) => x.screen !== 'private', 10000, '离开说明页'); continue } // 公网入口不自动申请登录
    if (s.screen === 'approval') { await waitFor((x) => x.screen !== 'approval', 120000, '确认通过'); continue }
    if (s.screen.startsWith('prechat')) { // 连上前的聊天页：能打字；--early 时就在这里把第一句话发出去
      if (EARLY && !early && s.canType) { await page.fill('.prechat .composer-row textarea', SAY); act('连上前发出第一句话'); await page.keyboard.press('Enter'); early = true; await waitFor((x) => x.queued || !x.screen.startsWith('prechat'), 3000, '排上队'); await shot('queued') }
      await waitFor((x) => !x.screen.startsWith('prechat'), 120000, '连上'); continue
    }
    if (s.screen === 'naming') {
      if (NAMING === 'none') break
      act(NAMING === 'answer' ? '称呼页点「就这样」' : '称呼页点「跳过，用默认」')
      await page.click(NAMING === 'answer' ? 'main.naming .btn.primary' : 'main.naming .btn.ghost'); await waitFor((x) => x.screen !== 'naming', 10000, '离开称呼页'); continue
    }
    if (s.screen === 'app') {
      // 主界面出来后称呼页可能晚一拍盖上来：看 1.5 s 内会不会被盖
      const later = await waitFor((x) => x.screen !== 'app' || x.composer, 60000, '输入框可用')
      if (later.screen !== 'app') continue
      const cover = await waitFor((x) => x.screen !== 'app', 1000, '').catch(() => null); if (cover) continue // 称呼页晚一拍盖上来
      break
    }
    if (s.screen === 'first-open' || s.screen === 'welcome' || s.screen.startsWith('cover:')) break
  }
  s = await state()
  await shot('ready')
  if (s.screen === 'app' && flag('wait-doing', false)) {
    await waitFor((x) => x.doing !== '', 15000, '「正在为你做的事」卡'); await sleep(400); await shot('doing_working', true)
    await waitFor((x) => x.doing.startsWith('done'), 180000, '第一期动态写好'); await sleep(400); await shot('doing_done', true)
  } else if (s.screen === 'app' && (s.composer || early) && !flag('no-send', false)) {
    if (SHOTS && !early) { await sleep(600); await shot('first_screen') }
    if (early) { /* 连上后自动发出，不用再发 */ }
    else if (flag('starter', false) && (await page.locator('.fs-starter').count())) { act('点首屏第一条示例'); await page.locator('.fs-starter').first().click() }
    else { await page.fill('.composer-row textarea', SAY); act('发出第一句话'); await page.keyboard.press('Enter') }
    await waitFor((x) => x.replying || x.replyText, 30000, '开始回复')
    await waitFor((x) => x.replyText, 120000, '首字'); await shot('first_token')
    await waitFor((x) => x.replyText && !x.replying, 180000, '回完'); await sleep(300); await shot('reply_done', true)
  }
} catch (e) { err = String(e.message || e); await shot('error', true) }

const log = await page.evaluate(() => window.__fr || []).catch(() => [])
stopApprover?.()
await ctx.close(); await browser.close()

// 时间线：界面每次变化一行 + 脚本动作，按时间排；blocking = 整屏盖着或输入框不可用
const rows = [...log.map((x) => ({ ...x, kind: 'ui' })), ...actions.map((a) => ({ ...a, kind: 'act' }))].sort((a, b) => a.t - b.t)
const sec = (t) => ((t - t0) / 1000).toFixed(2)
const desc = (x) => [x.screen, x.composer || x.canType ? '可输入' : '不可输入', x.line && '状态行「' + x.line + '」', x.queued && '第一句话排队中', x.doing && '正在做的事 ' + x.doing, x.connbar && '连接条「' + x.connbar + '」', x.area && '页内「' + x.area + '」', x.firstScreen && `首屏示例 ${x.starters} 条`, x.nomodel && '「还没有可用的模型」条',
  x.dialog && '弹窗「' + x.dialog + '」', x.msgs ? `消息 ${x.msgs}` : '', x.replying && '回复中', x.replyText && '已出字'].filter(Boolean).join(' · ')
const lines = rows.map((x) => `| ${sec(x.t)} | ${x.kind === 'act' ? '**动作**：' + x.name : desc(x)} |`)
const first = (pred) => { const r = log.find(pred); return r ? +sec(r.t) : null }
const actAt = (re) => { const a = actions.find((x) => re.test(x.name)); return a ? +sec(a.t) : null }
const sendAt = actAt(/发出第一句话|点首屏/)
const allowAt = actAt(/点「允许」/)
const upAt = first((x) => x.screen === 'app') // 进到主界面（连上、确认通过）的时刻
const firstTok = (from) => { const r = log.find((x) => x.replyText && (x.t - t0) / 1000 >= from); return r ? +((r.t - t0) / 1000 - from).toFixed(2) : null }
const summary = {
  label: LABEL, url: URL0, started_at: new Date(t0).toISOString(), error: err || undefined,
  first_paint_s: first((x) => x.screen !== 'blank'),
  can_type_s: first((x) => x.canType), // 能打字（含连上前的聊天页）
  input_ready_s: first((x) => x.screen === 'app' && x.composer),
  allow_to_app_s: allowAt != null && upAt != null ? +(upAt - allowAt).toFixed(2) : undefined, // 别的设备点允许 → 这边进主界面
  doing_shown_s: first((x) => x.doing !== ''), doing_done_s: first((x) => x.doing.startsWith('done')),
  first_screen_s: first((x) => x.firstScreen && x.starters > 0),
  send_s: sendAt,
  // 首字：从发出算；连上前就发的（--early），从连上那一刻算（之前发不出去不是模型的时间）
  first_token_s: sendAt == null ? null : firstTok(early && upAt != null ? Math.max(sendAt, upAt) : sendAt),
  reply_done_s: sendAt == null ? null : (() => { const r = log.find((x) => x.replyText && !x.replying && (x.t - t0) / 1000 >= sendAt); return r ? +((r.t - t0) / 1000 - sendAt).toFixed(2) : null })(),
  slow_requests: net.filter((n) => n.ms > 500).sort((a, b) => b.ms - a.ms).slice(0, 8),
}
const md = `# ${LABEL || URL0}\n\n${JSON.stringify(summary, null, 1)}\n\n| 秒 | 界面 / 动作 |\n|---|---|\n${lines.join('\n')}\n`
writeFileSync(OUT + '/timeline.json', JSON.stringify({ summary, rows, net }, null, 1))
writeFileSync(OUT + '/timeline.md', md)
console.log(md)
process.exit(err ? 1 : 0)
