// 干什么：灵感入口与弹层设计评审截图（照 Today，Figma「10b」）：1440 / 1000 / 375 三档 × 浅/深，主聊天悬浮按钮、弹层（桌面悬停一张卡）、搜索、详情，存 web/screenshots/inspiration-redesign/；同时打印悬浮按钮与 Composer、侧栏的位置关系。
// 怎么跑（web/ 下，先起临时 Core 托管 web/dist）：PAM_URL=http://127.0.0.1:18871 CHROME=<chrome-headless-shell 路径> node test/inspiration-shots.mjs
// 需要：web/node_modules 里的 ws；本机 Chromium（headless shell 即可）；临时数据目录的 Core，不用真实数据。
import { spawn } from 'node:child_process'
import { mkdirSync, writeFileSync, mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import WebSocket from 'ws'

const BASE = process.env.PAM_URL ?? 'http://127.0.0.1:18871'
const CHROME = process.env.CHROME
const OUT = new URL('../screenshots/inspiration-redesign/', import.meta.url).pathname
const PORT = Number(process.env.CDP_PORT ?? 9333)
if (!CHROME) throw new Error('需要 CHROME=<chromium 路径>')
mkdirSync(OUT, { recursive: true })
const profile = mkdtempSync(join(tmpdir(), 'insp-shots-'))
const chrome = spawn(CHROME, ['--headless', `--remote-debugging-port=${PORT}`, `--user-data-dir=${profile}`, '--hide-scrollbars', '--force-device-scale-factor=2', 'about:blank'], { stdio: 'ignore' })
const sleep = (ms) => new Promise(r => setTimeout(r, ms))

let target
for (let i = 0; i < 50 && !target; i++) {
  await sleep(300)
  try { target = (await (await fetch(`http://127.0.0.1:${PORT}/json/list`)).json()).find(t => t.type === 'page') } catch {}
}
const ws = new WebSocket(target.webSocketDebuggerUrl)
await new Promise(r => ws.once('open', r))
let seq = 0
const pending = new Map()
ws.on('message', (m) => { const d = JSON.parse(m); if (d.id && pending.has(d.id)) { pending.get(d.id)(d); pending.delete(d.id) } })
const send = (method, params = {}) => new Promise((resolve, reject) => { const id = ++seq; pending.set(id, d => d.error ? reject(new Error(method + ': ' + d.error.message)) : resolve(d.result)); ws.send(JSON.stringify({ id, method, params })) })
const evaluate = async (expr) => (await send('Runtime.evaluate', { expression: expr, awaitPromise: true, returnByValue: true })).result.value
const waitFor = async (expr, ms = 60000) => { for (let t = 0; t < ms; t += 250) { if (await evaluate(expr)) return; await sleep(250) } throw new Error('等不到：' + expr) }

async function viewport(width, height, dark, mobile = false) {
  await send('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: 2, mobile })
  await send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-color-scheme', value: dark ? 'dark' : 'light' }, { name: 'prefers-reduced-motion', value: 'reduce' }] })
}
async function shot(name) {
  // headless shell 里形象 SVG 动画层会盖过弹层遮罩（真 Chromium 正常），截图时用 reduced-motion 关掉动画
  await sleep(1500)
  const { data } = await send('Page.captureScreenshot', { format: 'png' })
  writeFileSync(OUT + name, Buffer.from(data, 'base64'))
  console.log('saved', name)
}
async function open(hash) {
  await send('Page.navigate', { url: `${BASE}/${hash}` })
  await sleep(500)
  await evaluate(`(() => { const b = [...document.querySelectorAll('button')].find(x => x.textContent.trim() === '继续'); b && b.click(); return true })()`)
  await waitFor(`!!document.querySelector('.composer')`)
  // 推荐灵感加载完再拍（没加载完时聊天网格少一行，输入框会落到中间，不是这次改的）
  await waitFor(`!!document.querySelector('.inspiration-recommendations .insp-card')`, 8000).catch(() => {})
}
const isDark = () => evaluate(`document.documentElement.classList.contains('dark') || document.body.classList.contains('dark')`)

await send('Page.enable'); await send('Runtime.enable')
// 主聊天先有一条消息（空聊天时输入框居中，看不出悬浮按钮贴 Composer 的样子）
await viewport(1440, 900, false)
await open('#/chat')
await evaluate(`(async () => { const ta = document.querySelector('.composer textarea'); const set = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set; set.call(ta, '帮我把这周做的事整理成周报'); ta.dispatchEvent(new Event('input', { bubbles: true })); await new Promise(r => setTimeout(r, 100)); ta.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true })); return true })()`)
await sleep(3000)
const hover = async (sel) => { const r = await evaluate(`(() => { const b = document.querySelector('${sel}').getBoundingClientRect(); return { x: b.x + 30, y: b.y + 30 } })()`); await send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: r.x, y: r.y }) }
// 真鼠标点击（JS .click() 之后自动聚焦会被当成键盘操作，关闭按钮带焦点环，和真实使用不一样）
const click = async (sel) => { const r = await evaluate(`(() => { const b = document.querySelector('${sel}').getBoundingClientRect(); return { x: b.x + b.width / 2, y: b.y + Math.min(b.height / 2, 30) } })()`); for (const type of ['mousePressed', 'mouseReleased']) await send('Input.dispatchMouseEvent', { type, x: r.x, y: r.y, button: 'left', clickCount: 1 }) }
const geom = () => evaluate(`(() => { const f = document.querySelector('.insp-fab')?.getBoundingClientRect(), c = document.querySelector('.composer')?.getBoundingClientRect(), s = document.querySelector('.sidebar')?.getBoundingClientRect(); return JSON.stringify({ fabRight: f?.right, composerRight: c?.right, gap: c && f ? Math.round(c.top - f.bottom) : null, fabLeft: f?.left, sidebarRight: s?.right ?? 0 }) })()`)
for (const [w, h, mobile] of [[1440, 900, false], [1000, 760, false], [375, 812, true]]) {
  for (const dark of [false, true]) {
    const tag = `${w}-${dark ? 'dark' : 'light'}`
    await viewport(w, h, dark, mobile)
    await open('#/chat')
    await waitFor(`!!document.querySelector('.insp-fab')`)
    console.log(tag, 'geom', await geom())
    await shot(`01-chat-fab-${tag}.png`)
    await click('.insp-fab')
    await waitFor(`document.querySelectorAll('.dialog.insp-sheet .insp-card').length > 0`)
    await sleep(800)
    if (!mobile) await hover('.dialog.insp-sheet .insp-section:nth-of-type(2) .insp-card')
    await shot(`02-sheet-${tag}.png`)
    if (!dark) {
      await evaluate(`[...document.querySelectorAll('.dialog.insp-sheet .dialog-head .icon-btn')].pop().click()`)
      await sleep(300)
      await evaluate(`(() => { const i = document.querySelector('.insp-search input'); const set = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set; set.call(i, '销售'); i.dispatchEvent(new Event('input', { bubbles: true })); return true })()`)
      await shot(`03-search-${tag}.png`)
      await evaluate(`[...document.querySelectorAll('.dialog.insp-sheet .dialog-head .icon-btn')].pop().click()`)
    }
    await evaluate(`(document.querySelector('.dialog.insp-sheet').scrollTop = 0, true)`)
    await click('.dialog.insp-sheet .insp-card .insp-card-intro')
    await waitFor(`!!document.querySelector('.insp-detail')`)
    await waitFor(`[...document.querySelectorAll('.insp-detail img')].every(i => i.complete)`)
    await shot(`04-detail-${tag}.png`)
  }
}

ws.close()
await new Promise(r => { chrome.once('exit', r); chrome.kill() })
rmSync(profile, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 })
