import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { chmodSync, copyFileSync, existsSync, lstatSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, statSync, symlinkSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import * as path from 'node:path'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'

// 回归（11-19 sunny）：正式版包里没有 core/BUILD_INFO.json，本机核 /v1/health 的 core_version 是空串。
// 版本号是每个包都必须有的信息，不能靠打包脚本的可选参数：不传 --core-version 也要写（取仓库 VERSION）。
const repo = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..')
const script = path.join(repo, 'windows', 'scripts', 'package_core.mjs')
const repoVersion = readFileSync(path.join(repo, 'VERSION'), 'utf8').trim()

/** 一份「假的 uv」：内容无所谓，要的是一个真实、带执行位的普通文件（S-UV-BUNDLE 之后打包脚本必须有 uv，
 *  否则 exit 2）。测试默认给这一份，断言就不依赖构建机上装没装 uv；专测 uv 定位的用例自己控制 --uv / PATH。 */
function fakeUv(dir, name = 'uv') {
  const p = path.join(dir, name)
  writeFileSync(p, '#!/bin/sh\nexit 0\n')
  if (process.platform !== 'win32') chmodSync(p, 0o755)
  return p
}

function pack(...extra) {
  const tmp = mkdtempSync(path.join(tmpdir(), 'pkgcore-'))
  try {
    mkdirSync(path.join(tmp, 'web'))
    writeFileSync(path.join(tmp, 'web', 'index.html'), '<html></html>')
    const out = path.join(tmp, 'Core')
    const uvArgs = extra.includes('--uv') ? [] : ['--uv', fakeUv(tmp)]
    const r = spawnSync(process.execPath, [script, '--web', path.join(tmp, 'web'), '--out', out, ...uvArgs, ...extra], { encoding: 'utf8', env: { ...process.env, FAMILIAR_ENV_FILE: path.join(tmp, 'none.env') } })
    assert.equal(r.status, 0, r.stderr)
    return JSON.parse(readFileSync(path.join(out, 'core', 'BUILD_INFO.json'), 'utf8'))
  } finally { rmSync(tmp, { recursive: true, force: true }) }
}

test('package_core always writes BUILD_INFO.json: without --core-version it falls back to the repo VERSION, never empty', () => {
  const info = pack()
  assert.equal(info.version, repoVersion)
  assert.ok(info.version)
  assert.equal('url_scheme' in info, false, 'original build keeps the default familiar scheme')
})

test('package_core --core-version / --url-scheme (release display version 0.4.0.1, gov variant) land in BUILD_INFO.json', () => {
  assert.equal(pack('--core-version', '0.4.0.1').version, '0.4.0.1')
  const gov = pack('--core-version', '0.4.0.1-gov.1', '--url-scheme', 'familiar-gov')
  assert.equal(gov.version, '0.4.0.1-gov.1')
  assert.equal(gov.url_scheme, 'familiar-gov')
})

// ---- NEW-03 + BUG-14/15/49 + D4 双模式打包：--platform / --group / --seed ----
// 打包脚本的这几项都是「装错了在端上才发现」的那类问题（uv 名字、脚本执行位、种子、前端档位对不上），
// 所以这里跑真脚本、看真产物，不 mock。
/** 跑一次脚本，返回退出码 / stderr / 产物目录（调用方自己清）。
 *  injectUv = false 时一个 uv 都不给（专测「构建机上没有 uv」那条路），env 用来改子进程的 PATH / PAM_UV_BIN。 */
function run(args, { web, env, injectUv = true } = {}) {
  const tmp = mkdtempSync(path.join(tmpdir(), 'pkgcore-raw-'))
  mkdirSync(path.join(tmp, 'web'), { recursive: true })
  writeFileSync(path.join(tmp, 'web', 'index.html'), '<html></html>')
  if (web) writeFileSync(path.join(tmp, 'web', 'version.json'), JSON.stringify(web))
  const out = path.join(tmp, 'Core')
  const argv = [...args]
  if (injectUv && !argv.includes('--uv')) argv.push('--uv', fakeUv(tmp))
  const r = spawnSync(process.execPath, [script, '--web', path.join(tmp, 'web'), '--out', out, ...argv],
    { encoding: 'utf8', env: { ...process.env, FAMILIAR_ENV_FILE: path.join(tmp, 'none.env'), ...env } })
  return { status: r.status, stderr: r.stderr, stdout: r.stdout, out, tmp, cleanup: () => rmSync(tmp, { recursive: true, force: true }) }
}

test('package_core honors an explicit PYTHON path even when a default interpreter is available', () => {
  const python = path.join(tmpdir(), 'missing python', 'python.exe')
  const t = run([], { env: { PYTHON: python } })
  try {
    assert.equal(t.status, 2, t.stderr)
    assert.ok(t.stderr.includes(python), t.stderr)
    assert.equal(existsSync(t.out), false)
  } finally { t.cleanup() }
})

test('归档打包共用 PAM_COMMIT，缺少提交号或混入旧壳、旧 Web 时拒绝生成', () => {
  const root = mkdtempSync(path.join(tmpdir(), 'pkgcore-archive-'))
  try {
    // 无 .git 的最小打包树。只复制构建依赖，不读取工作区已有的 build-info.json。
    for (const rel of ['VERSION', 'windows/scripts/package_core.mjs', 'windows/scripts/build_win.mjs',
      'scripts/lib/build_env.mjs', 'scripts/lib/write_build_info.py', 'core/src/pam/data/config_table.json',
      'core/pyproject.toml', 'core/uv.lock', 'core/scripts/install_engine.sh', 'core/scripts/detect_engines.sh',
      'diary/pyproject.toml']) {
      mkdirSync(path.dirname(path.join(root, rel)), { recursive: true })
      copyFileSync(path.join(repo, rel), path.join(root, rel))
    }
    for (const dir of ['diary/src', 'windows/resources', 'web/dist-nogroup']) mkdirSync(path.join(root, dir), { recursive: true })
    writeFileSync(path.join(root, 'web/dist-nogroup/index.html'), '<html></html>')
    const envFile = path.join(root, 'empty.env')
    writeFileSync(envFile, '')
    const uv = fakeUv(root)
    const sha = 'abcdef1234567890abcdef1234567890abcdef12'
    const packArchive = (platform, commit, shell, web) => {
      writeFileSync(path.join(root, 'windows/resources/build-info.json'), JSON.stringify({ group: false, commit: shell }))
      writeFileSync(path.join(root, 'web/dist-nogroup/version.json'), JSON.stringify({ group: false, sha: web }))
      return spawnSync(process.execPath, ['windows/scripts/package_core.mjs', '--platform', platform, '--group', '0', '--uv', uv],
        { cwd: root, encoding: 'utf8', env: { ...process.env, PAM_COMMIT: commit, FAMILIAR_ENV_FILE: envFile } })
    }
    const short = sha.slice(0, 8)
    for (const [commit, shell, web] of [['', short, short], [sha, 'deadbeef', short], [sha, short, 'deadbeef']]) {
      const fail = packArchive('linux', commit, shell, web)
      assert.equal(fail.status, 2, fail.stderr)
      assert.match(fail.stderr, /提交号/)
      assert.equal(existsSync(path.join(root, 'windows/resources/Core')), false)
    }
    for (const platform of ['linux', 'win32']) {
      const packed = packArchive(platform, sha, short, short)
      assert.equal(packed.status, 0, packed.stderr)
      const info = JSON.parse(readFileSync(path.join(root, 'windows/resources/Core/core/BUILD_INFO.json'), 'utf8'))
      assert.equal(info.sha, short)
    }
  } finally { rmSync(root, { recursive: true, force: true }) }
})

test('--platform linux：包内 uv 叫 uv（不是 uv.exe）、装 / 探引擎两个脚本都带执行位', () => {
  const t = run(['--platform', 'linux'])
  try {
    assert.equal(t.status, 0, t.stderr)
    for (const s of ['install_engine.sh', 'detect_engines.sh']) {
      const f = path.join(t.out, 'core', 'scripts', s)
      assert.ok(existsSync(f), `带了 ${s}`)
      // 执行位只在 POSIX 宿主上读得出来：NTFS 上 stat 的 mode 恒 0o666（438），scripts/package_core.mjs 的 chmodSync
      // 在 Windows 上也是 no-op，所以这里按宿主平台门控——win32 宿主不断言 0755（断言了只会恒红，且跟包对不对无关）。
      // 真 linux 包的执行位由 linux 侧构建 / CI 验（同一个 package_core.mjs，POSIX 文件系统上 chmod 真生效）。
      if (process.platform !== 'win32') {
        assert.equal(statSync(f).mode & 0o777, 0o755, `${s} 要能直接执行（Linux 上 644 = 装引擎永远失败）`)
      }
    }
    assert.ok(existsSync(path.join(t.out, 'runtime-seed.tar.gz')) === false, '默认是轻 OTA：不带离线种子')
  } finally { t.cleanup() }
  // Windows：包内 uv 是 uv.exe
  const uvDir = mkdtempSync(path.join(tmpdir(), 'pkgcore-uv-'))
  // 假的 uv 也要有执行位：S-UV-BUNDLE 之后 --uv 给的东西必须是个真能跑的文件（没执行位 = 构建配置错，当场 exit 2）
  const uv = fakeUv(uvDir)
  const w = run(['--platform', 'win32', '--uv', uv])
  try {
    assert.equal(w.status, 0, w.stderr)
    assert.ok(existsSync(path.join(w.out, 'bin', 'uv.exe')), 'Windows 包里的 uv 叫 uv.exe')
    assert.equal(existsSync(path.join(w.out, 'bin', 'uv')), false)
  } finally { w.cleanup(); rmSync(uvDir, { recursive: true, force: true }) }
})

test('--seed：离线首装模式把种子原样打进 Core/runtime-seed.tar.gz，不给就一份都不带', () => {
  const seed = path.join(mkdtempSync(path.join(tmpdir(), 'pkgcore-seed-')), 'runtime-seed.tar.gz')
  writeFileSync(seed, 'fake seed bytes')
  const withSeed = run(['--seed', seed])
  try {
    assert.equal(withSeed.status, 0, withSeed.stderr)
    assert.equal(readFileSync(path.join(withSeed.out, 'runtime-seed.tar.gz'), 'utf8'), 'fake seed bytes')
    assert.match(withSeed.stdout, /离线首装/)
  } finally { withSeed.cleanup() }
  const missing = run(['--seed', path.join(tmpdir(), 'no-such-seed.tar.gz')])
  try {
    assert.equal(missing.status, 2)
    assert.match(missing.stderr, /no-such-seed\.tar\.gz/)
  } finally { missing.cleanup() }
})

// 跨路契约 #5：种子打进包的同时，在**同一个目录**写一份 400B 的 seed-manifest.json（与 tar 里的 manifest.json 一致）。
// 壳首启 1ms 读它判 lock_hash / platform / arch；没有这份旁证就只能先把 tar 解一遍看 manifest（P2 里 187s 的那一段）。
test('--seed：同目录写下 seed-manifest.json（1ms 校验用），轻 OTA 包里一份都不留', () => {
  const dir = mkdtempSync(path.join(tmpdir(), 'pkgcore-seedman-'))
  try {
    // 造一份**真**种子（core_env.py 的 seed_pack 形状）：manifest.json 是 tar 的第一个成员
    const src = path.join(dir, 'src')
    mkdirSync(src, { recursive: true })
    const man = { lock_hash: 'abcdef123456', platform: 'linux', arch: 'x86_64', python_rel: 'python/bin/python3.12', python_version: '3.12.12' }
    writeFileSync(path.join(src, 'manifest.json'), JSON.stringify(man))
    mkdirSync(path.join(src, 'python', 'bin'), { recursive: true })
    writeFileSync(path.join(src, 'python', 'bin', 'python3.12'), '#!/bin/sh\nexit 0\n')
    const seed = path.join(dir, 'runtime-seed.tar.gz')
    const tar = spawnSync('tar', ['-czf', seed, '-C', src, 'manifest.json', 'python'], { encoding: 'utf8' })
    assert.ifError(tar.error)
    assert.equal(tar.status, 0, tar.stderr)

    const withSeed = run(['--seed', seed])
    try {
      assert.equal(withSeed.status, 0, withSeed.stderr)
      const side = path.join(withSeed.out, 'seed-manifest.json')
      assert.ok(existsSync(side), '旁证要落在 tar 旁边（resources/Core/seed-manifest.json）')
      assert.deepEqual(JSON.parse(readFileSync(side, 'utf8')), man, '与 tar 里的 manifest.json 一字不差')
      assert.ok(readFileSync(side).length < 1024, '400B 量级：读它是 1ms 的事，不是再解一遍包')
      assert.match(withSeed.stdout, /seed-manifest\.json 已写下 lock_hash=abcdef123456 linux\/x86_64/)
    } finally { withSeed.cleanup() }

    // 轻 OTA（不给 --seed）：上一版留下的旁证也要删掉，否则壳会拿它当「有种子」
    const plain = run([])
    try {
      assert.equal(plain.status, 0, plain.stderr)
      assert.equal(existsSync(path.join(plain.out, 'seed-manifest.json')), false)
      assert.equal(existsSync(path.join(plain.out, 'runtime-seed.tar.gz')), false)
    } finally { plain.cleanup() }
  } finally { rmSync(dir, { recursive: true, force: true }) }
})

test('--group：前端产物的 version.json 必须自证这一档，对不上 / 没有就当场失败（不打出混装的包）', () => {
  const bad = run(['--group', '0'], { web: { version: '0.5.0', sha: 'abcdef12', group: true } })
  try {
    assert.equal(bad.status, 2, '有团队页面的前端打无团队版：装完点进团队入口只会是空白')
    assert.match(bad.stderr, /version\.json.*group.*不一致/)
  } finally { bad.cleanup() }
  const none = run(['--group', '1'], { web: null })
  try {
    assert.equal(none.status, 2)
    assert.match(none.stderr, /缺少 .*version\.json/)
  } finally { none.cleanup() }
  // 前端对上了以后还有一道：resources/build-info.json（壳的团队开关）也必须在、且同档
  const okWeb = run(['--group', '1'], { web: { version: '0.5.0', sha: 'abcdef12', group: true } })
  try {
    assert.equal(okWeb.status, 2)
    // 路径分隔符跟宿主走（scripts/package_core.mjs 用 path.join：win32 上是 resources\build-info.json）：
    // 只认 '/' 会让这条断言在 Windows 上恒红。仍要求斜杠/反斜杠紧跟文件名，不放宽成无边界的模糊匹配。
    assert.match(okWeb.stderr, /缺少 .*resources[\\/]build-info\.json/, '壳的 build-info.json 由 build_win.mjs 先写，打包脚本查它在不在')
  } finally { okWeb.cleanup() }
  const junk = run(['--group', '2'], { web: { group: true } })
  try {
    assert.equal(junk.status, 2)
    assert.match(junk.stderr, /--group 只能是 0 \/ 1/)
  } finally { junk.cleanup() }
  const junkPlatform = run(['--platform', 'darwin'])
  try {
    assert.equal(junkPlatform.status, 2)
    assert.match(junkPlatform.stderr, /--platform 只能是 win32 \/ linux/)
  } finally { junkPlatform.cleanup() }
})

// FIX-PYCACHE-SEAL：源树在开发机上跑过一次 Core / pytest，就会留下 __pycache__/*.pyc（字节码里还编着打包机的绝对路径）。
// 它们绝不能进包：Mac 上那等于把签名封印里的文件弄脏（codesign --verify --deep --strict 立刻红），
// Win/Linux 上等于包内 Core 树被运行期产物污染、白占体积。这里跑真脚本、看真产物。
test('package_core skips runtime bytecode: no __pycache__ / *.pyc / *.pyo / .pytest_cache in the packaged Core tree', () => {
  const t = run([])
  try {
    assert.equal(t.status, 0, t.stderr)
    const junk = []
    const walk = (dir) => {
      for (const e of readdirSync(dir, { withFileTypes: true })) {
        const f = path.join(dir, e.name)
        if (e.isDirectory()) {
          if (['__pycache__', '.pytest_cache'].includes(e.name)) junk.push(f)
          else walk(f)
        } else if (/\.py[co]$/.test(e.name)) junk.push(f)
      }
    }
    walk(t.out)
    assert.deepEqual(junk, [], '包里的 Core 树不许带运行期副产物')
    // 源树里确实有（否则这条断言等于没测）：仓库的 core/src 跑过 Core / pytest
    const srcJunk = readdirSync(path.join(repo, 'core', 'src'), { withFileTypes: true }).filter((e) => e.name === '__pycache__')
    if (srcJunk.length) assert.ok(existsSync(path.join(t.out, 'core', 'src')), '排掉副产物不等于不拷源码')
  } finally { t.cleanup() }
})

// ---- S-UV-BUNDLE：包内必须自带 uv ----
// 壳侧的查找顺序早就是对的（windows/src/local-core.ts：包内 Core/bin/uv → 已装 → PATH → 最后才联网取官方脚本），
// 缺的正是包里那份文件：package_core 的 --uv 没有默认值、build_win / build_linux 也不传，于是 Win/Linux 首装
// 永远要先联网把 uv 取回来（断网首装必失败）。这里按「真脚本 + 真产物」验三条：
// 默认能在 PATH 里找到、一个都找不到时非 0 退出、软链要解引用成真文件。
test('S-UV-BUNDLE：不给 --uv 时默认用构建机 PATH 里的 uv，包内 bin/uv 存在且 0755', () => {
  const dir = mkdtempSync(path.join(tmpdir(), 'pkgcore-pathuv-'))
  try {
    const fake = fakeUv(dir) // 放在 PATH 最前面，模拟「构建机上装了一份 uv」
    const t = run(['--platform', 'linux'], { injectUv: false, env: { PAM_UV_BIN: '', UV: '', PATH: `${dir}${path.delimiter}${process.env.PATH ?? ''}` } })
    try {
      assert.equal(t.status, 0, t.stderr)
      const out = path.join(t.out, 'bin', 'uv')
      assert.ok(existsSync(out), '包内 bin/uv 必须在：壳的 uv() 优先它，缺了首装只能联网取 uv')
      assert.equal(lstatSync(out).isSymbolicLink(), false, '包里要是真文件，不是指向打包机本地目录的链接')
      assert.equal(readFileSync(out, 'utf8'), readFileSync(fake, 'utf8'), '打进包的正是 PATH 里找到的那一份')
      if (process.platform !== 'win32') assert.equal(statSync(out).mode & 0o777, 0o755, 'Linux 上 0755（0644 = 端上装不了依赖）')
      assert.match(t.stdout, /包内 uv/, '构建日志要自证打进了哪一份 uv、从哪来')
    } finally { t.cleanup() }
  } finally { rmSync(dir, { recursive: true, force: true }) }
})

test('S-UV-BUNDLE：构建机上找不到任何 uv 时非 0 退出，不静默打一份「首装还得联网取 uv」的包', () => {
  const empty = mkdtempSync(path.join(tmpdir(), 'pkgcore-nouv-')) // 空的 PATH：任何地方都没有 uv
  try {
    const t = run([], { injectUv: false, env: { PAM_UV_BIN: '', UV: '', PATH: empty } })
    try {
      assert.notEqual(t.status, 0, '没有 uv 还能打成功，就是这次要修的那个缺陷本身')
      assert.match(t.stderr, /找不到 uv/, '要说清是缺 uv、以及怎么指给它')
      assert.equal(existsSync(path.join(t.out, 'bin', 'uv')), false, '失败就别留下半个包')
    } finally { t.cleanup() }
  } finally { rmSync(empty, { recursive: true, force: true }) }
})

test('S-UV-BUNDLE：--uv / PAM_UV_BIN 指到软链也要解引用（Homebrew 的 uv 是软链，照抄软链 = 包里一个悬空链接）', () => {
  const dir = mkdtempSync(path.join(tmpdir(), 'pkgcore-uvlink-'))
  try {
    const real = fakeUv(dir, 'uv-real')
    const body = readFileSync(real, 'utf8')
    // PAM_UV_BIN：与 macos/scripts/package_core.sh 同一个变量名，构建机没把 uv 放 PATH 时用它
    const env = run(['--platform', 'linux'], { injectUv: false, env: { PAM_UV_BIN: real, UV: '', PATH: `${dir}${path.delimiter}${process.env.PATH ?? ''}` } })
    try {
      assert.equal(env.status, 0, env.stderr)
      assert.equal(readFileSync(path.join(env.out, 'bin', 'uv'), 'utf8'), body, 'PAM_UV_BIN 指的那份要进包')
    } finally { env.cleanup() }
    // 显式 --uv 指软链：拷进包以后必须是真文件（Windows 上建软链要特权，这条只在该宿主能建时验）
    let link
    try { link = path.join(dir, 'uv-link'); symlinkSync(real, link) } catch { link = undefined }
    if (link) {
      const t = run(['--platform', 'linux', '--uv', link])
      try {
        assert.equal(t.status, 0, t.stderr)
        const out = path.join(t.out, 'bin', 'uv')
        assert.equal(lstatSync(out).isSymbolicLink(), false, 'cpSync 默认照抄软链：包里会是悬空链接，端上等于没有 uv')
        assert.equal(readFileSync(out, 'utf8'), body)
      } finally { t.cleanup() }
    }
  } finally { rmSync(dir, { recursive: true, force: true }) }
})
