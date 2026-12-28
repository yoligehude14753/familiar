// 更新判定（契约 OTA「更新判定」）：逐条跑 proto/vectors/ota-decide.json；再用假 Core 跑一遍「撤回」：
// 先发 build 12 下好，清单改回 11（不比本机新）后，下好的包删掉、install() 回 false。
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { copyFileSync, existsSync, mkdtempSync, readFileSync, readdirSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import * as path from 'node:path'
import { test } from 'node:test'
import {
  AUTO_GAP_MS, DOWNLOAD_SITES, PACKAGE_SUFFIXES, UPDATE_OFF, Updater, decideUpdate, installLinuxPackage, manifestUrl,
  newerManifest, packageFile, replaceFileAtomic, updateBases, updateOff, updatePlatform,
} from '../dist/update.js'

const vectors = JSON.parse(readFileSync(new URL('../../proto/vectors/ota-decide.json', import.meta.url), 'utf8'))

for (const c of vectors.cases) {
  test(`ota-decide: ${c.name}`, () => {
    const got = decideUpdate(c.input.manifest_build, c.input.current_build, c.input.ready_build)
    assert.deepEqual({ next: got.next, keep_ready: got.keepReady }, c.expect)
  })
}

test('rollback_drops_ready: manifest rolled back to a build not newer than ours deletes the downloaded package', async () => {
  const bytes = Buffer.from('installer 12')
  const state = { build: 12 }
  const fetch = async (url) => {
    if (url.includes('/manifest')) {
      return new Response(JSON.stringify({ version: `0.5.${state.build}+${state.build}`, build: state.build, url: `/v1/app/windows-zh-${state.build}.exe`,
        sha256: createHash('sha256').update(bytes).digest('hex'), size: bytes.length }))
    }
    return new Response(bytes)
  }
  const u = new Updater({ dir: mkdtempSync(path.join(tmpdir(), 'familiar-upd-')), build: 11, locale: 'zh', fetch })
  assert.equal((await u.check('https://e/')).state, 'ready')
  const file = u.ready.file
  assert.ok(existsSync(file))
  state.build = 11
  assert.equal((await u.check('https://e/')).state, 'latest')
  assert.equal(u.ready, null)
  assert.equal(existsSync(file), false)
  assert.equal(await u.install(() => { throw new Error('should not launch') }), false)
})

// ---- BUG-28：绝对 https:// 的 R2 / 对象存储直链放行，明文 http:// 不收 ----
test('manifest url: an absolute https direct link (R2 / object storage) is a package, http:// plaintext is never', () => {
  const sha = 'a'.repeat(64)
  const base = { version: '0.5.0+600', build: 600, sha256: sha, size: 42 }
  const r2 = `https://ota.example-r2.dev/windows-zh/Familiar-Setup-600.exe`
  assert.equal(newerManifest({ ...base, url: r2 }, 599).url, r2, 'R2 直链')
  assert.equal(newerManifest({ ...base, url: `https://ota.example-r2.dev/windows-zh/Familiar-Setup-600.exe?sign=abc` }, 599).url.includes('sign=abc'), true)
  assert.equal(newerManifest({ ...base, url: 'http://ota.example/windows-zh.exe' }, 599), null, '明文链接不收：sha256 也保护不了它')
  assert.equal(newerManifest({ ...base, url: 'https://ota.example/windows-zh.zip' }, 599), null, '不是安装包后缀')
  assert.equal(newerManifest({ ...base, url: '/v1/app/i/0123456789abcdef/windows-zh.exe' }, 599).url, '/v1/app/i/0123456789abcdef/windows-zh.exe', '入口下的相对路径照旧')
})

// ---- D4：Linux AppImage 与 .deb 是两条独立通道（linux / linux-deb），Windows 只认 .exe ----
test('packages are per platform: Windows .exe, AppImage .AppImage, deb .deb; each asks its own platform', () => {
  assert.deepEqual(PACKAGE_SUFFIXES.win32, ['.exe'])
  assert.deepEqual([...PACKAGE_SUFFIXES.linux], ['.AppImage'])
  assert.deepEqual([...PACKAGE_SUFFIXES['linux-deb']], ['.deb'])
  assert.equal(updatePlatform('linux', '/home/u/Applications/Familiar.AppImage'), 'linux')
  assert.equal(updatePlatform('linux'), 'linux-deb', 'deb 安装（没有 APPIMAGE）问 linux-deb 通道')
  assert.equal(updatePlatform('linux', ''), 'linux-deb')
  assert.equal(updatePlatform('darwin'), 'win32')
  assert.equal(manifestUrl('https://e.example/', 'zh', 'linux'), 'https://e.example/v1/app/manifest?platform=linux&channel=zh')
  assert.equal(manifestUrl('https://e.example/', 'zh', 'linux-deb'), 'https://e.example/v1/app/manifest?platform=linux-deb&channel=zh')
  assert.equal(manifestUrl('https://e.example/', 'zh', 'win32'), 'https://e.example/v1/app/manifest?platform=windows&channel=zh', 'Windows 通道的名字仍是 windows（契约与 ota-manifest.json 的键）')
  const sha = 'b'.repeat(64)
  const appimage = { version: '0.5.0+600', build: 600, url: 'https://ota.example/Familiar-600.AppImage', sha256: sha, size: 7 }
  const deb = { ...appimage, url: 'https://ota.example/Familiar-600.deb' }
  assert.equal(newerManifest(appimage, 599, 'linux').url, appimage.url)
  assert.equal(newerManifest(appimage, 599, 'linux-deb'), null, '.deb 通道不收 AppImage')
  assert.equal(newerManifest(appimage, 599, 'win32'), null, 'Windows 包不装 Linux 的 AppImage')
  assert.equal(newerManifest({ ...deb, url: 'https://ota.example/familiar_0.5.0_amd64.deb' }, 599, 'linux-deb').url.endsWith('.deb'), true)
  assert.equal(newerManifest(deb, 599, 'linux'), null, 'AppImage 通道不收 .deb')
  assert.equal(newerManifest(deb, 599, 'win32'), null)
  // 下到更新目录里的名字按平台分：Windows 的前缀不能再变（main.ts 靠 Familiar-Setup-<build>.exe 认自己的安装程序）
  assert.equal(packageFile(appimage, 'linux'), 'Familiar-600.AppImage')
  assert.equal(packageFile(deb, 'linux-deb'), 'Familiar-600.deb')
  assert.equal(packageFile({ ...appimage, url: 'https://ota.example/Familiar-Setup-600.exe' }, 'win32'), 'Familiar-Setup-600.exe')
})

test('linux updater downloads the AppImage, verifies it and reports ready; nothing Windows-shaped leaks in', async () => {
  const body = Buffer.from('fake appimage bytes')
  const sha = createHash('sha256').update(body).digest('hex')
  const asked = []
  const fetch = async (url) => {
    asked.push(url)
    return url.includes('/manifest')
      ? new Response(JSON.stringify({ version: '0.5.0+600', build: 600, url: 'https://ota.example/Familiar-600.AppImage', sha256: sha, size: body.length }))
      : new Response(body)
  }
  const dir = mkdtempSync(path.join(tmpdir(), 'familiar-upd-linux-'))
  const u = new Updater({ dir, build: 599, locale: 'zh', platform: 'linux', fetch })
  assert.deepEqual(await u.check('https://e.example/'), { state: 'ready', version: '0.5.0' })
  assert.equal(asked[0], 'https://e.example/v1/app/manifest?platform=linux&channel=zh')
  assert.deepEqual(readdirSync(dir), ['Familiar-600.AppImage'])
  assert.deepEqual(readFileSync(u.ready.file), body)
  // 装上以后：下好的包清掉、状态回「已是最新」
  assert.deepEqual(readdirSync(dir), ['Familiar-600.AppImage'])
  assert.equal(u.installed('0.5.0').state, 'latest')
  assert.equal(u.ready, null)
  assert.deepEqual(readdirSync(dir), [])
})

test('linux-deb updater asks platform=linux-deb, downloads the .deb and rejects an AppImage manifest', async () => {
  const body = Buffer.from('fake deb bytes')
  const sha = createHash('sha256').update(body).digest('hex')
  const asked = []
  const fetch = async (url) => {
    asked.push(url)
    return url.includes('/manifest')
      ? new Response(JSON.stringify({ version: '0.5.0+600', build: 600, url: 'https://ota.example/Familiar-600.deb', sha256: sha, size: body.length }))
      : new Response(body)
  }
  const dir = mkdtempSync(path.join(tmpdir(), 'familiar-upd-deb-'))
  const u = new Updater({ dir, build: 599, locale: 'zh', platform: 'linux-deb', fetch })
  assert.deepEqual(await u.check('https://e.example/'), { state: 'ready', version: '0.5.0' })
  assert.equal(asked[0], 'https://e.example/v1/app/manifest?platform=linux-deb&channel=zh')
  assert.deepEqual(readdirSync(dir), ['Familiar-600.deb'])
  assert.deepEqual(readFileSync(u.ready.file), body)
  // AppImage 的清单不能喂给 .deb 通道
  const wrong = new Updater({
    dir: mkdtempSync(path.join(tmpdir(), 'familiar-upd-deb-wrong-')), build: 599, locale: 'zh', platform: 'linux-deb',
    fetch: async (url) => url.includes('/manifest')
      ? new Response(JSON.stringify({ version: '0.5.0+600', build: 600, url: 'https://ota.example/Familiar-600.AppImage', sha256: sha, size: body.length }))
      : new Response(body),
  })
  assert.deepEqual(await wrong.check('https://e.example/'), { state: 'latest' })
})

test('installLinuxPackage: an AppImage replaces itself atomically, a .deb goes to the system installer', () => {
  const calls = []
  const o = { appImage: '/home/u/Applications/Familiar.AppImage', replace: (f, t) => calls.push(['replace', f, t]), open: (f) => calls.push(['open', f]) }
  assert.equal(installLinuxPackage('/tmp/upd/Familiar-600.AppImage', o), 'replaced')
  assert.deepEqual(calls, [['replace', '/tmp/upd/Familiar-600.AppImage', '/home/u/Applications/Familiar.AppImage']])
  calls.length = 0
  assert.equal(installLinuxPackage('/tmp/upd/Familiar-600.deb', o), 'opened')
  assert.deepEqual(calls, [['open', '/tmp/upd/Familiar-600.deb']])
  calls.length = 0
  assert.equal(installLinuxPackage('/tmp/upd/Familiar-600.AppImage', { open: (f) => calls.push(['open', f]) }), 'opened', '不是从 AppImage 起的（deb 安装 / 开发态）：没得替换，交给系统')
  assert.deepEqual(calls, [['open', '/tmp/upd/Familiar-600.AppImage']])
  // 真的替换：同目录写完再 rename，目标内容变成新的，临时文件不留下
  const dir = mkdtempSync(path.join(tmpdir(), 'familiar-swap-'))
  const from = path.join(dir, 'new.AppImage'), to = path.join(dir, 'Familiar.AppImage')
  writeFileSync(from, 'v600')
  writeFileSync(to, 'v599')
  replaceFileAtomic(from, to)
  assert.equal(readFileSync(to, 'utf8'), 'v600')
  assert.equal(existsSync(`${to}.new`), false)
})

// ---- 契约「更新通道关掉」：PAM_UPDATE_SITES=off ----
test('off: a package that does not check for updates asks nobody and reports off', async () => {
  assert.equal(UPDATE_OFF, 'off')
  for (const v of ['off', ' OFF ', 'Off']) assert.equal(updateOff(v), true, String(v))
  for (const v of [undefined, '', 'offf', 'https://e.example/']) assert.equal(updateOff(v), false, String(v))
  assert.deepEqual(updateBases('https://relay.example/', 'http://127.0.0.1:18820', [UPDATE_OFF]), [UPDATE_OFF])
  let asked = 0
  const u = new Updater({ dir: mkdtempSync(path.join(tmpdir(), 'familiar-upd-off-')), build: 599, locale: 'zh', fetch: async () => { asked++; return new Response('{}') } })
  // 配置关掉的更新是「没有更新服务」里的一种，原因码 disabled（关于页据此说「自动更新已关闭」，不给「重试」）
  assert.deepEqual(await u.check([UPDATE_OFF]), { state: 'off', reason: 'disabled' })
  assert.deepEqual(await u.check([UPDATE_OFF], false, true), { state: 'off', reason: 'disabled' })
  assert.equal(asked, 0, '一个地方都不问')
})

// ---- BUG-28 三态结论：「没有更新服务」既不是「已是最新」也不是「检查失败」（settings-structure §6.3） ----
/** 更新目录：一个用例一个，互不干扰 */
const updDir = () => mkdtempSync(path.join(tmpdir(), 'familiar-upd-'))
/** Core 的 /v1/app/manifest 明说「这个安装没有更新服务」时的回答：404 + error.code = no_update_service（reason 可缺） */
const noService = (reason) => new Response(JSON.stringify({ error: reason ? { code: 'no_update_service', reason } : { code: 'no_update_service' } }), { status: 404 })
const manifest = (build, sha, size) => new Response(JSON.stringify({ version: `0.5.0+${build}`, build, url: `/v1/app/windows-zh-${build}.exe`, sha256: sha, size }))

// 本机 build 读不到（自编译 / 开发目录直跑）：off + dev_build，而且一个站点都不问 —— 不能说成「已是最新」
test('no update service: a build we cannot read is off+dev_build, and nobody is asked', async () => {
  for (const build of [0, -1]) {
    const asked = []
    const seen = []
    const u = new Updater({ dir: updDir(), build, locale: 'zh', onChange: (s) => seen.push(s.state),
      // 站点其实答得上来（600 > 任何正数）：build <= 0 时也不能因为「问到了」就往下走
      fetch: async (url) => { asked.push(url); return manifest(600, 'a'.repeat(64), 11) } })
    const st = await u.check(['https://ota.example/'])
    assert.deepEqual(st, { state: 'off', reason: 'dev_build' }, `build=${build}`)
    assert.notEqual(st.state, 'latest', '读不到自己的 build 不等于「已是最新」')
    assert.notEqual(st.state, 'failed', '也不是「检查失败」')
    assert.equal(asked.length, 0, '一个站点都不问')
    assert.deepEqual(seen, ['off'], '不先说「正在检查」，状态一次落定')
    assert.deepEqual(u.status, { state: 'off', reason: 'dev_build' })
    assert.equal(u.ready, null)
  }
})

// 一个能问的地方都没有：off + no_channel（不是连不上导致的 failed）
test('no update service: no probe-able site at all is off+no_channel, not failed', async () => {
  assert.deepEqual(updateBases(null, 'http://127.0.0.1:18820', []), [], '没有入口、站点也没配：一个候选都没有')
  assert.deepEqual(updateBases('familiar://first-open', 'http://127.0.0.1:18820', []), [], '入口不是 http(s)（分流页）：也没得问')
  const asked = []
  const seen = []
  const u = new Updater({ dir: updDir(), build: 599, locale: 'zh', onChange: (s) => seen.push(s.state),
    fetch: async (url) => { asked.push(url); throw new Error('不该问') } })
  assert.deepEqual(await u.check([]), { state: 'off', reason: 'no_channel' }, '空站点表')
  assert.deepEqual(await u.check(updateBases(null, 'http://127.0.0.1:18820', [])), { state: 'off', reason: 'no_channel' }, 'updateBases 给的空候选')
  assert.deepEqual(await u.check(['familiar://first-open', '']), { state: 'off', reason: 'no_channel' }, '条目写错 / 空串同样没有可问的地方')
  assert.equal(asked.length, 0)
  assert.ok(!seen.includes('latest'), '不能说成「已是最新」')
  assert.ok(!seen.includes('failed'), '也不能说成「检查失败」')
})

// 404 + no_update_service：把 Core 给的原因码原样交给页面（关于页照它说「自编译 / 没配站点 / 关掉了」）
test('no update service: a 404 no_update_service becomes off with Core\'s reason verbatim', async () => {
  for (const reason of ['dev_build', 'no_channel', 'disabled', 'gov_no_site']) {
    const seen = []
    const u = new Updater({ dir: updDir(), build: 599, locale: 'zh', onChange: (s) => seen.push(s.state), fetch: async () => noService(reason) })
    assert.deepEqual(await u.check(['https://ota.example/']), { state: 'off', reason }, reason)
    assert.ok(!seen.includes('latest'), `${reason}: 不能报「已是最新」`)
    assert.ok(!seen.includes('failed'), `${reason}: 也不能报「检查失败」`)
  }
  // Core 没写 reason：不能退化成「已是最新」，按「没配更新站点」说
  const u = new Updater({ dir: updDir(), build: 599, locale: 'zh', fetch: async () => noService(null) })
  assert.deepEqual(await u.check(['https://ota.example/']), { state: 'off', reason: 'no_channel' })
})

// 多个候选各说各的：收到过 no_update_service 就算「没有更新服务」，原因码以最后收到的那条为准；中间的纯 404 不影响
test('no update service: candidates that disagree still end in off, pure 404s in between do not veto it', async () => {
  const fetchFor = (answer) => async (url) => answer(url.startsWith('https://ota.example/') ? 1 : url.startsWith('https://mirror.example/') ? 2 : 3)
  const u1 = new Updater({ dir: updDir(), build: 599, locale: 'zh', fetch: fetchFor((n) => n === 1 ? noService('dev_build') : new Response('{}', { status: 404 })) })
  assert.deepEqual(await u1.check(['https://ota.example/', 'https://mirror.example/']), { state: 'off', reason: 'dev_build' }, '后面那条纯 404 不能把它掰回 failed')
  const u2 = new Updater({ dir: updDir(), build: 599, locale: 'zh', fetch: fetchFor((n) => n === 1 ? new Response('{}', { status: 404 }) : n === 2 ? noService('disabled') : noService('no_channel')) })
  assert.deepEqual(await u2.check(['https://ota.example/', 'https://mirror.example/', 'https://dl.example/']), { state: 'off', reason: 'no_channel' }, '以最后收到的原因为准')
})

// 纯 404（正文不是这个码：网关错误页 / 中间设备 / 老 Core）：只是这家没发本渠道，问下一个；问到最后没有就重下 → ready
test('a plain 404 only means "this site has not published our channel": the next candidate decides', async () => {
  const bytes = Buffer.from('installer 600')
  const sha = createHash('sha256').update(bytes).digest('hex')
  const asked = []
  const seen = []
  const fetch = async (url) => {
    asked.push(url)
    if (url.startsWith('https://ota.example/')) return new Response('{}', { status: 404 })
    if (url.startsWith('https://mirror.example/')) return new Response('<html><body>404 Not Found</body></html>', { status: 404 })
    return url.includes('/manifest') ? manifest(600, sha, bytes.length) : new Response(bytes)
  }
  const dir = updDir()
  const u = new Updater({ dir, build: 599, locale: 'zh', fetch, onChange: (s) => seen.push(s.state) })
  assert.deepEqual(await u.check(['https://ota.example/', 'https://mirror.example/', 'https://dl.example/']), { state: 'ready', version: '0.5.0' })
  assert.deepEqual(asked.filter((u) => u.includes('/manifest')), [
    'https://ota.example/v1/app/manifest?platform=windows&channel=zh',
    'https://mirror.example/v1/app/manifest?platform=windows&channel=zh',
    'https://dl.example/v1/app/manifest?platform=windows&channel=zh',
  ], '按顺序一个一个问，纯 404 跳过')
  assert.equal(asked.at(-1), 'https://dl.example/v1/app/windows-zh-600.exe', '包从最后答上来的那家下')
  assert.equal(seen.filter((s) => s === 'checking').length, 3)
  assert.deepEqual(seen.slice(-2), ['downloading', 'ready'], '落到下载 → 就绪，不是 off / latest')
  assert.ok(!seen.includes('off'))
  assert.deepEqual(readdirSync(dir), ['Familiar-Setup-600.exe'])
  // 只有纯 404、后面没得问：是「检查失败，点击重试」，不是「没有更新服务」
  const only = new Updater({ dir: updDir(), build: 599, locale: 'zh', fetch: async () => new Response('{}', { status: 404 }) })
  const failed = await only.check(['https://ota.example/'])
  assert.deepEqual(failed, { state: 'failed' })
  assert.equal(failed.reason, undefined, '没有 no_update_service 就不该带 reason（关于页给的是「检查失败，点击重试」）')
})

// 手上已经下好的包比「没有更新服务」优先：换了个网络 / 站点临时 404 不该把能装的版本丢掉
test('no update service never eats a downloaded build: an existing ready package still wins', async () => {
  const bytes = Buffer.from('installer 600')
  const sha = createHash('sha256').update(bytes).digest('hex')
  let answer = (url) => url.includes('/manifest') ? manifest(600, sha, bytes.length) : new Response(bytes)
  const dir = updDir()
  const u = new Updater({ dir, build: 599, locale: 'zh', fetch: async (url) => answer(url) })
  assert.deepEqual(await u.check(['https://ota.example/']), { state: 'ready', version: '0.5.0' })
  const file = u.ready.file
  answer = async () => noService('dev_build')
  assert.deepEqual(await u.check(['https://ota.example/']), { state: 'ready', version: '0.5.0' })
  assert.equal(existsSync(file), true, '下好的包还在，照样能装')
})

// ---- F1：「配置关闭 / 没有可问的站点」两条早返回路径不能把手上已下好的包吃掉（about 页说 off、托盘却挂着「重启更新」） ----
/** 已经下好一版（build 600，本机 599）的 Updater：这两条路上都看得见「手上的包」 */
const withReady = async () => {
  const bytes = Buffer.from('installer 600')
  const sha = createHash('sha256').update(bytes).digest('hex')
  const fetch = async (url) => url.includes('/manifest') ? manifest(600, sha, bytes.length) : new Response(bytes)
  const seen = []
  const u = new Updater({ dir: updDir(), build: 599, locale: 'zh', fetch, onChange: (s) => seen.push(s.state) })
  assert.deepEqual(await u.check(['https://ota.example/']), { state: 'ready', version: '0.5.0' })
  assert.ok(existsSync(u.ready.file))
  return { u, seen }
}

test('off: a build with nobody to ask keeps the package we already downloaded (ready, not off+no_channel)', async () => {
  const { u, seen } = await withReady()
  const file = u.ready.file
  assert.deepEqual(await u.check([]), { state: 'ready', version: '0.5.0' }, '空站点表也不能把手上那版换掉')
  assert.deepEqual(await u.check(updateBases(null, 'http://127.0.0.1:18820', [])), { state: 'ready', version: '0.5.0' }, '分流页 / 没有入口')
  assert.equal(existsSync(file), true, '下好的包还在，照样能装')
  assert.equal(u.ready.build, 600)
  assert.deepEqual(u.status, { state: 'ready', version: '0.5.0' }, '关于页给安装按钮，而不是「不提供自动更新」')
  assert.ok(!seen.includes('off'), `onChange 里不该出现 off：${JSON.stringify(seen)}`)
})

test('off: the config turning updates off keeps the package we already downloaded (ready, not off+disabled)', async () => {
  const { u, seen } = await withReady()
  const file = u.ready.file
  assert.deepEqual(await u.check([UPDATE_OFF]), { state: 'ready', version: '0.5.0' })
  assert.deepEqual(await u.check([UPDATE_OFF], false, true), { state: 'ready', version: '0.5.0' }, '后台那一次同样不吃掉')
  assert.equal(existsSync(file), true)
  assert.equal(u.ready.build, 600)
  assert.ok(!seen.includes('off'), `onChange 里不该出现 off：${JSON.stringify(seen)}`)
  // 没有下好的包时这两条路照旧是 off（既有口径不放宽）
  const bare = new Updater({ dir: updDir(), build: 599, locale: 'zh', fetch: async () => { throw new Error('不该问') } })
  assert.deepEqual(await bare.check([UPDATE_OFF]), { state: 'off', reason: 'disabled' })
  assert.deepEqual(await bare.check([]), { state: 'off', reason: 'no_channel' })
})

// ---- F2：auto 的顺序 —— 后台那一次「没答上来」不许改写关于页（这行必须在 offReason 之前） ----
test('auto: a background check that hits no_update_service keeps the about page', async () => {
  const asked = []
  const seen = []
  let answer = () => manifest(599, 'a'.repeat(64), 1) // 不比本机新：正常检查收敛到 latest
  const u = new Updater({ dir: updDir(), build: 599, locale: 'zh', onChange: (s) => seen.push(s.state),
    fetch: async (url) => { asked.push(url); return answer(url) } })
  assert.deepEqual(await u.check(['https://ota.example/'], false, false, 0), { state: 'latest' })
  answer = () => noService('dev_build')
  assert.deepEqual(await u.check(['https://ota.example/'], false, true, AUTO_GAP_MS), { state: 'latest' }, '后台那一次不通：关于页照旧')
  assert.equal(asked.filter((x) => x.includes('/manifest')).length, 2, '第二次真的问了（不是被 AUTO_GAP_MS 挡掉）')
  assert.deepEqual(u.status, { state: 'latest' }, 'updater.status 也没被写成 off')
  assert.ok(!seen.includes('off'), `onChange 里不该出现 off：${JSON.stringify(seen)}`)
})

// ---- F3：auto 下 no_channel / disabled 照旧改写状态（本项目的口径，有意为之） ----
test('auto: nothing to ask (no_channel) and the config off (disabled) do rewrite the about page on purpose', async () => {
  const latestOnce = async () => {
    const seen = []
    const u = new Updater({ dir: updDir(), build: 599, locale: 'zh', onChange: (s) => seen.push(s.state), fetch: async () => manifest(599, 'a'.repeat(64), 1) })
    assert.deepEqual(await u.check(['https://ota.example/'], false, false, 0), { state: 'latest' })
    return { u, seen }
  }
  const { u, seen } = await latestOnce()
  assert.deepEqual(await u.check([], false, true, AUTO_GAP_MS), { state: 'off', reason: 'no_channel' }, '治理档 / 分流页首屏：不提供自动更新')
  assert.deepEqual(u.status, { state: 'off', reason: 'no_channel' })
  assert.deepEqual(seen.slice(-1), ['off'], '不是停在「检查更新」/「已是最新」')
  const cfg = await latestOnce()
  assert.deepEqual(await cfg.u.check([UPDATE_OFF], false, true, AUTO_GAP_MS), { state: 'off', reason: 'disabled' }, '配置关掉：自动更新已关闭')
  assert.deepEqual(cfg.u.status, { state: 'off', reason: 'disabled' })
})

// ---- F4：404 的正文读不出来不是 no_update_service，是「这一路没答上来」→ failed（且留痕） ----
test('no update service: a 404 whose body cannot be read ends in failed, and the url is logged', async () => {
  const torn = () => ({ status: 404, ok: false, text: async () => { throw new Error('body torn by middlebox') } })
  const warns = []
  const orig = console.warn
  console.warn = (...a) => warns.push(a)
  try {
    const u = new Updater({ dir: updDir(), build: 599, locale: 'zh', fetch: async () => torn() })
    const st = await u.check(['https://ota.example/'])
    assert.deepEqual(st, { state: 'failed' }, '正文读失败不算 no_update_service')
    assert.equal(st.reason, undefined, '不是 off，也没有原因码（关于页说「检查失败，点击重试」）')
  } finally { console.warn = orig }
  assert.equal(warns.length, 1, '留一条痕迹，不静默吞掉')
  assert.match(String(warns[0][0]), /404/, '是 404 正文那一路的 warn，不是「连不上」')
  assert.equal(warns[0][1], 'https://ota.example/v1/app/manifest?platform=windows&channel=zh', '带上问的是哪个地址')
  assert.match(String(warns[0][2]), /body torn/)
})

test('download sites: no hardcoded mirror host left in the updater (BUG-28), the default list is the config one', () => {
  assert.deepEqual(updateBases('http://127.0.0.1:18820', 'http://127.0.0.1:18820'), DOWNLOAD_SITES)
  const src = readFileSync(new URL('../src/update.ts', import.meta.url), 'utf8')
  assert.doesNotMatch(src, /sslip\.io/, '更新器里不再写死备用站域名')
  assert.doesNotMatch(src, /MIRROR_RE/, '旧 MIRROR_RE 已删')
  for (const u of DOWNLOAD_SITES) assert.match(u, /^https:\/\/[^/]+\/$/, u)
})

test('relay entries are filtered out of update sources and never asked for /v1/app/manifest', async () => {
  const solo = 'http://127.0.0.1:18820'
  const relay = 'https://relay.example/h/ovfhx4r6tihnqhrg/'
  assert.equal(manifestUrl(relay, 'zh'), null)
  assert.equal(manifestUrl('https://relay.example/h/ovfhx4r6tihnqhrg', 'en'), null)
  assert.deepEqual(updateBases(relay, solo), DOWNLOAD_SITES)
  assert.deepEqual(updateBases(relay, solo, [relay, 'https://ota.example/']), ['https://ota.example/'])
  assert.deepEqual(updateBases(relay, solo, [UPDATE_OFF]), [UPDATE_OFF])
  const asked = []
  const u = new Updater({ dir: updDir(), build: 599, locale: 'zh', fetch: async (url) => { asked.push(url); return new Response('{}') } })
  assert.deepEqual(await u.check(updateBases(relay, solo, [])), { state: 'off', reason: 'no_channel' })
  assert.deepEqual(asked, [], 'relay URL never gets a manifest request')
})
