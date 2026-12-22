// 干什么：「添加我的服务器」（ssh 一键装）验收截图：表单、安装进度（进行中 / 出错）、检测结果（有引擎 / 启动中 / 测试失败 / 没引擎手动填）、就绪页，浅色 / 深色各一套，
//   存仓库根 status/figma-review/own-machine/。
// 怎么跑：cd web && npm run build && (MOCK_PASS= node mock/server.mjs &) && CHROME="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" node test/add_server_shots.mjs
// 需要：mock Core（:18811，MOCK_PASS 空 = 免登录，带 models.test / models.set）、Chrome。页面里装一个假的 webkit.messageHandlers.pam（isNative() = true），
//   原生回推用 window.pamNative.setOwnMachineProgress 手动调；不连真 ssh。
import { spawn } from 'node:child_process'
import { mkdirSync, writeFileSync, mkdtempSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import WebSocket from 'ws'

const BASE = process.env.PAM_URL ?? 'http://127.0.0.1:18811'
const CHROME = process.env.CHROME
const PORT = Number(process.env.CDP_PORT ?? 9335)
const OUT = new URL('../../status/figma-review/own-machine/', import.meta.url).pathname
if (!CHROME) throw new Error('需要 CHROME=<chrome 路径>')
mkdirSync(OUT, { recursive: true })
const chrome = spawn(CHROME, ['--headless', `--remote-debugging-port=${PORT}`, `--user-data-dir=${mkdtempSync(join(tmpdir(), 'as-shots-'))}`, '--hide-scrollbars', 'about:blank'], { stdio: 'ignore' })
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))
let target
for (let i = 0; i < 50 && !target; i++) { await sleep(300); try { target = (await (await fetch(`http://127.0.0.1:${PORT}/json/list`)).json()).find((t) => t.type === 'page') } catch {} }
const ws = new WebSocket(target.webSocketDebuggerUrl)
await new Promise((r) => ws.once('open', r))
let seq = 0; const pending = new Map()
ws.on('message', (m) => { const d = JSON.parse(m); if (d.id && pending.has(d.id)) { pending.get(d.id)(d); pending.delete(d.id) } })
const send = (method, params = {}) => new Promise((res, rej) => { const id = ++seq; pending.set(id, (d) => (d.error ? rej(new Error(method + ': ' + d.error.message)) : res(d.result))); ws.send(JSON.stringify({ id, method, params })) })
const evaluate = async (expr) => { const r = await send('Runtime.evaluate', { expression: expr, awaitPromise: true, returnByValue: true }); if (r.exceptionDetails) throw new Error(expr + '\n' + JSON.stringify(r.exceptionDetails)); return r.result.value }
const waitFor = async (expr, ms = 20000) => { for (let t = 0; t < ms; t += 250) { if (await evaluate(expr)) return; await sleep(250) } throw new Error('等不到：' + expr) }
const shot = async (name, wait = 800) => { await sleep(wait); const { data } = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: true }); writeFileSync(OUT + name, Buffer.from(data, 'base64')); console.log('saved', OUT + name) }
const has = (s) => `document.body.textContent.includes(${JSON.stringify(s)})`
const click = (text) => evaluate(`(() => { const b = [...document.querySelectorAll('button')].find(x => x.textContent.trim().startsWith(${JSON.stringify(text)}) && !x.disabled); if (!b) throw new Error('没有按钮 ' + ${JSON.stringify(text)}); b.click(); return true })()`)
// React 受控输入：走原型上的 value setter 再发 input 事件
const fill = (nth, v) => evaluate(`(() => { const el = document.querySelectorAll('input.input')[${nth}]; Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(el, ${JSON.stringify(v)}); el.dispatchEvent(new Event('input', { bubbles: true })); return true })()`)
const progress = (p) => evaluate(`window.pamNative.setOwnMachineProgress(${JSON.stringify(p)}); window.__sent.length`)

// 假原生壳：postMessage 记下来、一律回 null（会话随后自动登录 mock Core）
const STUB = `window.__sent = []; window.webkit = { messageHandlers: { pam: { postMessage: (m) => { window.__sent.push(m); return Promise.resolve(null) } } } }`
const disclose = `(() => { const b = [...document.querySelectorAll('button')].find(x => x.textContent.trim() === '继续'); b && b.click(); return true })()`
const STEPS = ['连接服务器', '检查系统', '下载 Familiar', '安装并启动', '注册中继', '检测模型引擎']
const DETECT = { engines: [{ kind: 'strata', base_url: 'http://127.0.0.1:18099/v1', models: ['qwen3-8b'], state: 'running', start_cmd: '...' }, { kind: 'vllm', base_url: 'http://127.0.0.1:8000/v1', models: ['Qwen3-32B-fail'], state: 'stopped', start_cmd: '...' }],
  has_nvidia: true, gpu_info: 'NVIDIA A100 (80GB)', os: 'Ubuntu 22.04', cpu_cores: 128, mem_gb: 400, disk_free_gb: 802 }

await send('Page.enable'); await send('Runtime.enable')
await send('Page.addScriptToEvaluateOnNewDocument', { source: STUB })
const open = async () => {
  await send('Page.navigate', { url: `${BASE}/#/settings?p=add-server&r=${Date.now()}` }); await send('Page.reload'); await sleep(1000); await evaluate(disclose)
  await waitFor(has('开始配置'))
}
const toDetect = async (detect) => {
  await fill(0, '192.168.1.100'); await fill(3, 'hunter2'); await click('开始配置')
  for (let i = 0; i < 6; i++) await progress({ step: i + 1, total: 6, label: STEPS[i], ...(i === 5 ? { detectResult: detect } : {}) })
  await waitFor(has('这台机器'))
}
for (const dark of [false, true]) {
  const tag = dark ? 'dark' : 'light'
  await send('Emulation.setDeviceMetricsOverride', { width: 1200, height: 900, deviceScaleFactor: 2, mobile: false })
  await send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-color-scheme', value: tag }] })

  // 1 表单
  await open()
  await fill(0, '192.168.1.100'); await fill(3, 'hunter2')
  await shot(`01-form-${tag}.png`)

  // 2 进度：第 3 步进行中（假进度条走着）
  await click('开始配置')
  const sent = await evaluate(`JSON.stringify(window.__sent.find(m => m.type === 'ownmachine.start'))`)
  if (!sent.includes('"host":"192.168.1.100"') || !sent.includes('"port":22') || !sent.includes('"user":"root"') || !sent.includes('"password":"hunter2"')) throw new Error('ownmachine.start 参数不对：' + sent)
  for (let i = 0; i < 3; i++) await progress({ step: i + 1, total: 6, label: STEPS[i] })
  await shot(`02-progress-${tag}.png`, 2500)
  // 2b 出错 → 重试回表单，填的还在
  await progress({ step: 4, total: 6, label: '安装并启动', error: '安装失败：apt-get 返回 100（磁盘空间不足？）' })
  await waitFor(has('重试'))
  await shot(`02b-progress-error-${tag}.png`)
  await click('重试'); await waitFor(has('开始配置'))
  const kept = await evaluate(`[...document.querySelectorAll('input.input')].map(x => x.value).join('|')`)
  if (kept !== '192.168.1.100|22|root|hunter2') throw new Error('重试后表单内容丢了：' + kept)

  // 3 检测结果：一个在跑、一个未启动
  await open(); await toDetect(DETECT)
  await shot(`03-detect-${tag}.png`)
  // 3b 点「启动」→ 旋转中；再推一次检测结果 → 变绿
  await click('启动'); await waitFor(has('启动中…'))
  const se = await evaluate(`JSON.stringify(window.__sent.find(m => m.type === 'ownmachine.startEngine'))`)
  if (!se.includes('"engineBaseUrl":"http://127.0.0.1:8000/v1"')) throw new Error('startEngine 参数不对：' + se)
  await shot(`03b-detect-starting-${tag}.png`)
  await progress({ step: 6, total: 6, label: '检测模型引擎', detectResult: { ...DETECT, engines: DETECT.engines.map((e) => ({ ...e, state: 'running' })) } })
  await waitFor(`!${has('启动中…')}`)
  // 3c 选 vllm（模型名带 fail，mock 让工具调用失败）→ 失败项显示原始错误
  await evaluate(`document.querySelectorAll('input[type=radio]')[1].click(); true`)
  await click('测试并完成'); await waitFor(has('tool_choice is not supported'))
  await shot(`03c-detect-test-fail-${tag}.png`)
  // 4 选回 strata → 三项通过 → models.set → 就绪页
  await evaluate(`document.querySelectorAll('input[type=radio]')[0].click(); true`)
  await click('测试并完成'); await waitFor(has('开始使用'))
  await shot(`04-ready-${tag}.png`)

  // 3d 没引擎：手动填写
  await open(); await toDetect({ ...DETECT, engines: [] })
  await click('手动填写引擎地址'); await fill(0, 'http://10.0.0.5:8000/v1'); await fill(1, 'llama-3.1-70b')
  await shot(`03d-detect-manual-${tag}.png`)
}
// 不在壳里：提示去 Mac App
await send('Page.addScriptToEvaluateOnNewDocument', { source: 'delete window.webkit' })
await send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-color-scheme', value: 'light' }] })
await send('Page.navigate', { url: `${BASE}/#/settings?p=add-server&r=${Date.now()}` }); await send('Page.reload'); await sleep(1000); await evaluate(disclose)
await waitFor(has('请在 Mac App 中使用此功能'))
await shot('00-not-native-light.png')
ws.close(); chrome.kill()
process.exit(0)
