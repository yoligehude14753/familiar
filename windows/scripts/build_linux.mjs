#!/usr/bin/env node
// 用途：构建 Linux 桌面安装包（.deb + AppImage，x64）：
//       tsc → 写 resources/build-info.json（版本 / build / 更新说明 / 语言 / 出厂入口 / 团队开关）→ 打包本机核（package_core.mjs --platform linux）
//       → 生成 build/variant.linux.config.json（Linux 段的 exe 名 / 桌面项 / 图标目录 / 安装后脚本）→ electron-builder --linux deb AppImage。
//       对应 windows/scripts/build_win.mjs（NSIS）与 macos/scripts/build_app.sh。
// 用法：node scripts/build_linux.mjs [--profile open|official-cn|official-global|internal|parallel] [--locale zh|en | --variant zh|en|gov]
//                                   [--seed <离线种子>] [--out <产物目录>] [--dry-run]
//   --uv <路径>（S-UV-BUNDLE）：打进包的 uv。默认 = 构建机上那一份（PAM_UV_BIN > UV > PATH），找不到就 exit 2：
//   包里没有 uv，断网首装一定失败（端上要先联网取 uv）。Mac 上跨出 .deb 时要显式指给 Linux 那一份 uv。
//   档 / 版本 / 团队开关 / 出厂入口的解析与 Windows 逐条同源：本文件直接 import build_win.mjs 的 loadProfile / variantInfo /
//   legacySchemes / parseBootstrap / groupEnabled / semver，不复制第二份规则（唯一真源仍然是 profiles/<档>.toml + 那几个函数）。
//   Linux 与 Windows 共用同一张变体表（profiles 里只有 windows 段；应用标识、数据目录、端口、深链 scheme 三端同源），
//   Linux 只额外换桌面项（StartupWMClass / MimeType）、图标目录与安装后脚本 —— 不新增一份「Linux 标识」。
//   --profile（默认环境变量 FAMILIAR_PROFILE，再默认 open）：先调 profiles/compile.py 编译成 profiles/out/<档>.json；
//   官方档与 internal 的 @inject 取自 FAMILIAR_OVERLAY_DIR 覆盖层或 FAMILIAR_INJECT_<键>。
//   PAM_DISPLAY_VERSION（默认仓库 VERSION）、PAM_BUILD（默认 0 = 不查更新）、PAM_RELEASE_NOTES：写进 build-info.json，
//   设置 › 关于显示、应用内更新按 build 比较。PAM_GROUP=0|1（默认 1）写进 build-info.json 的 group，运行期 src/features.ts 只读它。
//   地址与口令：由 package_core.mjs 从构建配置文件生成包里的 Core/core/familiar.env，本文件不碰（见 docs/config-table.md）。
// 双模式（与 macOS / Windows 一致）：
//   默认 = 轻量 OTA：包里不带 runtime 种子，首次运行由 core_env.py 联网装依赖，装不全的下次联网再补。
//   --seed <path> = 离线首装：把 <path> 这个 runtime 种子交给 package_core.mjs 打进包（Core/runtime-seed.tar.gz），
//   首装在无网环境一次成型。给了 --seed 就必须是存在的文件，缺了在开头 exit 2 —— 不打出一个「以为带种子其实没带」的包。
//   打包后立刻跑 scripts/check_seed_offline.py 的**10 秒断网自证**（seed-manifest 校验 → 单遍解压 →
//   core_env.py ensure --seed-dir → import pam），不过就 exit 3，不打 .deb / AppImage（P2 的回归门）。
//   --dry-run：只解析档与变体、打印将写进 build-info.json 的 variant 与 Linux 打包的关键配置，不 npm ci、不 tsc、不打包、不写文件。
// web 产物要先构建好：zh 用 web/dist（npm run build:zh），en 用 web/dist-en（npm run build:en）。
// 图标：resources/icon.png 与 resources/icons/{16..512}x*.png 由 scripts/make_icons.py 生成（改了 design/mili/icon.png 才需要重跑）。
// 没有代码签名证书：.deb / AppImage 未签名，首次运行要用户自己信任（AppImage 需 chmod +x）。
import { execFileSync } from 'node:child_process'
import { buildCommit } from '../../scripts/lib/build_env.mjs'
import { createHash } from 'node:crypto'
import { existsSync, readFileSync, rmSync, statSync, writeFileSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { checkSeedOffline, groupEnabled, legacySchemes, loadProfile, parseBootstrap, resolveUv, semver, variantInfo } from './build_win.mjs'

const here = dirname(fileURLToPath(import.meta.url))
const win = resolve(here, '..')
const repo = resolve(win, '..')
const args = process.argv.slice(2)
const opt = (name) => { const i = args.indexOf(name); return i >= 0 ? args[i + 1] : undefined }
const isMain = () => process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)
const pkgBuild = () => JSON.parse(readFileSync(join(win, 'package.json'), 'utf8')).build

/** .deb 的 Depends（electron-builder 25.x 的 `deb.depends`，FpmTarget 把它原样塞进 fpm 的 customDepends）。
 *  为什么是一整张表而不是只写新增的三项：electron-builder 的 depends 是**替换** app-builder 内置默认集（不是追加），
 *  只写 `["libgbm1","libasound2"]` 会把 libnss3 / libgtk-3-0 这些真正的硬依赖一起丢掉，包能装上但起不来。
 *  前 9 项 = app-builder 内置默认集（= 0.6.1 实测 .deb 的 Depends 原文，逐字照抄）；
 *  后 3 项 = 干净 ubuntu:22.04 上 `ldd /opt/Familiar/Familiar` 实测 missing 的（libgbm.so.1 / libasound.so.2；
 *  libdrm2 是 libgbm1 自己的依赖，一并显式声明，别指望传递依赖）。
 *  注意只补实测缺的，不照抄 Electron 官方那一整张（libcups2 / libxkbcommon0 / libatk-bridge2.0-0 等在本仓实测并不缺）。 */
const DEB_DEPENDS = [
  'libgtk-3-0', 'libnotify4', 'libnss3', 'libxss1', 'libxtst6', 'xdg-utils', 'libatspi2.0-0', 'libuuid1', 'libsecret-1-0',
  'libgbm1', 'libasound2', 'libdrm2',
]

/** electron-builder 的 Linux 配置：以 package.json 的 build 为底（files / extraResources / protocols 都在那儿），换掉平台段。
 *  与 build_win.mjs 的 builderConfig 同一个思路：变体换应用 id、名字、exe 名、包名；Linux 多三处平台专属：
 *  - linux.icon = resources/icons（electron-builder 只认平台段下的 icon，目录里每个文件必须是 NxN.png）；
 *  - linux.desktop 是扁平的「键 → 值」映射（electron-builder 整张摊平进 [Desktop Entry] 段）：
 *    StartupWMClass 必须与 executableName 逐字相同，否则坞 / 任务栏里聚不到一个图标上；
 *    MimeType 登记 x-scheme-handler/<scheme>：桌面项里没有它，浏览器点 familiar:// 链接就唤不起这个包；
 *  - deb.afterInstall = build/linux-after-install.sh（装完补 chrome-sandbox 的 4755 与桌面库 / 图标缓存）；
 *  - deb.depends = DEB_DEPENDS（见文件顶部的常量说明）：默认集 + libgbm1 / libasound2 / libdrm2，
 *    少了后三个，干净机器上 `dpkg -i` 成功但一起就 `error while loading shared libraries: libgbm.so.1`。
 *  包内 chrome-sandbox 的 4755 由 afterPack（scripts/after-pack.mjs）在载荷阶段就摆正，不依赖 postinst：见 windows/package.json。
 *  protocols[0].schemes = [本档 url_scheme, ...历史别名]：与 Windows 同一条规则，旧链接还要能唤起新包，
 *  别名只登记、不生成（Core 生成链接仍只用 BUILD_INFO.json 的 url_scheme）。 */
export function linuxBuilderConfig(base, v, legacy = [], outDir = join(win, 'release')) {
  const schemes = [v.url_scheme, ...legacy]
  return {
    ...base,
    appId: v.app_id,
    productName: v.product_name,
    executableName: v.exe_name,
    directories: { ...base.directories, output: outDir },
    // 包名跟变体 scheme 走（familiar-linux），与 Windows 的 familiar-windows 同一种连字符写法
    extraMetadata: { name: `${v.url_scheme}-linux`, productName: v.product_name },
    // 起窗时 BrowserWindow 的 icon 读 resources/icon.png；resources/icons 是桌面项与 .deb 的图标源
    files: [...new Set([...(base.files ?? []), 'resources/icon.png', 'resources/icons/**/*'])],
    linux: {
      ...base.linux,
      target: [{ target: 'deb', arch: ['x64'] }, { target: 'AppImage', arch: ['x64'] }],
      icon: 'resources/icons',
      category: 'Utility',
      // .deb 的 Maintainer 字段是必填的（electron-builder 找不到 author 的 email 会直接失败）；发版机可用 PAM_DEB_MAINTAINER 覆盖
      maintainer: process.env.PAM_DEB_MAINTAINER || 'Familiar <familiar@yoliyoli.uk>',  // oss-scan: allow email
      artifactName: '${productName}-${version}-${arch}.${ext}',
      // desktop 直接就是「键 → 值」映射，electron-builder 会把它整张摊平进 [Desktop Entry] 段（多包一层就写出 entry=[object Object]）
      desktop: { StartupWMClass: v.exe_name, MimeType: schemes.map((s) => `x-scheme-handler/${s}`).join(';') },
    },
    deb: { ...base.deb, depends: DEB_DEPENDS, afterInstall: 'build/linux-after-install.sh' },
    protocols: [{ name: v.product_name, schemes }],
  }
}

if (isMain()) {
  const dryRun = args.includes('--dry-run')
  const profileId = opt('--profile') ?? process.env.FAMILIAR_PROFILE ?? 'open'
  process.env.FAMILIAR_PROFILE = profileId // package_core.mjs / build_env.mjs 据此找 profiles/out/<档>.env
  let variants
  try { variants = loadProfile(profileId, repo, dryRun) } catch (e) { console.error(e.message); process.exit(2) }
  const table = variants.windows ?? {}
  const variantId = opt('--variant') ?? opt('--locale') ?? 'zh'
  if (!table[variantId]) { console.error(`档 ${profileId} 的 --variant / --locale 只能是 ${Object.keys(table).join(' / ') || '（没有 windows 段）'}`); process.exit(2) }
  const versionSuffix = variants.version_suffix?.[variantId] ?? ''
  const locale = variantId === 'en' ? 'en' : 'zh'
  const vt = table[variantId]
  const outDir = resolve(opt('--out') ?? join(win, 'release'))
  const version = (process.env.PAM_DISPLAY_VERSION || variants.version_base?.[variantId] || readFileSync(join(repo, 'VERSION'), 'utf8')).trim() + versionSuffix
  try { semver(version) } catch (e) { console.error(e.message); process.exit(2) }  // 版本不合法在构建开头就停，不等到打包最后一步
  const build = Number(process.env.PAM_BUILD || 0)
  if (!Number.isInteger(build) || build < 0) { console.error(`PAM_BUILD=${process.env.PAM_BUILD} 不是非负整数`); process.exit(2) }
  let bootstrap
  // open 档恒不带出厂入口；其余档环境变量优先、其次档的 network.bootstrap
  try { bootstrap = profileId === 'open' ? [] : parseBootstrap(process.env.PAM_BOOTSTRAP ?? variants.network?.bootstrap) } catch (e) { console.error(e.message); process.exit(2) }
  let group = true
  try { group = groupEnabled(process.env.PAM_GROUP) } catch (e) { console.error(e.message); process.exit(2) }
  // 包内 uv（S-UV-BUNDLE）：与 build_win.mjs 同一份定位规则（import 过来，不复制第二份）。
  // 缺了它 = 端上首装要靠联网把 uv 取回来，断网装不上，所以找不到就在这里 exit 2。
  let uv
  try { uv = resolveUv(opt('--uv')) } catch (e) { uv = { error: e.message } }
  // --seed：给了就是离线首装包，不给就是默认的轻量 OTA 包。路径不存在就当场停，别打出一个「以为带种子其实没带」的包。
  const seed = opt('--seed')
  if (seed !== undefined && !(existsSync(seed) && statSync(seed).isFile())) { console.error(`--seed ${seed} 不是一个存在的文件`); process.exit(2) }
  const legacy = legacySchemes(profileId, vt.url_scheme)
  if (dryRun) {
    const cfg = linuxBuilderConfig(pkgBuild(), vt, legacy, outDir)
    console.log(`dry-run：档 ${profileId}，变体 ${variantId}（不 npm ci、不 tsc、不打包）`)
    console.log(`  version      ${version}+${build}`)
    console.log(`  locale       ${locale}；出厂入口 ${bootstrap.join(', ') || '无'}；产物目录 ${outDir}`)
    console.log(`  group        ${group ? '有团队功能（默认）' : '无团队（PAM_GROUP=0：团队入口 / 项目页 / 加入链接兑换整条摘掉）'}`)
    // 包内 uv：dry-run 不打包，只报「会打进哪一份」；找不到只告警，真打包会 exit 2
    console.log(`  uv           ${uv.error ? `未找到（${uv.error}）→ 真打包会在这里 exit 2` : `${uv.path}（来自 ${uv.from}）→ 包内 bin/uv（0755）`}`)
    console.log(`  mode         ${seed ? `离线首装（--seed ${seed}）` : '轻量 OTA（不带 runtime 种子）'}`)
    console.log(`  build_info   variant=${JSON.stringify(variantInfo(vt, legacy))}`)
    console.log(`  legacy       ${legacy.join(', ') || '无（只认本档 scheme）'}（来自 core/src/pam/data/pre_rename_identity.json 的 profile_url_schemes.${profileId}）`)
    console.log(`  exe          ${cfg.executableName}；package ${cfg.extraMetadata.name}；icon ${cfg.linux.icon}`)
    console.log(`  desktop      StartupWMClass=${cfg.linux.desktop.StartupWMClass} MimeType=${cfg.linux.desktop.MimeType}`)
    console.log(`  deb          afterInstall=${cfg.deb.afterInstall} maintainer=${cfg.linux.maintainer}`)
    console.log(`  depends      ${cfg.deb.depends.join(', ')}`)
    console.log(`  depends_note ${cfg.deb.depends.length} 项 = app-builder 内置默认集 9 项 + 实测缺失的 libgbm1 / libasound2 / libdrm2（electron-builder 的 depends 是替换默认集，不是追加）`)
    console.log(`  after_pack   ${cfg.afterPack}（Linux 打包树里 chrome-sandbox 摆 4755；非 Linux 平台直接返回）`)
    console.log(`  targets      ${cfg.linux.target.map((t) => `${t.target}/${t.arch.join(',')}`).join(' + ')}；maintainer 可用 PAM_DEB_MAINTAINER 覆盖`)
    console.log(`  semver       ${semver(version)}（electron-builder 用的三段）`)
    process.exit(0)
  }
  if (uv.error) { console.error(uv.error); process.exit(2) }
  let commit
  try { commit = buildCommit(repo) } catch (e) { console.error(e.message); process.exit(2) }
  if (!commit) { console.error('无法确定源码提交号，归档构建请设置 PAM_COMMIT'); process.exit(2) }
  const run = (cmd, a, extra = {}) => execFileSync(cmd, a, { cwd: win, stdio: 'inherit', env: { ...process.env, ...extra }, shell: /\.cmd$/i.test(cmd) })
  const npx = process.platform === 'win32' ? 'npx.cmd' : 'npx'

  // 依赖变了（package-lock.json 的 sha1 和 node_modules/.lockhash 不同，比如升了 Electron；记号格式与 build_win.mjs 一致）就重装
  const lockHash = createHash('sha1').update(readFileSync(join(win, 'package-lock.json'))).digest('hex')
  const lockMark = join(win, 'node_modules', '.lockhash')
  if (!existsSync(join(win, 'node_modules', '.bin', 'electron-builder')) || (existsSync(lockMark) ? readFileSync(lockMark, 'utf8').trim() : '') !== lockHash) {
    run(process.platform === 'win32' ? 'npm.cmd' : 'npm', ['ci', '--no-audit', '--no-fund', '--registry=https://registry.npmmirror.com'],
      { ELECTRON_MIRROR: process.env.ELECTRON_MIRROR || 'https://npmmirror.com/mirrors/electron/' })
    writeFileSync(lockMark, lockHash + '\n')
  }
  rmSync(join(win, 'dist'), { recursive: true, force: true })
  run(npx, ['tsc'])
  // build-info.json：运行时的身份只认它（src/variant.ts / src/features.ts），缺了会抛错 —— 所以 Linux 包与 Windows 包写同一份结构，
  // 只多不了 nsh（那是 NSIS 的载体，Linux 的同一批常量走 build/variant.linux.config.json 与桌面项）。
  const info = { version, build, commit, notes: process.env.PAM_RELEASE_NOTES || '', locale, bootstrap, group, defaults: variants.defaults ?? {}, variant: variantInfo(vt, legacy) }
  writeFileSync(join(win, 'resources', 'build-info.json'), JSON.stringify(info, null, 1) + '\n')
  // 本机核：与 Windows 的差别只在 --platform（包内 Core/bin 的 uv 命名、启动脚本按平台选）与 --group（缺团队档时拷 web 的 -nogroup 产物）；
  // --seed 有就透传，没有就是轻量 OTA 包。--profile-json 让包里 Core 的新装默认值（seed）与本档一致。
  const coreArgs = [join(here, 'package_core.mjs'), '--platform', 'linux', '--group', group ? '1' : '0', '--locale', locale,
    '--core-version', version, '--profile-json', join(repo, 'profiles', 'out', `${profileId}.json`), '--url-scheme', vt.url_scheme,
    // 包内 uv（S-UV-BUNDLE）：Linux 包里的名字是 bin/uv（没有 .exe），端上首装直接用它
    '--uv', uv.path]
  if (seed) coreArgs.push('--seed', resolve(seed))
  run(process.execPath, coreArgs)
  // seed 模式的收尾硬门禁（P2 回归，与 build_win.mjs 同一处、同一份实现）：种子刚由 package_core 放进
  // Core/runtime-seed.tar.gz，就地验「断网空目录 + ensure --seed-dir + import pam」，不过就 exit 3，不打 .deb / AppImage。
  if (seed) checkSeedOffline(join(win, 'resources', 'Core'), 'linux')
  writeFileSync(join(win, 'build', 'variant.linux.config.json'), JSON.stringify(linuxBuilderConfig(pkgBuild(), vt, legacy, outDir), null, 1) + '\n')
  run(npx, ['electron-builder', '--config', 'build/variant.linux.config.json', '--linux', 'deb', 'AppImage', '--x64', '--publish', 'never',
    `-c.extraMetadata.version=${semver(version)}`, `-c.buildVersion=${build}`], {
    CSC_IDENTITY_AUTO_DISCOVERY: 'false',
    ELECTRON_MIRROR: process.env.ELECTRON_MIRROR || 'https://npmmirror.com/mirrors/electron/',
    ELECTRON_BUILDER_BINARIES_MIRROR: process.env.ELECTRON_BUILDER_BINARIES_MIRROR || 'https://npmmirror.com/mirrors/electron-builder-binaries/',
  })
  console.log(`已构建 ${outDir} 下的 .deb / AppImage（${version}+${build}，${locale}，出厂入口 ${bootstrap.join(', ') || '无'}，`
    + `${group ? '有团队功能' : '无团队功能 build-info.json group=false'}，${seed ? `离线首装包 seed=${seed}` : '轻量 OTA（不带 runtime 种子）'}，包内 uv=${uv.path}）`)
}
