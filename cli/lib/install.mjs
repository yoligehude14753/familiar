// npx @yoliyoli/familiar install：一句话安装。不重写安装流程，只把现有的装进来：
//   Linux / 其它 Unix 服务器 → 下载同一份 install_core.sh（站点 /install），按随包的 sha256 校验后用 bash 跑；连不上站点就用随包带的同一份（同样校验）。
//   Mac → 从站点清单取最新 Familiar.app 安装包，校验 sha256，放进 /Applications，再调包内 install-core（App 里「在这台 Mac 上运行」调的就是它）起本机服务，最后打印二维码和加入链接（包内 run-core pair）。
//   Windows → 从站点清单取安装包，校验 sha256，静默运行（/S），然后打开 Familiar。
// 安装脚本的输出原样透传（含二维码和 familiar://join 链接）；失败时按脚本给出的 STEP:fail:<步骤>:<原因> 分类，说清原因和下一步。
import { createHash } from 'node:crypto'
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync, copyFileSync, readdirSync } from 'node:fs'
import { tmpdir } from 'node:os'
import * as nodePath from 'node:path'
import { t } from './i18n.mjs'
import { dataFile, expand, loadManifest } from './manifest.mjs'
import { upsertFamiliarEnv } from './relay.mjs'
import { runUninstall } from './uninstall.mjs'

/** 内置下载站（站点根：拼 /install、/v1/app/… 用）：官方只剩公开站点一条，备用线路（旧 edge1）已下线。
 *  PAM_SITE_URL 写了就用写的（空格分隔多条，和安装脚本同一套写法）。 */
export const DEFAULT_SITES = ['https://familiar.yoliyoli.uk']
export const sha256 = (buf) => createHash('sha256').update(buf).digest('hex')

/** 开源档（profiles/open.toml 的 identity 段：mac.zh 的 data_dir / port）的身份。
 *  为什么是常量：CLI 装在用户机上（npm 包里只有 bin / lib / data），运行时没有仓库的 profiles/，读不到档。
 *  所以这一处就是 CLI 侧唯一的一份，core/tests/test_cli_open_identity.py 断言它等于 profiles/open.toml 的 identity——
 *  改档不改这里，测试红。 */
export const OPEN_IDENTITY = { dataDir: '.pam-solo', port: 18820 }

// 新版 Core 收到这个 Accept 后回「原样脚本字节 + 身份头」：脚本字节不能改（改了就和随包的 sha256 对不上），
// 配置档和渠道放在这两个响应头里，由下面 installArgs 作为 --profile / --core-channel 交给安装脚本。
const PINNED_ACCEPT = 'application/vnd.familiar.pinned-installer'
const PROFILE_HEADER = 'x-familiar-profile'
const CHANNEL_HEADER = 'x-familiar-core-channel'
const headerValue = (res, name) => {
  const h = res?.headers
  const v = h && typeof h.get === 'function' ? h.get(name) : undefined
  return String(v ?? '').trim()
}

/** 站点：命令行环境变量 PAM_SITE_URL（这一次安装的输入，空白分隔可给多个；配置表 docs/config-table.md，装的时候由安装脚本写进 familiar.env）；没有就用内置默认 */
export const sites = (ctx) => (ctx.env.PAM_SITE_URL ? ctx.env.PAM_SITE_URL.split(/\s+/).filter(Boolean) : DEFAULT_SITES).map((s) => s.replace(/\/+$/, ''))

/** 随包带的、认可的安装脚本 sha256（每行一个，# 开头是注释）；prepack / sync-data.mjs 从 core/scripts/install_core.sh 算出 */
export function pinnedShas() {
  try { return readFileSync(dataFile('install_core.sh.sha256'), 'utf8').split(/\r?\n/).map((l) => l.trim()).filter((l) => /^[0-9a-f]{64}$/.test(l)) } catch { return [] }
}

async function fetchRes(ctx, url, timeoutMs = 30000, headers) {
  const res = await ctx.fetch(url, { signal: AbortSignal.timeout(timeoutMs), redirect: 'follow', headers })
  if (!res.ok) {
    // 错误带上 HTTP 状态：调用方要分清「这个站点不通（换下一个站点）」和「站点明确拒绝（致命，不能回退随包脚本）」
    const e = new Error(`HTTP ${res.status}`)
    e.status = res.status
    if (res.status === 409) e.body = await res.text().catch(() => '')  // 409 的说明在 JSON 里，用来选人话
    throw e
  }
  return res
}

async function fetchBuf(ctx, url, timeoutMs = 30000, headers) {
  return Buffer.from(await (await fetchRes(ctx, url, timeoutMs, headers)).arrayBuffer())
}

/** 409 的说明：Core 明确说这个正式档不能用一行命令装。说清是「没有独立更新渠道」还是「要用桌面安装包」，不甩状态码 */
function officialRefusal(ctx, e) {
  let code = ''
  try { code = String(JSON.parse(e.body ?? '{}')?.error?.code ?? '') } catch { /* 不是 JSON（旧站点 / 反向代理）就走通用那句 */ }
  const key = code === 'update_channel_missing' ? 'e.official.channel' : code === 'profile_required' ? 'e.official.profile' : 'e.official.refused'
  const err = new Error(t(ctx.lang, key))
  err.code = 'OFFICIAL'
  return err
}

/** 取安装脚本和它带的身份：返回 {script, profile, channel}（profile / channel 为空串 = 站点没给，开源档或旧站点）
 *  站点 /install 依次试，下到了就必须和随包的 sha 对上（对不上拒绝执行）；所有站点都连不上才用随包那份（同样校验）。
 *  409 = 站点明确拒绝这个正式档：判致命直接抛，绝不回退随包脚本——随包那份装出来是 open/src，装错了比装不上更糟。 */
export async function installScriptSource(ctx, pins = pinnedShas(), bundledFile = dataFile('install_core.sh')) {
  const lang = ctx.lang
  for (const site of sites(ctx)) {
    const url = `${site}/install`
    ctx.out(t(lang, 'i.script.fetch', { url }))
    let res
    try { res = await fetchRes(ctx, url, 30000, { Accept: PINNED_ACCEPT }) } catch (e) {
      if (e.status === 409) throw officialRefusal(ctx, e)
      ctx.out(t(lang, 'i.script.offline', { url })); continue
    }
    const buf = Buffer.from(await res.arrayBuffer())
    const got = sha256(buf)
    if (!pins.includes(got)) { const e = new Error(t(lang, 'i.script.sha.bad', { got: got.slice(0, 12) })); e.code = 'SHA'; throw e }
    ctx.out(t(lang, 'i.script.sha.ok'))
    const profile = headerValue(res, PROFILE_HEADER)
    const channel = headerValue(res, CHANNEL_HEADER)
    if (profile && profile !== 'open') ctx.out(t(lang, 'i.script.profile', { profile }))
    return { script: buf, profile, channel }
  }
  const bundled = readFileSync(bundledFile)
  const got = sha256(bundled)
  if (!pins.includes(got)) { const e = new Error(t(lang, 'i.script.sha.bad', { got: got.slice(0, 12) })); e.code = 'SHA'; throw e }
  return { script: bundled, profile: '', channel: '' }
}

/** 只要脚本字节（老调用方）：身份信息用 installScriptSource */
export async function getInstallScript(ctx, pins = pinnedShas(), bundledFile = dataFile('install_core.sh')) {
  return (await installScriptSource(ctx, pins, bundledFile)).script
}

/** 安装脚本报的失败原因 → 类别，决定「下一步」怎么说（沿用脚本自己的 STEP:fail 原因文字） */
export function classifyFailure(reason) {
  const r = String(reason)
  if (/网络|下载|连不上|拿不到|下不下来|超时|timed? ?out|network/i.test(r)) return 'network'
  if (/磁盘|空间|内存不足|no space|disk/i.test(r)) return 'disk'
  if (/sudo|权限|linger|permission|denied/i.test(r)) return 'permission'
  return 'other'
}

/** 交给安装脚本的参数：= 内置开关 + 用户原样转发的参数 + 站点给的正式档身份。
 *  身份放最后：脚本按顺序解析，用户或我们前面的同名参数都会被这里覆盖（正式档的身份不能由命令行改写）。 */
export function installArgs(opts, identity = {}) {
  const a = []
  if (opts.fresh) a.push('--fresh')
  if (opts.noQr) a.push('--no-qr')
  if (opts.relayUrl) a.push('--relay-url', opts.relayUrl)
  const tail = [...(opts.passthrough ?? [])]
  // 正式档：脚本字节原样（改一个字节 sha 就对不上），配置档和渠道只能作为参数交给它（install_core.sh 本来就认 --profile / --core-channel）
  if (identity.profile && identity.profile !== 'open') {
    tail.push('--profile', identity.profile)
    if (identity.channel) tail.push('--core-channel', identity.channel)
  }
  return [...a, ...tail]
}

async function installLinux(ctx, opts) {
  const lang = ctx.lang
  const { script, profile, channel } = await installScriptSource(ctx, opts.pins ?? pinnedShas(), opts.bundled ?? dataFile('install_core.sh'))
  const dir = mkdtempSync(nodePath.join(ctx.env.TMPDIR || tmpdir(), 'familiar-install-'))
  const file = nodePath.join(dir, 'install_core.sh')
  writeFileSync(file, script, { mode: 0o700 })
  // 中继地址 --relay-url 和 PAM_RELAY_URL / PAM_SITE_URL 环境变量都只是这一次安装的输入：原样交给安装脚本，由它写进 familiar.env，之后只读文件
  let failReason = ''
  try {
    const code = await ctx.stream('bash', [file, ...installArgs(opts, { profile, channel })], {
      env: { ...ctx.env, PAM_BOOTSTRAP_DIST_URL: sites(ctx).filter((site) => /^https:\/\/[A-Za-z0-9.-]+(?::[0-9]+)?$/.test(site)).map((site) => `${site}/v1/app`).join(' ') },
      // 行规范同契约「安装输出」：去掉行尾 \r 和首尾空白，失败说明去首尾空白（用例 proto/vectors/install-output.json）
      onLine: (l) => { const m = l.replace(/\r/g, '').trim().match(/^STEP:fail:[^:]*:(.*)$/); if (m) failReason = m[1].trim() },
    })
    if (code !== 0) {
      ctx.err(t(lang, 'i.fail', { reason: failReason || `exit ${code}` }))
      ctx.err(t(lang, `i.fail.cat.${classifyFailure(failReason)}`))
    }
    return code
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
}

async function platformManifest(ctx, platform) {
  const channel = ctx.lang === 'en' ? 'en' : 'zh'
  let lastErr
  for (const site of sites(ctx)) {
    try {
      const res = await ctx.fetch(`${site}/v1/app/manifest?platform=${platform}&channel=${channel}`, { signal: AbortSignal.timeout(20000) })
      if (!res.ok) throw new Error(`HTTP ${res.status}`)
      const m = await res.json()
      if (!m.url || !m.sha256) throw new Error('manifest incomplete')
      return { ...m, url: new URL(m.url, site).toString() }
    } catch (e) { lastErr = e }
  }
  throw new Error(t(ctx.lang, 'e.network', { why: String(lastErr?.message ?? lastErr) }))
}

async function downloadVerified(ctx, m, file) {
  ctx.out(t(ctx.lang, 'i.mac.download', { ver: m.version ?? '', mb: m.size ? (m.size / 1048576).toFixed(0) : '?' }))
  const buf = await fetchBuf(ctx, m.url, 20 * 60000)
  if (sha256(buf) !== String(m.sha256).toLowerCase()) { const e = new Error(t(ctx.lang, 'i.mac.sha.bad')); e.code = 'SHA'; throw e }
  writeFileSync(file, buf, { mode: 0o755 })
  ctx.out(t(ctx.lang, 'i.mac.sha.ok'))
}

async function waitHealth(ctx, port, seconds) {
  const end = Date.now() + seconds * 1000
  while (Date.now() < end) {
    try { const r = await ctx.fetch(`http://127.0.0.1:${port}/v1/health`, { signal: AbortSignal.timeout(2000) }); if (r.ok) return true } catch { /* 还没起来 */ }
    await ctx.sleep(1000)
  }
  return false
}

async function installMac(ctx, opts) {
  const lang = ctx.lang
  const tmp = mkdtempSync(nodePath.join(ctx.env.TMPDIR || tmpdir(), 'familiar-install-'))
  try {
    ctx.out(t(lang, 'i.mac.manifest'))
    const m = await platformManifest(ctx, 'macos')
    const zip = nodePath.join(tmp, 'Familiar.zip')
    await downloadVerified(ctx, m, zip)
    const x = nodePath.join(tmp, 'x')
    mkdirSync(x)
    const r = ctx.run('ditto', ['-x', '-k', zip, x], { timeout: 300000 })
    if (r.code !== 0) throw new Error(`ditto: ${r.stderr.trim()}`)
    const app = readdirSync(x).find((n) => n.endsWith('.app'))
    if (!app) throw new Error('no .app in package')
    const sysApps = '/Applications'
    const userApps = nodePath.join(ctx.home, 'Applications')
    const base = ctx.env.FAMILIAR_APP_DIR || (isWritable(ctx, sysApps) ? sysApps : userApps)
    mkdirSync(base, { recursive: true })
    const dest = nodePath.join(base, app)
    ctx.out(t(lang, 'i.mac.place', { dir: dest }))
    rmSync(dest, { recursive: true, force: true })
    const c = ctx.run('ditto', [nodePath.join(x, app), dest], { timeout: 300000 })
    if (c.code !== 0) throw new Error(`ditto: ${c.stderr.trim()}`)
    const core = nodePath.join(dest, 'Contents', 'Resources', 'Core')
    const dataHome = nodePath.join(ctx.home, OPEN_IDENTITY.dataDir)
    const port = Number(ctx.env.FAMILIAR_LOCAL_PORT || OPEN_IDENTITY.port)
    const env = { ...ctx.env, PAM_STANDALONE: '1', PAM_CORE_RUNTIME: core, PAM_LOCAL_HOME: dataHome, PAM_PORT: String(port), PAM_LOCALE: lang === 'en' ? 'en' : 'zh' }
    delete env.PAM_HA_CONFIG
    // 这一次安装的输入（--relay-url / PAM_RELAY_URL）写进 familiar.env，Core 之后只读文件
    const relayInput = (opts.relayUrl || ctx.env.PAM_RELAY_URL || '').trim()
    if (relayInput) upsertFamiliarEnv(dataHome, { PAM_RELAY_URL: relayInput.replace(/\/+$/, '') })
    delete env.PAM_RELAY_URL
    ctx.out(t(lang, 'i.mac.core'))
    const code = await ctx.stream('bash', [nodePath.join(core, 'install-core'), '--apply'], { env, echo: false, onLine: () => {} })
    if (code !== 0) { ctx.err(t(lang, 'i.fail', { reason: `install-core exit ${code}` })); ctx.err(t(lang, 'i.fail.cat.other')); return code }
    if (!(await waitHealth(ctx, port, Number(ctx.env.FAMILIAR_HEALTH_WAIT_S || 180)))) {
      ctx.err(t(lang, 'i.mac.notready', { s: ctx.env.FAMILIAR_HEALTH_WAIT_S || 180, log: nodePath.join(dataHome, 'pam-core.log') }))
      return 1
    }
    ctx.out(t(lang, 'i.mac.ready'))
    return await ctx.stream('bash', [nodePath.join(core, 'run-core'), 'pair', ...(opts.noQr ? ['--no-qr'] : [])], { env: { ...env, PAM_HOME: dataHome } })
  } finally {
    rmSync(tmp, { recursive: true, force: true })
  }
}

function isWritable(ctx, dir) {
  try { const p = nodePath.join(dir, `.familiar-w-${process.pid}`); writeFileSync(p, ''); rmSync(p); return true } catch { return false }
}

async function installWindows(ctx) {
  const lang = ctx.lang
  const tmp = mkdtempSync(nodePath.join(ctx.env.TEMP || ctx.env.TMP || tmpdir(), 'familiar-install-'))
  try {
    ctx.out(t(lang, 'i.mac.manifest'))
    const m = await platformManifest(ctx, 'windows')
    const exe = nodePath.join(tmp, 'Familiar-Setup.exe')
    await downloadVerified(ctx, m, exe)
    ctx.out(t(lang, 'i.win.run'))
    const r = ctx.run(exe, ['/S'], { timeout: 15 * 60000 })
    if (r.code !== 0) { ctx.err(t(lang, 'i.fail', { reason: `Familiar-Setup.exe exit ${r.code}` })); ctx.err(t(lang, 'i.fail.cat.other')); return r.code }
    // electron-builder 的安装目录是 Programs/<exe_name>（open 档 exe_name = Familiar），不是 <scheme>-windows
  const installed = nodePath.join(expand(ctx, '${LOCALAPPDATA}/Programs/Familiar'), 'Familiar.exe')
    if (existsSync(installed)) ctx.run(ctx.cmd('cmd'), ['/c', 'start', '', installed])
    ctx.out(t(lang, 'i.win.done'))
    return 0
  } finally {
    rmSync(tmp, { recursive: true, force: true })
  }
}

export async function installCommand(ctx, opts) {
  const lang = ctx.lang
  const manifest = opts.manifest ?? loadManifest()
  ctx.out(t(lang, 'i.start'))
  try {
    if (opts.fresh && (ctx.platform === 'darwin' || ctx.platform === 'win32')) {
      // 清场重装：先把旧的程序和后台服务去掉（数据、登录信息保留），再装
      ctx.out(t(lang, 'i.fresh'))
      await runUninstall(ctx, { only: ['service', 'program', 'leftover'], manifest, relayUrl: opts.relayUrl })
    }
    if (ctx.platform === 'darwin') return await installMac(ctx, { ...opts, manifest })
    if (ctx.platform === 'win32') return await installWindows(ctx, { ...opts, manifest })
    if (ctx.platform === 'linux' || ctx.platform === 'freebsd' || ctx.platform === 'openbsd') return await installLinux(ctx, { ...opts, manifest })
    ctx.err(t(lang, 'i.os.unsupported', { p: ctx.platform }))
    return 2
  } catch (e) {
    ctx.err(String(e.message ?? e))
    return e.code === 'SHA' ? 3 : 1
  }
}
