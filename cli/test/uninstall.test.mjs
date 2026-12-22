// npx @yoliyoli/familiar uninstall：每个平台的清理顺序、幂等、--keep-data、--dry-run、一步失败继续、中继地址来源。全部在临时目录里，假命令只记录调用。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { chmodSync, copyFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, statSync, symlinkSync, writeFileSync } from 'node:fs'
import { spawn, spawnSync } from 'node:child_process'
import { tmpdir } from 'node:os'
import * as nodePath from 'node:path'
import { fileURLToPath } from 'node:url'
import { makeCtx } from '../lib/ctx.mjs'
import { parseUninstallString, runUninstall, safePath, uninstallCommand } from '../lib/uninstall.mjs'
import { loadManifest } from '../lib/manifest.mjs'
import { readFamiliarEnv, resolveRelayUrl, upsertFamiliarEnv } from '../lib/relay.mjs'
import { makeDataDir, sandbox } from './helpers.mjs'

const idx = (log, re) => log.findIndex((l) => re.test(l))
const byId = (results, id) => results.filter((r) => r.id === id)

function macBox() {
  const sb = sandbox('darwin')
  makeDataDir(sb, sb.path('.pam-solo'))
  sb.write(sb.path('Library/LaunchAgents/uk.yoliyoli.pam-solo.plist'), '<plist/>')
  sb.write(sb.path('Library/Application Support/Familiar/state.json'), '{}')
  sb.write(sb.path('Library/Caches/dev.yoli.pam.mac/c'), 'c')
  sb.write(sb.path('pam-backups/pam-host-20261114.tar.gz'), 'b')
  // 真实 .app 的 Info.plist 一定有可执行名，卸载守卫按它认「这是我们装的」（各档各变体共用同一个 PamMac）
  sb.write(nodePath.join(sb.apps, 'Familiar.app/Contents/Info.plist'), '<key>CFBundleIdentifier</key><string>dev.yoli.pam.mac</string><key>CFBundleExecutable</key><string>PamMac</string>')
  sb.write(nodePath.join(sb.apps, 'Other.app/Contents/Info.plist'), 'other')
  sb.write(nodePath.join(sb.tmp, 'pam_install.sh'), '#!/bin/bash')
  sb.fake('launchctl', 'case "$1" in print) exit 0;; *) exit 0;; esac')
  // security：前 2 次删除成功（钥匙串里有 2 条），之后「找不到」
  sb.fake('security', `n="${sb.root}/sec.n"; c=0; [ -f "$n" ] && read c < "$n"
if [ "$1" = delete-generic-password ] && [ "$c" -lt 2 ]; then echo $((c+1)) > "$n"; exit 0; fi; exit 44`)
  sb.fake('defaults', 'exit 0')
  sb.fake('tccutil', 'exit 0')
  sb.fake('lsregister', 'exit 0')
  sb.fake('pgrep', 'exit 1')
  return sb
}

test('Mac：顺序是 撤销分享 → 解除登记 → 停服务 → 登记 / 钥匙串 → 删数据 / 备份 / 应用；全部删掉', async () => {
  const sb = macBox()
  const ctx = sb.ctx()
  const { results, exitCode, plan } = await runUninstall(ctx, {})
  assert.equal(exitCode, 0)
  assert.ok(plan.indexOf('share-revoke') < plan.indexOf('relay-unclaim'))
  assert.ok(plan.indexOf('relay-unclaim') < plan.indexOf('mac-launchd'))
  assert.ok(plan.indexOf('mac-launchd') < plan.indexOf('data-dirs'))
  assert.ok(plan.indexOf('mac-keychain') < plan.indexOf('mac-app'))
  const log = sb.log()
  assert.ok(idx(log, /^launchctl bootout gui\/501\/uk\.yoliyoli\.pam-solo/) >= 0)
  assert.ok(idx(log, /^lsregister -u .*Familiar\.app/) >= 0)
  assert.equal(log.filter((l) => l.startsWith('security delete-generic-password -s dev.yoli.pam.refresh_token')).length >= 1, true)
  assert.ok(idx(log, /^defaults delete dev\.yoli\.pam\.mac$/) >= 0 && idx(log, /^tccutil reset All dev\.yoli\.pam\.mac/) >= 0)
  for (const gone of ['.pam-solo', 'pam-backups', 'Library/LaunchAgents/uk.yoliyoli.pam-solo.plist', 'Library/Application Support/Familiar', 'Library/Caches/dev.yoli.pam.mac']) assert.equal(existsSync(sb.path(gone)), false, gone)
  assert.equal(existsSync(nodePath.join(sb.apps, 'Familiar.app')), false)
  assert.equal(existsSync(nodePath.join(sb.tmp, 'pam_install.sh')), false)
  assert.equal(existsSync(nodePath.join(sb.apps, 'Other.app')), true, '不是 Familiar 的 .app 不动')
  assert.equal(byId(results, 'mac-keychain').filter((r) => r.status === 'removed').length >= 1, true)
})

test('幂等：再运行一次全是「没找到」，退出码 0，不报错', async () => {
  const sb = macBox()
  await runUninstall(sb.ctx(), {})
  for (const n of ['launchctl', 'defaults', 'tccutil']) sb.fake(n, 'exit 1')  // 第二次：系统里已经什么都没有了
  const again = sb.ctx()
  const { results, exitCode } = await runUninstall(again, {})
  assert.equal(exitCode, 0)
  assert.equal(results.filter((r) => r.status === 'failed').length, 0)
  assert.equal(results.filter((r) => r.status === 'removed').length, 0)
  assert.equal(results.filter((r) => r.status === 'absent').length > 5, true)
})

test('--keep-data：数据、冷备、钥匙串、登记都不动，服务照停、程序照删', async () => {
  const sb = macBox()
  const { results } = await runUninstall(sb.ctx(), { keepData: true })
  assert.equal(existsSync(sb.path('.pam-solo/pam.db')), true)
  assert.equal(existsSync(sb.path('pam-backups')), true)
  assert.equal(existsSync(sb.path('Library/Application Support/Familiar')), true)
  assert.equal(sb.log().some((l) => /^security delete/.test(l)), false)
  assert.ok(sb.log().some((l) => /bootout/.test(l)))
  assert.equal(existsSync(nodePath.join(sb.apps, 'Familiar.app')), false)
  assert.equal(results.some((r) => r.id === 'relay-unclaim'), false)
})

test('--dry-run：只列将做的，磁盘和系统都没动，只调只读命令', async () => {
  const sb = macBox()
  const before = readdirSync(sb.home).sort()
  const { results, exitCode } = await runUninstall(sb.ctx(), { dry: true })
  assert.equal(exitCode, 0)
  assert.deepEqual(readdirSync(sb.home).sort(), before)
  assert.equal(existsSync(sb.path('.pam-solo/pam.db')), true)
  assert.equal(existsSync(nodePath.join(sb.apps, 'Familiar.app')), true)
  const log = sb.log()
  assert.equal(log.some((l) => /bootout|delete-generic|^defaults delete|tccutil|lsregister/.test(l)), false, log.join('\n'))
  assert.equal(results.some((r) => r.status === 'would'), true)
  assert.equal(results.some((r) => r.status === 'removed'), false)
})

test('一步失败继续往下：最后给非零退出码和清单', async () => {
  const sb = macBox()
  sb.fake('lsregister', 'exit 3')
  const out = sb.ctx()
  const code = await uninstallCommand(out, { yes: true })
  assert.equal(code, 1)
  const text = out.captured.out.join('\n')
  assert.match(text, /无法删除（需要手动）（1）/)
  assert.equal(existsSync(sb.path('.pam-solo')), false, '失败的一步不挡后面的删除')
  assert.equal(existsSync(nodePath.join(sb.apps, 'Familiar.app')), false)
})

test('Mac：Info.plist 读不到 → kept + 原因，不当成「不是我们的」（--dry-run 里也看得见这处漏删）', async () => {
  if (typeof process.getuid === 'function' && process.getuid() === 0) return  // root 读得了 0000 文件，构造不出这个场景
  const sb = macBox()
  const appDir = nodePath.join(sb.apps, 'Familiar.app')
  chmodSync(nodePath.join(appDir, 'Contents/Info.plist'), 0o000)
  const dry = await runUninstall(sb.ctx(), { dry: true })
  const kept = byId(dry.results, 'mac-app').filter((r) => r.status === 'kept')
  assert.equal(kept.length, 1, JSON.stringify(byId(dry.results, 'mac-app')))
  assert.ok(kept[0].what.endsWith('Familiar.app'))
  assert.match(kept[0].detail, /Info\.plist 读不到/)
  const said = sb.ctx()
  await uninstallCommand(said, { yes: true })
  const text = said.captured.out.join('\n')
  assert.match(text, /! .*Familiar\.app/, '汇总的备注里要列出这一处（与「没找到」分开）')
  assert.match(text, /Info\.plist 读不到/)
  assert.equal(existsSync(appDir), true, '认不出就不删')
})

test('Linux：停并删 systemd 单元和冷备定时器、linger、uv（Familiar 装的才删）、代码目录、备份、/tmp 脚本', async () => {
  const sb = sandbox('linux')
  makeDataDir(sb, sb.path('.pam-own'))
  sb.write(sb.path('.pam-own/uv-installed-by-familiar'), '')
  sb.write(sb.path('.local/bin/uv'), 'uv'); sb.write(sb.path('.local/bin/uvx'), 'uvx'); sb.write(sb.path('.cache/uv/x'), 'x')
  sb.write(sb.path('pam-own/core/.venv/bin/pam'), 'py'); sb.write(sb.path('pam-backups/a.tar.gz'), 'b'); sb.write(sb.path('.local/share/familiar/backup_daily.py'), 'py')
  sb.write(sb.path('.config/systemd/user/pam-core-own.service'), '[Unit]'); sb.write(sb.path('.config/systemd/user/familiar-backup.timer'), '[Timer]')
  sb.write(nodePath.join(sb.tmp, 'pam_install.sh'), 'sh')
  sb.fake('systemctl', 'case "$2" in list-unit-files) exit 0;; *) exit 0;; esac')
  sb.fake('loginctl', 'case "$1" in show-user) echo yes; exit 0;; *) exit 0;; esac')
  sb.fake('pgrep', 'echo 4242; echo 4343; echo 4444; exit 0')
  // 归属判据看命令行里有没有本产品的数据目录：4242 是这次要卸的那个，4343 用着别人的目录，4444 命令行里什么都没有
  sb.fake('ps', `case "$4" in
  4242) echo "/home/u${sb.home}/core/.venv/bin/python -m pam.cli serve --data-dir ${sb.path('.pam-own')}";;
  4343) echo "/home/u${sb.home}/core/.venv/bin/python -m pam.cli serve --data-dir ${sb.path('someone-elses-data')}";;
  *) echo "/usr/bin/other --flag";;
esac`)
  sb.fake('lsof', 'exit 1')
  const ctx = sb.ctx()
  const { exitCode, plan, results } = await runUninstall(ctx, {})
  const killed = ctx.captured.killed
  assert.equal(exitCode, 0)
  const log = sb.log()
  assert.ok(idx(log, /^systemctl --user disable --now pam-core-own\.service/) >= 0)
  assert.ok(idx(log, /^systemctl --user disable --now familiar-backup\.timer/) >= 0)
  assert.ok(idx(log, /^systemctl --user daemon-reload/) > idx(log, /disable --now pam-core-own/))
  assert.ok(idx(log, /^loginctl disable-linger tester/) > idx(log, /daemon-reload/), 'linger 在单元删掉之后')
  assert.deepEqual([...new Set(killed.map((k) => k[0]))], [4242], '只结束命令行里带这次要卸的数据目录的那个')
  assert.ok(byId(results, 'linux-kill').some((r) => r.status === 'skipped' && /no-data-dir-in-cmdline/.test(r.detail)), JSON.stringify(byId(results, 'linux-kill')))
  for (const gone of ['.pam-own', 'pam-own', 'pam-backups', '.local/share/familiar', '.config/systemd/user/pam-core-own.service', '.local/bin/uv', '.local/bin/uvx', '.cache/uv']) assert.equal(existsSync(sb.path(gone)), false, gone)
  assert.equal(existsSync(nodePath.join(sb.tmp, 'pam_install.sh')), false)
  assert.ok(plan.indexOf('uv-by-familiar') < plan.indexOf('data-dirs'), '标记在数据目录里，先读标记再删数据')
})

test('Linux：uv 不是 Familiar 装的就不动；别的用户服务在用 linger 就不关', async () => {
  const sb = sandbox('linux')
  makeDataDir(sb, sb.path('.pam-own'))
  sb.write(sb.path('.local/bin/uv'), 'users own uv'); sb.write(sb.path('.cache/uv/x'), 'x')
  sb.fake('systemctl', 'case "$2" in list-unit-files) echo "syncthing.service enabled"; exit 0;; *) exit 1;; esac')
  sb.fake('loginctl', 'case "$1" in show-user) echo yes; exit 0;; *) exit 0;; esac')
  const { results } = await runUninstall(sb.ctx(), {})
  assert.equal(existsSync(sb.path('.local/bin/uv')), true)
  assert.equal(existsSync(sb.path('.cache/uv/x')), true)
  assert.equal(sb.log().some((l) => /disable-linger/.test(l)), false)
  assert.equal(byId(results, 'linux-linger')[0].status, 'kept')
})

test('Windows：两个开机项 + familiar:// 协议键 + 看护 / 防睡眠进程 + 凭据 + 卸载程序 + 数据目录', async () => {
  const sb = sandbox('win32')
  makeDataDir(sb, sb.path('.pam-solo'))
  sb.write(nodePath.join(sb.appdata, 'Familiar', 'session.json'), '{}')
  // 安装目录：electron-builder 的 APP_FILENAME = exe_name（build_win.mjs 传给 executableName），所以是 Programs/Familiar
  const inst = nodePath.join(sb.localappdata, 'Programs/Familiar')
  sb.write(nodePath.join(inst, 'Familiar.exe'), 'exe')
  sb.write(nodePath.join(inst, 'Uninstall Familiar.exe'), `#!/bin/bash\necho "UNINSTALL $*" >> "${sb.calls}"\nexit 0\n`, 0o755)
  // 真实安装目录是 electron-builder 的 Programs/<exe_name>（open 档 Familiar），win-app-dir 与卸载程序都按它找
  sb.write(nodePath.join(sb.localappdata, 'Programs/Familiar/Familiar.exe'), 'exe')
  sb.fake('reg', 'exit 0')
  // 看护进程：CIM 查询返回 pid / ExecutablePath / CommandLine，归属判据看可执行路径在不在本产品安装目录下
  sb.fake('powershell', `case "$*" in
  *core-keeper.js*) printf '111\t${inst}/Familiar.exe\t${inst}/Familiar.exe --core-keeper.js\n';;
  *) printf '222\t/usr/bin/other\t/usr/bin/other --flag\n';;
esac
exit 0`)
  // 凭据：match_any 是本产品的 app id（含改名前的，历史值只从 pre_rename_identity.json 读），别的产品的同名条目不动
  const oldAppId = JSON.parse(readFileSync(nodePath.join(REPO, 'core/src/pam/data/pre_rename_identity.json'), 'utf8')).windows_app_ids[0]
  sb.fake('cmdkey', `if [ "$1" = "/list" ]; then echo "    Target: Domain:target=app.familiar.windows"; echo "    Target: LegacyGeneric:target=${oldAppId}"; echo "    Target: LegacyGeneric:target=Other"; fi; exit 0`)
  sb.fake('netstat', 'echo "  TCP    127.0.0.1:18820   0.0.0.0:0   LISTENING   777"')
  sb.fake('taskkill', 'exit 0')
  const { results, exitCode, plan } = await runUninstall(sb.ctx(), {})
  assert.equal(exitCode, 0)
  const log = sb.log()
  for (const name of ['com.yoliyoli.familiar', 'com.yoliyoli.familiar.core']) {
    assert.ok(log.some((l) => l.startsWith('reg delete HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run /v ' + name + ' /f')), name)
  }
  assert.ok(log.some((l) => l === 'reg delete HKCU\\Software\\Classes\\familiar /f'))
  assert.ok(log.some((l) => /^powershell .*core-keeper\.js/.test(l)) && log.some((l) => /SetThreadExecutionState/.test(l)))
  assert.ok(log.some((l) => l === 'cmdkey /delete:app.familiar.windows'), '每档 app id 的条目要删')
  assert.ok(log.some((l) => l === `cmdkey /delete:${oldAppId}`), '改名前的 app id 的条目也要删')
  assert.ok(!log.some((l) => l === 'cmdkey /delete:Other'), '别人的同名条目不动')
  assert.ok(log.some((l) => l.startsWith('UNINSTALL /S _?=') && l.includes(inst)), '卸载程序在真实安装目录里跑')
  assert.ok(plan.indexOf('win-kill') < plan.indexOf('win-autostart') && plan.indexOf('win-autostart') < plan.indexOf('data-dirs'))
  assert.equal(existsSync(sb.path('.pam-solo')), false)
  assert.equal(existsSync(nodePath.join(sb.appdata, 'Familiar')), false)
  assert.equal(existsSync(nodePath.join(sb.localappdata, 'Programs/Familiar')), false)
  assert.equal(byId(results, 'device-logout')[0].status, 'note', '登录过别处：接口缺失，待补')
})

test('Windows：reg 删除失败 → 记为无法删除但继续，退出码非零', async () => {
  const sb = sandbox('win32')
  makeDataDir(sb, sb.path('.pam-solo'))
  sb.fake('reg', 'if [ "$1" = query ]; then exit 0; fi; exit 5')
  sb.fake('powershell', 'exit 0'); sb.fake('cmdkey', 'exit 0'); sb.fake('netstat', 'exit 0')
  const { results, exitCode } = await runUninstall(sb.ctx(), {})
  assert.equal(exitCode, 1)
  assert.ok(results.some((r) => r.status === 'failed' && r.id === 'win-autostart'))
  assert.equal(existsSync(sb.path('.pam-solo')), false)
})

test('端口占用：只结束命令行像 Familiar 的，别人的程序不动', async () => {
  const sb = sandbox('linux')
  // lsof 的调用形状是 `lsof -ti tcp:<port> -sTCP:LISTEN`：端口在 $2，不是 $3
  sb.fake('lsof', 'case "$2" in tcp:18820) echo 501; echo 502;; *) exit 1;; esac')
  sb.fake('ps', 'if [ "$4" = 501 ]; then echo "/home/u/pam-own/core/.venv/bin/python -m pam.cli serve"; else echo "/usr/bin/nginx"; fi')
  const ctx = sb.ctx()
  await runUninstall(ctx, { only: ['service'] })
  assert.deepEqual(ctx.captured.killed.filter((k) => k[1] === 'SIGTERM').map((k) => k[0]), [501])
})

test('数据目录是符号链接：只删链接，不跟进去删别处', async () => {
  const sb = sandbox('linux')
  const outside = sb.path('../outside-keep')
  mkdirSync(outside, { recursive: true }); writeFileSync(nodePath.join(outside, 'precious'), 'x')
  symlinkSync(outside, sb.path('.pam-own'))
  await runUninstall(sb.ctx(), {})
  assert.equal(existsSync(nodePath.join(outside, 'precious')), true)
  assert.equal(existsSync(sb.path('.pam-own')), false)
})

test('旧版 ~/.pam：像 Familiar 数据才删，不像的不动；安全闸拒绝家目录和根', async () => {
  const sb = sandbox('linux')
  sb.write(sb.path('.pam/config.toml'), '[gateway]')
  await runUninstall(sb.ctx(), {})
  assert.equal(existsSync(sb.path('.pam')), false)
  const sb2 = sandbox('linux')
  sb2.write(sb2.path('.pam/notes.txt'), 'mine')
  await runUninstall(sb2.ctx(), {})
  assert.equal(existsSync(sb2.path('.pam/notes.txt')), true)
  const c = sb.ctx()
  for (const bad of [sb.home, nodePath.dirname(sb.home), '/', nodePath.parse(sb.home).root]) assert.equal(safePath(c, bad), false, bad)
  assert.equal(safePath(c, sb.path('.pam-own')), true)
})

test('确认：终端里问一次 yes；--yes 不问；没有终端又没 --yes 直接拒绝；答别的取消', async () => {
  const sb = macBox()
  const noTty = sb.ctx({ isTty: () => false })
  assert.equal(await uninstallCommand(noTty, {}), 2)
  assert.equal(existsSync(sb.path('.pam-solo')), true)
  const no = sb.ctx({ isTty: () => true, prompt: async () => 'no' })
  assert.equal(await uninstallCommand(no, {}), 1)
  assert.equal(existsSync(sb.path('.pam-solo')), true)
  let asked = 0
  const yes = sb.ctx({ isTty: () => true, prompt: async () => { asked++; return 'yes' } })
  assert.equal(await uninstallCommand(yes, {}), 0)
  assert.equal(asked, 1)
  assert.equal(existsSync(sb.path('.pam-solo')), false)
  const sb2 = macBox()
  const y2 = sb2.ctx({ isTty: () => true, prompt: async () => { throw new Error('不该问') } })
  assert.equal(await uninstallCommand(y2, { yes: true }), 0)
  const sb3 = macBox()
  const dry = sb3.ctx({ isTty: () => false })
  assert.equal(await uninstallCommand(dry, { dry: true }), 0, '--dry-run 不问')
})

test('汇总三栏 + 确认已清理干净的检查命令', async () => {
  const sb = macBox()
  const c = sb.ctx()
  await uninstallCommand(c, { yes: true })
  const text = c.captured.out.join('\n')
  assert.match(text, /已删除（\d+）/)
  assert.match(text, /没找到（\d+）/)
  assert.match(text, /无法删除（需要手动）（0）/)
  assert.match(text, /确认已清理干净，可以运行：/)
  // 最后那几条核对命令就来自清单的 verify 段（清单是共享的：这里不抄一份，抄了会和 core 那份一起漂）
  for (const line of loadManifest().verify.darwin) assert.ok(text.includes(line), line)
})

test('中继地址：参数 > 这台机器登记过的地方（kv / config.toml）> familiar.env 的 PAM_RELAY_URL > 内置默认；环境变量和 relay_suggest 不再是来源', () => {
  const sb = sandbox('linux')
  const m = loadManifest()
  const d = sb.path('.pam-own')
  makeDataDir(sb, d, { config: '[gateway]\nrelay_url = "https://cfg.example"\nrelay_suggest = "https://sug.example"\n' })
  assert.deepEqual(resolveRelayUrl(sb.ctx(), m, d, 'https://flag.example/'), { url: 'https://flag.example', source: 'flag' })
  sb.fake('sqlite3', 'echo https://kv.example; exit 0')
  assert.deepEqual(resolveRelayUrl(sb.ctx({ env: { PAM_RELAY_URL: 'https://env.example' } }), m, d), { url: 'https://kv.example', source: 'registered' })
  sb.fake('sqlite3', 'exit 1')
  assert.deepEqual(resolveRelayUrl(sb.ctx(), m, d), { url: 'https://cfg.example', source: 'config' })
  makeDataDir(sb, d, { config: '[gateway]\nrelay_suggest = "https://sug.example"\n' })
  assert.equal(resolveRelayUrl(sb.ctx({ env: { PAM_RELAY_URL: 'https://env.example' } }), m, d).source, 'default', '环境变量和旧的 relay_suggest 都不再是来源')
  writeFileSync(nodePath.join(d, 'familiar.env'), '# PAM_RELAY_URL=https://commented.example\nPAM_RELAY_URL="https://file.example/"\n')
  assert.deepEqual(resolveRelayUrl(sb.ctx(), m, d), { url: 'https://file.example', source: 'file' })
  makeDataDir(sb, d, { config: '[gateway]\n' })
  rmSync(nodePath.join(d, 'familiar.env'))
  assert.deepEqual(resolveRelayUrl(sb.ctx(), m, d), { url: m.relay_default, source: 'default' })
  assert.equal(m.relay_default.startsWith('https://'), true)
})

test('upsertFamiliarEnv：生效的那行原地改，没有就追加，注释和其他行不动，权限 0600', () => {
  const sb = sandbox('linux')
  const d = sb.path('.pam-solo')
  upsertFamiliarEnv(d, { PAM_RELAY_URL: 'https://a.example' })
  assert.equal(readFamiliarEnv(d).PAM_RELAY_URL, 'https://a.example')
  writeFileSync(nodePath.join(d, 'familiar.env'), '# PAM_RELAY_URL=https://default.example\nPAM_SITE_URL=https://s.example\nPAM_RELAY_URL=https://old.example\n')
  upsertFamiliarEnv(d, { PAM_RELAY_URL: 'https://b.example' })
  assert.equal(readFileSync(nodePath.join(d, 'familiar.env'), 'utf8'), '# PAM_RELAY_URL=https://default.example\nPAM_SITE_URL=https://s.example\nPAM_RELAY_URL=https://b.example\n')
  assert.equal(statSync(nodePath.join(d, 'familiar.env')).mode & 0o777, 0o600)
})

// ───────── Familiar 装的推理引擎（Strata）：只认带 Familiar 标记的 ─────────

function engineBox(platform, { fresh = true, kind, unitText = '[Unit]\nDescription=Strata 推理服务：Q2_0（Familiar 自动安装）\n' } = {}) {
  const sb = sandbox(platform)
  const data = platform === 'win32' ? nodePath.join(sb.localappdata, 'Strata') : sb.path('.local/share/strata')
  const state = sb.path('.local/state/strata')
  const config = sb.path('.config/strata')
  const bin = sb.path('.local/bin/strata')
  const strataExe = nodePath.join(data, 'terminal/current/bin/strata')
  sb.write(strataExe, `#!/bin/bash\necho "strata $*" >> "${sb.calls}"\nexit 0\n`, 0o755)
  sb.write(nodePath.join(data, 'Strata-data/models/Q2_0/part1'), 'weights')
  sb.write(nodePath.join(state, 'logs/serve.log'), 'log')
  sb.write(nodePath.join(config, 'profiles/familiar-engine.json'), '{}')
  sb.write(nodePath.join(config, 'profiles/mine.json'), '{}')
  mkdirSync(nodePath.dirname(bin), { recursive: true })
  if (platform !== 'win32') symlinkSync(strataExe, bin)
  const kindOf = kind ?? { darwin: 'launchd', linux: 'systemd', win32: 'runkey' }[platform]
  const file = { launchd: sb.path('Library/LaunchAgents/uk.yoliyoli.pam-engine.plist'), systemd: sb.path('.config/systemd/user/strata.service') }[kindOf] ?? ''
  if (file) sb.write(file, kindOf === 'systemd' ? unitText : '<plist/>')
  sb.write(nodePath.join(data, 'familiar-install.json'), JSON.stringify({
    by: 'familiar', version: 1, fresh_terminal: fresh, strata_bin: platform === 'win32' ? strataExe : bin, data_dir: data, state_dir: state, config_dir: config,
    preset: 'familiar-engine', port: 18099, service: { kind: kindOf, name: 'x', file }, ...(platform === 'win32' ? { path_entry: nodePath.join(data, 'terminal/current/bin') } : {}),
  }))
  return { sb, data, state, config, bin, file }
}

test('引擎（Mac，Familiar 全新装的 Terminal）：停 Strata、卸登录项、删 Strata 目录 / 权重 / 日志 / profile / 链接', async () => {
  const { sb, data, state, config, bin, file } = engineBox('darwin')
  sb.fake('launchctl', 'exit 0')
  const { results, exitCode, plan } = await runUninstall(sb.ctx(), { only: ['engine'] })
  assert.equal(exitCode, 0)
  assert.deepEqual(plan, ['engine-by-familiar'])
  const log = sb.log()
  assert.ok(log.some((l) => /^strata launch --stop/.test(l)), 'Strata 自己先停')
  assert.ok(idx(log, /^launchctl bootout gui\/501\/uk\.yoliyoli\.pam-engine/) >= 0)
  for (const gone of [file, data, state, config, bin]) assert.equal(existsSync(gone), false, gone)
  assert.ok(results.every((r) => r.id === 'engine-by-familiar' && r.status !== 'failed'))
})

test('引擎（Mac）：和 pam-solo 的登录项分开——标签是 uk.yoliyoli.pam-engine，不动 pam-solo', async () => {
  const { sb } = engineBox('darwin')
  sb.write(sb.path('Library/LaunchAgents/uk.yoliyoli.pam-solo.plist'), '<plist/>')
  sb.fake('launchctl', 'exit 0')
  await runUninstall(sb.ctx(), { only: ['engine'] })
  assert.equal(existsSync(sb.path('Library/LaunchAgents/uk.yoliyoli.pam-solo.plist')), true)
  assert.equal(sb.log().some((l) => /pam-solo/.test(l)), false)
})

test('引擎（Linux，用户原来就有 Strata）：只清 Familiar 的单元、预设和标记；Strata、权重、用户自己的 profile 都留着', async () => {
  const { sb, data, state, config, bin, file } = engineBox('linux', { fresh: false })
  sb.fake('systemctl', 'exit 0')
  const { results } = await runUninstall(sb.ctx(), { only: ['engine'] })
  const log = sb.log()
  assert.ok(idx(log, /^systemctl --user disable --now strata\.service/) >= 0 && idx(log, /^systemctl --user daemon-reload/) >= 0)
  assert.equal(existsSync(file), false)
  assert.equal(existsSync(nodePath.join(config, 'profiles/familiar-engine.json')), false, 'Familiar 建的预设删掉')
  assert.equal(existsSync(nodePath.join(config, 'profiles/mine.json')), true, '用户自己的 profile 不动')
  assert.equal(existsSync(nodePath.join(data, 'Strata-data/models/Q2_0/part1')), true, '权重不是 Familiar 装的，不删')
  assert.equal(existsSync(nodePath.join(data, 'familiar-install.json')), false)
  assert.equal(existsSync(state) && existsSync(bin), true)
  assert.ok(results.some((r) => r.status === 'kept' && /not installed by Familiar/.test(r.detail)))
})

test('引擎（Linux）：strata.service 里没有 Familiar 的标记文字 → 是用户自己的单元，不动', async () => {
  const { sb, file } = engineBox('linux', { unitText: '[Unit]\nDescription=my own strata\n' })
  sb.fake('systemctl', 'exit 0')
  const { results } = await runUninstall(sb.ctx(), { only: ['engine'] })
  assert.equal(existsSync(file), true)
  assert.equal(sb.log().some((l) => /disable --now/.test(l)), false)
  assert.ok(results.some((r) => r.status === 'kept' && r.what === file))
})

test('引擎（Linux，没有 runtime 之外的服务）：kind=runtime 时 strata runtime stop --profile familiar-engine', async () => {
  const { sb } = engineBox('linux', { kind: 'runtime' })
  await runUninstall(sb.ctx(), { only: ['engine'] })
  assert.ok(sb.log().some((l) => /^strata runtime stop --profile familiar-engine/.test(l)))
})

test('引擎：没有 Familiar 标记（比如 daheng 上手装的线上 Strata）→ 什么都不动', async () => {
  const sb = sandbox('linux')
  const data = sb.path('.local/share/strata')
  sb.write(nodePath.join(data, 'Strata-data/models/IQ3_S/part1'), 'w')
  sb.write(sb.path('.config/systemd/user/strata.service'), '[Unit]\nDescription=Strata 推理服务：IQ3_S（Familiar 自动安装）\n')  // 就算单元文字像，没有标记也不动
  sb.fake('systemctl', 'exit 0')
  const { results, exitCode } = await runUninstall(sb.ctx(), { only: ['engine'] })
  assert.equal(exitCode, 0)
  assert.equal(existsSync(nodePath.join(data, 'Strata-data/models/IQ3_S/part1')), true)
  assert.equal(existsSync(sb.path('.config/systemd/user/strata.service')), true)
  assert.equal(results.some((r) => r.status === 'removed'), false)
  assert.equal(sb.log().some((l) => /disable --now/.test(l)), false)
})

test('引擎：标记不是 by=familiar（别的程序写的同名文件）→ 不认', async () => {
  const { sb, data } = engineBox('linux')
  sb.write(nodePath.join(data, 'familiar-install.json'), JSON.stringify({ by: 'someone', fresh_terminal: true, data_dir: data }))
  sb.fake('systemctl', 'exit 0')
  await runUninstall(sb.ctx(), { only: ['engine'] })
  assert.equal(existsSync(nodePath.join(data, 'Strata-data/models/Q2_0/part1')), true)
})

test('引擎：Strata 目录名不是 strata（用户把 STRATA_DATA_DIR 指到别处）→ 只清启动项，目录留给用户手动处理', async () => {
  const { sb, data } = engineBox('linux')
  const other = sb.path('big-disk/models-here')
  const marker = JSON.parse(readFileSync(nodePath.join(data, 'familiar-install.json'), 'utf8'))
  sb.write(nodePath.join(other, 'familiar-install.json'), JSON.stringify({ ...marker, data_dir: other }))
  sb.fake('systemctl', 'exit 0')
  // 只让清单去找这个自定义位置：把标准位置的标记删掉
  rmSync(nodePath.join(data, 'familiar-install.json'))
  const manifest = loadManifest()
  manifest.steps.find((s) => s.id === 'engine-by-familiar').marker_dirs = [other]
  const { results } = await runUninstall(sb.ctx(), { only: ['engine'], manifest })
  assert.equal(existsSync(other), true)
  assert.ok(results.some((r) => r.status === 'kept' && /standard place/.test(r.detail)))
})

test('引擎（Windows）：删 Run 键 com.yoliyoli.familiar.engine、Strata 停、删 %LOCALAPPDATA%\\Strata、从用户 PATH 去掉它加的那一项', async () => {
  const { sb, data } = engineBox('win32')
  sb.fake('reg', 'exit 0')
  sb.fake('powershell', 'exit 0')
  const { exitCode } = await runUninstall(sb.ctx(), { only: ['engine'] })
  assert.equal(exitCode, 0)
  const log = sb.log()
  assert.ok(log.some((l) => l.startsWith('reg delete HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run /v com.yoliyoli.familiar.engine /f')))
  assert.ok(log.some((l) => /^strata launch --stop/.test(l)))
  assert.ok(log.some((l) => /^powershell .*GetEnvironmentVariable\('Path','User'\).*SetEnvironmentVariable/.test(l)))
  assert.equal(existsSync(data), false)
})

test('引擎：--dry-run 不动任何东西；再跑一遍（已经删干净）全是没找到', async () => {
  const { sb, data, file } = engineBox('darwin')
  sb.fake('launchctl', 'case "$1" in print) exit 0;; *) exit 0;; esac')
  const dry = await runUninstall(sb.ctx(), { only: ['engine'], dry: true })
  assert.equal(existsSync(data), true)
  assert.equal(existsSync(file), true)
  assert.equal(sb.log().some((l) => /bootout|launch --stop/.test(l)), false)
  assert.ok(dry.results.some((r) => r.status === 'would'))
  await runUninstall(sb.ctx(), { only: ['engine'] })
  sb.fake('launchctl', 'exit 1')
  const again = await runUninstall(sb.ctx(), { only: ['engine'] })
  assert.equal(again.exitCode, 0)
  assert.equal(again.results.filter((r) => r.status === 'removed' || r.status === 'failed').length, 0)
})

test('引擎：npx @yoliyoli/familiar install --fresh 用的那几组（service / program / leftover）不碰引擎和权重', async () => {
  const { sb, data, file } = engineBox('darwin')
  sb.fake('launchctl', 'exit 0'); sb.fake('pgrep', 'exit 1'); sb.fake('lsof', 'exit 1')
  await runUninstall(sb.ctx(), { only: ['service', 'program', 'leftover'] })
  assert.equal(existsSync(data), true)
  assert.equal(existsSync(file), true)
})

// ───────── 对拍：同一份清单 fixture，Python 执行器与 Node 执行器的 kill_match verdict 必须一致 ─────────
// 同一批真进程、真 pgrep / ps，两边各跑一次（各自起一套新的，pid 不同但形状相同），比的是逐条 verdict 的
// status + detail（what 是给人看的话术，按语言各写各的；detail 里是机器可比的判据 / 计数）。
const REPO = nodePath.resolve(nodePath.dirname(fileURLToPath(import.meta.url)), '..', '..')

const PY_KILL = `
import json, sys
sys.path.insert(0, sys.argv[1])
from pam.datalife import uninstall_exec
steps = json.loads(sys.argv[2])
rs = uninstall_exec.run_steps(steps, platform=sys.argv[3])
print(json.dumps([{ "status": r["status"], "detail": r["detail"] } for r in rs], ensure_ascii=False))
`

function parityBox() {
  const root = mkdtempSync(nodePath.join(tmpdir(), 'familiar-parity-'))
  const tok = Math.random().toString(36).slice(2, 8)
  const apps = nodePath.join(root, 'apps')
  const core = nodePath.join(apps, 'Familiar.app', 'Contents', 'Resources', 'Core')
  mkdirSync(core, { recursive: true })
  const home = nodePath.join(root, 'home')
  const dataDir = nodePath.join(home, '.pam-own')
  mkdirSync(dataDir, { recursive: true })
  // 假装本产品的 run-core：真的可执行文件（shebang 脚本的 argv[0] 是解释器，测不到「argv[0] 在 App 目录下」）
  const exe = nodePath.join(core, `run-core-${tok}`)
  copyFileSync('/bin/sleep', exe)
  chmodSync(exe, 0o755)
  return { root, tok, apps, home, dataDir, exe }
}

/** 起一套进程 + 对应的 patterns（每轮都新起一套：第一轮跑完进程就没了） */
function parityRound(box) {
  const procs = []
  const own = spawn(box.exe, ['300'], { detached: true, stdio: 'ignore' })
  const forged = spawn('/bin/sleep', ['300'], { argv0: `Resources/Core/forged-${box.tok}`, detached: true, stdio: 'ignore' })
  // `sleep 300; :` 末尾那条命令让 sh 不把自己 exec 掉，数据目录才留得住一条命中的命令行
  const sh = spawn('/bin/sh', ['-c', 'sleep 300; :', `sleep-${box.tok}`, box.dataDir], { detached: true, stdio: 'ignore' })
  procs.push(own, forged, sh)
  const patterns = [
    { args: `run-core-${box.tok}`, own: 'core-tree' },
    { args: `forged-${box.tok}`, own: 'core-tree' },
    { args: `sleep-${box.tok}`, own: 'data-dir' },
  ]
  if (process.platform === 'darwin') {
    const caf = spawn('/usr/bin/caffeinate', ['-i', '-w', String(forged.pid)], { detached: true, stdio: 'ignore' })
    procs.push(caf)
    patterns.push({ args: `caffeinate -i -w ${forged.pid}`, own: 'caffeinate-of-own-pid' })
  }
  return { procs, patterns }
}

function parityManifest(box, patterns) {
  return {
    groups: { identity: [], storage: [], engine: [] },
    ports: [],
    verify: {},
    steps: [
      // 这两步只是给归属判据提供根（App 目录 / 数据目录），平台不匹配所以不会真去删
      { id: 'mac-app', group: 'program', op: 'path_remove', platforms: ['none'], paths: [nodePath.join(box.apps, 'Familiar.app')] },
      { id: 'data-dirs', group: 'data', op: 'path_remove', platforms: ['none'], paths: [box.dataDir] },
      { id: 'mac-kill', group: 'service', op: 'kill_match', platforms: [process.platform], patterns },
    ],
  }
}

const PY_NSIS = `
import json, sys
sys.path.insert(0, sys.argv[1])
if sys.argv[3]:
    sys.path.insert(0, sys.argv[3])
from pam.datalife import uninstall_exec
steps = json.loads(sys.argv[2])
rs = uninstall_exec.run_steps(steps, platform="win32")
print(json.dumps([{ "status": r["status"], "detail": r["detail"] } for r in rs], ensure_ascii=False))
`

const waitPids = (pattern, timeout = 5000) => {
  const end = Date.now() + timeout
  while (Date.now() < end) {
    const r = spawnSync('pgrep', ['-f', pattern], { encoding: 'utf8' })
    if (r.status === 0 && r.stdout.trim()) return true
    spawnSync('sleep', ['0.05'])
  }
  assert.fail(`测试进程没起来：${pattern}`)
}

test('对拍：同一份清单 fixture，Python 与 Node 的 kill_match verdict 一致', async () => {
  if (process.platform === 'win32') return // 这一套判据在 POSIX 上跑（Windows 走 CIM，见上面那条用例）
  const box = parityBox()
  const rounds = []
  const cleanup = () => { for (const p of rounds.flat()) { try { process.kill(-p.pid, 'SIGKILL') } catch { /* 已经退出 */ } } }
  try {
    // ① Python 执行器：子进程跑 core/src 里的 uninstall_exec
    const a = parityRound(box)
    rounds.push(a.procs)
    for (const p of a.patterns) waitPids(p.args)
    const manifestA = parityManifest(box, a.patterns)
    const py = spawnSync(process.env.PYTHON ?? 'python3', ['-c', PY_KILL, nodePath.join(REPO, 'core', 'src'), JSON.stringify(manifestA.steps), process.platform],
      { encoding: 'utf8', env: { ...process.env, HOME: box.home, USERPROFILE: box.home, PYTHONDONTWRITEBYTECODE: '1' } })
    assert.equal(py.status, 0, py.stderr)
    const pyVerdict = JSON.parse(py.stdout.trim())
    cleanup()

    // ② Node 执行器：同一份清单形状、同一套真进程
    const b = parityRound(box)
    rounds.push(b.procs)
    for (const p of b.patterns) waitPids(p.args)
    const nodeVerdict = (await runUninstall(makeCtx({
      platform: process.platform, home: box.home, out: () => {},
      env: { ...process.env, HOME: box.home, USERPROFILE: box.home, FAMILIAR_SYS_APPS: box.apps },
    }), { manifest: parityManifest(box, b.patterns) })).results.map((r) => ({ status: r.status, detail: r.detail }))

    assert.deepEqual(nodeVerdict, pyVerdict, JSON.stringify({ pyVerdict, nodeVerdict }, null, 1))
    // 判据本身也钉一下：自家 run-core / 用着本数据目录的进程杀，伪造 argv[0] 的、别人的 caffeinate 不动
    assert.deepEqual(pyVerdict.map((v) => v.status), ['removed', 'skipped', 'removed', ...(process.platform === 'darwin' ? ['skipped'] : [])])
    assert.deepEqual(pyVerdict.filter((v) => v.status === 'skipped').map((v) => v.detail), process.platform === 'darwin' ? ['no-executable-path', 'not-product-process'] : ['no-executable-path'])
  } finally {
    cleanup()
    rmSync(box.root, { recursive: true, force: true })
  }
})

// ───────── Windows 卸载程序的注册表兜底（Python 侧同一套判据在 core/tests/test_uninstall_manifest.py）─────────
// 用户改过安装目录时默认目录里没有卸载程序 → 按 NSIS guid 读
//   HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall\<guid> 的 UninstallString
//   HKCU\Software\<guid> 的 InstallLocation
// 不然那台机器上卸载程序永远不跑，安装目录整片残留。

const uninstallerStep = () => loadManifest().steps.find((s) => s.id === 'win-uninstaller')
const openGuid = () => { const s = uninstallerStep(); return s.registry_guids[s.exes.indexOf('Uninstall Familiar.exe')] }

/** 假 reg：只认 open 档 guid 的那两条值，别的键 / 值都当不存在（exit 1，reg.exe 的约定） */
function fakeRegFor(sb, { custom, un, guid, mode = 'ok' }) {
  sb.fake('reg', `key="$2"; name="$4"   # sb.fake 记的是「reg 参数…」：$1=query $2=键 $3=/v $4=值名
case "$1" in
  query)
    [ "${mode}" = unreadable ] && exit 127
    case "$key" in
      *Uninstall*${guid}*)
        if [ "$name" = UninstallString ]; then printf '\\r\\n%s\\r\\n    %s    REG_SZ    "%s" /currentuser\\r\\n' "$key" "$name" "${un}"; exit 0; fi ;;
    esac
    exit 1;;
esac
exit 0`)
}

test('UninstallString（electron-builder 写的形状）解析出卸载程序和参数', () => {
  assert.deepEqual(parseUninstallString('"C:\\Users\\u\\AppData\\Local\\Programs\\Familiar\\Uninstall Familiar.exe" /currentuser'),
    ['C:\\Users\\u\\AppData\\Local\\Programs\\Familiar\\Uninstall Familiar.exe', ['/currentuser']])
  assert.deepEqual(parseUninstallString('"D:\\My Apps\\Familiar\\Uninstall Familiar.exe" /allusers --keep-shortcuts'),
    ['D:\\My Apps\\Familiar\\Uninstall Familiar.exe', ['/allusers', '--keep-shortcuts']])
  assert.deepEqual(parseUninstallString('"C:\\half'), ['', []], '引号没闭合：解析不出来就别猜')
  assert.deepEqual(parseUninstallString(''), ['', []])
})

test('Windows：用户改过安装目录 → 默认目录里没有卸载程序，按 guid 读注册表跑起来', async () => {
  const sb = sandbox('win32')
  makeDataDir(sb, sb.path('.pam-solo'))
  const custom = nodePath.join(sb.localappdata, 'Other Disk', 'Familiar') // 不是 Programs/<exe_name>：dirs/exes 里没有这条
  const un = nodePath.join(custom, 'Uninstall Familiar.exe')
  sb.write(un, `#!/bin/bash\necho "UNINSTALL $*" >> "${sb.calls}"\nexit 0\n`, 0o755)
  fakeRegFor(sb, { custom, un, guid: openGuid() })
  const { results } = await runUninstall(sb.ctx(), { only: ['program'] })
  const log = sb.log()
  assert.ok(log.some((l) => l === 'UNINSTALL /S /currentuser'), `要跑注册表里记的那条卸载命令：${log.join('\n')}`)
  const ran = byId(results, 'win-uninstaller').find((r) => r.status === 'removed')
  assert.equal(ran.what, un)
  assert.equal(ran.detail, `registry:${openGuid()}`)
  // 其它档没装（注册表里也没有它们的卸载项）：仍是 absent，不是失败
  assert.equal(byId(results, 'win-uninstaller').filter((r) => r.status === 'failed').length, 0)
})

test('Windows：注册表读不到 → skipped + 原因码（不静默跳过，也不当成装好了）', async () => {
  const sb = sandbox('win32')
  makeDataDir(sb, sb.path('.pam-solo'))
  const custom = nodePath.join(sb.localappdata, 'Other Disk', 'Familiar')
  const un = nodePath.join(custom, 'Uninstall Familiar.exe')
  sb.write(un, '#!/bin/bash\nexit 0\n', 0o755)
  fakeRegFor(sb, { custom, un, guid: openGuid(), mode: 'unreadable' })
  const { results } = await runUninstall(sb.ctx(), { only: ['program'] })
  const rows = byId(results, 'win-uninstaller').filter((r) => r.status === 'skipped')
  assert.ok(rows.some((r) => /registry-unreadable/.test(r.detail)), JSON.stringify(rows))
  assert.equal(sb.log().some((l) => l.startsWith('UNINSTALL')), false, '读不到就不跑')
})

// ───────── caffeinate：等的 pid 就在产品自己记着的地方 ─────────
// <数据目录>/core.json 是 CoreLock 写的持有者（pid / role / port），macos/scripts/run_core.sh 起的正是 caffeinate -i -w $$（之后 exec 成 Core，pid 不变）。

function caffeinateBox(coreJsonPid) {
  const sb = sandbox('darwin')
  makeDataDir(sb, sb.path('.pam-solo'), coreJsonPid ? { coreJson: { pid: coreJsonPid, role: 'serve' } } : {})
  sb.fake('launchctl', 'exit 1')
  sb.fake('lsof', 'exit 1')
  sb.fake('pgrep', 'echo 5150') // 两条 pattern（run-core / caffeinate）都命中这个 pid
  sb.fake('ps', 'if [ "$2" = "command=" ]; then echo "caffeinate -i -w 4242"; else exit 1; fi')
  return sb
}

test('caffeinate：等的 pid 记在 <数据目录>/core.json 里 → 是我们的，收掉', async () => {
  const sb = caffeinateBox(4242)
  const ctx = sb.ctx()
  const { results } = await runUninstall(ctx, { only: ['service'] })
  const rows = byId(results, 'mac-kill')
  assert.ok(rows.some((r) => r.status === 'removed' && /caffeinate/.test(r.what)), JSON.stringify(rows))
  assert.deepEqual(ctx.captured.killed.filter((k) => k[1] === 'SIGTERM'), [[5150, 'SIGTERM']])
})

test('caffeinate：core.json 记的 pid 对不上、命令行也看不出来 → 不动', async () => {
  const sb = caffeinateBox(9999)
  const ctx = sb.ctx()
  const { results } = await runUninstall(ctx, { only: ['service'] })
  const caf = byId(results, 'mac-kill').filter((r) => /caffeinate/.test(r.what))
  assert.deepEqual(caf.map((r) => [r.status, r.detail]), [['skipped', 'not-product-process']], JSON.stringify(caf))
  assert.deepEqual(ctx.captured.killed, [])
})

test('对拍：同一份假注册表，Python 与 Node 的 nsis_uninstall verdict 一致', async () => {
  // 同一套 fixture：默认安装目录里没有卸载程序、自定义目录里有一个、注册表记着它。两边各跑一次（自己的假 reg），
  // 比的是逐条 verdict 的 status + 原因码 / registry:<guid>（话术按语言各写各的，机器可比的只有这些）。
  const sb = sandbox('win32')
  const custom = nodePath.join(sb.localappdata, 'Other Disk', 'Familiar')
  const un = nodePath.join(custom, 'Uninstall Familiar.exe')
  sb.write(un, `#!/bin/bash\necho "UNINSTALL $*" >> "${sb.calls}"\nexit 0\n`, 0o755)
  const guid = openGuid()
  fakeRegFor(sb, { custom, un, guid })
  const step = uninstallerStep()
  const fixture = {
    id: 'win-uninstaller', group: 'program', op: 'nsis_uninstall', platforms: ['win32'],
    dirs: [nodePath.join(sb.localappdata, 'Programs', 'Familiar'), nodePath.join(sb.localappdata, 'Programs', 'FamiliarPar')],
    exes: [step.exes[step.dirs.indexOf('${LOCALAPPDATA}/Programs/Familiar')], 'Uninstall FamiliarPar.exe'],
    registry_guids: [guid, ''],
    registry_keys: step.registry_keys,
  }
  const norm = (rows) => rows.map((r) => [r.status,
    (String(r.detail ?? '').match(/registry-[a-z-]+/) ?? [''])[0],
    (String(r.detail ?? '').match(/registry:[0-9a-f-]+/) ?? [''])[0]])

  const py = spawnSync(process.env.PYTHON ?? 'python3', ['-c', PY_NSIS, nodePath.join(REPO, 'core', 'src'), JSON.stringify([fixture]), process.env.PYTHONPATH ?? ''],
    { encoding: 'utf8', env: { ...process.env, HOME: sb.home, USERPROFILE: sb.home, PATH: `${sb.bin}:${process.env.PATH}`, PYTHONDONTWRITEBYTECODE: '1' } })
  assert.equal(py.status, 0, py.stderr)
  const pyVerdict = norm(JSON.parse(py.stdout.trim().split('\n').pop()))

  const { results } = await runUninstall(sb.ctx(), { manifest: { groups: { identity: [], storage: [], engine: [] }, ports: [], verify: {}, steps: [fixture] } })
  const nodeVerdict = norm(byId(results, 'win-uninstaller'))
  assert.deepEqual(nodeVerdict, pyVerdict, JSON.stringify({ pyVerdict, nodeVerdict }, null, 1))
  assert.deepEqual(pyVerdict, [['removed', '', 'registry:' + guid], ['absent', '', '']], JSON.stringify(pyVerdict))
})
