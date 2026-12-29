// 覆盖安装（整棵替换 resources\Core）的两条硬要求，D-2 / D-3：
//   D-2：换文件之前必须先把本机核与看护停掉（core-maintenance.ts 的 stop → replace → start，main.ts 用它包住起安装程序那一步）。
//        核的 PYTHONPATH 指着 resources\Core\core\src，安装程序边解压它边 import —— 这就是 V4 覆盖窗口里 6 次 KeyError 的来源。
//   D-3：PAM_PORT 没生效，丢的地方不是 Start-Process 传 env，而是「端口决策发生在长驻看护那只进程里」。
//        这里两条都有：顺序用假件断言（不真装），职责用真的 runKeeper + 真的 pipe 断言。
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { execFile } from 'node:child_process'
import { createHash } from 'node:crypto'
import { existsSync } from 'node:fs'
import { mkdtemp, rm } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'
import { createServer } from 'node:net'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { UPDATE_FAILED, installCoreUpdate, replaceCoreSafely } from '../dist/core-maintenance.js'
import { haltKeeper, keeperEnv, keeperPipe, runKeeper } from '../dist/core-keeper.js'

let testPipeSeq = 0
const testPipe = (dir, name) => process.platform === 'win32'
  ? keeperPipe(`test-${process.pid}-${++testPipeSeq}-${name}`)
  : join(dir, name)
import { PORT_ENV, SOLO_PORT, coreEnv, coreJsonPort, layoutPort, portMismatchHint, serveCommand } from '../dist/local-core.js'
import { Updater } from '../dist/update.js'

const sleep = (ms) => new Promise((r) => setTimeout(r, ms))
const LAYOUT = { runtime: '/pkg/Core', home: '/home/u/.pam-solo', platform: 'linux', runtimeDir: '/rt' }

/** 同 core-keeper.test.mjs：看护只认这几个方法 */
function fakeCore(o = {}) {
  return {
    installed: true, starting: false, stale: false, up: false, starts: 0, stops: 0,
    async serving() { return this.up },
    async start() { this.starts++; this.up = true },
    async quiesce(waitMs, stepMs, force) { this.stops++; this.quiesced = { waitMs, stepMs, force }; this.up = false },
    ...o,
  }
}

/** 记下「谁先谁后」的三步替身：replace 的结果由调用方指定 */
function steps(order, how = 'taken-over', o = {}) {
  return {
    stop: async () => { order.push('stop') },
    replace: async () => { order.push('replace'); return how },
    start: async () => { order.push('start') },
    ...o,
  }
}

test('D-2 覆盖安装：先停核与看护 → 再替换 resources\\Core → 再拉起（AppImage / 就地换文件那条路）', async () => {
  const order = []
  const logs = []
  assert.equal(await replaceCoreSafely(steps(order, 'replaced'), (m) => logs.push(m)), 'replaced')
  assert.deepEqual(order, ['stop', 'replace', 'start'], '顺序不能反：壳/看护还活着时替换 = 一边 import 一边被换文件')
})

test('D-2 Windows：安装程序接管（--force-run），这一侧停完就换、不再自己起（起了会和安装程序抢端口）', async () => {
  const order = []
  assert.equal(await replaceCoreSafely(steps(order, 'taken-over')), 'installing')
  assert.deepEqual(order, ['stop', 'replace'])
})

test('D-2 护栏：停不掉就不换文件（宁可这版放着，也不让正在跑的核读半新源码）', async () => {
  const order = []
  const logs = []
  const out = await replaceCoreSafely(steps(order, 'taken-over', {
    stop: async () => { order.push('stop'); throw new Error('看护停不掉：它会边装边把核拉起来') },
  }), (m) => logs.push(m))
  assert.equal(out, 'blocked')
  assert.deepEqual(order, ['stop'], 'replace 一次都没被调用')
  assert.match(logs[0], /没停下来，这次不换文件/)
  assert.match(logs[0], /边装边把核拉起来/)
})

test('D-2 回滚：替换没成（安装程序起不来）→ stop → replace → start，把这一版的核与看护拉回来', async () => {
  const order = []
  assert.equal(await replaceCoreSafely(steps(order, 'failed')), 'failed')
  assert.deepEqual(order, ['stop', 'replace', 'start'], '不然用户落到「壳开着、核没了」')
})

test('D-2 回滚：replace 自己抛了也走 start，异常不往上漏给 IPC', async () => {
  const order = []
  const logs = []
  const out = await replaceCoreSafely(steps(order, 'taken-over', {
    replace: async () => { order.push('replace'); throw new Error('spawn EACCES') },
  }), (m) => logs.push(m))
  assert.equal(out, 'failed')
  assert.deepEqual(order, ['stop', 'replace', 'start'])
  assert.match(logs[0], /换文件这一步失败.*spawn EACCES/)
})

test('D-2 真的：halt 一声，真看护把本机核强制停掉（quiesce force）再退出', async () => {
  const dir = await mkdtemp(join(tmpdir(), 'keeper-halt-'))
  const pipe = testPipe(dir, 'k.sock')
  const core = fakeCore({ up: true })
  const logs = []
  const keeper = runKeeper(core, (m) => logs.push(m), pipe, 20)
  await sleep(60)
  assert.equal(core.starts, 0, '核在服务：看护不动它')
  assert.equal(await haltKeeper(pipe, 5_000), 'halted')
  await keeper
  assert.equal(core.stops, 1, '收到 halt 先停核，不是自己先退')
  assert.deepEqual(core.quiesced, { waitMs: 10_000, stepMs: 250, force: true }, '强制停：pid 文件 + 归属证据内的残留核都算')
  assert.equal(core.up, false)
  assert.ok(logs.some((m) => /收到 halt：停掉本机 Familiar、看护退出/.test(m)), '日志里留下这次为什么停核')
  await rm(dir, { recursive: true, force: true })
})

test('D-2 halt 的三种结果：没有看护 = absent；占位上是不认 halt 的老版本 = refused（要按进程兜底）', async () => {
  const dir = await mkdtemp(join(tmpdir(), 'keeper-halt-'))
  assert.equal(await haltKeeper(testPipe(dir, 'nobody.sock'), 2_000), 'absent', '压根没有占位')
  const pipe = testPipe(dir, 'old.sock')
  // 老版本看护：收下连接，一个字节都不回（暂停的 socket 不读的话，close 会一直等；测试结束前自己把它们掐掉）
  const conns = []
  const srv = createServer((s) => { conns.push(s); s.on('error', () => {}) })
  await new Promise((r) => srv.listen(pipe, r))
  try {
    assert.equal(await haltKeeper(pipe, 300), 'refused', '不能当成 halted：那样安装程序会在核还活着的时候开始换文件')
  } finally {
    conns.forEach((s) => s.destroy())
    await new Promise((r) => srv.close(r))
  }
  await rm(dir, { recursive: true, force: true })
})

test('D-3 定责：端口是「起核的那只进程」的 env 决定的 —— 带 PAM_PORT 的新看护占不到占位，它那份端口从没进过 start()', async () => {
  const dir = await mkdtemp(join(tmpdir(), 'keeper-port-'))
  const pipe = testPipe(dir, 'k.sock')
  const atLogin = fakeCore({ up: true })   // 登录自启那只（HKCU Run 带不了环境变量）：env 里没有 PAM_PORT
  const fromShell = fakeCore({ up: true }) // 用户带 PAM_PORT=28610 起壳时新拉的那只
  const firstLogs = []
  const first = runKeeper(atLogin, (m) => firstLogs.push(m), pipe, 20)
  await sleep(60)
  assert.ok(firstLogs.includes('开始看护这台电脑上的 Familiar'), '首个看护必须真正占到占位，不能监听失败伪装通过')
  const logs = []
  await runKeeper(fromShell, (m) => logs.push(m), pipe, 20)
  assert.deepEqual(logs, ['已有这台电脑上的 Familiar 看护在运行'], '用户那只看护启动即退：占位在别人手里')
  assert.equal(fromShell.starts, 0, '它一次 start() 都没有：端口决策压根没到它手上')
  assert.equal(atLogin.stops, 0)

  // 同一段代码、两份 env：port 与 --port 就差在「谁来做 start() 这个决定」
  assert.equal(layoutPort(LAYOUT, {}), SOLO_PORT, '登录自启那只：build-info 的默认端口')
  assert.deepEqual(serveCommand(LAYOUT, '/py', coreEnv(LAYOUT, {})).args.slice(-2), ['--port', String(SOLO_PORT)])
  assert.deepEqual(serveCommand(LAYOUT, '/py', coreEnv(LAYOUT, { [PORT_ENV]: '28610' })).args.slice(-2), ['--port', '28610'],
    '有 PAM_PORT 的那只会起在 28610：取值链本身没问题')
  // 壳 → 看护 这一段 env 是带上了的（main.ts 原样把这份 env 交给 spawn）：丢的不是起进程这一步
  assert.equal(keeperEnv({ [PORT_ENV]: '28610' })[PORT_ENV], '28610')

  atLogin.installed = false
  await first
  await rm(dir, { recursive: true, force: true })
})

test('D-3 env 真的跨得过去：按 keeperEnv 拼出来的那份 env 起真子进程，子进程读到的是壳设的端口', async () => {
  const e = keeperEnv({ [PORT_ENV]: '28610', PATH: process.env.PATH })
  const got = await new Promise((res) => {
    execFile(process.execPath, ['-e', `process.stdout.write(String(process.env[${JSON.stringify(PORT_ENV)}]))`],
      { env: e, timeout: 20_000 }, (err, stdout) => res(err ? `err ${err.message}` : stdout))
  })
  assert.equal(got, '28610', 'env 拼装 + execFile 这一段是通的：D-3 丢的不是「env 没传进子进程」')
})

test('D-3 真进程：长驻进程的 env 在它启动那一刻就定了，后来带 PAM_PORT 起的那只壳改不动它', async () => {
  // 子进程 = 登录自启的看护（HKCU Run 的值带不了环境变量：env 里没有 PAM_PORT）。
  // 它用的是同一个 layoutPort / 同一份 build-info，只是它的 process.env 里没有那个变量 —— 于是端口是默认值。
  const localCore = fileURLToPath(new URL('../dist/local-core.js', import.meta.url))
  const code = `
    const { layoutPort } = require(${JSON.stringify(localCore)})
    process.stdin.once('data', () => {
      process.stdout.write(String(layoutPort(${JSON.stringify(LAYOUT)}, { ...process.env })))
      process.exit(0)
    })`
  const child = spawn(process.execPath, ['-e', code], {
    env: { FAMILIAR_VARIANT_STRICT: '0', PATH: process.env.PATH },  // 同登录自启：没有 PAM_PORT
    stdio: ['pipe', 'pipe', 'ignore'],
  })
  let out = ''
  child.stdout.setEncoding('utf8')
  child.stdout.on('data', (d) => { out += d })
  await sleep(150)                 // 它已经起来了（= 登录后一直在跑的那只）
  child.stdin.write('go\n')        // 壳这时才带 PAM_PORT=28610 起来，问它一句
  const ended = new Promise((r) => child.once('exit', r))
  assert.equal(layoutPort(LAYOUT, { [PORT_ENV]: '28610' }), 28610, '壳那一侧算出来是 28610')
  await ended
  assert.equal(out, String(SOLO_PORT), '看护那一侧算出来还是 build-info 的默认端口：它的 env 里没有 PAM_PORT')
})

test('D-3 排障线索：core.json 的端口和壳等的那一头对不上时，日志里给出能照做的一句话', () => {
  assert.equal(coreJsonPort('{"pid":1,"role":"serve","port":18820}'), 18820)
  assert.equal(coreJsonPort('{"pid":1}'), undefined, '老核没写端口：不下结论')
  assert.equal(coreJsonPort('not json'), undefined)
  assert.equal(coreJsonPort('{"port":70000}'), undefined)

  const hint = portMismatchHint(28610, 18820)
  assert.match(hint, /28610/)
  assert.match(hint, /18820/)
  assert.match(hint, new RegExp(PORT_ENV))
  assert.match(hint, /登录时拉起的看护/)
  assert.equal(portMismatchHint(18820, 18820), null, '对得上就闭嘴')
  assert.equal(portMismatchHint(28610, undefined), null, '核没报端口也不猜')
})

// ─── 装新版的收尾（agy 终审 672e18f2 意见 1 / 2）─────────────────────────────────────────
//  意见 1：installLinuxUpdate 把「relaunch + quit」当成通用的 start 传了下去，replace 抛错回滚时
//          replaceCoreSafely 照样调 start() → **失败回滚反而把壳重启了**，紧跟其后那句 installFailed 也跟着没了。
//  意见 2：stopCoreForUpdate() 返回 blocked（停不干净）时两条路径都没调 installFailed，界面点「重启更新」毫无反应。
//  这里全部用替身断言：不真装、不真卸、不真起进程。

/** 装新版的三步替身：只记「谁被调了几次」，replace 的结局由调用方指定 */
function rollout(order, how, o = {}) {
  const seen = { relaunch: 0, rollback: 0, fail: [] }
  return {
    seen,
    steps: {
      stop: async () => { order.push('stop') },
      replace: async () => { order.push('replace'); return how },
      relaunch: () => { seen.relaunch++; order.push('relaunch') },
      rollback: async () => { seen.rollback++; order.push('rollback') },
      fail: (reason) => { seen.fail.push(reason); order.push('fail') },
      ...o,
    },
  }
}

test('意见 1 Linux AppImage：真换掉了才 relaunch（一次），没有回滚、也不报失败', async () => {
  const order = []
  const { seen, steps } = rollout(order, 'replaced')
  assert.equal(await installCoreUpdate(steps), 'replaced')
  assert.deepEqual(order, ['stop', 'replace', 'relaunch'], '换好了 → 重启自己（AppImage 只能靠重启生效）')
  assert.equal(seen.relaunch, 1)
  assert.equal(seen.rollback, 0, '换成了就没有回滚这一说')
  assert.deepEqual(seen.fail, [], '成功了不报失败')
})

test('意见 1 Linux 回滚：replace 抛了 → 只把这一版的核拉起来，relaunch 一次都没调，失败照常报给界面', async () => {
  const order = []
  const localCore = { starts: 0, async start() { this.starts++ } }
  const { seen, steps } = rollout(order, 'taken-over', {
    replace: async () => { order.push('replace'); throw new Error('replace 换不动') },
    rollback: async () => { order.push('rollback'); await localCore.start() },
  })
  assert.equal(await installCoreUpdate(steps), 'failed')
  assert.deepEqual(order, ['stop', 'replace', 'rollback', 'fail'], '回滚不是「重启壳」，是「把核拉回来 + 报失败」')
  assert.equal(seen.relaunch, 0, '失败回滚把壳重启了 = 用户看到窗口重开、却什么都没装上')
  assert.equal(localCore.starts, 1, 'localCore.start() 真被调了一次')
  assert.deepEqual(seen.fail, [UPDATE_FAILED], 'installFailed 没被吞掉：页面「再试一次」还留着')
})

test('意见 1 Windows：安装程序没起来（replace 返回 failed）→ 起看护与核回滚，壳不重启', async () => {
  const order = []
  const { seen, steps } = rollout(order, 'failed')
  assert.equal(await installCoreUpdate(steps), 'failed')
  assert.deepEqual(order, ['stop', 'replace', 'rollback', 'fail'])
  assert.equal(seen.relaunch, 0, 'Windows 这条路从不 replaced：安装程序带 --force-run 自己拉起新版')
  assert.equal(seen.rollback, 1)
  assert.deepEqual(seen.fail, [UPDATE_FAILED])
})

test('意见 2 停不干净（blocked）：两条平台路径都报失败，replace 一次都没调', async () => {
  // 两条路径的差别只在 replace 的结局：Windows 起安装程序（taken-over）、Linux 换 AppImage（replaced）
  for (const how of ['taken-over', 'replaced']) {
    const order = []
    const { seen, steps } = rollout(order, how, {
      stop: async () => { order.push('stop'); throw new Error('看护停不掉：它会边装边把核拉起来') },
    })
    assert.equal(await installCoreUpdate(steps), 'blocked', how)
    assert.deepEqual(order, ['stop', 'fail'], `${how}：停不下来就什么都没换`)
    assert.equal(seen.relaunch, 0, `${how}：核都没停，谈不上重启`)
    assert.equal(seen.rollback, 0, `${how}：停这一步抛了，核本来就没被停，不用回滚`)
    assert.deepEqual(seen.fail, [UPDATE_FAILED], `${how}：blocked 不许静默——界面必须收到 install_failed`)
  }
})

test('意见 2 界面真的收到：installCoreUpdate 的 fail 落到 Updater 上就是 state=install_failed + 既有词表里的原因码', async () => {
  const body = Buffer.from('fake installer bytes')
  const sha = createHash('sha256').update(body).digest('hex')
  const fetch = async (url) => url.includes('/manifest')
    ? new Response(JSON.stringify({ version: '0.3.9.4+500', build: 500, url: '/v1/app/linux-zh.AppImage', sha256: sha, size: body.length }))
    : new Response(body)
  const dir = join(await mkdtemp(join(tmpdir(), 'familiar-blocked-')), 'updates')
  try {
    const u = new Updater({ dir, build: 499, locale: 'zh', fetch, platform: 'linux' })
    await u.check(['https://familiar.yoliyoli.uk/'])
    const file = u.ready.file
    const order = []
    const { seen, steps } = rollout(order, 'replaced', {
      stop: async () => { order.push('stop'); throw new Error('本机核还在答话（端口没放开）') },
      fail: (reason) => { seen.fail.push(reason); u.installFailed(reason) },
    })
    assert.equal(await installCoreUpdate(steps), 'blocked')
    assert.deepEqual(u.status, { state: 'install_failed', version: '0.3.9.4', reason: 'launch_failed' },
      '页面据此说「没装上，点击重试」；reason 取的是既有词表，不是新造的词')
    assert.equal(existsSync(file), false, '就绪的包撤掉了，别让托盘和关于页继续挂着「重启更新」')
    assert.equal(UPDATE_FAILED, 'launch_failed', '原因码与 web lib/bridge.ts 的 UpdateStatus 词表对齐')
  } finally {
    await rm(dir, { recursive: true, force: true })
  }
})
