import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { copyFileSync, existsSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import * as path from 'node:path'
import { test } from 'node:test'
import { DEV_BUILD_INFO, parseBuildInfo } from '../dist/build-info.js'
import { FIRST_OPEN_URL } from '../dist/entry.js'
import { bundledPage } from '../dist/entry-route.js'
import { DOWNLOAD_SITES, INSTALLER_GUID, Updater, isUpdateInstaller, manifestUrl, newerManifest, packageUrl, updateBases } from '../dist/update.js'
import { notificationAllowed } from '../dist/window-permissions.js'
import { judge } from '../dist/signature.js'
import { fileURLToPath } from 'node:url'
import { buildEnv } from '../../scripts/lib/build_env.mjs'
import { nsisString, parseBootstrap, semver } from '../scripts/build_win.mjs'
import { shellPlatform } from '../dist/capabilities.js'

const SEEDS = ['https://familiar.yoliyoli.uk', 'https://familiar.203-0-113-7.sslip.io:8443']

test('build info: seeds normalised, junk dropped, missing file means a dev build with no factory entry', () => {
  const b = parseBuildInfo({ version: '0.3.9.3', build: 456789, notes: 'a；b', locale: 'en', bootstrap: [...SEEDS, SEEDS[0] + '/', 'javascript:x', 7] })
  // group 是 build-info 的新字段（构建期 PAM_GROUP=0 → false）：没写 = 有团队功能（默认档），其余字段一个字不动
  assert.deepEqual(b, { version: '0.3.9.3', build: 456789, notes: 'a；b', locale: 'en', bootstrap: ['https://familiar.yoliyoli.uk/', 'https://familiar.203-0-113-7.sslip.io:8443/'], group: true })
  assert.deepEqual(parseBuildInfo(null), DEV_BUILD_INFO)
  assert.equal(parseBuildInfo({ build: -3, locale: 'fr' }).build, 0)
  assert.equal(parseBuildInfo({ locale: 'fr' }).locale, 'zh')
})

test('打包配置中的所有网络地址都不能成为主窗口页面', () => {
  const bootstrap = parseBuildInfo({ bootstrap: SEEDS }).bootstrap
  for (const url of [...bootstrap, 'http://127.0.0.1:5173', 'https://dead.example/']) {
    assert.equal(bundledPage(url), FIRST_OPEN_URL)
  }
})

test('update manifest: asked at a non-relay entry; relay entries have no manifest path; only a usable, newer .exe counts', () => {
  assert.equal(manifestUrl('https://familiar.yoliyoli.uk', 'zh'), 'https://familiar.yoliyoli.uk/v1/app/manifest?platform=windows&channel=zh')
  assert.equal(manifestUrl('https://relay.example/h/ovfhx4r6tihnqhrg/', 'en'), null, '中继不提供 /v1/app/manifest')
  assert.equal(manifestUrl(FIRST_OPEN_URL, 'zh'), null)
  assert.equal(packageUrl('https://core.example/', '/v1/app/windows-zh.exe'), 'https://core.example/v1/app/windows-zh.exe')
  const m = { version: '0.3.9.4+500', build: 500, url: '/v1/app/windows-zh.exe', sha256: 'a'.repeat(64), size: 10 }
  assert.deepEqual(newerManifest(m, 499), { version: '0.3.9.4', build: 500, url: m.url, sha256: m.sha256, size: 10, notes: '' })
  assert.equal(newerManifest(m, 500), null, 'same build')
  assert.equal(newerManifest(m, 0), null, 'dev build never updates')
  assert.equal(newerManifest({ ...m, url: '/v1/app/macos-zh.zip' }, 1), null)
  assert.equal(newerManifest({ ...m, sha256: 'xyz' }, 1), null)
  assert.equal(newerManifest({ ...m, size: 0 }, 1), null)
})

test('updater downloads, checks size and sha256, and reports ready; a bad package never becomes ready', async () => {
  const body = Buffer.from('fake installer bytes')
  const sha = createHash('sha256').update(body).digest('hex')
  const mk = (served) => async (url) => url.includes('/manifest')
    ? new Response(JSON.stringify({ version: '0.3.9.4+500', build: 500, url: '/v1/app/windows-zh.exe', sha256: sha, size: body.length }))
    : new Response(served)
  const dir = mkdtempSync(path.join(tmpdir(), 'familiar-upd-'))
  writeFileSync(path.join(dir, 'Familiar-Setup-400.exe'), 'old')
  const seen = []
  const u = new Updater({ dir, build: 499, locale: 'zh', fetch: mk(body), onChange: (s) => seen.push(s.state) })
  assert.deepEqual(await u.check('https://familiar.yoliyoli.uk/'), { state: 'ready', version: '0.3.9.4' })
  assert.deepEqual(seen, ['checking', 'downloading', 'ready'])
  assert.deepEqual(readdirSync(dir), ['Familiar-Setup-500.exe'], 'older installers removed')
  assert.deepEqual(readFileSync(u.ready.file), body)

  const dir2 = mkdtempSync(path.join(tmpdir(), 'familiar-upd-'))
  const bad = new Updater({ dir: dir2, build: 499, locale: 'zh', fetch: mk(Buffer.from('tampered bytes!!!!!!')) })
  assert.equal((await bad.check('https://familiar.yoliyoli.uk/')).state, 'failed')
  assert.equal(bad.ready, null)
  assert.deepEqual(readdirSync(dir2), [])

  const latest = new Updater({ dir: dir2, build: 500, locale: 'zh', fetch: mk(body) })
  assert.deepEqual(await latest.check('https://familiar.yoliyoli.uk/'), { state: 'latest' })
  const offline = new Updater({ dir: dir2, build: 499, locale: 'zh', fetch: async () => { throw new Error('offline') } })
  assert.deepEqual(await offline.check('https://familiar.yoliyoli.uk/'), { state: 'failed' })
})

test('updater: a package the signature check rejects is deleted and never becomes ready', async () => {
  const body = Buffer.from('fake installer bytes')
  const sha = createHash('sha256').update(body).digest('hex')
  const fetch = async (url) => url.includes('/manifest')
    ? new Response(JSON.stringify({ version: '0.3.9.4+500', build: 500, url: '/v1/app/windows-zh.exe', sha256: sha, size: body.length }))
    : new Response(body)
  const dir = mkdtempSync(path.join(tmpdir(), 'familiar-upd-'))
  const checked = []
  const u = new Updater({ dir, build: 499, locale: 'zh', fetch, verify: async (f) => { checked.push(f); return '新安装包换了发布者' } })
  assert.equal((await u.check('https://familiar.yoliyoli.uk/')).state, 'failed')
  assert.equal(u.ready, null)
  assert.equal(checked.length, 1)
  assert.deepEqual(readdirSync(dir), [])
})

test('signature: same publisher when we are signed; broken signatures never; unsigned only while we are unsigned', () => {
  const ours = { status: 'Valid', subject: 'CN=Familiar' }
  const none = { status: 'NotSigned', subject: '' }
  assert.equal(judge(ours, { status: 'Valid', subject: 'CN=Familiar' }), null)
  assert.match(judge(ours, { status: 'Valid', subject: 'CN=Evil' }), /换了发布者/)
  assert.match(judge(ours, none), /NotSigned/)
  assert.match(judge(ours, none, 'en'), /Invalid installer signature \(NotSigned\)/)
  assert.match(judge(ours, { status: 'Valid', subject: 'CN=Other' }, 'en'), /publisher .*CN=Other.*CN=Familiar/)
  assert.match(judge(none, { status: 'NotTrusted', subject: '' }, 'en'), /Invalid installer signature/)
  assert.equal(judge(none, none), null)
  assert.equal(judge(none, ours), null)
  assert.match(judge(none, { status: 'HashMismatch', subject: 'CN=Familiar' }), /HashMismatch/)
  assert.match(judge(none, { status: 'NotTrusted', subject: 'CN=Familiar' }), /NotTrusted/)
})

test('updater tries the domestic mirror first and falls back to the entry when it is down or serves bad bytes', async () => {
  const body = Buffer.from('fake installer bytes')
  const sha = createHash('sha256').update(body).digest('hex')
  const url = `/v1/app/i/${sha.slice(0, 16)}/windows-zh.exe`, mirror = `http://203.0.113.7:28811${url}`
  const man = { version: '0.3.9.4+500', build: 500, url, sha256: sha, size: body.length, mirror }
  assert.equal(newerManifest(man, 499).mirror, mirror)
  const cnRedirect = `https://familiar.yoliyoli.uk/v1/app/cn/${sha.slice(0, 16)}/windows-zh.exe`
  const msDirect = 'https://www.modelscope.cn/api/v1/datasets/yoligehude/familiar-releases/repo?Revision=master&FilePath=stable%2Fwindows-zh.exe'
  assert.equal(newerManifest({ ...man, mirror: cnRedirect }, 499).mirror, cnRedirect)
  assert.equal(newerManifest({ ...man, mirror: msDirect }, 499).mirror, msDirect)
  for (const bad of [
    'ftp://h/v1/app/i/0123456789abcdef/a.exe',
    'http://u@h/v1/app/i/0123456789abcdef/a.exe',
    'http://h/v1/app/a.exe',
    'http://www.modelscope.cn/api/v1/datasets/a/b/repo?FilePath=stable%2Fwindows-zh.exe',
    'https://www.modelscope.cn:443/api/v1/datasets/a/b/repo?FilePath=stable%2Fwindows-zh.exe',
    'https://www.modelscope.cn:/api/v1/datasets/a/b/repo?FilePath=stable%2Fwindows-zh.exe',
    'https://www.modelscope.cn:8443/api/v1/datasets/a/b/repo?FilePath=stable%2Fwindows-zh.exe',
    'https://www.modelscope.cn/API/v1/datasets/a/b/repo?FilePath=stable%2Fwindows-zh.exe',
    'https://www.modelscope.cn/api/v1/datasets/a/b/repo?FilePath=stable%2Fandroid-cn.apk',
    'https://www.modelscope.cn/api/v1/datasets/a/b/repo?FilePath=stable%2Fwindows-en.exe',
    'https://www.modelscope.cn/api/v1/datasets/a/b/repo?FilePath=stable%2FWINDOWS-ZH.EXE',
    'https://www.modelscope.cn/api/v1/datasets/a/b\\repo?FilePath=stable%2Fwindows-zh.exe',
    'https://www.modelscope.cn/api/v1/datasets/a/b/repo?FilePath=中文/windows-zh.exe',
    'https://www.modelscope.cn/api/v1/datasets/a/b/repo?FilePath=stable%2Fwindows-zh.exe\x00',
    'https://www.modelscope.cn/api/v1/datasets/a/./repo?FilePath=stable%2Fwindows-zh.exe',
    'https://www.modelscope.cn/x/../api/v1/datasets/a/b/repo?FilePath=stable%2Fwindows-zh.exe',
    'https://@www.modelscope.cn/api/v1/datasets/a/b/repo?FilePath=stable%2Fwindows-zh.exe',
    'https:///www.modelscope.cn:443/api/v1/datasets/a/b/repo?FilePath=stable%2Fwindows-zh.exe',
    'https://www.modelscope.cn./api/v1/datasets/a/b/file/master/windows-zh.exe',
    `https://familiar.yoliyoli.uk/v1/app/cn/${sha.slice(0, 16)}/windows-en.exe`,
    'https://www.modelscope.cn/api/v1/datasets/a/b/repo?FilePath=stable%2Fwindows-zh.exe&FilePath=stable%2Fwindows-zh.exe',
    'https://www.modelscope.cn/api/v1/datasets/a/b/repo?FilePath=stable%2Fwindows-zh.exe&auth_key=1',
    'https://www.modelscope.cn/api/v1/datasets/a/b/repo?FilePath=..%2Fwindows-zh.exe',
    'https://www.modelscope.cn/api/v1/datasets/a/b/repo?FilePath=stable%5Cwindows-zh.exe',
    'https://www.modelscope.cn/api/v1/datasets/a/b/repo?FilePath=stable%2Fwindows-zh.exe#frag',
    'https://www.modelscope.cn/api/v1/datasets/a/b/file/master/windows-zh.exe',
    'https://evil.example/api/v1/datasets/a/b/repo?FilePath=stable%2Fwindows-zh.exe',
    3,
  ])
    assert.equal(newerManifest({ ...man, mirror: bad }, 499).mirror, undefined, String(bad))
  const run = async (mirrorReply) => {
    const asked = []
    const fetch = async (u) => {
      asked.push(u)
      if (u.includes('/manifest')) return new Response(JSON.stringify(man))
      return u === mirror ? mirrorReply() : new Response(body)
    }
    const u = new Updater({ dir: mkdtempSync(path.join(tmpdir(), 'familiar-upd-')), build: 499, locale: 'zh', fetch })
    const s = await u.check('https://familiar.yoliyoli.uk/')
    return { s, asked: asked.slice(1), file: u.ready && readFileSync(u.ready.file) }
  }
  const ok = await run(() => new Response(body))
  assert.deepEqual(ok.asked, [mirror], 'mirror only')
  assert.deepEqual(ok.file, body)
  for (const reply of [() => { throw new Error('refused') }, () => new Response('busy', { status: 503 }), () => new Response('tampered bytes!!!!!!')]) {
    const r = await run(reply)
    assert.equal(r.s.state, 'ready')
    assert.deepEqual(r.asked, [mirror, `https://familiar.yoliyoli.uk${url}`])
    assert.deepEqual(r.file, body)
  }
})

test('update sources: the entry first unless it is the local core, then the public download sites; first-open asks only the sites', () => {
  const solo = 'http://127.0.0.1:18820'
  assert.deepEqual(updateBases(FIRST_OPEN_URL, solo), DOWNLOAD_SITES)
  assert.deepEqual(updateBases(solo, solo), DOWNLOAD_SITES)
  assert.deepEqual(updateBases('https://relay.example/h/ovfhx4r6tihnqhrg/', solo), DOWNLOAD_SITES, '中继入口被过滤，只问公开下载站')
  assert.deepEqual(updateBases('https://familiar.yoliyoli.uk', solo, ['https://familiar.yoliyoli.uk/', 'http://10.0.0.9:8080']), ['https://familiar.yoliyoli.uk/', 'http://10.0.0.9:8080/'])
})

test('updater: an entry without packages (404) or out of reach falls back to the next source; the package comes from where the manifest did', async () => {
  const body = Buffer.from('fake installer bytes')
  const sha = createHash('sha256').update(body).digest('hex')
  const asked = []
  const fetch = async (url) => {
    asked.push(url)
    if (url.startsWith('https://own.example/')) return new Response('{}', { status: 404 })
    if (url.startsWith('https://down.example/')) throw new Error('timeout')
    return url.includes('/manifest')
      ? new Response(JSON.stringify({ version: '0.3.9.4+500', build: 500, url: '/v1/app/i/abcd/windows-zh.exe', sha256: sha, size: body.length }))
      : new Response(body)
  }
  const dir = mkdtempSync(path.join(tmpdir(), 'familiar-upd-'))
  const u = new Updater({ dir, build: 499, locale: 'zh', fetch })
  assert.deepEqual(await u.check(['https://own.example/', 'https://down.example/', 'https://site.example/']), { state: 'ready', version: '0.3.9.4' })
  assert.equal(asked.at(-1), 'https://site.example/v1/app/i/abcd/windows-zh.exe')
  const none = new Updater({ dir, build: 499, locale: 'zh', fetch })
  assert.deepEqual(await none.check(['https://own.example/']), { state: 'failed' }, 'a missing channel does not confirm the installed build is current')
  assert.deepEqual(await none.check(['https://own.example/', 'https://down.example/']), { state: 'failed' }, 'a source was out of reach')
  const now = new Updater({ dir, build: 500, locale: 'zh', fetch })
  assert.deepEqual(await now.check(['https://site.example/']), { state: 'latest' })
  assert.deepEqual(readdirSync(dir), [], 'already on that build: the package the installer still held at start is gone')
})

test('official updater: all sources missing the channel fails a manual check and preserves a ready package', async () => {
  const dir = mkdtempSync(path.join(tmpdir(), 'familiar-upd-'))
  const asked = []
  const u = new Updater({ dir, build: 499, locale: 'official-zh', fetch: async (url) => {
    asked.push(url)
    return new Response('{}', { status: 404 })
  } })
  assert.deepEqual(await u.check(['https://site.example/', 'https://edge.example/']), { state: 'failed' })
  assert.equal(asked.length, 2)
  assert.ok(asked.every((url) => url.endsWith('channel=official-zh')))
  const file = path.join(dir, 'ready.exe')
  writeFileSync(file, 'already verified package')
  u.ready = { version: '0.5.0', build: 500, file }
  u.status = { state: 'ready', version: '0.5.0' }
  assert.deepEqual(await u.check(['https://site.example/'], false, true), { state: 'ready', version: '0.5.0' })
  assert.deepEqual(await u.check(['https://site.example/']), { state: 'ready', version: '0.5.0' })
  assert.equal(u.ready.file, file)
  assert.ok(existsSync(file))
})

test('silent install: quit only once the installer started; a failed start or an unchanged build next launch is reported and the package dropped', async () => {
  const body = Buffer.from('fake installer bytes')
  const sha = createHash('sha256').update(body).digest('hex')
  const fetch = async (url) => url.includes('/manifest')
    ? new Response(JSON.stringify({ version: '0.3.9.4+500', build: 500, url: '/v1/app/windows-zh.exe', sha256: sha, size: body.length }))
    : new Response(body)
  const child = (ev) => ({ pid: 4321, once: (name, f) => { if (name === ev) queueMicrotask(() => f(new Error('blocked'))) }, unref() {} })
  const base = 'https://familiar.yoliyoli.uk/'

  const dir = path.join(mkdtempSync(path.join(tmpdir(), 'familiar-upd-')), 'updates')
  const u = new Updater({ dir, build: 499, locale: 'zh', fetch })
  await u.check(base)
  let args
  assert.equal(await u.install((f, a) => { args = a; return child('spawn') }), true)
  assert.deepEqual(args, ['--updated', '/S', '--force-run'])
  const pend = JSON.parse(readFileSync(`${dir}.pending.json`, 'utf8'))
  assert.deepEqual({ build: pend.build, version: pend.version, pid: pend.pid }, { build: 500, version: '0.3.9.4', pid: 4321 })
  assert.ok(Math.abs(pend.at - Date.now()) < 60_000, 'when the installer was handed over')

  const next = new Updater({ dir, build: 499, locale: 'zh', fetch })
  assert.deepEqual(next.takePending(), { state: 'install_failed', version: '0.3.9.4', reason: 'not_applied' })
  assert.equal(next.lastInstaller.pid, 4321, 'the caller ends it if it is still running after the timeout')
  assert.equal(existsSync(`${dir}.pending.json`), false)
  assert.deepEqual(await next.check(base), { state: 'install_failed', version: '0.3.9.4', reason: 'not_applied' }, 'auto check does not fetch it again')
  assert.equal(next.ready, null)
  assert.equal((await next.check(base, true)).state, 'ready', 'user retry downloads again')
  assert.equal(new Updater({ dir, build: 500, locale: 'zh', fetch }).takePending(), null, 'nothing recorded')

  const done = new Updater({ dir, build: 499, locale: 'zh', fetch })
  await done.check(base)
  await done.install(() => child('spawn'))
  assert.deepEqual(readdirSync(dir), ['Familiar-Setup-500.exe'])
  assert.equal(new Updater({ dir, build: 500, locale: 'zh', fetch }).takePending(), null, 'installed fine')
  assert.deepEqual(readdirSync(dir), [], 'the installed package is cleaned up')

  const seen = []
  const blocked = new Updater({ dir, build: 499, locale: 'zh', fetch, onChange: (s, r) => seen.push([s.state, s.reason, r]) })
  await blocked.check(base)
  const file = blocked.ready.file
  assert.equal(await blocked.install(() => child('error')), false)
  assert.deepEqual(seen.at(-1), ['install_failed', 'launch_failed', null])
  assert.equal(existsSync(file), false)
  assert.equal(await blocked.install(() => child('spawn')), false, 'nothing left to install')
  const busy = new Updater({ dir, build: 499, locale: 'zh', fetch })
  await busy.check(base)
  let launched = false
  assert.equal(await busy.install(() => { launched = true; return child('spawn') }, async () => true), false, 'Familiar keeps running')
  assert.equal(launched, false, 'a second installer would just exit while the old one holds the mutex')
  assert.equal(busy.status.reason, 'installer_busy')

  const gone = new Updater({ dir, build: 499, locale: 'zh', fetch })
  await gone.check(base)
  assert.equal(await gone.install(() => { throw new Error('ENOENT') }), false)
  assert.equal(gone.status.reason, 'launch_failed')
})

test('stuck installer: only our own update installer is ended; the mutex name is the NSIS guid', () => {
  assert.equal(isUpdateInstaller('"Familiar-Setup-454151.exe","57012","Console","1","2,048 K"\r\n'), true)
  assert.equal(isUpdateInstaller('"Familiar-Setup.exe","57012","Console","1","2,048 K"'), false, 'a package the user double-clicked')
  assert.equal(isUpdateInstaller('INFO: No tasks are running which match the specified criteria.'), false)
  assert.equal(isUpdateInstaller('"notepad.exe","57012","Console","1","2,048 K"'), false, 'pid reused')
  const pkg = JSON.parse(readFileSync(new URL('../package.json', import.meta.url), 'utf8'))
  assert.equal(pkg.build.nsis.guid, INSTALLER_GUID)
  assert.equal(pkg.build.nsis.oneClick, false, 'wizard with a directory page')
  assert.equal(pkg.build.nsis.allowToChangeInstallationDirectory, true)
  assert.equal(pkg.build.nsis.perMachine, false, 'no admin prompt')
  const nsh = readFileSync(new URL('../build/installer.nsh', import.meta.url))
  assert.deepEqual([...nsh.subarray(0, 3)], [0xef, 0xbb, 0xbf], 'UTF-8 BOM so makensis reads the Chinese text')
  for (const m of ['!macro preInit', 'StrCpy $isForceCurrentInstall "1"', '!macro customInstall', '!macro customUnInstall', 'DeleteRegValue HKCU "Software\\Microsoft\\Windows\\CurrentVersion\\Run" "${APP_ID}"', '${ifNot} ${isUpdated}', 'FAMILIAR_DISPLAY_VERSION']) {
    assert.ok(nsh.toString('utf8').includes(m), m)
  }
  // 卸载：familiar:// 协议注册指向这次装的 Familiar.exe 才删；本机服务残留进程一起结束（11-15 sunny 第二轮）
  const text = nsh.toString('utf8')
  const unSection = text.slice(text.indexOf('!macro customUnInstall'))
  assert.ok(unSection.includes('DeleteRegKey HKCU "Software\\Classes\\${FAMILIAR_PROTOCOL}"'), 'protocol key removed on real uninstall')
  assert.ok(unSection.includes('ReadRegStr $0 HKCU "Software\\Classes\\${FAMILIAR_PROTOCOL}\\shell\\open\\command"'), 'only when it points at this install')
  assert.ok(unSection.indexOf('ReadRegStr') < unSection.indexOf('DeleteRegKey HKCU "Software\\Classes\\${FAMILIAR_PROTOCOL}"'))
  assert.ok(unSection.includes("*pam.cli*serve*") && unSection.includes('core-keeper.js') && unSection.includes('taskkill.exe /PID'), 'keeper + core ended on uninstall')
})

// 卸载向导的「同时删除我的数据」（docs/design/install-uninstall.md U-12 ① 加、默认不勾）：默认只删程序，勾上或 --delete-app-data 才删数据，删之前本机核已结束
test('uninstall wizard: "also delete my data" checkbox exists, defaults to keep, and only deletes after the core is stopped', () => {
  const text = readFileSync(new URL('../build/installer.nsh', import.meta.url), 'utf8')
  assert.ok(text.includes('!macro customUnWelcomePage') && text.includes('UninstPage custom un.FamiliarDataPageCreate un.FamiliarDataPageLeave'), 'a page after the welcome page')
  assert.ok(text.includes('${NSD_CreateCheckbox}') && text.includes('同时删除我的数据') && text.includes('Also delete my data'), 'both languages')
  assert.ok(!/\$\{NSD_(SetState|Check)[^\n]*familiarDeleteBox/.test(text), 'never pre-checked')
  const un = text.slice(text.indexOf('!macro customUnInstall'))
  const guard = un.indexOf('${ifNot} ${isUpdated}')
  const kill = un.indexOf('*pam.cli*serve*')
  const del = un.indexOf('RMDir /r "$PROFILE\\${FAMILIAR_DATA_DIR}"')
  assert.ok(guard >= 0 && kill > guard && del > kill, 'data is removed only for a real uninstall, after the keeper and core were ended')
  assert.ok(un.includes('--delete-app-data') && un.includes('$familiarDeleteData == 1'), 'silent uninstall can ask for it too')
  assert.ok(un.includes('RMDir /r "$APPDATA\\${PRODUCT_NAME}"') && un.includes('${FAMILIAR_UPDATER_DIR}'))
  // 数据目录名要和本机核实际用的一致
  const core = readFileSync(new URL('../src/variant.ts', import.meta.url), 'utf8')
  assert.ok(core.includes("dataDir: '.pam-solo'"))
})

// 卸载后残留空的安装目录（11-16 sunny）：模板 un.onInit 里 SetOutPath $INSTDIR，卸载程序站在安装目录里，RMDir /r $INSTDIR 删不掉目录本身。
// 修法：真卸载的最后把工作目录挪到 $TEMP，再 RMDir（不带 /r）；升级时旧版卸载（isUpdated）不走，免得和新安装器抢目录。
test('uninstall: leaves no empty install directory behind (cwd moved out of it first, non-recursive, real uninstall only)', () => {
  const text = readFileSync(new URL('../build/installer.nsh', import.meta.url), 'utf8')
  const un = text.slice(text.indexOf('!macro customUnInstall'))
  const guard = un.indexOf('${ifNot} ${isUpdated}')
  const del = un.indexOf('RMDir /r "$LOCALAPPDATA\\${FAMILIAR_UPDATER_DIR}"')
  const cwd = un.indexOf('SetOutPath $TEMP')
  const rm = un.indexOf('RMDir "$INSTDIR"')
  assert.ok(guard >= 0 && del > guard && cwd > del && rm > cwd, 'after the data removal, cwd out first, then the directory')
  assert.ok(!un.includes('RMDir /r "$INSTDIR"'), 'never recursive on the install directory here')
  assert.ok(un.indexOf('${endIf}', rm) > rm && un.indexOf('${endIf}', rm) < un.length, 'still inside the real-uninstall branch')
})

test('notifications: only the entry page itself, not frames or other origins', () => {
  const host = 'https://familiar.yoliyoli.uk/'
  assert.equal(notificationAllowed('notifications', 'https://familiar.yoliyoli.uk/#/chat', true, host), true)
  assert.equal(notificationAllowed('notifications', 'https://familiar.yoliyoli.uk/', false, host), false)
  assert.equal(notificationAllowed('notifications', 'https://evil.example/', true, host), false)
  assert.equal(notificationAllowed('geolocation', 'https://familiar.yoliyoli.uk/', true, host), false)
})

test('build script: seeds validated like build_app.sh, version reduced to x.y.z for NSIS', () => {
  assert.deepEqual(parseBootstrap(`${SEEDS[0]}, ${SEEDS[1]}/ ${SEEDS[0]}`), SEEDS)
  assert.deepEqual(parseBootstrap(''), [])
  assert.deepEqual(parseBootstrap(undefined), [])
  for (const bad of ['ftp://x', 'https://u:p@x', 'https://x/?a=1', 'https://x/#y', 'nonsense']) assert.throws(() => parseBootstrap(bad), bad)
  assert.equal(semver('0.3.9.3'), '0.3.9')
  assert.equal(semver('0.4.0+123'), '0.4.0')
  assert.throws(() => semver('0.3'))
  assert.equal(nsisString('0.3.9.47'), '0.3.9.47', 'the uninstall entry shows the full version')
  assert.equal(nsisString('0.3.9"$\\r'), '0.3.9r')
})

// 0.3.9.76 sunny：Windows 包里 familiar.env 的 PAM_RELAY_JOIN_TOKEN 是空的（打包机上没有构建配置文件）→ 现在没有文件、没写、写成空都落到兼容口令，绝不是空
const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..')
const envFileWith = (text) => { const f = path.join(mkdtempSync(path.join(tmpdir(), 'familiar-win-token-')), 'familiar.env'); writeFileSync(f, text); return f }
const COMPAT_TOKEN = JSON.parse(readFileSync(path.join(repoRoot, 'core/src/pam/data/config_table.json'), 'utf8')).groups.flatMap((g) => g.vars).find((v) => v.name === 'PAM_RELAY_JOIN_TOKEN').default

test('the /join token is never empty in a package: a build file without the line, or written blank, gives the compat default', () => {
  assert.ok(COMPAT_TOKEN.length > 0)
  const none = buildEnv(repoRoot, { FAMILIAR_ENV_FILE: envFileWith('PAM_SITE_URL=https://mine.example\n') })
  const blank = buildEnv(repoRoot, { FAMILIAR_ENV_FILE: envFileWith('PAM_RELAY_JOIN_TOKEN=\n') })
  for (const be of [none, blank]) assert.equal(be.get('PAM_RELAY_JOIN_TOKEN'), COMPAT_TOKEN)
  const mine = buildEnv(repoRoot, { FAMILIAR_ENV_FILE: envFileWith('PAM_RELAY_JOIN_TOKEN=fake-join-token-for-test\n') })
  assert.equal(mine.get('PAM_RELAY_JOIN_TOKEN'), 'fake-join-token-for-test')
  assert.match(mine.defaultEnvText(), /^PAM_RELAY_JOIN_TOKEN=fake-join-token-for-test$/m)
  assert.match(none.defaultEnvText(), new RegExp(`^# PAM_RELAY_JOIN_TOKEN=${COMPAT_TOKEN}$`, 'm'), 'unwritten default stays a commented line the Core resolves to the same value')
})

test('build scripts no longer have a token gate or an --allow-no-join-token escape', () => {
  for (const f of ['windows/scripts/package_core.mjs', 'windows/scripts/build_win.mjs', 'scripts/lib/build_env.mjs']) {
    const src = readFileSync(path.join(repoRoot, f), 'utf8')
    assert.ok(!src.includes('joinTokenProblem') && !src.includes('allow-no-join-token'), f)
  }
})

// ---- BUG-36 / BUG-13：Windows 无参启动崩 0x80000003 的实证根治（缺 AppContainer 授权 → 安装时补 ACL）----
test('installer grants ALL APPLICATION PACKAGES read+execute on $INSTDIR (BUG-36), and never defaults to --no-sandbox', () => {
  const nsh = readFileSync(new URL('../build/installer.nsh', import.meta.url), 'utf8')
  const install = nsh.slice(nsh.indexOf('!macro customInstall\n'), nsh.indexOf('!macro customUnWelcomePage'))
  assert.ok(install.includes('icacls "$INSTDIR" /grant *S-1-15-2-1:(OI)(CI)RX'), 'S-1-15-2-1 = 所有受限应用包；只加读+执行，继承')
  assert.ok(install.indexOf('icacls') < install.indexOf('DisplayVersion'), 'ACL 在落 install-ok 之前补上')
  assert.ok(!/icacls "\$INSTDIR"[^\n]*\(OI\)\(CI\)F/.test(install), '$INSTDIR 只加读+执行，不加写权限')
  assert.ok(!/Rights|:F\b/.test(install.slice(install.indexOf('icacls "$INSTDIR"'), install.indexOf('${If} ${FileExists} "$PROFILE\\${FAMILIAR_DATA_DIR}"'))), '$INSTDIR 的授权参数里没有写权限')
  // 壳里没有把沙箱整体关掉这条捷径（改了就等于把 BUG-36 藏起来，而不是修）
  for (const f of ['main.ts', 'boot.ts', 'bridge.ts', 'local-core.ts']) {
    const src = readFileSync(new URL(`../src/${f}`, import.meta.url), 'utf8')
    assert.ok(!src.includes('--no-sandbox'), `${f} 不许默认 --no-sandbox`)
  }
  const main = readFileSync(new URL('../src/main.ts', import.meta.url), 'utf8')
  assert.match(main, /sandbox:\s*true/, '渲染进程沙箱照旧开着')
})

// ---- BUG-12：NSIS 的四个坑（静默安装不看窗口、GUI 只认看得见的窗口、64 位注册表视图 + 正向确认旧键、自带日志）----
test('installer.nsh: silent install never uses FindWindow to pass through; GUI only focuses a visible one', () => {
  const nsh = readFileSync(new URL('../build/installer.nsh', import.meta.url), 'utf8')
  const pre = nsh.slice(nsh.indexOf('!macro preInit'), nsh.indexOf('!macro customInstallMode'))
  const silent = pre.slice(pre.indexOf('${If} ${Silent}'), pre.indexOf('${EndIf}'))
  assert.ok(silent.includes('SetErrorLevel 3') && silent.includes('Quit'), '静默安装：自己定退出码 3 再退')
  assert.ok(!silent.includes('FindWindow'), '静默安装里不许用 FindWindow 判断放行')
  assert.ok(pre.indexOf('${If} ${Silent}') < pre.indexOf('FindWindow'), 'Silent 分支在 FindWindow 之前')
  assert.ok(pre.includes('user32::IsWindowVisible'), 'GUI 只看看得见的窗口')
  assert.ok(pre.indexOf('IsWindowVisible') < pre.indexOf('user32::ShowWindow'), '看得见才提到前面')
  assert.ok(pre.includes('SetRegView 64'), '注册表按 64 位视图读')
  assert.ok(pre.indexOf('SetRegView 64') < pre.indexOf('ReadRegStr $R6 HKCU'), '先设视图再读 InstallLocation')
  assert.ok(pre.includes('${FileExists} "$R6\\${APP_EXECUTABLE_FILENAME}"'), '旧键要正向确认主程序还在')
  assert.ok(pre.indexOf('${FileExists}') < pre.indexOf('DeleteRegKey HKCU'), '确认不在了才删')
  // 自己的日志（$TEMP\familiar-setup.log）：现场的痕迹不靠 makensis 的 NSIS_CONFIG_LOG
  assert.ok(nsh.includes('!macro familiar_log') && nsh.includes('$TEMP\\familiar-setup.log'))
  for (const where of ['busy(silent)', 'busy(gui)', 'acl:', 'install-ok:']) assert.ok(nsh.includes(where), where)
  // 严禁旧品牌字面量（check_brand.py 也会扫，这里钉住这一处）
  assert.doesNotMatch(nsh, /(?<![A-Za-z0-9])[Pp]\s*[Uu]\s*[Ss]\s*[Ee](?![A-Za-z0-9])/)
})

// ---- BUG-17/11 + D3：壳按平台报身份、permissions.open 只有 Windows 有 ms-settings:、Linux 传窗口图标 ----
test('bridge: platform is linux|windows; ms-settings: only on win32', () => {
  assert.equal(shellPlatform('linux'), 'linux')
  assert.equal(shellPlatform('win32'), 'windows')
  assert.equal(shellPlatform('darwin'), 'windows', '其它平台不会走到这里，但也不该冒出第三种名字')
  const src = readFileSync(new URL('../src/bridge.ts', import.meta.url), 'utf8')
  assert.ok(src.includes("platform: shellPlatform(process.platform)"), '不再把 platform 写死成 windows')
  const open = src.slice(src.indexOf("case 'permissions.open'"), src.indexOf("case 'url.open'"))
  assert.ok(open.includes("if (process.platform !== 'win32') return { ok: false, error: 'unsupported' }"), 'Linux 不拉起 ms-settings:')
  assert.ok(open.indexOf("process.platform !== 'win32'") < open.indexOf('ms-settings:notifications'))
})

test('main.ts: the Linux package gets a window icon and follows XDG_CONFIG_HOME', () => {
  const main = readFileSync(new URL('../src/main.ts', import.meta.url), 'utf8')
  assert.match(main, /icon: process\.platform === 'linux' \? path\.join\(__dirname, '\.\.', 'resources', 'icon\.png'\) : undefined/)
  assert.ok(main.includes('XDG_CONFIG_HOME'))
  assert.ok(main.indexOf("app.setPath('appData'") > main.indexOf('XDG_CONFIG_HOME'), 'appData 用 XDG 那个根')
})

test('package.json: resources/icon.png ships, and dist:linux builds the Linux package', () => {
  const pkg = JSON.parse(readFileSync(new URL('../package.json', import.meta.url), 'utf8'))
  assert.ok(pkg.build.files.includes('resources/icon.png'), 'Linux 窗口图标要进包')
  assert.equal(pkg.scripts['dist:linux'], 'node scripts/build_linux.mjs')
})

// ---- D4：同一份壳出 Linux 包时，electron-builder 配置换掉 nsis、走 AppImage + deb ----
test('build_win.mjs: --platform linux switches electron-builder off NSIS and onto AppImage + deb', async () => {
  const { builderConfig } = await import('../scripts/build_win.mjs')
  const pkg = JSON.parse(readFileSync(new URL('../package.json', import.meta.url), 'utf8')).build
  const v = { product_name: 'Familiar', app_id: 'com.yoliyoli.familiar', exe_name: 'Familiar', url_scheme: 'familiar', nsis_guid: 'dc5d7196-f2ac-551f-bc6f-40d72c4e3154', installer: 'Familiar-Setup' }
  const win = builderConfig(pkg, v, [], 'win32')
  assert.equal(win.nsis.guid, v.nsis_guid)
  assert.equal(win.linux, undefined)
  const lin = builderConfig(pkg, v, [], 'linux')
  assert.deepEqual(lin.nsis, pkg.nsis, 'Linux 包不覆盖 nsis 段（electron-builder 不会用它），也不带 Win 的安装 GUID')
  assert.deepEqual(lin.linux.target.map((t) => t.target), ['AppImage', 'deb'])
  assert.equal(lin.linux.icon, 'resources/icon.png')
  assert.equal(lin.appId, v.app_id, '身份字段两边一样')
})

// ---- Windows 静默 OTA 自启卡死 + Zone.Identifier 清理（根治 StdUtils.ExecShellAsUser 触发 #32770 安全警告）----
test('installer.nsh: customInstall clears Zone.Identifier ADS only on own $INSTDIR binaries via kernel32::DeleteFile and logs actual count', () => {
  const nsh = readFileSync(new URL('../build/installer.nsh', import.meta.url), 'utf8')
  const start = nsh.indexOf('!macro customInstall\n')
  const end = nsh.indexOf('\n!macroend', start)
  assert.ok(start >= 0 && end > start)
  const install = nsh.slice(start, end)
  const displayVer = install.indexOf('DisplayVersion')
  const installOk = install.indexOf('$INSTDIR\\install-ok.txt')
  assert.ok(displayVer >= 0 && installOk > displayVer)
  const targets = [
    '$INSTDIR\\${APP_EXECUTABLE_FILENAME}:Zone.Identifier',
    '$INSTDIR\\${UNINSTALL_FILENAME}:Zone.Identifier',
    '$INSTDIR\\ffmpeg.dll:Zone.Identifier',
    '$INSTDIR\\resources\\Core\\bin\\uv.exe:Zone.Identifier',
  ]
  for (const target of targets) {
    const call = `System::Call 'kernel32::DeleteFile(t "${target}") i .r0'`
    const idx = install.indexOf(call)
    assert.ok(idx > displayVer && idx < installOk, `missing or misplaced DeleteFile with return value capture for ${target}`)
  }
  assert.ok(!install.includes('$newStartMenuLink:Zone.Identifier') && !install.includes('$newDesktopLink:Zone.Identifier'), 'must not touch external .lnk Zone.Identifier streams')
  assert.ok(install.includes('motw: Zone.Identifier removed=$R7/4'), 'log records actual removed count rather than unconditionally claiming cleared')
  assert.doesNotMatch(install, /^\s*Delete\s+.*:Zone\.Identifier/m, 'NSIS built-in Delete cannot remove NTFS ADS; must use kernel32::DeleteFile')
})

test('installer.nsh: silent --force-run uses Exec with error checking for standard users and de-escalates via ExecShellAsUser on exe when UAC_IsAdmin', () => {
  const nsh = readFileSync(new URL('../build/installer.nsh', import.meta.url), 'utf8')
  const start = nsh.indexOf('!macro customInstall\n')
  const end = nsh.indexOf('\n!macroend', start)
  const install = nsh.slice(start, end)
  const keeper = install.indexOf('--core-keeper')
  const guard = install.indexOf('${If} ${Silent}\n  ${AndIf} ${isForceRun}')
  assert.ok(keeper >= 0 && guard > keeper, 'silent --force-run takeover sits after --core-keeper')
  const block = install.slice(guard)
  const hide = block.indexOf('HideWindow')
  const cwd = block.indexOf('SetOutPath $INSTDIR')
  const updatedBranch = block.indexOf('${If} ${isUpdated}')
  const adminGuard = block.indexOf('    ${If} ${UAC_IsAdmin}\n')
  const adminElse = block.indexOf('\n    ${Else}\n', adminGuard)
  assert.ok(hide >= 0 && cwd > hide && updatedBranch > cwd && adminGuard > updatedBranch && adminElse > adminGuard)
  const adminBranch = block.slice(adminGuard, adminElse)
  assert.ok(adminBranch.includes('${StdUtils.ExecShellAsUser} $0 "$INSTDIR\\${APP_EXECUTABLE_FILENAME}" "open" "$1"'), 'admin path de-escalates directly on exe, never .lnk')
  assert.ok(!adminBranch.includes('$launchLink'))
  assert.ok(adminBranch.includes('${If} $0 == "ok"') && !adminBranch.includes('"fallback"'), 'only "ok" counts as de-escalated launch; "fallback" stays elevated and must be treated as failure')
  assert.ok(adminBranch.includes('SetErrorLevel 0') && adminBranch.includes('SetErrorLevel 1'))
  const userBranch = block.slice(adminElse)
  const clearErr = userBranch.indexOf('ClearErrors')
  const execWithArg = userBranch.indexOf('Exec \'"$INSTDIR\\${APP_EXECUTABLE_FILENAME}" $1\'')
  const execPlain = userBranch.indexOf('Exec \'"$INSTDIR\\${APP_EXECUTABLE_FILENAME}"\'')
  const errCheck = userBranch.indexOf('${If} ${Errors}', execPlain)
  const errLog = userBranch.indexOf('launch(silent): Exec failed', errCheck)
  const errRc1 = userBranch.indexOf('SetErrorLevel 1', errLog)
  const okLog = userBranch.indexOf('launch(silent): Exec $INSTDIR\\${APP_EXECUTABLE_FILENAME}', errRc1)
  const okRc0 = userBranch.indexOf('SetErrorLevel 0', okLog)
  const quit = userBranch.indexOf('Quit', okRc0)
  assert.ok(clearErr >= 0 && execWithArg > clearErr && execPlain > execWithArg && errCheck > execPlain)
  assert.ok(errLog > errCheck && errRc1 > errLog && okLog > errRc1 && okRc0 > okLog && quit > okRc0)
  assert.ok(!userBranch.includes('ExecShell') && !userBranch.includes('StdUtils.ExecShellAsUser') && !userBranch.includes('$launchLink'))
})

test('installer.nsh: GUI customFinishPage launches FamiliarStartApp via Exec (non-admin) or ExecShellAsUser on exe (admin), respecting HIDE_RUN_AFTER_FINISH and BUILD_UNINSTALLER', () => {
  const nsh = readFileSync(new URL('../build/installer.nsh', import.meta.url), 'utf8')
  const unInstallStart = nsh.indexOf('!macro customUnInstall')
  const unInstallEnd = nsh.indexOf('\n!macroend', unInstallStart)
  const tail = nsh.slice(unInstallEnd)
  const guard = tail.indexOf('!ifndef BUILD_UNINSTALLER')
  const macroStart = tail.indexOf('!macro customFinishPage')
  const hideGuard = tail.indexOf('!ifndef HIDE_RUN_AFTER_FINISH', macroStart)
  const fnStart = tail.indexOf('Function FamiliarStartApp', hideGuard)
  const fnEnd = tail.indexOf('FunctionEnd', fnStart)
  const runDef = tail.indexOf('!define MUI_FINISHPAGE_RUN\n', fnEnd)
  const runFnDef = tail.indexOf('!define MUI_FINISHPAGE_RUN_FUNCTION "FamiliarStartApp"', runDef)
  const hideEnd = tail.indexOf('!endif', runFnDef)
  const pageFinish = tail.indexOf('!insertmacro MUI_PAGE_FINISH', hideEnd)
  const macroEnd = tail.indexOf('!macroend', pageFinish)
  assert.ok(guard >= 0 && macroStart > guard && hideGuard > macroStart && fnStart > hideGuard && fnEnd > fnStart)
  assert.ok(runDef > fnEnd && runFnDef > runDef && hideEnd > runFnDef && pageFinish > hideEnd && macroEnd > pageFinish)
  const fnBody = tail.slice(fnStart, fnEnd)
  assert.ok(fnBody.includes('SetOutPath $INSTDIR'))
  assert.ok(fnBody.includes('${If} ${isUpdated}'))
  const adminGuard = fnBody.indexOf('        ${If} ${UAC_IsAdmin}\n')
  const adminElse = fnBody.indexOf('\n        ${Else}\n', adminGuard)
  assert.ok(adminGuard >= 0 && adminElse > adminGuard)
  const adminBranch = fnBody.slice(adminGuard, adminElse)
  assert.ok(adminBranch.includes('${StdUtils.ExecShellAsUser} $0 "$INSTDIR\\${APP_EXECUTABLE_FILENAME}" "open" "$1"'))
  assert.ok(adminBranch.includes('${If} $0 == "ok"') && !adminBranch.includes('"fallback"'))
  assert.ok(!adminBranch.includes('$launchLink'))
  const userBranch = fnBody.slice(adminElse)
  assert.ok(userBranch.includes('ClearErrors'))
  assert.ok(userBranch.includes('Exec \'"$INSTDIR\\${APP_EXECUTABLE_FILENAME}" $1\''))
  assert.ok(userBranch.includes('Exec \'"$INSTDIR\\${APP_EXECUTABLE_FILENAME}"\''))
  assert.ok(userBranch.includes('${If} ${Errors}') && userBranch.includes('launch(gui): Exec failed'))
  assert.ok(!userBranch.includes('ExecShell') && !userBranch.includes('StdUtils.ExecShellAsUser') && !userBranch.includes('$launchLink'))
  assert.ok(!fnBody.includes('Quit'), 'GUI finish callback must return normally without Quit')
})

const hasMakensis = spawnSync('makensis', ['-VERSION'], { encoding: 'utf8' }).status === 0
test('installer.nsh: compiles with makensis -WX with zero warnings (installer, HIDE_RUN_AFTER_FINISH, and BUILD_UNINSTALLER)', { skip: !hasMakensis && 'makensis not installed' }, () => {
  const dir = mkdtempSync(path.join(tmpdir(), 'familiar-nsis-wx-'))
  try {
    copyFileSync(fileURLToPath(new URL('../build/installer.nsh', import.meta.url)), path.join(dir, 'installer.nsh'))
    writeFileSync(path.join(dir, 'display-version.nsh'), '!define FAMILIAR_DISPLAY_VERSION "0.6.4.3"\n')
    writeFileSync(path.join(dir, 'variant.nsh'), '!define FAMILIAR_DATA_DIR ".pam-solo"\n!define FAMILIAR_PORT "18820"\n!define FAMILIAR_PROTOCOL "familiar"\n!define FAMILIAR_UPDATER_DIR "familiar-windows-updater"\n')
    writeFileSync(path.join(dir, 'getProcessInfo.nsh'), '!define GetProcessInfo "!insertmacro GetProcessInfo"\n!macro GetProcessInfo pid out1 out2 out3 out4 out5\n  StrCpy ${out1} "1234"\n  StrCpy ${out2} ""\n  StrCpy ${out3} ""\n  StrCpy ${out4} ""\n  StrCpy ${out5} ""\n!macroend\n')
    const commonHeader = `Unicode true
!addincludedir "${dir}"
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
!define VERSION "0.6.4"
!define APP_GUID "dc5d7196-f2ac-551f-bc6f-40d72c4e3154"
!define APP_ID "com.yoliyoli.familiar"
!define PRODUCT_NAME "Familiar"
!define PRODUCT_FILENAME "Familiar"
!define APP_FILENAME "Familiar"
!define APP_EXECUTABLE_FILENAME "Familiar.exe"
!define UNINSTALL_FILENAME "Uninstall Familiar.exe"
!define INSTALL_REGISTRY_KEY "Software\\Familiar"
!define UNINSTALL_REGISTRY_KEY "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\Familiar"
!define SHELL_CONTEXT HKCU
!include "installer.nsh"
!include "MUI2.nsh"
!include "LogicLib.nsh"
!include "FileFunc.nsh"
Name "Familiar"
InstallDir "$LOCALAPPDATA\\Programs\\Familiar"
`
    const installerNsi = path.join(dir, 'installer.nsi')
    writeFileSync(installerNsi, `${commonHeader}
Var launchLink
Var isForceCurrentInstall
OutFile "${path.join(dir, 'inst.exe')}"
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro customFinishPage
!insertmacro MUI_LANGUAGE "English"
!insertmacro MUI_LANGUAGE "SimpChinese"
!insertmacro customHeader
Function .onInit
  !insertmacro preInit
  !insertmacro customInstallMode
FunctionEnd
Section "Install"
  StrCpy $launchLink "$SMPROGRAMS\\Familiar.lnk"
  StrCpy $R0 0
  !insertmacro customUnInstallCheck
  !insertmacro customUnInstallCheckCurrentUser
  !insertmacro customCheckAppRunning
  !insertmacro customInstall
  \${If} \${isForceRun}
  \${AndIf} \${Silent}
    DetailPrint "$launchLink"
  \${EndIf}
SectionEnd
`)
    const uninstallerNsi = path.join(dir, 'uninstaller.nsi')
    writeFileSync(uninstallerNsi, `${commonHeader}
OutFile "${path.join(dir, 'uninst-gen.exe')}"
!insertmacro customUnWelcomePage
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_UNPAGE_FINISH
!insertmacro MUI_LANGUAGE "English"
!insertmacro MUI_LANGUAGE "SimpChinese"
!insertmacro customHeader
Function .onInit
  WriteUninstaller "${path.join(dir, 'uninst.exe')}"
  SetErrorLevel 0
  Quit
FunctionEnd
Section "Install"
SectionEnd
Section "un.install"
  !insertmacro customCheckAppRunning
  !insertmacro customUnInstall
SectionEnd
`)
    for (const [label, extra, file] of [
      ['installer', [], installerNsi],
      ['installer (HIDE_RUN_AFTER_FINISH)', ['-DHIDE_RUN_AFTER_FINISH'], installerNsi],
      ['uninstaller (BUILD_UNINSTALLER)', ['-DBUILD_UNINSTALLER'], uninstallerNsi],
    ]) {
      const r = spawnSync('makensis', ['-WX', '-INPUTCHARSET', 'UTF8', '-V2', ...extra, file], { cwd: dir, encoding: 'utf8' })
      assert.equal(r.status, 0, `${label}:\n${r.stdout}\n${r.stderr}`)
    }
  } finally { rmSync(dir, { recursive: true, force: true }) }
})
