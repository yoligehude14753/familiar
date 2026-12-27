// 临时 Core 真进程验收。首次启动后中断进程，验证看护重启、原会话重连和主机身份。
// 仓库根执行 FAMILIAR_PYTHON=/绝对路径/到/已有虚拟环境/bin/python node windows/acceptance/keeper.cjs。
// 需要 macOS sandbox-exec、Node 22+、编译好的 windows/dist 和 Core 依赖，不安装或注册服务。
const assert = require('node:assert/strict')
const { execFileSync, spawn } = require('node:child_process')
const { once } = require('node:events')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const { setTimeout: delay } = require('node:timers/promises')

const root = path.resolve(__dirname, '../..')
const python = path.resolve(process.env.FAMILIAR_PYTHON || path.join(root, 'core/.venv/bin/python'))
const deadlineMs = 45_000
const nodeId = 'keeper-e2e'
process.env.FAMILIAR_VARIANT_STRICT = '0'
const { Keeper } = require('../dist/core-keeper.js')
const { LocalCore, paths, realRunner, soloNode } = require('../dist/local-core.js')

async function handshake(url, session) {
  const ws = new WebSocket(url.replace(/^http/, 'ws') + '/v1/ws')
  const wait = event => once(ws, event, { signal: AbortSignal.timeout(10_000) })
  try {
    await wait('open')
    const hello = wait('message')
    ws.send(JSON.stringify({ type: 'hello', proto: 1, stream_modes: ['v2'], platform: 'web', node_id: nodeId,
      access_token: session.access_token, bound: session.host_id, last_seq: 0 }))
    const frame = JSON.parse((await hello)[0].data)
    assert.equal(frame.type, 'hello_ok')
    assert.equal(frame.host_id, session.host_id)
    return ws
  } catch (error) { ws.close(); throw error }
}

async function main() {
  assert.equal(process.platform, 'darwin', '本机验收需要 macOS sandbox-exec')
  process.umask(0o077)
  const tmp = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'fam-keeper-live-')))
  const env = { PATH: '/usr/bin:/bin', HOME: tmp, TMPDIR: tmp, FAMILIAR_TEST_STATE: path.join(tmp, 'state'),
    FAMILIAR_TEST_TMP: tmp, PYTHONDONTWRITEBYTECODE: '1', UV_OFFLINE: '1', PAM_SKIP_BROWSER: '1' }
  const tc = (...args) => execFileSync(python, [path.join(root, 'core/tests/support/temp_core.py'), ...args], { env, encoding: 'utf8' })
  let home, child
  try {
    const test = JSON.parse(tc('new', '--owner-pid', String(process.pid)))
    const { port } = test
    home = test.home
    assert.equal(path.dirname(home), tmp)
    const runtime = path.join(tmp, 'bundle')
    fs.mkdirSync(runtime)
    for (const dir of ['core', 'diary']) fs.symlinkSync(path.join(root, dir), path.join(runtime, dir))
    const layout = { runtime, home, platform: process.platform, runtimeDir: path.join(tmp, 'runtime'), port }
    const files = paths(layout)
    fs.writeFileSync(files.config, `[gateway]
hosts = ["127.0.0.1"]
port = ${port}
lan_auto = false
relay_auto = false
core_id = "${soloNode(layout.platform)}"
[auth]
auto_login = true
[modules]
agent_ingest = false
model_sources = false
`)
    fs.appendFileSync(path.join(home, 'familiar.env'), 'PAM_BROWSER_AUTOINSTALL=0\n')
    tc('check', home)
    const policy = `(version 1)(allow default)(deny network-outbound (remote ip "*:*"))(allow network-outbound (remote ip "localhost:${port}"))`
    const alive = pid => !!child && child.pid === pid && child.exitCode === null && child.signalCode === null
    // 仅替换安装步骤和派生方式。看护、启动命令、健康检查、pid 文件和崩溃判断都走生产实现。
    class PreparedCore extends LocalCore { async envPython() { return python } }
    const core = new PreparedCore(layout, {
      alive,
      async health(url, headers) {
        if (!alive(child?.pid)) return null
        let holder
        try { holder = JSON.parse(fs.readFileSync(files.coreJson, 'utf8')) } catch { return null }
        if (holder.pid !== child.pid) return null
        return realRunner.health(url, headers)
      },
      async start(command, log) {
        assert.equal(command.cmd, python)
        assert(!alive(child?.pid))
        const fd = fs.openSync(log, 'a')
        try {
          child = spawn('/usr/bin/sandbox-exec', ['-p', policy, command.cmd, ...command.args], {
            cwd: tmp, env: { ...command.env, PAM_SELF_RESTART: '0' }, stdio: ['ignore', fd, fd],
          })
        } finally { fs.closeSync(fd) }
        await once(child, 'spawn')
        tc('proc', home, String(child.pid))
        return child.pid
      },
    }, env)
    const keeper = new Keeper(core, m => console.error(m))
    const waitForStart = async () => {
      const end = Date.now() + deadlineMs
      let state
      do {
        state = await keeper.tick()
        if (state !== 'waiting') break
        await delay(150)
      } while (Date.now() < end)
      assert.equal(state, 'started')
      assert(await core.waitServing(Math.max(0, end - Date.now()), 100), `Core 未就绪，退出码 ${child.exitCode}`)
      assert.equal(await keeper.tick(), 'serving')
    }
    await waitForStart()
    const login = await fetch(core.url + '/v1/auth/login', { method: 'POST', redirect: 'error', signal: AbortSignal.timeout(5000),
      headers: { ...core.localHeaders(), 'Content-Type': 'application/json' }, body: JSON.stringify({ node_id: nodeId, platform: 'web' }) })
    assert.equal(login.status, 200)
    const session = await login.json()
    assert(session.access_token && session.host_id && session.host_id === core.hostId)
    const first = await handshake(core.url, session)
    const old = child.pid, start = Date.now()
    const closed = Promise.all([once(first, 'close', { signal: AbortSignal.timeout(10_000) }), once(child, 'exit')])
    assert(child.kill('SIGKILL'))
    await closed
    assert(core.crashed)
    await waitForStart()
    assert.notEqual(child.pid, old)
    assert.equal(core.hostId, session.host_id)
    const second = await handshake(core.url, session)
    second.close()
    console.log(`KEEPER PASS start=1 restart=1 sameHost=true sameSession=true reconnectMs=${Date.now() - start}`)
  } finally {
    try { if (home) tc('down', home) } finally { fs.rmSync(tmp, { recursive: true, force: true }) }
  }
}
main().catch(error => { console.error(error); process.exitCode = 1 })
