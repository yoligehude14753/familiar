// 干什么：「用我自己的机器」验收截图：设置根页入口、等待上线（加入码 + 安装命令）、就绪清单，浅色 / 深色各一张，存 web/screenshots/own-machine/。
// 怎么跑：cd web && npm run build && (MOCK_PASS= node mock/server.mjs &) && CHROME="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" node test/own_machine_shots.mjs
// 需要：mock Core（:18811，MOCK_PASS 空 = 免登录）、Chrome。中继 /join /wait 在页面里用假 fetch 回固定值，不连真中继。
import { spawn } from 'node:child_process'
import { mkdirSync, writeFileSync, mkdtempSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import WebSocket from 'ws'

const BASE = process.env.PAM_URL ?? 'http://127.0.0.1:18811'
const CHROME = process.env.CHROME
const PORT = Number(process.env.CDP_PORT ?? 9334)
const OUT = new URL('../screenshots/own-machine/', import.meta.url).pathname
if (!CHROME) throw new Error('需要 CHROME=<chrome 路径>')
mkdirSync(OUT, { recursive: true })
const chrome = spawn(CHROME, ['--headless', `--remote-debugging-port=${PORT}`, `--user-data-dir=${mkdtempSync(join(tmpdir(), 'om-shots-'))}`, '--hide-scrollbars', 'about:blank'], { stdio: 'ignore' })
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))
let target
for (let i = 0; i < 50 && !target; i++) { await sleep(300); try { target = (await (await fetch(`http://127.0.0.1:${PORT}/json/list`)).json()).find((t) => t.type === 'page') } catch {} }
const ws = new WebSocket(target.webSocketDebuggerUrl)
await new Promise((r) => ws.once('open', r))
let seq = 0; const pending = new Map()
ws.on('message', (m) => { const d = JSON.parse(m); if (d.id && pending.has(d.id)) { pending.get(d.id)(d); pending.delete(d.id) } })
const send = (method, params = {}) => new Promise((res, rej) => { const id = ++seq; pending.set(id, (d) => (d.error ? rej(new Error(method + ': ' + d.error.message)) : res(d.result))); ws.send(JSON.stringify({ id, method, params })) })
const evaluate = async (expr) => (await send('Runtime.evaluate', { expression: expr, awaitPromise: true, returnByValue: true })).result.value
const waitFor = async (expr, ms = 20000) => { for (let t = 0; t < ms; t += 250) { if (await evaluate(expr)) return; await sleep(250) } throw new Error('等不到：' + expr) }
const shot = async (name) => { await sleep(800); const { data } = await send('Page.captureScreenshot', { format: 'png' }); writeFileSync(OUT + name, Buffer.from(data, 'base64')); console.log('saved', OUT + name) }

// 页面脚本：假中继（/join 固定码，/wait 永远挂着）；ready=1 时预置一个自选入口看就绪清单
const STUB = `(() => { const of = window.fetch; window.fetch = async (u, o) => { u = String(u)
  if (u.endsWith('/join')) return Response.json({ code: 'J-7f3a91c2', expires_in: 1800 })
  if (u.includes('/wait?')) return new Promise(() => {})
  if (u.includes('/h/') && u.endsWith('/v1/health')) return Response.json({ ok: true, relay: true })
  return of(u, o) } })()`
const disclose = `(() => { const b = [...document.querySelectorAll('button')].find(x => x.textContent.trim() === '继续'); b && b.click(); return true })()`

await send('Page.enable'); await send('Runtime.enable')
await send('Page.addScriptToEvaluateOnNewDocument', { source: STUB })
for (const dark of [false, true]) {
  const tag = dark ? 'dark' : 'light'
  await send('Emulation.setDeviceMetricsOverride', { width: 1200, height: 800, deviceScaleFactor: 2, mobile: false })
  await send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-color-scheme', value: tag }, { name: 'prefers-reduced-motion', value: 'reduce' }] })
  await send('Page.navigate', { url: `${BASE}/#/settings` }); await sleep(600); await evaluate(disclose)
  await evaluate(`localStorage.removeItem('pam.custom_entry'); true`)
  await waitFor(`[...document.querySelectorAll('.set-row')].some(b => b.textContent.includes('用我自己的机器'))`)
  await shot(`01-settings-entry-${tag}.png`)
  await send('Page.navigate', { url: `${BASE}/#/settings?p=own-machine` }); await sleep(600); await evaluate(disclose)
  await waitFor(`[...document.querySelectorAll('button')].some(b => b.textContent.includes('生成安装命令'))`)
  await evaluate(`[...document.querySelectorAll('button')].find(b => b.textContent.includes('生成安装命令')).click(); true`)
  await waitFor(`!!document.querySelector('code') && document.body.textContent.includes('--join J-7f3a91c2')`)
  await shot(`02-waiting-${tag}.png`)
  await evaluate(`localStorage.setItem('pam.custom_entry', JSON.stringify({ url: 'https://relay.yoliyoli.uk/h/abcdefghijklmnop', host_id: 'abcdefghijklmnop', saved_at: Date.now() })); true`)
  await send('Page.navigate', { url: `${BASE}/#/settings?p=own-machine&r=${Date.now()}` }); await send('Page.reload'); await sleep(800); await evaluate(disclose)
  await waitFor(`document.body.textContent.includes('就绪检查') && !document.body.textContent.includes('检查中…')`)
  await shot(`03-readiness-${tag}.png`)
}
await evaluate(`localStorage.removeItem('pam.custom_entry'); true`)
ws.close(); chrome.kill()
process.exit(0)
