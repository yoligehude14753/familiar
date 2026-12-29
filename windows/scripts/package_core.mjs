#!/usr/bin/env node
// 用途：把 Core/diary 源、uv.lock、web 产物（和可选的 uv.exe）装进 windows/resources/Core，供 electron-builder 当 extraResources 打包；
//       对应 macos/scripts/package_core.sh。不含开发 venv、凭证、任何服务器入口。
// 用法：node scripts/package_core.mjs [--uv <uv 路径>] [--locale zh|en] [--platform win32|linux] [--group 0|1] [--seed <runtime-seed.tar.gz>]
//       [--web <web 产物目录>] [--out <目录>] [--core-version <版本>] [--url-scheme <scheme>] [--wheels]
//       --uv（S-UV-BUNDLE）：打进包的 uv 可执行文件，默认 = 构建机上那一份（PAM_UV_BIN > UV > PATH 里的 uv）。
//       定位规则与 build_win.mjs / build_linux.mjs 同一份（import 过来）。找不到就 exit 2：壳的 uv() 顺序是
//       「包内 Core/bin/uv → 已装 → PATH → 最后才联网取」，包里没有这份文件 = 断网首装必失败，
//       所以不许静默打一份「首装还得联网」的包。拷完逐条自证：存在、是普通文件、POSIX 上 0755。
//       --platform：打给 Win 还是 Linux（包内 uv 叫 uv.exe / uv，wheel 平台标签跟着分）。
//       --group：0 = 无团队版，前端取 web/dist-nogroup / web/dist-en-nogroup，并强校验 version.json 与 resources/build-info.json 的 group 都是这一档。
//       --seed：离线首装模式（种子打进 Core/runtime-seed.tar.gz）；不给 = 默认的轻 OTA（首启按 deps 镜像在线装）。
//       core/BUILD_INFO.json 每个包都写（/v1/health、core.status、导出包、问题报告、自更新判断的版本来源，同 deploy_core.sh / build_app.sh）：不给 --core-version 就用仓库 VERSION，不会写成空
//       先在 web/ 跑 npm run build:zh（或 build:en），这里只复制；--web 默认 zh 用 web/dist、en 用 web/dist-en。
//       --wheels（构建选项，默认关，发版不带）：wheels/ 放这一版依赖的 win_amd64 wheel（打包机上的 uv 下，core/src/pam/core_env.py bundle），完全离线也能升级；
//       不带时本机核按 PyPI → 清华 → 阿里云下，都不通用上一版环境起、联网后后台补装。下不全只告警。
import { spawnSync } from 'node:child_process'
import { accessSync, chmodSync, closeSync, constants, copyFileSync, cpSync, existsSync, mkdirSync, openSync, readFileSync, readSync, rmSync, statSync, writeFileSync } from 'node:fs'
import { basename, dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { buildCommit, buildEnv } from '../../scripts/lib/build_env.mjs'
import { resolvePython, resolveUv } from './build_win.mjs'

const here = dirname(fileURLToPath(import.meta.url))
const repo = resolve(here, '..', '..')
const args = process.argv.slice(2)
const opt = (name) => { const i = args.indexOf(name); return i >= 0 ? args[i + 1] : undefined }
const out = resolve(opt('--out') ?? join(here, '..', 'resources', 'Core'))
const locale = opt('--locale') ?? 'zh'
/** 打给哪个平台：Win 上 uv 叫 uv.exe、wheel 是 win_amd64；Linux 上叫 uv、wheel 是 manylinux 那个标签 */
const platform = opt('--platform') ?? 'win32'
if (!['win32', 'linux'].includes(platform)) { console.error('--platform 只能是 win32 / linux'); process.exit(2) }
/** 打进包的 uv（S-UV-BUNDLE）：定位规则与 build_win.mjs / build_linux.mjs 同一份（import 过来的 resolveUv）：
 *  显式 --uv > PAM_UV_BIN > UV > PATH 里的 uv。找不到就 exit 2 —— 包里没有 uv，端上首装必须先联网把 uv 取回来，
 *  断网就装不上；静默出这样的包正是 S-INSTALL-OFFLINE 那个问题的成因。 */
let uvBin
try { uvBin = resolveUv(opt('--uv')) } catch (e) { console.error(e.message); process.exit(2) }
/** 包内 uv 的文件名：Win 是 uv.exe，Linux 是 uv（src/local-core.ts 按同一个名字找） */
const uvName = platform === 'linux' ? 'uv' : 'uv.exe'
/** 有没有团队功能：不传 = 不校验前端产物自证（手工打包留的口子）；传了就必须两边对得上 */
const groupArg = opt('--group')
if (groupArg !== undefined && !['0', '1'].includes(groupArg)) { console.error('--group 只能是 0 / 1'); process.exit(2) }
const group = groupArg === undefined ? undefined : groupArg === '1'
/** 离线首装的运行时种子（runtime-seed.tar.gz）；不给 = 轻 OTA，首启按 deps 镜像在线装 */
const seed = opt('--seed')
const coreVersion = (opt('--core-version') || (existsSync(join(repo, 'VERSION')) ? readFileSync(join(repo, 'VERSION'), 'utf8') : '')).trim()
if (!coreVersion) { console.error('没有 --core-version，仓库 VERSION 也读不到：不能打出没有版本号的 Core'); process.exit(2) }
const profileJson = opt('--profile-json') // 编译好的配置档（profiles/out/<档>.json）：BUILD_INFO.json 带 profile_id 与 seed
const urlScheme = opt('--url-scheme') // 变体深链 scheme（治理版 familiar-gov；正式版 familiar-official / familiar-official-global；平行版 familiar-par）：Core 生成加入链接用，写进 BUILD_INFO.json；不给就不写（= familiar）
/** 无团队版的前端产物目录在 dist / dist-en 后面加 -nogroup（vite 按 VITE_GROUP 分目录，两种构建互不覆盖） */
const webBuild = (locale === 'en' ? 'dist-en' : 'dist') + (group === false ? '-nogroup' : '')
const webDist = resolve(opt('--web') ?? join(repo, 'web', webBuild))

/** 前端产物的 group 自证（web/vite.config.ts 写的 version.json）：给了 --group 就必须在、且对得上。
 *  对不上 = 拿有团队页面的前端打无团队版（或反过来），用户点进团队入口只会看到空白。 */
function assertWebGroup(dir, want) {
  if (want === undefined) return
  const f = join(dir, 'version.json')
  if (!existsSync(f)) { console.error(`缺少 ${f}：--group 要求前端产物自证这一档（web/ 里 npm run build:${locale}，无团队版带 VITE_GROUP=0）`); process.exit(2) }
  let meta
  try { meta = JSON.parse(readFileSync(f, 'utf8')) } catch (e) { console.error(`${f} 读不出来：${e.message}`); process.exit(2) }
  if (meta?.group !== want) { console.error(`${f} 的 group=${JSON.stringify(meta?.group)} 与 --group=${want ? '1' : '0'} 不一致：前端是按另一档构建的`); process.exit(2) }
  return meta
}

/** 壳的 resources/build-info.json（build_win.mjs 在调本脚本之前写）：给了 --group 就必须在、且对得上。
 *  壳的团队入口、Core 的 PAM_GROUP 都读这一份，它和前端产物必须是同一个答案。 */
function assertBuildInfo(want) {
  if (want === undefined) return
  const f = join(here, '..', 'resources', 'build-info.json')
  if (!existsSync(f)) { console.error(`缺少 ${f}：--group 要求先由 scripts/build_win.mjs 写出这一包的 build-info.json`); process.exit(2) }
  let meta
  try { meta = JSON.parse(readFileSync(f, 'utf8')) } catch (e) { console.error(`${f} 读不出来：${e.message}`); process.exit(2) }
  if ((meta?.group !== false) !== want) { console.error(`${f} 的 group=${JSON.stringify(meta?.group)} 与 --group=${want ? '1' : '0'} 不一致`); process.exit(2) }
  return meta
}

const need = [join(repo, 'core', 'uv.lock'), join(repo, 'core', 'pyproject.toml'), join(repo, 'diary', 'pyproject.toml'), join(webDist, 'index.html')]
for (const f of need) if (!existsSync(f)) { console.error(`缺少 ${f}（web 要先 npm run build:${locale}）`); process.exit(2) }
if (basename(out) !== 'Core') { console.error('输出目录必须名为 Core'); process.exit(2) }
if (!['zh', 'en'].includes(locale)) { console.error('--locale 只能是 zh / en'); process.exit(2) }
if (seed && !existsSync(seed)) { console.error(`没有 ${seed}`); process.exit(2) }
const webInfo = assertWebGroup(webDist, group)
const shellInfo = assertBuildInfo(group)
let commit
try { commit = buildCommit(repo) } catch (e) { console.error(e.message); process.exit(2) }
if (group !== undefined) {
  if (!commit) { console.error('无法确定源码提交号，归档构建请设置 PAM_COMMIT'); process.exit(2) }
  if (shellInfo.commit !== commit || webInfo.sha !== commit) {
    console.error(`提交号不一致，Core=${commit}，壳 build-info.json=${shellInfo.commit}，Web version.json=${webInfo.sha}`)
    process.exit(2)
  }
}

let python, pythonFlags
try { [python, ...pythonFlags] = resolvePython() } catch (e) { console.error(e.message); process.exit(2) }

/** 前 4 字节判可执行文件种类（elf / pe / macho …）：只读 4 字节，不把 40 MB 的 uv 读进内存。
 *  用途只有一个：跨平台出包时把「包里这份 uv 不是目标平台的」喊出来（Mac 上打 .deb 打进的是 Mach-O）。 */
function binaryKind(p) {
  const b = Buffer.alloc(4)
  let fd
  try { fd = openSync(p, 'r'); readSync(fd, b, 0, 4, 0) } catch { return '' } finally { if (fd !== undefined) closeSync(fd) }
  if (b[0] === 0x7f && b[1] === 0x45 && b[2] === 0x4c && b[3] === 0x46) return 'elf'
  if (b[0] === 0x4d && b[1] === 0x5a) return 'pe'
  if (b[0] === 0xcf && b[1] === 0xfa && b[2] === 0xed && b[3] === 0xfe) return 'macho'
  if (b[0] === 0xfe && b[1] === 0xed && b[2] === 0xfa && b[3] === 0xce) return 'macho'
  if (b[0] === 0xca && b[1] === 0xfe && b[2] === 0xba && b[3] === 0xbe) return 'macho-fat'
  return 'other'
}
// 运行期副产物不进包（FIX-PYCACHE-SEAL，同 macos/scripts/package_core.sh 的 CORE_TREE_EXCLUDES）：开发机上跑过一次
// Core / pytest，源码树里就留下 __pycache__/、*.pyc、*.pyo、.pytest_cache/（字节码里还编着打包机的绝对路径）。
// 它们进包 = 包内 Core 树被运行期产物污染（Mac 上直接把 codesign 封印弄坏，Win/Linux 上升级时被整棵树覆盖、白占体积）。
const skip = (src) => !/[\\/](__pycache__|\.venv|\.pytest_cache)([\\/]|$)/.test(src) && !/\.py[co]$/.test(src)
rmSync(out, { recursive: true, force: true })
mkdirSync(join(out, 'core'), { recursive: true })
mkdirSync(join(out, 'diary'), { recursive: true })
cpSync(join(repo, 'core', 'pyproject.toml'), join(out, 'core', 'pyproject.toml'))
cpSync(join(repo, 'core', 'uv.lock'), join(out, 'core', 'uv.lock'))
cpSync(join(repo, 'diary', 'pyproject.toml'), join(out, 'diary', 'pyproject.toml'))
// diary 的 pyproject 声明 license-files = ["LICENSE"]，打包漏了它 uv sync 会在首启直接失败（实测 Windows 冒烟报
// 「project.license-files glob LICENSE did not match any files」）。README 同理是 readme 指向的文件。
for (const f of ['LICENSE', 'README.md']) {
  const p = join(repo, 'diary', f)
  if (existsSync(p)) cpSync(p, join(out, 'diary', f))
}
cpSync(join(repo, 'core', 'src'), join(out, 'core', 'src'), { recursive: true, filter: skip })
cpSync(join(repo, 'diary', 'src'), join(out, 'diary', 'src'), { recursive: true, filter: skip })
// 本机核自己在端上装 / 探推理引擎：pam.model.engines 按 respath.core_dir()/scripts 找这两个脚本。
// 拷贝过来的 mode 跟 umask 走（常常是 644），Linux / Mac 上没执行位 = 「装引擎」永远失败，所以显式 0755。
mkdirSync(join(out, 'core', 'scripts'), { recursive: true })
for (const s of ['install_engine.sh', 'detect_engines.sh']) {
  const src = join(repo, 'core', 'scripts', s)
  if (!existsSync(src)) { console.error(`缺少 ${src}（本机核装引擎要用）`); process.exit(2) }
  cpSync(src, join(out, 'core', 'scripts', s))
  chmodSync(join(out, 'core', 'scripts', s), 0o755)
}
cpSync(webDist, join(out, 'web'), { recursive: true })
// 包内 uv：端上首启装依赖 / 起本机核都用它（src/local-core.ts 的 uv() 优先 Core/bin/uv），Win 叫 uv.exe，Linux 叫 uv。
// 用 copyFileSync 而不是 cpSync：Homebrew 之类装的 uv 是软链（/opt/homebrew/bin/uv → ../Cellar/uv/<ver>/bin/uv），
// cpSync 默认照抄软链（包里只剩一个指向打包机本地目录的悬空链接，端上等于没有 uv，而且这种包看上去「有 bin/uv」最难查），
// 而 cpSync 的 dereference:true 在软链上是直接抛 ERR_FS_EISDIR；copyFileSync 一律读软链目标、写成真文件，正是要的行为。
// 再按 POSIX 惯例摆成 0755（拷过来的 mode 跟 umask 走，常是 0644，Linux 上没执行位 = 装不了依赖）。
const uvOut = join(out, 'bin', uvName)
mkdirSync(join(out, 'bin'), { recursive: true })
copyFileSync(uvBin.path, uvOut)
chmodSync(uvOut, 0o755)
// 拷完自证（存在 + 普通文件 + 非空 + POSIX 执行位）：一样不过就在打包这一步 exit 2，
// 不把一份「端上首装还得联网取 uv」的包交出去。
const st = (() => { try { return statSync(uvOut) } catch { return null } })()
if (!st || !st.isFile() || st.size === 0) { console.error(`包里没能落下可用的 ${uvOut}（来源 ${uvBin.path}）：端上首装要靠这份 uv，停在这里`); process.exit(2) }
if (process.platform !== 'win32') {
  try { accessSync(uvOut, constants.X_OK) } catch { console.error(`${uvOut} 没有执行位（应是 0755）：端上首装会因为执行不了它而失败`); process.exit(2) }
}
// 跨平台出包（Mac 上打 .deb / .exe）时构建机上那一份是构建机的架构：能拷进包、端上却起不来。
// 只告警不失败（跨构建是本仓已验证过的路径），但必须在构建日志里看见。
const uvKind = binaryKind(uvOut)
const uvWant = platform === 'linux' ? 'elf' : 'pe'
if (uvKind !== uvWant && uvKind !== '') {
  console.warn(`警告：包内 ${uvName} 是 ${uvKind} 二进制，而这一包是 ${platform}（期望 ${uvWant}）：跨平台出包只是把它拷进去了，端上执行不了。`
    + '发版请用 --uv / PAM_UV_BIN 指给目标平台那一份 uv。')
}
console.log(`包内 uv：${uvOut}（${(st.size / 1048576).toFixed(1)} MB，${uvKind}，来自 ${uvBin.from}：${uvBin.path}）`)
writeFileSync(join(out, 'locale'), `${locale}\n`)
// 两种首装模式：--seed 是「离线首装」（种子原样打进包，本机核首启原子解压后直接能用）；
// 不给就是默认的「轻 OTA」：包小、首启按 deps 镜像在线装（docs/design/deps-mirror.md）。
// 旧种子一定要先删：换了模式还留着上一版的 tar.gz，端上会拿旧种子去解压。
const seedOut = join(out, 'runtime-seed.tar.gz')
// 种子包的旁证（跨路契约 #5）：内核解压前 1ms 就能判 lock_hash / platform / arch。
// 以前壳为了看一眼 manifest 要先把 tar 解一遍（P2 的 187s 里有 30s 就是这么白的），现在读这一个 400B 的文件。
const seedManifestOut = join(out, 'seed-manifest.json')
rmSync(seedOut, { force: true })
rmSync(seedManifestOut, { force: true })
if (seed) {
  cpSync(seed, seedOut)
  const man = seedManifestOf(seedOut)
  if (man) writeFileSync(seedManifestOut, JSON.stringify(man, null, 1) + '\n')
  console.log(`离线首装：带 runtime-seed（${basename(seed)}${man ? `，seed-manifest.json 已写下 lock_hash=${man.lock_hash} ${man.platform}/${man.arch}` : '，没读出 manifest.json：端上退回解 tar 看' }）`)
} else {
  console.log('轻 OTA：不带离线种子（首启按 deps 镜像在线装）')
}
/** 从种子里读出 manifest.json（core_env.py 的 seed-pack 把它写成 tar 的第一个成员）：打包时把同一份落在 tar 旁边。
 *  用系统 tar 的 -O（打到 stdout）：不解包、不建临时目录。读不出来只告警 —— 老路径（端上解 tar 看 manifest）照样能走，
 *  所以这里不拦住出包（与 --seed 本身的校验是两件事：种子在不在、是不是这一版由 core_env.py 判）。 */
function seedManifestOf(file) {
  const r = spawnSync('tar', ['-xzOf', file, 'manifest.json'], { encoding: 'utf8', windowsHide: true })
  if (r.status !== 0 || !r.stdout) {
    console.warn(`警告：没能从 ${basename(file)} 里读出 manifest.json（${(r.stderr || '').trim().slice(-200) || `退出码 ${r.status}`}）：这个包不带 seed-manifest.json，端上退回解 tar 看`)
    return null
  }
  let man
  try { man = JSON.parse(r.stdout) } catch (e) {
    console.warn(`警告：${basename(file)} 里的 manifest.json 不是 JSON（${e.message}）：不写 seed-manifest.json`)
    return null
  }
  const need = ['lock_hash', 'platform', 'arch', 'python_rel', 'python_version']
  const missing = need.filter((k) => typeof man?.[k] !== 'string' || !man[k])
  if (missing.length) {
    console.warn(`警告：${basename(file)} 的 manifest.json 缺 ${missing.join(' / ')}：不写 seed-manifest.json`)
    return null
  }
  return man
}
// BUILD_INFO.json：版本、sha、深链 scheme；给了 --profile-json 再带配置档的 id 与新装默认值种子（seed，Core 新建 config.toml 时用，见 core/src/pam/conf/profile_seed.py）
const bi = spawnSync(python, [...pythonFlags, join(repo, 'scripts', 'lib', 'write_build_info.py'), join(out, 'core', 'BUILD_INFO.json'), '--version', coreVersion, '--sha', commit,
  ...(urlScheme ? ['--url-scheme', urlScheme] : []), ...(profileJson ? ['--profile-json', resolve(profileJson)] : [])], { stdio: 'inherit' })
if (bi.status !== 0) { console.error('写 core/BUILD_INFO.json 失败'); process.exit(2) }
// 默认 familiar.env：地址与口令的默认内容，由构建配置文件（FAMILIAR_ENV_FILE > 覆盖层 secrets/familiar.env > profiles/out/<档>.env，没有就全是配置表默认值）生成；本机服务第一次启动拷到数据目录，壳在那之前也读这份（src/familiar-env.ts）
const be = buildEnv(repo)
writeFileSync(join(out, 'core', 'familiar.env'), be.defaultEnvText(), { mode: 0o600 })
console.log(`默认 familiar.env：${be.file ? '取自 ' + be.file : '全用配置表默认值'}`)
if (args.includes('--wheels')) {
  // wheel 的平台标签跟着 --platform：win_amd64 的包装不到 Linux 上
  const wheelPlatform = platform === 'linux' ? 'manylinux_2_17_x86_64' : 'win_amd64'
  // 用的是上面定下来的那一份 uv（不靠 PATH 再找一个：构建机上 uv 可能不在 PATH 里，只由 --uv / PAM_UV_BIN 指出来）
  const r = spawnSync(uvBin.path, ['run', '--no-project', '--python', '3.12', 'python', '-I', join(repo, 'core', 'src', 'pam', 'core_env.py'), 'bundle',
    '--project', join(repo, 'core'), '--out', join(out, 'wheels'), '--platform', wheelPlatform], { stdio: 'inherit' })
  if (r.status !== 0) { rmSync(join(out, 'wheels'), { recursive: true, force: true }); console.warn('警告：没能把依赖 wheel 打进安装包，本机核升级后要联网装依赖') }
}
console.log(`已打包 Core：${out}（${platform}，包内 uv=${uvName}）`)
