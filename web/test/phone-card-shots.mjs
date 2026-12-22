// 干什么：手机任务卡（docs/design/phone-card.md）设计评审截图：390 / 900 / 1440 三档 × 浅 / 深，
//   gallery-*：各状态卡面（已完成那张点开「查看过程」）；chat-*：接进聊天页以后的样子。存 ~/.cache/shots/phone-card/。
// 怎么跑（web/ 下）：先 npx vite --port 5199 --strictPort，再 CHROME=<Chrome 路径> node test/phone-card-shots.mjs
// 需要：web/node_modules 里的 ws；本机 Chrome。全是夹具数据，不连 Core、不碰手机。
import { spawn } from 'node:child_process'
import { mkdirSync, writeFileSync, mkdtempSync, rmSync } from 'node:fs'
import { homedir, tmpdir } from 'node:os'
import { join } from 'node:path'
import WebSocket from 'ws'

const BASE = process.env.PREVIEW_URL ?? 'http://127.0.0.1:5199/test/phone-card-preview.html'
const CHROME = process.env.CHROME
const OUT = join(homedir(), '.cache/shots/phone-card/')
const PORT = Number(process.env.CDP_PORT ?? 9337)
if (!CHROME) throw new Error('需要 CHROME=<chromium 路径>')
mkdirSync(OUT, { recursive: true })
const profile = mkdtempSync(join(tmpdir(), 'phone-card-shots-'))
const chrome = spawn(CHROME, ['--headless=new', `--remote-debugging-port=${PORT}`, `--user-data-dir=${profile}`, '--hide-scrollbars', 'about:blank'], { stdio: 'ignore' })
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))
let target
for (let i = 0; i < 60 && !target; i++) {
  await sleep(300)
  try { target = (await (await fetch(`http://127.0.0.1:${PORT}/json/list`)).json()).find((t) => t.type === 'page') } catch {}
}
const ws = new WebSocket(target.webSocketDebuggerUrl)
await new Promise((r) => ws.once('open', r))
let seq = 0
const pending = new Map()
ws.on('message', (m) => { const d = JSON.parse(m); if (d.id && pending.has(d.id)) { pending.get(d.id)(d); pending.delete(d.id) } })
const send = (method, params = {}) => new Promise((resolve, reject) => { const id = ++seq; pending.set(id, (d) => (d.error ? reject(new Error(method + ': ' + d.error.message)) : resolve(d.result))); ws.send(JSON.stringify({ id, method, params })) })
const evaluate = async (expr) => (await send('Runtime.evaluate', { expression: expr, awaitPromise: true, returnByValue: true })).result.value
const waitFor = async (expr, ms = 20000) => { for (let t = 0; t < ms; t += 250) { if (await evaluate(expr)) return; await sleep(250) } throw new Error('等不到：' + expr) }

async function viewport(width, height, dark) {
  await send('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: 2, mobile: width < 500 })
  await send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-color-scheme', value: dark ? 'dark' : 'light' }, { name: 'prefers-reduced-motion', value: 'reduce' }] })
}
async function shot(name, full) {
  await sleep(900)
  if (full) { // 页面样式把高度锁在视口里：按内容高度撑开再拍
    const { w, h } = await evaluate(`({ w: window.innerWidth, h: Math.ceil(document.querySelector('.thread-inner').getBoundingClientRect().bottom + 24) })`)
    await send('Emulation.setDeviceMetricsOverride', { width: w, height: h, deviceScaleFactor: 2, mobile: w < 500 })
    await sleep(500)
  }
  const { data } = await send('Page.captureScreenshot', { format: 'png' })
  writeFileSync(OUT + name, Buffer.from(data, 'base64'))
  console.log('saved', OUT + name)
}

await send('Page.enable'); await send('Runtime.enable')
await send('Emulation.setFocusEmulationEnabled', { enabled: true }) // 卡只在窗口有焦点时取画面
try {
  const sizes = [[390, 844], [900, 900], [1440, 900]].flatMap(([w, h]) => [false, true].map((dark) => [w, h, dark, `${w}-${dark ? 'dark' : 'light'}`]))
  for (const [w, h, dark, tag] of sizes) {
    await viewport(w, h, dark)
    await send('Page.navigate', { url: `${BASE}?t=${tag}#gallery` })
    await waitFor(`document.querySelectorAll('.phone-card').length >= 8`)
    await waitFor(`!!document.querySelector('.phone-card .ph-screen img')`, 8000).catch(() => console.log(tag, '没等到画面'))
    await evaluate(`(() => { const b = [...document.querySelectorAll('.phone-card.ended .ph-toggle')][0]; b && b.click(); return true })()`)
    await shot(`gallery-${tag}.png`, true)
  }
  for (const [w, h, dark, tag] of sizes) {
    await viewport(w, h, dark)
    await send('Page.navigate', { url: `${BASE}?t=${tag}#/chat` })
    await sleep(600)
    await waitFor(`document.querySelectorAll('.phone-card').length >= 3`)
    await evaluate(`(() => { const t = document.querySelector('.thread'); if (t) t.scrollTop = t.scrollHeight; return true })()`)
    await shot(`chat-${tag}.png`, false)
    console.log(tag, await evaluate(`JSON.stringify({ cards: document.querySelectorAll('.phone-card').length, activity: document.querySelectorAll('.tool-activity').length })`))
  }
} finally {
  chrome.kill()
  ws.close()
  await sleep(800)
  try { rmSync(profile, { recursive: true, force: true, maxRetries: 3 }) } catch {}
}
