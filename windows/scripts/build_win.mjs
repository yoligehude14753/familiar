#!/usr/bin/env node
// 用途：构建 Windows 安装包（NSIS 安装向导，能选安装目录，装在当前用户下不要管理员，x64；自定义部分在 build/installer.nsh）：
//       tsc → 写 resources/build-info.json（版本 / build / 更新说明 / 语言 / 出厂入口）和 build/display-version.nsh → 打包本机核（package_core.mjs）
//       → electron-builder --win。在 macOS / Linux 上交叉构建；对应 macos/scripts/build_app.sh。
//       electron-builder 要用 wine 跑 rcedit 写 exe 的图标、版本信息和 asar 校验值：macOS 上它自带 wine，Linux 上要 PATH 里有 64 位 wine（缺了报「wine is required」）。
// 用法：node scripts/build_win.mjs [--profile open|official-cn|official-global|internal|parallel] [--locale zh|en | --variant zh|en|gov] [--platform win32|linux] [--group 0|1] [--seed <runtime-seed.tar.gz>] [--out <安装包路径>]（默认 windows/release/Familiar-Setup-<locale>.exe；gov = 「Familiar 治理版」，FamiliarGov-Setup-zh.exe，
//       只在 internal 档，与正式版并存：另一套应用 id / 安装 GUID / exe 名 / 数据目录 / 本机核端口 / 协议，参数唯一来源 profiles/<档>.toml 的 windows 段）
//   --uv <路径>（S-UV-BUNDLE）：打进包的 uv 可执行文件。默认 = 构建机上那一份（PAM_UV_BIN > UV > PATH 里的 uv），
//     找不到就 exit 2 —— 包里没有 uv，断网首装一定失败（要先联网把 uv 取回来），所以不许静默出这样的包。
//     跨平台出包（Mac 上打 .deb / .exe）要显式指给目标平台那一份，否则打进包的是构建机自己的二进制。
//   --platform（默认 win32）：同一份 Electron 壳出 Windows 或 Linux 包。Linux 走 electron-builder 的 AppImage + deb，
//     不打 NSIS、不写 .exe；两种包的产物名分开，内更新按后缀分辨（src/update.ts 的 PACKAGE_SUFFIXES）。
//   --group 0|1：等同于设 PAM_GROUP（无团队版要先把 web 用 VITE_GROUP=0 构建成 dist-nogroup / dist-en-nogroup）。
//   --seed：离线首装模式，把运行时种子打进包（透传 scripts/package_core.mjs --seed）；不给 = 默认的轻 OTA。
//     给了 --seed 就在 package_core 之后立刻跑 scripts/check_seed_offline.py 的**10 秒断网自证**
//     （seed-manifest 校验 → 单遍解压 → core_env.py ensure --seed-dir → import pam），不过就 exit 3 阻断打包：
//     这一步就是 P2 的回归门，宁可这次构建失败，也不发一个「断网首装必败」的包（0xC0000135 这一类）。
//   --profile（默认环境变量 FAMILIAR_PROFILE，再默认 open）：先调 profiles/compile.py 编译成 profiles/out/<档>.json；官方档与 internal 的 @inject 取自 FAMILIAR_OVERLAY_DIR 覆盖层或 FAMILIAR_INJECT_<键>。非 open 档的所有变体都按档里的标识打包（不用 package.json 里的开源默认值）。
//   地址与口令（分享通道、站点等）：打包时从构建配置文件（FAMILIAR_ENV_FILE > 覆盖层 secrets/familiar.env > profiles/out/<档>.env，没有就用配置表默认值）生成包里的 Core/core/familiar.env，见 docs/config-table.md。
//   /join 登记口令（PAM_RELAY_JOIN_TOKEN）：构建配置文件里没写（或没有这份文件）就是配置表默认的历史兼容口令，包里不会是空口令。
//   PAM_BOOTSTRAP：首次连接种子（逗号或空白分隔的 http(s) 入口，同 Android / macOS）；环境变量优先、其次档的 network.bootstrap；open 档恒为空 = 不带出厂入口，首次打开走分流页。
//   PAM_DISPLAY_VERSION（默认仓库 VERSION）、PAM_BUILD（默认 0 = 不查更新）、PAM_RELEASE_NOTES：写进 build-info.json，设置 › 关于显示、应用内更新按 build 比较。
//   --dry-run：只解析配置档与变体、打印将写进 build-info.json 的 variant 与 electron-builder 的关键配置，不 npm ci、不 tsc、不打包、不写文件。
//   web 产物要先构建好：zh 用 web/dist（npm run build:zh），en 用 web/dist-en（npm run build:en）。
//   没有代码签名证书：安装包未签名，首次打开 SmartScreen 会提示「更多信息 › 仍要运行」。
import { execFileSync, spawnSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { accessSync, constants, copyFileSync, existsSync, mkdirSync, readFileSync, rmSync, statSync, writeFileSync } from 'node:fs'
import { delimiter, dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { buildCommit, buildEnv } from '../../scripts/lib/build_env.mjs'

const here = dirname(fileURLToPath(import.meta.url))
const win = resolve(here, '..')
const repo = resolve(win, '..')
const args = process.argv.slice(2)
const opt = (name) => { const i = args.indexOf(name); return i >= 0 ? args[i + 1] : undefined }
/** 按构建机选 Python 3，不能按打包目标选。PYTHON 可指定带空格的可执行文件路径。 */
export function resolvePython(platform = process.platform, env = process.env, run = spawnSync) {
  const candidates = env.PYTHON ? [[env.PYTHON]] : platform === 'win32'
    ? [['py', '-3'], ['python'], ['python3']]
    : [['python3'], ['python']]
  for (const [exe, ...flags] of candidates) {
    const r = run(exe, [...flags, '-B', '-c', 'import sys; sys.exit(sys.version_info.major != 3)'], { stdio: 'ignore' })
    if (r.status === 0) return [exe, ...flags]
  }
  throw new Error(`找不到可用的 Python 3（已检查 ${candidates.map(c => c.join(' ')).join(', ')}），请用 PYTHON 指定解释器路径`)
}

// compile.py --check 不输出完整 JSON。调用同一套校验和渲染函数，只取公开配置，不读写 profiles/out。
const previewProfile = `
import json, os, runpy, sys
from pathlib import Path
compiler = runpy.run_path(sys.argv[1])
overlay = os.environ.get("FAMILIAR_OVERLAY_DIR")
try:
    doc, missing = compiler["compile_profile"](sys.argv[2], Path(overlay) if overlay else None, check_only=True, allow_missing=False)
    data, _ = compiler["render"](doc, missing)
except compiler["ProfileError"] as error:
    sys.exit(str(error))
print(json.dumps(data))
`

/** 编译配置档并读结果（profiles/compile.py；官方档 / internal 的 @inject 缺了会失败） */
export function loadProfile(id, root = repo, dryRun = false) {
  const [exe, ...flags] = resolvePython()
  const script = join(root, 'profiles', 'compile.py')
  const argv = dryRun ? ['-B', '-c', previewProfile, script, id] : [script, '--profile', id, '--quiet']
  const r = spawnSync(exe, [...flags, ...argv], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'inherit'] })
  if (r.error) throw r.error
  if (r.status !== 0) throw new Error(`配置档 ${id} 编译失败`)
  return JSON.parse(dryRun ? r.stdout : readFileSync(join(root, 'profiles', 'out', `${id}.json`), 'utf8'))
}
const isMain = () => process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)

/** 这个路径是不是「一个真实、能跑的可执行文件」：statSync（不是 lstatSync）跟着软链看，
 *  Homebrew 装的 /opt/homebrew/bin/uv 就是软链，拆开看目标文件还在不在；悬空软链在这里抛错 = 不可用。
 *  POSIX 上再查执行位（拷进包以后是 0755 还是 0644 直接决定端上能不能执行）。 */
const isExecutable = (p) => {
  try {
    if (!statSync(p).isFile()) return false
    if (process.platform !== 'win32') accessSync(p, constants.X_OK)
    return true
  } catch {
    return false
  }
}

/** 构建机上那一份 uv（S-UV-BUNDLE）：端上首装装依赖、起本机核都先试包内 Core/bin/uv（src/local-core.ts 的 uv() 顺序：
 *  包内 → 已装 → PATH → 最后才联网取官方脚本装到数据目录），所以包里必须自带这一份，否则断网首装必失败。
 *  四个来源按序找一个真实可执行的：显式 --uv > PAM_UV_BIN（与 macos/scripts/package_core.sh 同一个变量名）> UV > PATH 里的 uv。
 *  跨平台构建（Mac 上出 .deb / .exe）时 PATH 拿到的是构建机自己的二进制：要出目标平台的包就显式给那一份。
 *  找不到就抛错 —— 调用方不许静默打出一份「首装照样要联网」的包。 */
export function resolveUv(explicit, env = process.env) {
  const tried = []
  const claim = (raw, from) => { tried.push(`${from}=${raw}`); return isExecutable(raw) ? { path: resolve(raw), from } : null }
  if (explicit) {
    const hit = claim(explicit, '--uv')
    if (hit) return hit
    throw new Error(`--uv ${explicit} 不是一个可执行的 uv（不存在 / 是目录 / 没有执行位）`)
  }
  for (const k of ['PAM_UV_BIN', 'UV']) {
    const raw = String(env[k] ?? '').trim()
    if (!raw) continue
    const hit = claim(raw, k)
    if (hit) return hit
  }
  const names = process.platform === 'win32' ? ['uv.exe', 'uv'] : ['uv']
  for (const dir of String(env.PATH ?? env.Path ?? '').split(delimiter).filter(Boolean)) {
    for (const n of names) {
      const p = join(dir, n)
      if (isExecutable(p)) return { path: p, from: `PATH（${dir}）` }
    }
  }
  throw new Error('找不到 uv：包内没有 uv 时断网首装一定失败（端上要先联网把 uv 取回来）。装一个 uv（brew install uv / 官方安装脚本），'
    + '或用 --uv <路径> / PAM_UV_BIN=<路径> 指定；跨平台出包要指目标平台那一份。'
    + `试过：${tried.join('；') || '（没有 --uv / PAM_UV_BIN / UV）'}；PATH=${String(env.PATH ?? env.Path ?? '')}`)
}

/** 变体写进 build-info.json 的字段（运行时 src/variant.ts 读）；正式版不写，运行时取内置默认。
 *  legacy_schemes：本档的历史深链 scheme 别名（只读接受），构建期从身份表注入，源码零字面量（见 legacySchemes）。 */
export const variantInfo = (v, legacy = []) => ({ productName: v.product_name, appId: v.app_id, dataDir: v.data_dir, port: v.port, protocol: v.url_scheme, legacy_schemes: legacy, nsisGuid: v.nsis_guid, otaChannel: v.ota_channel, ...('engine_autosetup' in v ? { engineAutosetup: v.engine_autosetup } : {}), ...('relay_auto' in v ? { relayAuto: v.relay_auto } : {}), ...('public_update' in v ? { publicUpdate: v.public_update } : {}) })

/** scheme 的合法形状：RFC 3986 的 scheme 文法（与 src/variant.ts、src/deep-link.ts 的形状检查同一条） */
const SCHEME_SHAPE = /^[A-Za-z][A-Za-z0-9+.-]{0,31}$/

/** 本档的历史深链 scheme 别名：唯一真源 core/src/pam/data/pre_rename_identity.json 的 profile_url_schemes（档 id → [scheme…]）。
 *  旧包在系统里注册过的那几个 scheme 只存在这张表里（表本身在 ops/ci/check_brand.py 的白名单里），源码与生成物都不写历史字面量：
 *  check_brand.py 对旧品牌名 fail-closed 全仓扫描，ratchet_scheme.py 的深链 scheme 硬编码基线是 0 —— 所以只能构建期注入，
 *  注入两处，用途不同：build-info.json 的 variant.legacy_schemes（**认链接**那一层，variant.ts 读）与
 *  electron-builder 的 protocols[0].schemes（**系统注册**那一层，见 builderConfig）。
 *  表里没有这一档 / 文件读不到 → 空表（只注册当前 scheme），构建不因此失败；与本档主 scheme 重复、非法形状的条目丢掉。
 *  cur 传本档 url_scheme：open 档只该接 open 的历史别名，把别的档的别名注册进来会跟真正那一档的包抢深链。 */
export function legacySchemes(profileId, cur, root = repo) {
  let doc
  try {
    doc = JSON.parse(readFileSync(join(root, 'core', 'src', 'pam', 'data', 'pre_rename_identity.json'), 'utf8'))
  } catch {
    return []
  }
  const raw = doc && typeof doc === 'object' ? (doc.profile_url_schemes ?? {})?.[profileId] : undefined
  const list = Array.isArray(raw) ? raw : []
  const own = String(cur ?? '').trim().toLowerCase()
  const out = []
  for (const item of list) {
    const s = typeof item === 'string' ? item.trim() : ''
    if (SCHEME_SHAPE.test(s) && s.toLowerCase() !== own && !out.includes(s)) out.push(s)
  }
  return out
}

/** electron-builder 配置：正式版就是 package.json 的 build；变体在它上面换应用 id、名字、exe 名、安装 GUID、快捷方式、安装包名、协议。
 *  protocols[0].schemes = [本档 url_scheme, ...legacySchemes]：旧包发出去的链接还要能唤起新包，所以历史别名也要在系统里登记
 *  （只登记、不生成——Core 生成链接仍只用 BUILD_INFO.json 的 url_scheme）。
 *  platform = 'linux' 时换成 AppImage + deb 两种包（没有 NSIS、没有 .exe），图标用 resources/icon.png。 */
export function builderConfig(base, v, legacy = [], platform = 'win32') {
  const common = {
    ...base,
    appId: v.app_id,
    productName: v.product_name,
    executableName: v.exe_name,
    // 包名跟变体 scheme 走（familiar-gov-windows / familiar-official-windows / familiar-par-windows，与 updater_dir 同一种连字符写法）：
    // 不再由 exe_name 小写拼（那会拼出 familiargov-windows、familiarofficialglobal-windows 这种连写）
    extraMetadata: { name: `${v.url_scheme}-windows`, productName: v.product_name },
    protocols: [{ name: v.product_name, schemes: [v.url_scheme, ...legacy] }],
  }
  if (platform === 'linux') {
    return {
      ...common,
      linux: {
        target: [{ target: 'AppImage', arch: ['x64'] }, { target: 'deb', arch: ['x64'] }],
        icon: 'resources/icon.png',
        category: 'Utility',
        artifactName: `${v.installer}.${'${ext}'}`,
      },
    }
  }
  return {
    ...common,
    nsis: { ...base.nsis, guid: v.nsis_guid, shortcutName: v.product_name, uninstallDisplayName: v.product_name, artifactName: `${v.installer}.exe` },
  }
}

/** 写进 NSIS 的变体常量（build/variant.nsh，installer.nsh 引用） */
export const variantNsh = (v) => [['FAMILIAR_DATA_DIR', v.data_dir], ['FAMILIAR_PORT', v.port], ['FAMILIAR_PROTOCOL', v.url_scheme], ['FAMILIAR_UPDATER_DIR', v.updater_dir]]
  .map(([k, x]) => `!define ${k} "${String(x).replace(/[^0-9A-Za-z._-]/g, '')}"`).join('\n') + '\n'

export function parseBootstrap(raw) {
  const urls = []
  for (const value of String(raw ?? '').trim().split(/[,\s]+/)) {
    const url = value.replace(/\/+$/, '')
    if (!url) continue
    let u
    try { u = new URL(url) } catch { u = null }
    if (!u || !['http:', 'https:'].includes(u.protocol) || !u.hostname || u.username || u.password || u.search || u.hash || url.includes('?') || url.includes('#')) {
      throw new Error('PAM_BOOTSTRAP 必须是无凭据、查询参数或片段的 HTTP(S) 入口')
    }
    if (!urls.includes(url)) urls.push(url)
  }
  return urls
}

/** 团队功能开关（PAM_GROUP=0|1，默认 1）：写进 build-info.json 的 "group"，运行期 src/features.ts 只读它、不读 env。
 *  0 / false / off / no = 无团队档（团队入口、项目页、加入链接的兑换整条摘掉）；认不出的值直接失败，不猜。 */
export function groupEnabled(raw) {
  const v = String(raw ?? '').trim().toLowerCase()
  if (!v) return true
  if (['0', 'false', 'off', 'no'].includes(v)) return false
  if (['1', 'true', 'on', 'yes'].includes(v)) return true
  throw new Error(`PAM_GROUP=${raw} 只能是 0 或 1（默认 1）`)
}

/** 写进 NSIS 双引号字符串（build/display-version.nsh）：只留版本号里会有的字符 */
export const nsisString = (s) => String(s).replace(/[^0-9A-Za-z.+_-]/g, '')

// System.dll 会从 KnownFolder 返回的短缓冲区定长越界读取。只替换已核对的首次安装分支。
export function patchMultiUserNsh(source) {
  const eol = source.includes('\r\n') ? '\r\n' : '\n'
  const lines = source.split(eol)
  const macro = lines.indexOf('  !macro setInstallModePerUser')
  const end = lines.indexOf('  !macroend', macro + 1)
  const start = lines.indexOf('    ${else}', macro + 1)
  const original = [
    '      StrCpy $0 "$LocalAppData\\Programs"',
    '      System::Store S',
    '      # Win7 has a per-user programfiles known folder and this can be a non-default location',
    `      System::Call 'SHELL32::SHGetKnownFolderPath(g "\${FOLDERID_UserProgramFiles}", i \${KF_FLAG_CREATE}, p 0, *p .r2)i.r1'`,
    '      ${If} $1 == 0',
    "        System::Call '*$2(&w${NSIS_MAX_STRLEN} .s)'",
    '        StrCpy $0 $1',
    "        System::Call 'OLE32::CoTaskMemFree(p r2)'",
    '      ${endif}',
    '      System::Store L',
    '      StrCpy $INSTDIR "$0\\${APP_FILENAME}"',
  ]
  const safe = '      StrCpy $INSTDIR "$LOCALAPPDATA\\Programs\\${APP_FILENAME}"'
  const matches = body => start + body.length + 1 < end &&
    [...body, '    ${endif}'].every((line, i) => lines[start + 1 + i] === line)
  if (macro < 0 || start <= macro || lines[start - 2] !== '    ${if} $perUserInstallationFolder != ""' ||
      lines[start - 1] !== '      StrCpy $INSTDIR $perUserInstallationFolder' ||
      (!matches(original) && !matches([safe]))) {
    throw new Error('multiUser.nsh: 无法识别 setInstallModePerUser，停止构建')
  }
  if (lines[start + 1] !== safe) lines.splice(start + 1, original.length, safe)
  const patched = lines.join(eol)
  if (patched.includes('&w${NSIS_MAX_STRLEN}')) {
    throw new Error('multiUser.nsh: 仍含 &w${NSIS_MAX_STRLEN}，停止构建')
  }
  return patched
}

/** NSIS / package.json / electron-builder 的 semver 拒绝四段：显示版本 0.4.0.1 取前三段 0.4.0，第四段、变体后缀（-gov.1）与 build 号进 build-info.json 和 display-version.nsh。
 *  格式与 scripts/lib/variant_version.py 的 semver3() 完全一致（唯一权威在那里，windows/test/version.test.mjs 用同一份 scripts/lib/version_cases.json 对表）：x.y.z[.n][-后缀][+build]，每段无前导零。 */
const SEG = '(?:0|[1-9]\\d*)'
const DISPLAY_RE = new RegExp(`^(${SEG})\\.(${SEG})\\.(${SEG})(?:\\.[1-9]\\d*)?(?:-[0-9A-Za-z]+(?:\\.[0-9A-Za-z]+)*)?(?:\\+\\d+)?$`)
export function semver(display) {
  const m = DISPLAY_RE.exec(String(display))
  if (!m) throw new Error(`版本号 ${display} 不是 x.y.z[.n][-后缀][+build]`)
  return m.slice(1, 4).join('.')
}

/** 离线种子的断网自证（P2 回归 / 跨路契约第 5 条）：打完包立刻在隔离临时空目录 + UV_OFFLINE=1 + 无效代理下跑
 *  scripts/check_seed_offline.py（seed-manifest 校验 → 单遍解压 → core_env.py ensure --seed-dir → import pam），
 *  不过就 exit 3 阻断打包 —— 不把「用户断网首装必失败」的包交出去（0xC0000135、种子与 uv.lock 不是一版，
 *  这些在打包机上全都能当场看见，漏到真机就是首装起不来）。
 *  跨平台出包（Mac 上打 win32 / linux 包）时种子目标平台不是本机，脚本自己会大声跳过并告警：那份自证只能在
 *  目标平台上跑（真机 / CI），不是被当成通过了。PAM_PYTHON 可换解释器（默认 python3）。
 *  手工复跑：python3 scripts/check_seed_offline.py --seed-dir windows/resources/Core --platform win32 --keep-stage */
export function checkSeedOffline(seedDir, platform) {
  const py = process.env.PAM_PYTHON || 'python3'
  const script = join(repo, 'scripts', 'check_seed_offline.py')
  // 时间预算按平台给：Windows 的 ensure --seed-dir 要用包内 uv 建真 venv（实测 60s 上下），
  // 拿 POSIX 的 10 秒尺子量必然误杀；PAM_SEED_BUDGET_S 可覆盖（CI/慢机器）。
  const budget = process.env.PAM_SEED_BUDGET_S || (platform === 'win32' ? '120' : '10')
  console.log(`离线种子断网自证：${py} ${script} --seed-dir ${seedDir} --platform ${platform} --budget-s ${budget}`)
  const r = spawnSync(py, [script, '--seed-dir', seedDir, '--platform', platform, '--budget-s', budget], { stdio: 'inherit', env: process.env })
  if (r.error) { console.error(`跑不了离线种子自证（${r.error.message}）：装 python3，或设 PAM_PYTHON=<解释器绝对路径>`); process.exit(2) }
  if (r.status !== 0) {
    console.error(`✗ 离线种子断网自证没过（退出码 ${r.status}）：${seedDir} 里的 runtime-seed.tar.gz + seed-manifest.json `
      + '在断网空目录里解不开、ensure 落不了位，或落位后 import pam 失败 —— 这一包发出去就是用户断网首装失败，停在这里。'
      + `本机手工复跑：${py} ${script} --seed-dir ${seedDir} --platform ${platform} --keep-stage`
      + '（core_env.py 还没接 --seed-dir 的树再加 --legacy-seed，那只是本机排障用的降级路）')
    process.exit(3)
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
  // 打给哪个平台（同一份壳，两种包）：Linux 只有 AppImage / deb，产物名与 Win 的 .exe 分开
  const platform = opt('--platform') ?? 'win32'
  if (!['win32', 'linux'].includes(platform)) { console.error('--platform 只能是 win32 / linux'); process.exit(2) }
  // --group 就是 PAM_GROUP（0|1）：给了就盖过环境变量，写进 build-info.json 的 group，再透传给 package_core 校验前端产物
  const groupArg = opt('--group')
  if (groupArg !== undefined) process.env.PAM_GROUP = groupArg
  const seed = opt('--seed')
  if (seed && !existsSync(seed)) { console.error(`没有 ${seed}`); process.exit(2) }
  const artifact = platform === 'linux' ? `${vt.installer}-${locale}.AppImage` : `${vt.installer}-${locale}.exe`
  const out = resolve(opt('--out') ?? join(win, 'release', artifact))
  const version = (process.env.PAM_DISPLAY_VERSION || variants.version_base?.[variantId] || readFileSync(join(repo, 'VERSION'), 'utf8')).trim() + versionSuffix
  try { semver(version) } catch (e) { console.error(e.message); process.exit(2) }  // 版本不合法在构建开头就停，不等到打包最后一步
  const build = Number(process.env.PAM_BUILD || 0)
  if (!Number.isInteger(build) || build < 0) { console.error(`PAM_BUILD=${process.env.PAM_BUILD} 不是非负整数`); process.exit(2) }
  let bootstrap
  // open 档恒不带出厂入口；其余档环境变量优先、其次档的 network.bootstrap
  try { bootstrap = profileId === 'open' ? [] : parseBootstrap(process.env.PAM_BOOTSTRAP ?? variants.network?.bootstrap) } catch (e) { console.error(e.message); process.exit(2) }
  // 团队功能开关（PAM_GROUP，默认 1）：只有构建期定，写进 build-info.json 的 "group"，运行期 src/features.ts 读它
  let group = true
  try { group = groupEnabled(process.env.PAM_GROUP) } catch (e) { console.error(e.message); process.exit(2) }
  // 包内 uv（S-UV-BUNDLE）：先在这里定位好，--dry-run 也要能看到是哪一份；找不到 = 真打包在 npm ci / tsc 之前就 exit 2，
  // 不浪费一次构建、更不打出一份「断网首装必然失败」的包。
  let uv
  try { uv = resolveUv(opt('--uv')) } catch (e) { uv = { error: e.message } }
  // --dry-run：命令行自证用。打印解析出的变体与 electron-builder 关键配置，之后一行都不执行（不 npm ci、不 tsc、不写 build-info.json、不打包）
  const legacy = legacySchemes(profileId, vt.url_scheme)
  if (dryRun) {
    const pkgBuild = JSON.parse(readFileSync(join(win, 'package.json'), 'utf8')).build
    const cfg = builderConfig(pkgBuild, vt, legacy, platform)
    console.log(`dry-run：档 ${profileId}，变体 ${variantId}（不 npm ci、不 tsc、不打包）`)
    console.log(`  platform     ${platform}${platform === 'linux' ? '（AppImage + deb，不打 NSIS）' : '（NSIS 安装包）'}`)
    console.log(`  version      ${version}+${build}`)
    console.log(`  locale       ${locale}；出厂入口 ${bootstrap.join(', ') || '无'}；输出 ${out}`)
    console.log(`  首装模式     ${seed ? `离线首装（runtime-seed = ${seed}）` : '轻 OTA（不带离线种子，首启按 deps 镜像在线装）'}`)
    // 包内 uv：dry-run 不打包，只报「会打进哪一份」；找不到时只告警不 exit 0 失败（真打包会 exit 2）
    console.log(`  uv           ${uv.error ? `未找到（${uv.error}）→ 真打包会在这里 exit 2` : `${uv.path}（来自 ${uv.from}）→ 包内 bin/${platform === 'linux' ? 'uv' : 'uv.exe'}（0755）`}`)
    console.log(`  group        ${group ? '有团队功能（默认）' : '无团队（PAM_GROUP=0：团队入口 / 项目页 / 加入链接兑换整条摘掉）'}`)
    console.log(`  build_info   variant=${JSON.stringify(variantInfo(vt, legacy))}`)
    console.log(`  legacy       ${legacy.join(', ') || '无（只认本档 scheme）'}（来自 core/src/pam/data/pre_rename_identity.json 的 profile_url_schemes.${profileId}）`)
    console.log(`  variant_nsh  ${variantNsh(vt).trim().split('\n').join(' | ')}`)
    console.log(`  appId        ${cfg.appId}`)
    console.log(`  productName  ${cfg.productName}`)
    console.log(`  exe          ${cfg.executableName}；package ${cfg.extraMetadata.name}；protocol ${cfg.protocols[0].schemes.join(',')}`)
    console.log(platform === 'linux'
      ? `  linux        targets=${cfg.linux.target.map((t) => t.target).join(', ')} artifact=${cfg.linux.artifactName} icon=${cfg.linux.icon}`
      : `  nsis         guid=${cfg.nsis.guid} artifact=${cfg.nsis.artifactName} shortcut=${cfg.nsis.shortcutName}`)
    console.log(`  semver       ${semver(version)}（electron-builder / NSIS 用的三段）`)
    process.exit(0)
  }
  if (uv.error) { console.error(uv.error); process.exit(2) }
  let commit
  try { commit = buildCommit(repo) } catch (e) { console.error(e.message); process.exit(2) }
  if (!commit) { console.error('无法确定源码提交号，归档构建请设置 PAM_COMMIT'); process.exit(2) }
  const run = (cmd, a, extra = {}) => execFileSync(cmd, a, { cwd: win, stdio: 'inherit', env: { ...process.env, ...extra }, shell: /\.cmd$/i.test(cmd) })
  const npx = process.platform === 'win32' ? 'npx.cmd' : 'npx'

  // 依赖变了（package-lock.json 的 sha1 和 node_modules/.lockhash 不同，比如升了 Electron；记号格式同部署主机上的发版脚本）就重装，免得用旧的 node_modules 打出旧 Electron 的包
  const lockHash = createHash('sha1').update(readFileSync(join(win, 'package-lock.json'))).digest('hex')
  const lockMark = join(win, 'node_modules', '.lockhash')
  if (!existsSync(join(win, 'node_modules', '.bin', 'electron-builder')) || (existsSync(lockMark) ? readFileSync(lockMark, 'utf8').trim() : '') !== lockHash) {
    run(process.platform === 'win32' ? 'npm.cmd' : 'npm', ['ci', '--no-audit', '--no-fund', '--registry=https://registry.npmmirror.com'],
      { ELECTRON_MIRROR: process.env.ELECTRON_MIRROR || 'https://npmmirror.com/mirrors/electron/' })
    writeFileSync(lockMark, lockHash + '\n')
  }
  if (platform === 'win32') {
    const template = join(win, 'node_modules/app-builder-lib/templates/nsis/multiUser.nsh')
    const source = readFileSync(template, 'utf8')
    const patched = patchMultiUserNsh(source)
    if (patched !== source) writeFileSync(template, patched)
  }
  rmSync(join(win, 'dist'), { recursive: true, force: true })
  run(npx, ['tsc'])
  // 分享通道 / 站点等地址不进 build-info.json：由 package_core.mjs 把默认 familiar.env（构建配置文件生成）打进包里的 Core/familiar.env，运行时读数据目录里的 familiar.env
  // build-info.json 里的 variant 五档都写（含 open 的 zh/en）：运行时的身份只认它，缺了 src/variant.ts 会抛错，不再按内置默认值跑。
  // electron-builder 的配置五档都由配置档覆盖（见文件末尾的 variant.config.json）：open 的 zh/en 与 package.json 同值，只多出 protocols 里的历史别名。
  // commit：装完之后要能自证这一包是哪个提交打的（llmin 复验时提的：asar 里没有 commit 字段，只能靠外面的 .build.json 对）。
  const info = { version, build, commit, notes: process.env.PAM_RELEASE_NOTES || '', locale, bootstrap, group, defaults: variants.defaults ?? {}, variant: variantInfo(vt, legacy) }
  writeFileSync(join(win, 'resources', 'build-info.json'), JSON.stringify(info, null, 1) + '\n')
  writeFileSync(join(win, 'build', 'variant.nsh'), variantNsh(vt))
  writeFileSync(join(win, 'build', 'display-version.nsh'), `!define FAMILIAR_DISPLAY_VERSION "${nsisString(version)}"\n`)
  // 正式版也要写 core/BUILD_INFO.json（版本 + sha）：不写的话本机核 /v1/health 的 core_version 是空串（11-19 sunny 实测），core.status / 导出包 / 问题报告 / 自更新判断都读不到版本；
  // Core 与壳使用同一发行档的深链协议。
  run(process.execPath, [join(here, 'package_core.mjs'), '--locale', locale, '--core-version', version, '--profile-json', join(repo, "profiles", "out", `${profileId}.json`), '--url-scheme', vt.url_scheme,
    // 平台与团队功能一起交给打包脚本：它据此选包内 uv 的名字 / wheel 平台、web 产物目录（无团队版是 dist-nogroup），
    // 并强校验 version.json 与 build-info.json 的 group 都是这一档；--seed 决定离线首装还是轻 OTA
    '--platform', platform, '--group', group ? '1' : '0', ...(seed ? ['--seed', resolve(seed)] : []),
    // 包内 uv（S-UV-BUNDLE）：上面 resolveUv 定下来的那一份，端上首装不再需要联网取 uv
    '--uv', uv.path])
  // seed 模式的收尾硬门禁（P2 回归）：package_core 刚把种子放进 Core/runtime-seed.tar.gz，就地验一遍
  // 「断网空目录 + ensure --seed-dir + import pam」（10 秒量级），不过就 exit 3，不进 electron-builder ——
  // 宁可这次构建失败，也不要发出一个「断网首装必败」的包。
  if (seed) checkSeedOffline(join(win, 'resources', 'Core'), platform)
  rmSync(join(win, 'release'), { recursive: true, force: true })
  const pkgBuild = JSON.parse(readFileSync(join(win, 'package.json'), 'utf8')).build
  // 五档都写一份 variant.config.json 并 --config 传进去（不再只给非 open 档）。以前 open 的 zh/en 直接走 package.json 的 build，
  // 那条路上 protocols 只有当前 scheme —— 历史别名就注册不上，而 open 档恰好是改名前后差别最明显的那一档。
  // 这份配置与 package.json 逐字段同值（builderConfig 以 package.json 的 build 为底），差别只有 protocols.schemes。
  writeFileSync(join(win, 'build', 'variant.config.json'), JSON.stringify(builderConfig(pkgBuild, vt, legacy, platform), null, 1) + '\n')
  const ebArgs = platform === 'linux'
    // Linux：AppImage（内更新就地原子替换）+ deb（交给系统安装器）。没有 NSIS、没有 .exe、没有安装向导
    ? ['electron-builder', '--config', 'build/variant.config.json', '--linux', 'AppImage', 'deb', '--x64', '--publish', 'never',
      `-c.extraMetadata.version=${semver(version)}`, `-c.buildVersion=${build}`]
    : ['electron-builder', '--config', 'build/variant.config.json', '--win', 'nsis', '--x64', '--publish', 'never',
      `-c.extraMetadata.version=${semver(version)}`, `-c.buildVersion=${build}`,
      `-c.nsis.installerLanguages=${locale === 'en' ? 'en_US' : 'zh_CN'}`]
  run(npx, ebArgs, {
    CSC_IDENTITY_AUTO_DISCOVERY: 'false',
    ELECTRON_MIRROR: process.env.ELECTRON_MIRROR || 'https://npmmirror.com/mirrors/electron/',
    ELECTRON_BUILDER_BINARIES_MIRROR: process.env.ELECTRON_BUILDER_BINARIES_MIRROR || 'https://npmmirror.com/mirrors/electron-builder-binaries/',
  })
  mkdirSync(dirname(out), { recursive: true })
  // Linux 一次出两种包：AppImage 放 --out，deb 放在旁边的同名文件里（内更新与下载页两条都要）
  const produced = platform === 'linux'
    ? [['.AppImage', `${vt.installer}-${locale}.AppImage`], ['.deb', `${vt.installer}-${locale}.deb`]]
    : [['.exe', `${vt.installer}-${locale}.exe`]]
  for (const [ext, name] of produced) {
    const from = join(win, 'release', `${vt.installer}${ext}`)
    const to = resolve(dirname(out), name)
    if (from === to) continue
    if (existsSync(from)) copyFileSync(from, to)
    else if (ext === '.deb') console.warn(`警告：electron-builder 没产出 ${from}（缺 fpm / dpkg，deb 包这一版没打）`)
  }
  console.log(`已构建 ${out}（${version}+${build}，${platform}，${locale}，出厂入口 ${bootstrap.join(', ') || '无'}，${group ? '有团队功能' : '无团队功能 build-info.json group=false'}，包内 uv=${uv.path}）`)
}
