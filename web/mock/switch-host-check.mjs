// 用真实 Chromium 点击设置里的「接上」，核对候选握手、保存和切换顺序。
// 在 web/ 执行 PW=/path/to/playwright-core CHROME=/path/to/chrome node mock/switch-host-check.mjs。
// 需要中文 dist 和 web/node_modules。两个 mock 均使用回环随机端口，每例独立浏览器上下文。
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { EventEmitter, once } from 'node:events'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'

const { chromium } = createRequire(import.meta.url)(process.env.PW || 'playwright-core')
const timeout = 10000
const children = []
async function mock(id) {
  const core = `fixture-${id}`
  const child = spawn(process.execPath, [fileURLToPath(new URL('server.mjs', import.meta.url))], {
    env: { ...process.env, PORT: '0', MOCK_CORE_ID: core, MOCK_PASS: core }, stdio: ['ignore', 'pipe', 'inherit'],
  })
  children.push(child)
  const base = await Promise.race([
    once(child.stdout, 'data').then(([s]) => String(s).match(/http:\/\/127\.0\.0\.1:\d+/)?.[0]),
    once(child, 'exit').then(() => { throw Error(`${core} 未启动`) }),
  ])
  assert(base && new URL(base).port, '缺少本次 mock 端口')
  const r = await fetch(`${base}/v1/auth/login`, {
    method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ passphrase: core }),
  })
  assert.equal(r.status, 200)
  const login = { ...await r.json(), host_id: id.repeat(16), device_secret: `device-${id}`, roster: [] }
  return { base, core, login, ws: base.replace('http:', 'ws:') + '/v1/ws' }
}

let browser
try {
  const [a, b] = await Promise.all([mock('a'), mock('b')])
  browser = await chromium.launch({ executablePath: process.env.CHROME, args: ['--disable-background-networking', '--no-proxy-server'] })
  for (const mode of ['拒连', '身份不符', '握手超时', '返回取消', '保存失败', '成功']) {
    const saved_at = Date.now()
    const session = { ...a.login, base: a.base, node_id: 'switch-fixture', saved_at,
      custom_entry: { url: a.base, host_id: a.login.host_id, saved_at } }
    const initial = { 'pam.session': JSON.stringify(session), 'pam.node_id': session.node_id,
      'pam.device_secret': session.device_secret, 'pam.disclosure_v1': '1', 'pam.naming_asked': '1' }
    const ctx = await browser.newContext({ serviceWorkers: 'block', viewport: { width: 1200, height: 800 },
      storageState: { cookies: [], origins: [{ origin: a.base, localStorage: Object.entries(initial).map(([name, value]) => ({ name, value })) }] } })
    const events = new EventEmitter()
    const next = (name, limit = timeout) => once(events, name, { signal: AbortSignal.timeout(limit) })
    const errors = [], readers = []
    let aClosed = false, logins = 0
    try {
      await ctx.route('**/*', route => {
        const req = route.request(), u = new URL(req.url())
        if (u.origin === b.base && u.pathname === '/v1/auth/login' && req.method() === 'POST') {
          logins++
          return route.fulfill({ status: 200, json: b.login, headers: { 'access-control-allow-origin': a.base } })
        }
        return u.origin === a.base || u.origin === b.base ? route.continue() : route.abort()
      })
      // mock 默认不报 host_id。保留两端真实令牌校验和 RPC，只截住 B 的控制握手，检查发布前状态。
      await ctx.routeWebSocket('**/*', ws => {
        const host = [a, b].find(h => h.ws === ws.url())
        if (!host) return ws.close()
        const server = ws.connectToServer()
        let hello
        ws.onMessage(raw => {
          const f = JSON.parse(raw)
          if (f.type === 'hello') {
            hello = f
            if (f.connection_role === 'reader') readers.push(host.core)
          }
          server.send(raw)
        })
        ws.onClose(() => {
          if (host === a && hello?.connection_role === 'reader') aClosed = true
          if (host === b && hello?.connection_role === 'control') events.emit('cancelled')
          return server.close()
        })
        server.onMessage(raw => {
          const f = JSON.parse(raw)
          if (f.type !== 'hello_ok') return ws.send(raw)
          const reply = () => ws.send(JSON.stringify({ ...f, host_id: host === b && mode === '身份不符' ? 'cccccccccccccccc' : host.login.host_id }))
          if (host === b && hello.connection_role === 'control') events.emit('candidate', { ws, hello, reply })
          else reply()
        })
      })
      const page = await ctx.newPage()
      page.on('pageerror', e => errors.push(e.message))
      page.setDefaultTimeout(timeout)
      await page.goto(`${a.base}/#/settings?p=own-machine`)
      const online = host => page.getByText(`${new URL(host.base).host} · 在线`, { exact: true }).waitFor()
      await online(a)
      const input = page.getByLabel('加入链接或地址')
      const toggle = page.getByRole('switch', { name: '自动把当前记忆与聊天带到新主机' })
      await toggle.click()
      assert.equal(await toggle.getAttribute('aria-checked'), 'false')
      await input.fill(b.base)
      await page.evaluate(fail => {
        window.bindingWrites = []
        const set = Storage.prototype.setItem
        Storage.prototype.setItem = function (key, value) {
          if (this === localStorage && (key === 'pam.session' || key === 'pam.custom_entry')) {
            window.bindingWrites.push(key)
            if (fail && key === 'pam.session') throw new DOMException('fixture', 'QuotaExceededError')
          }
          return set.call(this, key, value)
        }
      }, mode === '保存失败')
      const read = () => page.evaluate(() => ({ session: JSON.parse(localStorage.getItem('pam.session')),
        legacy: localStorage.getItem('pam.custom_entry'), device: localStorage.getItem('pam.device_secret'),
        core: localStorage.getItem('pam.lastcore'), writes: window.bindingWrites }))
      const before = await read()
      assert.deepEqual(before, { session, legacy: null, device: session.device_secret, core: a.core, writes: [] })
      const [[candidate]] = await Promise.all([next('candidate'), page.getByRole('button', { name: '接上', exact: true }).click()])
      assert.equal(logins, 1)
      assert.equal(candidate.hello.bound, b.login.host_id)
      assert.deepEqual(await read(), before, 'B 尚未握手时已写入')
      assert.deepEqual(readers, [a.core])
      assert.equal(aClosed, false)
      if (mode === '返回取消') {
        // 回环握手 6 秒会自行超时，必须在此之前看到页面主动关闭候选连接。
        await Promise.all([next('cancelled', 3000), page.locator('.sb-set-back').click()])
        await input.waitFor({ state: 'detached' })
      } else {
        if (mode === '拒连') await candidate.ws.close({ code: 1011, reason: 'fixture' })
        else if (mode !== '握手超时') candidate.reply()
        if (mode === '成功') {
          await online(b)
          assert.equal(await input.inputValue(), '')
          const result = await read()
          const s = result.session
          assert.deepEqual(result.writes, ['pam.session'])
          assert.equal(result.legacy, null)
          assert.equal(result.core, b.core)
          assert.equal(result.device, b.login.device_secret)
          assert.deepEqual(s, { ...b.login, base: b.base, node_id: session.node_id, saved_at: s.saved_at,
            custom_entry: { url: b.base, host_id: b.login.host_id, saved_at: s.saved_at } })
          assert.deepEqual(readers, [a.core, b.core])
          assert.equal(aClosed, true)
        } else {
          const alert = page.locator('#page .om-note[role=alert]')
          await alert.waitFor()
          assert.match(await alert.innerText(), mode === '保存失败' ? /保存连接设置/ : mode === '身份不符' ? /身份与登录信息不符/ : mode === '握手超时' ? /等了太久没有回应/ : /连不上 Familiar/)
          assert.equal(await input.inputValue(), b.base)
          assert.equal(await input.isEditable(), true)
          await online(a)
        }
      }
      if (mode !== '成功') {
        assert.deepEqual(await read(), { ...before, writes: mode === '保存失败' ? ['pam.session'] : [] })
        assert.deepEqual(readers, [a.core])
        assert.equal(aClosed, false)
      }
      assert.deepEqual(errors, [])
      console.log(`PASS ${mode}，B HTTP 200，reader ${readers.join(' → ')}`)
    } finally { await ctx.close() }
  }
} finally {
  await browser?.close()
  for (const child of children) if (child.exitCode === null) child.kill()
}
