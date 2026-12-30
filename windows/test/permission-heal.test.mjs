// W5：Windows `.pam-solo` 权限自愈 + Core 因权限秒退时透出真实错误。
// 覆盖：① 权限错误日志分类（中英文 / WinError 5 / Access is denied / EACCES）；
// ② 自愈触发时机（启动前轻量探测 / 从 Core 退出日志认出权限错）与防无限重试（每个实例最多自动修一次）；
// ③ 权限失败落盘并经 local-core 状态透出原生权限提示；④ installer.nsh 只对已存在的数据目录补当前用户 ACL。
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { appendFileSync, copyFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { createServer } from 'node:net'
import { join } from 'node:path'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'
import {
  LocalCore, InstallError, classifyCoreExitError, coreFailureNotice, corePermissionError, dataDirAclCommand,
  dataDirBlockedPaths, healDataDirPermissions, paths, setInstallLang,
} from '../dist/local-core.js'
import { Keeper, RESTART_GAP_MS } from '../dist/core-keeper.js'

const zhNotice = 'Familiar 读不到本机的数据文件夹，请检查文件夹权限后重试。'
const enNotice = 'Familiar cannot read its data folder. Check folder permissions and try again.'

test('① classifyCoreExitError: recognizes PermissionError / WinError 5 / 拒绝访问 / Access is denied / EACCES, not other failures', () => {
  setInstallLang('zh')
  const py = classifyCoreExitError('Traceback (most recent call last):\n  File "keys.py", line 12\nPermissionError: [WinError 5] 拒绝访问')
  assert.ok(py, 'Python PermissionError + WinError 5 is recognized')
  assert.equal(py.kind, 'permission')
  assert.equal(py.code, 'winerror5')
  assert.equal(py.reason, 'Familiar 读不到本机的数据文件夹')
  assert.equal(py.hint, '请检查文件夹权限后重试')
  assert.equal(py.notice, zhNotice)
  assert.equal(py.message, zhNotice)
  assert.match(py.detail, /WinError 5/)

  const access = classifyCoreExitError('Error: EACCES: permission denied, open C:\\Users\\u\\.pam-solo\\keys\\noise.key')
  assert.ok(access)
  assert.equal(access.code, 'eacces')
  assert.equal(access.notice, zhNotice)
  assert.match(access.detail, /EACCES/)
  assert.match(access.detail, /noise.key/)
  const denied = classifyCoreExitError("icacls failed: Access is denied.")
  assert.ok(denied)
  assert.equal(denied.code, 'access_denied')
  const chinese = classifyCoreExitError('打开文件失败：拒绝访问')
  assert.ok(chinese)
  assert.equal(chinese.code, 'access_denied')
  assert.equal(classifyCoreExitError('RuntimeError: port 18820 already in use'), null, 'other failures stay other')
  assert.equal(classifyCoreExitError('failed to create directory (os error 3)'), null)

  // 英文提示（en 包 / splash locale=en）
  const en = classifyCoreExitError('PermissionError: [WinError 5] Access is denied', '.pam-solo', 'en')
  assert.ok(en)
  assert.equal(en.notice, enNotice)
  assert.equal(en.message, enNotice)
  assert.match(en.detail, /WinError 5/)
  assert.equal(coreFailureNotice('PermissionError: [WinError 5] 拒绝访问', 'en'), en.notice)
  assert.equal(coreFailureNotice('nothing to see here'), null, 'non-permission text gives no notice')

  // 日志里没有原文、由探测 / icacls 确认的权限失败也能构造同一套可读文案
  const made = corePermissionError('winerror5', 'keys/noise.key')
  assert.equal(made.notice, zhNotice)
  assert.equal(made.detail, 'keys/noise.key')
})

test('② heal command: icacls grants the current user (OI)(CI)F recursively, never deletes / overwrites data', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'familiar-acl-'))
  try {
    mkdirSync(join(dir, 'keys'), { recursive: true })
    writeFileSync(join(dir, 'keys', 'noise.key'), Buffer.alloc(32, 7))
    writeFileSync(join(dir, 'pam.db'), 'sqlite-data')
    const cmd = dataDirAclCommand(dir, 'sunny', 'win32', { USERNAME: 'sunny' })
    assert.equal(cmd.cmd, 'icacls.exe')
    assert.deepEqual(cmd.args, [dir, '/grant', 'sunny:(OI)(CI)F', '/T', '/C'])

    const ran = []
    const logs = []
    const r = await healDataDirPermissions(dir, {
      platform: 'win32', user: 'sunny', force: true, log: (m) => logs.push(m),
      run: async (c) => { ran.push(c); return { status: 0, stderr: '', stdout: 'Successfully processed 4 files.' } },
    })
    assert.deepEqual({ attempted: r.attempted, ok: r.ok, reason: r.reason }, { attempted: true, ok: true, reason: 'healed' })
    assert.equal(ran.length, 1)
    assert.deepEqual(ran[0].args, [dir, '/grant', 'sunny:(OI)(CI)F', '/T', '/C'])
    assert.ok(logs.some((m) => /icacls/.test(m) && /退出码 0/.test(m)), 'exit code is logged')
    assert.equal(readFileSync(join(dir, 'keys', 'noise.key')).length, 32, 'noise.key is untouched')
    assert.equal(readFileSync(join(dir, 'pam.db'), 'utf8'), 'sqlite-data', 'database is untouched')
  } finally { rmSync(dir, { recursive: true, force: true }) }
})

test('② heal false-success regression: icacls exit 0 with /C failure output or a still-unreadable key must not count as healed', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'familiar-acl-'))
  try {
    mkdirSync(join(dir, 'keys'), { recursive: true })
    const key = join(dir, 'keys', 'noise.key')
    writeFileSync(key, Buffer.alloc(32, 5))

    // ① /C 吞掉单文件失败：退出码 0，但输出写明 Failed processing 1 files（管理员属主目录的 sunny 实测现场）
    const logs1 = []
    let verifyCalls = 0
    const outFail = await healDataDirPermissions(dir, {
      platform: 'win32', user: 'sunny', force: true, log: (m) => logs1.push(m),
      run: async () => ({ status: 0, stderr: '', stdout: 'Successfully processed 3 files; Failed processing 1 files' }),
      verify: () => { verifyCalls++; return [] },
    })
    assert.deepEqual({ attempted: outFail.attempted, ok: outFail.ok, healed: outFail.healed, reason: outFail.reason, status: outFail.status },
      { attempted: true, ok: false, healed: false, reason: 'still-blocked', status: 0 })
    assert.match(outFail.output, /Failed processing 1 files/)
    assert.equal(verifyCalls, 0, '当输出已报告失败时不再把退出码 0 当成修好')
    const said1 = logs1.join('\n')
    assert.match(said1, /普通权限无法修复管理员属主目录/)
    assert.match(said1, /Failed processing 1 files/)

    // ② 输出干净（Successfully processed）但修后实测 key 仍不可读：同样诚实返回 false
    const logs2 = []
    const outBlocked = await healDataDirPermissions(dir, {
      platform: 'win32', user: 'sunny', force: true, log: (m) => logs2.push(m),
      run: async () => ({ status: 0, stderr: '', stdout: 'Successfully processed 4 files.' }),
      verify: () => [key],
    })
    assert.deepEqual({ attempted: outBlocked.attempted, ok: outBlocked.ok, healed: outBlocked.healed, reason: outBlocked.reason, status: outBlocked.status },
      { attempted: true, ok: false, healed: false, reason: 'still-blocked', status: 0 })
    const said2 = logs2.join('\n')
    assert.match(said2, /普通权限无法修复管理员属主目录/)
    assert.match(said2, /仍不可读：.*noise\.key/)
    assert.equal(readFileSync(key).length, 32, '失败路径也不动密钥内容')

    // ③ 输出干净且修后实测可读：才真正算修好
    const healed = await healDataDirPermissions(dir, {
      platform: 'win32', user: 'sunny', force: true,
      run: async () => ({ status: 0, stderr: '', stdout: 'Successfully processed 4 files.' }),
      verify: () => [],
    })
    assert.deepEqual({ attempted: healed.attempted, ok: healed.ok, healed: healed.healed, reason: healed.reason },
      { attempted: true, ok: true, healed: true, reason: 'healed' })
  } finally { rmSync(dir, { recursive: true, force: true }) }
})

test('② LocalCore: a false-success heal (exit 0 but key still blocked) logs honestly, never says healed, and surfaces the permission error', () => withLayout(async (layout) => {
  const dir = join(layout.home, 'keys')
  mkdirSync(dir, { recursive: true })
  const key = join(dir, 'noise.key')
  writeFileSync(key, Buffer.alloc(32, 6))
  let starts = 0
  const r = fakeRunner(layout, { onStart: () => { starts++ } })
  const core = new LocalCore(layout, r, { USERNAME: 'sunny' }, async () => false, {
    platform: 'win32',
    blocked: () => [key],
    verify: () => [key],
    run: async () => ({ status: 0, stderr: '', stdout: 'Successfully processed 4 files.' }),
  })
  const warn = console.warn
  const said = []
  console.warn = (m) => said.push(String(m))
  try {
    await assert.rejects(() => core.start(), (e) => {
      assert.ok(e instanceof InstallError)
      assert.equal(e.kind, 'permission')
      assert.equal(e.message, zhNotice)
      return true
    })
    assert.equal(starts, 0, '未真正修好就不拉起 Core（避免起来又因权限秒退）')
    const logs = said.join('\n')
    assert.match(logs, /普通权限无法修复管理员属主目录/)
    assert.doesNotMatch(logs, /权限已补好/, '绝不能把假成功报成已补好')
    assert.equal(readFileSync(key).length, 32, 'key 内容未改')
  } finally { console.warn = warn }
}))

test('② heal trigger rules: only when dir exists and access is blocked (or forced after a permission error); max once', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'familiar-acl-'))
  try {
    let called = 0
    const run = async () => { called++; return { status: 0, stderr: '' } }
    // 目录不存在：跳过（绝不创建）
    const missing = await healDataDirPermissions(join(dir, 'missing'), { platform: 'win32', user: 'u', force: true, run })
    assert.deepEqual({ attempted: missing.attempted, reason: missing.reason }, { attempted: false, reason: 'missing' })
    // 非 Windows：跳过
    const linux = await healDataDirPermissions(dir, { platform: 'linux', user: 'u', force: true, run })
    assert.deepEqual({ attempted: linux.attempted, reason: linux.reason }, { attempted: false, reason: 'not-win32' })
    // 探测可访问（force=false）：不跑 icacls
    const okProbe = await healDataDirPermissions(dir, { platform: 'win32', user: 'u', run, blocked: () => [] })
    assert.deepEqual({ attempted: okProbe.attempted, reason: okProbe.reason }, { attempted: false, reason: 'accessible' })
    assert.equal(called, 0)
    // 探测受阻：跑一次
    const blocked = await healDataDirPermissions(dir, { platform: 'win32', user: 'u', run, blocked: () => [join(dir, 'keys')] })
    assert.equal(blocked.attempted, true)
    assert.equal(blocked.ok, true)
    assert.equal(called, 1)
    // 已经自动修过一次：即使还报错也不再修（防死循环）
    const again = await healDataDirPermissions(dir, { platform: 'win32', user: 'u', run, attempted: true, force: true })
    assert.deepEqual({ attempted: again.attempted, reason: again.reason }, { attempted: false, reason: 'already-attempted' })
    assert.equal(called, 1)
    // icacls 失败：如实返回 attempted + 退出码
    const failed = await healDataDirPermissions(dir, {
      platform: 'win32', user: 'u', force: true,
      run: async () => { called++; return { status: 5, stderr: 'Access is denied.' } },
    })
    assert.deepEqual({ attempted: failed.attempted, ok: failed.ok, reason: failed.reason, status: failed.status }, { attempted: true, ok: false, reason: 'icacls-failed', status: 5 })
    assert.match(failed.output, /Access is denied/)
    assert.equal(called, 2)
  } finally { rmSync(dir, { recursive: true, force: true }) }
})

test('dataDirBlockedPaths: only probes existing paths read-only; missing data dir is never treated as blocked', () => {
  const dir = mkdtempSync(join(tmpdir(), 'familiar-probe-'))
  try {
    assert.deepEqual(dataDirBlockedPaths(join(dir, 'nope'), process.platform), [])
    mkdirSync(join(dir, 'keys'), { recursive: true })
    writeFileSync(join(dir, 'keys', 'noise.key'), Buffer.alloc(32, 1))
    assert.deepEqual(dataDirBlockedPaths(dir, process.platform), [], 'a readable dir + key is not blocked')
    assert.equal(readFileSync(join(dir, 'keys', 'noise.key')).length, 32, 'probe never modifies the key')
  } finally { rmSync(dir, { recursive: true, force: true }) }
})

function withLayout(fn) {
  const root = mkdtempSync(join(tmpdir(), 'familiar-perm-core-'))
  const runtime = join(root, 'Core'), home = join(root, 'home', '.pam-solo'), runtimeDir = join(root, 'runtime')
  mkdirSync(join(runtime, 'core'), { recursive: true })
  mkdirSync(join(runtime, 'bin'), { recursive: true })
  mkdirSync(join(runtime, 'web'), { recursive: true })
  mkdirSync(home, { recursive: true })
  writeFileSync(join(runtime, 'core', 'uv.lock'), '')
  writeFileSync(join(runtime, 'web', 'index.html'), '<html></html>')
  writeFileSync(join(runtime, 'bin', process.platform === 'win32' ? 'uv.exe' : 'uv'), '')
  writeFileSync(join(runtime, 'locale'), 'en\n')
  const layout = { runtime, home, platform: process.platform === 'win32' ? 'win32' : 'linux', runtimeDir }
  // 配置齐了：start() 不会改写配置 / 起防火墙（权限自愈用例只测权限链路）
  writeFileSync(paths(layout).config, `[gateway]\nport = 18820\ncore_id = "win-solo"\nweb_dir = ${JSON.stringify(join(runtime, 'web'))}\nlan_auto = true\n`)
  return Promise.resolve(fn(layout)).finally(() => rmSync(root, { recursive: true, force: true }))
}

function fakeRunner(layout, { onStart } = {}) {
  const calls = []
  return {
    calls,
    run: (c) => {
      const a = c.args.join(' ')
      calls.push(['run', c.cmd, a])
      if (a.startsWith('python find')) return { status: 0, stderr: '', stdout: '/py312/bin/python\n' }
      if (a.includes('core_env.py ensure')) return { status: 0, stderr: '', stdout: '/env/bin/python\n' }
      return { status: 0, stderr: '', stdout: '' }
    },
    start: (c, log) => { calls.push(['start', c.cmd]); onStart?.(c, log); return 4242 },
    kill: (pid) => calls.push(['kill', pid]),
    alive: () => false,
    health: async () => null,
  }
}

test('② LocalCore: before start, a blocked data dir gets one icacls heal and the core still starts', () => withLayout(async (layout) => {
  const dir = join(layout.home, 'keys')
  mkdirSync(dir, { recursive: true })
  writeFileSync(join(dir, 'noise.key'), Buffer.alloc(32, 9))
  const events = []
  let blocked = true
  const r = fakeRunner(layout, { onStart: () => events.push('start') })
  const core = new LocalCore(layout, r, { USERNAME: 'sunny' }, async () => false, {
    platform: 'win32',
    blocked: () => (blocked ? [join(dir, 'noise.key')] : []),
    run: async (c) => {
      events.push('heal')
      assert.equal(c.cmd, 'icacls.exe')
      assert.deepEqual(c.args.slice(1), ['/grant', 'sunny:(OI)(CI)F', '/T', '/C'])
      blocked = false
      return { status: 0, stderr: '', stdout: '' }
    },
  })
  await core.start()
  assert.deepEqual(events, ['heal', 'start'], 'heal runs once before the core process is spawned')
  assert.equal(readFileSync(join(dir, 'noise.key')).length, 32, 'key content is untouched')
}))

test('② LocalCore: a permission exit heals once and restarts once; a repeat failure stops the restart loop and surfaces the notice', () => withLayout(async (layout) => {
  mkdirSync(join(layout.home, 'keys'), { recursive: true })
  writeFileSync(join(layout.home, 'keys', 'noise.key'), Buffer.alloc(32, 3))
  writeFileSync(join(layout.home, 'pam.db'), 'db')
  const healCalls = []
  let starts = 0
  const r = fakeRunner(layout, {
    onStart: (_c, log) => {
      starts++
      appendFileSync(log, 'Traceback (most recent call last):\n  File "keys.py", line 9\nPermissionError: [WinError 5] 拒绝访问\n')
    },
  })
  const core = new LocalCore(layout, r, { USERNAME: 'sunny' }, async () => false, {
    platform: 'win32',
    blocked: () => [],
    run: async (c) => { healCalls.push(c); return { status: 0, stderr: '' } },
  })
  const warn = console.warn
  const said = []
  console.warn = (m) => said.push(String(m))
  try {
    await core.start()
    assert.equal(starts, 1)
    assert.equal(healCalls.length, 0, 'no heal before the first permission exit is observed')

    await core.start()
    assert.equal(healCalls.length, 1, 'permission exit triggers exactly one auto-heal')
    assert.deepEqual(healCalls[0].args.slice(1), ['/grant', 'sunny:(OI)(CI)F', '/T', '/C'])
    assert.equal(starts, 2, 'then restarts the core once')
    assert.equal(readFileSync(join(layout.home, 'keys', 'noise.key')).length, 32, 'key is not deleted or overwritten')
    assert.equal(readFileSync(join(layout.home, 'pam.db'), 'utf8'), 'db', 'database is untouched')

    // 第二次仍因权限退出：不再自动修、也不再拉起进程（避免每 10 秒拉起又秒退的死循环）
    await assert.rejects(() => core.start(), (e) => {
      assert.ok(e instanceof InstallError)
      assert.equal(e.kind, 'permission')
      assert.equal(e.message, zhNotice)
      assert.equal(core.currentPermissionFailure().code, 'winerror5')
      assert.match(core.currentPermissionFailure().detail, /WinError 5/)
      return true
    })
    assert.equal(healCalls.length, 1, 'never heals more than once')
    assert.equal(starts, 2, 'never spawns again after the one allowed heal+restart')
    assert.match(said.join('\n'), /本机 Core 因权限问题退出/)
  } finally { console.warn = warn }

  // 状态透出：本进程 / 落盘文件都能给桌面壳读（看护与壳是两个进程）
  const notice = core.failureNotice('zh')
  assert.equal(notice, zhNotice)
  assert.equal(core.failureNotice('en'), enNotice)
  assert.equal(existsSync(paths(layout).failure), true, 'failure status is persisted in the data dir')
  const otherProcess = new LocalCore(layout, fakeRunner(layout), {}, async () => false)
  assert.equal(otherProcess.failureNotice('zh', { includeLog: false }), zhNotice, 'another LocalCore instance (the shell) sees it')
  assert.equal(otherProcess.failureNotice('en', { includeLog: false }), enNotice)
  assert.match(otherProcess.currentPermissionFailure().detail, /WinError 5/)
}))

test('② Keeper ticks: permission exit heals once and restarts once, then reports failed without spawning again', () => withLayout(async (layout) => {
  appendFileSync(paths(layout).log, '') // ensure the data dir log exists
  const healCalls = []
  let starts = 0
  const r = fakeRunner(layout, {
    onStart: (_c, log) => {
      starts++
      appendFileSync(log, 'Traceback (most recent call last):\nPermissionError: [WinError 5] 拒绝访问\n')
    },
  })
  const core = new LocalCore(layout, r, { USERNAME: 'sunny' }, async () => false, {
    platform: 'win32', blocked: () => [],
    run: async (c) => { healCalls.push(c); return { status: 0, stderr: '' } },
  })
  const logs = []
  let now = 1_000_000
  const keeper = new Keeper(core, (m) => logs.push(m), () => now)
  const warn = console.warn
  console.warn = () => {}
  try {
    assert.equal(await keeper.tick(), 'started')
    now += RESTART_GAP_MS
    assert.equal(await keeper.tick(), 'started', 'after seeing the permission exit it heals once and restarts')
    assert.equal(healCalls.length, 1)
    assert.equal(starts, 2)
    now += RESTART_GAP_MS
    assert.equal(await keeper.tick(), 'failed')
    now += RESTART_GAP_MS
    assert.equal(await keeper.tick(), 'failed')
    assert.equal(healCalls.length, 1, 'keeper never heals a second time')
    assert.equal(starts, 2, 'keeper never spawns a core that will just die again')
    assert.ok(logs.some((m) => /没能启动/.test(m) && m.includes(zhNotice)), 'the real permission reason is logged')
  } finally { console.warn = warn }
}))

test('③ waitFailed: a permission error in Core logs becomes an InstallError kind=permission with the actionable notice', () => withLayout(async (base) => {
  const port = await new Promise((resolve) => { const srv = createServer(); srv.listen(0, '127.0.0.1', () => { const n = srv.address().port; srv.close(() => resolve(n)) }) })
  const layout = { ...base, port }
  writeFileSync(paths(layout).log, 'Traceback (most recent call last):\nPermissionError: [WinError 5] 拒绝访问\n')
  const core = new LocalCore(layout, fakeRunner(layout), { USERNAME: 'sunny' }, async () => false)
  const steps = []
  const err = await core.installAndWait(2000, (p) => steps.push(p)).catch((e) => e)
  assert.ok(err instanceof InstallError)
  assert.equal(err.kind, 'permission')
  assert.equal(err.message, zhNotice)
  assert.equal(steps.at(-1).error, zhNotice)
  assert.match(core.currentPermissionFailure().detail, /PermissionError: \[WinError 5\] 拒绝访问/, 'diagnostics remain available in the failure record')
  assert.equal(steps.at(-1).state, 'failed')
  assert.equal(steps.at(-1).kind, 'permission')
}))

test('④ installer.nsh: data-dir ACL is only added when %USERPROFILE%\\<data dir> already exists, using icacls /T /C, logged, never deleting data', () => {
  const nsh = readFileSync(new URL('../build/installer.nsh', import.meta.url), 'utf8')
  const install = nsh.slice(nsh.indexOf('!macro customInstall\n'), nsh.indexOf('!macro customUnWelcomePage'))
  const guard = install.indexOf('${If} ${FileExists} "$PROFILE\\${FAMILIAR_DATA_DIR}"')
  const acl = install.indexOf('icacls "$PROFILE\\${FAMILIAR_DATA_DIR}" /grant "$R6:(OI)(CI)F" /T /C')
  const endIf = install.indexOf('${EndIf}', acl)
  assert.ok(guard >= 0 && acl > guard && endIf > acl, 'icacls on the data dir sits inside the FileExists guard')
  assert.ok(install.indexOf('ExpandEnvStrings $R6 "%USERNAME%"') > guard, 'current desktop user comes from %USERNAME%')
  assert.ok(install.includes('familiar_log "acl: data dir icacls rc=$0'), 'exit code is written to familiar_log')
  assert.ok(install.indexOf('DisplayVersion') > endIf, 'ACL is applied before finishing the install records')
  assert.doesNotMatch(install.slice(guard, endIf), /RMDir|Delete\s|CopyFiles|Rename/, 'only ACLs are changed in the data dir: no delete/overwrite')
  const variant = readFileSync(new URL('../build/installer.nsh', import.meta.url), 'utf8')
  assert.ok(variant.includes('!define /ifndef FAMILIAR_DATA_DIR ".pam-solo"'), 'data dir name comes from the build variant')
})

// installer.nsh 真实语法 / 包含校验（本机有 makensis 就跑；Windows 打包机上也有；没有就跳过，静态契约仍由上面的用例守着）
const hasMakensis = spawnSync('makensis', ['-VERSION'], { encoding: 'utf8' }).status === 0
test('④ installer.nsh compiles with makensis (customInstall + ACL block has valid NSIS syntax)', { skip: !hasMakensis && 'makensis not installed' }, () => {
  const dir = mkdtempSync(join(tmpdir(), 'familiar-nsis-'))
  try {
    copyFileSync(fileURLToPath(new URL('../build/installer.nsh', import.meta.url)), join(dir, 'installer.nsh'))
    writeFileSync(join(dir, 'display-version.nsh'), '!define FAMILIAR_DISPLAY_VERSION "1.2.3"\n')
    writeFileSync(join(dir, 'variant.nsh'), '!define FAMILIAR_DATA_DIR ".pam-solo"\n!define FAMILIAR_PORT "18820"\n!define FAMILIAR_PROTOCOL "familiar"\n!define FAMILIAR_UPDATER_DIR "familiar-windows-updater"\n')
    writeFileSync(join(dir, 'getProcessInfo.nsh'), '!macro GetProcessInfo pid out1 out2 out3 out4 out5\n!macroend\n')
    writeFileSync(join(dir, 'check.nsi'), `Unicode true
!addincludedir "${dir}"
!include "LogicLib.nsh"
!include "FileFunc.nsh"
!define APP_GUID "dc5d7196-f2ac-551f-bc6f-40d72c4e3154"
!define APP_ID "com.yoliyoli.familiar"
!define PRODUCT_NAME "Familiar"
!define APP_EXECUTABLE_FILENAME "Familiar.exe"
!define UNINSTALL_FILENAME "Uninstall Familiar.exe"
!define INSTALL_REGISTRY_KEY "Software\\Familiar"
!define UNINSTALL_REGISTRY_KEY "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\Familiar"
!define SHELL_CONTEXT HKCU
!macro _isUpdated _a _b _t _f
  StrCpy $R9 "false"
  StrCmp "$R9" "true" \`\${_t}\` \`\${_f}\`
!macroend
!define isUpdated \`"" isUpdated ""\`
!macro _isForceRun _a _b _t _f
  StrCpy $R9 "false"
  StrCmp "$R9" "true" \`\${_t}\` \`\${_f}\`
!macroend
!define isForceRun \`"" isForceRun ""\`
!macro _UAC_IsAdmin _a _b _t _f
  StrCpy $R9 "0"
  StrCmp "$R9" "0" \`\${_f}\` \`\${_t}\`
!macroend
!define UAC_IsAdmin \`"" UAC_IsAdmin ""\`
!macro _StdU_ExecShlUser out file verb args
  DetailPrint "\${file} \${verb} \${args}"
  StrCpy \${out} "ok"
!macroend
!define StdUtils.ExecShellAsUser '!insertmacro _StdU_ExecShlUser'
Var isForceCurrentInstall
!include "installer.nsh"
Name "Familiar"
OutFile "${join(dir, 'out.exe')}"
InstallDir "$TEMP\\Familiar"
Section "Install"
  !insertmacro customInstall
SectionEnd
`)
    const r = spawnSync('makensis', ['-V2', join(dir, 'check.nsi')], { cwd: dir, encoding: 'utf8' })
    assert.equal(r.status, 0, `${r.stdout}\n${r.stderr}`)
  } finally { rmSync(dir, { recursive: true, force: true }) }
})

test('③ 本机核权限失败只提示一次修复建议，不切走包内 Web', () => {
  const main = readFileSync(new URL('../src/main.ts', import.meta.url), 'utf8')
  const start = main.slice(main.indexOf('function startBoundCore()'), main.indexOf('let loading ='))
  assert.match(start, /const notice = localCore\.failureNotice\(uiLocale\(\)\)/)
  assert.match(start, /dialog\.showMessageBox\(win, \{ type: 'warning', message: notice \}\)/)
  assert.doesNotMatch(start, /loadURL|splashUrl/)
})
