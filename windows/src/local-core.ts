// 「在这台电脑上运行」的独立本机核 win-solo / linux-solo：对应 macOS SoloCore（LocalCore.swift）+ run_core.sh / install_core.py。
// 包内 Core（core/diary 源、uv.lock、web，可选 bin/uv.exe 和 wheels/）→ 没有 uv 就装到数据目录 → uv 装 Python 3.12（policy deps.toml 的 python_mirrors 依次换源）→
// core/src/pam/core_env.py 按锁文件装依赖到 <runtime>/envs/<哈希>（离线种子 → 包里的 wheel → PyPI → 清华 → 阿里云；都不行用上一版的环境，Core 在端上提示一句）→
// pam.conf.deploy_config 写 config → 后台起 pam serve（监听地址由 config.toml 的 [gateway] hosts + lan_auto 决定，127.0.0.1 始终在）→ 等 /v1/health。docs/design/deps-mirror.md
// Runtime（uv / Python / 依赖环境）在机器本地独立目录，不在数据目录里：Windows %LOCALAPPDATA%\Familiar\runtime、Linux ${XDG_DATA_HOME:-~/.local/share}/familiar/runtime，
// 可用 PAM_RUNTIME_DIR 覆盖；老版本放在 $CORE_HOME/runtime 里的那份首次启动搬过去（数据目录会随「加入别处」整体退休进 archive/，几百兆的 Python 不该跟着搬）。
// 启停：Windows 上由本机核看护（core-keeper.ts，同 macOS launchd RunAtLoad + KeepAlive）起和重起，登录后自己起来、不靠壳的窗口；关掉壳 Core 不停。
// 不依赖 Electron，测试里直接调。
import { spawn, spawnSync, SpawnOptions } from 'node:child_process'
import { createHash, createPrivateKey, createPublicKey } from 'node:crypto'
import { accessSync, appendFileSync, closeSync, constants, existsSync, mkdirSync, mkdtempSync, openSync, readFileSync, readSync, readdirSync, renameSync, rmSync, statSync, writeFileSync } from 'node:fs'
import { lstat, readFile, readdir } from 'node:fs/promises'
import { request as httpRequest, type ClientRequest, type IncomingMessage } from 'node:http'
import { request as httpsRequest } from 'node:https'
import { connect } from 'node:net'
import { homedir, tmpdir, userInfo } from 'node:os'
import * as path from 'node:path'
import { GROUP_ENABLED } from './features'
import { VARIANT } from './variant'
import {
  FIREWALL_ALLOW_APP_HINT, FIREWALL_DROP_BLOCK_ENV, FIREWALL_RULE_NAME, firewallEnsureScript, firewallVerdict,
  parseFirewallAfterState, parseFirewallState, planFirewall, resolveCoreProgram,
} from './firewall'

export const SOLO_NODE = 'win-solo'
/** Linux 上同一个本机核的 core_id（Core 侧 deploy_config.SOLO_NODES 认这两个名字）；除 id 外与 win-solo 完全同构 */
export const LINUX_SOLO_NODE = 'linux-solo'
export const SOLO_NODES = [SOLO_NODE, LINUX_SOLO_NODE]
/** 这台机器的本机核叫什么（Linux 装出来的包报 linux-solo，其它平台照旧 win-solo） */
export const soloNode = (platform: NodeJS.Platform): string => (platform === 'linux' ? LINUX_SOLO_NODE : SOLO_NODE)
/** 端口的来源：壳自己的 env / 数据目录里的配置（见排障文档条），运行期以它为准 */
export const PORT_ENV = 'PAM_PORT'

/** 这一份运行期用的端口：PAM_PORT 优先，build-info.json 的 variant.port 只是默认值。
 *  以前端口是编译期常量（每个实例都抢同一个 18820）：同一台机器上两个不同 PAM_HOME 的 Familiar 必然互相抢端口，
 *  抢输的那个还会把自己的「清理残留核」当成清理自己的（P1：heyi-public 上误停了日常实例的 core）。
 *  形状不对（不是 1–65535 的整数）不静默回落：说一句再用默认值，免得又是一次「两个实例抢同一个端口」而没人知道。 */
export function soloPort(base: Record<string, string | undefined> = process.env): number {
  const raw = (base[PORT_ENV] ?? '').trim()
  if (!raw) return VARIANT.port
  const n = Number(raw)
  if (Number.isInteger(n) && n >= 1 && n <= 65535) return n
  console.warn(`${PORT_ENV}=${raw} 不是 1–65535 的端口号：这一份用默认端口 ${VARIANT.port}`)
  return VARIANT.port
}

export function soloUrl(port: number): string {
  return `http://127.0.0.1:${port}`
}

/** core.json 里核自己写的监听端口（core/src/pam/runtime/core_lock.py 的持有者信息：pid / role / port）；读不到、老核没写 = undefined。
 *  壳用它判断「我等的那一头」和「正在答话的那一头」是不是一个（D-3：壳按 PAM_PORT=28610 等，核却在 18820） */
export function coreJsonPort(json: string): number | undefined {
  try {
    const n = Number((JSON.parse(json) as { port?: unknown }).port)
    return Number.isInteger(n) && n >= 1 && n <= 65535 ? n : undefined
  } catch { return undefined }
}

/** PAM_PORT 和「正在跑的本机核」对不上时的解释（没有对不上返回 null）。
 *  V4 现场的成因：起核的不是设了 PAM_PORT 的那只壳，而是登录自启的看护（HKCU Run 的值带不了环境变量），
 *  核按 build-info 的默认端口起来；壳一直等自己那个端口，落到加载失败。这里说清下一步该怎么做，不留一个哑等 30 秒。 */
export function portMismatchHint(expect: number, reported: number | undefined): string | null {
  if (reported === undefined || reported === expect) return null
  return `本机 Familiar 监听的是 ${reported}，这一份壳按 ${PORT_ENV}=${expect} 在等：起核的是登录时拉起的看护，`
    + `它的环境里没有 ${PORT_ENV}（登录自启的 Run 值带不了环境变量）。要用别的端口：先结束正在跑的那只看护，再带 ${PORT_ENV} 起壳。`
}

/** 这一份 layout 的端口：layout.port 显式给了就用它（打包脚本、测试替身），否则按 env 的 PAM_PORT */
export function layoutPort(l: CoreLayout, env: Record<string, string | undefined> = process.env): number {
  return l.port !== undefined && l.port > 0 ? l.port : soloPort(env)
}

/** build-info 里的端口（默认值；运行期端口见 soloPort / layoutPort） */
export const SOLO_PORT = VARIANT.port
export const SOLO_URL = soloUrl(soloPort())

/** 仅用于本机核路由。IPC、权限和请求头仍按浏览器真实 origin 隔离。 */
export function isLocalCoreUrl(url: string | null): boolean {
  if (!url) return false
  try {
    const target = new URL(url)
    if (target.hostname === 'localhost') target.hostname = '127.0.0.1'
    return target.origin === SOLO_URL
  } catch { return false }
}
const PROGRESS_EVERY_MS = 3000
const UV_INSTALLER = 'https://astral.sh/uv/install.ps1'
const UV_INSTALLER_SH = 'https://astral.sh/uv/install.sh'
/** 安装中途 Familiar 被杀 / 退出后，记号文件多久内还算「上次没装完」：超过就当是很久以前的残留，不自动接着装 */
export const INTERRUPTED_WITHIN_MS = 30 * 60 * 1000
/** uv python install 卡多久算这个源不行（policy deps.toml 的 slow_window_s / slow_min_kbps，与 core_env.py 装依赖那一步同一套默认值） */
const SLOW_WINDOW_S = 60
const SLOW_MIN_KBPS = 30

/** 安装失败的详情（页面「查看详情」直接给用户看）跟着这份包的语言：en 包不能出现中文。壳启动时按界面语言设（main.ts），默认 zh（测试、开发） */
let LANG: 'zh' | 'en' = 'zh'
export function setInstallLang(l: string | undefined): void { LANG = l === 'en' ? 'en' : 'zh' }
const L = (zh: string, en: string) => (LANG === 'en' ? en : zh)

export interface CoreLayout {
  runtime: string // 包内 Core 目录
  home: string // 数据目录（PAM_HOME）
  platform: NodeJS.Platform
  /** 这一份实例的端口（不给就按 env 的 PAM_PORT，再没有就是 build-info 的默认值）：同机两个 PAM_HOME 各用各的 */
  port?: number
  /** 机器本地 Runtime 根（uv / Python / 依赖环境）：不给就按平台默认（PAM_RUNTIME_DIR 优先）。打包脚本、测试显式给 */
  runtimeDir?: string
  /** 这份包的 build 号（build-info.json）：起 Core 时记进 core-build，看护据此在更新后把旧代码的 Core 换掉 */
  build?: number
}

export interface Command { cmd: string; args: string[]; env: Record<string, string> }

const exe = (p: NodeJS.Platform, name: string) => (p === 'win32' ? `${name}.exe` : name)
const join = (p: NodeJS.Platform, ...parts: string[]) => (p === 'win32' ? path.win32 : path.posix).join(...parts)

export function defaultHome(userHome: string, platform: NodeJS.Platform, dataDir = VARIANT.dataDir): string {
  return join(platform, userHome, dataDir)
}

/** 显式指定机器本地 Runtime 的位置（打包脚本、测试替身、用户把 Runtime 放到别的盘） */
export const RUNTIME_DIR_ENV = 'PAM_RUNTIME_DIR'

/** 机器本地 Runtime 根：Windows %LOCALAPPDATA%\Familiar\runtime、Linux ${XDG_DATA_HOME:-~/.local/share}/familiar/runtime。
 *  为什么不放数据目录（PAM_HOME）里：「加入别处的 Familiar」会把整个数据目录退休进 archive/ 再重装，uv / Python / 依赖环境
 *  是这台机器的一份，跟着搬走就得重下几百兆；Core 侧 retire.py 也只管数据。 */
export function defaultRuntimeDir(platform: NodeJS.Platform = process.platform, env: Record<string, string | undefined> = process.env): string {
  const j = (...parts: string[]) => join(platform, ...parts)
  const own = (env[RUNTIME_DIR_ENV] ?? '').trim()
  if (own) return own
  if (platform === 'win32') return j(env.LOCALAPPDATA || j(env.USERPROFILE || '', 'AppData', 'Local'), VARIANT.productName, 'runtime')
  if (platform === 'darwin') return j(env.HOME || homedir(), 'Library', 'Application Support', VARIANT.productName, 'runtime')
  return j(env.XDG_DATA_HOME?.trim() || j(env.HOME || homedir(), '.local', 'share'), 'familiar', 'runtime')
}

/** 这台机器上 Runtime 的根（uv、Python、envs、deps-status.json 都在它下面） */
export function runtimeRoot(l: CoreLayout): string {
  return l.runtimeDir || defaultRuntimeDir(l.platform)
}

export function paths(l: CoreLayout) {
  const j = (...parts: string[]) => join(l.platform, ...parts)
  const rt = runtimeRoot(l)
  return {
    /** 机器本地 Runtime 根（uv / Python / envs / deps-status.json 都在这下面） */
    runtime: rt,
    bundledUv: j(l.runtime, 'bin', exe(l.platform, 'uv')),
    installedUv: j(rt, 'bin', exe(l.platform, 'uv')),
    uvInstallDir: j(rt, 'bin'),
    project: j(l.runtime, 'core'),
    lock: j(l.runtime, 'core', 'uv.lock'),
    coreEnv: j(l.runtime, 'core', 'src', 'pam', 'core_env.py'),
    policy: j(l.runtime, 'core', 'src', 'pam', 'prompts', 'policies', 'deps.toml'),
    policyOverride: j(l.home, 'design', 'policies', 'deps.toml'),
    wheels: j(l.runtime, 'wheels'),
    /** 打包期 --seed 打的离线种子：首装不联网（core_env.py ensure --seed 原子解压） */
    seed: j(l.runtime, 'runtime-seed.tar.gz'),
    /** 种子包的旁证（400B，与 tar 里 manifest.json 一致，由 windows/scripts/package_core.mjs 写在同目录）：
     *  1ms 读出 lock_hash / platform / arch，判断「这份种子是不是这一版、这台机器的」，不必先解一遍 tar 才知道（P2） */
    seedManifest: j(l.runtime, 'seed-manifest.json'),
    envRuntime: rt,
    envs: j(rt, 'envs'),
    depsStatus: j(rt, 'deps-status.json'),
    uvCache: j(rt, 'uv-cache'),
    pythonDir: j(rt, 'python'),
    /** 字节码缓存（PYTHONPYCACHEPREFIX）：绝不落进包内 Core 树（FIX-PYCACHE-SEAL，同 macos/scripts/run_core.sh） */
    pycache: j(rt, 'pycache'),
    /** 老版本的 Runtime 位置（$CORE_HOME/runtime）：首次启动搬出去，免得用户重下 Python */
    legacyRuntime: j(l.home, 'runtime'),
    web: j(l.runtime, 'web'),
    locale: j(l.runtime, 'locale'),
    config: j(l.home, 'config.toml'),
    log: j(l.home, 'pam-core.log'),
    /** Core 自己写、自己轮转的那一份日志（core/src/pam/cli.py 的 _log_to_file）。pam-core.log 归壳：Core 是
     *  `cmd /c "… >> pam-core.log"` 起的，cmd 的重定向一直占着文件，Core 截不断它。阶段标记（STEP:…）两份都可能出现，
     *  壳两个都读、取最后写过的那个 */
    coreLog: j(l.home, 'logs', 'core.log'),
    /** prepare() 干完（配置写完 + 防火墙处理过）之后落的幂等标记：start() 判 stale 时先看它，一致就不再白跑一遍
     *  deploy_config + PowerShell（llmin 真机日志 21-familiar-offline-run.log 里两轮，白等约 11s） */
    prepared: j(l.home, 'prepared.json'),
    pid: j(l.home, 'pam-core.pid'),
    /** Core 自己写的持有者（core/src/pam/runtime/core_lock.py：pid / role / port） */
    coreJson: j(l.home, 'core.json'),
    build: j(l.home, 'core-build'),
    /** 上一次 Core 因权限类错误退出的状态（W5：看护 / 壳 / splash 跨进程读它，成功 serving 后清掉） */
    failure: j(l.home, 'core-failure.json'),
    installLog: j(l.home, 'install-failures.log'),
    installing: j(l.home, 'install-running.json'),
    retired: j(l.home, 'retired.json'),
  }
}

/** host_id 是 16 位小写 base32（core keys.py）；设备绑定的 host_id 和本机核 /v1/health 报的对不上才算「是另一个 Familiar」。任何一边没有 / 形状不对都不算（老核、没绑定）。
 *  同 macOS LocalBinding.swift / web lib/binding.ts / Core auth.check_bound */
export const hostIdOk = (s: unknown): s is string => typeof s === 'string' && /^[a-z2-7]{16}$/.test(s.toLowerCase())
export function hostMismatch(bound: unknown, got: unknown): boolean {
  return hostIdOk(bound) && hostIdOk(got) && (bound as string).toLowerCase() !== (got as string).toLowerCase()
}

/** 数据目录里留在原地的文件（同 Core retire.py STAY）：标记、存档、数据目录锁、持有者信息、日志 */
const RETIRE_STAY = new Set(['retired.json', 'archive', 'core.lock', 'core.json', 'pam-core.log', 'pam-core.pid', 'logs'])

/** 退休一个数据目录（同 Core retire.py）：数据移进 <dir>/archive/retired-<时间>/，写 retired.json，不删；之后 pam serve 看到标记不再起。
 *  调用方先停掉用这个目录的 Core。已退休过只更新去向，不再移、不嵌套。返回存档目录名 */
export function retireDir(dir: string, to: string, nowMs: number = Date.now()): string {
  mkdirSync(dir, { recursive: true })
  const marker = path.join(dir, 'retired.json')
  let archive = ''
  let moved: string[] = []
  try {
    const old = JSON.parse(readFileSync(marker, 'utf8')) as { archive?: unknown; moved?: unknown }
    archive = typeof old.archive === 'string' ? old.archive : ''
    moved = Array.isArray(old.moved) ? old.moved.filter((x): x is string => typeof x === 'string') : []
  } catch {
    const d = new Date(nowMs), p2 = (n: number) => String(n).padStart(2, '0')
    archive = `retired-${d.getUTCFullYear()}${p2(d.getUTCMonth() + 1)}${p2(d.getUTCDate())}-${p2(d.getUTCHours())}${p2(d.getUTCMinutes())}${p2(d.getUTCSeconds())}`
    const dest = path.join(dir, 'archive', archive)
    mkdirSync(dest, { recursive: true })
    for (const name of readdirSync(dir).sort()) {
      if (RETIRE_STAY.has(name)) continue
      renameSync(path.join(dir, name), path.join(dest, name))
      moved.push(name)
    }
  }
  writeFileSync(marker, JSON.stringify({ v: 1, at: nowMs, to, why: 'joined', archive, moved }), { mode: 0o600 })
  return archive
}

/** 拒绝的数据目录：旧 ~/.pam（HA 快照会覆盖独立核数据，同 run_core.sh） */
export function checkHome(home: string, userHome: string, platform: NodeJS.Platform): void {
  const p = platform === 'win32' ? path.win32 : path.posix
  const norm = (s: string) => (platform === 'win32' ? p.resolve(s).toLowerCase() : p.resolve(s))
  if (norm(home) === norm(p.join(userHome, '.pam'))) throw new Error(L('拒绝使用旧 ~/.pam 当这台电脑上的 Familiar 数据目录', 'Familiar cannot use the legacy ~/.pam folder to store data on this computer.'))
}

/** 把老位置（数据目录里的 runtime/）整体搬到机器本地：装好的 Python 与已 .ready 的依赖环境不用重下。
 *  只搬新位置还没有的那些条目；搬家跨卷 / 文件正被占就留着下次再搬（不复制几百兆）。返回搬过去的条目名。 */
export function migrateRuntime(from: string, to: string): string[] {
  if (path.resolve(from) === path.resolve(to)) return []
  let names: string[]
  try { names = readdirSync(from) } catch { return [] }
  mkdirSync(to, { recursive: true })
  const moved: string[] = []
  for (const name of names.sort()) {
    const dst = path.join(to, name)
    if (existsSync(dst)) continue
    try {
      renameSync(path.join(from, name), dst)
      moved.push(name)
    } catch { /* 跨卷 / 正被占：下次启动再搬 */ }
  }
  return moved
}

export function coreEnv(l: CoreLayout, base: Record<string, string | undefined>, group: boolean = GROUP_ENABLED): Record<string, string> {
  const p = paths(l)
  const env: Record<string, string> = {}
  for (const [k, v] of Object.entries(base)) if (v !== undefined && !['PAM_HA_CONFIG', 'UV_PROJECT_ENVIRONMENT', 'VIRTUAL_ENV'].includes(k)) env[k] = v
  Object.assign(env, {
    PAM_HOME: l.home,
    PAM_NODE_ID: soloNode(l.platform),
    PAM_STANDALONE: '1',
    // 端口读回来：这一份实例实际用哪个端口由 PAM_PORT 说了算，build-info 的 port 只是它没写时的默认值
    [PORT_ENV]: String(layoutPort(l, base)),
    // Runtime 在机器本地（不是数据目录）：Core 的 deps_status.py 只认这个变量，壳与它必须指同一个文件
    PAM_DEPS_STATUS: p.depsStatus,
    PAM_RUNTIME_DIR: p.runtime,
    // 后台补装好依赖、闲了计划内重启时（core deps_status.py）：壳不看着 Core，由 Core 自己起接班进程，pid 写回这里、输出接到同一个日志
    PAM_SELF_RESTART: '1',
    PAM_PID_FILE: p.pid,
    PAM_CORE_LOG: p.log,
    UV_CACHE_DIR: p.uvCache,
    UV_PYTHON_INSTALL_DIR: p.pythonDir,
    PYTHONPATH: [join(l.platform, l.runtime, 'core', 'src'), join(l.platform, l.runtime, 'diary', 'src')].join(l.platform === 'win32' ? ';' : ':'),
    PYTHONUTF8: '1',
    // 字节码缓存别写进包内 Core 树（FIX-PYCACHE-SEAL）：PYTHONPATH 指着 resources/Core 里的源码，Core 一跑就在那里
    // 生成 __pycache__/*.pyc——那是安装包（extraResources / 签名封印）的范围：Mac 上直接把 codesign 的封印弄坏，
    // Windows / Linux 上则让包内文件被运行期改写（升级时被整棵树覆盖、sha 对不上、还白占空间）。
    // 落到机器本地 Runtime 下（与 uv-cache / python 同根，不进数据目录），二次导入照样有缓存。同 macos/scripts/run_core.sh。
    PYTHONPYCACHEPREFIX: p.pycache,
    // 构建变体（features.GROUP_ENABLED ← build-info.json 的 group）：Core 只认环境变量 PAM_GROUP（conf/group_variant.py，唯一判定处）。
    // 端上把团队入口摘了、却让包内 Core 还装配着整组 Group，就是「界面上没有、接口还在」—— 所以这一份构建的值必须由壳传下去，
    // 并且放在 base 之后（覆盖继承来的同名变量：这是构建级事实，不是用户偏好，也不该被子进程环境里的残留改掉）。
    PAM_GROUP: group ? '1' : '0',
  })
  return env
}

/** policy deps.toml 的 python_mirrors（覆盖文件写了就用它的）；空串 = uv 默认源。同 run_core.sh python_mirrors */
export function pythonMirrors(...tomls: (string | undefined)[]): string[] {
  for (const t of tomls) {
    const line = t?.split(/\r?\n/).find((x) => /^python_mirrors\s*=/.test(x))
    if (line) return [...line.matchAll(/"([^"]*)"/g)].map((m) => m[1])
  }
  return ['']
}

/** policy 里的单值键（字符串 / 数字），覆盖文件写了就用它的 */
export function policyValue(key: string, ...tomls: (string | undefined)[]): string | undefined {
  for (const t of tomls) {
    const line = t?.split(/\r?\n/).find((x) => new RegExp(`^${key}\\s*=`).test(x))
    if (line) return line.replace(/^[^=]*=\s*/, '').replace(/\s+#.*$/, '').replace(/^"(.*)"$/, '$1').trim()
  }
  return undefined
}

/** 取 url 的前 nbytes 字节（Range），timeoutMs 为止；返回字节/秒，一个字节都没取到返回 -1 */
export async function measureSpeed(url: string, nbytes: number, timeoutMs: number): Promise<number> {
  const ac = new AbortController()
  const t0 = Date.now()
  const timer = setTimeout(() => ac.abort(), timeoutMs)
  let got = 0
  try {
    const r = await fetch(url, { headers: { Range: `bytes=0-${nbytes - 1}` }, signal: ac.signal, redirect: 'follow' })
    if (!r.ok || !r.body) return -1
    const reader = r.body.getReader()
    while (got < nbytes) {
      const { done, value } = await reader.read()
      if (done) break
      got += value.byteLength
    }
    void reader.cancel().catch(() => {})
  } catch { /* 超时 / 断了：按已取到的算 */ } finally {
    clearTimeout(timer)
  }
  return got > 0 ? got / Math.max((Date.now() - t0) / 1000, 0.001) : -1
}

/** python_mirrors 按实测速度排（同 core_env.py 给依赖选源、run_core.sh python_ranked）：同时各取 <源>/<probe> 的前 nbytes 字节，
 *  快的先下；取不到的排最后（Node 的 fetch 不走系统代理，uv 可能走得通，不直接扔掉）；一样快按原顺序。空串 = uv 默认源（def） */
export async function rankPythonMirrors(mirrors: string[], def: string, probe: string, nbytes: number, timeoutMs: number,
                                        measure: (url: string, n: number, ms: number) => Promise<number> = measureSpeed): Promise<string[]> {
  const speeds = await Promise.all(mirrors.map((m) => measure(`${(m || def).replace(/\/+$/, '')}/${probe}`, nbytes, timeoutMs).catch(() => -1)))
  return mirrors.map((m, i) => ({ m, i, s: speeds[i] })).sort((a, b) => b.s - a.s || a.i - b.i).map((x) => x.m)
}

/** 目录里所有文件的字节数（异步，不卡主进程）；目录不在算 0 */
export async function dirBytes(d: string): Promise<number> {
  let total = 0
  let names: string[]
  try { names = await readdir(d) } catch { return 0 }
  for (const n of names) {
    const f = path.join(d, n)
    try {
      const st = await lstat(f)
      total += st.isDirectory() ? await dirBytes(f) : st.size
    } catch { /* 装的过程中文件会被挪走 */ }
  }
  return total
}

export function pythonFindCommand(uv: string, env: Record<string, string>): Command {
  return { cmd: uv, args: ['python', 'find', '--managed-python', '--no-python-downloads', '3.12'], env }
}

export function pythonInstallCommand(uv: string, env: Record<string, string>, mirror: string): Command {
  const e = { ...env }
  if (mirror) e.UV_PYTHON_INSTALL_MIRROR = mirror
  return { cmd: uv, args: ['python', 'install', '--no-bin', '3.12'], env: e }
}

/** PATH 里找可执行文件（纯 Node，不 spawn `which`）：Linux 上多半已经装过 uv，能直接用就别再下一遍 */
export function findOnPath(name: string, platform: NodeJS.Platform = process.platform, env: Record<string, string | undefined> = process.env): string | undefined {
  const sep = platform === 'win32' ? ';' : ':'
  const exts = platform === 'win32' ? ['', '.exe', '.cmd', '.bat'] : ['']
  const dirs = (env.PATH ?? env.Path ?? '').split(sep)
  for (const dir of dirs) {
    if (!dir) continue
    for (const ext of exts) {
      const f = join(platform, dir, name + ext)
      if (existsSync(f)) return f
    }
  }
  return undefined
}

/** Python 一律 UTF-8 模式：Windows 默认按本地代码页（GBK）读写文本，-I 时环境变量 PYTHONUTF8 不生效 */
const UTF8 = ['-X', 'utf8']

/** core_env.py ensure：stdout 一行是这次起 Core 用的 python。-I：脚本在 pam/ 里，不能把同目录的 locale.py 当成标准库 */
export function ensureEnvCommand(l: CoreLayout, python: string, uv: string, env: Record<string, string>,
                                opts: { wheels: boolean; seed?: string; seedDir?: string }): Command {
  const p = paths(l)
  const args = [...UTF8, '-I', p.coreEnv, 'ensure', '--uv', uv, '--project', p.project, '--runtime', p.envRuntime, '--policy-override', p.policyOverride]
  if (opts.wheels) args.push('--wheels', p.wheels)
  // 首装带了离线种子（打包期 --seed 打的 Core/runtime-seed.tar.gz）：core_env.py 原子解压、0 网络；
  // 没种子就什么都不加，走 deps-mirror（wheels → 镜像）那条老路
  if (opts.seed) args.push('--seed', opts.seed)
  // 单遍落位（P2）：种子已经由本文件用系统 tar 一次解到 runtime/envs/<哈希>.stage，core_env.py 只把解好的树搬进环境
  // （--seed 那一支会让它再解一遍 tar：187s 里最贵的那一遍就是白解的）。两个都给时 --seed-dir 优先（core_env.py 那边同口径）。
  if (opts.seedDir) args.push('--seed-dir', opts.seedDir)
  return { cmd: python, args, env }
}

/** 离线种子的 manifest.json（core_env.py 的 seed_pack 写的）。lock_hash 就是 <runtime>/envs/<哈希> 那个目录名：
 *  壳不需要自己算 uv.lock 的哈希，照它找上一版装好的环境、判断种子是不是这一版依赖 */
export interface SeedManifest { lock_hash: string; platform: string; arch: string; python_rel: string; python_version: string }

/** manifest.json 读成结构；读不出 / 缺字段一律 undefined——种子用不上是正常分支（回退在线安装），不该抛 */
export function parseSeedManifest(json: string | undefined): SeedManifest | undefined {
  let raw: Record<string, unknown>
  try { raw = JSON.parse(json ?? '') as Record<string, unknown> } catch { return undefined }
  if (!raw || typeof raw !== 'object') return undefined
  const str = (v: unknown) => (typeof v === 'string' ? v.trim() : '')
  // lock_hash 只用来拼 <runtime>/envs/<哈希> 这个目录名：形状不对就当种子读不出来，别让它变成一段路径
  const lock = str(raw.lock_hash)
  if (!/^[0-9a-f]{4,64}$/i.test(lock)) return undefined
  // python_rel 是 tar 里的相对路径（python/bin/python3.12，Windows 是 python/python.exe）：绝对路径 / .. 都当读不出来
  const rel = str(raw.python_rel)
  if (!rel.startsWith('python/') || rel.startsWith('/') || rel.split('/').includes('..')) return undefined
  const platform = str(raw.platform), arch = str(raw.arch)
  if (!platform || !arch) return undefined
  return { lock_hash: lock, platform, arch, python_rel: rel, python_version: str(raw.python_version) }
}

/** 种子的 arch 是 platform.machine()（Windows 报 AMD64、Linux 报 x86_64、Mac 报 arm64），进程报的是 process.arch（x64 / arm64）：
 *  两套名字对不上就当种子不是这台机器的。core_env.py 的 _seed_install 判的是同一件事，这里提前判只是为了不白解几百兆 */
const ARCH_ALIASES: Record<string, string[]> = {
  x64: ['x86_64', 'amd64', 'x64'],
  arm64: ['arm64', 'aarch64'],
  ia32: ['x86', 'i386', 'i686'],
}
export function seedArchOk(arch: string, processArch: string = process.arch): boolean {
  const a = arch.trim().toLowerCase()
  return (ARCH_ALIASES[processArch.toLowerCase()] ?? [processArch.toLowerCase()]).includes(a)
}

/** 单遍落位用的解压目录：<runtime>/envs/<锁哈希>.stage。
 *  放在 envs/ 下面（不是系统临时目录）有两个原因：与最终目录同一块盘（core_env.py 搬进去就是 rename，不复制几百兆）；
 *  而且它正好是 core_env.py 自己的 .stage 名字——它那边看到 --seed-dir 指的就是这块地方时原地搬、不会先删再解。 */
export function seedStageDir(l: CoreLayout, lockHash: string): string {
  return join(l.platform, paths(l).envs, `${lockHash}.stage`)
}

/** 解 tar 用系统自带的那个：Windows 10 1803 起 %SystemRoot%\System32\tar.exe 就是 bsdtar（不额外带工具），
 *  Linux / macOS 有 /usr/bin/tar。起进程走宽字符 API，中文用户名不会被折成问号；输出由 decodeOutput 按 UTF-8 / GBK 解 */
export function systemTar(platform: NodeJS.Platform, env: Record<string, string | undefined> = process.env): string {
  if (platform !== 'win32') return '/usr/bin/tar'
  const root = (env.SystemRoot ?? env.SYSTEMROOT ?? env.windir ?? '').trim() || 'C:\\Windows'
  return join(platform, root, 'System32', 'tar.exe')
}

/** 从种子 tar 里解出指定的成员到 dir；成员名用 core_env.py 打包时写的正斜杠名字（manifest.json / python / packages）。
 *  members 为空 = 整包一次解到底（P2 的单遍落位：解到 <runtime>/envs/<哈希>.stage，之后 core_env.py 只搬不再解）。 */
export function seedExtractCommand(l: CoreLayout, seed: string, dir: string, members: string[], env: Record<string, string>): Command {
  return { cmd: systemTar(l.platform, env), args: ['-xzf', seed, '-C', dir, ...members], env }
}

/** 一版依赖的指纹：sha256(uv.lock) 的前 12 位 hex（core_env.py 的 lock_hash），也就是 <runtime>/envs/<哈希> 的目录名，
 *  同时是判断离线种子是不是这一版的唯一判据。按**原始字节**算（Python 那边是 lock.read_bytes()）：
 *  读成文本再哈希，换行 / 编码一有差别就得到另一个值，结果是把这一版的种子当成上一版的丢掉（或反过来） */
export function lockDigest(bytes: Buffer): string {
  return createHash('sha256').update(bytes).digest('hex').slice(0, 12)
}

/** pam.conf.deploy_config 写 config.toml（同 run_core.sh --prepare） */
export function prepareCommand(l: CoreLayout, python: string, env: Record<string, string>, opts: { web: boolean; locale?: string; engineAutosetup?: boolean; relayAuto?: boolean }): Command {
  const p = paths(l)
  const args = [...UTF8, '-m', 'pam.conf.deploy_config', soloNode(l.platform), '--config', p.config, '--port', String(layoutPort(l, env))]
  if (opts.web) args.push('--web-dir', p.web)
  if (opts.locale) args.push('--locale', opts.locale)
  if (opts.engineAutosetup !== undefined) args.push('--engine-autosetup', String(opts.engineAutosetup))
  if (opts.relayAuto !== undefined) args.push('--relay-auto', String(opts.relayAuto))
  return { cmd: python, args, env }
}

/** 起本机核：不带 --host（同 run_core.sh）。监听地址由 prepareCommand 写的 config.toml 决定：
 *  [gateway] hosts 里始终有 127.0.0.1，给了 lan_auto 就再加本机私网地址。写死 --host 会盖掉配置（cli.py cmd_serve: hosts = a.host or app.cfg.gw_hosts），
 *  局域网自动监听失效。壳只探 SOLO_URL（127.0.0.1:<port>），不受影响 */
export function serveCommand(l: CoreLayout, python: string, env: Record<string, string>): Command {
  return { cmd: python, args: [...UTF8, '-m', 'pam.cli', 'serve', '--port', String(layoutPort(l, env))], env }
}

// ---- prepare() 的幂等标记（<数据目录>/prepared.json）----
//
// 现象（llmin 真机日志 21-familiar-offline-run.log，两轮）：prepare() 写完 config + 防火墙规则之后什么都没记，
// 3 秒后 start() 看到 stale（<数据目录>/core-build 还没写）→ 把 deploy_config 与 PowerShell 防火墙规则又跑一遍，
// 白等约 11s。所以 prepare() 成功之后落一份标记：start() 判 stale 时先看它，对得上就不再重写配置、不再跑 PowerShell；
// 读不出 / 字段不对 / config 内容哈希不符 / 规则实际不在，一律回退到「照旧重做一遍」（宁可多跑，不拿「应该还在」去赌）。

/** 幂等标记的内容：写 config 时那几样东西的指纹（内容哈希 + 端口 + build），加上防火墙放行的结论 */
export interface PreparedStamp {
  v: 1
  /** config.toml 写完之后的内容哈希（含端口：PAM_PORT 变了规则与 config 都得重写） */
  config_hash: string
  /** prepare() 里那次放行确认过（allowFirewallRule 的返回值，不是「跑过就当成功」） */
  firewall_done: boolean
  /** 规则指向的解释器真实路径（resolveCoreProgram 解开之后）：换环境 / 换版本时它变，标记随之作废 */
  program: string
  port: number
  /** 写这一份标记的是哪一版壳（build-info 的 build）：换版本可能改了别的配置键，要重新写一遍 */
  build?: number
  /** 写入时间（毫秒）：只给排障看，不参与判断 */
  ts: number
}

/** config 内容的指纹：port 一起进哈希（同一个文件换个端口，防火墙规则也得重写） */
export function configHash(text: string, port: number): string {
  return createHash('sha256').update(`${port}\n`).update(text).digest('hex').slice(0, 16)
}

/** 读回标记：形状不对（没有 / 半截 JSON / 版本不同 / 字段类型不对）就是 undefined——调用方一律当「没有标记」处理 */
export function parsePreparedStamp(raw: string | undefined): PreparedStamp | undefined {
  try {
    const o = JSON.parse(raw ?? '') as Record<string, unknown>
    if (o.v !== 1) return undefined
    if (typeof o.config_hash !== 'string' || !o.config_hash) return undefined
    if (typeof o.firewall_done !== 'boolean') return undefined
    if (typeof o.program !== 'string') return undefined
    if (typeof o.port !== 'number' || !Number.isInteger(o.port)) return undefined
    if (typeof o.ts !== 'number' || !Number.isFinite(o.ts)) return undefined
    if (o.build !== undefined && typeof o.build !== 'number') return undefined
    return {
      v: 1, config_hash: o.config_hash, firewall_done: o.firewall_done, program: o.program, port: o.port,
      ...(o.build !== undefined ? { build: o.build as number } : {}), ts: o.ts,
    }
  } catch {
    return undefined
  }
}

/** 标记还算数吗：端口、build、config 内容哈希都对得上。防火墙那一半单独看（firewall_done + 规则还在不在） */
export function stampCurrent(stamp: PreparedStamp | undefined, configText: string, port: number, build: number | undefined): boolean {
  if (!stamp) return false
  // 配置文件不在了（被删 / 从来没写成）：空文本的哈希也「一致」过，所以先挡掉——没有配置就没有可跳过的前提
  if (!(configText ?? '').trim()) return false
  if (stamp.port !== port) return false
  if (stamp.build !== build) return false
  return stamp.config_hash === configHash(configText, port)
}

/** 防火墙规则还在不在（在一条 `netsh advfirewall firewall show rule` 的输出里找）。判据全是语言无关的：
 *  规则名、程序真实路径、端口号——中文 / 英文机的 netsh 输出都认。缺一样就当没有（回退到照常放行一遍） */
export function firewallRulePresent(rule: string, program: string, port: number, text: string): boolean {
  const flat = (text ?? '').replace(/\//g, '\\').toLowerCase()
  if (!rule) return false
  if (!flat.includes(rule.toLowerCase())) return false
  // 名字命中就够了：llmin 真机上 `netsh advfirewall firewall show rule name=…` 的输出里**没有 Program 行**，
  // 旧判据要求「规则名 + 程序路径 + 端口」三样全中 → 恒 false → 每次启动都重放一遍防火墙（白跑 5–7s）。
  // 程序 / 端口命中时仍照旧认可（更强的证据），但没有也不否决：规则名是这条规则唯一且足够强的标识。
  const strong = (program && flat.includes(program.replace(/\//g, '\\').toLowerCase()))
    || new RegExp(`(?<![0-9])${port}(?![0-9])`).test(flat)
  return strong || flat.includes(rule.toLowerCase())
}

/** 轻量查一条规则：一次 netsh（几十毫秒）。不用 PowerShell —— NetSecurity 模块冷加载一次 5–7s，
 *  「跳过重复配置」省的就是这一段，别又变回一次 5s 的查询 */
export function firewallShowCommand(l: CoreLayout, env: Record<string, string>): Command {
  return { cmd: 'netsh.exe', args: ['advfirewall', 'firewall', 'show', 'rule', `name=${FIREWALL_RULE_NAME}`, 'dir=in'], env }
}

/** 官方安装脚本装 uv 到 Runtime 目录，不改 PATH（只在包里没带 uv、PATH 上也没有时用） */
export function uvInstallCommand(l: CoreLayout, env: Record<string, string>): Command {
  const own = { UV_UNMANAGED_INSTALL: paths(l).uvInstallDir, UV_NO_MODIFY_PATH: '1' }
  if (l.platform !== 'win32') return { cmd: 'sh', args: ['-c', `curl -LsSf ${UV_INSTALLER_SH} | sh`], env: { ...env, ...own } }
  return {
    cmd: 'powershell.exe',
    args: ['-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', `irm ${UV_INSTALLER} | iex`],
    env: { ...env, ...own },
  }
}

/** Windows 上起本机核：PowerShell Start-Process（走 ShellExecute，不继承句柄）起一个隐藏的 cmd，cmd 再起 Core、把输出追加进日志；
 *  stdout 一行是 cmd 的 pid（停核时 taskkill /T 连 Core 一起结束）。Node 的 spawn 在 Windows 上让子进程继承主进程所有可继承的句柄，
 *  Familiar 退出后本机核还占着它开的端口（11-12 实机：调试端口 9333 一直被占）。参数经环境变量传，免得再套一层 PowerShell 转义 */
export function detachedStartCommand(c: Command, logFile: string): Command {
  const line = [c.cmd, ...c.args, '>>', logFile].map((a) => (a === '>>' ? a : `"${a}"`)).join(' ') + ' 2>&1'
  return {
    cmd: 'powershell.exe',
    args: ['-NoProfile', '-NonInteractive', '-Command', '(Start-Process -FilePath cmd.exe -ArgumentList $env:PAM_START_ARGS -WindowStyle Hidden -PassThru).Id'],
    env: { ...c.env, PAM_START_ARGS: `/d /s /c "${line}"` },
  }
}

/** pam-core.log 的主人是这个壳：Core 是 `cmd /c "… >> pam-core.log"` 起的，cmd 的重定向一直占着文件，Core 自己截不断它（它的完整日志另在 logs/core.log 里按 10 MB 轮转）。
 *  所以由壳在「核已停、文件没人占」的起核前按大小改名轮转：超过 maxBytes 就 .(keep-1)→.keep（最旧的丢掉）…→.1，原文件改名后由新核重新建。
 *  任何一步改不了（还被占着）就原样放着，不影响起核。返回是否轮转了 */
export function rotateCoreLog(file: string, maxBytes = 20 * 1024 * 1024, keep = 3): boolean {
  try {
    if (statSync(file).size <= maxBytes) return false
  } catch { return false }
  try {
    rmSync(`${file}.${keep}`, { force: true })
    for (let i = keep - 1; i >= 1; i--) if (existsSync(`${file}.${i}`)) renameSync(`${file}.${i}`, `${file}.${i + 1}`)
    renameSync(file, `${file}.1`)
    return true
  } catch { return false }
}

/** 归属证据：判「这个残留进程是不是我的」用的全部材料。清理之前必须先确认是自己的——
 *  数据目录对应的 pid 文件（壳写的 pam-core.pid、Core 写的 core.json 持有者）、进程 env 里的 PAM_HOME、
 *  这一轮自己起的子进程；一样都没有就不杀（只留一条告警）。
 *  P1（heyi-public）：以前按端口 / 命令行形状全局扫着杀，同一台机器上另一个 HOME 的 Familiar 启动时，
 *  把日常实例的 core（pid 2705017）优雅关停了——两边命令行形状一模一样，只有数据目录不同。 */
export interface OwnEvidence {
  /** 我的数据目录（PAM_HOME / PAM_DATA_DIR）：进程的 env / argv 里写着它才算我的 */
  homes: string[]
  /** 产品自己记着的 pid：<home>/pam-core.pid 与 <home>/core.json 的持有者 */
  pids: number[]
  /** 这一轮我自己起的子进程（start() 的返回值）：没有别的证据时只动这些 */
  spawned: number[]
}

export const emptyOwn = (): OwnEvidence => ({ homes: [], pids: [], spawned: [] })

/** /proc 里的一个进程（只留判归属要用的字段；environ 读不到时为 undefined） */
export interface ProcEntry { pid: number; cmd: string[]; env?: Record<string, string> }

export type LeftoverWhy = 'pid-file' | 'started-by-us' | 'home-env' | 'home-argv' | 'other-home' | 'unowned'

export interface LeftoverVerdict {
  pid: number
  /** 有归属证据：可以停 */
  mine: boolean
  /** 判据（日志里给人看） */
  why: LeftoverWhy
  kind: 'keeper' | 'core'
  /** argv 里写的端口（判「占着我这个端口的是谁的核」用） */
  port?: number
  /** 它用的数据目录（env / argv 读得到才有） */
  home?: string
}

export interface LeftoverReport {
  /** 停掉了哪些（都有归属证据） */
  killed: number[]
  /** 判定为别人的、留着没动的 */
  kept: LeftoverVerdict[]
  /** 给人看的告警行（别人的 core：带 pid / 端口 / 数据目录） */
  warnings: string[]
}

export const emptyReport = (): LeftoverReport => ({ killed: [], kept: [], warnings: [] })

/** /proc/<pid>/cmdline 是 NUL 分隔的 argv（末尾一个 NUL）：纯 Node 读，不 spawn ps / pgrep（那些在精简的发行版里未必有） */
export const parseCmdline = (raw: string): string[] => raw.split('\0').filter((s) => s.length > 0)

/** /proc/<pid>/environ 是 NUL 分隔的 KEY=VALUE：判这个进程用哪个数据目录的硬证据（cwd / 可执行路径都不如它准） */
export function parseEnviron(raw: string): Record<string, string> {
  const out: Record<string, string> = {}
  for (const kv of raw.split('\0')) {
    const i = kv.indexOf('=')
    if (i > 0) out[kv.slice(0, i)] = kv.slice(i + 1)
  }
  return out
}

/** 数据目录比较用的规范形：解掉 ../ 与末尾斜杠（同一个目录的两种写法不该判成两个） */
export function normDir(dir: string, platform: NodeJS.Platform = 'linux'): string {
  const p = platform === 'win32' ? path.win32 : path.posix
  const s = p.resolve(String(dir || '').trim())
  return platform === 'win32' ? s.toLowerCase() : s
}

/** 看护（core-keeper.js）：不先停它会立刻把核拉回来 */
const isKeeperCmd = (cmd: string[]): boolean => cmd.some((a) => /(^|[\\/])core-keeper\.js$/.test(a))
/** 本机核的 serve 形状：`python -X utf8 -m pam.cli serve --port N`（同 run_core.sh / install_core.sh 起的那个） */
const isServeCmd = (cmd: string[]): boolean => cmd.includes('serve')
  && (cmd.includes('pam.cli') || cmd.some((a) => /(^|[\\/])pam$/.test(a)))

/** argv 里写的端口：`--port N` / `--port=N` */
export function argvPort(cmd: string[]): number | undefined {
  for (let i = 0; i < cmd.length; i++) {
    if (cmd[i] === '--port' && /^\d+$/.test(cmd[i + 1] ?? '')) return Number(cmd[i + 1])
    const m = /^--port=(\d+)$/.exec(cmd[i])
    if (m) return Number(m[1])
  }
  return undefined
}

/** 一个进程该不该停：只认归属证据（pid 文件 / 自己起的子进程 / 数据目录对得上），不认端口、不认命令行形状。
 *  另一个数据目录的 Familiar 也是 `pam.cli serve --port 18820` 的样子，按形状杀就是误杀。自己（$PID）不算：
 *  判断用的这些字样本进程命令行里也可能有 */
export function classifyLeftovers(procs: ProcEntry[], opts: { own?: Partial<OwnEvidence>; self?: number; platform?: NodeJS.Platform } = {}): LeftoverVerdict[] {
  const platform = opts.platform ?? 'linux'
  const self = opts.self ?? process.pid
  const homes = [...(opts.own?.homes ?? [])].filter(Boolean).map((h) => normDir(h, platform))
  const pids = new Set(opts.own?.pids ?? [])
  const spawned = new Set(opts.own?.spawned ?? [])
  /** argv 里有没有写着我的数据目录（--data-dir=<home> / PAM_HOME=<home> 两种写法） */
  const argvHome = (cmd: string[]): string => {
    for (const a of cmd) {
      const v = a.startsWith('--data-dir=') ? a.slice('--data-dir='.length) : a.startsWith('PAM_HOME=') ? a.slice('PAM_HOME='.length) : ''
      if (v && homes.includes(normDir(v, platform))) return normDir(v, platform)
    }
    return ''
  }
  const out: LeftoverVerdict[] = []
  for (const p of procs) {
    if (p.pid === self) continue
    const kind: LeftoverVerdict['kind'] | '' = isKeeperCmd(p.cmd) ? 'keeper' : isServeCmd(p.cmd) ? 'core' : ''
    if (!kind) continue
    const envHome = (p.env?.PAM_HOME ?? p.env?.PAM_DATA_DIR ?? '').trim()
    const fromArgv = argvHome(p.cmd)
    const its = envHome ? normDir(envHome, platform) : fromArgv
    const why: LeftoverWhy = pids.has(p.pid) ? 'pid-file'
      : spawned.has(p.pid) ? 'started-by-us'
      : its && homes.includes(its) ? (envHome ? 'home-env' : 'home-argv')
      : its ? 'other-home' : 'unowned'
    const port = argvPort(p.cmd)
    out.push({
      pid: p.pid, why, kind,
      mine: why === 'pid-file' || why === 'started-by-us' || why === 'home-env' || why === 'home-argv',
      ...(port !== undefined ? { port } : {}), ...(its ? { home: its } : {}),
    })
  }
  return out
}

/** 有归属证据的那些 pid（看护排在核前面：不先停看护，它会把核又拉起来）。own 不给 = 什么都不动 */
export function linuxLeftoverPids(procs: ProcEntry[], own: Partial<OwnEvidence> = {}, self: number = process.pid): number[] {
  const v = classifyLeftovers(procs, { own, self })
  return v.filter((x) => x.mine)
    .sort((a, b) => (a.kind === b.kind ? a.pid - b.pid : a.kind === 'keeper' ? -1 : 1))
    .map((x) => x.pid)
}

/** 判定为别人的 core / 看护时给人看的一行：不静默跳过（以前是静默杀掉，更糟），也不静默放过 */
export function leftoverWarning(v: LeftoverVerdict, port: number): string {
  const what = v.why === 'other-home'
    ? `用的是另一个数据目录（${v.home}）`
    : '没有归属证据（读不到 PAM_HOME，pid 文件里也没有它）'
  return `warn 残留进程 pid=${v.pid} 端口=${v.port ?? '?'}${v.port === port ? '（就是这个端口）' : ''}：${what}，不是我的，不动它`
}

/** Linux 上扫 /proc/<pid>/cmdline + environ，按归属证据停掉「我的」残留（看护先、核后），别人的只留告警。
 *  procDir / kill / own 可替（测试）；读不到某个进程（权限、刚退出）就当它不在 */
export async function stopLeftoversLinux(port: number, opts: { procDir?: string; self?: number; kill?: (pid: number) => void; own?: Partial<OwnEvidence> } = {}): Promise<LeftoverReport> {
  const dir = opts.procDir ?? '/proc'
  const report = emptyReport()
  let names: string[]
  try { names = await readdir(dir) } catch { return report }
  const procs: ProcEntry[] = []
  for (const n of names) {
    if (!/^\d+$/.test(n)) continue
    let raw: string
    try { raw = await readFile(path.join(dir, n, 'cmdline'), 'utf8') } catch { continue }
    const cmd = parseCmdline(raw)
    if (!cmd.length) continue
    let env: Record<string, string> | undefined
    try { env = parseEnviron(await readFile(path.join(dir, n, 'environ'), 'utf8')) } catch { env = undefined }
    procs.push({ pid: Number(n), cmd, ...(env ? { env } : {}) })
  }
  const verdicts = classifyLeftovers(procs, { own: opts.own, self: opts.self })
  const kill = opts.kill ?? ((pid: number) => { try { process.kill(pid, 'SIGTERM') } catch { /* 已退出 */ } })
  const mine = verdicts.filter((v) => v.mine)
    .sort((a, b) => (a.kind === b.kind ? a.pid - b.pid : a.kind === 'keeper' ? -1 : 1))
  for (const v of mine) { kill(v.pid); report.killed.push(v.pid) }
  for (const v of verdicts) if (!v.mine) { report.kept.push(v); report.warnings.push(leftoverWarning(v, port)) }
  report.killed.sort((a, b) => a - b)
  return report
}

/** 数据目录里的 host_id：Core 的 host_id = base32(sha256(X25519 公钥)[:10])（core/src/pam/identity/keys.py）。
 *  私钥在 <home>/keys/noise.key（32 字节），公钥现场推——只用来判「端口上答话的是不是这个数据目录的 Core」。
 *  读不到 / 形状不对（老数据目录、还没生成过密钥）返回 ''：判不出就不拦 */
export function hostIdOfHome(home: string): string {
  try {
    const priv = readFileSync(path.join(home, 'keys', 'noise.key'))
    if (priv.length !== 32) return ''
    // X25519 的 PKCS#8 / SPKI 前缀定长：公钥在最后 32 字节
    const key = createPrivateKey({ key: Buffer.concat([Buffer.from('302e020100300506032b656e04220420', 'hex'), priv]), format: 'der', type: 'pkcs8' })
    const spki = createPublicKey(key).export({ format: 'der', type: 'spki' })
    return hostIdOfPublicKey(spki.subarray(spki.length - 32))
  } catch { return '' }
}

export function hostIdOfPublicKey(pub: Buffer): string {
  return pub.length === 32 ? base32(createHash('sha256').update(pub).digest().subarray(0, 10)) : ''
}

/** RFC 4648 base32（小写，同 Python 的 base64.b32encode(...).lower()）。10 字节正好 16 位、没有填充 */
export function base32(buf: Buffer): string {
  const alpha = 'abcdefghijklmnopqrstuvwxyz234567'
  let bits = 0, value = 0, out = ''
  for (const b of buf) {
    value = (value << 8) | b
    bits += 8
    while (bits >= 5) { out += alpha[(value >>> (bits - 5)) & 31]; bits -= 5 }
  }
  if (bits > 0) out += alpha[(value << (5 - bits)) & 31]
  return out
}

/** 结束本机核的残留进程（PowerShell）：只停有归属证据的（pid 文件里的 pid、命令行里写着我的数据目录的、
 *  ExecutablePath 在本 app 目录且 CommandLine 含 core-keeper.js 的老看护），
 *  看护先、核后；占着我端口的别人进程不杀，打一行 `warn ` 告警交回去记日志（旧版本是按端口扫着杀，会误停另一个 HOME 的实例）。
 *  最后停掉动作里带 core-keeper.js / pam.cli 的计划任务（别的计划任务不碰）。命令行匹配按 $PID 排除自己 */
export function stopLeftoversScript(port: number, appDir = '', own: Partial<OwnEvidence> = {}): string {
  const dir = appDir.replace(/'/g, "''")
  const inApp = dir ? ` -and $_.ExecutablePath -like '${dir}\\*'` : ''
  // 老看护的命令行可能只有 app.asar\dist\core-keeper.js（不带数据目录），单靠 homeTest 匹配不到；按 app 目录收进 $mine
  const appKeeper = dir ? `($_.ExecutablePath -like '${dir}\\*' -and $_.CommandLine -like '*core-keeper.js*')` : '$false'
  const taskRe = dir ? `${dir.replace(/[\\.^$|?*+()[\]{}]/g, '\\$&')}.*core-keeper\\.js|pam\\.cli.*--port.*${port}` : 'core-keeper\\.js|pam\\.cli'
  const ownPids = [...new Set((own.pids ?? []).filter((p) => Number.isInteger(p) && p > 0))]
  const ownSeq = ownPids.length ? `@(${ownPids.join(',')})` : '@()'
  const ownHomes = (own.homes ?? []).filter(Boolean).map((h) => `'${h.replace(/'/g, "''")}'`)
  const homeTest = ownHomes.length ? `(${ownHomes.map((h) => `($_.CommandLine -like '*${h}*')`).join(' -or ')})` : '$false'
  return [
    "$ErrorActionPreference='SilentlyContinue'",
    `$own = ${ownSeq}`,
    "$procs = Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID }",
    // 三条归属证据：pid 文件里记着它、命令行里写着我的数据目录、或它是本 app 目录里的 core-keeper.js 看护
    `$mine = $procs | Where-Object { ($own -contains $_.ProcessId) -or ${homeTest} -or ${appKeeper} }`,
    `$mine | Where-Object { $_.CommandLine -like '*core-keeper.js*'${inApp} } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }`,
    `$mine | Where-Object { $_.CommandLine -like '*pam.cli*serve*' } | ForEach-Object { & taskkill.exe /PID $_.ProcessId /T /F | Out-Null }`,
    // 占着这个端口的不是我的（另一个数据目录的 Familiar / 别的程序）：不杀，说清楚
    `Get-NetTCPConnection -LocalPort ${port} -State Listen | ForEach-Object { $c = $_; $o = $procs | Where-Object { $_.ProcessId -eq $c.OwningProcess } ; if ($o -and -not ($own -contains $o.ProcessId) -and $o.CommandLine -like '*pam*') { Write-Output ('warn 残留进程 pid=' + $o.ProcessId + ' 端口=${port}（就是这个端口）：没有归属证据，不是我的，不动它') } }`,
    `Get-ScheduledTask | Where-Object { ($_.Actions | ForEach-Object { "$($_.Execute) $($_.Arguments)" }) -match '${taskRe.replace(/'/g, "''")}' } | ForEach-Object { Stop-ScheduledTask -InputObject $_ }`,
  ].join('; ')
}

/** 防火墙规则名（Get / New / Set 都按它找同一条；用户在「高级安全 Windows Defender 防火墙」里看到的就是这个名字） */
export { FIREWALL_RULE_NAME, FIREWALL_ALLOW_APP_HINT, FIREWALL_DROP_BLOCK_ENV } from './firewall'

/** 真去放行一条入站规则（只在 Windows 上）：取状态（纯函数算）→ 改（powershell 只做 IO）→ 再取一遍当自检。
 *  返回是否确认放行成功；失败只调 log（默认 console.warn），不抛——装不上防火墙规则不该让「在这台电脑上运行」失败。
 *  日志里必须带退出码 + powershell 自己给的原因（stderr 优先，stdout 兜底）：以前只剩「退出码 1」，真机上没法判断到底卡在哪。
 *
 *  beta28 P1（beta28/L2-llmin.md §6）：三处口径问题一起在这里收口——
 *  1) 取 / 自检不再用 `Get-NetFirewallRule -DisplayName … -Direction Inbound`（PS 5.1 上 AmbiguousParameterSet，
 *     删重复从不生效、自检永远假阴性）；规则列表与判断全在 firewall.ts，脚本只 IO。
 *  2) -Program 写的是**实跑进程的真实路径**（junction / uv venv 跳板都解开），llmin A/B 实测这才是能放通的那个。
 *  3) 同 program 的入站 Block（用户点「取消」留下的）压着 Allow 时不擅自删规则：告警 + 给「允许应用通过防火墙」的可操作提示。 */
export async function allowFirewallRule(run: (c: Command) => Promise<RunResult>, l: CoreLayout, python: string,
                                        env: Record<string, string>, log: (m: string) => void = (m) => console.warn(m)): Promise<boolean> {
  if (l.platform !== 'win32' || !python) return false
  // 放行的是这一份实例真正的端口（PAM_PORT 可覆盖），不是 build-info 里的默认值
  const port = layoutPort(l, env)
  const ps = (script: string): Command => ({ cmd: 'powershell.exe', args: ['-NoProfile', '-NonInteractive', '-Command', script], env })
  const said = (r: RunResult) => (r.stderr || '').trim() || (r.stdout || '').trim()
  // 结论行一律带机器可读标记 `verdict=ok|blocked|missing|wrong-program|wrong-port|disabled|not-allow|duplicate|unknown`
  // （验收脚本 grep 这个；中文说明照旧留在前面）。powershell 这一步本身失败 = 状态未知，记 unknown 而不是猜一种。
  const tag = (code: string) => ` verdict=${code}`
  const failed = (r: RunResult) => {
    const why = said(r)
    const admin = /denied|0x80070005|administrator|拒绝访问|权限/i.test(why) ? '（需要管理员权限）' : ''
    log(`没有放行 Familiar 的入站端口 ${port}（不影响这台电脑上的使用，局域网里的手机 / 别的电脑可能连不上）：退出码 ${r.status}${admin}`
      + (why ? `：${why.slice(-300)}` : '（powershell 没有输出原因）') + tag('unknown'))
  }
  // 起核用的解释器可能只是跳板（uv 的 venv Scripts\python.exe）或 junction 别名：防火墙比的是进程镜像的规范化路径
  const res = resolveCoreProgram(python)
  if (res.changed) log(`familiar-firewall: program=${res.program} (via ${python})`)
  const want = { name: FIREWALL_RULE_NAME, program: res.program, port }
  const dropBlocks = env[FIREWALL_DROP_BLOCK_ENV] === '1'
  try {
    // P2：取状态 + 改规则合成**一次** powershell（原来两次，冷启动一次要 5–7s，两次 10–15s）。
    // 同一个进程里先打改之前的状态（日志 / 告警按 planFirewall 算，话只在 JS 里说），再照同一套口径改，再打改之后的状态（自检看它）。
    const got = await run(ps(firewallEnsureScript(want, { dropBlocks })))
    if (got.status !== 0) { failed(got); return false }
    const before = parseFirewallState(got.stdout ?? '')
    if (!before) {
      log(`没有放行 Familiar 的入站端口 ${port}：看不懂 Get-NetFirewallRule 的输出（NetSecurity 模块 / 组策略？）` + tag('unknown'))
      return false
    }
    // 告警 / 提示（含「允许应用通过防火墙」那句、Block 压 Allow 的两种说法）仍由纯函数从「改之前」算，一处口径
    const plan = planFirewall(before, want, { dropBlocks })
    for (const w of plan.warnings) log(w)
    const after = parseFirewallAfterState(got.stdout ?? '')
    if (!after) {
      log(`没有放行 Familiar 的入站端口 ${port}：写完规则读不回状态（NetSecurity 模块 / 组策略？）` + tag('unknown'))
      return false
    }
    // 自检：规则在不在、开没开、是不是当前 exe、有没有被 Block 压着——每种结论都说清是哪种。
    // PS 里已经有一道 AssertMine（写不进去就 exit 1），这里是第二道：以「改完之后的状态」为准，不猜
    const v = firewallVerdict(after, want)
    if (!v.ok) {
      const hint = v.code === 'blocked' ? ` 处理办法：在「${FIREWALL_ALLOW_APP_HINT}」里把 Familiar 勾上，或删掉那条 Block 规则。` : ''
      log(`没有放行 Familiar 的入站端口 ${port}（局域网里的手机 / 别的电脑连不上）：${v.message}。${hint}` + tag(v.code))
      return false
    }
    if (plan.remove.length || plan.set || plan.create) log(`familiar-firewall-rule`)
    log(`familiar-firewall: ${v.message}` + tag(v.code))
    return true
  } catch (e) {
    log(`没有放行 Familiar 的入站端口 ${port}：${e instanceof Error ? e.message : String(e)}` + tag('unknown'))
  }
  return false
}

/** /v1/health 的回复是否是我们的本机核且可服务（同 macOS DesktopCore Health.serving；standby 也会回 200） */
export function healthServing(body: unknown): boolean {
  if (!body || typeof body !== 'object') return false
  const b = body as Record<string, unknown>
  // win-solo / linux-solo 都是我们的本机核（按平台装出来的是哪个都认：数据目录可能刚从另一台机器搬过来）
  return b.ok === true && SOLO_NODES.includes(b.core_id as string) && !b.draining
    && typeof b.role === 'string' && ['primary', 'hybrid', 'local'].includes(b.role)
}

// ---- B1 本机认证头（跨路契约 #1，与 W01/W06/W07/W09/W10 同一口径）----

/** 本机回环口令的请求头：值取自 <数据目录>/core.json 的 token 字段（core/src/pam/cli_local.py 的 HEADER） */
export const LOCAL_AUTH_HEADER = 'X-Pam-Local'

/** core.json 里的本机回环口令（core/src/pam/runtime/core_lock.py 的 serve_ready 写，0600：只有同一用户读得到）。
 *  读不出 / 老核还没写 = 空串：那就照旧不带这个头（探活本来不需要登录，带不上不挡路） */
export function coreJsonToken(json: string | undefined): string {
  try {
    const t = (JSON.parse(json ?? '') as { token?: unknown }).token
    return typeof t === 'string' ? t.trim() : ''
  } catch { return '' }
}

/** 壳向本机 Core 发请求（探活 / 登录 / setup 转交）时要带的头。读不到 token 就是空对象，调用方照旧发 */
export function pamLocalHeaders(home: string): Record<string, string> {
  try {
    const token = coreJsonToken(readFileSync(path.join(home, 'core.json'), 'utf8'))
    return token ? { [LOCAL_AUTH_HEADER]: token } : {}
  } catch { return {} }
}

// 这里以前还导出过 isDeviceLimit / shouldClearSession（跨路契约 #1：403 + code=device_limit 只给「去设置 › 设备移除一台」
// 那句提示、只有 401 清登录态）。Windows 壳自己**从不发**需要登录态的请求：登录 / 刷新 / 会话全在壳里跑的那个页面上
// （web/src/lib/client.ts:95 认 403 device_limit、lib/http.ts 分流 401；macOS 对应 CoreClient.swift:83），壳只做
// /v1/health 探活与本机核口令（上面 pamLocalHeaders）。两个函数没有任何调用方，留着只会让「谁负责清会话」在两处
// 各写一份并慢慢走偏，所以删掉 —— 判定口径的唯一实现在页面那一层。

// ---- P2 状态收敛：等就绪不再一刀切 120s ----

/** 等就绪的心跳：进程还活着且日志 / core.json 有推进就继续等（每次推进把期限续到 now + noProgressMs），
 *  整段最多 maxMs。原来固定 120s 判死：慢机器上装完依赖正在建库被当成失败，用户看到「120 秒内没有就绪」。 */
export const SERVE_HEARTBEAT = { noProgressMs: 240_000, maxMs: 20 * 60_000 }

/** Core 写在日志里的阶段标记（core/src/pam/cli.py 的 _step，写 stderr）：壳据此说出真实动作，不再靠猜关键字。
 *  以前只读 pam-core.log 的尾巴猜阶段，而 Core 在 quiet 模式下不往那里写 INFO，「正在初始化数据库…」全日志 0 命中，
 *  页面一直只显示泛化的「正在启动」 */
export const STEP_PREFIX = 'STEP:'
const STEP_NOTES: Record<string, [string, string]> = {
  'db-init': ['正在初始化数据库…', 'Initializing the database…'],
  'db-ready': ['数据库就绪，正在启动服务…', 'Database ready, starting the service…'],
  'serving': ['服务已就绪', 'The service is ready'],
}
/** 尾巴里**最后**一个 STEP 标记（一次启动会依次打 db-init → db-ready → serving）：**最新**的那个才是这会儿的阶段 */
export function lastStep(tail: string): string {
  let step = ''
  for (const m of (tail ?? '').matchAll(/STEP:([a-z][a-z0-9-]*)/g)) step = m[1]
  return step
}

/** Core 的日志有两份：壳用 cmd 重定向写的 pam-core.log（cmd 一直占着）和 Core 自己按 10 MB 轮转的 logs/core.log
 *  （cli.py 的 _log_to_file）。以前只读 pam-core.log：Core 把 INFO 压到 WARNING 之后那份里基本只剩崩溃堆栈。
 *
 *  这里把两份的尾巴按「旧的在前、新的在后」拼起来交给 coreStageNote：它取字符串里**最后一个** STEP 标记，
 *  正好是最后写过那一份里的进度；新的那份还没打标记（老 Core / 刚开始）时自然回落到另一份的标记；
 *  两份都没有标记就按整段文本走关键字兜底。哪一份在涨都算推进（progressMark 同样两份都数） */
export function stageText(files: string[], maxBytes = 2048): string {
  return files
    .map((f) => {
      let at = -1
      try { at = statSync(f).mtimeMs } catch { /* 还没有这一份 */ }
      return { at, text: at < 0 ? '' : logTail(f, maxBytes) }
    })
    .sort((a, b) => a.at - b.at)
    .map((x) => x.text)
    .filter(Boolean)
    .join('\n')
}

/** 从日志尾巴认出这会儿真在做哪一步（P2：页面要显示「正在初始化数据库…」而不是一直「正在启动」）。
 *  先认 Core 自己打的 STEP 标记（准确、与真实阶段同序），没有标记（老 Core）再退回关键字启发式 */
export function coreStageNote(tail: string, lang: string = LANG): string {
  const pick = (zh: string, en: string) => (lang === 'en' ? en : zh)
  const t = tail ?? ''
  if (/Traceback|CRITICAL|FATAL/i.test(t)) return pick('启动出错，正在取日志…', 'Startup failed, reading the log…')
  const step = STEP_NOTES[lastStep(t)]
  if (step) return pick(step[0], step[1])
  // 兜底（老 Core / 标记还没打出来）：按关键字猜，和以前一样
  if (/alembic|migrat|CREATE TABLE|schema version|数据库/i.test(t)) return pick('正在初始化数据库…', 'Initializing the database…')
  if (/listen|bind|uvicorn|started server|serving on|端口/i.test(t)) return pick('正在启动 Familiar 的服务…', "Starting Familiar's service…")
  if (/import|load|restore|recover|scan|加载|恢复/i.test(t)) return pick('正在加载并恢复数据…', 'Loading and restoring data…')
  return pick('正在启动 Familiar…', 'Starting Familiar…')
}

// ---- 以下有副作用 ----

/** 「在这台电脑上运行」的步骤（同页面 web lib/localInstall.ts 的 LOCAL_STEPS）：准备运行环境（首次下载 uv / Python / 依赖）→ 启动 → 等就绪 */
export type LocalStep = 'prepare' | 'start' | 'wait'
/** bytes / since：准备运行环境期间每隔几秒带上已下载多少字节（uv 缓存 + 依赖环境比开始时多出来的）和这一步开始的时间（毫秒），页面据此显示在动。
 *  note：等就绪那一段的真实子阶段（「正在初始化数据库…」「正在启动服务…」）——P2 的状态收敛要能回显它，
 *  页面不认识这个字段就当没有（旧前端不用改，step / state 的口径一个都没变）。 */
export interface LocalProgress {
  step: LocalStep
  state: 'running' | 'done' | 'failed'
  error?: string
  kind?: FailKind
  bytes?: number
  since?: number
  phase?: LocalPhase
  note?: string
}

/** 「准备运行环境」里这会儿在做哪一小步：tool 取下载工具（uv）、python 下载 Python、deps 装依赖包、config 写设置收尾。页面没有字节进度时说这个（别写「已下载 0.0 MB」像卡死） */
export type LocalPhase = 'tool' | 'python' | 'deps' | 'config'

/** 装不上的原因分类（页面据此说人话和下一步，lib/localInstall.ts failLine）：
 *  network 下载没下完；files 文件夹被占用 / 刚被清掉；disk 磁盘满了；port 端口被别的程序占着；permission 数据目录权限异常；other 其余 */
export type FailKind = 'network' | 'files' | 'disk' | 'port' | 'permission' | 'other'

export class InstallError extends Error {
  constructor(message: string, readonly kind: FailKind) { super(message) }
}

/** 按 uv / PowerShell / Node 的报错原文分类。顺序有讲究：磁盘满、文件被占 / 不存在要排在网络前面——
 *  `.pam-solo` 被半删时 uv 报「failed to create directory … (os error 3)」，以前一律说成「网络不通」，用户去查网络白查 */
export function classifyFailure(text: string): FailKind {
  // `spawn C:\…\uv.exe ENOENT`：要起的那一步程序本身不在盘上（被安全软件拿走 / 包不完整）。消息里同样带 ENOENT，
  // 先认出来，别落进 files——那句文案让用户去关掉占用文件的程序，跟这里该做的（重装 / 放行安全软件）不是一件事（BUG-29）
  if (/spawn\s+\S+\s+ENOENT\b/i.test(text)) return 'other'
  if (/os error 112\b|no space left|not enough space on the disk|磁盘空间不足/i.test(text)) return 'disk'
  // 端口被占（bind 失败 / 启动时发现早有别人在听）：说成网络或文件都不对，用户该做的是关掉那个程序（BUG-27）
  if (/address already in use|EADDRINUSE\b|os error (98|10048)\b|only one usage of each socket address|端口.{0,12}(被占用|已占用|占用中)|另一个程序正在使用该端口/i.test(text)) return 'port'
  if (/os error (2|3|5|32|145|267)\b|拒绝访问|access is denied|being used by another process|另一个程序正在使用|cannot find the (path|file)|找不到(指定的)?(路径|文件)|系统找不到|\bE(BUSY|PERM|ACCES|NOENT|NOTEMPTY|EXIST|NOTDIR|ISDIR)\b|directory is not empty|no such file or directory|already exists|文件已存在|os error (17|20|183)\b/i.test(text)) return 'files'
  if (/error sending request|dns error|failed to lookup|could not resolve|could not be resolved|unable to connect to the remote server|无法解析远程名称|无法连接到远程服务器|基础连接已经关闭|name or service not known|time(d)? ?out|connection (refused|reset|closed|aborted)|network (is )?unreachable|\b(tls|ssl)\b|certificate|\bE(TIMEDOUT|CONNRESET|CONNREFUSED|NOTFOUND|AI_AGAIN)\b|os error (10054|10060|10061|11001)|unexpected eof|failed to download|download failed|could not connect|无法连接|超时|下载(太慢|过慢)|too slow/i.test(text)) return 'network'
  return 'other'
}

function failWith(prefix: string, detail: string, raw: string = detail): InstallError {
  return new InstallError(`${prefix}${L('：', ': ')}${detail}`, classifyFailure(raw))
}

// ---- W5：Windows `.pam-solo` 权限自愈 + Core 权限类错误识别 ----
//
// 现场（12-23 sunny）：先前用管理员权限装 / 操作过 Familiar，%USERPROFILE%\.pam-solo 及其 keys\noise.key、secrets、
// design\policies 的属主成了 BUILTIN\Administrators、缺当前桌面用户的权限；普通账号起 Core 读 keys\noise.key 时抛
// `PermissionError: [WinError 5] 拒绝访问` 秒退，看护每 10 秒拉起又秒退，18820 一直没人听，界面只剩一句「暂时连不上」。
// 这里只做两件安全的事：① 认出权限类错误（纯函数，供日志 / 状态 / splash 共用）；② 对已存在的 .pam-solo 补当前用户
// 完全控制权限（icacls ... /T /C，只改 ACL），绝不删除、不覆盖 noise.key / 数据库里的任何内容。

const CORE_PERMISSION_RE = /PermissionError|\[WinError\s*5\]|\bWinError\s*5\b|Access is denied|拒绝访问|\bEACCES\b|\[Errno\s*13\]|0x80070005|\(os error 5\)/i

export type CorePermissionCode = 'winerror5' | 'permission_error' | 'access_denied' | 'eacces'

export interface CoreExitError {
  kind: 'permission'
  code: CorePermissionCode
  /** 命中的原文片段（排障 / 测试用） */
  clue: string
  /** 日志里最能说明问题的那一行（截断） */
  detail: string
  /** 可读原因（按调用时语言） */
  reason: string
  /** 可执行恢复提示（按调用时语言） */
  hint: string
  /** reason + hint 的整句，直接给 splash / 日志 / 详情用 */
  notice: string
  /** 同 notice（错误对象习惯字段，便于调用方统一当 Error 文案） */
  message: string
}

function permissionCode(s: string): CorePermissionCode {
  if (/WinError\s*5\b|0x80070005|\bos error 5\b/i.test(s)) return 'winerror5'
  if (/\bEACCES\b|\[Errno\s*13\]/i.test(s)) return 'eacces'
  if (/Access is denied/i.test(s)) return 'access_denied'
  if (/拒绝访问/.test(s)) return 'access_denied'
  return 'permission_error'
}

function permissionCodeLabel(code: CorePermissionCode): string {
  return code === 'winerror5' ? 'WinError 5' : code === 'eacces' ? 'EACCES' : code === 'access_denied' ? 'Access is denied' : 'PermissionError'
}

function permissionErrTexts(code: CorePermissionCode, locale: string | undefined, dataDir: string): Pick<CoreExitError, 'reason' | 'hint' | 'notice'> {
  const en = locale === undefined ? LANG === 'en' : /^en/i.test(locale)
  const label = permissionCodeLabel(code)
  const reason = en
    ? `The local data folder has a permission problem and cannot read its keys (${label})`
    : `本机数据目录权限异常，无法读取密钥（${label}）`
  const hint = en
    ? `Fix the permissions of ${dataDir} as a normal user or reinstall Familiar (do not run it as administrator)`
    : `请以普通用户修复 ${dataDir} 的权限或重新安装 Familiar（不要在管理员身份下运行）`
  return { reason, hint, notice: en ? `${reason}. ${hint}.` : `${reason}，${hint}。` }
}

/** 构造一条权限类 Core 错误（日志里没原文、但探测 / icacls 已经确认受阻时也用同一套文案） */
export function corePermissionError(code: CorePermissionCode = 'winerror5', detail = '', dataDir: string = VARIANT.dataDir,
                                    locale?: string): CoreExitError {
  const texts = permissionErrTexts(code, locale, dataDir)
  const clue = permissionCodeLabel(code)
  return { kind: 'permission', code, clue, detail: (detail || clue).slice(-300), ...texts, message: texts.notice }
}

/** 从 Core 的退出日志 / stderr 里认出权限类错误；不是权限问题返回 null。
 *  认识 Python：`PermissionError: [WinError 5] 拒绝访问`、Node/PowerShell：`EACCES` / `Access is denied`、
 *  Windows 中文系统：`拒绝访问`、`[Errno 13]`、`0x80070005`。 */
export function classifyCoreExitError(text: string, dataDir: string = VARIANT.dataDir, locale?: string): CoreExitError | null {
  const raw = text ?? ''
  const m = CORE_PERMISSION_RE.exec(raw)
  if (!m) return null
  const code = permissionCode(raw)
  const lines = raw.split(/\r?\n/).map((l) => l.trim()).filter((l) => CORE_PERMISSION_RE.test(l))
  const detail = (lines[lines.length - 1] || m[0]).slice(-300)
  const texts = permissionErrTexts(code, locale, dataDir)
  return { kind: 'permission', code, clue: m[0], detail, ...texts, message: texts.notice }
}

/** 权限失败的整句提示（给 splash / 日志 / 详情）；不是权限错误返回 null */
export function coreFailureNotice(text: string, locale?: string, dataDir: string = VARIANT.dataDir): string | null {
  return classifyCoreExitError(text, dataDir, locale)?.notice ?? null
}

/** 数据目录里需要轻量探测的位置：数据目录本身、keys、secrets、design\policies */
export function dataDirPermissionTargets(home: string, platform: NodeJS.Platform = process.platform): string[] {
  const j = (...parts: string[]) => join(platform, ...parts)
  return [home, j(home, 'keys'), j(home, 'secrets'), j(home, 'design', 'policies')]
}

/** 轻量只读探测：只列目录 / 查访问权 / 读取权限（不写、不删、不改），返回受阻的已存在路径（空 = 没问题或目录还不在）。
 *  注意目录可能因为 ACL 拒绝连 stat / exists 都失败：EACCES/EPERM 也当成「存在但受阻」，不能当成「不存在」跳过自愈。 */
export function dataDirBlockedPaths(home: string, platform: NodeJS.Platform = process.platform): string[] {
  if (!home) return []
  const blocked: string[] = []
  const p = platform === 'win32' ? path.win32 : path.posix
  const hasDir = (dir: string): boolean => {
    try { return statSync(dir).isDirectory() } catch (e) {
      const code = (e as NodeJS.ErrnoException).code
      return code === 'EACCES' || code === 'EPERM'
    }
  }
  for (const dir of dataDirPermissionTargets(home, platform)) {
    if (dir === home) {
      // 数据目录还不存在 = 还没装 / 首次准备，不修
      let exists = false
      try { exists = statSync(home).isDirectory() } catch (e) {
        const code = (e as NodeJS.ErrnoException).code
        if (code === 'EACCES' || code === 'EPERM') exists = true
      }
      if (!exists) return []
    } else if (!hasDir(dir)) continue
    try {
      accessSync(dir, constants.R_OK | constants.W_OK | constants.X_OK)
      readdirSync(dir)
    } catch {
      blocked.push(dir)
      continue
    }
    if (dir === p.join(home, 'keys')) {
      const key = p.join(dir, 'noise.key')
      let keyExists = false
      try { keyExists = statSync(key).isFile() } catch (e) {
        const code = (e as NodeJS.ErrnoException).code
        if (code === 'EACCES' || code === 'EPERM') keyExists = true
      }
      if (keyExists) {
        try { accessSync(key, constants.R_OK) } catch { blocked.push(key) }
      }
    }
  }
  return blocked
}

/** 取当前 Windows 用户名（icacls 授权用）：优先 USERNAME（与安装器 %USERNAME% 一致），没有就退回本进程用户 */
export function currentWindowsUser(env: Record<string, string | undefined> = process.env): string {
  const fromEnv = (env.USERNAME ?? env.USER ?? '').trim()
  if (fromEnv) return fromEnv
  try { return (userInfo().username ?? '').trim() } catch { return '' }
}

/** 自愈命令：对数据目录递归补当前用户完全控制（只改 ACL；不删除、不覆盖、不移动任何密钥 / 数据库文件） */
export function dataDirAclCommand(dataDir: string, user: string, platform: NodeJS.Platform = process.platform,
                                  env: Record<string, string | undefined> = process.env): Command {
  const clean: Record<string, string> = {}
  for (const [k, v] of Object.entries(env)) if (v !== undefined) clean[k] = v
  return {
    cmd: platform === 'win32' ? 'icacls.exe' : 'icacls',
    args: [dataDir, '/grant', `${user}:(OI)(CI)F`, '/T', '/C'],
    env: clean,
  }
}

/** icacls 即使带 /C 忽略单文件失败、退出码仍是 0；输出里出现这些字样（或修后探测仍受阻）就不能算修好 */
const ICACLS_FAILED_RE = /Failed processing\s*[1-9]|失败处理\s*[1-9]|(?:Access is denied|拒绝访问|0x80070005)/i

export interface DataDirHealResult {
  /** 真的跑了 icacls 吗 */
  attempted: boolean
  ok: boolean
  /** 同 ok（直观字段） */
  healed: boolean
  /** still-blocked = icacls 退出码 0 但输出报告失败或修后实测目标仍不可读（常见于管理员属主目录） */
  reason: 'not-win32' | 'missing' | 'accessible' | 'healed' | 'icacls-failed' | 'still-blocked' | 'already-attempted' | 'no-user'
  status?: number | null
  target?: string
  blocked?: string[]
  output?: string
}

export interface HealDataDirOptions {
  platform?: NodeJS.Platform
  user?: string
  env?: Record<string, string | undefined>
  /** true = 已经自动尝试过一次修复，不再重复（防死循环保护由调用方持有，这里也兜底） */
  attempted?: boolean
  /** 已经看到 PermissionError 时强制修（跳过探测）；默认只在探测确认受阻时修 */
  force?: boolean
  /** 可替的只读探测（默认 dataDirBlockedPaths） */
  blocked?: (home: string) => string[]
  /** 可替的修后验证：返回仍不可读的路径（空 = 真的修好了；默认 dataDirBlockedPaths） */
  verify?: (home: string) => string[]
  /** 可替的 icacls 执行器（必须返回 RunResult；LocalCore 用 this.exec，测试用假 runner） */
  run: (c: Command) => Promise<RunResult>
  log?: (m: string) => void
}

/** 数据目录权限自愈（Windows）：目录存在且当前用户访问受阻（或 force=true + 已看到权限错）时，
 *  跑 `icacls <dataDir> /grant "<user>:(OI)(CI)F" /T /C`，并带「最多一次」保护。
 *  只动 ACL：任何情况下都不删除 / 覆盖 keys\noise.key、secrets、design\policies 或数据库。 */
export async function healDataDirPermissions(home: string, opts: HealDataDirOptions): Promise<DataDirHealResult> {
  const platform = opts.platform ?? process.platform
  if (platform !== 'win32') return { attempted: false, ok: false, healed: false, reason: 'not-win32' }
  if (!home) return { attempted: false, ok: false, healed: false, reason: 'missing' }
  if (opts.attempted) return { attempted: false, ok: false, healed: false, reason: 'already-attempted' }
  // 目录必须在：不存在就直接跳过（绝不创建、更不删任何东西）
  let exists = false
  try { exists = statSync(home).isDirectory() } catch (e) {
    const code = (e as NodeJS.ErrnoException).code
    exists = code === 'EACCES' || code === 'EPERM'
  }
  if (!exists) return { attempted: false, ok: false, healed: false, reason: 'missing' }
  const blocked = opts.force
    ? [home]
    : (opts.blocked ?? ((h) => dataDirBlockedPaths(h, platform)))(home)
  if (!opts.force && blocked.length === 0) return { attempted: false, ok: false, healed: false, reason: 'accessible' }
  const user = (opts.user ?? currentWindowsUser(opts.env)).trim()
  if (!user) return { attempted: false, ok: false, healed: false, reason: 'no-user', blocked }
  const cmd = dataDirAclCommand(home, user, platform, opts.env ?? process.env)
  opts.log?.(`本机数据目录权限受阻（${blocked.join('、') || 'Core 报权限错误'}）：补当前用户 ${user} 的完全控制权限（只改 ACL，不动密钥和数据库）`)
  let r: RunResult
  try {
    r = await opts.run(cmd)
  } catch (e) {
    r = { status: -1, stderr: e instanceof Error ? e.message : String(e) }
  }
  const output = `${r.stderr || ''}${r.stderr && r.stdout ? '\n' : ''}${r.stdout || ''}`.trim().slice(-300)
  // /C 会把单文件失败吞掉、仍返回 0：必须同时看输出和修后的真实可读性，不能只看退出码
  const outputFailed = r.status === 0 && ICACLS_FAILED_RE.test(output)
  let residual: string[] = []
  if (r.status === 0 && !outputFailed) {
    try {
      residual = (opts.verify ?? ((h) => dataDirBlockedPaths(h, platform)))(home)
    } catch {
      residual = [home]
    }
  }
  const ok = r.status === 0 && !outputFailed && residual.length === 0
  const reason: DataDirHealResult['reason'] = ok ? 'healed' : (r.status === 0 ? 'still-blocked' : 'icacls-failed')
  const why = residual.length ? `仍不可读：${residual.join('、')}` : (output ? output : '退出码非 0')
  opts.log?.(`icacls ${home} /grant "${user}:(OI)(CI)F" /T /C → 退出码 ${r.status ?? '无'}${ok ? '' : `：${why}`}`)
  if (!ok) {
    opts.log?.(`普通权限无法修复管理员属主目录（${home}）：${why}；请用管理员身份再跑一次 icacls 或重新安装 Familiar（不要在管理员身份下运行 Familiar）`)
  }
  return { attempted: true, ok, healed: ok, reason, status: r.status, target: home, blocked, ...(output ? { output } : {}) }
}

/** 日志文件最后 maxBytes 字节（默认 2 KB）：Core 起不来 / 没就绪的原因都写在 pam-core.log 里，页面「查看详情」直接给人看（BUG-27）。
 *  以前只说一句「日志：<路径>」，用户得自己去翻文件；没有文件 / 读不动返回空串 */
export function logTail(file: string, maxBytes = 2048): string {
  try {
    const st = statSync(file)
    if (!st.isFile() || st.size === 0) return ''
    const len = Math.min(st.size, maxBytes)
    const buf = Buffer.allocUnsafe(len)
    const fd = openSync(file, 'r')
    try { readSync(fd, buf, 0, len, st.size - len) } finally { closeSync(fd) }
    return decodeOutput(buf).trim()
  } catch {
    return ''
  }
}

/** 端口上有没有人在听（TCP 连得上就算）：判断「端口被别的程序占着」用，超时 / 拒绝都算没有 */
export function portOpen(port: number, host = '127.0.0.1', timeoutMs = 400): Promise<boolean> {
  return new Promise((resolve) => {
    const s = connect({ port, host })
    const done = (v: boolean) => { s.destroy(); resolve(v) }
    s.setTimeout(timeoutMs, () => done(false))
    s.once('connect', () => done(true))
    s.once('error', () => done(false))
  })
}

/** 退出码的白话意思（Windows 的 NTSTATUS 退出码按无符号数认）；认不出的只写数字 */
export function exitMeaning(status: number | null): string {
  if (status === null) return L('程序被系统结束，没有正常退出', 'The program was ended by the system')
  if (status === -1) return L('这一步的程序没能启动（可能被安全软件拦了，或文件不在了）', 'The program could not start (security software may have blocked it, or the file is missing)')
  const u = status < 0 ? status + 2 ** 32 : status
  if (u === 0xC0000005) return L('程序崩溃了（内存访问错误）', 'The program crashed (memory access error)')
  if (u === 0xC0000135 || u === 0xC0000139) return L('这台电脑缺少程序要用的系统组件', 'This PC is missing a system component the program needs')
  if (u === 0xC000013A) return L('程序被中途打断（关了窗口或按了 Ctrl+C）', 'The program was interrupted (window closed or Ctrl+C)')
  if (u === 1) return L('程序报错后退出', 'The program exited with an error')
  if (u === 0) return L('程序说成功了，但要的文件没出现', 'The program reported success, but the expected files did not appear')
  return L('程序出错退出', 'The program exited with an error')
}

/** 子进程输出的字节 → 文字：先按 UTF-8 严格解；不是 UTF-8（Windows 命令行 / PowerShell 报错按系统代码页写，中文系统是 GBK）就按系统语言换一种解法。
 *  以前一律当 UTF-8，GBK 的中文报错成了「������ܾ����」 */
export function decodeOutput(buf: Buffer | Uint8Array, zh: boolean = /^zh/i.test(Intl.DateTimeFormat().resolvedOptions().locale)): string {
  try { return new TextDecoder('utf-8', { fatal: true }).decode(buf) } catch { /* 不是 UTF-8 */ }
  try { return new TextDecoder(zh ? 'gb18030' : 'windows-1252').decode(buf) } catch { return Buffer.from(buf).toString('latin1') }
}

/** PowerShell 的错误流被重定向时会包成 CLIXML（#< CLIXML + <S S="Error">…_x000D__x000A_</S>）：还原成人能读的文字 */
export function clixmlText(s: string): string {
  if (!/^#< CLIXML/.test(s.trimStart())) return s
  const out = [...s.matchAll(/<S S="(?:Error|error)">([\s\S]*?)<\/S>/g)].map((m) => m[1])
  const text = out.join('').replace(/_x000D_|_x000A_/gi, '\n').replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"').replace(/&apos;/g, "'").replace(/&amp;/g, '&')
  return text.trim() || s
}

/** 一步失败时给「查看详情」用的原因：最后几行输出（先看 stderr，没有就看 stdout）+ 退出码的白话意思 + 完整记录放在哪。
 *  always=false 且 stderr 本来就有话时，只回 stderr 的末尾（和以前一样）；输出是空的（以前只剩一个「1」）就一定带上后两项 */
export function describeFailure(r: RunResult, logFile: string, always = false): string {
  const err = clixmlText(r.stderr || '').trim()
  const lastLines = (t: string) => t.split(/\r?\n/).map((x) => x.trim()).filter(Boolean).slice(-5).join('\n').slice(-400)
  const tail = lastLines(err) || lastLines(String(r.stdout || ''))
  if (err && !always && err === (r.stderr || '').trim()) return err.slice(-400)
  return `${tail || L('（这一步没有任何输出）', '(this step printed nothing)')}\n${L('退出码', 'Exit code')} ${r.status ?? L('无', 'none')}${L('：', ': ')}${exitMeaning(r.status)}${L('。完整记录：', '. Full log: ')}${logFile}`
}

export interface RunResult { status: number | null; stderr: string; stdout?: string }

/** 卡顿看门（uv python install 换源用，BUG-38）：windowMs 内 dir 增长不到 needBytes 就结束这一步 */
export interface RunWatch { dir: string; windowMs: number; needBytes: number }

export interface Runner {
  run(c: Command): RunResult
  /** 不阻塞主进程的 run（准备运行环境要几分钟，期间页面还要能读进度）；测试替身可以不给，退回 run */
  runAsync?(c: Command): Promise<RunResult>
  /** 带卡顿看门的 run（窗口内目录没长够就结束它）：测试替身不给就退回 runAsync */
  runWatch?(c: Command, watch: RunWatch): Promise<RunResult>
  start(c: Command, logFile: string): Promise<number | undefined>
  kill(pid: number): void
  alive(pid: number): boolean
  /** 探活：headers 是壳向本机 Core 发请求要带的头（B1 的 X-Pam-Local，见 pamLocalHeaders）；给了就带 */
  health(url: string, headers?: Record<string, string>): Promise<unknown>
  /** 结束这台电脑上**属于这个数据目录**的残留进程（看护、旧核、计划任务拉起的）；别人的只回在报告里。
   *  own 是归属证据（pid 文件 / 自己的子进程 / 数据目录）：没有证据的进程一律不动。测试替身可以不给 */
  stopLeftovers?(port: number, own?: OwnEvidence): Promise<LeftoverReport | void>
}

/** 只留末尾 64 KB（分块解码会把多字节字符劈成两半，所以按字节收、结束时一次解码） */
const keepTail = (a: Buffer, d: Buffer): Buffer => { const b = Buffer.concat([a, d]); return b.length > 65_536 ? b.subarray(b.length - 65_536) : b }

export const realRunner: Runner = {
  run(c) {
    const r = spawnSync(c.cmd, c.args, { env: c.env, windowsHide: true, maxBuffer: 16 * 1024 * 1024 })
    return { status: r.error ? -1 : r.status, stderr: r.error ? String(r.error) : r.stderr ? decodeOutput(r.stderr) : '', stdout: r.stdout ? decodeOutput(r.stdout) : '' }
  },
  runAsync(c) {
    return new Promise((resolve) => {
      let err: Buffer = Buffer.alloc(0), out: Buffer = Buffer.alloc(0)
      const child = spawn(c.cmd, c.args, { env: c.env, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'] })
      child.stdout?.on('data', (d: Buffer) => { out = keepTail(out, d) })
      child.stderr?.on('data', (d: Buffer) => { err = keepTail(err, d) })
      child.on('error', (e) => resolve({ status: -1, stderr: String(e), stdout: decodeOutput(out) }))
      child.on('close', (code) => resolve({ status: code, stderr: decodeOutput(err), stdout: decodeOutput(out) }))
    })
  },
  async runWatch(c, { dir, windowMs, needBytes }) {
    return new Promise((resolve) => {
      let err: Buffer = Buffer.alloc(0), out: Buffer = Buffer.alloc(0)
      const child = spawn(c.cmd, c.args, { env: c.env, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'] })
      child.stdout?.on('data', (d: Buffer) => { out = keepTail(out, d) })
      child.stderr?.on('data', (d: Buffer) => { err = keepTail(err, d) })
      // 每过一个窗口比一次目录大小：一个窗口内长不到 needBytes 就当这个源卡住了，结束它换下一个
      let stalled = ''
      let watching = true
      const watch = async () => {
        let before = await dirBytes(dir)
        while (watching && child.exitCode === null) {
          await new Promise((r) => setTimeout(r, windowMs))
          if (!watching || child.exitCode !== null) return
          const now = await dirBytes(dir)
          if (now - before >= needBytes) { before = now; continue }
          const seconds = Math.round(windowMs / 1000), kb = Math.round(needBytes / 1024)
          stalled = L(`下载太慢（${seconds} 秒不到 ${kb} KB）：换下一个源`, `Download too slow (less than ${kb} KB in ${seconds} seconds). Trying the next source.`)
          child.kill()
          return
        }
      }
      void watch()
      child.on('error', (e) => { watching = false; resolve({ status: -1, stderr: String(e), stdout: decodeOutput(out) }) })
      child.on('close', (code) => {
        watching = false
        resolve({ status: stalled ? -1 : code, stderr: `${stalled ? `${stalled}\n` : ''}${decodeOutput(err)}`, stdout: decodeOutput(out) })
      })
    })
  },
  async start(c, logFile) {
    if (process.platform === 'win32') {
      const r = await this.runAsync!(detachedStartCommand(c, logFile))
      const pid = Number((r.stdout || '').trim().split(/\r?\n/).pop())
      if (r.status !== 0 || !Number.isInteger(pid) || pid <= 0) throw new Error(L('没能启动：', 'Could not start Familiar: ') + (r.stderr.trim().slice(-400) || r.status))
      return pid
    }
    const fd = openSync(logFile, 'a')
    try {
      const opts: SpawnOptions = { env: c.env, detached: true, windowsHide: true, stdio: ['ignore', fd, fd] }
      const child = spawn(c.cmd, c.args, opts)
      child.unref()
      return child.pid
    } finally {
      closeSync(fd)
    }
  },
  kill(pid) {
    if (process.platform === 'win32') spawnSync('taskkill', ['/PID', String(pid), '/T', '/F'], { windowsHide: true })
    else try { process.kill(-pid, 'SIGTERM') } catch { try { process.kill(pid, 'SIGTERM') } catch { /* 已退出 */ } }
  },
  alive(pid) {
    try { process.kill(pid, 0); return true } catch { return false }
  },
  async stopLeftovers(port, own = emptyOwn()) {
    if (process.platform === 'win32') {
      const r = await this.runAsync!({
        cmd: 'powershell.exe',
        args: ['-NoProfile', '-NonInteractive', '-Command', stopLeftoversScript(port, path.dirname(process.execPath), own)],
        env: process.env as Record<string, string>,
      })
      // 脚本把「这个端口的进程不是我的」按 `warn ` 行写在 stdout 上：照原样交回去记日志
      const warnings = (r.stdout ?? '').split(/\r?\n/).map((l) => l.trim()).filter((l) => l.startsWith('warn '))
      return { killed: [], kept: [], warnings }
    }
    // Linux：扫 /proc/<pid>/cmdline + environ（纯 Node，不依赖 ps / pgrep / pkill）；其它平台（macOS 开发机）由 launchd 的 label 管，没有端口扫描式清理
    if (process.platform === 'linux') return stopLeftoversLinux(port, { own })
    return emptyReport()
  },
  async health(url, headers) {
    // 不用全局 fetch（Electron 内置 undici）：杀核瞬间连接重置 + AbortSignal 会触发 Socket.onHttpSocketError 读 null.statusCode 的主进程未捕获异常。
    // 直接用 node:http / node:https 的 request，异常、超时、断链都走 finish(null) 单一 settle，并显式 destroy 请求。
    let target: URL
    try { target = new URL(`${url}/v1/health`) } catch { return null }
    const request = target.protocol === 'https:' ? httpsRequest : target.protocol === 'http:' ? httpRequest : undefined
    if (!request) return null
    return await new Promise<unknown>((resolve) => {
      let settled = false
      let timer: NodeJS.Timeout | undefined
      let req: ClientRequest | undefined
      const finish = (v: unknown) => {
        if (settled) return
        settled = true
        if (timer) clearTimeout(timer)
        try { if (req && !req.destroyed) req.destroy() } catch { /* 已经断了 */ }
        resolve(v)
      }
      timer = setTimeout(() => finish(null), 1500)
      try {
        req = request(target, { method: 'GET', ...(headers && Object.keys(headers).length ? { headers } : {}) }, (res: IncomingMessage) => {
          if (res.statusCode === undefined || res.statusCode < 200 || res.statusCode >= 300) { res.resume(); finish(null); return }
          const chunks: Buffer[] = []
          res.on('data', (chunk: Buffer | string) => chunks.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk)))
          res.on('end', () => {
            try { finish(JSON.parse(Buffer.concat(chunks).toString('utf8'))) } catch { finish(null) }
          })
          res.on('error', () => finish(null))
          res.on('aborted', () => finish(null))
          res.on('close', () => { if (!res.complete) finish(null) })
        })
        req.on('error', () => finish(null))
        req.on('timeout', () => finish(null))
        req.setTimeout(1500)
        req.end()
      } catch {
        finish(null)
      }
    })
  },
}

export class LocalCore {
  /** 「准备运行环境」这会儿在做哪一小步（进度每几秒带给页面） */
  private phase: LocalPhase | undefined
  /** 最近一次 start() 真的起了个进程：pid 文件里的进程没了 = Core 启动中崩了，不用等满超时（BUG-27） */
  private spawned: number | undefined
  /** W5：数据目录权限自愈预算（每个实例最多自动修一次；成功 serving 后清零，永久失败时不再反复拉起） */
  private healTried = false
  /** W5：本进程最近一次认出的权限类错误（及时给状态 / 提示，不等下次读盘） */
  private permissionFailure: CoreExitError | null = null
  /** W5：最近一次 start() 时两份日志的大小；只认这一次起的 Core 新写出来的退出错误，不把旧日志当现错 */
  private logMark: { log: number; coreLog: number } | null = null

  constructor(readonly layout: CoreLayout, private readonly runner: Runner = realRunner,
              private readonly baseEnv: Record<string, string | undefined> = process.env,
              /** 放行入站的实现（默认 allowFirewallRule：只在 Windows 上真跑）。测试换成假的，看 start() 补完配置之后有没有调它 */
              private readonly firewall: typeof allowFirewallRule = allowFirewallRule,
              /** W5：权限自愈的可替实现（默认按 layout.platform 走 win32 + 真 icacls；测试替身可只换探测 / 执行器） */
              private readonly perm: {
                platform?: NodeJS.Platform
                blocked?: (home: string) => string[]
                verify?: (home: string) => string[]
                run?: (c: Command) => Promise<RunResult>
              } = {},
              /** 退休本机核前先停看护（main.ts 注入 core-keeper 的 haltKeeper；默认没有看护） */
              private readonly haltKeeper: () => Promise<unknown> = async () => 'absent') {}

  private get permissionPlatform(): NodeJS.Platform { return this.perm.platform ?? this.layout.platform }

  private get p() { return paths(this.layout) }
  private env() { return coreEnv(this.layout, this.baseEnv) }

  /** 这一份实例真正用的端口：layout.port > PAM_PORT（env / 配置）> build-info 的默认值。
   *  同机两个不同 PAM_HOME 的实例各用各的，不再都挤在 build-info 写死的那一个上 */
  get port(): number { return layoutPort(this.layout, this.baseEnv) }
  /** 这一份实例的本机核地址（端口同上） */
  get url(): string { return soloUrl(this.port) }
  get hostId(): string { return hostIdOfHome(this.layout.home) }

  /** 归属证据：这个数据目录记着的 pid（壳写的 pam-core.pid + Core 写的 core.json 持有者）、目录本身、这一轮起的子进程。
   *  清理残留时只认这些——按端口 / 命令行形状扫着杀会停掉同一台机器上另一个 PAM_HOME 的 Familiar（P1） */
  ownEvidence(): OwnEvidence {
    const pids: number[] = []
    const pid = this.pid()
    if (pid) pids.push(pid)
    const held = this.holderPid()
    if (held) pids.push(held)
    return { homes: [this.layout.home], pids: [...new Set(pids)], spawned: this.spawned ? [this.spawned] : [] }
  }

  /** 包里带了 Core 才能装 */
  get bundled(): boolean { return existsSync(this.p.lock) }
  /** 装过（config 写过）且没退休：再点只启动。退休后（retired.json 在）当没装：看护退出、壳不再起它、首次页可以重新装 */
  get installed(): boolean { return existsSync(this.p.config) && !this.retired }
  /** 加入了别处的 Familiar 后这台电脑上的本机核退休了（数据在 archive/ 里，没删） */
  get retired(): boolean { return existsSync(this.p.retired) }

  /** 机器本地 Runtime 就位：建目录 + 把老位置（数据目录里的 runtime/）搬出来（老用户不用重下 Python） */
  private runtimeReady(): void {
    mkdirSync(this.p.runtime, { recursive: true })
    migrateRuntime(this.p.legacyRuntime, this.p.runtime)
  }

  /** 设备绑定了 bound（别处 Familiar 的 host_id）：本机核还在答话、host_id 却不是它，就退休本机核——停掉、数据移进存档、不再随登录启动。
   *  本机核没在答话 / 老核没有 host_id / 就是它：不动。返回是否退休了 */
  async retireIfOther(bound: unknown, stillBound = () => true): Promise<boolean> {
    if (!this.installed || !hostIdOk(bound)) return false
    const body = await this.runner.health(this.url)
    const got = body && typeof body === 'object' ? (body as Record<string, unknown>).host_id : undefined
    // 探测、停机期间可能重置或再次切换主机，旧回调不能停用、归档当前数据。
    if (!hostMismatch(bound, got) || await this.foreignCore(body) || !stillBound()) return false
    // 先停看护再停核：看护每 10 秒一拍，核先停了它下一拍又把本机 18820 拉起来，端口永远放不开、retired.json 也写不下去
    try { await this.haltKeeper() } catch (e) { console.warn(`切远程前停本机看护失败：${e instanceof Error ? e.message : String(e)}`) }
    if (!stillBound()) return false
    await this.quiesce(10_000, 250, true, stillBound)
    if (await this.serving() || !stillBound()) return false  // 停不下来（不是我们起的）：数据不动
    retireDir(this.layout.home, String(bound).toLowerCase())
    return true
  }

  /** 本机核运行环境（PAM_HOME / PYTHONPATH / 端口 / PAM_GROUP 等）：NodeService 起 DSH Worker、解析本地模型事实时用同一份。 */
  runtimeEnv(): Record<string, string> {
    return this.env()
  }

  /** 已装好的依赖环境里的 Python；还没 prepare 过时返回空串（调用方回退 PATH 上的 python，或等待安装完成）。 */
  pythonExecutable(): string {
    return this.envPy()
  }

  private async uv(): Promise<string> {
    if (existsSync(this.p.bundledUv)) return this.p.bundledUv
    if (existsSync(this.p.installedUv)) return this.p.installedUv
    // Linux 发行版常常已经装过 uv：PATH 上有就直接用，不再下一遍（都没有才走官方安装脚本）
    const onPath = findOnPath('uv', this.layout.platform, this.baseEnv)
    if (onPath) return onPath
    this.phase = 'tool'
    const c = uvInstallCommand(this.layout, this.env())
    const r = await this.exec(c)
    if (r.status !== 0 || !existsSync(this.p.installedUv)) throw this.stepFailed(L('安装 uv 失败', 'Installing uv failed'), c, r, true)
    return this.p.installedUv
  }

  /** 一步没成：完整输出记进数据目录里的 install-failures.log（页面「查看详情」写了路径），返回带原因的 InstallError */
  private stepFailed(prefix: string, c: Command, r: RunResult, always = false): InstallError {
    const detail = describeFailure(r, this.p.installLog, always)
    try {
      mkdirSync(this.layout.home, { recursive: true })
      appendFileSync(this.p.installLog, `[${new Date().toISOString()}] ${prefix}\n${L('命令：', 'Command: ')}${path.basename(c.cmd)} ${c.args.join(' ').slice(0, 300)}\n${L('退出码：', 'Exit code: ')}${r.status ?? L('无', 'none')}\n--- stderr ---\n${r.stderr || ''}\n--- stdout ---\n${r.stdout || ''}\n\n`)
    } catch { /* 记不下来不挡着报原因 */ }
    return failWith(prefix, detail, `${clixmlText(r.stderr || '')}\n${r.stdout || ''}`.slice(-2000))
  }

  /** 装 uv / Python / 依赖都要几十秒到几分钟，一律不阻塞主进程（同步跑时点「在这台电脑上运行」后界面卡住不动） */
  private exec(c: Command): Promise<RunResult> {
    return this.runner.runAsync ? this.runner.runAsync(c) : Promise.resolve(this.runner.run(c))
  }

  /** 带卡顿看门的 exec：这条路要有「这个源不行了」的判据（测试替身没有 runWatch 就退回普通 exec） */
  private execWatch(c: Command, watch: RunWatch): Promise<RunResult> {
    return this.runner.runWatch ? this.runner.runWatch(c, watch) : this.exec(c)
  }

  private readText(f: string): string | undefined {
    try { return readFileSync(f, 'utf8') } catch { return undefined }
  }

  /** 数据目录里的 Python 3.12；没有就装，下不动按 python_mirrors 换源 */
  private async python(uv: string): Promise<string> {
    const env = this.env()
    this.phase = 'python'
    const found = async () => {
      const r = await this.exec(pythonFindCommand(uv, env))
      return r.status === 0 ? (r.stdout || '').trim().split(/\r?\n/).pop() || '' : ''
    }
    let py = await found()
    if (py) return py
    const errs: string[] = []
    const tomls = [this.readText(this.p.policyOverride), this.readText(this.p.policy)]
    let mirrors = pythonMirrors(...tomls)
    const probe = policyValue('python_speed_probe', ...tomls), def = policyValue('python_default', ...tomls)
    if (probe && def && mirrors.length > 1) {
      mirrors = await rankPythonMirrors(mirrors, def, probe, Number(policyValue('speed_probe_bytes', ...tomls)) || 262144,
        (Number(policyValue('probe_timeout_s', ...tomls)) || 5) * 1000)
    }
    // BUG-38：进程还活着、字节却不动（镜像卡住）时以前要等 uv 自己的超时（几分钟，页面全程 0.0 MB）。
    // 现在 slow_window_s 内 Python 目录长不到 slow_min_kbps KB 就结束它、换下一个源（与 core_env.py 装依赖那一步同一套键）
    const policyNum = (key: string, dflt: number) => {
      const v = Number(policyValue(key, ...tomls))
      return Number.isFinite(v) ? v : dflt
    }
    const windowS = policyNum('slow_window_s', SLOW_WINDOW_S), minKbps = policyNum('slow_min_kbps', SLOW_MIN_KBPS)
    // 0 = 关掉这个看门（同 core_env.py：window 或阈值不是正数就不设看门）
    const watch = windowS > 0 && minKbps > 0 ? { dir: this.p.pythonDir, windowMs: windowS * 1000, needBytes: minKbps * 1024 * windowS } : null
    for (const m of mirrors) {
      const c = pythonInstallCommand(uv, env, m)
      const r = await (watch ? this.execWatch(c, watch) : this.exec(c))
      if (r.status === 0 && (py = await found())) return py
      errs.push(r.stderr.trim().slice(-300))
    }
    // 只有报错原文真是网络问题才说网络；文件被占用 / 目录不存在 / 磁盘满如实说，不让用户白查网络
    const all = errs.join('\n'), last = errs[errs.length - 1] ?? ''
    const kind = classifyFailure(all)
    if (kind === 'network') throw new InstallError(`${L('下载不了 Python 3.12（网络不通），联网后再试：', 'Could not download Python 3.12 (network unreachable). Reconnect and try again: ')}${last}`, kind)
    if (kind === 'files') throw new InstallError(`${L('装 Python 3.12 时，数据目录里的文件被占用或刚被清掉：', 'While installing Python 3.12, a file in the data folder was in use or had just been removed: ')}${last}`, kind)
    if (kind === 'disk') throw new InstallError(`${L('装 Python 3.12 时磁盘空间不够：', 'Not enough disk space to install Python 3.12: ')}${last}`, kind)
    throw new InstallError(`${L('没能装上 Python 3.12：', 'Could not install Python 3.12: ')}${last}`, kind)
  }

  /** 包内离线种子那条路（打包期 --seed 打的 runtime-seed.tar.gz）：返回这次起 Core 的 env python；
   *  种子用不上（没有 / 读不出 / 不是这台机器和架构的 / 解不开 / ensure 失败）返回 ''，调用方回退在线安装。
   *
   *  P2 单遍落位：以前是「解一次 manifest.json → 再解一次 python/ 树 → core_env.py 里再整包解一遍」，
   *  187s 里有两遍是白解的（还没算 Windows 上解完再建 venv 的第三遍）。现在：
   *   1) 1ms 读同目录的 seed-manifest.json（打包脚本写的 400B 旁证，与 tar 里的 manifest.json 一致）判
   *      lock_hash / platform / arch——不用为了看 manifest 先解一遍包；
   *   2) 系统 tar **一次**解全包到 <runtime>/envs/<哈希>.stage；
   *   3) 拿 <stage>/<python_rel> 跑 core_env.py ensure --seed-dir <stage>：那边只把解好的树搬进环境
   *      （同一块盘上是 rename），**不再碰 tar**。
   *
   *  为什么不能直接 `uv → python → ensure --seed`：跑 ensure 本身要先有一个 python，而链上那个 python 正是 uv 装出来的
   *  （`uv python install` 要联网）。干净机器断网就卡在那一环，包里的种子永远轮不到用（鸡生蛋）。
   *  种子里的 python/ 是整棵解释器树：解出来就能跑 core_env.py（-I 只靠标准库），命中种子时 uv 一次都不调。
   *  所以 --uv 只传包里带的那份、没有就传空串：这一步绝不触发下载，uv 只在种子用不上要走 deps-mirror 时才需要。 */
  private async seedPython(): Promise<string> {
    if (!existsSync(this.p.seed)) return ''
    const plat = this.layout.platform
    let stage = ''
    try {
      const man = await this.seedManifest()
      if (!man) return ''
      // 必须先比哈希再走下面的快路径：core_env.py 拿 sha256(uv.lock) 前 12 位当这一版环境的目录名，也正是它校验种子的判据。
      // 不比的话，一份旧种子（混合包：种子与当前 uv.lock 不是同一次打的）会让这一版照着种子的哈希**复用上一版的依赖环境**，
      // 顺带绕过 core_env.py 的哈希校验和它对 deps-status.json 的写入——那是「装错版本」，不是「复用」。
      // 判据与它同一套（同一个 digest、同一句口径）：对不上就当种子不是这一版的，回在线路径。
      const want = this.lockHash()
      // 读不出 uv.lock（包不完整）时比不了：不因此挡路，照旧往下走（prepare 早就在 this.bundled 上拦过一道）
      if (want && want !== man.lock_hash) {
        console.warn(`离线种子不是这一版的（uv.lock 变了：${want} ≠ ${man.lock_hash}）：改走在线安装`)
        return ''
      }
      // 这一版环境上次就装好了（断网重开、二次启动）：直接用它——uv、网络、解包一样都不碰。
      // deps-status.json 不在这里写：那是 core_env.py 的账（它每次 ensure 都按 want 记 source / missing），壳替它写只会写错一版。
      // want 已经和 seed 的哈希对上，说明壳与 core_env.py 算的是同一版依赖：之后 ensure 被调到时走的是同一个快路径
      // （core_env.py 的 ensure 先看 envs/<w>/<.ready> + env python 在就立刻返回，同样什么都不装）。
      // 目录名用种子的哈希（上面已经比过：want 非空时两者相等）；want 为空（锁文件读不出）就不敢直接复用，交给 ensure 定夺
      const dir = join(plat, this.p.envs, man.lock_hash)
      const envPy = join(plat, dir, plat === 'win32' ? 'Scripts' : 'bin', exe(plat, 'python'))
      if (want && existsSync(join(plat, dir, '.ready')) && existsSync(envPy)) return envPy
      if (man.platform !== plat || !seedArchOk(man.arch)) {
        console.warn(`离线种子是 ${man.platform}/${man.arch} 的，这台是 ${plat}/${process.arch}：改走在线安装`)
        return ''
      }
      // 单遍解压：整包一次解到 <runtime>/envs/<哈希>.stage（与 core_env.py 的 .stage 是同一个位置：它原地搬，不复制）
      stage = seedStageDir(this.layout, man.lock_hash)
      try { rmSync(stage, { recursive: true, force: true }) } catch { /* 上一轮残留删不掉就覆盖解 */ }
      mkdirSync(stage, { recursive: true })
      if (!(await this.seedExtract(stage, []))) return ''
      const bootstrap = join(plat, stage, ...man.python_rel.split('/'))
      if (!existsSync(bootstrap)) return ''
      this.phase = 'deps'
      const c = ensureEnvCommand(this.layout, bootstrap, existsSync(this.p.bundledUv) ? this.p.bundledUv : '', this.env(),
        { wheels: existsSync(this.p.wheels), seedDir: stage })
      const r = await this.exec(c)
      const out = (r.stdout || '').trim().split(/\r?\n/).pop() || ''
      if (r.status === 0 && out) return out
      // 这里失败不抛：种子坏掉 / 半下载的包是常见事，让下面的在线路径按原来的文案和分类（network / files / disk）报错
      console.warn(`离线种子没能落位（退出码 ${r.status ?? L('无', 'none')}）：${(r.stderr || '').trim().split(/\r?\n/).slice(-3).join(' ').slice(-300)}，改走在线安装`)
      return ''
    } catch (e) {
      console.warn('离线种子那条路没走通，改走在线安装：', e instanceof Error ? e.message : String(e))
      return ''
    } finally {
      // 解开的解释器树几百兆：ensure 已经把环境落到 envs/<哈希>，stage 剩下的是空壳（它原地搬空了）；删不掉也不挡这次启动
      try { if (stage) rmSync(stage, { recursive: true, force: true }) } catch { /* 文件还被占着：下一轮启动再删 */ }
    }
  }

  /** 种子的 manifest：先读同目录的 seed-manifest.json（1ms：打包脚本与 tar 同时写的那份旁证）；
   *  老包里没有这份旁证，才从 tar 里解一次 manifest.json（兼容旧包，慢但只慢这一下）。 */
  private async seedManifest(): Promise<SeedManifest | undefined> {
    const side = parseSeedManifest(this.readText(this.p.seedManifest))
    if (side) return side
    const tmp = mkdtempSync(path.join(tmpdir(), 'familiar-seed-manifest-'))
    try {
      if (!(await this.seedExtract(tmp, ['manifest.json']))) return undefined
      return parseSeedManifest(this.readText(join(this.layout.platform, tmp, 'manifest.json')))
    } finally {
      try { rmSync(tmp, { recursive: true, force: true }) } catch { /* 交给系统临时目录 */ }
    }
  }

  /** 从种子 tar 里解出这几个成员到 dir（members 为空 = 整包）；tar 本身失败（包不完整 / 不是 gz）返回 false */
  private async seedExtract(tmp: string, members: string[]): Promise<boolean> {
    const r = await this.exec(seedExtractCommand(this.layout, this.p.seed, tmp, members, this.env()))
    return r.status === 0
  }

  /** 这一版 uv.lock 的哈希（同 core_env.py 的 lock_hash）；读不出锁文件返回 ''：比不了，种子那条路照旧往下走 */
  private lockHash(): string {
    try { return lockDigest(readFileSync(this.p.lock)) } catch { return '' }
  }

  /** 这一版的依赖环境（core_env.py）：装好的直接用；装不上用上一版的环境，Core 在端上提示；都没有才失败 */
  private async envPython(): Promise<string> {
    // 先走包里的离线种子：首装 0 网络（断网也装得出来）；种子用不上才回退 uv → Python 3.12 → deps-mirror 这条在线路径
    const seeded = await this.seedPython()
    if (seeded) return seeded
    const uv = await this.uv()
    const py = await this.python(uv)
    this.phase = 'deps'
    // 没有种子就回退 deps-mirror（wheels → 镜像）；种子在但没被用上（不是这台机器的 / 解不开）也照旧传给它，判断权在 core_env.py
    const c = ensureEnvCommand(this.layout, py, uv, this.env(), { wheels: existsSync(this.p.wheels), seed: existsSync(this.p.seed) ? this.p.seed : undefined })
    const r = await this.exec(c)
    const out = (r.stdout || '').trim().split(/\r?\n/).pop() || ''
    if (r.status !== 0 || !out) throw this.stepFailed(L('依赖没装上', 'Installing dependencies failed'), c, r)
    return out
  }

  /** 数据目录里装好过的那几个 Python 环境（core_env.py 的 runtime/envs/<锁哈希>/bin|Scripts/python）里最新的一个；没有返回 ''。
   *  写 config 只需要标准库，走 envPython() 会连带再跑一遍 uv / core_env.py ensure（启动路径上不该为了补一行配置再装一次依赖） */
  private envPy(): string {
    const envs = this.p.envs
    let names: string[]
    try { names = readdirSync(envs) } catch { return '' }
    const found: { f: string; at: number }[] = []
    for (const n of names) {
      if (n.startsWith('.')) continue
      const d = join(this.layout.platform, envs, n)
      const f = join(this.layout.platform, d, this.layout.platform === 'win32' ? 'Scripts' : 'bin', exe(this.layout.platform, 'python'))
      try {
        if (!statSync(join(this.layout.platform, d, '.ready')).isFile() || !statSync(f).isFile()) continue
        found.push({ f, at: statSync(d).mtimeMs })
      } catch { /* 没装完 / 不是环境 */ }
    }
    return found.sort((a, b) => b.at - a.at)[0]?.f ?? ''
  }

  /** 只写配置（pam.conf.deploy_config），不装任何东西：`prepare()` 用它，正常启动（core-keeper → start()）也用它补配置。
   *  返回是否写了；没有装好的依赖环境返回 false（还没装过，交给「准备运行环境」）。失败抛 InstallError（prepare 里给页面看） */
  private async writeConfig(python?: string): Promise<boolean> {
    const py = python || this.envPy()
    if (!py) return false
    const locale = existsSync(this.p.locale) ? readFileSync(this.p.locale, 'utf8').trim() : undefined
    const c = prepareCommand(this.layout, py, this.env(), { web: existsSync(this.p.web), locale, engineAutosetup: VARIANT.engineAutosetup, relayAuto: VARIANT.relayAuto })
    this.phase = 'config'
    const r = await this.exec(c)
    if (r.status !== 0) throw this.stepFailed(L('准备这台电脑上的 Familiar 失败', 'Preparing Familiar on this computer failed'), c, r)
    return true
  }

  /** 装 uv / Python / 依赖、写 config（幂等；首次要下载，几分钟）。有 runAsync 时不阻塞主进程。
   *  干完落一份幂等标记（prepared.json）：紧随其后的 start() 判 stale 时看到它就不再白跑一遍配置 + 防火墙 */
  async prepare(): Promise<void> {
    if (!this.bundled) throw new Error(L('这个 Familiar 包没有带这台电脑上的 Familiar，请用完整安装包', 'This package does not include the local Familiar Core. Use the full installer.'))
    checkHome(this.layout.home, homedir(), this.layout.platform)
    mkdirSync(this.layout.home, { recursive: true })
    this.runtimeReady()
    const py = await this.envPython()
    // P2（断网首装 80.5s）：写配置（起一次 python 跑 deploy_config）与入站放行（起一次 powershell 跑
    // Get-NetFirewallRule + New-NetFirewallRule）**互不依赖**，只共用同一个 py 字符串。原来串着等，两段各自
    // 的冷启动全摊进首装（sunny 实测 config 1.5s + firewall 3.0s）；并行之后这一段是 max(1.5, 3.0) 而不是和。
    // allSettled 而不是 all：防火墙失败从来只是记一行日志、不影响这台电脑自己用（allowFirewall 自己吃异常、返回
    // false），配置失败才必须抛给页面——所以两份都收完再按各自口径处理，别让 firewalls 的失败盖掉配置的报错。
    const [cfg, fw] = await Promise.allSettled([this.writeConfig(py), this.allowFirewall(py)])
    if (cfg.status === 'rejected') throw cfg.reason
    const wroteConfig = cfg.value
    const firewallDone = fw.status === 'fulfilled' ? fw.value : false
    // 只在这一轮真的写过配置、而且 config.toml 确实在盘上时才落标记：没写成（没有环境 / 失败抛出）就没有可跳过的前提
    if (wroteConfig && existsSync(this.p.config)) this.writePreparedStamp(py, firewallDone)
  }

  /** prepare() 干完的记号：config 内容哈希 + 端口 + build + 防火墙放行的结论。写不下（只读目录 / 磁盘满）只记一行，
   *  不挡着「准备运行环境」这条路——大不了下一次 start() 照旧重做一遍 */
  private writePreparedStamp(python: string, firewallDone: boolean): void {
    try {
      mkdirSync(this.layout.home, { recursive: true })
      const stamp: PreparedStamp = {
        v: 1,
        config_hash: configHash(this.readText(this.p.config) ?? '', this.port),
        firewall_done: firewallDone,
        program: python ? resolveCoreProgram(python).program : '',
        port: this.port,
        ...(this.layout.build !== undefined ? { build: this.layout.build } : {}),
        ts: Date.now(),
      }
      writeFileSync(this.p.prepared, JSON.stringify(stamp), { mode: 0o600 })
    } catch (e) {
      console.warn('Failed to record the prepared stamp:', e instanceof Error ? e.message : String(e))
    }
  }

  /** 读回 prepared.json（没有 / 半截 / 形状不对都是 undefined：调用方当没有标记，照旧重做一遍） */
  private preparedStamp(): PreparedStamp | undefined {
    return parsePreparedStamp(this.readText(this.p.prepared))
  }

  /** 防火墙规则还在不在：一次 netsh 轻量查询（不用 PowerShell，省下 5–7s 的模块冷加载）。
   *  非 Windows 上放行本来就不做（allowFirewallRule 直接返回 false），这里不必查；
   *  查不动 / 输出里缺规则名或程序路径或端口 → false（回退到照常放行一遍） */
  private async rulePresent(program: string, port: number): Promise<boolean> {
    if (this.layout.platform !== 'win32') return true
    if (!program) return false
    try {
      const r = await this.exec(firewallShowCommand(this.layout, this.env()))
      if (r.status !== 0) return false
      return firewallRulePresent(FIREWALL_RULE_NAME, program, port, `${r.stdout ?? ''}\n${r.stderr ?? ''}`)
    } catch {
      return false
    }
  }

  /** 局域网自动监听（config 里的 lan_auto）绑的是本机私网地址：Windows 的入站默认被拦，不放行的话对面只会「连不上」。
   *  幂等（同一条命名规则，端口 / 程序对得上就 Set 一遍）；失败只记一行日志——没有管理员权限也照常跑，
   *  不影响这台电脑自己用。没有装好的依赖环境（python 为空）时什么都不做。返回是否确认放行成功（prepare 的标记要它） */
  private async allowFirewall(python: string): Promise<boolean> {
    if (!python) return false
    try {
      return await this.firewall((c) => this.exec(c), this.layout, python, this.env())
    } catch (e) {
      console.warn('Failed to allow the Familiar inbound port:', e instanceof Error ? e.message : String(e))
      return false
    }
  }

  private pid(): number | undefined {
    try {
      const n = Number(readFileSync(this.p.pid, 'utf8').trim())
      return Number.isInteger(n) && n > 0 ? n : undefined
    } catch {
      return undefined
    }
  }

  /** Core 自己记着的持有者 pid（<home>/core.json，core_lock.py 写的）：壳写的 pam-core.pid 之外的第二份归属证据 */
  private holderPid(): number | undefined {
    try {
      const n = Number((JSON.parse(readFileSync(this.p.coreJson, 'utf8')) as { pid?: unknown }).pid)
      return Number.isInteger(n) && n > 0 ? n : undefined
    } catch {
      return undefined
    }
  }

  /** 端口上答话的是这个数据目录的 Familiar 吗：/v1/health 的 host_id 对不上就是别人的（同机另一个 PAM_HOME 的实例）。
   *  老 Core 不报 host_id / 我们自己的数据目录还没有 keys（判不出）：当成是自己的，行为同以前 */
  async serving(): Promise<boolean> {
    const body = await this.runner.health(this.url, this.localHeaders())
    const ok = healthServing(body) && !(await this.foreignCore(body))
    if (ok) {
      // 这一轮权限已经恢复（Core 正常答话）：下次再遇到权限问题时允许再自愈一次，并清掉旧的失败状态
      this.healTried = false
      if (this.permissionFailure || existsSync(this.p.failure)) this.clearPermissionFailure()
    }
    return ok
  }

  /** W5：从日志尾巴 / 落盘状态取出当前权限失败（看护和壳是两个进程，落盘文件让壳也能看到看护认出的错）。
   *  只返回当前仍有效的：成功 serving 时已清掉；落盘文件超过 maxAgeMs 当旧记录。 */
  currentPermissionFailure(locale?: string, maxAgeMs = 10 * 60_000): CoreExitError | null {
    if (this.permissionFailure) {
      if (locale === undefined) return this.permissionFailure
      return corePermissionError(this.permissionFailure.code, this.permissionFailure.detail, VARIANT.dataDir, locale)
    }
    try {
      const raw = JSON.parse(readFileSync(this.p.failure, 'utf8')) as { kind?: unknown; code?: unknown; detail?: unknown; at?: unknown; dataDir?: unknown }
      if (raw.kind !== 'permission') return null
      if (typeof raw.at === 'number' && Number.isFinite(raw.at) && Date.now() - raw.at > maxAgeMs) return null
      const code = (['winerror5', 'permission_error', 'access_denied', 'eacces'].includes(String(raw.code)) ? raw.code : 'winerror5') as CorePermissionCode
      return corePermissionError(code, typeof raw.detail === 'string' ? raw.detail : '', typeof raw.dataDir === 'string' ? raw.dataDir : VARIANT.dataDir, locale)
    } catch { return null }
  }

  /** W5：给桌面壳 splash / 日志 / 详情用的权限失败提示（中英文跟着 locale）。不是权限问题返回 null。
   *  includeLog=false 时只看内存 / 落盘状态（waitServing 用它早退，避免把旧日志里的历史错误当现错）。 */
  failureNotice(locale?: string, opts: { includeLog?: boolean; maxAgeMs?: number } = {}): string | null {
    const cur = this.currentPermissionFailure(locale, opts.maxAgeMs)
    if (cur) return cur.notice
    if (opts.includeLog === false) return null
    // 没有落盘记录（例如老版本看护 / 刚起就崩、还没来得及写状态）：再看一眼本次启动后的日志尾巴
    const recent = this.logMark ? this.recentCoreText() : this.coreTailText()
    const err = classifyCoreExitError(recent, VARIANT.dataDir, locale)
    return err ? err.notice : null
  }

  private logSizes(): { log: number; coreLog: number } {
    const size = (f: string) => { try { return statSync(f).size } catch { return 0 } }
    return { log: size(this.p.log), coreLog: size(this.p.coreLog) }
  }

  /** 本次 start() 之后新写进两份 Core 日志的内容（只取尾部 64 KB 足够认错误；轮转/截短时退回整份尾巴） */
  private recentCoreText(maxBytes = 16_384): string {
    if (!this.logMark) return ''
    const parts: string[] = []
    for (const [f, mark] of [[this.p.log, this.logMark.log], [this.p.coreLog, this.logMark.coreLog]] as const) {
      try {
        const st = statSync(f)
        if (!st.isFile() || st.size === 0) continue
        const from = st.size < mark ? 0 : mark
        const len = Math.min(st.size - from, maxBytes)
        if (len <= 0) continue
        const buf = Buffer.allocUnsafe(len)
        const fd = openSync(f, 'r')
        try { readSync(fd, buf, 0, len, st.size - len) } finally { closeSync(fd) }
        parts.push(decodeOutput(buf))
      } catch { /* 读不到这一份（被占 / 权限）：另一份可能还有 */ }
    }
    return parts.join('\n')
  }

  /** 两份 Core 日志（pam-core.log 的 stderr 重定向 + logs/core.log 轮转日志）拼起来的尾巴 */
  private coreTailText(maxBytes = 2048): string {
    const both = stageText([this.p.log, this.p.coreLog], maxBytes)
    return both || logTail(this.p.log, maxBytes)
  }

  /** W5：把认出的权限错误落盘（%USERPROFILE%\.pam-solo\core-failure.json，只放分类/一行原文，不放密钥） */
  private recordPermissionFailure(err: CoreExitError): void {
    this.permissionFailure = err
    try {
      mkdirSync(this.layout.home, { recursive: true })
      writeFileSync(this.p.failure, JSON.stringify({
        v: 1, kind: err.kind, code: err.code, detail: err.detail, dataDir: VARIANT.dataDir, at: Date.now(),
      }), { mode: 0o600 })
    } catch { /* 数据目录本身不可写时写不下去：内存和日志里仍有可读提示 */ }
  }

  private clearPermissionFailure(): void {
    this.permissionFailure = null
    try { rmSync(this.p.failure, { force: true }) } catch { /* 清不掉只是留下旧状态，下次成功 serving 再清 */ }
  }

  /** W5：执行一次数据目录权限自愈（带「每个实例最多一次」预算）；force=true 用于已从日志认出权限错误 */
  private async healPermissions(force: boolean, reasonText = ''): Promise<DataDirHealResult> {
    const platform = this.permissionPlatform
    if (platform !== 'win32') return { attempted: false, ok: false, healed: false, reason: 'not-win32' }
    if (this.healTried) return { attempted: false, ok: false, healed: false, reason: 'already-attempted' }
    const res = await healDataDirPermissions(this.layout.home, {
      platform,
      env: this.baseEnv,
      attempted: this.healTried,
      force,
      ...(this.perm.blocked ? { blocked: this.perm.blocked } : {}),
      ...(this.perm.verify ? { verify: this.perm.verify } : {}),
      run: this.perm.run ?? ((c) => this.exec(c)),
      log: (m) => console.warn(m),
    })
    if (res.attempted) {
      this.healTried = true
      if (res.ok) {
        console.warn(`本机数据目录权限已补好（${this.layout.home}）：继续启动 Core，密钥和数据库未改动`)
        if (this.permissionFailure || existsSync(this.p.failure)) this.clearPermissionFailure()
        // 修好之后旧日志里的那条权限错不再代表下一次启动：把日志基线推到当前末尾（随后真正起进程前还会再记一次）
        this.logMark = this.logSizes()
      } else if (reasonText) {
        console.warn(`本机数据目录权限自愈没成功：${reasonText}`)
      }
    }
    return res
  }

  /** W5：启动本机 Core 前的权限关口：
   *  1) 上一拍 Core 退出日志里明确是权限错误（只认这一次 start() 之后新写的）→ 自动修一次再重启；
   *     这一轮已经修过一次还报同样的错就不再拉进程（防每 10 秒拉起又秒退的死循环），把原因透给界面；
   *  2) 没有错误日志但轻量探测发现 .pam-solo / keys / secrets / design\policies 读不了 → 同样自愈一次。 */
  private async preparePermissionsBeforeStart(): Promise<void> {
    if (this.permissionPlatform !== 'win32') return
    const recent = this.logMark ? classifyCoreExitError(this.recentCoreText(), VARIANT.dataDir) : null
    if (recent) {
      this.recordPermissionFailure(recent)
      console.warn(`本机 Core 因权限问题退出（${recent.detail}）：${recent.notice}`)
      if (!this.healTried) {
        await this.healPermissions(true, recent.notice)
        return
      }
      throw new InstallError(recent.notice, 'permission')
    }
    const blocked = (this.perm.blocked ?? ((h) => dataDirBlockedPaths(h, this.permissionPlatform)))(this.layout.home)
    if (!blocked.length) return
    if (!this.healTried) {
      const res = await this.healPermissions(false)
      if (!res.ok) {
        const err = corePermissionError('access_denied', blocked.join('；'))
        this.recordPermissionFailure(err)
        throw new InstallError(err.notice, 'permission')
      }
      return
    }
    const err = corePermissionError('access_denied', blocked.join('；'))
    this.recordPermissionFailure(err)
    throw new InstallError(err.notice, 'permission')
  }

  /** 壳向本机 Core 发请求要带的头（B1）：值取自 <数据目录>/core.json 的 token（core_lock.py 的 serve_ready 写的）。
   *  探活 / 登录 / setup 转交都走这一条；读不到 token（老核、还没起来）就是空对象，照旧不带。 */
  localHeaders(): Record<string, string> {
    return pamLocalHeaders(this.layout.home)
  }

  /** 端口上答话的 Core 属于**另一个数据目录**时，返回它的 host_id / pid（判不出返回 undefined）：
   *  这是「别人的 core 活着」的唯一证据，据此不杀、只告警 */
  async foreignCore(body?: unknown): Promise<{ hostId: string; pid?: number } | undefined> {
    if (body === undefined) body = await this.runner.health(this.url, this.localHeaders())
    if (!body || typeof body !== 'object') return undefined
    const b = body as Record<string, unknown>
    if (b.ok !== true) return undefined
    const got = typeof b.host_id === 'string' ? b.host_id.toLowerCase() : ''
    if (!hostIdOk(got)) return undefined
    const own = hostIdOfHome(this.layout.home)
    if (!own || got === own) return undefined
    return { hostId: got, ...(this.pid() !== undefined ? { pid: this.pid() as number } : {}) }
  }

  /** pid 文件里的进程还活着（还没就绪时就是在启动中） */
  get starting(): boolean {
    const pid = this.pid()
    return !!pid && this.runner.alive(pid)
  }

  /** 旧启动器可能已经记下新 build，却仍在用旧安装目录的 web。 */
  get stale(): boolean {
    if (this.layout.build === undefined) return false
    return this.readText(this.p.build)?.trim() !== String(this.layout.build) || (this.installed && !this.configWebDirOk)
  }

  /** config.toml 里有没有 [gateway] lan_auto 这一行：老用户的数据目录是早期版本写的，没有这一行（读成 false），
   *  局域网自动监听从来没生效过——正常启动只跑 serve，没有任何地方会回来补写配置 */
  get configLanAuto(): boolean {
    return /^\s*lan_auto\s*=/m.test(this.readText(this.p.config) ?? '')
  }

  /** config.toml 里的 [gateway] web_dir 是不是这个包的 web 目录（存在、且就是 this.p.web）。
   *  老数据目录里可能写着别处 / 已被删掉的路径：Core 起来要么没有界面、要么端起别的旧页面。
   *  C04 让 Core 侧同时认 web 与 web/dist，壳这边只认包里那一份。包里没带 web 时不管（没什么可写的，也不必每次启动重写配置）。
   *  deploy_config 用 json.dumps 写这个值，所以 Windows 路径里的反斜杠是转义过的，按 JSON 串解回来再比。 */
  get configWebDirOk(): boolean {
    const web = this.p.web
    if (!existsSync(web)) return true
    const gateway = (this.readText(this.p.config) ?? '').split(/^\s*\[gateway\]\s*(?:#.*)?$/m)[1]?.split(/^\s*\[/m)[0]
    const m = /^\s*web_dir\s*=\s*("(?:[^"\\]|\\.)*")/m.exec(gateway ?? '')
    if (!m) return false
    let got: string
    try { got = String(JSON.parse(m[1])) } catch { return false }
    const p = this.layout.platform === 'win32' ? path.win32 : path.posix
    const norm = (s: string) => (this.layout.platform === 'win32' ? p.resolve(s).toLowerCase() : p.resolve(s))
    return norm(got) === norm(web) && existsSync(p.join(web, 'index.html'))
  }

  /** 已在跑就不重复起。起之前先把配置补齐（老用户 / 更新后由旧 build 起的核）：`prepare()` 是唯一写配置的地方，
   *  而正常启动（core-keeper → start()）只跑 serve——不补的话 config 里永远没有 lan_auto，局域网自动监听永远不生效。
   *
   *  但「刚 prepare 完 3 秒又补一遍」是白等（llmin 真机日志两轮，约 11s）：prepare() 落过 prepared.json 且
   *  config 内容哈希 / 端口 / build 都对得上时，这一轮既不重写配置，也不重跑 PowerShell——只做一次 netsh 轻量查询
   *  确认规则还在；不在了（或查不动）就照旧放行一遍。 */
  async start(): Promise<void> {
    /** 这一轮真的写过 config（补 lan_auto / 旧 build 的核要重写配置）：只有写过才放行入站，没写过不动防火墙 */
    let wroteConfig = false
    /** 上一轮 prepare() 已经做完了配置与防火墙（标记对得上，规则也确认还在）：这一轮跳过 */
    let preparedSkip = false
    this.runtimeReady()
    const running = await this.serving() || this.starting
    if (running) this.logMark = this.logSizes()
    // W5：起 Core 前先看数据目录权限（只在 Windows；已吞掉/受阻时最多自愈一次，绝不删密钥和数据库）
    if (!running) await this.preparePermissionsBeforeStart()
    const py = running ? undefined : await this.envPython()
    const webOk = this.configWebDirOk
    if (!webOk || this.stale || !this.configLanAuto) {
      const stamp = this.preparedStamp()
      const current = stampCurrent(stamp, this.readText(this.p.config) ?? '', this.port, this.layout.build)
      if (current && webOk) {
        // 日志里明确留一行：排障时能看出「这一轮为什么没再跑 deploy_config」
        console.warn(`prepare 已就绪，跳过重复配置与防火墙（config ${stamp?.config_hash}，build ${this.layout.build ?? '-'}）`)
        preparedSkip = true
      } else {
        try {
          wroteConfig = await this.writeConfig(py)
        } catch (e) {
          if (!running && !webOk && this.installed) throw e
          console.warn('Failed to update the local core config:', e instanceof Error ? e.message : String(e))
        }
      }
    }
    if (!py) return
    if (this.installed && !this.configWebDirOk) {
      throw new Error(L('本机网页目录未就绪', 'Local web directory is not ready') + `: ${this.p.web}`)
    }
    rotateCoreLog(this.p.log)
    if (wroteConfig) {
      const firewallDone = await this.allowFirewall(py)
      if (this.installed) this.writePreparedStamp(py, firewallDone)
    } else if (preparedSkip) {
      // 标记说放行过：只确认一次规则还在（一条 netsh，几十毫秒）。不在 / 查不动就补放行，不拿「应该还在」去赌
      const stamp = this.preparedStamp()
      const program = py ? resolveCoreProgram(py).program : ''
      const still = !!stamp?.firewall_done && !!program && await this.rulePresent(program, stamp.port)
      if (still) {
        console.warn(`prepare 已放行过 ${program}:${stamp?.port}，规则确认还在，不再跑 PowerShell`)
      } else {
        console.warn('prepare 的防火墙规则不在了（或查不动）：补放行一次')
        await this.allowFirewall(py)
      }
    }
    this.logMark = this.logSizes()
    const pid = await this.runner.start(serveCommand(this.layout, py, this.env()), this.p.log)
    if (pid) {
      this.spawned = pid
      writeFileSync(this.p.pid, String(pid))
    }
    if (this.layout.build !== undefined) writeFileSync(this.p.build, String(this.layout.build))
  }

  stop(): void {
    const pid = this.pid()
    if (pid && this.runner.alive(pid)) this.runner.kill(pid)
    rmSync(this.p.pid, { force: true })
  }

  /** 装 / 重装前先把**这个数据目录的**旧的本机服务停干净，再动数据目录：看护（会把核重新拉起来）、pid 文件 / core.json 记着的旧核、
   *  这一轮自己起的子进程、计划任务拉起的核。不停的话：清数据时旧核还活着，边写边被删，`.pam-solo` 删一半，
   *  之后装 Python 报「os error 3」（11-15 sunny 实测）。已经装好并且在正常服务的（装完再点一次）不动它；最多等 waitMs 看端口放开。
   *
   *  三件不做的事（P1 heyi-public：另一个 HOME 的实例启动时按端口扫 /proc，把日常实例的 core 停掉了）：
   *  1) 端口上答话的是别的数据目录的 Core（host_id 对不上）→ 不杀、不等，只 warn（带 host_id / pid / 端口）；
   *  2) 没有归属证据（pid 文件里没有、env 里的 PAM_HOME 不是我的）的进程 → 不管它长得多像我的核，都不杀；
   *  3) 端口的运行期值以这一份实例的 PAM_PORT 为准，不再拿 build-info 里那个写死的数去扫全场。 */
  async quiesce(waitMs = 10_000, stepMs = 250, force = false, stillWanted = () => true): Promise<void> {
    if (!force && this.installed && await this.serving()) return
    const foreign = await this.foreignCore()
    if (!stillWanted()) return
    if (foreign) {
      // 这个端口上是另一个数据目录的 Familiar：不是我的，绝不动它（用了 PAM_PORT 的话它和我各在一头，不该撞上）
      console.warn(`端口 ${this.port} 上答话的是另一个数据目录的 Familiar（host_id=${foreign.hostId}${foreign.pid ? `，pid ${foreign.pid}` : ''}）：`
        + `不是我的，不碰它。要在这台机器上再跑一份，用 ${PORT_ENV}=<另一个端口> 起这一份`)
      return
    }
    this.stop()
    const report = await this.runner.stopLeftovers?.(this.port, this.ownEvidence()).catch(() => undefined)
    for (const w of report?.warnings ?? []) console.warn(w)
    const end = Date.now() + waitMs
    while (await this.serving() && Date.now() < end) await new Promise((r) => setTimeout(r, stepMs))
  }

  async waitServing(timeoutMs: number, stepMs = 500): Promise<boolean> {
    const end = Date.now() + timeoutMs
    for (;;) {
      if (await this.serving()) return true
      // Core 启动中就崩了（pid 文件里的进程没了）：不用再空等到超时（BUG-27）
      if (this.crashed) return false
      // W5：看护已经在另一进程里确认本机 Core 因权限起不来（状态落盘）：别让壳再空等 30 秒，直接去报真实原因
      if (this.currentPermissionFailure()) return false
      if (Date.now() >= end) return false
      await new Promise((r) => setTimeout(r, stepMs))
    }
  }

  /** 启动推进的记号：日志涨了多少 + core.json 的时间戳（核每写一次持有者 / 端口 / ready 都会变）。
   *  只用来判「还在动吗」，判内容的是日志尾巴（coreStageNote）。
   *  日志有两份（壳重定向的 pam-core.log / Core 自己轮转的 logs/core.log）：哪一份在涨都算有进展 */
  private progressMark(): number {
    let n = 0
    for (const f of [this.p.log, this.p.coreLog]) { try { n += statSync(f).size } catch { /* 还没有这一份 */ } }
    // 慢机器上「建库 / 迁移」期间日志可以几分钟不增长（llmin 实测 SQLite 单次 COMMIT 0.5–19s），
    // 只数日志会把真在干活判成「没动」。库文件体积（含 -wal）也是进展。
    for (const f of [path.join(this.layout.home, 'pam.db'), path.join(this.layout.home, 'pam.db-wal')]) {
      try { n += statSync(f).size } catch { /* 还没建库 */ }
    }
    try { n += statSync(this.p.coreJson).mtimeMs } catch { /* 还没有 core.json */ }
    return n
  }

  /** 这会儿的阶段话术：两份日志的尾巴（旧的在前、新的在后）交给 coreStageNote（纯函数，认 STEP: 标记 + 关键字兜底） */
  private stageNote(): string {
    return coreStageNote(stageText([this.p.log, this.p.coreLog]))
  }

  /** 等就绪按状态收敛，不再 120s 一刀切（P2）：
   *  - 子进程还活着、日志 / core.json 还在推进 → 一直等（每次推进把期限续到 now + noProgressMs），最长 maxMs；
   *  - 进程异常退出（pid 文件里的进程没了）→ 立刻早退，不空等（crashed）；
   *  - 心跳停了（noProgressMs 里一点没动）→ 判失败，理由与日志尾巴一起交给调用方；
   *  - onTick 每次把真实子阶段（「正在初始化数据库…」）回显给页面。
   *  慢机器上「装完依赖正在建库」不再被当成失败，真卡死也不会拖满 15 分钟。 */
  async waitServingConverge(opts: { timeoutMs?: number; stepMs?: number; noProgressMs?: number; maxMs?: number; onTick?: (note: string) => void; onStall?: () => void } = {}): Promise<boolean> {
    const stepMs = opts.stepMs ?? 500
    const noProgressMs = opts.noProgressMs ?? SERVE_HEARTBEAT.noProgressMs
    const maxMs = opts.maxMs ?? SERVE_HEARTBEAT.maxMs
    const start = Date.now()
    const hardEnd = start + maxMs
    let end = Math.min(start + (opts.timeoutMs ?? 120_000), hardEnd)
    let mark = this.progressMark()
    let lastGrow = start
    const timedOut = async (): Promise<boolean> => {
      if (await this.serving()) return true
      // 首次等待预算可能短于心跳阈值。只有实际停滞够久才能报告「没有进展」。
      if (Date.now() - lastGrow >= noProgressMs) opts.onStall?.()
      return false
    }
    for (;;) {
      if (await this.serving()) return true
      if (this.crashed) return false
      const now = Date.now()
      if (now >= end) return timedOut()
      const next = this.progressMark()
      // !== 而不是 >：两行日志里有一份轮转 / 被截短时数字会变小，那不是「卡住了」，照旧算有进展
      if (next !== mark) {
        mark = next
        lastGrow = now
        end = Math.min(now + noProgressMs, hardEnd)
      } else if (now - lastGrow >= noProgressMs) {
        // 心跳停了：判失败前再问一次端口，别把「刚起好但心跳没记上」报成失败
        return timedOut()
      }
      opts.onTick?.(this.stageNote())
      await new Promise((r) => setTimeout(r, stepMs))
    }
  }

  /** 起过之后 pid 文件里的进程已经没了：这一轮启动失败（崩溃早退） */
  get crashed(): boolean {
    return this.spawned !== undefined && !this.starting
  }

  /** 端口上有人答话、但答话的不是这台电脑上的 Familiar：端口被别的程序占着 */
  private async portTaken(): Promise<boolean> {
    if (await this.serving()) return false
    return portOpen(this.port)
  }

  /** 就绪没等到：说清是哪一种（端口被占 / 启动即崩 / 一直没起来），并带上 pam-core.log 尾 2 KB 给用户看（BUG-27：
   *  以前只有一句「120 秒内没有就绪，日志：<路径>」，原因还得用户自己去翻文件） */
  private async waitFailed(timeoutMs: number, stalled = false): Promise<InstallError> {
    const tail = this.coreTailText()
    const more = tail ? L(`\n日志最后几行：\n${tail}`, `\nLast lines of the log:\n${tail}`) : L(`\n日志：${this.p.log}`, `\nLog: ${this.p.log}`)
    if (await this.portTaken()) {
      const other = await this.foreignCore()
      const head = other
        ? L(`端口 ${this.port} 上跑着另一个数据目录的 Familiar（host_id=${other.hostId}）：这一份要么关掉它，要么用 ${PORT_ENV}=<另一个端口> 起`,
          `Another Familiar from a different data folder is running on port ${this.port} (host_id=${other.hostId}): stop it, or start this one with ${PORT_ENV}=<other port>`)
        : L(`端口 ${this.port} 被别的程序占着（它在答话，但不是这台电脑上的 Familiar）：先关掉它再点一次`,
          `Port ${this.port} is taken by another program (it answers, but it is not Familiar on this computer): close it and try again`)
      return new InstallError(head + more, 'port')
    }
    // W5：Core 的退出日志 / stderr 写明是权限类错误（PermissionError / WinError 5 / 拒绝访问 / Access is denied / EACCES）：
    // 给可读原因 + 可执行恢复提示，不落进笼统的「启动后立刻退出」
    const permission = classifyCoreExitError(tail, VARIANT.dataDir) ?? classifyCoreExitError(this.recentCoreText(), VARIANT.dataDir)
    if (permission) {
      this.recordPermissionFailure(permission)
      return new InstallError(permission.notice + more, 'permission')
    }
    if (this.crashed) {
      return new InstallError(L(`这台电脑上的 Familiar 启动后立刻退出了（日志：${this.p.log}）`,
        `Familiar on this computer exited right after it started (log: ${this.p.log})`) + more, 'other')
    }
    // 心跳停过 = 真的卡住（P2）：说「没有任何进展」而不是「N 秒内没有就绪」——后者让用户以为再等一会儿就好
    if (stalled) {
      const s = Math.round(SERVE_HEARTBEAT.noProgressMs / 1000)
      return new InstallError(L(`这台电脑上的 Familiar 启动后 ${s} 秒里没有任何进展（日志和状态都没往前走），多半是卡住了：关掉 Familiar 再打开、重新点一次。日志：${this.p.log}`,
        `The local service made no progress for ${s} s after start (nothing in the log or the state moved): restart Familiar and try again. Log: ${this.p.log}`) + more, 'other')
    }
    const s = Math.round(timeoutMs / 1000)
    return new InstallError(L(`这台电脑上的 Familiar ${s} 秒内没有就绪，日志：${this.p.log}`,
      `The local service was not ready within ${s} s. Log: ${this.p.log}`) + more, 'other')
  }

  /** 上次的安装做到一半 Familiar 就没了（被杀、被关机）：安装开始时写了记号、正常结束 / 失败时才删。页面据此说「正在继续安装」并自动接着装（已下载的 uv 缓存还在，不重下） */
  get interrupted(): boolean {
    try {
      const at = Number(JSON.parse(readFileSync(this.p.installing, 'utf8')).at)
      return Number.isFinite(at) && Date.now() - at < INTERRUPTED_WITHIN_MS
    } catch {
      return false
    }
  }

  /** 首次分流页「在这台电脑上运行」：装好、起来、等就绪，返回入口地址；每进一步、失败时调 onStep（壳记下来给页面读、失败发通知） */
  async installAndWait(timeoutMs = 120_000, onStep: (p: LocalProgress) => void = () => {}): Promise<string> {
    let step: LocalStep = 'prepare'
    const since = Date.now()
    // uv 本体（bin）、Python（python，下载最大的一块，以前没量，进度在这几分钟里一直是 0.0 MB）、uv 缓存、依赖环境
    const dirs = [this.p.uvInstallDir, this.p.pythonDir, this.p.uvCache, this.p.envs]
    const measure = async () => (await Promise.all(dirs.map(dirBytes))).reduce((a, b) => a + b, 0)
    let ticking = true
    rmSync(this.p.retired, { force: true })  // 用户明确要在这台电脑上重新运行：之前的退休标记不再拦（存档里的旧数据留着）
    try {
      mkdirSync(this.layout.home, { recursive: true })
      writeFileSync(this.p.installing, JSON.stringify({ at: since }))
    } catch { /* 记不下来只是少了「正在继续安装」的提示 */ }
    try {
      onStep({ step, state: 'running', bytes: 0, since })
      await this.quiesce()
      const base = await measure()
      const tick = async () => {
        while (ticking) {
          await new Promise((r) => setTimeout(r, PROGRESS_EVERY_MS))
          if (!ticking) break
          const bytes = Math.max(0, (await measure()) - base)
          if (ticking) onStep({ step: 'prepare', state: 'running', bytes, since, phase: this.phase })
        }
      }
      void tick()
      try { await this.prepare() } finally { ticking = false }
      step = 'start'; onStep({ step, state: 'running' })
      await this.start()
      step = 'wait'; onStep({ step, state: 'running' })
      // P2：等就绪改成状态收敛——活着且有推进就一直等（每次推进都回显真实子阶段），崩了立刻早退，心跳停了才算失败。
      // timeoutMs 从「一刀切的死线」变成「第一段心跳预算」：慢机器上正在建库不再被 120s 判死。
      let stalled = false
      const wait = () => this.waitServingConverge({
        timeoutMs,
        onTick: (note) => onStep({ step: 'wait', state: 'running', note }),
        onStall: () => { stalled = true },
      })
      let ok = await wait()
      if (!ok) {
        // W5：本次启动因为权限问题秒退（日志里认出 PermissionError / WinError 5 ...）：趁唯一一次自愈预算还在，
        // 再走一遍 start()（preparePermissionsBeforeStart 会补权限并重新拉起），然后重新等就绪。
        const permission = this.logMark ? classifyCoreExitError(this.recentCoreText(), VARIANT.dataDir) : null
        if (permission && !this.healTried) {
          this.recordPermissionFailure(permission)
          console.warn(`本机 Core 因权限问题退出（${permission.detail}）：自动修复数据目录权限后重试一次`)
          await this.start()
          stalled = false
          ok = await wait()
        }
      }
      if (!ok) throw await this.waitFailed(timeoutMs, stalled)
    } catch (e) {
      const error = e instanceof Error ? e.message : String(e)
      rmSync(this.p.installing, { force: true })
      onStep({ step, state: 'failed', error, kind: e instanceof InstallError ? e.kind : step === 'prepare' ? classifyFailure(error) : 'other' })
      throw e
    }
    rmSync(this.p.installing, { force: true })
    onStep({ step: 'wait', state: 'done' })
    return this.url
  }
}
