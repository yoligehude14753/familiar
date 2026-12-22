// 干什么：处理过的卡「收起 / 点开看原文」评审截图：390（手机）/ 900 两档 × 浅 / 深 × 收起 / 展开。默认存 ~/.cache/shots/card-expand/（OUT 可改）。
// 怎么跑（web/ 下）：先 npx vite --port 5199 --strictPort，再 CHROME=<Chrome 路径> node test/card-expand-shots.mjs；手机任务卡加 HASH=#phone MIN=3
// 需要：web/node_modules 里的 ws；本机 Chrome。全是夹具数据，不连 Core。
import { spawn } from 'node:child_process'
import { mkdirSync, writeFileSync, mkdtempSync, rmSync } from 'node:fs'
import { homedir, tmpdir } from 'node:os'
import { join } from 'node:path'
import WebSocket from 'ws'

const BASE = process.env.PREVIEW_URL ?? 'http://127.0.0.1:5199/test/card-expand-preview.html'
const HASH = process.env.HASH ?? '' // #phone：手机任务卡
const MIN = Number(process.env.MIN ?? 5) // 页上至少几行可展开
const CHROME = process.env.CHROME
const OUT = process.env.OUT ?? join(homedir(), '.cache/shots/card-expand/')
const PORT = Number(process.env.CDP_PORT ?? 9338)
if (!CHROME) throw new Error('需要 CHROME=<chromium 路径>')
mkdirSync(OUT, { recursive: true })
const profile = mkdtempSync(join(tmpdir(), 'card-expand-shots-'))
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
async function shot(name) {
  await sleep(600)
  const { w, h } = await evaluate(`({ w: window.innerWidth, h: Math.ceil(document.querySelector('.thread-inner').getBoundingClientRect().bottom + 24) })`)
  await send('Emulation.setDeviceMetricsOverride', { width: w, height: h, deviceScaleFactor: 2, mobile: w < 500 })
  await sleep(400)
  const { data } = await send('Page.captureScreenshot', { format: 'png' })
  writeFileSync(OUT + name, Buffer.from(data, 'base64'))
  console.log('saved', OUT + name)
}

await send('Page.enable'); await send('Runtime.enable')
try {
  for (const [w, h] of [[390, 844], [900, 900]]) {
    for (const dark of [false, true]) {
      const tag = `${w === 390 ? 'phone' : 'desktop'}-${dark ? 'dark' : 'light'}`
      await viewport(w, h, dark)
      await send('Page.navigate', { url: `${BASE}?t=${tag}${HASH}` })
      await waitFor(`document.querySelectorAll('.pw-done-toggle').length >= ${MIN}`)
      await shot(`collapsed-${tag}.png`)
      await evaluate(`(() => { document.querySelectorAll('.pw-done-toggle').forEach((b) => b.click()); return true })()`)
      await waitFor(`document.querySelectorAll('.pw-done-body').length >= ${MIN}`)
      console.log(tag, await evaluate(`JSON.stringify({ expanded: [...document.querySelectorAll('.pw-done-toggle')].map((b) => b.getAttribute('aria-expanded')) })`))
      await shot(`expanded-${tag}.png`)
      await viewport(w, h, dark)
    }
  }
} finally {
  chrome.kill()
  ws.close()
  await sleep(800)
  try { rmSync(profile, { recursive: true, force: true, maxRetries: 3 }) } catch {}
}
