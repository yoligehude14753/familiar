import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { mkdtempSync, readFileSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { test } from 'node:test'
import { keeperPipe } from '../dist/core-keeper.js'
import { defaultHome, stopLeftoversScript } from '../dist/local-core.js'
import { ORIG_VARIANT, acceptedSchemes, loadVariant, parseLegacySchemes, parseVariant } from '../dist/variant.js'
import { builderConfig, legacySchemes, nsisString, resolvePython, semver, variantInfo, variantNsh } from '../scripts/build_win.mjs'

// 变体表来自配置档：zh / en 取 open 档；gov 取 internal 档，@inject 用测试夹具（profiles/testdata/overlay，假值）补全。编译到临时目录，不动 profiles/out。
const repoRoot = fileURLToPath(new URL('../../', import.meta.url))
const [python, ...pythonFlags] = resolvePython()
const compileProfile = (id, overlay) => {
  const out = mkdtempSync(join(tmpdir(), 'pam-profile-'))
  const r = spawnSync(python, [...pythonFlags, join(repoRoot, 'profiles/compile.py'), '--profile', id, '--out', out, '--quiet'], { env: { ...process.env, ...(overlay ? { FAMILIAR_OVERLAY_DIR: join(repoRoot, 'profiles/testdata/overlay') } : {}) }, encoding: 'utf8' })
  assert.equal(r.status, 0, r.stderr)
  return JSON.parse(readFileSync(join(out, `${id}.json`), 'utf8'))
}
const openProfile = compileProfile('open'), internalProfile = compileProfile('internal', true)
const variants = { version_base: internalProfile.version_base, version_suffix: { ...internalProfile.version_suffix } }
const table = { ...openProfile.windows, ...internalProfile.windows }
const pkg = JSON.parse(readFileSync(new URL('../package.json', import.meta.url), 'utf8'))
const gov = table.gov, orig = table.zh
// 不读 resources/build-info.json：它是被 git 忽略的构建产物，build_win 每打一个包就改写它（最后一个是 en），读它的测试会随上一次构建忽红忽绿。
// 身份只从配置档来（profiles/*.toml → profiles/out/<档>.json），所以这里的期望值是 open 档的 windows.zh，不是模块里任何一个常量。
const asRuntime = (v) => parseVariant(variantInfo(v))

test('open 档的 zh / en 打包写进去的身份就是 package.json 的那份（不是回落出来的）', () => {
  assert.deepEqual(asRuntime(orig), { ...ORIG_VARIANT, otaChannel: 'zh' })
  assert.equal(orig.app_id, pkg.build.appId)
  assert.equal(orig.nsis_guid, pkg.build.nsis.guid)
  assert.equal(orig.installer + '.exe', pkg.build.nsis.artifactName)
  assert.equal(orig.url_scheme, pkg.build.protocols[0].schemes[0])
})

test('build-info.json 只带 locale（没有 variant）：抛错，不再按 open 的身份静默跑', () => {
  const dir = mkdtempSync(join(tmpdir(), 'pam-variant-'))
  const f = (name, body) => { const p = join(dir, name); writeFileSync(p, body); return p }
  assert.throws(() => loadVariant(f('en.json', '{"locale":"en"}'), {}), /variant 缺字段/)
  assert.throws(() => loadVariant(f('bad.json', 'not json'), {}), /读不到构建信息/)
})

test('gov variant shares no identity with the original (app id, guid, exe, installer, data dir, port, protocol, updater dir, name)', () => {
  for (const other of [table.zh, table.en]) {
    for (const k of ['product_name', 'exe_name', 'app_id', 'nsis_guid', 'installer', 'data_dir', 'port', 'url_scheme', 'updater_dir', 'ota_channel']) {
      assert.notEqual(gov[k], other[k], k)
    }
  }
  assert.ok(![18810, 18811, 18820].includes(gov.port))
})

test('gov runtime values: data home, keeper login item / pipe, protocol and update channel do not cross with the original', () => {
  const g = asRuntime(gov), o = asRuntime(orig)
  assert.equal(g.productName, gov.product_name)
  assert.equal(defaultHome('C:\\Users\\u', 'win32', g.dataDir), 'C:\\Users\\u\\.pam-gov')
  assert.notEqual(defaultHome('C:\\Users\\u', 'win32', g.dataDir), defaultHome('C:\\Users\\u', 'win32', o.dataDir))
  assert.notEqual(keeperPipe('u', g.protocol), keeperPipe('u', o.protocol))
  assert.equal(keeperPipe('u', o.protocol), '\\\\.\\pipe\\familiar-core-keeper-u')
  assert.notEqual(g.port, o.port)
  assert.notEqual(g.protocol, o.protocol)
  assert.notEqual(g.otaChannel, o.otaChannel)
  assert.equal(g.otaChannel, 'gov')
})

test('gov variant turns engine autosetup and relay auto off in the core config; official variants carry no switches', () => {
  assert.equal(gov.engine_autosetup, false)
  assert.equal(gov.relay_auto, false)
  for (const o of [table.zh, table.en]) assert.ok(!('engine_autosetup' in o) && !('relay_auto' in o))
  const g = asRuntime(gov)
  assert.equal(g.engineAutosetup, false)
  assert.equal(g.relayAuto, false)
  assert.ok(!('engineAutosetup' in asRuntime(orig)) && !('relayAuto' in asRuntime(orig)))
})

test('gov variant does not query the public download sites for updates; official variants still do', async () => {
  assert.equal(gov.public_update, false)
  for (const o of [table.zh, table.en]) assert.ok(!('public_update' in o))
  assert.equal(asRuntime(gov).publicUpdate, false)
  assert.ok(!('publicUpdate' in asRuntime(orig)))
  const { updateSitesFrom } = await import('../dist/familiar-env.js')
  const { updateBases } = await import('../dist/update.js')
  assert.deepEqual(updateSitesFrom({}, asRuntime(gov).publicUpdate !== false), [])
  assert.deepEqual(updateBases('http://127.0.0.1:18870/', 'http://127.0.0.1:18861/', []), ['http://127.0.0.1:18870/'])
  assert.deepEqual(updateSitesFrom({ PAM_UPDATE_SITES: 'https://mine.example' }, false), ['https://mine.example/'])
  assert.ok(updateSitesFrom({}, asRuntime(orig).publicUpdate !== false).length === 2)
})

test('electron-builder config for gov: own app id, guid, exe, shortcut, installer name and protocol; the rest comes from package.json', () => {
  const c = builderConfig(pkg.build, gov)
  // 期望值一律取自配置档（夹具里的 app_id 是假值 org.example.familiar.gov，手写字面量就是第三份身份）
  assert.equal(c.appId, gov.app_id)
  assert.equal(c.productName, gov.product_name)
  assert.equal(c.executableName, gov.exe_name)
  assert.equal(c.nsis.guid, gov.nsis_guid)
  assert.equal(c.nsis.shortcutName, gov.product_name)
  assert.equal(c.nsis.artifactName, gov.installer + '.exe')
  assert.deepEqual(c.protocols[0].schemes, [gov.url_scheme])
  assert.equal(c.extraMetadata.productName, gov.product_name)
  assert.deepEqual(c.extraMetadata.name, gov.url_scheme + '-windows')
  assert.deepEqual(c.extraResources, pkg.build.extraResources)
  assert.equal(c.nsis.include, pkg.build.nsis.include)
})

test('installer constants for gov: data dir, port, protocol and updater cache dir', () => {
  const s = variantNsh(gov)
  assert.match(s, /FAMILIAR_DATA_DIR ".pam-gov"/)
  assert.match(s, /FAMILIAR_PORT "18861"/)
  assert.match(s, /FAMILIAR_PROTOCOL "familiar-gov"/)
  assert.match(s, /FAMILIAR_UPDATER_DIR "familiar-gov-windows-updater"/)
  const nsh = readFileSync(new URL('../build/installer.nsh', import.meta.url), 'utf8').split('\n').filter((l) => !/^\s*(;|!define)/.test(l)).join('\n')
  for (const lit of ['\\.pam-solo"', '--port*18820', 'Classes\\familiar"', '\\familiar-windows-updater']) assert.ok(!nsh.includes(lit), `installer.nsh still hardcodes ${lit}`)
})

test('leftover cleanup of a variant only touches what that variant owns (the other Familiar keeper / core / tasks are left alone)', () => {
  const a = stopLeftoversScript(18861, 'C:\\Users\\u\\AppData\\Local\\Programs\\FamiliarGov')
  const own = stopLeftoversScript(18861, 'C:\\Users\\u\\AppData\\Local\\Programs\\FamiliarGov', { homes: ['C:\\Users\\u\\.pam-gov'], pids: [4242] })
  assert.match(a, /\*core-keeper\.js\*' -and \$_\.ExecutablePath -like 'C:\\Users\\u\\AppData\\Local\\Programs\\FamiliarGov\\\*'/)
  // 停核只按归属证据（pid 文件里的 pid、命令行里写着这个数据目录的），不按端口：同机另一档 Familiar 也在 18861 上就是误杀
  assert.match(own, /\$own = @\(4242\)/)
  assert.match(own, /\$mine \| Where-Object \{ \$_\.CommandLine -like '\*pam\.cli\*serve\*' \}/)
  assert.doesNotMatch(a, /CommandLine -like '\*--port\*/, 'no bare port match: it would hit the other variant on the same machine')
  assert.match(a, /-LocalPort 18861/, 'the port is only used to spot a foreign listener and warn about it')
  assert.doesNotMatch(a, /18820/)
  assert.match(a, /FamiliarGov\.\*core-keeper\\\.js\|pam\\\.cli\.\*--port\.\*18861/)
})

test('gov version carries the suffix; NSIS / electron-builder still get x.y.z, formal versions have none', () => {
  assert.deepEqual(Object.keys(variants.version_suffix), ['gov'])
  assert.match(variants.version_suffix.gov, /^-gov\.\d+$/)
  assert.match(variants.version_base.gov, /^\d+\.\d+\.\d+(\.\d+)?$/)
  assert.equal(variants.version_suffix.zh, undefined)
  assert.equal(variants.version_suffix.en, undefined)
  assert.equal(semver('0.3.9.85-gov.1'), '0.3.9')
  assert.equal(semver('0.3.9.85-gov.1+462890'), '0.3.9')
  assert.equal(semver('0.3.0-gov.1'), '0.3.0')
  assert.equal(semver('0.3.9.85'), '0.3.9')
  assert.equal(nsisString('0.3.9.85-gov.1'), '0.3.9.85-gov.1', 'the uninstall entry shows the full gov version')
})

// ---- 历史 scheme 别名（P1-2）：唯一真源 core/src/pam/data/pre_rename_identity.json 的 profile_url_schemes，
// 构建期注入 build-info.json 的 variant.legacy_schemes 与 electron-builder 的 protocols[0].schemes。
// 下面所有断言都拿身份表当期望值（本文件不写任何历史 scheme 字面量：check_brand / ratchet_scheme 对源码里的旧名与硬编码 scheme 都是 fail-closed）。
const identity = JSON.parse(readFileSync(new URL('../../core/src/pam/data/pre_rename_identity.json', import.meta.url), 'utf8'))
const legacyTable = identity.profile_url_schemes

test('build-time injection: the profile legacy schemes come from the identity table, and the current scheme is filtered out of the aliases', () => {
  assert.ok(Object.keys(legacyTable).length >= 2, '身份表里得有 profile_url_schemes')
  // 逐档对表：期望值就是表里那一份（不是这里手写的第二份）
  assert.deepEqual(legacySchemes('open', orig.url_scheme), legacyTable.open)
  assert.deepEqual(legacySchemes('internal', gov.url_scheme), legacyTable.internal)
  // 本档 scheme 自己不许出现在别名里（否则 protocols 里会重复登记，深链也会认成两个）
  assert.deepEqual(legacySchemes('open', legacyTable.open[0]), [])
  // 表里没有这一档 → 空表（只注册本档 scheme），构建不因此失败
  assert.deepEqual(legacySchemes('no-such-profile', 'familiar'), [])
})

test('runtime identity: legacy_schemes is parsed into legacySchemes and acceptedSchemes keeps the profile protocol first', () => {
  const legacy = legacySchemes('open', orig.url_scheme)
  const info = variantInfo(orig, legacy)
  assert.deepEqual(info.legacy_schemes, legacy, 'build-info.json 的字段名就是 legacy_schemes')
  const rt = parseVariant(info)
  assert.deepEqual(rt.legacySchemes, legacy)
  assert.deepEqual(acceptedSchemes(rt), [orig.url_scheme, ...legacy])
  // 没有别名时字段不出现（与 engineAutosetup / relayAuto 同一写法：老 build-info.json 的解析结果不变）
  assert.deepEqual(parseVariant(variantInfo(orig, [])), { ...ORIG_VARIANT, otaChannel: 'zh' })
  assert.equal(acceptedSchemes(parseVariant(variantInfo(orig, []))).length, 1)
  // fix-plan 里的旧字段名、以及手工写的逗号串也认；非法形状 / 与本档重复的丢掉
  assert.deepEqual(parseLegacySchemes({ legacyProtocols: ['legacy-alias'] }, 'familiar'), ['legacy-alias'])
  assert.deepEqual(parseLegacySchemes({ legacy_schemes: 'legacy-alias, legacy-two; a/b' }, 'familiar'), ['legacy-alias', 'legacy-two'])
  assert.deepEqual(parseLegacySchemes({ legacy_schemes: ['familiar', 'legacy-alias', '', 'a/b', 7] }, 'familiar'), ['legacy-alias'])
  assert.deepEqual(parseLegacySchemes(undefined, 'familiar'), [])
})

test('electron-builder registers the alias set: protocols[0].schemes is [url_scheme, ...legacy] for the profile being built', () => {
  const legacy = legacySchemes('internal', gov.url_scheme)
  const c = builderConfig(pkg.build, gov, legacy)
  assert.deepEqual(c.protocols[0].schemes, [gov.url_scheme, ...legacy])
  assert.equal(c.protocols[0].schemes[0], gov.url_scheme, '本档 scheme 在前（生成侧仍只用它）')
  // open 档同样要带（以前 zh / en 直接走 package.json，protocols 里只有当前 scheme）
  const openLegacy = legacySchemes('open', orig.url_scheme)
  assert.deepEqual(builderConfig(pkg.build, orig, openLegacy).protocols[0].schemes, [orig.url_scheme, ...openLegacy])
  // 没传别名 = 只有本档 scheme（package.json 的那份配置行为不变）
  assert.deepEqual(builderConfig(pkg.build, orig).protocols[0].schemes, [orig.url_scheme])
})
