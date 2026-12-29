import assert from 'node:assert/strict'
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { mkdtemp, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { haltKeeper, keeperPipe, runKeeper } from '../dist/core-keeper.js'
import { LocalCore, SOLO_NODE, realRunner, stopLeftoversScript } from '../dist/local-core.js'

const sleep = (ms) => new Promise((r) => setTimeout(r, ms))
const HA = 'aaaaaaaaaaaaaaaa'
const HB = 'bbbbbbbbbbbbbbbb'

test('realRunner.health: a socket destroyed mid-request and a hung health check both resolve null with 0 uncaught exceptions', async () => {
  const http = await import('node:http')
  const errors = []
  const onUncaught = (e) => errors.push(e)
  const onUnhandled = (e) => errors.push(e)
  process.on('uncaughtExceptionMonitor', onUncaught)
  process.on('unhandledRejection', onUnhandled)
  const sockets = new Set()
  const server = http.createServer((req, res) => {
    if (req.url.startsWith('/kill')) { req.socket.destroy(); return }
    if (req.url.startsWith('/ok')) {
      res.writeHead(200, { 'content-type': 'application/json' })
      res.end(JSON.stringify({ ok: true, seen: req.headers['x-pam-local'] ?? '' }))
      return
    }
    // /hung: keep the request open and never answer
  })
  server.on('connection', (s) => { sockets.add(s); s.on('close', () => sockets.delete(s)) })
  await new Promise((resolve, reject) => { server.once('error', reject); server.listen(0, '127.0.0.1', resolve) })
  const port = server.address().port
  try {
    // 杀核瞬间断链（模拟 taskkill / 连接被重置）：干净返回 null，不抛 undici 的 null.statusCode
    assert.equal(await realRunner.health(`http://127.0.0.1:${port}/kill`), null)
    // 正常应答与请求头照旧透传
    assert.deepEqual(await realRunner.health(`http://127.0.0.1:${port}/ok`, { 'X-Pam-Local': 'tok' }),
      { ok: true, seen: 'tok' })
    // 不回包：1500ms 超时后 destroy 并 resolve null
    const t0 = Date.now()
    assert.equal(await realRunner.health(`http://127.0.0.1:${port}/hung`), null)
    assert.ok(Date.now() - t0 < 4000, 'the hung request resolves promptly on its timeout')
    await sleep(100)
    assert.deepEqual(errors, [], 'no uncaught exception / unhandled rejection')
  } finally {
    for (const s of sockets) s.destroy()
    await new Promise((r) => server.close(r))
    process.off('uncaughtExceptionMonitor', onUncaught)
    process.off('unhandledRejection', onUnhandled)
  }
})

test('retireIfOther stops the keeper before quiescing the core and writes retired.json', async () => {
  const root = await mkdtemp(join(tmpdir(), 'familiar-retire-order-'))
  try {
    const home = join(root, '.pam-solo')
    mkdirSync(home, { recursive: true })
    writeFileSync(join(home, 'config.toml'), '')
    writeFileSync(join(home, 'pam.db'), 'db')
    writeFileSync(join(home, 'pam-core.pid'), '4242')
    const layout = { runtime: join(root, 'Core'), home, platform: process.platform === 'win32' ? 'win32' : 'linux', runtimeDir: join(root, 'runtime') }
    let up = true
    const order = []
    const runner = {
      run: () => ({ status: 0, stderr: '' }),
      start: async () => 4242,
      kill: (pid) => { order.push(`kill ${pid}`); up = false },
      alive: (pid) => up && pid === 4242,
      health: async () => (up ? { ok: true, core_id: SOLO_NODE, role: 'primary', host_id: HA } : null),
      stopLeftovers: async (port) => { order.push(`leftovers ${port}`); return { killed: [], kept: [], warnings: [] } },
    }
    const core = new LocalCore(layout, runner, {}, undefined, undefined, async () => { order.push('haltKeeper'); return 'halted' })
    assert.equal(await core.retireIfOther(HB), true)
    assert.equal(order[0], 'haltKeeper', 'the keeper is halted first, before quiesce touches the core')
    assert.ok(order.indexOf('haltKeeper') < order.indexOf('kill 4242'), 'keeper before core stop')
    assert.ok(order.indexOf('haltKeeper') < order.indexOf(`leftovers ${core.port}`), 'keeper before leftover cleanup')
    assert.equal(existsSync(join(home, 'retired.json')), true, 'retireDir ran and left retired.json')
    assert.equal(JSON.parse(readFileSync(join(home, 'retired.json'), 'utf8')).to, HB)
    assert.equal(existsSync(join(home, 'pam.db')), false, 'data moved into archive/')
  } finally {
    await rm(root, { recursive: true, force: true })
  }
})

test('stopLeftoversScript $mine matches the app-dir core-keeper even without .pam-solo on its command line', () => {
  const appDir = 'C:\\Users\\u\\AppData\\Local\\Programs\\Familiar'
  const s = stopLeftoversScript(18820, appDir)
  const mine = s.split('; ').find((part) => part.startsWith('$mine = '))
  assert.ok(mine, 'the generated script has a $mine pipeline')
  assert.match(mine, /\$_\.ExecutablePath -like 'C:\\Users\\u\\AppData\\Local\\Programs\\Familiar\\\*'/)
  assert.match(mine, /\$_\.CommandLine -like '\*core-keeper\.js\*'/)
  assert.doesNotMatch(mine, /\.pam-solo/, 'matching the app keeper must not depend on the data-dir path')
  assert.match(mine, /-or \(\$_\.ExecutablePath -like .* -and \$_.*CommandLine -like '\*core-keeper\.js\*'\)/)
  // 现场命令行：Familiar.exe ...\resources\app.asar\dist\core-keeper.js（命令行里没有 .pam-solo）
  const cmd = `"${appDir}\\Familiar.exe" "${appDir}\\resources\\app.asar\\dist\\core-keeper.js"`
  assert.ok(cmd.includes('core-keeper.js') && !cmd.includes('.pam-solo'))
})

test('a halt that arrives during a keeper tick stops the core before replying ok and does not wait another 10s tick', async () => {
  const dir = await mkdtemp(join(tmpdir(), 'keeper-halt-tick-'))
  const pipe = process.platform === 'win32' ? keeperPipe(`cutover-tick-${process.pid}`) : join(dir, 'k.sock')
  const events = []
  const core = {
    installed: true, starting: false, stale: false,
    async serving() {
      events.push('serving')
      await sleep(80)
      return true
    },
    async start() { events.push('start') },
    async quiesce() {
      events.push('quiesce')
      await sleep(20)
    },
  }
  const keeper = runKeeper(core, () => {}, pipe, 60_000)
  try {
    for (let i = 0; i < 100 && !events.includes('serving'); i++) await sleep(5)
    assert.ok(events.includes('serving'), 'keeper tick is in progress')
    assert.equal(await haltKeeper(pipe, 3_000), 'halted')
    assert.deepEqual(events.filter((e) => e === 'quiesce'), ['quiesce'], 'halt replies ok only after the core was stopped')
    const done = await Promise.race([keeper.then(() => 'exited'), sleep(2_000).then(() => 'timeout')])
    assert.equal(done, 'exited', 'the keeper must not sleep a full check interval before honoring halt')
  } finally {
    await rm(dir, { recursive: true, force: true })
  }
})
