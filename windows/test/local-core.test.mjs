import assert from 'node:assert/strict'
import { existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, realpathSync, rmSync, statSync, symlinkSync, writeFileSync } from 'node:fs'
import { mkdtemp, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { test } from 'node:test'
import { Keeper } from '../dist/core-keeper.js'
import {
  LocalCore, realRunner, SOLO_NODE, SOLO_PORT, SOLO_URL, checkHome, configHash, coreEnv, defaultHome, ensureEnvCommand, healthServing, paths, prepareCommand, pythonInstallCommand,
  pythonMirrors, serveCommand, uvInstallCommand, policyValue, rankPythonMirrors, measureSpeed, dirBytes, detachedStartCommand, rotateCoreLog,
  InstallError, classifyFailure, coreStageNote, hostIdOk, hostMismatch, retireDir, stopLeftoversScript, describeFailure, exitMeaning, clixmlText, decodeOutput, setInstallLang,
  FIREWALL_RULE_NAME, FIREWALL_ALLOW_APP_HINT, FIREWALL_DROP_BLOCK_ENV, allowFirewallRule,
  LINUX_SOLO_NODE, defaultRuntimeDir, runtimeRoot, soloNode, migrateRuntime, logTail, portOpen, parseCmdline, linuxLeftoverPids, stopLeftoversLinux, findOnPath,
  parseEnviron, classifyLeftovers, hostIdOfHome, soloPort, layoutPort, PORT_ENV
} from '../dist/local-core.js'
import { firewallApplyScript, firewallEnsureScript, firewallInspectScript, firewallVerdict, formatFirewallAfterState, formatFirewallState, parseFirewallState, planFirewall, resolveCoreProgram } from '../dist/firewall.js'
import { FIRST_OPEN_URL, joinLoadUrl, joinStartUrl } from '../dist/entry.js'
import { createServer } from 'node:net'

/** 选一个临时的空闲回环端口：不依赖构建机的 18820 是否被别的服务占着 */
const freePort = () => new Promise((resolve, reject) => {
  const srv = createServer()
  srv.once('error', reject)
  srv.listen(0, '127.0.0.1', () => { const port = srv.address().port; srv.close(() => resolve(port)) })
})

// Runtime 在机器本地（%LOCALAPPDATA%\Familiar\runtime），不在数据目录里：数据目录会随「加入别处」整体退休进 archive/
const RT = 'C:\\Users\\u\\AppData\\Local\\Familiar\\runtime'
const WIN = { runtime: 'C:\\Program Files\\Familiar\\resources\\Core', home: 'C:\\Users\\u\\.pam-solo', platform: 'win32', runtimeDir: RT }

test('Windows layout: data under ~/.pam-solo, uv.exe bundled or installed into the data dir', () => {
  assert.equal(defaultHome('C:\\Users\\u', 'win32'), 'C:\\Users\\u\\.pam-solo')
  const p = paths(WIN)
  assert.equal(p.bundledUv, 'C:\\Program Files\\Familiar\\resources\\Core\\bin\\uv.exe')
  assert.equal(p.installedUv, 'C:\\Users\\u\\AppData\\Local\\Familiar\\runtime\\bin\\uv.exe')
  assert.equal(p.config, 'C:\\Users\\u\\.pam-solo\\config.toml')
  assert.throws(() => checkHome('C:\\Users\\U\\.PAM', 'C:\\Users\\u', 'win32'), { message: 'Familiar 无法使用旧版数据文件夹。' })
  assert.doesNotThrow(() => checkHome(WIN.home, 'C:\\Users\\u', 'win32'))
})

test('runtime lives on the machine, not in the data dir: %LOCALAPPDATA% on Windows, XDG_DATA_HOME on Linux, PAM_RUNTIME_DIR wins', () => {
  assert.equal(defaultRuntimeDir('win32', { LOCALAPPDATA: 'C:\\Users\\u\\AppData\\Local' }), 'C:\\Users\\u\\AppData\\Local\\Familiar\\runtime')
  assert.equal(defaultRuntimeDir('win32', { USERPROFILE: 'C:\\Users\\u' }), 'C:\\Users\\u\\AppData\\Local\\Familiar\\runtime', 'no LOCALAPPDATA: same place under the profile')
  assert.equal(defaultRuntimeDir('linux', { XDG_DATA_HOME: '/home/u/.xdg' }), '/home/u/.xdg/familiar/runtime')
  assert.equal(defaultRuntimeDir('linux', { HOME: '/home/u' }), '/home/u/.local/share/familiar/runtime')
  assert.equal(defaultRuntimeDir('linux', { HOME: '/home/u', PAM_RUNTIME_DIR: '/mnt/fast/rt' }), '/mnt/fast/rt', 'PAM_RUNTIME_DIR overrides everything')
  assert.equal(defaultRuntimeDir('win32', { LOCALAPPDATA: 'C:\\L', PAM_RUNTIME_DIR: 'D:\\rt' }), 'D:\\rt')
  assert.equal(runtimeRoot(WIN), RT, 'an explicit runtimeDir is used as it is')
  const p = paths(WIN)
  assert.equal(p.envRuntime, RT, 'core_env.py --runtime is the machine-local dir')
  assert.equal(p.envs, `${RT}\\envs`)
  assert.equal(p.depsStatus, `${RT}\\deps-status.json`)
  assert.equal(p.seed, 'C:\\Program Files\\Familiar\\resources\\Core\\runtime-seed.tar.gz', 'the offline seed ships inside the package')
  assert.equal(p.legacyRuntime, 'C:\\Users\\u\\.pam-solo\\runtime', 'the old place, to be migrated away from')
})

// FIX-PYCACHE-SEAL：PYTHONPATH 指着包内 Core 树，Core 一跑就在那里生成 __pycache__/*.pyc——包（extraResources /
// Mac 上的签名封印）被运行期改写。字节码缓存必须落在机器本地 runtime 下，且和 macos/scripts/run_core.sh 同一个口径。
test('bytecode cache never lands in the packaged Core tree: PYTHONPYCACHEPREFIX points at the machine-local runtime', () => {
  const env = coreEnv(WIN, {})
  assert.equal(env.PYTHONPYCACHEPREFIX, `${RT}\\pycache`, 'bytecode cache under <runtime>/pycache, next to uv-cache / python')
  assert.equal(paths(WIN).pycache, `${RT}\\pycache`)
  assert.ok(!env.PYTHONPYCACHEPREFIX.startsWith(WIN.runtime + '\\'), 'never inside the packaged Core tree (resources\\Core)')
  assert.ok(!env.PYTHONPYCACHEPREFIX.startsWith(WIN.home + '\\'), 'not in the data dir either: that one is backed up and carried to another machine')
  assert.equal(coreEnv({ ...WIN, platform: 'linux', runtimeDir: '/var/lib/rt' }, {}).PYTHONPYCACHEPREFIX, '/var/lib/rt/pycache',
    'same rule on the Linux package (windows/src/local-core.ts serves both)')
  // 起 Core 的那几条命令必须拿到同一份 env（ensure / prepare / serve 共用 coreEnv 的产物）
  for (const c of [ensureEnvCommand(WIN, 'py.exe', paths(WIN).bundledUv, env, { wheels: false }), prepareCommand(WIN, 'py.exe', env, {}), serveCommand(WIN, 'py.exe', env)]) {
    assert.equal(c.env.PYTHONPYCACHEPREFIX, `${RT}\\pycache`)
  }
})

test('the environment is the standalone win-solo core and never reads an HA roster', () => {
  const env = coreEnv(WIN, { PATH: 'C:\\Windows', PAM_HA_CONFIG: 'C:\\x\\ha.toml', EMPTY: undefined, UV_PROJECT_ENVIRONMENT: 'C:\\v' })
  assert.equal(env.PAM_HA_CONFIG, undefined)
  assert.equal(env.UV_PROJECT_ENVIRONMENT, undefined)
  assert.equal(env.PAM_DEPS_STATUS, 'C:\\Users\\u\\AppData\\Local\\Familiar\\runtime\\deps-status.json', 'Core reads the dependency status from the machine-local runtime')
  assert.equal(env.PAM_RUNTIME_DIR, RT, 'the shell and Core agree on one runtime root')
  assert.equal(env.PAM_SELF_RESTART, '1', 'nobody supervises Core on Windows: after a background dependency repair it starts its own successor')
  assert.equal(env.PAM_PID_FILE, paths(WIN).pid)
  assert.equal(env.PAM_CORE_LOG, paths(WIN).log)
  assert.equal(env.EMPTY, undefined)
  assert.equal(env.PATH, 'C:\\Windows')
  assert.equal(env.PAM_NODE_ID, SOLO_NODE)
  assert.equal(env.PAM_STANDALONE, '1')
  assert.equal(env.PAM_HOME, WIN.home)
  assert.equal(env.PAM_PORT, String(SOLO_PORT))
  assert.equal(env.UV_PYTHON_INSTALL_DIR, 'C:\\Users\\u\\AppData\\Local\\Familiar\\runtime\\python')
  assert.equal(env.PYTHONPATH, 'C:\\Program Files\\Familiar\\resources\\Core\\core\\src;C:\\Program Files\\Familiar\\resources\\Core\\diary\\src')
  assert.equal(soloNode('linux'), LINUX_SOLO_NODE, 'the Linux package has its own core id (Core deploy_config.SOLO_NODES)')
  assert.equal(soloNode('win32'), SOLO_NODE)
  assert.equal(coreEnv({ ...WIN, platform: 'linux', runtimeDir: '/var/lib/rt' }, {}).PAM_NODE_ID, LINUX_SOLO_NODE)
})

test('prepare and serve run Core with the environment core_env.py picked, listening on loopback only', () => {
  const env = coreEnv(WIN, {})
  const uv = paths(WIN).bundledUv
  const py = 'C:\\Users\\u\\.pam-solo\\runtime\\envs\\abc\\Scripts\\python.exe'
  const ens = ensureEnvCommand(WIN, 'C:\\py312\\python.exe', uv, env, { wheels: true })
  assert.equal(ens.cmd, 'C:\\py312\\python.exe')
  assert.deepEqual(ens.args, ['-X', 'utf8', '-I', 'C:\\Program Files\\Familiar\\resources\\Core\\core\\src\\pam\\core_env.py', 'ensure', '--uv', uv,
    '--project', 'C:\\Program Files\\Familiar\\resources\\Core\\core', '--runtime', RT,
    '--policy-override', 'C:\\Users\\u\\.pam-solo\\design\\policies\\deps.toml', '--wheels', 'C:\\Program Files\\Familiar\\resources\\Core\\wheels'])
  // 首装带了离线种子才多一个 --seed（打包期 --seed 打的 Core/runtime-seed.tar.gz，core_env.py 原子解压，0 网络）
  assert.deepEqual(ensureEnvCommand(WIN, 'C:\\py312\\python.exe', uv, env, { wheels: true, seed: paths(WIN).seed }).args.slice(-4),
    ['--wheels', 'C:\\Program Files\\Familiar\\resources\\Core\\wheels', '--seed', 'C:\\Program Files\\Familiar\\resources\\Core\\runtime-seed.tar.gz'])
  assert.ok(!ens.args.includes('--seed'), 'no seed in the package: the deps-mirror path is unchanged')
  const prep = prepareCommand(WIN, py, env, { web: true, locale: 'en' })
  assert.equal(prep.cmd, py)
  assert.deepEqual(prep.args, ['-X', 'utf8', '-m', 'pam.conf.deploy_config', 'win-solo', '--config', 'C:\\Users\\u\\.pam-solo\\config.toml', '--port', '18820',
    '--web-dir', 'C:\\Program Files\\Familiar\\resources\\Core\\web', '--locale', 'en'])
  assert.deepEqual(prepareCommand(WIN, py, env, { web: false, engineAutosetup: false, relayAuto: false }).args.slice(-4), ['--engine-autosetup', 'false', '--relay-auto', 'false'])
  assert.ok(!prep.args.includes('--engine-autosetup') && !prep.args.includes('--relay-auto'))
  const serve = serveCommand(WIN, py, env)
  assert.deepEqual(serve.args, ['-X', 'utf8', '-m', 'pam.cli', 'serve', '--port', '18820'])  // --host 交给 config.toml 的 hosts + lan_auto
  assert.equal(pythonInstallCommand(uv, env, 'https://m.example/pbs').env.UV_PYTHON_INSTALL_MIRROR, 'https://m.example/pbs')
  assert.equal(pythonInstallCommand(uv, env, '').env.UV_PYTHON_INSTALL_MIRROR, undefined)
  assert.deepEqual(pythonMirrors(undefined, 'x = 1\npython_mirrors = ["", "https://m.example/pbs"]\n'), ['', 'https://m.example/pbs'])
  assert.deepEqual(pythonMirrors('python_mirrors = ["https://own.example"]', 'python_mirrors = [""]'), ['https://own.example'], 'the override wins')
  assert.deepEqual(pythonMirrors(undefined, undefined), [''])
  const inst = uvInstallCommand(WIN, env)
  assert.equal(inst.cmd, 'powershell.exe')
  assert.equal(inst.env.UV_UNMANAGED_INSTALL, 'C:\\Users\\u\\AppData\\Local\\Familiar\\runtime\\bin')
  assert.equal(inst.env.UV_NO_MODIFY_PATH, '1')
  // Linux：官方安装脚本是 install.sh（没有 PowerShell）
  const lin = uvInstallCommand({ ...WIN, platform: 'linux', runtimeDir: '/var/lib/rt' }, env)
  assert.equal(lin.cmd, 'sh')
  assert.ok(lin.args.join(' ').includes('install.sh'))
  assert.equal(lin.env.UV_UNMANAGED_INSTALL, '/var/lib/rt/bin')
})

test('health counts only our own serving core', () => {
  assert.equal(healthServing({ ok: true, core_id: 'win-solo', role: 'primary', draining: false }), true)
  assert.equal(healthServing({ ok: true, core_id: 'linux-solo', role: 'primary', draining: false }), true, 'the Linux build of the same local core counts too')
  assert.equal(healthServing({ ok: true, core_id: 'win-solo', role: 'standby' }), false)
  assert.equal(healthServing({ ok: true, core_id: 'win-solo', role: 'primary', draining: true }), false)
  assert.equal(healthServing({ ok: true, core_id: 'heyi', role: 'primary' }), false, 'something else on 18820 is not ours')
  assert.equal(healthServing(null), false)
})

// python find / core_env.py ensure 按真实协议回 stdout；其余（deploy_config）回 runStatus
function fakeRunner({ healthy = () => false, runStatus = 0, python = () => '/py312/bin/python', ensure = () => ({ status: 0, stdout: '/env/bin/python\n' }), install = () => 0 } = {}) {
  const calls = []
  return {
    calls,
    run: (c) => {
      const a = c.args.join(' ')
      calls.push(['run', c.cmd, a, c.env?.UV_PYTHON_INSTALL_MIRROR])
      if (a.startsWith('python find')) { const p = python(); return { status: p ? 0 : 2, stderr: p ? '' : 'no python', stdout: p ? `${p}\n` : '' } }
      if (a.startsWith('python install')) { const s = install(c.env?.UV_PYTHON_INSTALL_MIRROR); return { status: s, stderr: s ? 'download failed' : '' } }
      if (a.includes('core_env.py ensure')) { const r = ensure(); return { stderr: r.status ? 'no index reachable\n' : '', ...r } }
      return { status: runStatus, stderr: runStatus ? 'boom\n' : '' }
    },
    start: (c, log) => { calls.push(['start', c.cmd, c.args.join(' '), log]); return 4242 },
    kill: (pid) => { calls.push(['kill', pid]) },
    alive: (pid) => pid === 4242,
    health: async () => (healthy() ? { ok: true, core_id: 'win-solo', role: 'primary' } : null),
  }
}

async function withRuntime(fn) {
  const root = await mkdtemp(join(tmpdir(), 'familiar-win-core-'))
  try {
    // Runtime 在数据目录之外（机器本地那一份）：测试给它自己的目录，别碰真机的 %LOCALAPPDATA% / ~/.local/share
    const runtime = join(root, 'Core'), home = join(root, 'home', '.pam-solo'), runtimeDir = join(root, 'runtime')
    mkdirSync(join(runtime, 'core'), { recursive: true }); mkdirSync(join(runtime, 'bin'), { recursive: true }); mkdirSync(join(runtime, 'web'))
    writeFileSync(join(runtime, 'core', 'uv.lock'), '')
    writeFileSync(join(runtime, 'web', 'index.html'), '<html></html>')
    writeFileSync(join(runtime, 'bin', 'uv'), '')
    writeFileSync(join(runtime, 'locale'), 'en\n')
    await fn({ runtime, home, platform: process.platform === 'win32' ? 'win32' : 'linux', runtimeDir })
  } finally {
    await rm(root, { recursive: true, force: true })
  }
}

test('install: prepare with the bundled uv, start once in the background, wait until serving', () => withRuntime(async (layout) => {
  if (layout.platform === 'win32') writeFileSync(join(layout.runtime, 'bin', 'uv.exe'), '')
  let up = false
  const r = fakeRunner({ healthy: () => up })
  const core = new LocalCore(layout, { ...r, start: (c, log) => { up = true; return r.start(c, log) } }, {})
  assert.equal(core.bundled, true)
  assert.equal(await core.installAndWait(2000), SOLO_URL)
  const runs = r.calls.filter(([k]) => k === 'run')
  assert.match(runs[0][2], /^python find --managed-python --no-python-downloads 3\.12$/)
  assert.equal(runs[1][1], '/py312/bin/python')
  assert.match(runs[1][2], /core_env\.py ensure /)
  assert.equal(runs[2][1], '/env/bin/python', 'config is written with the environment core_env.py returned')
  assert.match(runs[2][2], /pam\.conf\.deploy_config (win|linux)-solo .*--web-dir .*--locale en$/)  // 本机核 id 跟着装的包走
  const starts = r.calls.filter(([k]) => k === 'start')
  assert.equal(starts.length, 1)
  assert.equal(starts[0][1], '/env/bin/python')
  assert.equal(readFileSync(paths(layout).pid, 'utf8'), '4242')
  assert.equal(core.starting, true, 'the pid in the pid file is alive')
  await core.start() // already serving: no second process
  assert.equal(r.calls.filter(([k]) => k === 'start').length, 1)
  core.stop()
  assert.deepEqual(r.calls.at(-1), ['kill', 4242])
  assert.equal(existsSync(paths(layout).pid), false)
  assert.equal(core.starting, false)
}))

test('the build that started the core is recorded; a newer package sees the running core as stale', () => withRuntime(async (layout) => {
  if (layout.platform === 'win32') writeFileSync(join(layout.runtime, 'bin', 'uv.exe'), '')
  let up = false
  const r = fakeRunner({ healthy: () => up })
  const run = { ...r, start: (c, log) => { up = true; return r.start(c, log) } }
  assert.equal(new LocalCore(layout, run, {}).stale, false, 'no build number (dev): never stale')
  const old = new LocalCore({ ...layout, build: 58 }, run, {})
  assert.equal(old.stale, true, 'started by a Familiar that did not record its build')
  await old.installAndWait(2000)
  assert.equal(readFileSync(paths(layout).build, 'utf8'), '58')
  assert.equal(old.stale, false)
  assert.equal(new LocalCore({ ...layout, build: 59 }, run, {}).stale, true)
}))

test('install failures come back as a reason the page can show', () => withRuntime(async (layout) => {
  layout = { ...layout, port: await freePort() }
  if (layout.platform === 'win32') writeFileSync(join(layout.runtime, 'bin', 'uv.exe'), '')
  await assert.rejects(new LocalCore(layout, fakeRunner({ runStatus: 1 }), {}).installAndWait(100), { message: '无法保存 Familiar 设置。安装程序意外退出。' })
  await assert.rejects(new LocalCore(layout, fakeRunner(), {}).installAndWait(50), { message: 'Familiar 未能在 1 秒内启动，请重试。' })
  await assert.rejects(new LocalCore({ ...layout, runtime: join(layout.runtime, 'missing') }, fakeRunner(), {}).installAndWait(50), { message: '安装包不完整，请用完整安装包重新安装 Familiar。' })
}))

test('startup progress translates both current and older log formats without displaying logs', () => {
  for (const [line, zh, en] of [
    ['STEP:db-init', '正在准备数据…', 'Preparing data…'],
    ['alembic: CREATE TABLE private', '正在准备数据…', 'Preparing data…'],
    ['STEP:db-init\nSTEP:db-ready', '正在启动 Familiar…', 'Starting Familiar…'],
    ['serving on 127.0.0.1:18820', '正在启动 Familiar…', 'Starting Familiar…'],
    ['STEP:serving', 'Familiar 已就绪', 'Familiar is ready'],
    ['Traceback: 文件错误', '正在检查启动问题…', 'Checking why Familiar could not start…'],
  ]) {
    assert.equal(coreStageNote(line, 'zh'), zh)
    assert.equal(coreStageNote(line, 'en'), en)
  }
})

test('首次等待超时与心跳停滞分别报告', () => withRuntime(async (layout) => {
  const core = new LocalCore(layout, fakeRunner(), {})
  const stalls = []
  const run = (timeoutMs, noProgressMs) => core.waitServingConverge({ timeoutMs, noProgressMs, stepMs: 1, onStall: () => stalls.push('stalled') })
  assert.equal(await run(1, 1000), false)
  assert.deepEqual(stalls, [])
  assert.equal(await run(1000, 1), false)
  assert.deepEqual(stalls, ['stalled'])
}))

test('install reports each step and where it failed (T-324: the page shows steps, a failure is kept for the first-open page)', () => withRuntime(async (layout) => {
  layout = { ...layout, port: await freePort() }
  if (layout.platform === 'win32') writeFileSync(join(layout.runtime, 'bin', 'uv.exe'), '')
  let up = false
  const r = fakeRunner({ healthy: () => up })
  const seen = []
  const asyncRuns = []
  const core = new LocalCore(layout, { ...r, runAsync: async (c) => { asyncRuns.push(c.cmd); return r.run(c) }, start: (c, log) => { up = true; return r.start(c, log) } }, {})
  await core.installAndWait(2000, (p) => seen.push(`${p.step}:${p.state}`))
  assert.deepEqual(seen, ['prepare:running', 'start:running', 'wait:running', 'wait:done'])
  assert.ok(asyncRuns.length >= 3, 'preparing does not block the main process when runAsync exists')

  const failed = []
  await assert.rejects(new LocalCore(layout, fakeRunner({ runStatus: 1 }), {}).installAndWait(100, (p) => failed.push(p)), { message: '无法保存 Familiar 设置。安装程序意外退出。' })
  assert.deepEqual(failed.at(-1), { step: 'prepare', state: 'failed', error: '无法保存 Familiar 设置。安装程序意外退出。', kind: 'other' }, 'the failure now also says why (kind), so the page does not blame the network for everything')
  const late = []
  await assert.rejects(new LocalCore(layout, fakeRunner(), {}).installAndWait(50, (p) => late.push(p)), { message: 'Familiar 未能在 1 秒内启动，请重试。' })
  assert.equal(late.at(-1).step, 'wait')
  assert.equal(late.at(-1).state, 'failed')
}))

test('no uv in the package: installing it does not block the main process (the page froze 8 s after the click)', { skip: process.platform !== 'win32' && 'win32 paths' }, () => withRuntime(async (layout) => {
  const sync = [], async_ = []
  const r = fakeRunner()
  const runner = { ...r, run: (c) => { sync.push(c.cmd); return r.run(c) }, runAsync: async (c) => { async_.push(c.cmd); return { status: 1, stderr: 'offline' } } }
  await assert.rejects(new LocalCore(layout, runner, {}).prepare(), { message: '无法准备安装工具。安装程序意外退出。' })
  assert.deepEqual(async_, ['powershell.exe'])
  assert.deepEqual(sync, [])
}))

test('no Python yet: download it, falling back through the mirrors in policy deps.toml', () => withRuntime(async (layout) => {
  if (layout.platform === 'win32') writeFileSync(join(layout.runtime, 'bin', 'uv.exe'), '')
  const pol = join(layout.runtime, 'core', 'src', 'pam', 'prompts', 'policies')
  mkdirSync(pol, { recursive: true })
  writeFileSync(join(pol, 'deps.toml'), 'python_mirrors = ["", "https://mirror.example/pbs"]\n')
  let have = false
  const r = fakeRunner({ python: () => (have ? '/py312/bin/python' : ''), install: (m) => { if (m === 'https://mirror.example/pbs') { have = true; return 0 } return 1 } })
  await new LocalCore(layout, r, {}).prepare()
  const installs = r.calls.filter(([, , a]) => a.startsWith('python install'))
  assert.deepEqual(installs.map((x) => x[3]), [undefined, 'https://mirror.example/pbs'], 'default source first, then the mirror')

  const none = fakeRunner({ python: () => '', install: () => 1 })
  await assert.rejects(new LocalCore(layout, none, {}).prepare(), { message: '下载失败，请检查网络后重试。' })
}))

test('dependencies that cannot be installed and no previous environment: the reason comes back to the page', () => withRuntime(async (layout) => {
  if (layout.platform === 'win32') writeFileSync(join(layout.runtime, 'bin', 'uv.exe'), '')
  const r = fakeRunner({ ensure: () => ({ status: 3, stdout: '' }) })
  await assert.rejects(new LocalCore(layout, r, {}).installAndWait(100), { message: '未能安装所需组件。安装程序意外退出。' })
  assert.equal(r.calls.filter(([, , a]) => a.includes('deploy_config')).length, 0)
}))

test('Python sources are ranked by a measured download, fastest first; dead ones go last (deps-mirror block 3)', async () => {
  const seen = []
  const speed = { 'https://github.example/dl/t/py.tgz': 80e3, 'https://npm.example/pbs/t/py.tgz': 500e3 }
  const order = await rankPythonMirrors(['', 'https://npm.example/pbs', 'https://dead.example'], 'https://github.example/dl', 't/py.tgz', 1024, 1000,
    async (u) => { seen.push(u); return speed[u] ?? -1 })
  assert.deepEqual(order, ['https://npm.example/pbs', '', 'https://dead.example'])
  assert.equal(seen.length, 3)
  assert.deepEqual(await rankPythonMirrors(['', 'b'], 'd', 'p', 1, 1, async () => 5), ['', 'b'], 'equally fast: policy order')
  const pol = 'python_default = "https://gh.example/dl"   # 注释\nspeed_probe_bytes = 4096\n'
  assert.equal(policyValue('python_default', undefined, pol), 'https://gh.example/dl')
  assert.equal(policyValue('speed_probe_bytes', 'speed_probe_bytes = 1', pol), '1', 'the override wins')
  assert.equal(policyValue('missing', pol), undefined)
})

test('measureSpeed reads only the first bytes; unreachable is -1', async () => {
  const http = await import('node:http')
  const ranges = []
  const srv = http.createServer((req, res) => { ranges.push(req.headers.range); res.writeHead(206); res.end(Buffer.alloc(4096)) })
  await new Promise((r) => srv.listen(0, '127.0.0.1', r))
  try {
    assert.ok(await measureSpeed(`http://127.0.0.1:${srv.address().port}/f`, 4096, 2000) > 0)
    assert.deepEqual(ranges, ['bytes=0-4095'])
    assert.equal(await measureSpeed('http://127.0.0.1:9/f', 4096, 1000), -1)
  } finally { srv.close() }
})

test('the shipped policy carries the Python speed probe the shell reads', () => {
  const pol = readFileSync(new URL('../../core/src/pam/prompts/policies/deps.toml', import.meta.url), 'utf8')
  assert.match(policyValue('python_default', pol), /^https:\/\//)
  assert.ok(policyValue('python_speed_probe', pol))
  assert.ok(Number(policyValue('speed_probe_bytes', pol)) > 0)
})

test('while preparing, progress keeps moving: bytes downloaded so far and when the step started', () => withRuntime(async (layout) => {
  if (layout.platform === 'win32') writeFileSync(join(layout.runtime, 'bin', 'uv.exe'), '')
  let up = false
  const r = fakeRunner({ healthy: () => up })
  const cache = paths(layout).uvCache
  const seen = []
  const runAsync = async (c) => {
    if (c.args.join(' ').includes('core_env.py ensure')) { // 装依赖装了 7 s：期间缓存里多了 50 KB
      mkdirSync(cache, { recursive: true }); writeFileSync(join(cache, 'a.whl'), Buffer.alloc(50_000))
      await new Promise((res) => setTimeout(res, 7000))
    }
    return r.run(c)
  }
  const core = new LocalCore(layout, { ...r, runAsync, start: (c, log) => { up = true; return r.start(c, log) } }, {})
  await core.installAndWait(2000, (p) => seen.push(p))
  const ticks = seen.filter((p) => p.step === 'prepare' && p.state === 'running')
  assert.ok(ticks.length >= 3, `progress ticks while preparing (${ticks.length})`)
  assert.equal(ticks.at(-1).bytes, 50_000)
  assert.ok(ticks.every((p) => p.since === ticks[0].since))
  assert.equal(seen.at(-1).state, 'done')
  assert.equal(await dirBytes(join(layout.home, 'nope')), 0)
}))

test('windows start: the core is launched through Start-Process so it inherits none of Familiar\'s handles; output appended to the log', () => {
  const c = detachedStartCommand({ cmd: 'C:\\Users\\A B\\py.exe', args: ['-X', 'utf8', '-m', 'pam.cli', 'serve'], env: { PATH: 'p' } }, 'C:\\Users\\A B\\.pam-solo\\pam-core.log')
  assert.equal(c.cmd, 'powershell.exe')
  assert.match(c.args.at(-1), /^\(Start-Process -FilePath cmd\.exe -ArgumentList \$env:PAM_START_ARGS -WindowStyle Hidden -PassThru\)\.Id$/)
  assert.equal(c.env.PAM_START_ARGS, '/d /s /c ""C:\\Users\\A B\\py.exe" "-X" "utf8" "-m" "pam.cli" "serve" >> "C:\\Users\\A B\\.pam-solo\\pam-core.log" 2>&1"')
  assert.equal(c.env.PATH, 'p', 'the core environment is passed through')
})

test('failure classification: files in use / missing directory / full disk are never reported as a network problem', () => {
  // 11-15 sunny：清数据重装，.pam-solo 被半删，uv 报 os error 3，以前一律说「下载不了 Python 3.12（网络不通）」
  assert.equal(classifyFailure('error: failed to create directory `C:\\Users\\u\\.pam-solo\\runtime\\python`: 系统找不到指定的路径。 (os error 3)'), 'files')
  assert.equal(classifyFailure('Caused by: The system cannot find the path specified. (os error 3)'), 'files')
  assert.equal(classifyFailure('Access is denied. (os error 5)'), 'files')
  assert.equal(classifyFailure('The process cannot access the file because it is being used by another process. (os error 32)'), 'files')
  assert.equal(classifyFailure('EBUSY: resource busy or locked'), 'files')
  assert.equal(classifyFailure('There is not enough space on the disk. (os error 112)'), 'disk')
  assert.equal(classifyFailure('error: Failed to download https://github.com/x.tar.gz\n  Caused by: error sending request for url'), 'network')
  assert.equal(classifyFailure('operation timed out'), 'network')
  assert.equal(classifyFailure('dns error: failed to lookup address information'), 'network')
  assert.equal(classifyFailure('Failed to download x\n  Caused by: failed to write to `C:\\x` (os error 3)'), 'files', 'a path error wins over the word download')
  assert.equal(classifyFailure('boom'), 'other')
  assert.equal(classifyFailure(''), 'other')
})

test('Python install failing with os error 3 is reported as files, not network, and says what to do', () => withRuntime(async (layout) => {
  if (layout.platform === 'win32') writeFileSync(join(layout.runtime, 'bin', 'uv.exe'), '')
  const r = fakeRunner({ python: () => '', install: () => 1 })
  const runner = { ...r, run: (c) => (c.args.join(' ').startsWith('python install') ? { status: 1, stderr: 'failed to create directory (os error 3)' } : r.run(c)) }
  const steps = []
  const err = await new LocalCore(layout, runner, {}).installAndWait(100, (p) => steps.push(p)).catch((e) => e)
  assert.ok(err instanceof InstallError)
  assert.equal(err.kind, 'files')
  assert.doesNotMatch(err.message, /网络不通/)
  assert.equal(err.message, '无法访问安装文件，请检查文件是否被占用或缺失。')
  assert.doesNotMatch(err.message, /os error 3/)
  assert.deepEqual(steps.at(-1), { step: 'prepare', state: 'failed', error: err.message, kind: 'files' })
  const net = await new LocalCore(layout, { ...r, run: (c) => (c.args.join(' ').startsWith('python install') ? { status: 1, stderr: 'error sending request for url (https://x)' } : r.run(c)) }, {}).installAndWait(100, (p) => steps.push(p)).catch((e) => e)
  assert.equal(net.kind, 'network')
  assert.equal(net.message, '下载失败，请检查网络后重试。')
  assert.equal(steps.at(-1).kind, 'network')
}))

test('install stops the old local service and keeper before touching the data dir, unless a healthy one is already serving', () => withRuntime(async (layout) => {
  if (layout.platform === 'win32') writeFileSync(join(layout.runtime, 'bin', 'uv.exe'), '')
  // 旧核还活着（pid 文件、占着端口）、配置却没了（数据被清）：装之前先停它
  mkdirSync(layout.home, { recursive: true })
  writeFileSync(paths(layout).pid, '4242')
  let up = true
  const r = fakeRunner({ healthy: () => up })
  const order = []
  const runner = {
    ...r,
    kill: (pid) => { order.push(`kill ${pid}`); up = false },
    stopLeftovers: async (port) => { order.push(`leftovers ${port}`) },
    run: (c) => { order.push(`run ${c.args.join(' ').split(' ')[0]}`); return r.run(c) },
    start: (c, log) => { order.push('start'); up = true; return r.start(c, log) },
  }
  await new LocalCore(layout, runner, {}).installAndWait(2000)
  assert.deepEqual(order.slice(0, 2), ['kill 4242', `leftovers ${SOLO_PORT}`], 'old core and leftovers stop first')
  assert.ok(order.indexOf('start') > order.indexOf(`leftovers ${SOLO_PORT}`), 'only then install and start')

  // 已装好、在正常服务：不动它
  writeFileSync(paths(layout).config, 'x')
  const untouched = []
  const r2 = fakeRunner({ healthy: () => true })
  await new LocalCore(layout, { ...r2, kill: (p) => untouched.push(p), stopLeftovers: async () => { untouched.push('leftovers') } }, {}).quiesce()
  assert.deepEqual(untouched, [])
}))

test('the Windows leftover script only stops what this data dir owns (pid file / our own data dir), and reports the rest', () => {
  const s = stopLeftoversScript(18820, 'C:\\Program Files\\Familiar', { homes: ['C:\\Users\\u\\.pam-solo'], pids: [4242] })
  const own = s.indexOf('$own = @(4242)')
  const keeper = s.indexOf('core-keeper.js'), core = s.indexOf('pam.cli*serve')
  const warn = s.indexOf('Write-Output'), task = s.indexOf('Get-ScheduledTask')
  assert.ok(own >= 0 && own < keeper, 'ownership evidence comes first: the pids this data dir recorded')
  assert.ok(keeper >= 0 && keeper < core && core < warn && warn < task,
    'keeper before core (otherwise the keeper restarts it), then the foreign-listener warning, then scheduled tasks')
  assert.match(s, /C:\\Users\\u\\.pam-solo/, 'a command line naming our data dir counts as ours too')
  assert.match(s, /warn 残留进程 pid=/, 'a listener on our port that is not ours is reported, never killed')
  assert.match(s, /ProcessId -ne \$PID/, 'the script itself contains these words and must not kill itself')
  assert.match(s, /core-keeper\\\.js\|pam\\\.cli/, 'scheduled tasks are matched by what they launch, never by name (FamiliarTunnel is untouched)')
  assert.doesNotMatch(s, /FamiliarTunnel/)
  assert.doesNotMatch(s, /CommandLine -like '\*pam\.cli\*serve\*' -and \$_.CommandLine -like '\*--port/,
    'no bare port scan: another data dir on this machine listens on the same port')
  assert.match(stopLeftoversScript(18820), /\$own = @\(\)/, 'no evidence at all: an empty ownership list, nothing gets stopped')
})

test('failure detail describes the cause without exposing raw output, status or log paths', () => {
  const raw = 'C:\\Users\\u\\.pam-solo\\install-failures.log'
  assert.equal(describeFailure({ status: 1, stderr: '', stdout: '' }), '安装程序意外退出。')
  assert.equal(describeFailure({ status: 1, stderr: '', stdout: raw }), '安装程序意外退出。')
  assert.equal(describeFailure({ status: 1, stderr: 'boom\n' }), '安装程序意外退出。')
  assert.equal(describeFailure({ status: 1, stderr: 'no space left on device: ' + raw }), '磁盘空间不足，请腾出空间后重试。')
  assert.match(exitMeaning(-1), /没能启动/)
  assert.match(exitMeaning(null), /系统结束/)
  assert.match(exitMeaning(-1073741819), /崩溃/, 'NTSTATUS 0xC0000005 arrives as a negative number')
  assert.match(exitMeaning(3221225786), /打断/)
  const x = '#< CLIXML\r\n<Objs Version="1.1.0.1"><S S="Error">irm : The remote name could not be resolved: &apos;astral.sh&apos;_x000D__x000A_</S></Objs>'
  assert.equal(clixmlText(x), "irm : The remote name could not be resolved: 'astral.sh'")
  assert.equal(describeFailure({ status: 1, stderr: x }), '下载失败，请检查网络后重试。')
  assert.equal(classifyFailure(clixmlText(x)), 'network', 'the real reason decides the kind, not the added words')
})

test('a step that fails with no stderr says why and writes the full record to the data directory', () => withRuntime(async (layout) => {
  if (layout.platform === 'win32') writeFileSync(join(layout.runtime, 'bin', 'uv.exe'), '')
  const r = fakeRunner()
  const runner = { ...r, run: (c) => (c.args.join(' ').includes('pam.conf.deploy_config') ? { status: 1, stderr: '', stdout: 'step A\nwriting config\nstep B' } : r.run(c)) }
  const seen = []
  await assert.rejects(new LocalCore(layout, runner, {}).installAndWait(100, (p) => seen.push(p)), { message: '无法保存 Familiar 设置。安装程序意外退出。' })
  const failed = seen.at(-1)
  assert.equal(failed.state, 'failed')
  assert.equal(failed.error, '无法保存 Familiar 设置。安装程序意外退出。')
  const rec = readFileSync(paths(layout).installLog, 'utf8')
  assert.ok(rec.includes('无法保存 Familiar 设置') && rec.includes('step B') && rec.includes('退出码：1'))
}))

test('install killed halfway: the marker stays so the next open says "continuing"; finishing or failing clears it', () => withRuntime(async (layout) => {
  if (layout.platform === 'win32') writeFileSync(join(layout.runtime, 'bin', 'uv.exe'), '')
  const marker = paths(layout).installing
  assert.equal(new LocalCore(layout, fakeRunner(), {}).interrupted, false, 'nothing running, no marker')
  // 安装进行中（页面此刻读）：记号在
  let during
  const r = fakeRunner()
  const slow = { ...r, run: (c) => { if (c.args.join(' ').includes('pam.conf.deploy_config')) during = existsSync(marker); return r.run(c) } }
  let up = false
  await new LocalCore(layout, { ...slow, health: async () => (up ? { ok: true, core_id: 'win-solo', role: 'primary' } : null), start: async () => { up = true; return 1 } }, {}).installAndWait(2000)
  assert.equal(during, true, 'marker written before the long step')
  assert.equal(existsSync(marker), false, 'cleared on success')
  await assert.rejects(new LocalCore(layout, fakeRunner({ runStatus: 1 }), {}).installAndWait(100))
  assert.equal(existsSync(marker), false, 'cleared on failure (the failure itself is shown)')
  // 进程被杀：记号还在 → 新进程认出来；很久以前的残留不算
  const core = new LocalCore(layout, fakeRunner(), {})
  writeFileSync(marker, JSON.stringify({ at: Date.now() - 60_000 }))
  assert.equal(core.interrupted, true)
  writeFileSync(marker, JSON.stringify({ at: Date.now() - 31 * 60_000 }))
  assert.equal(core.interrupted, false, 'older than 30 minutes is a leftover, not "continuing"')
  writeFileSync(marker, 'not json')
  assert.equal(core.interrupted, false)
}))

test('a file sitting where a folder is needed (EEXIST, 11-15 sunny round 3) is files, not other', () => {
  assert.equal(classifyFailure("EEXIST: file already exists, mkdir 'C:\\Users\\anyut\\.pam-solo\\runtime'"), 'files')
  assert.equal(classifyFailure('ENOTDIR: not a directory, mkdir C:\\Users\\a\\.pam-solo\\runtime\\x'), 'files')
  assert.equal(classifyFailure('当文件已存在时，无法创建该文件。 (os error 183)'), 'files')
  assert.equal(classifyFailure('something strange happened'), 'other', 'unknown stays other')
  assert.equal(classifyFailure('error sending request for url (https://x)'), 'network', 'network text is not swallowed by the new patterns')
})

test('progress counts what is really downloading: Python lives in runtime/python (not measured before, so the page said 0.0 MB for minutes) and the tick says which small step is running', () => withRuntime(async (layout) => {
  if (layout.platform === 'win32') writeFileSync(join(layout.runtime, 'bin', 'uv.exe'), '')
  let up = false
  const r = fakeRunner({ healthy: () => up })
  const pyDir = paths(layout).pythonDir
  const seen = []
  const runAsync = async (c) => {
    if (c.args.join(' ').includes('core_env.py ensure')) { // 装依赖这几秒：数据目录里 python 目录多了 40 KB（uv 解压 Python 的地方）
      mkdirSync(pyDir, { recursive: true }); writeFileSync(join(pyDir, 'cpython.tar'), Buffer.alloc(40_000))
      await new Promise((res) => setTimeout(res, 4000))
    }
    return r.run(c)
  }
  const core = new LocalCore(layout, { ...r, runAsync, start: (c, log) => { up = true; return r.start(c, log) } }, {})
  await core.installAndWait(2000, (p) => seen.push(p))
  const ticks = seen.filter((p) => p.step === 'prepare' && p.state === 'running' && p.since != null && p.bytes !== undefined)
  assert.ok(ticks.some((p) => p.bytes >= 40_000), 'bytes under runtime/python are counted')
  assert.ok(ticks.some((p) => p.phase === 'deps'), 'the tick names the step that is running (installing dependencies)')
  assert.ok(ticks.every((p) => p.phase === undefined || ['tool', 'python', 'deps', 'config'].includes(p.phase)))
}))

test('output of Windows command-line tools: UTF-8 is kept; GBK (Chinese Windows) is decoded instead of becoming ������', () => {
  const gbk = Buffer.from('bedcbef8b7c3ceca', 'hex') // 拒绝访问 in GBK
  assert.equal(decodeOutput(Buffer.from('拒绝访问 access denied', 'utf8'), true), '拒绝访问 access denied')
  assert.equal(decodeOutput(gbk, true), '拒绝访问')
  assert.ok(!decodeOutput(gbk, true).includes('\ufffd'))
  assert.equal(decodeOutput(Buffer.from('plain ascii'), false), 'plain ascii')
  assert.equal(decodeOutput(Buffer.alloc(0), true), '')
})

test('English package: the failure detail the user can open has no Chinese in it', () => {
  const CJK = /[\u4e00-\u9fff]/
  try {
    setInstallLang('en')
    for (const d of [describeFailure({ status: 1, stderr: '', stdout: '' }), describeFailure({ status: -1073741819, stderr: '错误' }), describeFailure({ status: null, stderr: '' })]) {
      assert.ok(!CJK.test(d), d)
    }
    assert.equal(describeFailure({ status: 1, stderr: '' }), 'The installer stopped unexpectedly.')
    assert.equal(describeFailure({ status: 1, stderr: '磁盘空间不足 (os error 112)' }), 'Free up disk space and try again.')
    for (const st of [null, -1, 0, 1, 2, 0xC0000005, 0xC0000135, 0xC000013A]) assert.ok(!CJK.test(exitMeaning(st)), String(st))
  } finally { setInstallLang('zh') }
  assert.match(exitMeaning(1), /安装程序意外退出/, 'zh stays the default')
})

test('English package: local setup errors and download watchdog use English', () => withRuntime(async (layout) => {
  try {
    setInstallLang('en')
    assert.throws(() => checkHome('/user/.pam', '/user', 'linux'), /cannot use the legacy/)
    rmSync(paths(layout).lock)
    await assert.rejects(new LocalCore(layout).prepare(), /Use the full installer/)
    const result = await realRunner.runWatch({ cmd: process.execPath, args: ['-e', 'setTimeout(() => {}, 5000)'], env: process.env },
      { dir: layout.runtime, windowMs: 1000, needBytes: 1024 })
    assert.match(result.stderr, /^Download too slow .*Trying the next source/)
  } finally { setInstallLang('zh') }
}))

test('English package: a failed Windows launch keeps system details in the log', async t => {
  const platform = Object.getOwnPropertyDescriptor(process, 'platform')
  try {
    setInstallLang('en')
    Object.defineProperty(process, 'platform', { value: 'win32' })
    const runner = { ...realRunner, runAsync: async () => ({ status: 1, stderr: 'access denied', stdout: '' }) }
    const warn = t.mock.method(console, 'warn', () => {})
    await assert.rejects(runner.start({ cmd: 'python.exe', args: [], env: {} }, 'core.log'), { message: 'Familiar could not start. Open it again.' })
    assert.deepEqual(warn.mock.calls.at(-1).arguments, ['Familiar launch failed:', 1, 'access denied'])
  } finally {
    Object.defineProperty(process, 'platform', platform)
    setInstallLang('zh')
  }
})

test('English package: a failed step reports in English end to end (no Chinese prefix, no Chinese separator)', () => withRuntime(async (layout) => {
  if (layout.platform === 'win32') writeFileSync(join(layout.runtime, 'bin', 'uv.exe'), '')
  try {
    setInstallLang('en')
    const seen = []
    await assert.rejects(new LocalCore(layout, fakeRunner({ ensure: () => ({ status: 1, stdout: '' }) }), {}).installAndWait(100, (p) => seen.push(p)), { message: 'Could not install the required components. The installer stopped unexpectedly.' })
    assert.match(readFileSync(paths(layout).installLog, 'utf8'), /\nCommand: .*\nExit code: 1/)
    assert.ok(!/[\u4e00-\u9fff]/.test(seen.at(-1).error), seen.at(-1).error)
  } finally { setInstallLang('zh') }
}))

// ---- 一台设备一个绑定（docs/design/one-core-per-user.md）----
const HA = 'aaaaaaaaaaaaaaaa', HB = 'bbbbbbbbbbbbbbbb'

test('host_id check: only two real, different ids count as another Familiar', () => {
  assert.equal(hostMismatch(HA, HB), true)
  assert.equal(hostMismatch(HA, HA.toUpperCase()), false)
  assert.equal(hostMismatch('', HB), false, 'not bound yet')
  assert.equal(hostMismatch(HA, undefined), false, 'old core reports no host_id')
  assert.equal(hostMismatch(HA, 'short'), false, 'malformed is treated as missing')
  assert.equal(hostIdOk('a1aaaaaaaaaaaaaa'), false, 'base32 has no digit 1')
})

test('retireDir moves the data into archive/ (never deletes), writes retired.json, keeps the log in place and is idempotent', async () => {
  const root = await mkdtemp(join(tmpdir(), 'familiar-retire-'))
  try {
    const dir = join(root, '.pam-solo')
    mkdirSync(join(dir, 'blobs'), { recursive: true })
    writeFileSync(join(dir, 'pam.db'), 'db'); writeFileSync(join(dir, 'pam-core.log'), 'log'); writeFileSync(join(dir, 'config.toml'), '')
    const name = retireDir(dir, HB, Date.UTC(2026, 10, 16, 3, 4, 5))
    assert.equal(name, 'retired-20261116-030405')
    assert.equal(readFileSync(join(dir, 'archive', name, 'pam.db'), 'utf8'), 'db')
    assert.equal(existsSync(join(dir, 'archive', name, 'blobs')), true)
    assert.equal(existsSync(join(dir, 'pam.db')), false)
    assert.equal(existsSync(join(dir, 'pam-core.log')), true, 'the log stays')
    const m = JSON.parse(readFileSync(join(dir, 'retired.json'), 'utf8'))
    assert.deepEqual({ v: m.v, to: m.to, archive: m.archive, moved: [...m.moved].sort() }, { v: 1, to: HB, archive: name, moved: ['blobs', 'config.toml', 'pam.db'] })
    assert.equal(retireDir(dir, HA), name, 'second call: same archive, nothing moved again')
    assert.equal(JSON.parse(readFileSync(join(dir, 'retired.json'), 'utf8')).to, HA)
    assert.deepEqual(readdirSync(join(dir, 'archive')), [name])
  } finally {
    await rm(root, { recursive: true, force: true })
  }
})

test('a retired local core counts as not installed, so the keeper exits and the shell never starts it', async () => {
  await withRuntime(async (layout) => {
    mkdirSync(layout.home, { recursive: true })
    writeFileSync(join(layout.home, 'config.toml'), '')
    const core = new LocalCore(layout, fakeRunner(), {})
    assert.equal(core.installed, true)
    retireDir(layout.home, HB)
    assert.equal(core.retired, true)
    assert.equal(core.installed, false)
  })
})

test('retireIfOther: stops and retires a local core that is not the bound Familiar; leaves the bound one, old cores and unbound devices alone', async () => {
  await withRuntime(async (layout) => {
    const setup = (hostId) => {
      mkdirSync(layout.home, { recursive: true })
      writeFileSync(join(layout.home, 'config.toml'), ''); writeFileSync(join(layout.home, 'pam.db'), 'db'); writeFileSync(join(layout.home, 'pam-core.pid'), '4242')
      let up = true
      const r = fakeRunner()
      const runner = { ...r, kill: (pid) => { up = false; r.kill(pid) }, health: async () => (up ? { ok: true, core_id: 'win-solo', role: 'primary', ...(hostId ? { host_id: hostId } : {}) } : null) }
      return new LocalCore(layout, runner, {})
    }
    assert.equal(await setup(HA).retireIfOther(HA), false, 'it is the bound one')
    assert.equal(await setup(undefined).retireIfOther(HB), false, 'old core without host_id: cannot tell, keep the data')
    assert.equal(await setup(HA).retireIfOther(''), false, 'not bound yet')
    assert.equal(existsSync(join(layout.home, 'retired.json')), false)
    const other = setup(HA)
    assert.equal(await other.retireIfOther(HB), true)
    assert.equal(other.installed, false)
    assert.equal(existsSync(join(layout.home, 'pam.db')), false, 'data moved to archive')
    assert.equal(JSON.parse(readFileSync(join(layout.home, 'retired.json'), 'utf8')).to, HB)
  })
})

test('换主机或重置打断退休时，不拿过期的绑定停核或移动数据', async () => {
  for (const changeAt of ['health', 'quiesce']) await withRuntime(async (layout) => {
    mkdirSync(layout.home, { recursive: true })
    writeFileSync(join(layout.home, 'config.toml'), '')
    writeFileSync(join(layout.home, 'pam.db'), 'db')
    let bound = true, stopped = false
    const core = new LocalCore(layout, { ...fakeRunner(), health: async () => {
      if (changeAt === 'health') bound = false
      return stopped ? null : { ok: true, host_id: HA }
    } }, {})
    core.quiesce = async () => { stopped = true; bound = false }
    assert.equal(await core.retireIfOther(HB, () => bound), false)
    assert.equal(stopped, changeAt === 'quiesce')
    assert.equal(readFileSync(join(layout.home, 'pam.db'), 'utf8'), 'db')
    assert.equal(core.retired, false)
  })
})

test('a core that will not stop (not started by us) keeps its data', async () => {
  await withRuntime(async (layout) => {
    mkdirSync(layout.home, { recursive: true })
    writeFileSync(join(layout.home, 'config.toml'), ''); writeFileSync(join(layout.home, 'pam.db'), 'db')
    const r = fakeRunner()
    const core = new LocalCore(layout, { ...r, health: async () => ({ ok: true, core_id: 'win-solo', role: 'primary', host_id: HA }) }, {})
    assert.equal(await core.retireIfOther(HB), false)
    assert.equal(existsSync(join(layout.home, 'pam.db')), true)
    assert.equal(existsSync(join(layout.home, 'retired.json')), false)
  })
})

test('installing again after a retirement clears the marker so the user can run Familiar on this computer again', async () => {
  await withRuntime(async (layout) => {
    if (layout.platform === 'win32') writeFileSync(join(layout.runtime, 'bin', 'uv.exe'), '') // 包里带的 uv 在 Windows 上叫 uv.exe；不放就会走真的「装 uv」（脚本在测试机上没有任何输出）
    mkdirSync(layout.home, { recursive: true })
    retireDir(layout.home, HB)
    let up = false
    const r = fakeRunner({ healthy: () => up })
    const core = new LocalCore(layout, { ...r, start: (c, log) => { up = true; return r.start(c, log) } }, {})
    await core.installAndWait(2000)
    assert.equal(existsSync(join(layout.home, 'retired.json')), false)
    assert.equal(existsSync(join(layout.home, 'archive')), true, 'the old data stays archived')
  })
})

test('pam-core.log is rotated by the shell by renaming (keep 3), before the core is started and nobody holds the file', () => {
  const dir = mkdtempSync(join(tmpdir(), 'familiar-corelog-'))
  try {
    const f = join(dir, 'pam-core.log')
    writeFileSync(f, 'small')
    assert.equal(rotateCoreLog(f, 100, 3), false, 'under the limit: untouched')
    for (const c of ['A', 'B', 'C', 'D']) { writeFileSync(f, c.repeat(200)); assert.equal(rotateCoreLog(f, 100, 3), true) }
    assert.equal(existsSync(f), false, 'renamed away: the new core creates a fresh file')
    assert.deepEqual(readdirSync(dir).sort(), ['pam-core.log.1', 'pam-core.log.2', 'pam-core.log.3'])
    assert.equal(readFileSync(`${f}.1`, 'utf8')[0], 'D')
    assert.equal(readFileSync(`${f}.3`, 'utf8')[0], 'B', 'the oldest one is dropped')
    assert.equal(rotateCoreLog(join(dir, 'missing.log'), 100, 3), false, 'no file: no error')
  } finally { rmSync(dir, { recursive: true, force: true }) }
})

test('start() rotates an oversized pam-core.log first, so the core never appends to a 50 MB file', () => withRuntime(async (layout) => {
  if (layout.platform === 'win32') writeFileSync(join(layout.runtime, 'bin', 'uv.exe'), '')
  let up = false
  const r = fakeRunner({ healthy: () => up })
  const core = new LocalCore(layout, { ...r, start: (c, log) => { up = true; return r.start(c, log) } }, {})
  await core.installAndWait(2000)
  core.stop(); up = false
  const log = paths(layout).log
  writeFileSync(log, Buffer.alloc(21 * 1024 * 1024, 65))
  await core.start()
  assert.equal(existsSync(`${log}.1`), true)
  assert.equal(statSync(`${log}.1`).size, 21 * 1024 * 1024)
  assert.equal(existsSync(log), false)
}))

// ---- 老用户：正常启动（core-keeper → start()）也要把 config 补齐 ----
// prepare() 是唯一写配置的地方，而正常启动只跑 serve：config 里没有 lan_auto 的数据目录永远是「局域网自动监听关闭」，
// 只在「在这台电脑上运行」那条路上点过一次的用户才有这行。
// 另一个同样要补的键是 web_dir（BUG-49）：老数据目录里可能写着别处 / 已删掉的路径，或者根本没有（Core 起来就没界面）。
// 这两个样例配置都写对着——只有 lan_auto / build 变了才重写，测的才是那两条路。
const configText = (layout, { lanAuto }) => `[gateway]\nport = 18820\ncore_id = "win-solo"\nweb_dir = ${JSON.stringify(paths(layout).web)}\n${lanAuto ? 'lan_auto = true\n' : ''}`
const oldConfig = (layout) => configText(layout, { lanAuto: false })
const newConfig = (layout) => configText(layout, { lanAuto: true })

/** 装好的依赖环境里那个 python（core_env.py 的 runtime/envs/<哈希>/bin|Scripts/python）：写 config 用它，不再跑一遍 ensure */
function writeEnvPy(layout, name = 'abc') {
  const py = join(paths(layout).envs, name, layout.platform === 'win32' ? 'Scripts' : 'bin', layout.platform === 'win32' ? 'python.exe' : 'python')
  mkdirSync(dirname(py), { recursive: true })
  writeFileSync(py, '')
  writeFileSync(join(paths(layout).envs, name, '.ready'), 'ready')
  return py
}

/** 假 runner 的 deploy_config：真的把 config.toml 写成带 lan_auto 的样子（真 Core 也是这么写的），并记下调用顺序。
 *  ensure 可以换掉 core_env.py ensure 回的 python（stale 升级时它回的是**新** hash 环境，和 envPy() 找到的旧环境不同） */
function configRunner(layout, { healthy = () => false, ...rest } = {}) {
  const r = fakeRunner({ healthy, ...rest })
  const calls = []
  const runs = []
  const started = []   // 起核用的那个 python（serveCommand 的 cmd）：防火墙规则要和它指同一个环境
  const runner = {
    ...r,
    calls,   // 只记这一步的顺序（config / start），不用 fakeRunner 自己的调用明细
    runs,
    started,
    run: (c) => {
      if (c.args.join(' ').includes('pam.conf.deploy_config')) {
        runs.push({ cmd: c.cmd, args: c.args.join(' ') })
        calls.push('config')
        writeFileSync(paths(layout).config, newConfig(layout))
        return { status: 0, stderr: '', stdout: 'wrote config\n' }
      }
      return r.run(c)
    },
    start: (c, log) => { calls.push('start'); started.push(c.cmd); return r.start(c, log) },
  }
  return runner
}

test('an old data dir without lan_auto gets its config rewritten before the core starts', () => withRuntime(async (layout) => {
  if (layout.platform === 'win32') writeFileSync(join(layout.runtime, 'bin', 'uv.exe'), '')
  mkdirSync(layout.home, { recursive: true })
  writeFileSync(paths(layout).config, oldConfig(layout))
  writeEnvPy(layout)
  const r = configRunner(layout)
  const core = new LocalCore(layout, r, {})
  assert.equal(core.installed, true)
  assert.equal(core.configLanAuto, false, '老版本写的 config 里没有 lan_auto 这一行')
  await core.start()
  assert.deepEqual(r.calls, ['config', 'start'], '先补配置，再起核')
  assert.equal(r.runs.length, 1)
  assert.equal(r.runs[0].cmd, r.started[0])
  assert.match(r.runs[0].args, /pam\.conf\.deploy_config (win|linux)-solo .*--port 18820/)
  assert.match(readFileSync(paths(layout).config, 'utf8'), /^lan_auto = true$/m, 'start() 之后 config 里出现 lan_auto = true')
  assert.equal(core.configLanAuto, true)
}))

test('config is still topped up when a core is already serving (the shell never gets a second chance to write it)', () => withRuntime(async (layout) => {
  if (layout.platform === 'win32') writeFileSync(join(layout.runtime, 'bin', 'uv.exe'), '')
  mkdirSync(layout.home, { recursive: true })
  writeFileSync(paths(layout).config, oldConfig(layout))
  writeEnvPy(layout)
  const r = configRunner(layout, { healthy: () => true })  // 核已经在答话
  await new LocalCore(layout, r, {}).start()
  assert.deepEqual(r.calls, ['config'], '已经 serving：不再起第二个进程，但配置照补')
  assert.match(readFileSync(paths(layout).config, 'utf8'), /lan_auto = true/)
}))

test('a config that already has lan_auto is not rewritten on every launch; a stale build still is', () => withRuntime(async (layout) => {
  if (layout.platform === 'win32') writeFileSync(join(layout.runtime, 'bin', 'uv.exe'), '')
  mkdirSync(layout.home, { recursive: true })
  writeFileSync(paths(layout).config, newConfig(layout))
  writeEnvPy(layout)
  const r = configRunner(layout, { healthy: () => true })
  const core = new LocalCore(layout, r, {})
  assert.equal(core.configLanAuto, true)
  await core.start()
  assert.deepEqual(r.calls, [], '配置已经齐了：启动不碰配置')
  // 更新之后：在跑的核是旧 build 起的，config 也照样重写一遍（新版本可能改了别的键）
  writeFileSync(paths(layout).build, '6')
  const stale = configRunner(layout, { healthy: () => true })
  await new LocalCore({ ...layout, build: 7 }, stale, {}).start()
  assert.deepEqual(stale.calls, ['config'], 'stale：补配置，但不动正在服务的核')
}))

test('a config that cannot be written only logs: the core still starts with the old one', () => withRuntime(async (layout) => {
  if (layout.platform === 'win32') writeFileSync(join(layout.runtime, 'bin', 'uv.exe'), '')
  mkdirSync(layout.home, { recursive: true })
  writeFileSync(paths(layout).config, oldConfig(layout))
  writeEnvPy(layout)
  const r = fakeRunner()
  const calls = []
  const runner = {
    ...r,
    run: (c) => {
      if (c.args.join(' ').includes('pam.conf.deploy_config')) { calls.push('config'); return { status: 1, stderr: 'Access is denied.' } }
      return r.run(c)
    },
    start: (c, log) => { calls.push('start'); return r.start(c, log) },
  }
  await new LocalCore(layout, runner, {}).start()
  assert.deepEqual(calls, ['config', 'start'], '补配置失败不挡住启动')
  assert.equal(readFileSync(paths(layout).config, 'utf8'), oldConfig(layout), '旧配置原样留着')
}))

test('a successful config command that leaves stale web_dir cannot mark the upgrade complete', () => withRuntime(async (layout) => {
  if (layout.platform === 'win32') writeFileSync(join(layout.runtime, 'bin', 'uv.exe'), '')
  mkdirSync(layout.home, { recursive: true })
  const files = paths(layout)
  writeFileSync(files.build, '504475')
  writeFileSync(files.config, `[other]\nweb_dir = ${JSON.stringify(files.web)}\n[gateway]\nweb_dir = "deleted"\n`)
  const runner = fakeRunner()
  await assert.rejects(new LocalCore({ ...layout, build: 510684 }, runner, {}).start(), { message: '无法加载界面文件，请重新安装 Familiar。' })
  assert.equal(readFileSync(files.build, 'utf8'), '504475')
  assert.equal(existsSync(files.prepared), false)
  assert.equal(runner.calls.some(([op]) => op === 'start'), false)
}))

test('keeper replaces a serving same-build core with a stale candidate web_dir even with a matching stamp', () => withRuntime(async (layout) => {
  if (layout.platform === 'win32') writeFileSync(join(layout.runtime, 'bin', 'uv.exe'), '')
  layout.build = 510684
  mkdirSync(layout.home, { recursive: true })
  const files = paths(layout)
  const candidate = join(layout.home, 'candidate', 'resources', 'Core', 'web')
  mkdirSync(candidate, { recursive: true })
  writeFileSync(join(candidate, 'index.html'), 'old')
  const config = newConfig(layout).replace(JSON.stringify(files.web), JSON.stringify(candidate))
  writeFileSync(files.config, config)
  writeFileSync(files.build, String(layout.build))
  writeFileSync(files.pid, '4242')
  writeFileSync(files.prepared, JSON.stringify({ v: 1, build: layout.build, config_hash: configHash(config, 18820), port: 18820, program: '', firewall_done: false, ts: 1 }))
  let up = true
  const runner = configRunner(layout, { healthy: () => up })
  const core = new LocalCore(layout, { ...runner, kill: () => { up = false }, start: (...args) => { up = true; return runner.start(...args) } }, {})
  const keeper = new Keeper(core, () => {})
  assert.equal(await keeper.tick(), 'updated')
  assert.equal(await keeper.tick(), 'serving')
  assert.deepEqual(runner.calls, ['config', 'start'])
  assert.equal(core.configWebDirOk, true)
}))

// ---- 存量升级：补写 lan_auto 的那条路径也要放行入站（P2）----
// start() 补上 lan_auto = true 之后，核会绑本机私网地址；没有防火墙规则时手机 / 别的电脑只会「连不上」，
// 而壳和页面这边看不到任何错误——只在「在这台电脑上运行」那条路上点过一次的用户，以前升级上来永远没有这条规则。
/** 记下 start() 里那次放行（真 allowFirewallRule 只在 win32 上跑，测试换成假的：谁被调用、用的哪个 python / 环境） */
function watchFirewall(onCall) {
  const calls = []
  const fake = async (run, layout, python, env) => { calls.push({ run: typeof run, layout, python, env }); onCall?.(python); return true }
  return { calls, fake }
}

test('an old data dir upgraded with lan_auto also gets its inbound port allowed (one idempotent firewall call after the config write)', () => withRuntime(async (layout) => {
  if (layout.platform === 'win32') writeFileSync(join(layout.runtime, 'bin', 'uv.exe'), '')
  mkdirSync(layout.home, { recursive: true })
  writeFileSync(paths(layout).config, oldConfig(layout))
  writeEnvPy(layout)
  const r = configRunner(layout)
  const fire = watchFirewall()
  const core = new LocalCore(layout, r, {}, fire.fake)
  await core.start()
  assert.deepEqual(r.calls, ['config', 'start'], '先补配置，再起核')
  assert.equal(fire.calls.length, 1, '补完 lan_auto 就放行一次入站')
  // 放行的必须是起核用的那个 python（serveCommand 拿到的那个），不是另猜的一个环境
  assert.equal(r.started.length, 1)
  assert.equal(fire.calls[0].python, r.started[0], '放行的是起核的那个 python（和 serve 同一个，不另猜一个环境）')
  assert.equal(fire.calls[0].python, '/env/bin/python', '不是 stale：core_env.py 回的就是这一版的环境')
  assert.equal(fire.calls[0].env.PAM_HOME, layout.home)
  assert.equal(fire.calls[0].run, 'function', '放行走的是 LocalCore 自己的 exec（同一个 runner，测试里可替）')
  assert.match(readFileSync(paths(layout).config, 'utf8'), /^lan_auto = true$/m)
}))

// P2：stale 升级时 envPy() 拿到的是**旧** hash 环境（core_env.py 还没跑，新 build 的环境不存在 / 还没切过去）。
// 以前先用旧 py 写防火墙规则、随后才 await envPython() 起新环境：规则长期指着旧 python.exe，新环境绑私网地址照旧被拦。
test('a stale build upgraded in place allows the NEW environment, not the old one envPy() still finds', () => withRuntime(async (layout) => {
  if (layout.platform === 'win32') writeFileSync(join(layout.runtime, 'bin', 'uv.exe'), '')
  mkdirSync(layout.home, { recursive: true })
  writeFileSync(paths(layout).config, newConfig(layout))   // 配置早就齐了：只因为 build 换了一版才重写
  writeFileSync(paths(layout).build, '6')           // 在跑的核是旧 build 起的
  const oldPy = writeEnvPy(layout, 'old-hash')      // 此刻 envPy() 只找得到旧的这个
  const newPy = join(paths(layout).envs, 'new-hash',
    layout.platform === 'win32' ? 'Scripts' : 'bin', layout.platform === 'win32' ? 'python.exe' : 'python')
  const r = configRunner(layout, { ensure: () => ({ status: 0, stdout: `${newPy}\n` }) })
  const seen = []
  const fire = watchFirewall(() => seen.push({ config: readFileSync(paths(layout).config, 'utf8'), pid: existsSync(paths(layout).pid) }))
  const core = new LocalCore({ ...layout, build: 7 }, r, {}, fire.fake)
  assert.equal(core.stale, true)
  await core.start()
  assert.deepEqual(r.calls, ['config', 'start'], '先补配置，再起核')
  assert.equal(r.runs[0].cmd, newPy)
  assert.equal(fire.calls.length, 1, '写过配置就放行一次入站')
  assert.equal(fire.calls[0].python, newPy, '放行的是新环境（envPython() 之后）里的 python.exe，不是 envPy() 找到的旧的')
  assert.notEqual(fire.calls[0].python, oldPy, '规则不能再指向旧 python.exe（新环境入站会一直被拦）')
  assert.match(seen[0].config, /^lan_auto = true$/m, '先写完配置才放行')
  assert.equal(seen[0].pid, false, '放行发生在起核之前：核绑私网地址时入站已经放通')
  assert.equal(r.started.length, 1)
  assert.equal(r.started[0], newPy, '核也是用新环境起的：规则和核指的是同一个 python.exe')
}))

test('a config write that fails is not allowed through the firewall either (no rule for a config that never got written)', () => withRuntime(async (layout) => {
  if (layout.platform === 'win32') writeFileSync(join(layout.runtime, 'bin', 'uv.exe'), '')
  mkdirSync(layout.home, { recursive: true })
  writeFileSync(paths(layout).config, oldConfig(layout))
  writeEnvPy(layout)
  const r = fakeRunner()
  const calls = []
  const runner = {
    ...r,
    run: (c) => {
      if (c.args.join(' ').includes('pam.conf.deploy_config')) { calls.push('config'); return { status: 1, stderr: 'Access is denied.' } }
      return r.run(c)
    },
    start: (c, log) => { calls.push('start'); return r.start(c, log) },
  }
  const fire = watchFirewall()
  await new LocalCore(layout, runner, {}, fire.fake).start()
  assert.deepEqual(calls, ['config', 'start'], '补配置失败不挡启动')
  assert.deepEqual(fire.calls, [], '配置没写成就不放行（没有 lan_auto，核也不会绑私网地址）')
  assert.equal(readFileSync(paths(layout).config, 'utf8'), oldConfig(layout), '旧配置原样留着')
}))

test('a firewall rule that cannot be added only logs: the core still starts with the new config', () => withRuntime(async (layout) => {
  if (layout.platform === 'win32') writeFileSync(join(layout.runtime, 'bin', 'uv.exe'), '')
  mkdirSync(layout.home, { recursive: true })
  writeFileSync(paths(layout).config, oldConfig(layout))
  writeEnvPy(layout)
  const r = configRunner(layout)
  let tried = 0
  const core = new LocalCore(layout, r, {}, async () => { tried++; throw new Error('powershell.exe not found') })
  await core.start()
  assert.equal(tried, 1, '试过一次')
  assert.deepEqual(r.calls, ['config', 'start'], '没有管理员权限也照常起核')
  assert.equal(existsSync(paths(layout).pid), true, '核真的起来了（pid 记下了）')
  assert.match(readFileSync(paths(layout).config, 'utf8'), /^lan_auto = true$/m, '配置照样是补过的')
}))

test('a config that is already current is neither rewritten nor re-allowed on every launch', () => withRuntime(async (layout) => {
  if (layout.platform === 'win32') writeFileSync(join(layout.runtime, 'bin', 'uv.exe'), '')
  mkdirSync(layout.home, { recursive: true })
  writeFileSync(paths(layout).config, newConfig(layout))
  writeEnvPy(layout)
  const r = configRunner(layout, { healthy: () => true })
  const fire = watchFirewall()
  await new LocalCore(layout, r, {}, fire.fake).start()
  assert.deepEqual(r.calls, [], '配置已经齐了：不碰配置')
  assert.deepEqual(fire.calls, [], '也不去动防火墙（每次启动都跑一遍 powershell 是白等）')
}))

test('first launch without a previous runtime configures and allows the newly installed interpreter', () => withRuntime(async (layout) => {
  if (layout.platform === 'win32') writeFileSync(join(layout.runtime, 'bin', 'uv.exe'), '')
  mkdirSync(layout.home, { recursive: true })
  writeFileSync(paths(layout).config, oldConfig(layout))
  const r = configRunner(layout)
  const fire = watchFirewall()
  await new LocalCore(layout, r, {}, fire.fake).start()
  assert.deepEqual(r.calls, ['config', 'start'])
  assert.equal(fire.calls.length, 1)
  assert.equal(fire.calls[0].python, r.started[0])
}))

// ---- 防火墙：lan_auto 绑私网后，Defender 入站不放行就是「对面连不上、这边没反应」 ----
// beta28 P1（`beta28/L2-llmin.md` 的「fbb149d8 复验」§6，证据 `beta28/llmin-shots/fbb/ab-lan.txt`）：
//  `Get-NetFirewallRule -DisplayName Familiar -Direction Inbound` 在 PS 5.1 上是 AmbiguousParameterSet（取规则 + 自检两处），
//  → 删重复从不生效（真机上规则 4 条涨到 5 条）、自检永远假阴性；-Program 指的是 uv venv 的跳板 / junction 别名，不是实跑的 python。
/** 造一条规则（和 firewall.ts 的 FirewallRuleInfo 同形；默认就是「对的那一条」） */
function fwRule(over = {}) {
  return {
    instanceId: '{r1}', displayName: FIREWALL_RULE_NAME, direction: 'Inbound', action: 'Allow', enabled: true,
    profile: 'Private', program: 'C:\\real\\python.exe', localPort: String(SOLO_PORT), ...over,
  }
}
const fwState = (rules, blocks = [], error) => ({ rules, blocks, ...(error ? { error } : {}) })
const fwWant = (over = {}) => ({ name: FIREWALL_RULE_NAME, program: 'C:\\real\\python.exe', port: SOLO_PORT, ...over })
/** 合并脚本（P2：取 + 改一次 powershell）的一次真实输出：两段标记夹两份 JSON —— 改之前一份、改之后一份。
 *  before === after 就是「这一轮什么都不用改」；要验「建了才成」这种，after 给改完之后的状态。 */
const fwOut = (before, after = before) => ({
  status: 0, stdout: `${formatFirewallState(before)}\n${formatFirewallAfterState(after)}`, stderr: '',
})

// ① 参数集：脚本里不能再出现 Get-NetFirewallRule 的 -DisplayName 与 -Direction 同用（PS 5.1 必报 AmbiguousParameterSet）
test('the firewall scripts read rules without the -DisplayName + -Direction combination PowerShell 5.1 rejects (AmbiguousParameterSet)', () => {
  const py = 'C:\\Users\\u\\.pam-solo\\runtime\\envs\\abc\\Scripts\\python.exe'
  const st = fwState([fwRule({ program: py }), fwRule({ instanceId: '{r2}', program: py })])
  const scripts = [firewallInspectScript(py), firewallApplyScript(planFirewall(st, fwWant({ program: py })), fwWant({ program: py }))]
  for (const s of scripts) {
    for (const line of s.split('\n')) {
      if (!line.includes('Get-NetFirewallRule')) continue
      assert.ok(!/-Direction\s/.test(line), `Get-NetFirewallRule 还在传 -Direction：${line.trim()}`)
      assert.ok(!/-DisplayName\s/.test(line), `Get-NetFirewallRule 还在传 -DisplayName（PS 5.1 在 0 条时抛错，见封板 RC P1）：${line.trim()}`)
    }
    assert.ok(s.includes('function Mine([string]$n)'), '取 / 自检同一个口径：都在 Mine 里（枚举 + 过滤）')
    assert.ok(s.includes("$all=@(Get-NetFirewallRule -ErrorAction Stop | Where-Object { [string]$_.Direction -eq \"Inbound\" })"),
      '枚举本身仍然 -ErrorAction Stop（CIM 抖动不能被吞成 0 条），空结果就是空数组')
    assert.match(s, /\.DisplayName\)\.Trim\(\) -eq \$want/, '名字在 Where-Object 里比，不交给 -DisplayName 参数')
  }
  // 建规则时 -Direction 属于 New-NetFirewallRule 自己的参数集，照旧（只有 Get 那条有坑）
  assert.match(scripts[1], /New-NetFirewallRule -DisplayName \$name -Direction Inbound/, 'New 不受影响')
})

// llmin 实测：那台的 NetSecurity（PS 5.1.22621）Set / Remove-NetFirewallRule 没有 -InstanceID 参数（NamedParameterNotFound），
// 只能走管道。删 / 改 / 建都得用真机上存在的参数，否则规则一条都改不动。
test('the apply script only uses parameters the Windows NetSecurity module actually has (no -InstanceID on Set / Remove)', () => {
  const py = 'C:\\Users\\u\\.pam-solo\\runtime\\envs\\abc\\Scripts\\python.exe'
  const st = fwState([fwRule({ program: py }), fwRule({ instanceId: '{r2}', program: py })])
  const s = firewallApplyScript(planFirewall(st, fwWant({ program: py })), fwWant({ program: py }))
  assert.ok(!/Remove-NetFirewallRule -InstanceID/.test(s), 'Remove 走管道，不用 -InstanceID')
  assert.ok(!/Set-NetFirewallRule[^\n]*-InstanceID/.test(s), 'Set 走管道，不用 -InstanceID')
  assert.match(s, /Set-NetFirewallRule -Action Allow -Profile Private -Enabled True -ErrorAction Stop/)
  assert.match(s, /New-NetFirewallRule -DisplayName \$name -Direction Inbound -Action Allow -Profile Private -Program \$program -Protocol TCP -LocalPort \$port -ErrorAction Stop/)
  assert.match(s, /catch \{ Fail \("familiar-firewall: " \+ \$_\.Exception\.Message\) \}/, '写规则那一步的异常原样带出来（不静默）')
  assert.match(s, /-ErrorAction Stop/, '写规则用 Stop，错误才进 catch')
  assert.ok(s.includes(`$program='${py}'`))
  assert.ok(firewallApplyScript(planFirewall(st, fwWant({ program: py })), fwWant({ program: "C:\\a'b\\python.exe" })).includes("$program='C:\\a''b\\python.exe'"),
    '路径里的单引号按 PowerShell 规则转义（用户名 / 目录名可能带）')
  assert.ok(s.includes(`$name='${FIREWALL_RULE_NAME}'`), '按显示名找同一条规则')
})

// ② 幂等：同名同向 5 条重复（真机 fbb 现场）+ 程序 / 端口换过的旧规则 → 只留 1 条
test('planFirewall: five identical duplicates plus stale program / port rules collapse to exactly one inbound allow', () => {
  const want = fwWant()
  const dup = [1, 2, 3, 4, 5].map((i) => fwRule({ instanceId: `{dup${i}}` }))
  const st = fwState([
    ...dup,
    fwRule({ instanceId: '{oldpy}', program: 'C:\\Users\\u\\.pam-solo\\runtime\\envs\\old\\Scripts\\python.exe' }),
    fwRule({ instanceId: '{oldport}', localPort: '18821' }),
    fwRule({ instanceId: '{out}', direction: 'Outbound' }), // 出站同名：不归我们管，不碰
  ])
  const plan = planFirewall(st, want)
  assert.equal(plan.keep?.instanceId, '{dup1}', '留第一条对得上的')
  assert.deepEqual(plan.remove.map((r) => r.instanceId).sort(), ['{dup2}', '{dup3}', '{dup4}', '{dup5}', '{oldport}', '{oldpy}'].sort(),
    '其余 4 条重复 + 旧程序 + 旧端口全删（出站那条不算）')
  assert.equal(plan.create, false, '有能留的就不 New')
  assert.equal(plan.set, false, '已经开着、Allow、私有网络：不 Set')
  assert.deepEqual(plan.warnings, [])
  // 再跑一遍（删完只剩 1 条）：什么都不写
  const again = planFirewall(fwState([fwRule({ instanceId: '{dup1}' })]), want)
  assert.deepEqual(again.remove, [])
  assert.equal(again.create || again.set, false, '第二次运行是空操作')
})

test('planFirewall asks for a New when nothing fits and for a Set when the kept rule is disabled or public-only', () => {
  const want = fwWant()
  const none = planFirewall(fwState([]), want)
  assert.equal(none.create, true)
  assert.equal(none.keep, undefined)
  assert.equal(planFirewall(fwState([fwRule({ enabled: false })]), want).set, true, '规则在但没开：Set 一遍（-Enabled True）')
  assert.equal(planFirewall(fwState([fwRule({ profile: 'Public' })]), want).set, true, '只放行私有网络（Public 的口径要改回来）')
})

// ③ 真实路径：llmin A/B（同机同端口、两条 Block 全关）-Program 写跳板路径 → 连不上；写 junction 别名 → 连不上；
//    写 junction 解开后的真实路径 → 一次就通。防火墙比的是进程镜像的规范化路径。
test('resolveCoreProgram follows a junction / symlink to the real python.exe (the alias path itself never matches)', () => {
  const root = mkdtempSync(join(tmpdir(), 'fw-real-'))
  try {
    mkdirSync(join(root, 'envs', 'abc', 'Scripts'), { recursive: true })
    mkdirSync(join(root, 'runtime', 'python', 'cpython-3.12.16-windows-x86_64-none'), { recursive: true })
    const real = join(root, 'runtime', 'python', 'cpython-3.12.16-windows-x86_64-none', 'python.exe')
    writeFileSync(real, '')
    const alias = join(root, 'envs', 'abc', 'Scripts', 'python.exe')
    symlinkSync(real, alias)
    const canonical = realpathSync.native(real) // macOS 上 /var → /private/var，realpath 会给规范化后的
    const r = resolveCoreProgram(alias)
    assert.equal(r.program, canonical, '-Program 用真实路径')
    assert.equal(r.via, alias)
    assert.equal(r.changed, true, '两者不一致：调用方要记一行 program=… (via …)')
    assert.equal(resolveCoreProgram(canonical).changed, false, '本来就是真实路径：不用多嘴')
  } finally { rmSync(root, { recursive: true, force: true }) }
})

test('resolveCoreProgram hops through a uv venv redirector to the python it actually runs (pyvenv.cfg home)', () => {
  // llmin 实测：Scripts\python.exe 是 274424 字节的跳板，真跑的是 home 下的 104952 字节 python.exe（sys.base_prefix 也是 home）
  const shim = 'C:\\Users\\u\\.pam-solo\\runtime\\envs\\abc\\Scripts\\python.exe'
  const cfg = 'C:\\Users\\u\\.pam-solo\\runtime\\envs\\abc\\pyvenv.cfg'
  const home = 'C:\\Users\\u\\.pam-solo\\runtime\\python\\cpython-3.12-windows-x86_64-none'
  const homePy = home + '\\python.exe'
  const real = 'C:\\Users\\u\\.pam-solo\\runtime\\python\\cpython-3.12.16-windows-x86_64-none\\python.exe'
  const files = { [cfg]: 'home = ' + home + '\nimplementation = CPython\nuv = 0.13.15\n', [homePy]: '', [real]: '' }
  const deps = {
    realpath: (p) => (p.toLowerCase() === homePy.toLowerCase() ? real : p),
    exists: (p) => p in files,
    size: (p) => (p.toLowerCase() === shim.toLowerCase() ? 274424 : 104952),
    read: (p) => files[p] ?? '',
  }
  assert.equal(resolveCoreProgram(shim, deps).program, real, '跳板背后的真 python（junction 也解开）')
  // 拷贝型 venv（pyvenv.cfg 里没有 uv 记号、体积一样）：进程就是 venv 里那个 exe，不跳
  const noMarker = { ...deps, size: () => 104952, read: (p) => (p === cfg ? 'home = ' + home + '\n' : '') }
  assert.equal(resolveCoreProgram(shim, noMarker).program, shim, '不是跳板就别乱跳')
})

// ④ Block 兜底：用户点「取消」留下的入站 Block 压着 Allow（Windows 上 Block 优先，Allow 要 IPsec 认证才能盖过去）
//    → 告警 + 可操作提示；默认不删用户的规则（显式开关 FAMILIAR_FIREWALL_DROP_BLOCK=1 才删）
test('planFirewall warns and gives an actionable hint when a Block rule overrides our allow, and never deletes the user rule unless told to', () => {
  const want = fwWant()
  const blocks = [
    fwRule({ instanceId: '{b1}', displayName: 'TCP Query User{1111}C:\\real\\python.exe', action: 'Block', profile: 'Any', localPort: '' }),
    fwRule({ instanceId: '{b2}', displayName: 'UDP Query User{2222}C:\\real\\python.exe', action: 'Block', profile: 'Any', localPort: '' }),
  ]
  const plan = planFirewall(fwState([fwRule()], blocks), want)
  assert.equal(plan.blocks.length, 2, '两条 Block 都认出来')
  assert.deepEqual(plan.removeBlocks, [], '默认不动用户的 Block 规则')
  const said = plan.warnings.join('\n')
  assert.match(said, /TCP Query User\{1111\}/, '告警里有规则名')
  assert.ok(said.includes('C:\\real\\python.exe'), '告警里有 program')
  assert.match(said, /设置 › 网络 › Windows 防火墙 › 允许应用通过防火墙/, '给用户能照做的那一步')
  const dropped = planFirewall(fwState([fwRule()], blocks), want, { dropBlocks: true })
  assert.equal(dropped.removeBlocks.length, 2, '显式开关打开才删')
  assert.ok(dropped.warnings.join('\n').includes(FIREWALL_DROP_BLOCK_ENV))
  const other = fwRule({ instanceId: '{b3}', action: 'Block', program: 'C:\\other\\python.exe' })
  assert.equal(planFirewall(fwState([fwRule()], [other]), want).blocks.length, 0, '别的程序的 Block 不算压着我们')
})

// ⑤ 自检：规则在但被 Block 压住 → 自己的结论（不是笼统 exit 1）；缺规则 / 指错程序 / 没启用 / 重复也分得开
test('firewallVerdict tells "present but pressed by a Block" apart from missing / wrong program / disabled / duplicate', () => {
  const want = fwWant()
  assert.equal(firewallVerdict(fwState([]), want).code, 'missing')
  const wrong = firewallVerdict(fwState([fwRule({ program: 'C:\\old\\python.exe' })]), want)
  assert.equal(wrong.code, 'wrong-program')
  assert.ok(wrong.message.includes('C:\\old\\python.exe'), '说清规则里指的是谁')
  assert.equal(firewallVerdict(fwState([fwRule({ localPort: '18821' })]), want).code, 'wrong-port')
  assert.equal(firewallVerdict(fwState([fwRule({ enabled: false })]), want).code, 'disabled')
  assert.equal(firewallVerdict(fwState([fwRule(), fwRule({ instanceId: '{r2}' })]), want).code, 'duplicate')
  const blocked = firewallVerdict(fwState([fwRule()], [fwRule({ instanceId: '{b1}', displayName: 'TCP Query User{X}', action: 'Block' })]), want)
  assert.equal(blocked.ok, false)
  assert.equal(blocked.code, 'blocked', '不是 missing，也不是笼统的失败')
  assert.match(blocked.message, /TCP Query User\{X\}/, '点名压着我们的那条 Block')
  assert.match(blocked.message, /Block 优先于 Allow/)
  assert.equal(firewallVerdict(fwState([fwRule()]), want).code, 'ok')
})

// ⑥ 三态：查询失败 ≠ 规则缺失。llmin 实测 `Get-NetFirewallRule -DisplayName Familiar -ErrorAction SilentlyContinue`
//    有过一次瞬时返回 0 条（同一秒严格重查是 1 条）。按「0 条 = missing」就会重演上一轮的假阴性。
test('a failed Get-NetFirewallRule query is its own conclusion (unknown, retry), never "the rule is missing"', () => {
  const want = fwWant()
  const unknown = firewallVerdict(fwState([], [], 'CIM 抖动：The RPC server is unavailable'), want)
  assert.equal(unknown.code, 'unknown', '不是 missing')
  assert.notEqual(unknown.code, 'missing')
  assert.equal(unknown.ok, false)
  assert.match(unknown.message, /CIM 抖动/, '把底层原因带出来')
  assert.match(unknown.message, /再点一次「在这台电脑上运行」/, '给用户可执行的下一步')
  // 查询失败时不许动规则：既不删（拿「0 条」去删没意义），也不建（可能建出第二条）
  const plan = planFirewall(fwState([], [], 'CIM 抖动'), want)
  assert.deepEqual(plan.remove, [])
  assert.equal(plan.create, false, '查不到状态就不建规则')
  assert.equal(plan.set, false)
  assert.deepEqual(plan.removeBlocks, [])
  assert.match(plan.warnings.join('\n'), /已重试一次仍失败/)
  assert.match(plan.warnings.join('\n'), /不改任何规则/)
  // 状态序列化要带上 error（取状态的手写 JSON 也走这条）
  const round = parseFirewallState(formatFirewallState(fwState([], [], 'boom')))
  assert.equal(round.error, 'boom')
  assert.equal(parseFirewallState(formatFirewallState(fwState([], []))).error, undefined, '查询成功时不带 error 字段')
})

test('the inspect script runs the query with -ErrorAction Stop and retries exactly once (no retry loop)', () => {
  const s = firewallInspectScript('C:\\real\\python.exe')
  assert.ok(s.includes('function Mine([string]$n)'), '取 / 自检同一个口径：都在 Mine 里（枚举 + 过滤）')
  assert.ok(!s.includes('Get-NetFirewallRule -DisplayName'),
    '封板 RC P1：不带 -DisplayName 查询（PS 5.1 在「0 条」时抛错，会被当查询失败 → 规则一条都不建）')
  assert.equal((s.match(/Start-Sleep -Milliseconds/g) ?? []).length, 1, '只重试一次')
  assert.match(s, /catch \{/, '有 try/catch')
  assert.ok(!/for \(\$i=0; \$i -lt 3/.test(s), '不是重试循环')
  assert.match(s, /error=\(\$err \+ " \+ " \+ \$err2\)/, '两次错误原因都带上（给日志用）')
  assert.match(s, /error=''/, '查询成功时 error 为空')
  // apply 里自己那两处枚举也不能静默（否则「删了 0 条」和「查不到」分不清）
  const a = firewallApplyScript(planFirewall(fwState([fwRule()]), fwWant()), fwWant())
  assert.ok(!/Get-NetFirewallRule[^\n]*-ErrorAction SilentlyContinue/.test(a))
})

test('the firewall step logs a machine-readable verdict on every conclusion (ok / blocked / missing / unknown)', async () => {
  const py = 'C:\\Users\\u\\.pam-solo\\runtime\\envs\\abc\\Scripts\\python.exe'
  // P2：取状态 + 改规则合成一次 powershell，一次打两份（改之前 / 改之后）。before === after = 「什么都不用改」
  const runWith = (state, after = state) => async () => fwOut(state, after)
  const ok = []
  assert.equal(await allowFirewallRule(runWith(fwState([fwRule({ program: py })])), WIN, py, {}, (m) => ok.push(m)), true)
  assert.ok(ok.some((m) => m.includes('verdict=ok')), '放行成功也有结论行（验收脚本 grep 这个）')
  const missing = []
  assert.equal(await allowFirewallRule(async () => fwOut(fwState([])), WIN, py, {}, (m) => missing.push(m)), false)
  assert.match(missing.at(-1), /verdict=missing/, '查询成功但确实没有规则：这才是 missing')
  const blocked = []
  const pressed = fwState([fwRule({ program: py })], [fwRule({ instanceId: '{b1}', displayName: 'TCP Query User{X}', action: 'Block', program: py })])
  assert.equal(await allowFirewallRule(runWith(pressed), WIN, py, {}, (m) => blocked.push(m)), false)
  assert.match(blocked.at(-1), /verdict=blocked/)
  assert.match(blocked.at(-1), /允许应用通过防火墙/, '中文说明照旧留着')
  // 查询失败：只跑一次 powershell（不写规则），结论是 verdict=unknown
  const calls = []
  const unknown = []
  const bad = fwState([], [], 'The RPC server is unavailable')
  assert.equal(await allowFirewallRule(async (c) => { calls.push(c); return fwOut(bad) }, WIN, py, {}, (m) => unknown.push(m)), false)
  assert.equal(calls.length, 1, '查不到状态就不写规则（也不重试到第二次 powershell）')
  assert.match(unknown.at(-1), /verdict=unknown/)
  assert.ok(!unknown.at(-1).includes('verdict=missing'), '不把查询失败说成规则缺失')
  const hard = []
  assert.equal(await allowFirewallRule(async () => ({ status: 1, stderr: 'Access is denied.' }), WIN, py, {}, (m) => hard.push(m)), false)
  assert.match(hard.at(-1), /verdict=unknown/, 'powershell 本身失败也是 unknown，不猜')
})

/** 一次 powershell 里做完「取状态 → 改 → 再取状态」（P2：两次冷启动 10–15s → 一次 3s 左右）。
 *  这里盯三件事：只跑一次就够；改完的状态是自检的唯一依据；失败只记日志、不抛。 */
test('the firewall step: one powershell does inspect → change → self-check on Windows only; a failure is logged, never thrown', async () => {
  const py = 'C:\\Users\\u\\.pam-solo\\runtime\\envs\\abc\\Scripts\\python.exe'
  const good = fwState([fwRule({ program: py })])
  // 已经对了：一次调用就结束（脚本里该改的那几支都走不到）
  const calls = []
  assert.equal(await allowFirewallRule(async (c) => { calls.push(c); return fwOut(good) }, WIN, py, {}), true)
  assert.equal(calls.length, 1, '取 + 改 + 自检在同一个 powershell 里：只有一次进程')
  assert.equal(calls[0].cmd, 'powershell.exe')
  const script = calls[0].args.join(' ')
  assert.ok(script.includes('Remove-NetFirewallRule') && script.includes('New-NetFirewallRule'),
    '同一个脚本里既会删多余的、也会按需建（做什么由 $keep / $keepOk 决定，不是「写了就算」）')
  assert.ok(script.includes('if (-not $keepOk)'), '已经开着的规则不再 Set 一遍（与 planFirewall 的 set 同一口径）')
  assert.ok(script.includes('AssertMine $name $program $port'), '改完再复查一次（自证在实现里）')
  // 删重复：改之前两条、改之后一条 —— 一次调用、结论 ok
  const dup = fwState([fwRule({ program: py }), fwRule({ instanceId: '{r2}', program: py })])
  const steps = []
  assert.equal(await allowFirewallRule(async (c) => { steps.push(c.args.join(' ')); return fwOut(dup, good) }, WIN, py, {}), true)
  assert.equal(steps.length, 1, '不再有第二次 powershell')
  assert.match(steps[0], /Remove-NetFirewallRule/, '删掉多出来的那条')
  // 规则加不上：原因 + 退出码进日志，不抛
  const logs = []
  assert.equal(await allowFirewallRule(async () => ({ status: 1, stderr: 'Access is denied.' }), WIN, py, {}, (m) => logs.push(m)), false, '没有管理员权限：只记日志')
  assert.match(logs.at(-1), /18820/)
  assert.match(logs.at(-1), /Access is denied/)
  assert.match(logs.at(-1), /退出码 1/, '日志里有退出码（以前只有这个）')
  assert.match(logs.at(-1), /需要管理员权限/, 'Access is denied 要翻译成一句人话')
  // powershell 什么都没说就 exit 1（组策略 / 别的安全软件）：说清楚是「没原因」，不是装作成功
  const silent = []
  assert.equal(await allowFirewallRule(async () => ({ status: 1, stderr: '' }), WIN, py, {}, (m) => silent.push(m)), false)
  assert.match(silent.at(-1), /没有输出原因/)
  // 被 Block 压住：自检的结论写进日志，并给出可操作提示
  const pressed = []
  const blockedState = fwState([fwRule({ program: py })], [fwRule({ instanceId: '{b1}', displayName: 'TCP Query User{X}', action: 'Block', program: py })])
  assert.equal(await allowFirewallRule(async () => fwOut(blockedState), WIN, py, {}, (m) => pressed.push(m)), false)
  assert.match(pressed.join('\n'), /被 Block 规则压住/)
  assert.match(pressed.join('\n'), /允许应用通过防火墙/, '日志里给用户能照做的那一步')
  assert.match(pressed.at(-1), /Block 优先于 Allow/, '自检说的是「为什么连不上」，不是一句退出码')
  // 改之前查得到、改完之后读不回来（模块在半路挂了）：按 unknown 记，不猜「放行了」
  const blind = []
  assert.equal(await allowFirewallRule(async () => ({ status: 0, stdout: formatFirewallState(good), stderr: '' }), WIN, py, {}, (m) => blind.push(m)), false)
  assert.match(blind.at(-1), /读不回状态/)
  assert.match(blind.at(-1), /verdict=unknown/)
  const thrown = []
  assert.equal(await allowFirewallRule(async () => { throw new Error('powershell.exe not found') }, WIN, py, {}, (m) => thrown.push(m)), false)
  assert.match(thrown.at(-1), /powershell\.exe not found/)
  const linux = []
  assert.equal(await allowFirewallRule(async (c) => { linux.push(c); return { status: 0, stderr: '' } }, { ...WIN, platform: 'linux' }, py, {}), false, '不是 Windows：一步都不跑')
  assert.deepEqual(linux, [])
})

test('the firewall rule ends up on the real interpreter: a venv python that is a link gets the resolved path in -Program', async () => {
  const root = mkdtempSync(join(tmpdir(), 'fw-venv-'))
  try {
    mkdirSync(join(root, 'envs', 'abc', 'Scripts'), { recursive: true })
    mkdirSync(join(root, 'runtime', 'python', 'cpython-3.12.16-windows-x86_64-none'), { recursive: true })
    const real = join(root, 'runtime', 'python', 'cpython-3.12.16-windows-x86_64-none', 'python.exe')
    writeFileSync(real, '')
    const alias = join(root, 'envs', 'abc', 'Scripts', 'python.exe')
    symlinkSync(real, alias)
    const seen = []
    const logs = []
    await allowFirewallRule(async (c) => {
      seen.push(c.args.join(' '))
      // P2：一次 powershell 里取 → 建 → 再取；这里给「改之前没有规则、改之后有一条」的真实输出
      return fwOut(fwState([]), fwState([fwRule({ program: real })]))
    }, WIN, alias, {}, (m) => logs.push(m))
    assert.equal(seen.length, 1, 'P2：取 + 建一次 powershell 做完')
    const canonical = realpathSync.native(real)
    assert.ok(seen[0].includes(`$program='${canonical}'`), '-Program 写真实路径（写别名 / 跳板在 llmin 上连不上）')
    assert.ok(!seen[0].includes(`$program='${alias}'`))
    assert.ok(logs.some((m) => m.includes(`familiar-firewall: program=${canonical} (via ${alias})`)), '日志里记一行 program=<real> (via <原路径>)')
  } finally { rmSync(root, { recursive: true, force: true }) }
})

test('preparing on a non-Windows layout never touches powershell for the firewall (the installer is not slowed down on macOS dev boxes)', () => withRuntime(async (layout) => {
  if (layout.platform === 'win32') writeFileSync(join(layout.runtime, 'bin', 'uv.exe'), '')
  let up = false
  const r = fakeRunner({ healthy: () => up })
  const run = { ...r, start: (c, log) => { up = true; return r.start(c, log) } }
  await new LocalCore({ ...layout, platform: 'linux' }, run, {}).installAndWait(2000)
  assert.deepEqual(r.calls.filter(([, cmd]) => cmd === 'powershell.exe'), [], 'linux / macOS 上没有防火墙这一步')
}))

// ---- 深链：自家 scheme 的加入链接把载荷带进包内分流页的 hash ----
test('a familiar://join link ends up in the bundled first-open page hash (web lib/join.ts redeems it there)', () => {
  const payload = 'eyJ2IjoxLCJ0IjoiYWJjIn0'
  assert.equal(joinLoadUrl(`familiar://join#${payload}`), `${FIRST_OPEN_URL}#join=${payload}`)
  assert.equal(joinLoadUrl(`familiar://join/#${payload}`), `${FIRST_OPEN_URL}#join=${payload}`, '系统规范化成 join/#… 之后照样带得进去')
  assert.equal(joinLoadUrl(`familiar-gov://join#${payload}`), `${FIRST_OPEN_URL}#join=${payload}`, '历史 scheme 的链接同样')
  const web = `https://core.example/#join=${payload}`
  assert.equal(joinLoadUrl(web), `${FIRST_OPEN_URL}#join=${payload}`, '局域网和公网加入也只加载包内前端')
  const relayWeb = `https://relay.example/h/abcdefghijklmnop#join=${payload}`
  assert.equal(joinLoadUrl(relayWeb), `${FIRST_OPEN_URL}#join=${payload}`, '中继网页没有可加载页面：转包内分流页，载荷进 hash')
  assert.equal(joinStartUrl(relayWeb), FIRST_OPEN_URL)
  for (const bad of [null, undefined, '', '   ', 'familiar://join', 'https://relay.example/h/abcdefghijklmnop', 42]) {
    assert.equal(joinLoadUrl(bad), null, String(bad))
  }
  assert.equal(new URL(joinLoadUrl(`familiar://join#${payload}`)).hash, `#join=${payload}`, '载荷进的就是 hash（不会发给服务器，页面擦掉）')
})

test('a join link that arrives while the window already sits on the first-open page is a same-document navigation: only the hash changes, so the page has to consume it on hashchange (web main.tsx)', () => {
  // 热启动（窗口已经停在首屏）点 familiar://join#…：receiveLink → load(target) → loadURL 一个同路径、只换 hash 的地址。
  // 文档不重载、模块顶层那次 takeHashJoinLink() 早跑过了 → 页面必须在 hashchange 上再消费一次，否则「点了没反应、令牌留在地址栏」。
  const payload = 'eyJ2IjoxLCJ0IjoiaG90In0'
  const hot = joinLoadUrl(`familiar://join#${payload}`)
  const a = new URL(hot), b = new URL(FIRST_OPEN_URL)
  assert.equal(a.origin, b.origin, '同一个来源：导航守卫按来源放行')
  assert.equal(a.pathname, b.pathname, '同一个文档路径（只换 hash 才不重载）')
  assert.equal(a.search, b.search)
  assert.equal(b.hash, '', '首屏自己不带 hash')
  assert.equal(a.hash, `#join=${payload}`, '要页面消费的就是这一段')
  // 中继网页写法的加入链接同样转成包内分流页的同一个文档、只换 hash（绝不加载中继网页 URL）
  const relayWeb = `https://relay.example/h/abcdefghijklmnop#join=${payload}`
  const converted = new URL(joinLoadUrl(relayWeb))
  assert.equal(converted.origin, b.origin)
  assert.equal(converted.pathname, b.pathname)
  assert.equal(converted.hash, `#join=${payload}`)
})

// ---- D4 本地 Runtime 解耦 + 离线种子 ----
test('the runtime that used to sit in the data dir moves to the machine-local one on the first run (no re-download of Python)', () => withRuntime(async (layout) => {
  if (layout.platform === 'win32') writeFileSync(join(layout.runtime, 'bin', 'uv.exe'), '')
  const pyName = layout.platform === 'win32' ? 'python.exe' : 'python'
  const legacyEp = join(layout.home, 'runtime', 'envs', 'abc', layout.platform === 'win32' ? 'Scripts' : 'bin', pyName)
  mkdirSync(dirname(legacyEp), { recursive: true })
  writeFileSync(legacyEp, '')
  writeFileSync(join(layout.home, 'runtime', 'deps-status.json'), '{"ok":true}')
  await new LocalCore(layout, fakeRunner(), {}).prepare()
  assert.equal(existsSync(join(paths(layout).envs, 'abc', layout.platform === 'win32' ? 'Scripts' : 'bin', pyName)), true, 'the installed environment came along')
  assert.equal(readFileSync(paths(layout).depsStatus, 'utf8'), '{"ok":true}', 'Core keeps reading the same dependency status file')
  assert.deepEqual(readdirSync(join(layout.home, 'runtime')), [], 'nothing is left in the old place')
}))

test('migrateRuntime only fills gaps: an entry the new place already has is left alone, a second run moves nothing', () => {
  const root = mkdtempSync(join(tmpdir(), 'familiar-migrate-'))
  try {
    const from = join(root, 'home', '.pam-solo', 'runtime'), to = join(root, 'rt')
    mkdirSync(join(from, 'envs', 'old'), { recursive: true })
    mkdirSync(join(to, 'envs', 'new'), { recursive: true })
    writeFileSync(join(from, 'envs', 'old', 'f'), '1')
    writeFileSync(join(from, 'deps-status.json'), '{"ok":true}')
    assert.deepEqual(migrateRuntime(from, to).sort(), ['deps-status.json', 'envs'].filter((n) => n !== 'envs'), 'envs already exists here: only the loose file moves')
    assert.equal(existsSync(join(to, 'deps-status.json')), true)
    assert.deepEqual(migrateRuntime(from, to), [], 'second run: nothing left to move')
    assert.deepEqual(migrateRuntime(to, to), [], 'same path: never touches anything')
  } finally { rmSync(root, { recursive: true, force: true }) }
})

test('the offline seed in the package is passed to core_env.py ensure; without one the deps-mirror path stays exactly as it was', () => withRuntime(async (layout) => {
  if (layout.platform === 'win32') writeFileSync(join(layout.runtime, 'bin', 'uv.exe'), '')
  writeFileSync(paths(layout).seed, 'not really a tarball')
  const r = fakeRunner()
  await new LocalCore(layout, r, {}).prepare()
  const ensure = r.calls.find(([, , a]) => a.includes('core_env.py ensure'))
  assert.ok(ensure[2].includes(`--seed ${paths(layout).seed}`), ensure[2])
  rmSync(paths(layout).seed, { force: true })
  const plain = fakeRunner()
  await new LocalCore(layout, plain, {}).prepare()
  assert.ok(!plain.calls.find(([, , a]) => a.includes('core_env.py ensure'))[2].includes('--seed'), 'no seed: unchanged fallback to wheels / mirrors')
}))

test('uv lookup: package bin → installed copy → one already on PATH → the official install script', () => withRuntime(async (layout) => {
  const uv = layout.platform === 'win32' ? 'uv.exe' : 'uv'
  rmSync(join(layout.runtime, 'bin', uv), { force: true })   // 包里没带 uv：第一步就跳过
  assert.equal(findOnPath('uv', layout.platform, { PATH: `${join(layout.home, 'nowhere')}${layout.platform === 'win32' ? ';' : ':'}${join(layout.home, 'bin')}` }), undefined)
  mkdirSync(join(layout.home, 'bin'), { recursive: true })
  writeFileSync(join(layout.home, 'bin', uv), '')
  assert.equal(findOnPath('uv', layout.platform, { PATH: join(layout.home, 'bin') }), join(layout.home, 'bin', uv))
  // 包里没带、机器上也没装过：PATH 上那个直接用，不再下一次
  const bin = join(layout.home, 'bin')
  const r = fakeRunner()
  await new LocalCore({ ...layout, runtime: layout.runtime }, r, { PATH: bin }).prepare()
  assert.equal(r.calls.find(([, , a]) => a.startsWith('python find'))[1], join(bin, uv), 'used the uv from PATH')
  // 本意是「uv 已经在 PATH 上 → 不许再跑下载器 / 装依赖」，盯的是 sh -c 'curl … | sh'、powershell 装 uv、
  // core_env.py ensure 那几步。win32 上 prepare() 之后必然还会调 allowFirewall（src/local-core.ts:878），
  // 而放行防火墙规则本身就是 powershell.exe（allowFirewallRule，src/local-core.ts:430/447）：那条不是下载，
  // 按脚本内容（familiar-firewall 标记）排掉它，剩下的 powershell.exe / sh 仍然必须为空——别放成永真。
  const notDownload = /familiar-firewall/
  const downloads = r.calls.filter(([, cmd, a]) => (cmd === 'powershell.exe' || cmd === 'sh') && !notDownload.test(a ?? ''))
  assert.deepEqual(downloads, [], 'nothing was downloaded')
}))

// ---- BUG-27 / 29 / 38 / 49 ----
test('a program that is not on disk (spawn … ENOENT) is not blamed on files being in use (BUG-29)', () => {
  assert.equal(classifyFailure('spawn C:\\Users\\u\\.pam-solo\\runtime\\bin\\uv.exe ENOENT'), 'other')
  assert.equal(classifyFailure('spawn uv ENOENT'), 'other')
  assert.equal(classifyFailure('ENOENT: no such file or directory, open C:\\x'), 'files', 'a plain ENOENT about a data file stays files')
})

test('the local core cannot bind its port: that is its own kind, not "network" (BUG-27)', () => {
  assert.equal(classifyFailure('OSError: [Errno 98] Address already in use'), 'port')
  assert.equal(classifyFailure('error: could not bind 127.0.0.1:18820 (address already in use)'), 'port')
  assert.equal(classifyFailure('Only one usage of each socket address is normally permitted (os error 10048)'), 'port')
  assert.equal(classifyFailure('端口 18820 已被占用'), 'port')
  assert.equal(classifyFailure('error sending request for url (https://x)'), 'network', 'real network text is untouched')
})

test('the tail of pam-core.log is available for diagnosis when the core will not come up (2 KB, not the whole file)', () => {
  const dir = mkdtempSync(join(tmpdir(), 'familiar-tail-'))
  try {
    const f = join(dir, 'pam-core.log')
    assert.equal(logTail(f), '', 'no file: nothing to show')
    writeFileSync(f, Buffer.alloc(10_000, 65).toString() + 'Traceback (most recent call last):\n  Address already in use\n')
    const tail = logTail(f)
    assert.ok(tail.includes('Address already in use'), tail)
    assert.ok(tail.length <= 2048, `only the last 2 KB (${tail.length})`)
    assert.equal(logTail(f, 64).endsWith('in use'), true, 'the byte limit keeps the newest text')
  } finally { rmSync(dir, { recursive: true, force: true }) }
})

test('the core dies during startup: reports the crash immediately and leaves raw details in the log (BUG-27)', () => withRuntime(async (layout) => {
  layout = { ...layout, port: await freePort() }
  if (layout.platform === 'win32') writeFileSync(join(layout.runtime, 'bin', 'uv.exe'), '')
  mkdirSync(layout.home, { recursive: true })
  writeFileSync(paths(layout).log, 'Traceback (most recent call last):\n  RuntimeError: 端口 18820 被占用\n')
  const r = fakeRunner()
  const runner = { ...r, alive: () => false }   // pid 文件里那个进程已经不在了
  const steps = []
  const t0 = Date.now()
  const err = await new LocalCore(layout, runner, {}).installAndWait(60_000, (p) => steps.push(p)).catch((e) => e)
  assert.ok(Date.now() - t0 < 30_000, 'did not sit out the 60 s timeout')
  assert.ok(err instanceof InstallError)
  assert.equal(err.kind, 'other')
  assert.match(err.message, /启动后立刻退出/)
  assert.equal(err.message, 'Familiar 启动后立刻退出了，请重新打开。')
  assert.equal(steps.at(-1).error, err.message)
  assert.match(logTail(paths(layout).log), /端口 18820 被占用/)
  assert.equal(steps.at(-1).step, 'wait')
  assert.equal(steps.at(-1).state, 'failed')
}))

test('another program holds the port: the failure is its own kind and omits the port and log tail (BUG-27)', async () => {
  const http = await import('node:http')
  const srv = http.createServer((_req, res) => res.end('not familiar'))
  const taken = await new Promise((r) => { srv.once('error', () => r(false)); srv.listen(SOLO_PORT, '127.0.0.1', () => r(true)) })
  if (!taken) { srv.close(); return }  // 这台机器上 18820 已经被占：这条用例没有可测的东西
  try {
    await withRuntime(async (layout) => {
      if (layout.platform === 'win32') writeFileSync(join(layout.runtime, 'bin', 'uv.exe'), '')
      const err = await new LocalCore(layout, fakeRunner(), {}).installAndWait(6_000).catch((e) => e)
      assert.ok(err instanceof InstallError)
      assert.equal(err.kind, 'port')
      assert.equal(err.message, '其他程序占用了 Familiar 的连接端口，请关闭该程序后重试。')
    })
  } finally {
    await new Promise((r) => srv.close(r))
  }
})

test('portOpen tells an open port from a closed one', async () => {
  const http = await import('node:http')
  const srv = http.createServer((_req, res) => res.end('ok'))
  await new Promise((r) => srv.listen(0, '127.0.0.1', r))
  const port = srv.address().port
  try {
    assert.equal(await portOpen(port), true)
    assert.equal(await portOpen(9, '127.0.0.1', 200), false, 'nothing listening there')
  } finally { await new Promise((r) => srv.close(r)) }
})

test('a stale web_dir in config.toml is spotted and rewritten, a correct one is left alone (BUG-49)', () => withRuntime(async (layout) => {
  if (layout.platform === 'win32') writeFileSync(join(layout.runtime, 'bin', 'uv.exe'), '')
  mkdirSync(layout.home, { recursive: true })
  writeEnvPy(layout)
  const core = new LocalCore(layout, configRunner(layout, { healthy: () => true }), {})
  // 老数据目录：web_dir 指着别处（或者根本没有这一行）——Core 起来就没有界面
  writeFileSync(paths(layout).config, '[gateway]\nport = 18820\nlan_auto = true\n', 'utf8')
  assert.equal(core.configWebDirOk, false, 'no web_dir at all')
  const r = configRunner(layout, { healthy: () => true })
  await new LocalCore(layout, r, {}).start()
  assert.deepEqual(r.calls, ['config'], 'rewritten before the core serves')
  // 写对了之后不再重写（deploy_config 用 json.dumps 写值：Windows 路径的反斜杠是转义过的）
  writeFileSync(paths(layout).config, newConfig(layout), 'utf8')
  assert.equal(new LocalCore(layout, fakeRunner(), {}).configWebDirOk, true)
  const again = configRunner(layout, { healthy: () => true })
  await new LocalCore(layout, again, {}).start()
  assert.deepEqual(again.calls, [], 'nothing to fix: no rewrite')
  writeFileSync(paths(layout).config, `[gateway]\nport = 18820\nlan_auto = true\nweb_dir = ${JSON.stringify(join(layout.runtime, 'web-dist'))}\n`, 'utf8')
  assert.equal(new LocalCore(layout, fakeRunner(), {}).configWebDirOk, false, 'a web dir that is not this package counts as wrong')
}))

test('a Python mirror that stalls is dropped after slow_window_s instead of waiting for uv\'s own timeout (BUG-38)', () => withRuntime(async (layout) => {
  if (layout.platform === 'win32') writeFileSync(join(layout.runtime, 'bin', 'uv.exe'), '')
  const pol = join(layout.runtime, 'core', 'src', 'pam', 'prompts', 'policies')
  mkdirSync(pol, { recursive: true })
  writeFileSync(join(pol, 'deps.toml'), 'python_mirrors = ["", "https://mirror.example/pbs"]\nslow_window_s = 7\nslow_min_kbps = 42\n')
  let have = false
  const r = fakeRunner({ python: () => (have ? '/py312/bin/python' : ''), install: (m) => (m === 'https://mirror.example/pbs' ? (have = true, 0) : 0) })
  const watches = []
  const runner = {
    ...r,
    runWatch: async (c, w) => {
      watches.push(w)
      // 默认源（uv 自己那个）卡住：一个窗口里 Python 目录没长够
      return c.env.UV_PYTHON_INSTALL_MIRROR ? r.run(c) : { status: -1, stderr: '下载太慢（7 秒不到 294 KB）：换下一个源' }
    },
  }
  await new LocalCore(layout, runner, {}).prepare()
  assert.equal(watches.length, 2, 'both sources went through the watchdog')
  assert.deepEqual([watches[0].windowMs, watches[0].needBytes], [7000, 42 * 1024 * 7], 'window and threshold come from the policy')
  assert.equal(watches[0].dir, paths(layout).pythonDir, 'the directory it watches is the one uv unpacks Python into')
  assert.equal(r.calls.filter(([, , a]) => a.startsWith('python install')).length, 1, 'the stalled source is not retried, the next one is used')
}))

// ---- D3 Linux：残留进程按 /proc/<pid>/cmdline + environ 找，只停有归属证据的（P1：按端口扫着杀会误停另一个 HOME 的 core）----
test('/proc/<pid>/cmdline is NUL separated, and environ says which data dir a process really uses', () => {
  assert.deepEqual(parseCmdline('/usr/bin/node\0/app/core-keeper.js\0'), ['/usr/bin/node', '/app/core-keeper.js'])
  const env = parseEnviron('PAM_HOME=/home/u/.pam-solo\0PATH=/bin\0')
  assert.deepEqual([env.PAM_HOME, env.PATH], ['/home/u/.pam-solo', '/bin'])
})

test('leftovers are picked by ownership (PAM_HOME / recorded pid / our own child), never by port or command shape', () => {
  const serve = (port, home) => ({ cmd: ['/usr/bin/python3', '-X', 'utf8', '-m', 'pam.cli', 'serve', '--port', String(port)], ...(home ? { env: { PAM_HOME: home } } : {}) })
  const procs = [
    { pid: 10, cmd: ['/usr/bin/node', '/app/resources/dist/core-keeper.js'], env: { PAM_HOME: '/home/u/.pam-solo' } },  // 我的看护
    { pid: 11, ...serve(SOLO_PORT, '/home/u/.pam-solo') },   // 我的旧核
    { pid: 12, ...serve(18080, '/home/u/.pam-solo') },       // 我的、另一个端口：也算我的
    { pid: 13, cmd: ['/usr/bin/node', '/app/dist/boot.js', '--core-keeper'] },  // 本体进程，不是看护、不是核
    { pid: 14, ...serve(SOLO_PORT, '/home/u/.pam-solo') },   // 自己
    { pid: 15, ...serve(SOLO_PORT, '/home/other/.pam-solo') },  // 同一台机器上另一个 HOME 的 Familiar：形状一模一样
  ]
  assert.deepEqual(linuxLeftoverPids(procs, { homes: ['/home/u/.pam-solo'] }, 14), [10, 11, 12],
    'keeper first, then my cores (whatever port they listen on); the other HOME stays (15)')
  assert.deepEqual(linuxLeftoverPids(procs, {}, 14), [], 'no ownership evidence: nothing is touched at all')
  assert.deepEqual(linuxLeftoverPids(procs, { pids: [15] }, 14), [15],
    'a pid this data dir recorded (pam-core.pid / core.json holder) counts as mine')
  assert.deepEqual(linuxLeftoverPids(procs, { spawned: [12] }, 14), [12], 'what we started ourselves is ours too')
  const v = classifyLeftovers(procs, { own: { homes: ['/home/u/.pam-solo'] }, self: 14 })
  assert.equal(v.find((x) => x.pid === 15).why, 'other-home')
  assert.equal(v.find((x) => x.pid === 15).home, '/home/other/.pam-solo')
  assert.equal(v.find((x) => x.pid === 15).port, SOLO_PORT, 'the port is reported, but it is not what decides')
  assert.equal(v.find((x) => x.pid === 11).why, 'home-env')
  assert.equal(v.find((x) => x.pid === 13), undefined, 'not a keeper and not a core: none of our business')
})

test('stopLeftoversLinux stops this data dir\'s leftovers only, and leaves a warning about another HOME\'s core', async () => {
  const root = await mkdtemp(join(tmpdir(), 'familiar-proc-'))
  try {
    const write = (pid, args, env) => {
      mkdirSync(join(root, String(pid)))
      writeFileSync(join(root, String(pid), 'cmdline'), `${args.join('\0')}\0`)
      if (env) writeFileSync(join(root, String(pid), 'environ'), Object.entries(env).map(([k, v]) => `${k}=${v}`).join('\0') + '\0')
    }
    write(21, ['/usr/bin/node', '/opt/familiar/resources/dist/core-keeper.js'], { PAM_HOME: '/home/u/.pam-solo' })
    write(22, ['/usr/bin/python', '-X', 'utf8', '-m', 'pam.cli', 'serve', '--port', String(SOLO_PORT)], { PAM_HOME: '/home/u/.pam-solo' })
    write(23, ['/usr/bin/vim', 'notes.md'])
    // P1 现场：同一台机器上另一个 HOME 的 Familiar，命令行一模一样，只有 PAM_HOME 不同
    write(25, ['/usr/bin/python', '-X', 'utf8', '-m', 'pam.cli', 'serve', '--port', String(SOLO_PORT)], { PAM_HOME: '/home/other/.pam-solo' })
    write(26, ['/usr/bin/node', '/opt/familiar/resources/dist/core-keeper.js'], { PAM_HOME: '/home/other/.pam-solo' })
    mkdirSync(join(root, 'self'))

    const killed = []
    const rep = await stopLeftoversLinux(SOLO_PORT, { procDir: root, self: 99, kill: (pid) => killed.push(pid), own: { homes: ['/home/u/.pam-solo'] } })
    assert.deepEqual(killed, [21, 22], 'my keeper goes first, then my core — nobody else')
    assert.deepEqual(rep.killed, [21, 22])
    assert.deepEqual(rep.kept.map((v) => v.pid), [25, 26], 'the other HOME\'s keeper and core are kept')
    assert.match(rep.warnings.join('\n'), /pid=25/)
    assert.match(rep.warnings.join('\n'), /另一个数据目录（\/home\/other\/\.pam-solo）/)
    assert.match(rep.warnings.join('\n'), new RegExp(`端口=${SOLO_PORT}`))

    // 没有任何归属证据：一个都不杀，别人的核只留告警
    const killed2 = []
    const rep2 = await stopLeftoversLinux(SOLO_PORT, { procDir: root, self: 99, kill: (pid) => killed2.push(pid) })
    assert.deepEqual([rep2.killed, killed2], [[], []], 'no evidence, no kill')
    assert.equal(rep2.kept.length, 4)
    assert.deepEqual(await stopLeftoversLinux(SOLO_PORT, { procDir: join(root, 'missing'), kill: () => {} }),
      { killed: [], kept: [], warnings: [] }, 'no /proc: nothing to do, no throw')
  } finally { rmSync(root, { recursive: true, force: true }) }
})

test('a core answering with another data dir\'s host_id is not ours: quiesce leaves it running and warns with host_id / pid / port', async () => withRuntime(async (layout) => {
  mkdirSync(join(layout.home, 'keys'), { recursive: true })
  writeFileSync(join(layout.home, 'keys', 'noise.key'), Buffer.alloc(32, 7))
  const mine = hostIdOfHome(layout.home)
  assert.match(mine, /^[a-z2-7]{16}$/, 'our host_id is derived from the data dir keys, same formula as Core')
  assert.equal(hostIdOfHome(layout.home), mine, 'stable')
  const other = mine === 'aaaaaaaaaaaaaaaa' ? 'bbbbbbbbbbbbbbbb' : 'aaaaaaaaaaaaaaaa'
  assert.notEqual(other, mine)
  writeFileSync(paths(layout).pid, '2705017')  // P1 现场那个日常实例的 pid

  const said = []
  const warn = console.warn
  console.warn = (m) => said.push(String(m))
  try {
    const calls = []
    const runner = {
      ...fakeRunner(),
      kill: (pid) => calls.push(`kill ${pid}`),
      alive: () => true,
      health: async () => ({ ok: true, core_id: SOLO_NODE, role: 'primary', host_id: other }),
      stopLeftovers: async (port) => { calls.push(`leftovers ${port}`); return { killed: [], kept: [], warnings: [] } },
    }
    const core = new LocalCore(layout, runner, {})
    assert.equal(await core.serving(), false, 'another data dir\'s core does not count as this instance being up')
    await core.quiesce(50, 10, true)
    assert.deepEqual(calls, [], 'neither the pid file nor the leftover scan is touched: that core is not ours')
    const log = said.join('\n')
    assert.match(log, /另一个数据目录的 Familiar/, 'not silent: the foreign core is reported')
    assert.ok(log.includes(other), 'the warning carries the other instance\'s host_id')
    assert.ok(log.includes('pid 2705017'), 'and the pid we found on that port')
    assert.match(log, new RegExp(`端口 ${SOLO_PORT}`))
  } finally { console.warn = warn }
}))

test('the port is not welded to build-info: PAM_PORT overrides it, so two data dirs can listen at once', async () => withRuntime(async (layout) => {
  assert.equal(soloPort({}), SOLO_PORT, 'no PAM_PORT: the build-info default')
  assert.equal(soloPort({ PAM_PORT: '18931' }), 18931)
  assert.equal(soloPort({ PAM_PORT: 'nope' }), SOLO_PORT, 'a bad value falls back to the default instead of blowing up')

  const env = coreEnv(layout, { PAM_PORT: '18931' })
  assert.equal(env.PAM_PORT, '18931', 'PAM_PORT is read back, not overwritten with the build default')
  assert.deepEqual(serveCommand(layout, '/py', env).args.slice(-2), ['--port', '18931'], 'the core is started on it')
  assert.deepEqual(prepareCommand(layout, '/py', env, { web: false }).args.slice(-2), ['--port', '18931'], 'and config.toml is written for it')
  assert.equal(layoutPort({ ...layout, port: 19001 }), 19001, 'an explicit layout port wins (packaging / test doubles)')

  const mine = new LocalCore(layout, fakeRunner(), { PAM_PORT: '18931' })
  assert.equal(mine.port, 18931)
  assert.equal(mine.url, 'http://127.0.0.1:18931')
  assert.notEqual(mine.url, SOLO_URL, 'the default instance and this one are on different ports')

  const http = await import('node:http')
  const srv = http.createServer((_req, res) => res.end('not familiar'))
  const taken = await new Promise((r) => { srv.once('error', () => r(false)); srv.listen(SOLO_PORT, '127.0.0.1', () => r(true)) })
  if (!taken) { srv.close(); return }  // 这台机器上默认端口已经被占：这条用例没有可测的现场
  try {
    assert.equal(await portOpen(SOLO_PORT), true)
    const heard = []
    const runner = {
      ...fakeRunner(),
      health: async (url) => { heard.push(url); return null },
      stopLeftovers: async (port) => { heard.push(`leftovers ${port}`); return { killed: [], kept: [], warnings: [] } },
    }
    const second = new LocalCore(layout, runner, { PAM_PORT: '18931' })
    await second.quiesce(50, 10, true)
    assert.ok(heard.includes('http://127.0.0.1:18931'), 'it looks at its own port, not at the occupied one')
    assert.ok(heard.includes('leftovers 18931'), 'and cleans up on its own port only')
    assert.ok(!heard.includes(`leftovers ${SOLO_PORT}`), 'the instance on the default port is left alone')
    assert.equal(await portOpen(18931), false, 'nothing was bound there by this test: the second instance can take it')
  } finally {
    await new Promise((r) => srv.close(r))
  }
}))
