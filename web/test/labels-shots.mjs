// 干什么：聊天里消息顶上的标签（components/MsgLabel.tsx）评审截图：390（手机）/ 900 两档 × 浅 / 深 × 中 / 英，外加单独两张（一条目标消息、一张主动卡）。
// 怎么跑（web/ 下）：先 npx vite --port 5199 --strictPort，再 CHROME=<Chrome 路径> node test/labels-shots.mjs；默认存 ~/.cache/shots/labels/（OUT 可改）
// 需要：web/node_modules 里的 ws；本机 Chrome。全是夹具数据（test/labels-preview.tsx），不连 Core。
import { spawn } from 'node:child_process'
import { mkdirSync, writeFileSync, mkdtempSync, rmSync } from 'node:fs'
import { homedir, tmpdir } from 'node:os'
import { join } from 'node:path'
import WebSocket from 'ws'

const BASE = process.env.PREVIEW_URL ?? 'http://127.0.0.1:5199/test/labels-preview.html'
const CHROME = process.env.CHROME
const OUT = process.env.OUT ?? join(homedir(), '.cache/shots/labels/')
const PORT = Number(process.env.CDP_PORT ?? 9338)
if (!CHROME) throw new Error('需要 CHROME=<chromium 路径>')
mkdirSync(OUT, { recursive: true })
const profile = mkdtempSync(join(tmpdir(), 'labels-shots-'))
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
  await send('Emulation.setTouchEmulationEnabled', { enabled: width < 500, maxTouchPoints: 5 }) // 手机是触屏（hover: none）：气泡旁不留操作栏的 88px，宽度才和真机一样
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
const open = async (q, hash) => {
  await send('Page.navigate', { url: 'about:blank' })
  await send('Page.navigate', { url: `${BASE}?${q}${hash}` })
  await waitFor(`document.querySelectorAll('.msg-label').length >= 1`)
}
try {
  for (const [w, h] of [[390, 844], [900, 900]]) {
    for (const dark of [false, true]) {
      const tag = `${w === 390 ? 'phone' : 'desktop'}-${dark ? 'dark' : 'light'}`
      for (const [lang, hash] of [['zh', ''], ['en', '#en']]) {
        await viewport(w, h, dark)
        await open(`t=${tag}`, hash)
        // 自查：标签不比气泡 / 卡片的最大宽度宽、左缘和下面那块对齐、标题省略时不把状态挤出去；有链的：每一段都在标签里面、折了几行
        console.log(tag, lang, await evaluate(`JSON.stringify([...document.querySelectorAll('.msg.assistant')].filter((m) => m.querySelector('.msg-label')).map((m) => {
          const l = m.querySelector('.msg-label').getBoundingClientRect(); const b = (m.querySelector('.bubble') || m.querySelector('.card-slot')).getBoundingClientRect()
          const s = m.querySelector('.msg-label-status'); const segs = [...m.querySelectorAll('.msg-label-seg, .msg-label-main')].map((x) => x.getBoundingClientRect())
          return { w: Math.round(l.width), below: Math.round(b.width), left: Math.round(l.left - b.left), over: l.right > m.getBoundingClientRect().right + 0.5,
            status_in: !s || s.getBoundingClientRect().right <= l.right + 1,
            ...(segs.length ? { segs_in: segs.every((r) => r.left >= l.left - 1 && r.right <= l.right + 1), lines: new Set(segs.map((r) => Math.round(r.top + r.height / 2))).size } : {}) }
        }))`))
        await shot(`all-${lang}-${tag}.png`)
      }
      for (const [name, only] of [['goal-message', 0], ['proactive-card', 3], ['task-under-goal', 5], ['chain-long', 11]]) {
        await viewport(w, h, dark)
        await open(`t=${tag}&only=${only}`, '')
        await shot(`${name}-${tag}.png`)
      }
    }
  }
} finally {
  chrome.kill()
  ws.close()
  await sleep(800)
  try { rmSync(profile, { recursive: true, force: true, maxRetries: 3 }) } catch {}
}
