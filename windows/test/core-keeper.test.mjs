import assert from 'node:assert/strict'
import { mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises'
import { spawnSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { Keeper, RESTART_GAP_MS, keeperEnv, keeperPipe, runKeeper, startKeeperDetached } from '../dist/core-keeper.js'

const alive = (pid) => { try { process.kill(pid, 0); return true } catch { return false } }

function fakeCore(o = {}) {
  return {
    installed: true, starting: false, stale: false, up: false, starts: 0, stops: 0, fail: null,
    async serving() { return this.up },
    async start() { this.starts++; if (this.fail) throw new Error(this.fail); this.stale = false; if (this.comesUp) this.up = true },
    // 同 local-core.ts quiesce：pid 文件里的和占着端口的旧核都停；leftover = 旧核不在 pid 文件里、只有 stopLeftovers 停得掉
    async quiesce(waitMs, stepMs, force) { this.stops++; this.quiesced = { waitMs, stepMs, force }; if (!this.unkillable) this.up = false },
    ...o,
  }
}

test('after an update: a core still on the old code is stopped and started again on the new code, once', async () => {
  const logs = []
  const core = fakeCore({ up: true, stale: true, comesUp: true })
  const k = new Keeper(core, (m) => logs.push(m))
  assert.equal(await k.tick(), 'updated')
  assert.equal(core.stops, 1)
  assert.equal(core.starts, 1)
  assert.deepEqual(core.quiesced, { waitMs: 10_000, stepMs: 250, force: true }, 'stops through quiesce (pid file + port leftovers), forced')
  assert.match(logs[0], /旧代码/)
  assert.equal(await k.tick(), 'serving')
  assert.equal(core.stops, 1)
})

test('stale core outside the pid file that cannot be stopped: reports failed, not updated (WinKeeper.lean stale_never_replaced)', async () => {
  const logs = []
  // start() returns at once because the port is still served; the old build keeps answering
  const core = fakeCore({ up: true, stale: true, unkillable: true })
  core.start = async function () { this.starts++ }
  const k = new Keeper(core, (m) => logs.push(m))
  assert.equal(await k.tick(), 'failed')
  assert.equal(core.stops, 1)
  assert.ok(logs.some((m) => /没能停掉/.test(m)))
})

test('serving or still starting: the keeper leaves the core alone', async () => {
  const core = fakeCore({ up: true })
  const k = new Keeper(core, () => {})
  assert.equal(await k.tick(), 'serving')
  core.up = false; core.starting = true
  assert.equal(await k.tick(), 'starting')
  assert.equal(core.starts, 0)
})

test('core gone: restarted, then not again within the restart gap', async () => {
  let now = 1_000_000
  const core = fakeCore()
  const k = new Keeper(core, () => {}, () => now)
  assert.equal(await k.tick(), 'started')
  now += RESTART_GAP_MS - 1
  assert.equal(await k.tick(), 'waiting')
  now += 1
  assert.equal(await k.tick(), 'started')
  assert.equal(core.starts, 2)
})

test('a failed start is logged and retried after the gap', async () => {
  let now = 0
  const logs = []
  const core = fakeCore({ fail: '依赖没装上：x' })
  const k = new Keeper(core, (m) => logs.push(m), () => now)
  assert.equal(await k.tick(), 'failed')
  assert.match(logs[0], /这台电脑上的 Familiar 没能启动：依赖没装上/)
  now += RESTART_GAP_MS
  assert.equal(await k.tick(), 'failed')
  assert.equal(core.starts, 2)
})

test('core uninstalled: the keeper stops', async () => {
  const core = fakeCore({ installed: false })
  assert.equal(await new Keeper(core, () => {}).tick(), 'gone')
  assert.equal(core.starts, 0)
})

test('only one keeper per pipe; it exits once the core is gone', async () => {
  const dir = await mkdtemp(join(tmpdir(), 'keeper-'))
  const pipe = process.platform === 'win32' ? keeperPipe(`test-${process.pid}`) : join(dir, 'k.sock')
  const core = fakeCore({ up: true })
  const logs1 = [], logs2 = []
  const first = runKeeper(core, (m) => logs1.push(m), pipe, 20)
  await new Promise((r) => setTimeout(r, 50))
  await runKeeper(fakeCore({ up: true }), (m) => logs2.push(m), pipe, 20)
  assert.deepEqual(logs2, ['已有这台电脑上的 Familiar 看护在运行'])
  core.installed = false
  await first
  assert.deepEqual(logs1, ['开始看护这台电脑上的 Familiar', '这台电脑上的 Familiar：serving', '这台电脑上的 Familiar：gone'])
  await rm(dir, { recursive: true, force: true })
})

test('keeper start: Node detached spawn（不经 PowerShell Start-Process：那条路在 Windows 上会卡在 shell 里）', async () => {
  // env 拼装：壳的 env 原样带过去，Electron 走 Node 模式；老的 PAM_KEEPER_* 传参通道清掉
  const c = keeperEnv({ PATH: 'x', GONE: undefined, PAM_KEEPER_EXE: 'e', PAM_KEEPER_ARGS: 'a' })
  assert.equal(c.ELECTRON_RUN_AS_NODE, '1')
  assert.equal(c.PATH, 'x')
  assert.ok(!('GONE' in c), 'undefined 不往下传（Windows 上会被当成字符串 "undefined"）')
  assert.ok(!('PAM_KEEPER_EXE' in c) && !('PAM_KEEPER_ARGS' in c), 'PowerShell 传参通道不再需要')

  // 真起一个子进程：argv[1] 就是脚本路径、进程真的被创建出来（= 壳能拿 pid），且不等它退出
  const dir = await mkdtemp(join(tmpdir(), 'fam-keeper-spawn-'))
  const script = join(dir, 'k.js')
  await writeFile(script, 'setTimeout(() => {}, 30_000)')
  const pid = startKeeperDetached(process.execPath, script, { PATH: process.env.PATH })
  assert.ok(Number.isInteger(pid) && pid > 0, '看护进程被创建出来了')
  assert.equal(await new Promise((res) => setTimeout(() => res(alive(pid)), 300)), true, '起完还在跑（没有被父进程的退出带走）')
  try { process.kill(pid) } catch { /* 已经没了 */ }
  await rm(dir, { recursive: true, force: true })
})

// 跑真实登录入口、会话校验和磁盘读取，只替换系统存储与派生看护的最后一步。
test('--core-keeper 开机启动只认有效的本机绑定', async (t) => {
  const dir = await mkdtemp(join(tmpdir(), 'fam-keeper-login-'))
  t.after(() => rm(dir, { recursive: true, force: true }))
  const home = join(dir, '.pam-solo'), config = join(home, 'config.toml')
  await mkdir(home)
  const local = { base: 'http://127.0.0.1:18820', access_token: 'a', refresh_token: 'r', node_id: 'device' }
  const probe = `
    const assert = require('node:assert/strict')
    const home = process.env.HOME
    assert.equal(require('node:os').homedir(), home)
    let ready = false, started = 0
    require.cache[require.resolve('electron')] = { exports: {
      app: { whenReady: async () => { await Promise.resolve(); ready = true },
        getPath: key => { assert.equal(key, 'userData'); assert(ready); return home },
        exit: () => console.log(started) },
      safeStorage: { isEncryptionAvailable: () => false },
    } }
    require('./dist/core-keeper.js').startKeeperDetached = () => { started++ }
    require('./dist/boot.js')
  `
  for (const [label, session, installed, expected] of [
    ['未绑定', null, true, 0], ['缺少令牌', { ...local, access_token: '' }, true, 0],
    ['配置缺失', local, false, 0], ['远端', { ...local, base: 'https://other.invalid' }, true, 0],
    ['身份已丢失', { ...local, host_id: 'aaaaaaaaaaaaaaaa' }, true, 0], ['有效旧版本机', local, true, 1],
  ]) {
    if (installed) await writeFile(config, '')
    else await rm(config, { force: true })
    await writeFile(join(dir, 'session.json'), JSON.stringify(session))
    const result = spawnSync(process.execPath, ['-e', probe, '--', '--core-keeper'], {
      cwd: fileURLToPath(new URL('../', import.meta.url)), encoding: 'utf8', timeout: 5000,
      env: { ...process.env, HOME: dir, USERPROFILE: dir, PAM_CORE_RUNTIME: join(dir, 'Core'), PAM_PORT: '18820' },
    })
    assert.equal(result.status, 0, `${label} ${result.stderr}`)
    assert.equal(result.stdout.trim(), String(expected), label)
  }
})
