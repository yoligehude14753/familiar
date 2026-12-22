// npx @yoliyoli/familiar install：参数转发、安装脚本 sha 校验（对不上拒绝执行）、失败分类、Mac / Windows 安装包校验。假站点只听 127.0.0.1，安装脚本是测试里写的小脚本。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { existsSync, readFileSync, symlinkSync, writeFileSync, mkdirSync, chmodSync } from 'node:fs'
import * as nodePath from 'node:path'
import { classifyFailure, getInstallScript, installArgs, installCommand, installScriptSource, pinnedShas, sha256 } from '../lib/install.mjs'
import { dataFile } from '../lib/manifest.mjs'
import { fakeServer, sandbox, localFetch } from './helpers.mjs'
import { t } from '../lib/i18n.mjs'


function linuxBox() {
  const sb = sandbox('linux')
  symlinkSync('/bin/bash', nodePath.join(sb.bin, 'bash'))
  return sb
}
const FAKE_SCRIPT = (marker) => `#!/bin/bash\necho "ARGS:$*" > "${marker}"\necho "RELAY:\${PAM_RELAY_URL:-}" >> "${marker}"\necho "Core 已就绪。"\nexit \${FAKE_EXIT:-0}\n`

test('参数转发：--fresh --no-qr 原样给安装脚本；PAM_RELAY_URL 传下去；脚本经 sha 校验后在临时目录里跑，跑完删掉', async () => {
  const sb = linuxBox()
  const marker = sb.path('marker.txt')
  const script = Buffer.from(FAKE_SCRIPT(marker))
  const site = await fakeServer((req) => (req.url === '/install' ? { status: 200, raw: script, headers: { 'content-type': 'text/plain' } } : undefined))
  try {
    const ctx = sb.ctx({ fetch: localFetch, env: { PAM_SITE_URL: site.url, PAM_RELAY_URL: 'https://my-relay.example' } })
    const code = await installCommand(ctx, { fresh: true, noQr: true, passthrough: ['--node-id', 'own-x'], pins: [sha256(script)] })
    assert.equal(code, 0)
    const m = readFileSync(marker, 'utf8')
    assert.match(m, /ARGS:--fresh --no-qr --node-id own-x/)
    assert.match(m, /RELAY:https:\/\/my-relay\.example/)
    assert.match(ctx.captured.out.join('\n'), /安装脚本校验通过/)
    assert.equal(sb.log().length, 0)
  } finally { await site.close() }
})

test('脚本 sha 校验失败：拒绝执行（脚本一行都没跑），退出码 3', async () => {
  const sb = linuxBox()
  const marker = sb.path('marker.txt')
  const site = await fakeServer(() => ({ status: 200, raw: FAKE_SCRIPT(marker), headers: { 'content-type': 'text/plain' } }))
  try {
    const ctx = sb.ctx({ fetch: localFetch, env: { PAM_SITE_URL: site.url } })
    const code = await installCommand(ctx, { pins: [sha256('some other script')] })
    assert.equal(code, 3)
    assert.equal(existsSync(marker), false)
    assert.match(ctx.captured.err.join('\n'), /校验没通过.*已拒绝运行/)
  } finally { await site.close() }
})

test('站点连不上：用随包带的同一份脚本（同样校验）；随包那份对不上也拒绝', async () => {
  const sb = linuxBox()
  const marker = sb.path('marker.txt')
  const bundled = sb.write(sb.path('bundled.sh'), FAKE_SCRIPT(marker), 0o755)
  const ctx = sb.ctx({ env: { PAM_SITE_URL: 'http://127.0.0.1:9' } })
  const ok = await getInstallScript(ctx, [sha256(readFileSync(bundled))], bundled)
  assert.equal(ok.toString(), readFileSync(bundled, 'utf8'))
  assert.match(ctx.captured.out.join('\n'), /连不上/)
  await assert.rejects(getInstallScript(sb.ctx({ env: { PAM_SITE_URL: 'http://127.0.0.1:9' } }), ['0'.repeat(64)], bundled), /校验没通过/)
})

test('随包的安装脚本和它的 sha 对得上（改了 core/scripts/install_core.sh 要跑 node cli/scripts/sync-data.mjs）', () => {
  const pins = pinnedShas()
  assert.equal(pins.length >= 1, true)
  assert.ok(pins.includes(sha256(readFileSync(dataFile('install_core.sh')))))
})

test('安装失败：沿用脚本的 STEP:fail 原因，分类给下一步', async () => {
  const sb = linuxBox()
  const script = Buffer.from('#!/bin/bash\necho "STEP:fail:download:拿不到 Core 安装包。网络恢复后点重试"\nexit 1\n')
  const site = await fakeServer(() => ({ status: 200, raw: script }))
  try {
    const ctx = sb.ctx({ fetch: localFetch, env: { PAM_SITE_URL: site.url } })
    const code = await installCommand(ctx, { pins: [sha256(script)] })
    assert.equal(code, 1)
    const err = ctx.captured.err.join('\n')
    assert.match(err, /安装没有完成：拿不到 Core 安装包/)
    assert.ok(err.includes(t('zh', 'i.fail.cat.network')), '失败分类的下一步来自文字表，不手抄命令：' + err)
  } finally { await site.close() }
  assert.equal(classifyFailure('磁盘空间不足'), 'disk')
  assert.equal(classifyFailure('没法让 Core 在你断开 ssh 后继续运行（loginctl enable-linger 没成功）'), 'permission')
  assert.equal(classifyFailure('随便什么'), 'other')
})

test('英文系统：输出用英文', async () => {
  const sb = linuxBox()
  const script = Buffer.from('#!/bin/bash\necho "STEP:fail:preflight:out of disk space"\nexit 1\n')
  const site = await fakeServer(() => ({ status: 200, raw: script }))
  try {
    const ctx = sb.ctx({ fetch: localFetch, lang: 'en', env: { PAM_SITE_URL: site.url } })
    await installCommand(ctx, { pins: [sha256(script)] })
    assert.match(ctx.captured.err.join('\n'), /Install did not finish: out of disk space/)
    assert.match(ctx.captured.err.join('\n'), /Cause: not enough disk or memory/)
  } finally { await site.close() }
})

test('installArgs：--fresh --no-qr --relay-url 按顺序转发', () => {
  assert.deepEqual(installArgs({ fresh: true, noQr: true, relayUrl: 'https://r.example', passthrough: ['--join', 'J-abcd1234'] }), ['--fresh', '--no-qr', '--relay-url', 'https://r.example', '--join', 'J-abcd1234'])
  assert.deepEqual(installArgs({}), [])
})

test('installArgs：正式档身份追加成 --profile / --core-channel；开源档（open）和没身份时不追加', () => {
  assert.deepEqual(installArgs({ fresh: true, passthrough: ['--join', 'J-abcd1234'] }, { profile: 'official-cn', channel: 'official-cn' }),
    ['--fresh', '--join', 'J-abcd1234', '--profile', 'official-cn', '--core-channel', 'official-cn'])
  assert.deepEqual(installArgs({}, { profile: 'official-global', channel: '' }), ['--profile', 'official-global'])  // 渠道缺就只给 --profile
  assert.deepEqual(installArgs({ fresh: true }, { profile: 'open', channel: 'src' }), ['--fresh'])
  assert.deepEqual(installArgs({ fresh: true }, { profile: '', channel: '' }), ['--fresh'])
})

test('正式档：站点回 200 + 原样脚本 + 身份头 → 脚本 sha 对得上，--profile / --core-channel 交给安装脚本', async () => {
  const sb = linuxBox()
  const marker = sb.path('marker.txt')
  const script = Buffer.from(FAKE_SCRIPT(marker))
  const site = await fakeServer((req) => (req.url === '/install'
    ? { status: 200, raw: script, headers: { 'content-type': 'text/plain', 'x-familiar-profile': 'official-cn', 'x-familiar-core-channel': 'official-cn' } }
    : undefined))
  try {
    const ctx = sb.ctx({ fetch: localFetch, env: { PAM_SITE_URL: site.url } })
    const code = await installCommand(ctx, { pins: [sha256(script)] })
    assert.equal(code, 0)
    // Accept 头：要的是「原样字节 + 身份头」那份，不是注入过的普通脚本
    assert.equal(site.seen[0].headers.accept, 'application/vnd.familiar.pinned-installer')
    assert.match(readFileSync(marker, 'utf8'), /ARGS:.*--profile official-cn --core-channel official-cn/)
    assert.match(ctx.captured.out.join('\n'), /安装脚本校验通过/)
    assert.match(ctx.captured.out.join('\n'), /这是正式版（official-cn）/)
  } finally { await site.close() }
})

test('开源档：站点带头 X-Familiar-Profile: open → 不加任何正式档参数，行为与以前一致', async () => {
  const sb = linuxBox()
  const marker = sb.path('marker.txt')
  const script = Buffer.from(FAKE_SCRIPT(marker))
  const site = await fakeServer(() => ({ status: 200, raw: script, headers: { 'content-type': 'text/plain', 'x-familiar-profile': 'open', 'x-familiar-core-channel': 'src' } }))
  try {
    const ctx = sb.ctx({ fetch: localFetch, env: { PAM_SITE_URL: site.url } })
    assert.equal(await installCommand(ctx, { fresh: true, pins: [sha256(script)] }), 0)
    const m = readFileSync(marker, 'utf8')
    assert.match(m, /ARGS:--fresh\n/)
    assert.doesNotMatch(m, /--profile|--core-channel/)
    assert.doesNotMatch(ctx.captured.out.join('\n'), /这是正式版/)
  } finally { await site.close() }
})

test('installScriptSource：脚本字节和身份一起返回，随包那份没有身份', async () => {
  const sb = linuxBox()
  const marker = sb.path('marker.txt')
  const served = Buffer.from(FAKE_SCRIPT(marker))
  const site = await fakeServer(() => ({ status: 200, raw: served, headers: { 'x-familiar-profile': 'official-global', 'x-familiar-core-channel': 'official-global' } }))
  try {
    const got = await installScriptSource(sb.ctx({ fetch: localFetch, env: { PAM_SITE_URL: site.url } }), [sha256(served)])
    assert.equal(sha256(got.script), sha256(served))  // 字节原样：没被注入
    assert.deepEqual({ profile: got.profile, channel: got.channel }, { profile: 'official-global', channel: 'official-global' })
  } finally { await site.close() }
  const bundled = sb.write(sb.path('bundled.sh'), FAKE_SCRIPT(marker), 0o755)
  const off = sb.ctx({ env: { PAM_SITE_URL: 'http://127.0.0.1:9' } })
  const fb = await installScriptSource(off, [sha256(readFileSync(bundled))], bundled)
  assert.deepEqual({ profile: fb.profile, channel: fb.channel }, { profile: '', channel: '' })
})

test('站点 409（正式档要用安装包）：致命错误，绝不回退随包脚本（那一份会装成开源档），也不甩 HTTP 状态码', async () => {
  const sb = linuxBox()
  const marker = sb.path('marker.txt')
  const bundled = sb.write(sb.path('bundled.sh'), FAKE_SCRIPT(marker), 0o755)
  const site = await fakeServer(() => ({ status: 409, body: { error: { code: 'profile_required', message: '此配置档请使用 /install 的普通安装脚本或对应桌面安装包' } } }))
  try {
    const ctx = sb.ctx({ fetch: localFetch, env: { PAM_SITE_URL: site.url } })
    // 随包那份的 sha 也在白名单里：回退的话它会跑起来（所以 marker 不出现才证明没回退）
    const code = await installCommand(ctx, { pins: [sha256(readFileSync(bundled))], bundled })
    assert.equal(code, 1)
    assert.equal(existsSync(marker), false, '没有回退随包脚本')
    const err = ctx.captured.err.join('\n')
    assert.match(err, /下载同一配置档的桌面安装包/)
    assert.doesNotMatch(err, /HTTP 409/, '用户不该看到裸状态码')
    assert.doesNotMatch(ctx.captured.out.join('\n'), /连不上|用随包带的/, '没有走「换站点 / 用随包」那条路')
  } finally { await site.close() }
})

test('站点 409（正式版没有独立更新渠道）：说的是渠道缺失，英文系统用英文', async () => {
  const sb = linuxBox()
  const marker = sb.path('marker.txt')
  const bundled = sb.write(sb.path('bundled.sh'), FAKE_SCRIPT(marker), 0o755)
  const site = await fakeServer(() => ({ status: 409, body: { error: { code: 'update_channel_missing', message: '本安装包未配置独立 Core 更新渠道' } } }))
  try {
    const ctx = sb.ctx({ fetch: localFetch, lang: 'en', env: { PAM_SITE_URL: site.url } })
    assert.equal(await installCommand(ctx, { pins: [sha256(readFileSync(bundled))], bundled }), 1)
    assert.equal(existsSync(marker), false)
    assert.match(ctx.captured.err.join('\n'), /no separate update channel yet.*Download the matching installer/)
    assert.doesNotMatch(ctx.captured.err.join('\n'), /HTTP 409/)
  } finally { await site.close() }
})

test('5xx / 连不上只当这个站点不通：换下一份（随包脚本），不是致命错误', async () => {
  const sb = linuxBox()
  const marker = sb.path('marker.txt')
  const bundled = sb.write(sb.path('bundled.sh'), FAKE_SCRIPT(marker), 0o755)
  const site = await fakeServer(() => ({ status: 503, body: 'busy' }))
  try {
    const ctx = sb.ctx({ fetch: localFetch, env: { PAM_SITE_URL: site.url } })
    assert.equal(await installCommand(ctx, { pins: [sha256(readFileSync(bundled))], bundled }), 0)
    assert.match(readFileSync(marker, 'utf8'), /ARGS:\n/)  // 随包那份照旧跑，且没有正式档参数
    assert.match(ctx.captured.out.join('\n'), /连不上/)
  } finally { await site.close() }
})

test('Mac：安装包 sha 对不上 → 拒绝安装，什么都没放', async () => {
  const sb = sandbox('darwin')
  const zip = Buffer.from('not really a zip')
  const site = await fakeServer((req) => {
    if (req.url.startsWith('/v1/app/manifest')) return { status: 200, body: { version: '0.0.1', url: '/pkg/Familiar.zip', sha256: 'f'.repeat(64), size: zip.length } }
    if (req.url === '/pkg/Familiar.zip') return { status: 200, raw: zip }
  })
  try {
    sb.fake('ditto', 'exit 0')
    const ctx = sb.ctx({ fetch: localFetch, env: { PAM_SITE_URL: site.url, FAMILIAR_APP_DIR: sb.apps } })
    const code = await installCommand(ctx, {})
    assert.equal(code, 3)
    assert.match(ctx.captured.err.join('\n'), /安装包校验没通过，已拒绝安装/)
    assert.equal(sb.log().length, 0, '没调 ditto，没解压')
  } finally { await site.close() }
})

test('Mac：校验通过 → 放进应用目录 → 调包内 install-core（PAM_STANDALONE=1）→ 等就绪 → 包内 run-core pair（--no-qr 转发）', async () => {
  const sb = sandbox('darwin')
  symlinkSync('/bin/bash', nodePath.join(sb.bin, 'bash'))
  const zip = Buffer.from('zip-bytes')
  const health = await fakeServer((req) => (req.url === '/v1/health' ? { status: 200, body: { ok: true } } : undefined))
  const site = await fakeServer((req) => {
    if (req.url.startsWith('/v1/app/manifest')) return { status: 200, body: { version: '0.0.1', url: '/pkg/Familiar.zip', sha256: sha256(zip), size: zip.length } }
    if (req.url === '/pkg/Familiar.zip') return { status: 200, raw: zip }
  })
  try {
    // 假 ditto：解压 → 造出 App 目录和包内的 install-core / run-core；拷贝 → 把目录复制过去
    sb.fake('ditto', `if [ "$1" = "-x" ]; then d="$4"; mkdir -p "$d/Familiar.app/Contents/Resources/Core"
printf '#!/bin/bash\\necho "INSTALL standalone=$PAM_STANDALONE home=$PAM_LOCAL_HOME port=$PAM_PORT args=$*" >> "${sb.calls}"\\n' > "$d/Familiar.app/Contents/Resources/Core/install-core"
printf '#!/bin/bash\\necho "RUNCORE $*" >> "${sb.calls}"\\necho "familiar://join#abc"\\n' > "$d/Familiar.app/Contents/Resources/Core/run-core"
else mkdir -p "$2"; for f in "$1"/* "$1"/.[!.]*; do [ -e "$f" ] && /bin/cp -R "$f" "$2/"; done; fi; exit 0`)
    for (const n of ['cp', 'mkdir']) symlinkSync('/bin/' + n, nodePath.join(sb.bin, n))
    const ctx = sb.ctx({ fetch: localFetch, env: { PAM_SITE_URL: site.url, FAMILIAR_APP_DIR: sb.apps, FAMILIAR_LOCAL_PORT: String(health.port) } })
    const code = await installCommand(ctx, { noQr: true })
    const log = sb.log()
    assert.equal(code, 0, ctx.captured.err.join('\n'))
    assert.ok(existsSync(nodePath.join(sb.apps, 'Familiar.app/Contents/Resources/Core/install-core')))
    assert.ok(log.some((l) => /^INSTALL standalone=1 home=.*\.pam-solo port=\d+ args=--apply/.test(l)), log.join('\n'))
    assert.ok(log.some((l) => l === 'RUNCORE pair --no-qr'))
    assert.ok(log.findIndex((l) => l.startsWith('INSTALL')) < log.findIndex((l) => l.startsWith('RUNCORE')))
  } finally { await site.close(); await health.close() }
})

test('Windows：安装包 sha 对不上拒绝运行；对上则静默安装（/S）', async () => {
  const sb = sandbox('win32')
  const ok = Buffer.from(`#!/bin/bash\necho "SETUP $*" >> "${sb.calls}"\nexit 0\n`)
  for (const [good, want] of [[false, 3], [true, 0]]) {
    const site = await fakeServer((req) => {
      if (req.url.startsWith('/v1/app/manifest')) return { status: 200, body: { version: '0.0.1', url: '/pkg/Familiar-Setup.exe', sha256: good ? sha256(ok) : 'e'.repeat(64) } }
      if (req.url === '/pkg/Familiar-Setup.exe') return { status: 200, raw: ok }
    })
    try {
      const ctx = sb.ctx({ fetch: localFetch, env: { PAM_SITE_URL: site.url } })
      assert.equal(await installCommand(ctx, {}), want)
    } finally { await site.close() }
  }
  assert.deepEqual(sb.log(), ['SETUP /S'])
})

test('--fresh（Mac / Windows）：先清掉旧程序和后台服务，数据和登录信息保留', async () => {
  const sb = sandbox('darwin')
  sb.write(sb.path('.pam-solo/config.toml'), '[gateway]')
  sb.write(sb.path('Library/LaunchAgents/uk.yoliyoli.pam-solo.plist'), '<plist/>')
  // 真实 .app 的 Info.plist 一定有可执行名：卸载的 mac-app 守卫按它认「这是我们装的」（同 uninstall.test.mjs 的夹具）
  sb.write(nodePath.join(sb.apps, 'Familiar.app/Contents/Info.plist'), '<key>CFBundleIdentifier</key><string>dev.yoli.pam.mac</string><key>CFBundleExecutable</key><string>PamMac</string>')
  sb.fake('launchctl', 'exit 0'); sb.fake('lsregister', 'exit 0'); sb.fake('pgrep', 'exit 1'); sb.fake('lsof', 'exit 1')
  sb.fake('security', 'exit 44')
  const ctx = sb.ctx({ env: { PAM_SITE_URL: 'http://127.0.0.1:9', FAMILIAR_APP_DIR: sb.apps } })
  await installCommand(ctx, { fresh: true })  // 下载会失败（站点连不上），但清场已经做了
  assert.equal(existsSync(nodePath.join(sb.apps, 'Familiar.app')), false)
  assert.equal(existsSync(sb.path('Library/LaunchAgents/uk.yoliyoli.pam-solo.plist')), false)
  assert.equal(existsSync(sb.path('.pam-solo/config.toml')), true, '数据保留')
  assert.equal(sb.log().some((l) => /^security delete/.test(l)), false, '登录信息保留')
})
