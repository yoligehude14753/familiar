// 干什么：选项卡 / 清单卡 / 主动卡评审截图：390（手机）/ 900（桌面）× 浅 / 深，另有「⋯ 菜单里的这类事以后不用管」一张。默认存 ~/.cache/shots/option-cards/（OUT 可改）。
// 怎么跑（web/ 下）：先 npx vite --port 5199 --strictPort（英文：VITE_LOCALE=en），再 CHROME=<Chrome 路径> node test/option-cards-shots.mjs
// 需要：web/node_modules 里的 ws；本机 Chrome。全是夹具数据，不连 Core。会检查：没有任何可点选项的那张不画、每个按钮至少 44px 高（手机）、没有横向溢出。
import { spawn } from 'node:child_process'
import { mkdirSync, writeFileSync, mkdtempSync, rmSync } from 'node:fs'
import { homedir, tmpdir } from 'node:os'
import { join } from 'node:path'
import WebSocket from 'ws'

const BASE = process.env.PREVIEW_URL ?? 'http://127.0.0.1:5199/test/option-cards-preview.html'
const CHROME = process.env.CHROME
const OUT = process.env.OUT ?? join(homedir(), '.cache/shots/option-cards/')
const PORT = Number(process.env.CDP_PORT ?? 9348)
if (!CHROME) throw new Error('需要 CHROME=<chromium 路径>')
mkdirSync(OUT, { recursive: true })
const profile = mkdtempSync(join(tmpdir(), 'option-cards-shots-'))
const chrome = spawn(CHROME, ['--headless=new', '--no-sandbox', `--remote-debugging-port=${PORT}`, `--user-data-dir=${profile}`, '--hide-scrollbars', 'about:blank'], { stdio: 'ignore' })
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
let bad = 0
const check = (ok, what) => { console.log(ok ? 'OK  ' : 'FAIL', what); if (!ok) bad++ }

await send('Page.enable'); await send('Runtime.enable')
try {
  for (const [w, h] of [[390, 844], [900, 900]]) {
    for (const dark of [false, true]) {
      const tag = `${w === 390 ? 'phone' : 'desktop'}-${dark ? 'dark' : 'light'}`
      await viewport(w, h, dark)
      await send('Page.navigate', { url: `${BASE}?t=${tag}` })
      await waitFor(`document.querySelectorAll('[data-case] .options, [data-case] .pw-card').length >= 8`)
      const r = JSON.parse(await evaluate(`JSON.stringify({
        emptyDrawn: !!document.querySelector('[data-case=a7] .options'),
        overflow: document.documentElement.scrollWidth > window.innerWidth + 1,
        optMin: Math.min(...[...document.querySelectorAll('.options .opt')].map((b) => b.getBoundingClientRect().height)),
        btnMin: Math.min(...[...document.querySelectorAll('.pw-actions .btn')].map((b) => b.getBoundingClientRect().height)),
        longFull: document.querySelector('[data-case=c4] .pw-lines')?.innerText.includes('下单前我会再让你确认一次金额'),
        longBtn: !!document.querySelector('[data-case=c4] .pw-actions') && document.querySelector('[data-case=c4] .pw-actions').getBoundingClientRect().right <= window.innerWidth + 1,
      })`))
      console.log(tag, JSON.stringify(r))
      check(!r.emptyDrawn, `${tag}: 没有可点选项的选项卡不画`)
      check(!r.overflow, `${tag}: 没有横向溢出`)
      if (w < 500) { check(r.optMin >= 44, `${tag}: 选项高度 ≥ 44（${r.optMin}）`); check(r.btnMin >= 44, `${tag}: 主动卡按钮高度 ≥ 44（${r.btnMin}）`) }
      check(r.longFull, `${tag}: 很长的一句整段显示、不截断`)
      check(r.longBtn, `${tag}: 长文字按钮换行、不出屏`)
      await shot(`cards-${tag}.png`)
      // ⋯ 菜单：右键（触屏长按走同一个菜单）在只有主动卡的那条消息上
      await evaluate(`(() => { const el = document.querySelector('[data-case=menu] .bubble-wrap, [data-case=menu] .bubble-row'); const b = (el || document.querySelector('[data-case=menu] .bubble')).getBoundingClientRect();
        (el || document.querySelector('[data-case=menu] .bubble')).dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: b.left + 40, clientY: b.top + 20 })); return true })()`)
      await sleep(500)
      const menu = await evaluate(`document.body.innerText.includes(${JSON.stringify('这类事以后不用管')}) && !!document.querySelector('[role=menu]')`)
      const onCard = await evaluate(`!!document.querySelector('[data-case=c1] .pw-card')?.innerText.includes(${JSON.stringify('这类事以后不用管')})`)
      check(menu, `${tag}: ⋯ 菜单里有「这类事以后不用管」`)
      check(!onCard, `${tag}: 卡上没有「这类事以后不用管」`)
      // 菜单是贴视口的浮层：把视口拉到整页高再截，才有菜单
      await send('Emulation.setDeviceMetricsOverride', { width: w, height: await evaluate('Math.ceil(document.documentElement.scrollHeight)'), deviceScaleFactor: 1, mobile: w < 500 })
      await sleep(500)
      const { data } = await send('Page.captureScreenshot', { format: 'png' })
      writeFileSync(OUT + `menu-${tag}.png`, Buffer.from(data, 'base64')); console.log('saved', OUT + `menu-${tag}.png`)
    }
  }
} finally {
  chrome.kill()
  ws.close()
  await sleep(800)
  try { rmSync(profile, { recursive: true, force: true, maxRetries: 3 }) } catch {}
}
console.log(bad ? `FAILED ${bad}` : 'ALL OK')
process.exit(bad ? 1 : 0)
