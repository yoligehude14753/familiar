// 干什么：真浏览器（Chromium）里跑真 CoreClient，对两台本机假 Core（Node ws）验证入口并发赛跑（happy eyeballs）：
//   场景 1：首选入口握手慢（hello_ok 要 6 s）、下一条入口快 → 约 1.5 s 并发起下一条、连上的是下一条、首选 socket 被关，总耗时远小于 6 s；
//   场景 2：首选入口快 → 下一条入口从不被连。
//   用真浏览器的 WebSocket / fetch / 计时器，默认参数（NET.raceDelayMs 1.5 s、握手上限 20 s），不改任何常量。
// 怎么跑（daheng 上，web/ 已 npm ci；本机不跑）：
//   cd web && PW=<playwright-core 目录> CHROME=/usr/bin/chromium-browser node test/conn_race_browser.mjs
// 需要：web/node_modules（rolldown、ws）、playwright-core + Chromium。只连回环地址的假 Core，不连任何线上入口。
import { createRequire } from 'node:module'
import http from 'node:http'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { execFileSync } from 'node:child_process'
import assert from 'node:assert/strict'

const web = path.resolve(path.dirname(new URL(import.meta.url).pathname), '..')
const { WebSocketServer } = createRequire(path.join(web, 'package.json'))('ws')
const { chromium } = createRequire(import.meta.url)(process.env.PW || 'playwright-core')

const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'conn-race-'))
const bundle = path.join(tmp, 'page.js')
execFileSync(path.join(web, 'node_modules/.bin/rolldown'), [path.join(web, 'test/conn_race_page.ts'), '--file', bundle, '--platform', 'browser', '--format', 'iife', '--module-types', '.css=empty'], { stdio: 'inherit', cwd: web })

/** 假 Core：health 通（healthOk）或直接掐连接；WS 在 helloDelayMs 后回 hello_ok；记连接数和关闭 */
function fakeCore(name, { helloDelayMs, healthOk = true }) {
  const st = { name, conns: 0, closed: 0, hellos: 0 }
  const server = http.createServer((req, res) => {
    if (req.url?.startsWith('/v1/health') && healthOk) { res.writeHead(200, { 'content-type': 'application/json', 'access-control-allow-origin': '*' }); res.end('{"role":"primary"}'); return }
    req.socket.destroy()
  })
  const wss = new WebSocketServer({ server, path: '/v1/ws' })
  wss.on('connection', (ws) => {
    st.conns++
    ws.on('close', () => { st.closed++ })
    ws.on('message', (raw) => {
      const f = JSON.parse(String(raw))
      if (f.type === 'hello') { st.hellos++; setTimeout(() => { if (ws.readyState === 1) ws.send(JSON.stringify({ type: 'hello_ok', core_id: 'c1', seq: 0, role: 'primary' })) }, helloDelayMs) }
      else if (f.type === 'ping') ws.send(JSON.stringify({ type: 'pong' }))
      else if (f.type === 'req') ws.send(JSON.stringify({ type: 'res', id: f.id, ok: true, result: {} }))
    })
  })
  return new Promise((resolve) => server.listen(0, '127.0.0.1', () => resolve({ st, server, wss, url: `http://127.0.0.1:${server.address().port}` })))
}
const pageServer = await new Promise((resolve) => {
  const s = http.createServer((req, res) => {
    if (req.url === '/page.js') { res.writeHead(200, { 'content-type': 'text/javascript' }); res.end(fs.readFileSync(bundle)); return }
    res.writeHead(200, { 'content-type': 'text/html' }); res.end('<!doctype html><html><body><script src="/page.js"></script></body></html>')
  })
  s.listen(0, '127.0.0.1', () => resolve(s))
})
const pageUrl = `http://127.0.0.1:${pageServer.address().port}/`

const sleep = (ms) => new Promise((r) => setTimeout(r, ms))
const browser = await chromium.launch({ executablePath: process.env.CHROME || undefined, args: ['--no-sandbox'] })
const results = []
async function scenario(label, primaryOpts, altOpts, check) {
  const a = await fakeCore('primary', primaryOpts), b = await fakeCore('alt', altOpts)
  const ctx = await browser.newContext(); const page = await ctx.newPage()
  page.on('pageerror', (e) => console.log('  [pageerror]', String(e).slice(0, 200)))
  await page.goto(pageUrl)
  const session = { access_token: 'pat_a', refresh_token: 'prt_a', expires_in: 3600, owner_id: 'o', base: a.url, node_id: 'n', saved_at: 0, roster: [{ core_id: 'c1', url: b.url, priority: 1 }] }
  const t0 = Date.now()
  await page.evaluate((s) => window.__start(s), session)
  let s = {}
  while (Date.now() - t0 < 15000) { s = await page.evaluate(() => window.__state()); if (s.state === 'connected') break; await sleep(50) }
  const took = Date.now() - t0
  await sleep(1500) // 让赛跑的收尾（关输家）和迟到的 hello_ok 都落地
  const after = await page.evaluate(() => window.__state())
  console.log(`${label}：连上 ${s.state === 'connected'}，用了 ${took} ms，via=${after.via}；primary conns=${a.st.conns} closed=${a.st.closed} hellos=${a.st.hellos}；alt conns=${b.st.conns} hellos=${b.st.hellos}`)
  check({ took, s, after, a: a.st, b: b.st, aUrl: a.url, bUrl: b.url })
  results.push(label)
  await ctx.close()
  for (const x of [a, b]) { x.wss.close(); x.server.closeAllConnections?.(); x.server.close() }
}

try {
  await scenario('场景 1 首选握手慢 6 s、下一条快（health：首选通、下一条不通，选路必选首选）', { helloDelayMs: 6000 }, { helloDelayMs: 0, healthOk: false }, ({ took, s, after, a, b, bUrl }) => {
    assert.equal(s.state, 'connected', '没连上')
    assert.ok(took >= 1300 && took < 4000, `应在赛跑延迟（1.5 s）之后、远早于首选的 6 s 连上：${took} ms`)
    assert.equal(after.via, bUrl, '连上的应是下一条入口')
    assert.equal(b.conns, 1)
    assert.ok(a.closed >= 1, '输掉的首选 socket 没被关')
    assert.equal(after.state, 'connected', '首选迟到的 hello_ok 不该改变结果')
  })
  await scenario('场景 2 首选快：下一条从不被连', { helloDelayMs: 0 }, { helloDelayMs: 0, healthOk: false }, ({ s, after, a, b, aUrl }) => {
    assert.equal(s.state, 'connected')
    assert.equal(after.via, aUrl)
    assert.equal(a.conns, 1)
    assert.equal(b.conns, 0, '首选已握手成功，下一条不该被连')
  })
  console.log(`BROWSER PASS ${results.length}/2`)
} catch (e) {
  console.log('BROWSER FAIL', e?.message ?? e)
  process.exitCode = 1
} finally {
  await browser.close(); pageServer.close(); fs.rmSync(tmp, { recursive: true, force: true })
  setTimeout(() => process.exit(process.exitCode ?? 0), 200)
}
