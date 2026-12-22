// 断网首装的鸡生蛋 + 单遍落位（P2）：包里的 runtime-seed.tar.gz 要能自己跑起来，而且只能解一遍。
// 以前启动链是 uv → python（uv python find 找不到就 uv python install，联网）→ 才有 python 去跑 core_env.py ensure --seed；
// 干净机器断网就卡在第二环，种子永远轮不到用。现在：1ms 读 seed-manifest.json 判版本 → 系统 tar 一次解到
// runtime/envs/<哈希>.stage → 拿 <stage>/<python_rel> 跑 ensure --seed-dir <stage>（core_env.py 只搬不再解）。
// 这里用真的 tar、真的可执行脚本把那条路整体走一遍，盯的是「种子命中时一次 uv / 一次联网动作都没有」+「tar 只解一遍」。
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { test } from 'node:test'
import { LocalCore, configHash, lockDigest, parseSeedManifest, paths, realRunner, seedArchOk, seedExtractCommand, seedStageDir, systemTar } from '../dist/local-core.js'

// 只有 POSIX 能这么测：种子里那个「解释器」是 #!/bin/sh 脚本，解包用的是 /usr/bin/tar
const POSIX = process.platform === 'darwin' || process.platform === 'linux'
const skip = POSIX ? false : `需要 /usr/bin/tar 与 /bin/sh（当前 ${process.platform}）`

/** 这一版依赖的 uv.lock；种子的 manifest 必须写着它的哈希（sha256 前 12 位，core_env.py 的 lock_hash）才算同一版 */
const LOCK_TEXT = 'uv.lock: this version of the deps\n'
const LOCK_HASH = lockDigest(Buffer.from(LOCK_TEXT))

/** 记账 runner：命令真跑（tar 要真解、脚本要真执行），只把每条命令记下来，供断言「有没有联网动作」「解了几遍」 */
function recordingRunner() {
  const calls = []
  const note = (c) => { calls.push(c); return realRunner.run(c) }
  return {
    calls,
    run: note,
    runAsync: async (c) => note(c),
    start: async () => { throw new Error('首装这一步不该起核') },
    kill: () => {},
    alive: () => false,
    health: async () => null,
  }
}

async function withLayout(fn) {
  const root = mkdtempSync(join(tmpdir(), 'familiar-seed-test-'))
  try {
    // 与 local-core.test.mjs 的 withRuntime 同一个形状：包里那份 Core、数据目录、机器本地 Runtime 各在各处
    const runtime = join(root, 'Core'), home = join(root, 'home', '.pam-solo'), runtimeDir = join(root, 'runtime')
    mkdirSync(join(runtime, 'core'), { recursive: true }); mkdirSync(join(runtime, 'bin'), { recursive: true }); mkdirSync(join(runtime, 'web'))
    writeFileSync(join(runtime, 'core', 'uv.lock'), LOCK_TEXT)
    await fn({ root, runtime, home, runtimeDir, layout: { runtime, home, platform: process.platform, runtimeDir } })
  } finally {
    rmSync(root, { recursive: true, force: true })
  }
}

/** 假解释器：模拟 core_env.py ensure 被这么调一次的样子——把收到的参数记下来，把这一版环境的 python 落到
 *  envs/<哈希>/bin/python（真 ensure 命中种子时干的就是这件事），再把它的路径打到 stdout 最后一行 */
const interpreterScript = [
  '#!/bin/sh',
  'printf \'%s\\n\' "$@" > "$SEED_RECORD"',
  'mkdir -p "$(dirname "$SEED_ENV_PY")"',
  'printf \'#!/bin/sh\\nexit 0\\n\' > "$SEED_ENV_PY"',
  'chmod +x "$SEED_ENV_PY"',
  'echo "解依赖中（假的）" 1>&2',
  'echo "$SEED_ENV_PY"',
  '',
].join('\n')

/** 交给假脚本的那份环境：PATH 要有（脚本里要用 dirname / mkdir / chmod，真的 ensure 也是带着 PATH 跑的） */
const seedEnv = (record, envPy) => ({ SEED_RECORD: record, SEED_ENV_PY: envPy, PATH: process.env.PATH })

/** 造一份真种子（core_env.py seed_pack 的形状）：manifest.json + python/bin/python3.12 一个可执行脚本 + packages/ */
function makeSeed(file, { lock, platform, arch, pythonRel = 'python/bin/python3.12' }) {
  const stage = mkdtempSync(join(tmpdir(), 'familiar-seed-src-'))
  try {
    const py = join(stage, ...pythonRel.split('/'))
    mkdirSync(dirname(py), { recursive: true })
    writeFileSync(py, interpreterScript)
    chmodSync(py, 0o755)
    mkdirSync(join(stage, 'packages'))
    writeFileSync(join(stage, 'packages', 'send2trash.py'), '# 假的第三方包\n')
    writeFileSync(join(stage, 'manifest.json'),
      JSON.stringify({ lock_hash: lock, platform, arch, python_rel: pythonRel, python_version: '3.12.12' }))
    const r = spawnSync('/usr/bin/tar', ['-czf', file, '-C', stage, 'manifest.json', 'python', 'packages'], { encoding: 'utf8' })
    assert.equal(r.status, 0, `打种子失败：${r.stderr}`)
  } finally {
    rmSync(stage, { recursive: true, force: true })
  }
}

/** 打包脚本（windows/scripts/package_core.mjs）与 tar 一起写在**包内 Core 目录**的 400B 旁证（paths(l).seedManifest）：
 *  壳 1ms 判版本，不用先解 tar */
function writeSidecar(runtimeDir, { lock, platform, arch, pythonRel = 'python/bin/python3.12' }) {
  writeFileSync(join(runtimeDir, 'seed-manifest.json'),
    JSON.stringify({ lock_hash: lock, platform, arch, python_rel: pythonRel, python_version: '3.12.12' }, null, 1) + '\n')
}

/** 装好的那一版环境的 python（core_env.py 的 <env>/bin/python）：只当命令被真起过一次的凭据 */
function writeEnvPython(file) {
  mkdirSync(dirname(file), { recursive: true })
  writeFileSync(file, '#!/bin/sh\nexit 0\n')
  chmodSync(file, 0o755)
  return file
}

const argOf = (args, flag) => args[args.indexOf(flag) + 1]
const tarCalls = (r, layout) => r.calls.filter((c) => c.cmd === systemTar(layout.platform, {}))
const uvCalls = (r) => r.calls.filter((c) => /^uv(\.exe)?$/.test(c.cmd.split(/[\\/]/).pop() ?? ''))

test('LL upgrade extracts the seed and repairs the deleted web path before serving', { skip },
  () => withLayout(async ({ root, runtimeDir, layout }) => {
    layout.build = 510684
    layout.home = join(root, 'custom data')
    mkdirSync(layout.home)
    const files = paths(layout)
    const envPy = join(runtimeDir, 'envs', LOCK_HASH, 'bin', 'python')
    const seed = { lock: LOCK_HASH, platform: layout.platform, arch: process.arch }
    makeSeed(files.seed, seed)
    writeSidecar(layout.runtime, seed)
    writeFileSync(join(files.web, 'index.html'), 'current')
    const history = join(layout.home, 'pam.db')
    writeFileSync(history, 'history')
    const old = JSON.stringify('C:\\rc6-candidate\\Familiar\\resources\\Core\\web')
    const config = `[gateway]\nlan_auto = false\nweb_dir = ${old}\n`
    writeFileSync(files.config, config)
    writeFileSync(files.build, '504475')
    writeFileSync(files.prepared, JSON.stringify({ v: 1, build: 504475, config_hash: configHash(config, 18820), port: 18820, program: '', firewall_done: false, ts: 1 }))
    const runner = recordingRunner()
    const run = runner.runAsync
    runner.runAsync = async (command) => {
      if (!command.args.includes('pam.conf.deploy_config')) return run(command)
      assert.equal(command.cmd, envPy)
      assert.ok(existsSync(envPy))
      assert.equal(argOf(command.args, '--config'), files.config)
      const web = argOf(command.args, '--web-dir')
      assert.equal(web, files.web)
      writeFileSync(files.config, config.replace(old, JSON.stringify(web)))
      return { status: 0, stdout: '', stderr: '' }
    }
    let ready = false
    runner.start = async () => {
      const current = readFileSync(files.config, 'utf8')
      assert.equal(current, config.replace(old, JSON.stringify(files.web)))
      const stamp = JSON.parse(readFileSync(files.prepared, 'utf8'))
      assert.equal(stamp.config_hash, configHash(current, 18820))
      assert.equal(stamp.build, layout.build)
      ready = true
      return 4242
    }
    runner.health = async () => ready ? { ok: true, core_id: 'linux-solo', role: 'primary' } : null
    const core = new LocalCore(layout, runner, seedEnv(join(root, 'record'), envPy))
    assert.equal(existsSync(envPy), false)
    await core.start()
    assert.equal(await core.serving(), true)
    assert.equal(core.stale, false)
    assert.equal(tarCalls(runner, layout).length, 1)
    assert.equal(readFileSync(history, 'utf8'), 'history')
  }))

test('断网首装：seed-manifest.json 1ms 判完，系统 tar 只解一遍整包，ensure --seed-dir 不再解第二遍', { skip },
  () => withLayout(async ({ root, runtimeDir, layout }) => {
    const lock = LOCK_HASH
    const envPy = join(runtimeDir, 'envs', lock, 'bin', 'python')
    const record = join(root, 'ensure-args.txt')
    const seed = paths(layout).seed
    makeSeed(seed, { lock, platform: layout.platform, arch: process.arch })
    writeSidecar(layout.runtime, { lock, platform: layout.platform, arch: process.arch })
    const r = recordingRunner()
    await new LocalCore(layout, r, seedEnv(record, envPy)).prepare()

    // 1) tar 只被调一次：整包解到 <runtime>/envs/<哈希>.stage（没有单独解 manifest.json 那一遍）
    const tars = tarCalls(r, layout)
    assert.equal(tars.length, 1, `tar 该只解一遍，实际 ${tars.length} 次：${JSON.stringify(tars.map((c) => c.args))}`)
    const stage = seedStageDir(layout, lock)
    assert.deepEqual(tars[0].args, ['-xzf', seed, '-C', stage], '一次解全包到 .stage，成员列表为空 = 整包')
    assert.equal(existsSync(stage), false, '解开之后 .stage 清掉：ensure 已经把环境落到 envs/<哈希>')

    // 2) ensure 是用 .stage 里那份解释器跑的，传的是 --seed-dir（不再给 --seed：那会让 core_env.py 再解一遍）
    const ensure = r.calls.find((c) => c.args.includes('ensure'))
    assert.ok(ensure, 'core_env.py ensure 跑过了')
    assert.equal(ensure.cmd, join(stage, 'python', 'bin', 'python3.12'), '用 <stage>/<python_rel> 跑 ensure')
    assert.equal(argOf(ensure.args, '--uv'), '', '包里没带 uv 时传空串：命中种子根本用不到它')
    assert.equal(argOf(ensure.args, '--seed-dir'), stage, '单遍落位：把解好的目录交给 core_env.py')
    assert.equal(ensure.args.includes('--seed'), false, '不再传 --seed：那是让它自己再解一遍 tar')
    assert.equal(argOf(ensure.args, '--runtime'), runtimeDir)

    // 3) 解释器真的收到了这些参数（不是壳自己想象的）
    assert.deepEqual(readFileSync(record, 'utf8').trimEnd().split('\n'), ensure.args)

    // 4) 0 次联网动作：一次 uv 都没起（uv python find / install / export 都是它）
    assert.deepEqual(uvCalls(r), [], '种子命中时 uv 一次都不该被调起')
    for (const c of r.calls) {
      const line = c.args.join(' ')
      assert.ok(!/python (install|find|export)/.test(line) && !line.includes('uv export'), `不该有联网的那几步：${line}`)
    }

    // 5) 返回的是「这一版环境」的 python：写配置那一步用的就是它
    const config = r.calls.find((c) => c.args.includes('pam.conf.deploy_config'))
    assert.equal(config.cmd, envPy, '接着起 Core 用的 python 是 ensure stdout 最后一行')

    assert.equal(existsSync(seed), true, '种子本身不动（下一台机器 / 重装还要用）')
  }))

test('老包里没有 seed-manifest.json：退回解一次 manifest.json 判版本（这一遍只在老包上发生）', { skip },
  () => withLayout(async ({ root, runtimeDir, layout }) => {
    const lock = LOCK_HASH
    const envPy = join(runtimeDir, 'envs', lock, 'bin', 'python')
    const record = join(root, 'ensure-args.txt')
    makeSeed(paths(layout).seed, { lock, platform: layout.platform, arch: process.arch })
    const r = recordingRunner()
    await new LocalCore(layout, r, seedEnv(record, envPy)).prepare()

    const tars = tarCalls(r, layout)
    assert.equal(tars.length, 2, '老包：先解 manifest.json 判版本，再整包解一遍')
    assert.deepEqual(tars[0].args.slice(-1), ['manifest.json'], '第一遍只解 manifest.json')
    assert.ok(tars[0].args.includes('-xzf'))
    assert.deepEqual(tars[1].args, ['-xzf', paths(layout).seed, '-C', seedStageDir(layout, lock)], '第二遍整包解到 .stage')
    const ensure = r.calls.find((c) => c.args.includes('ensure'))
    assert.equal(argOf(ensure.args, '--seed-dir'), seedStageDir(layout, lock))
    assert.equal(existsSync(record), true, 'ensure 真的被起过')
  }))

test('这一版环境上次就装好了：不解包、不跑 ensure、不碰 uv，直接把那个 python 交出去', { skip },
  () => withLayout(async ({ root, runtimeDir, layout }) => {
    const lock = LOCK_HASH
    const envPy = writeEnvPython(join(runtimeDir, 'envs', lock, 'bin', 'python'))
    writeFileSync(join(runtimeDir, 'envs', lock, '.ready'), '离线种子')
    const record = join(root, 'never.txt')
    makeSeed(paths(layout).seed, { lock, platform: layout.platform, arch: process.arch })
    writeSidecar(layout.runtime, { lock, platform: layout.platform, arch: process.arch })
    const r = recordingRunner()
    await new LocalCore(layout, r, seedEnv(record, envPy)).prepare()

    assert.deepEqual(tarCalls(r, layout), [], '有 seed-manifest.json 就不用为了看 lock_hash 解 tar（这一版还装好了）')
    assert.ok(!r.calls.some((c) => c.args.includes('ensure')), 'ensure 不跑：环境已经就位')
    assert.deepEqual(uvCalls(r), [], 'uv 不碰')
    assert.equal(existsSync(record), false, '没有任何东西被起过一次')
    assert.equal(r.calls.find((c) => c.args.includes('pam.conf.deploy_config')).cmd, envPy, '直接用环境里那个 python 写配置')
  }))

test('种子不是这台机器 / 这个架构的：判完就不解包，回退原来的在线路径（uv 装好的 python → ensure --seed）', { skip },
  () => withLayout(async ({ root, runtimeDir, layout }) => {
    const lock = LOCK_HASH
    const envPy = join(runtimeDir, 'envs', lock, 'bin', 'python')
    const record = join(root, 'fallback-args.txt')
    // 种子里写的是别的平台：core_env.py 的 _seed_install 也不会认，壳这边提前判完直接走在线那条
    makeSeed(paths(layout).seed, { lock, platform: 'plan9', arch: process.arch })
    writeSidecar(layout.runtime, { lock, platform: 'plan9', arch: process.arch })
    // 包里带了 uv：在线路径第一步就用它，不该再去下载
    const uv = paths(layout).bundledUv
    const fakePy = join(root, 'py312', 'python')
    writeFileSync(uv, ['#!/bin/sh', `case "$1 $2" in "python find") echo "${fakePy}" ;; *) exit 0 ;; esac`, ''].join('\n'))
    chmodSync(uv, 0o755)
    mkdirSync(dirname(fakePy), { recursive: true })
    writeFileSync(fakePy, interpreterScript)
    chmodSync(fakePy, 0o755)
    const r = recordingRunner()
    await new LocalCore(layout, r, seedEnv(record, envPy)).prepare()

    // 顺序照旧：先 uv python find，再用它装出来的 python 跑 ensure；平台不对一次 tar 都不用解
    const order = r.calls.map((c) => (c.cmd === systemTar(layout.platform, {}) ? 'tar'
      : c.args[0] === 'python' && c.args[1] === 'find' ? 'find' : c.args.includes('ensure') ? 'ensure' : c.args.includes('pam.conf.deploy_config') ? 'config' : 'other'))
    assert.deepEqual(order, ['find', 'ensure', 'config'], `回退路径的顺序变了：${order}`)
    const ensure = r.calls.find((c) => c.args.includes('ensure'))
    assert.equal(ensure.cmd, fakePy, '在线路径用它自己那套 python，不用种子里的')
    assert.equal(argOf(ensure.args, '--uv'), uv, '在线路径照旧拿到真 uv（种子判据交给 core_env.py）')
    assert.equal(argOf(ensure.args, '--seed'), paths(layout).seed, '种子还是传下去：换台机器同一份包能命中')
    assert.equal(ensure.args.includes('--seed-dir'), false, '没解过包，就不该有 --seed-dir')
    assert.equal(r.calls.find((c) => c.args.includes('pam.conf.deploy_config')).cmd, envPy)
  }))

test('种子的 lock_hash 与当前 uv.lock 对不上：不当成这一版，不复用旧环境，回在线路径并留一条 warn', { skip },
  () => withLayout(async ({ root, runtimeDir, layout }) => {
    // 混合包：种子是上一次打包留下的（另一版依赖），机器上 envs/<种子哈希> 还躺着一份装好的旧环境
    const stale = 'deadbeef0123'
    const stalePy = writeEnvPython(join(runtimeDir, 'envs', stale, 'bin', 'python'))
    writeFileSync(join(runtimeDir, 'envs', stale, '.ready'), '离线种子')
    const envPy = join(runtimeDir, 'envs', LOCK_HASH, 'bin', 'python')
    const record = join(root, 'mismatch-args.txt')
    makeSeed(paths(layout).seed, { lock: stale, platform: layout.platform, arch: process.arch })
    writeSidecar(layout.runtime, { lock: stale, platform: layout.platform, arch: process.arch })
    // 在线路径：包里带了 uv，它报出一个已装的 python，ensure 再报出这一版环境的 python
    const uv = paths(layout).bundledUv
    const fakePy = join(root, 'py312', 'python')
    writeFileSync(uv, ['#!/bin/sh', `case "$1 $2" in "python find") echo "${fakePy}" ;; *) exit 0 ;; esac`, ''].join('\n'))
    chmodSync(uv, 0o755)
    mkdirSync(dirname(fakePy), { recursive: true })
    writeFileSync(fakePy, interpreterScript)
    chmodSync(fakePy, 0o755)

    const warns = []
    const realWarn = console.warn
    console.warn = (...a) => { warns.push(a.join(' ')) }
    const r = recordingRunner()
    try { await new LocalCore(layout, r, seedEnv(record, envPy)).prepare() } finally { console.warn = realWarn }

    // 旧环境那份 python 一次都没被用到：写配置用的是在线路径 ensure 报出来的那个
    assert.equal(r.calls.find((c) => c.args.includes('pam.conf.deploy_config')).cmd, envPy)
    assert.ok(!r.calls.some((c) => c.cmd === stalePy), '没有拿 envs/<种子哈希> 那份旧环境去起 Core')
    assert.equal(existsSync(stalePy), true, '旧环境本身不删（core_env.py 的 prune 管它）')
    // 哈希对不上就不解包、不回退到「解 manifest」那条老路（旁证里已经写着哈希）
    assert.deepEqual(tarCalls(r, layout), [], '判据在 seed-manifest.json 里，不必解 tar')
    const ensure = r.calls.find((c) => c.args.includes('ensure'))
    assert.ok(r.calls.some((c) => c.cmd === uv && c.args[0] === 'python' && c.args[1] === 'find'), '在线路径真的走了（uv python find）')
    assert.equal(ensure.cmd, fakePy, 'ensure 用的是在线路径那套 python，不是种子里解出来的')
    assert.equal(argOf(ensure.args, '--uv'), uv)
    assert.ok(warns.some((w) => /uv\.lock 变了/.test(w)), `要留一条说明为什么改走在线安装：${warns.join(' | ')}`)
  }))

test('种子的 tar 用系统自带的那个；manifest 字段不对一律当「读不出来」，不抛', { skip }, () => {
  assert.equal(systemTar('linux', {}), '/usr/bin/tar')
  assert.equal(systemTar('darwin', {}), '/usr/bin/tar')
  assert.equal(systemTar('win32', { SystemRoot: 'C:\\Windows' }), 'C:\\Windows\\System32\\tar.exe', 'Win10/11 自带 bsdtar')
  assert.equal(systemTar('win32', {}), 'C:\\Windows\\System32\\tar.exe', 'SystemRoot 没传也有默认值')

  const cmd = seedExtractCommand({ runtime: '/p/Core', home: '/h', platform: 'linux' }, '/p/Core/runtime-seed.tar.gz', '/tmp/x', ['manifest.json', 'python'], {})
  assert.deepEqual(cmd, { cmd: '/usr/bin/tar', args: ['-xzf', '/p/Core/runtime-seed.tar.gz', '-C', '/tmp/x', 'manifest.json', 'python'], env: {} })
  // 成员列表为空 = 整包（单遍落位用的那个形状）
  assert.deepEqual(seedExtractCommand({ runtime: '/p/Core', home: '/h', platform: 'linux' }, '/s.tar.gz', '/tmp/x', [], {}).args,
    ['-xzf', '/s.tar.gz', '-C', '/tmp/x'])

  // .stage 就在 envs/ 下面（与最终目录同一块盘：core_env.py 搬进去是 rename，不复制几百兆）
  assert.equal(seedStageDir({ runtime: '/p/Core', home: '/h', platform: 'linux', runtimeDir: '/r' }, 'abcdef123456'),
    '/r/envs/abcdef123456.stage')

  const good = { lock_hash: 'abcdef123456', platform: 'linux', arch: 'x86_64', python_rel: 'python/bin/python3.12', python_version: '3.12.12' }
  assert.deepEqual(parseSeedManifest(JSON.stringify(good)), good)
  assert.equal(parseSeedManifest(undefined), undefined, '没有 seed-manifest.json（老包）：交给「解 tar 看 manifest」那条老路')
  assert.equal(parseSeedManifest('not json'), undefined)
  assert.equal(parseSeedManifest(JSON.stringify({ ...good, lock_hash: '../../etc' })), undefined, 'lock_hash 要拼目录名，不是 hex 就当读不出来')
  assert.equal(parseSeedManifest(JSON.stringify({ ...good, python_rel: 'python/../../etc/passwd' })), undefined)
  assert.equal(parseSeedManifest(JSON.stringify({ ...good, platform: '' })), undefined)

  // 哈希：与 core_env.py 的 lock_hash 同一个算法（sha256 前 12 位），按原始字节算
  assert.equal(LOCK_HASH.length, 12)
  assert.equal(lockDigest(Buffer.from(LOCK_TEXT, 'utf8')), LOCK_HASH)
  assert.notEqual(lockDigest(Buffer.from('uv.lock: this version of the deps\r\n')), LOCK_HASH, '换行不同就是另一版依赖（按字节，不按文本）')

  // arch：种子写 platform.machine()，进程报 process.arch，两套名字
  assert.equal(seedArchOk('AMD64', 'x64'), true)
  assert.equal(seedArchOk('x86_64', 'x64'), true)
  assert.equal(seedArchOk('aarch64', 'arm64'), true)
  assert.equal(seedArchOk('arm64', 'x64'), false, '换架构的机器不用这个种子')
  assert.equal(seedArchOk('riscv64', 'riscv64'), true, '没列出来的名字按原样比')
})
