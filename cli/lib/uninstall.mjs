// npx @yoliyoli/familiar uninstall：按共享清单（data/uninstall-manifest.json，同 Core 的 machine.uninstall）逐步清理，每步幂等、失败继续，最后三栏汇总。
// Python 版执行器在 core/src/pam/datalife/uninstall_exec.py，步骤顺序、变量展开、安全闸一致；守卫见 core/tests/test_uninstall_manifest.py。
// 结果状态：removed / absent / failed / kept / note / would（--dry-run）。failed 才让退出码非零；note 是提示（比如线上还没升级）。
import { existsSync, lstatSync, readdirSync, readFileSync, realpathSync, rmSync } from 'node:fs'
import * as nodePath from 'node:path'
import { t } from './i18n.mjs'
import { expand, loadManifest } from './manifest.mjs'
import { hostIdFromDataDir, readGatewayConfig, resolveRelayUrl } from './relay.mjs'

const rec = (status, what, detail = '') => ({ status, what, detail })

/** 只删 Familiar 自己的东西：家目录本身、它的上级、根目录、太短的路径一律拒 */
export function safePath(ctx, p) {
  const abs = nodePath.resolve(p)
  const home = nodePath.resolve(ctx.home)
  const parts = abs.split(nodePath.sep).filter(Boolean)
  return !(abs === home || home.startsWith(abs.replace(/[\\/]+$/, '') + nodePath.sep) || abs === nodePath.parse(abs).root || parts.length < 2)
}

function globPaths(p) {
  if (!p.includes('*')) return [p]
  const dir = nodePath.dirname(p)
  const re = new RegExp('^' + nodePath.basename(p).replace(/[.+^${}()|[\]\\]/g, '\\$&').replace(/\*/g, '.*') + '$')
  try { return readdirSync(dir).filter((n) => re.test(n)).map((n) => nodePath.join(dir, n)) } catch { return [] }
}

const exists = (p) => { try { lstatSync(p); return true } catch { return false } }

function removePath(ctx, p) {
  if (!safePath(ctx, p)) return rec('failed', p, 'unsafe path')
  if (!exists(p)) return rec('absent', p)
  if (ctx.dry) return rec('would', p)
  try { rmSync(p, { recursive: true, force: true, maxRetries: 3 }) } catch (e) { return rec('failed', p, String(e.message ?? e)) }
  return exists(p) ? rec('failed', p, 'still exists') : rec('removed', p)
}

/** 实际有 Familiar 数据的数据目录（清单里列出的、真的存在的） */
function dataDirs(ctx, list) {
  const seen = new Set()
  return list.map((d) => nodePath.resolve(expand(ctx, d))).filter((d) => !seen.has(d) && seen.add(d) && exists(d))
}

const safeReal = (p) => { try { return realpathSync(p) } catch { return nodePath.resolve(p) } }

/** 一个 pam serve 进程用的数据目录：命令行 --data-dir > 环境变量 PAM_HOME > 默认 ~/.pam；读不到（进程没了、不是自己的、没有 /proc）= null（不能确定，不动它） */
function procDataDir(ctx, pid) {
  let argv, env
  try {
    argv = readFileSync(`/proc/${pid}/cmdline`, 'utf8').split('\0')
    env = Object.fromEntries(readFileSync(`/proc/${pid}/environ`, 'utf8').split('\0').filter((kv) => kv.includes('=')).map((kv) => [kv.slice(0, kv.indexOf('=')), kv.slice(kv.indexOf('=') + 1)]))
  } catch { return null }
  let raw = null
  argv.forEach((a, i) => { if (a === '--data-dir' && i + 1 < argv.length) raw = argv[i + 1]; else if (a.startsWith('--data-dir=')) raw = a.slice(11) })
  raw = raw || env.PAM_HOME || nodePath.join(ctx.home, '.pam')
  return safeReal(raw.startsWith('~') ? ctx.home + raw.slice(1) : raw)
}

// ───────── 进程归属判据（与 core/src/pam/datalife/uninstall_exec.py 同一套）─────────
// 清单里 kill_match 的每条 pattern 是 {args, own}：命令行里有这个子串不等于进程是我们的（任何程序都能把 argv[0] 叫成
// Resources/Core/run-core），还要能说明它落在本产品的 App 目录 / 数据目录里，或者它等的 pid 属于本产品；
// 判不出来就不杀，记 skipped + 原因。Python 版 op_kill_match / _own_process 是同一套判据。
export const OWN_KINDS = ['core-tree', 'data-dir', 'caffeinate-of-own-pid']

function cmdlineOf(ctx, pid) {
  const r = ctx.run('ps', ['-o', 'command=', '-p', String(pid)])
  return r.code === 0 ? r.stdout.trim() : ''
}

function ppidOf(ctx, pid) {
  const r = ctx.run('ps', ['-o', 'ppid=', '-p', String(pid)])
  const v = r.stdout.trim()
  return r.code === 0 && /^\d+$/.test(v) ? Number(v) : 0
}

/** 可执行路径候选：Windows 从 CIM 拿 ExecutablePath；POSIX 用 argv[0]（只有绝对路径能判归属）与 /proc/<pid>/exe */
function exePathsOf(ctx, pid, { cmdline, exe } = {}) {
  const out = exe ? [exe] : []
  const cl = cmdline === undefined ? cmdlineOf(ctx, pid) : cmdline
  const argv0 = cl ? cl.split(/\s+/)[0] : ''
  if (argv0.startsWith('/')) out.push(argv0)
  try { out.push(realpathSync(`/proc/${pid}/exe`)) } catch { /* macOS 没有 /proc */ }
  return out.filter(Boolean)
}

function underRoot(p, roots) {
  const abs = safeReal(p)
  return roots.some((r) => { const rp = safeReal(r); return abs === rp || abs.startsWith(rp.replace(/[\\/]+$/, '') + nodePath.sep) })
}

/** caffeinate -i -w <pid> 里的 <pid>；不是这个形状返回 0 */
function waitedPid(cmdline) {
  const toks = String(cmdline).split(/\s+/)
  for (let i = 0; i < toks.length; i++) {
    if (toks[i] === '-w' && /^\d+$/.test(toks[i + 1] ?? '')) return Number(toks[i + 1])
    if (/^-w\d+$/.test(toks[i])) return Number(toks[i].slice(2))
  }
  return 0
}

/** 产品自己记着的本机核 pid：每个数据目录的 core.json（CoreLock 写的持有者：pid / role / port）与 Windows 壳写的 pam-core.pid。
 *  caffeinate -i -w <pid> 等的就是本机核自己（macos/scripts/run_core.sh 的 keep_awake $$，之后 exec 成 Core，pid 不变），这里那条就是它。
 *  只是多一条正判据：Core 正常退出时 CoreLock.release() 会删掉 core.json，判 caffeinate 时本机核往往已被前一条 pattern 结束，
 *  所以判不出来还要走可执行路径 / 祖先链。两个文件名都是产品既有的，不新造状态（core.lock 只是 flock 锁文件，里面不写 pid）。Python：_core_pids */
function corePids(dirList) {
  const out = new Set()
  for (const d of dirList) {
    let info = null
    try { info = JSON.parse(readFileSync(nodePath.join(String(d), 'core.json'), 'utf8')) } catch { info = null }
    const a = info && typeof info.pid === 'number' ? info.pid : 0
    let b = 0
    try { b = Number(readFileSync(nodePath.join(String(d), 'pam-core.pid'), 'utf8').trim()) } catch { b = 0 }
    for (const pid of [a, b]) if (Number.isInteger(pid) && pid > 0) out.add(pid)
  }
  return out
}

function ancestorsOf(ctx, pid, depth = 8) {
  const out = []
  let cur = pid
  for (let i = 0; i < depth; i++) {
    cur = ppidOf(ctx, cur)
    if (cur <= 1) break
    out.push(cur)
  }
  return out
}

/** 这个 pid 是不是本产品的进程：返回 [是/否, 判据成立时 ''，否则判不出的原因] */
function ownProcess(ctx, own, roots, dataDirs, pid, { cmdline, exe, corePids: pids } = {}) {
  if (own === 'core-tree') {
    const cands = exePathsOf(ctx, pid, { cmdline, exe })
    if (!cands.length) return [false, 'no-executable-path']
    return cands.some((c) => underRoot(c, roots)) ? [true, ''] : [false, 'not-under-product-roots']
  }
  if (own === 'data-dir') {
    const dirs = dataDirs.filter(Boolean)
    if (!dirs.length) return [false, 'no-data-dir-known']
    const cl = cmdline === undefined ? cmdlineOf(ctx, pid) : cmdline
    if (!cl) return [false, 'no-cmdline']
    const forms = dirs.flatMap((d) => [d, safeReal(d)])
    return forms.some((f) => cl.includes(f)) ? [true, ''] : [false, 'no-data-dir-in-cmdline']
  }
  if (own === 'caffeinate-of-own-pid') {
    const cl = cmdline === undefined ? cmdlineOf(ctx, pid) : cmdline
    const waited = waitedPid(cl)
    if (waited && pids && pids.has(waited)) return [true, ''] // 产品自己记着这个 pid（<数据目录>/core.json）
    if (waited && ownProcess(ctx, 'core-tree', roots, dataDirs, waited, { corePids: pids })[0]) return [true, ''] // 等的是我们的进程
    if (ancestorsOf(ctx, pid).some((a) => ownProcess(ctx, 'core-tree', roots, dataDirs, a, { corePids: pids })[0])) return [true, ''] // 我们的进程起的
    return [false, 'not-product-process']
  }
  return [false, 'no-ownership-rule']
}

/** 本产品的 App 目录与数据目录：从清单里 mac-app / win-app-dir 的 paths 与各步的 data_dirs 推，不写死（Python：_own_context） */
export function ownContext(ctx, steps) {
  const app = []
  const data = []
  for (const s of steps) {
    if (s.id === 'mac-app' || s.id === 'win-app-dir') app.push(...(s.paths ?? []))
    else if (s.id === 'win-uninstaller') { app.push(...(s.dirs ?? [])); if (s.dir) app.push(s.dir) } // 桌面 App 的安装目录也是本产品的 App 目录
    else if (s.id === 'data-dirs') data.push(...(s.paths ?? []))
    data.push(...(s.data_dirs ?? []))
    app.push(...(s.own_roots ?? [])) // kill 步骤自己带的根：Core 的清理进程拿不到 app_level 那几步
  }
  // 数据目录留展开后的原样（不 realpath）：进程命令行里写的就是用户给的那条路径（macOS 上 /var 与 /private/var 是同一个
  // 地方的两个写法，只留 realpath 会让 /var 写法的命令行匹配不上）；判归属时两种写法都试（ownProcess）。
  const expanded = (list) => [...new Set(list.map((p) => expand(ctx, p)))]
  const dataDirs = expanded(data)
  return { roots: [...new Set([...expanded(app), ...dataDirs])], dataDirs, corePids: corePids(dataDirs) }
}

// ───────── 各个操作：detect → （dry-run 只记录）→ 动手 ─────────

const ops = {
  launchd_remove(ctx, s) {
    const out = []
    for (const { label, plist: raw } of s.labels) {
      const plist = expand(ctx, raw)
      const dom = `gui/${ctx.uid}/${label}`
      const loaded = ctx.run('launchctl', ['print', dom]).code === 0
      if (loaded && !ctx.dry) ctx.run('launchctl', ['bootout', dom])
      if (exists(plist)) out.push(ctx.dry ? rec('would', plist) : (rmSync(plist, { force: true }), rec('removed', plist)))
      else if (loaded) out.push(rec(ctx.dry ? 'would' : 'removed', label))
      else out.push(rec('absent', label))
    }
    return out
  },

  systemd_remove(ctx, s) {
    const out = []
    const cfg = nodePath.join(expand(ctx, '${XDG_CONFIG_HOME}'), 'systemd', 'user')
    let touched = false
    for (const unit of s.units) {
      const f = nodePath.join(cfg, unit)
      const had = exists(f)
      if (had || ctx.run('systemctl', ['--user', 'is-enabled', unit]).code === 0) {
        if (!ctx.dry) ctx.run('systemctl', ['--user', 'disable', '--now', unit])
        touched = true
      }
      if (had) { if (!ctx.dry) rmSync(f, { force: true }); out.push(rec(ctx.dry ? 'would' : 'removed', f)) }
      else out.push(rec(touched && ctx.dry ? 'would' : 'absent', unit))
    }
    if (touched && !ctx.dry) { ctx.run('systemctl', ['--user', 'daemon-reload']); ctx.run('systemctl', ['--user', 'reset-failed']) }
    return out
  },

  async kill_match(ctx, s, st) {
    const out = []
    const own = st.own ?? ownContext(ctx, st.manifest.steps ?? [])
    const judge = (o, pid, { cmdline, exe } = {}) => {
      if (o) return ownProcess(ctx, o, own.roots, own.dataDirs, pid, { cmdline, exe, corePids: own.corePids })
      if (s.match_data_dir) { // 老形状（pattern 是裸字符串）：按 --data-dir / PAM_HOME 判它用着哪个数据目录
        const mine = new Set(dataDirs(ctx, st.manifest.data_dirs_all).map((d) => safeReal(d)))
        const d = (ctx.procDataDir ?? procDataDir)(ctx, pid)
        return d !== null && mine.has(safeReal(d)) ? [true, ''] : [false, d === null ? 'no-data-dir-known' : 'not-this-data-dir']
      }
      return [false, 'no-ownership-rule']
    }
    for (const raw of s.patterns) {
      const args = typeof raw === 'string' ? raw : raw.args
      const rule = typeof raw === 'string' ? '' : raw.own
      let found = [] // [{ pid, exe, cmdline }]
      if (ctx.platform === 'win32') {
        const ps = `Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and $_.CommandLine -like '*${String(args).replace(/'/g, "''")}*' } | ForEach-Object { "$($_.ProcessId)" + [char]9 + "$($_.ExecutablePath)" + [char]9 + "$($_.CommandLine)" }`
        const r = ctx.run(ctx.cmd('powershell'), ['-NoProfile', '-NonInteractive', '-Command', ps], { timeout: 90000 })
        found = r.stdout.split(/\r?\n/).map((ln) => ln.split('\t')).filter((c) => /^\d+$/.test((c[0] ?? '').trim()))
          .map(([pid, exe, cmdline]) => ({ pid: Number(pid.trim()), exe: (exe ?? '').trim() || undefined, cmdline: (cmdline ?? '').trim() || undefined }))
      } else {
        const r = ctx.run('pgrep', ['-f', args])
        found = (r.code === 0 ? r.stdout.split(/\s+/).filter((x) => /^\d+$/.test(x)).map(Number) : [])
          .filter((p) => p !== process.pid && p !== process.ppid).map((pid) => ({ pid }))
      }
      const targets = []
      const reasons = new Set()
      for (const f of found) {
        const [ok, why] = judge(rule, f.pid, f)
        if (ok) targets.push(f.pid)
        else reasons.add(why)
      }
      if (!ctx.dry) {
        if (ctx.platform === 'win32') for (const p of targets) ctx.run(ctx.cmd('taskkill'), ['/PID', String(p), '/T', '/F'], { timeout: 60000 })
        else {
          for (const p of targets) { try { ctx.kill(p, 'SIGTERM') } catch { /* 已经退出 */ } }
          if (targets.length) {
            await ctx.sleep(1500)
            for (const p of targets) { try { ctx.kill(p, 0); ctx.kill(p, 'SIGKILL') } catch { /* 已退出 */ } }
          }
        }
      }
      if (targets.length) out.push(rec(ctx.dry ? 'would' : 'removed', `${args} (${targets.length})`, `pid-count:${targets.length}`))
      if (reasons.size) out.push(rec('skipped', `${args} (${found.length - targets.length})`, [...reasons].sort().join(',')))
      if (!targets.length && !reasons.size) out.push(rec('absent', args))
    }
    return out
  },

  async kill_port(ctx, s, st) {
    const ports = new Set(s.ports ?? st.manifest.ports)
    for (const d of dataDirs(ctx, st.manifest.data_dirs_all)) { const p = Number(readGatewayConfig(d).port); if (p > 0) ports.add(p) }
    const out = []
    for (const port of ports) {
      const holders = []
      if (ctx.platform === 'win32') {
        const ns = ctx.run(ctx.cmd('netstat'), ['-ano', '-p', 'TCP']).stdout
        for (const ln of ns.split(/\r?\n/)) {
          const m = ln.match(new RegExp(`:${port}\\s+\\S+\\s+LISTENING\\s+(\\d+)`, 'i'))
          if (m) {
            const cmdline = ctx.run(ctx.cmd('powershell'), ['-NoProfile', '-NonInteractive', '-Command', `(Get-CimInstance Win32_Process -Filter 'ProcessId=${m[1]}').CommandLine`]).stdout
            if (s.only_if_command_matches.some((x) => cmdline.includes(x))) holders.push(m[1])
          }
        }
        if (!ctx.dry) for (const p of holders) ctx.run(ctx.cmd('taskkill'), ['/PID', p, '/T', '/F'])
      } else {
        const r = ctx.run('lsof', ['-ti', `tcp:${port}`, '-sTCP:LISTEN'])
        for (const p of r.code === 0 ? r.stdout.split(/\s+/).filter(Boolean) : []) {
          const cmdline = ctx.run('ps', ['-o', 'command=', '-p', p]).stdout
          if (s.only_if_command_matches.some((x) => cmdline.includes(x)) && Number(p) !== process.pid) holders.push(p)
        }
        if (!ctx.dry) for (const p of holders) { try { ctx.kill(Number(p), 'SIGTERM') } catch { /* 已退出 */ } }
      }
      out.push(holders.length ? rec(ctx.dry ? 'would' : 'removed', `:${port} (${holders.length})`) : rec('absent', `:${port}`))
    }
    return out
  },

  linger_disable(ctx, s) {
    const linger = ctx.run('loginctl', ['show-user', ctx.user, '-p', 'Linger', '--value']).stdout.trim()
    if (linger !== 'yes') return [rec('absent', 'linger')]
    if (s.unless_other_enabled_units) {
      const l = ctx.run('systemctl', ['--user', 'list-unit-files', '--state=enabled', '--no-legend', '--no-pager']).stdout
      const others = l.split(/\r?\n/).filter((x) => x.trim() && !x.includes('pam-') && !x.includes('familiar-'))
      if (others.length) return [rec('kept', 'linger', 'other user services')]
    }
    if (ctx.dry) return [rec('would', 'linger')]
    const r = ctx.run('loginctl', ['disable-linger', ctx.user])
    return [r.code === 0 ? rec('removed', 'linger') : rec('failed', 'linger', `sudo loginctl disable-linger ${ctx.user}`)]
  },

  path_remove(ctx, s) {
    const out = []
    for (const raw of s.paths) {
      const p = expand(ctx, raw)
      const hits = globPaths(p)
      if (!hits.length) { out.push(rec('absent', p)); continue }
      for (const hit of hits) {
        if (s.require_any && exists(hit) && !s.require_any.some((x) => exists(nodePath.join(hit, x)))) { out.push(rec('absent', hit, 'not Familiar data')); continue }
        if (s.require_text && exists(hit)) {
          let body = null
          try { body = readFileSync(nodePath.join(hit, s.require_text.file), 'utf8') } catch { /* 读不到：认不出是不是我们的 */ }
          // 读不到 ≠ 不是我们的：记 kept 并写清原因，--dry-run 里才看得出「这处没删掉、要手动处理」（与 absent 同一个码就看不见了）
          if (body === null) { out.push(rec('kept', hit, `${s.require_text.file} 读不到，认不出是不是 Familiar 装的；要清请手动删`)); continue }
          if (!body.includes(s.require_text.contains)) { out.push(rec('absent', hit, 'not Familiar')); continue }
        }
        out.push(removePath(ctx, hit))
      }
    }
    return out
  },

  uv_cleanup(ctx, s) {
    const marked = s.data_dirs.some((d) => exists(nodePath.join(expand(ctx, d), s.marker)))
    if (!marked) return [rec('absent', 'uv', 'not installed by Familiar')]
    return s.paths.map((p) => removePath(ctx, expand(ctx, p)))
  },

  lsregister_unregister(ctx, s) {
    const ls = ctx.which('lsregister', ['/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister'])
    return s.apps.map((raw) => {
      const p = expand(ctx, raw)
      if (!exists(p)) return rec('absent', p)
      if (ctx.dry) return rec('would', p)
      return ls && ctx.run(ls, ['-u', p]).code === 0 ? rec('removed', p) : rec('failed', p, 'lsregister -u')
    })
  },

  keychain_delete(ctx, s) {
    const out = []
    for (const svc of s.services) {
      let n = 0
      if (ctx.dry) n = ctx.run('security', ['find-generic-password', '-s', svc]).code === 0 ? 1 : 0
      else while (n < 50 && ctx.run('security', ['delete-generic-password', '-s', svc]).code === 0) n++
      out.push(n ? rec(ctx.dry ? 'would' : 'removed', `${svc} (${n})`) : rec('absent', svc))
    }
    return out
  },

  defaults_delete(ctx, s) {
    return s.domains.map((d) => {
      if (ctx.dry) return ctx.run('defaults', ['read', d]).code === 0 ? rec('would', d) : rec('absent', d)
      return ctx.run('defaults', ['delete', d]).code === 0 ? rec('removed', d) : rec('absent', d)
    })
  },

  tcc_reset(ctx, s) {
    return s.bundle_ids.map((b) => {
      if (ctx.dry) return rec('would', b)
      return ctx.run('tccutil', ['reset', 'All', b]).code === 0 ? rec('removed', b) : rec('absent', b)
    })
  },

  reg_delete_tree(ctx, s) {
    return s.keys.map((k) => {
      if (ctx.run(ctx.cmd('reg'), ['query', k]).code !== 0) return rec('absent', k)
      if (ctx.dry) return rec('would', k)
      return ctx.run(ctx.cmd('reg'), ['delete', k, '/f']).code === 0 ? rec('removed', k) : rec('failed', k, 'reg delete')
    })
  },

  reg_delete_value(ctx, s) {
    return s.values.map(({ key, name }) => {
      const what = `${key}\\${name}`
      if (ctx.run(ctx.cmd('reg'), ['query', key, '/v', name]).code !== 0) return rec('absent', what)
      if (ctx.dry) return rec('would', what)
      return ctx.run(ctx.cmd('reg'), ['delete', key, '/v', name, '/f']).code === 0 ? rec('removed', what) : rec('failed', what, 'reg delete')
    })
  },

  credman_delete(ctx, s) {
    // match_any：逐条删（每档 app id + 历史 app id），保留单值 match 的读取
    const needles = (Array.isArray(s.match_any) ? s.match_any : (s.match ? [s.match] : [])).map((n) => String(n ?? '').toLowerCase()).filter(Boolean)
    if (!needles.length) return [rec('skipped', 'Credential Manager', 'no-match-list')]
    const list = ctx.run(ctx.cmd('cmdkey'), ['/list']).stdout
    const targets = []
    for (const ln of list.split(/\r?\n/)) {
      const m = ln.match(/Target:\s*(.+)$/i)
      if (!m) continue
      const low = ln.toLowerCase()
      if (!needles.some((n) => low.includes(n))) continue
      const tg = m[1].trim().replace(/^[^=]*target=/i, '')
      if (tg && !targets.includes(tg)) targets.push(tg)
    }
    if (!targets.length) return [rec('absent', 'Credential Manager')]
    return targets.map((tg) => (ctx.dry ? rec('would', tg) : ctx.run(ctx.cmd('cmdkey'), [`/delete:${tg}`]).code === 0 ? rec('removed', tg) : rec('failed', tg, 'cmdkey /delete')))
  },

  nsis_uninstall(ctx, s) {
    // （安装目录, 卸载程序名）成对：dirs/exes 按下标；单值 dir/exe 仍读得到。长度不一致是清单写坏了 → failed，不悄悄少跑一档
    const pairs = Array.isArray(s.dirs) || Array.isArray(s.exes)
      ? (s.dirs ?? []).map((d, i) => [d, (s.exes ?? [])[i]])
      : (s.dir && s.exe ? [[s.dir, s.exe]] : [])
    if ((Array.isArray(s.dirs) || Array.isArray(s.exes)) && (s.dirs ?? []).length !== (s.exes ?? []).length) {
      return [rec('failed', 'Windows uninstaller', `dirs / exes length ${(s.dirs ?? []).length} != ${(s.exes ?? []).length}`)]
    }
    const guids = Array.isArray(s.registry_guids) ? s.registry_guids : []
    if (guids.length && guids.length !== pairs.length) {
      return [rec('failed', 'Windows uninstaller', `registry_guids / dirs length ${guids.length} != ${pairs.length}`)]
    }
    const out = []
    const ran = new Set()
    pairs.forEach(([rawDir, exeName], i) => {
      const dir = expand(ctx, rawDir)
      const exe = nodePath.join(dir, exeName ?? '')
      if (exeName && exists(exe)) {
        // 默认安装目录里有卸载程序：直接跑它（原行为）
        ran.add(pathKey(exe))
        if (ctx.dry) { out.push(rec('would', exe)); return }
        const r = ctx.run(exe, ['/S', `_?=${dir}`], { timeout: 180000 })
        out.push(r.code === 0 ? rec('removed', exe) : rec('failed', exe, `exit ${r.code}`))
        return
      }
      const guid = guids[i] ?? ''
      if (!guid) { out.push(rec('absent', exe)); return } // 这一档没装：跳过，不报错（改名前的安装目录没有历史 guid，只走默认路径）
      // 默认目录里没有卸载程序：用户装到别处了，按 guid 读注册表（Python 版 _registry_uninstaller 是同一套）
      const [regExe, regArgs, why] = registryUninstaller(ctx, s, guid)
      if (why === 'registry-key-absent') { out.push(rec('absent', exe, `${why} (guid ${guid})`)); return }
      if (why) { out.push(rec('skipped', exe, `${why} (guid ${guid})`)); return }
      if (ran.has(pathKey(regExe))) { out.push(rec('absent', exe, `registry-same-uninstaller (${regExe})`)); return }
      if (!exists(regExe)) { out.push(rec('skipped', regExe, `registry-uninstaller-missing (guid ${guid})`)); return }
      ran.add(pathKey(regExe))
      if (ctx.dry) { out.push(rec('would', regExe)); return }
      // 跑注册表里记的那条命令（exe + 它记的参数 + 静默）：NSIS 卸载程序会把自己拷到 %TEMP% 去跑，$INSTDIR 里连它自己都能删掉；
      // 默认目录那条路保持原来的 _?=<目录> 形式（Python 版同一套）
      const r = ctx.run(regExe, ['/S', ...regArgs], { timeout: 180000 })
      out.push(r.code === 0 ? rec('removed', regExe, `registry:${guid}`) : rec('failed', regExe, `exit ${r.code} (registry:${guid})`))
    })
    return out.length ? out : [rec('absent', 'Windows uninstaller')]
  },

  /** 删 Familiar 装的推理引擎（Strata），只认带 Familiar 标记（familiar-install.json，by=familiar）的：启动项（launchd / systemd 单元 / Run 键）一定清；
   *  Strata 目录、权重、日志和 profile 只在标记写明「Terminal 是 Familiar 全新装的」时才删，用户原来就有的 Strata 和模型不动。Python 版：uninstall_exec.op_engine_remove */
  engine_remove(ctx, s) {
    const out = []
    let mf = null
    let m = null
    for (const d of s.marker_dirs) {
      const f = nodePath.join(expand(ctx, d), s.marker)
      const j = readJson(f)
      if (j && j.by === 'familiar') { mf = f; m = j; break }
    }
    const svc = m?.service ?? {}
    const strataStop = (...args) => {
      if (ctx.dry || !m?.strata_bin || !exists(m.strata_bin)) return
      ctx.run(m.strata_bin, args, { timeout: 60000 })
    }
    // 1. 启动项
    if (ctx.platform === 'darwin') {
      const { label, plist: raw } = s.launchd
      const plist = expand(ctx, raw)
      const dom = `gui/${ctx.uid}/${label}`
      strataStop('launch', '--stop')
      const loaded = ctx.run('launchctl', ['print', dom]).code === 0
      if (loaded && !ctx.dry) ctx.run('launchctl', ['bootout', dom])
      if (exists(plist)) out.push(ctx.dry ? rec('would', plist) : (rmSync(plist, { force: true }), rec('removed', plist)))
      else out.push(loaded ? rec(ctx.dry ? 'would' : 'removed', label) : rec('absent', label))
    } else if (ctx.platform === 'win32') {
      const { key, name } = s.run_value
      const what = `${key}\\${name}`
      strataStop('launch', '--stop')
      if (ctx.run(ctx.cmd('reg'), ['query', key, '/v', name]).code !== 0) out.push(rec('absent', what))
      else if (ctx.dry) out.push(rec('would', what))
      else out.push(ctx.run(ctx.cmd('reg'), ['delete', key, '/v', name, '/f']).code === 0 ? rec('removed', what) : rec('failed', what, 'reg delete'))
    } else {
      const cfg = nodePath.join(expand(ctx, '${XDG_CONFIG_HOME}'), 'systemd', 'user')
      const unitF = svc.file ?? ''
      if (svc.kind === 'systemd' && unitF && nodePath.dirname(nodePath.resolve(unitF)) === nodePath.resolve(cfg) && exists(unitF)) {
        let mine = false
        try { mine = readFileSync(unitF, 'utf8').includes(s.systemd.require_text) } catch { /* 读不到就当不是 */ }
        if (!mine) out.push(rec('kept', unitF, 'not written by Familiar'))
        else {
          if (!ctx.dry) {
            const unit = nodePath.basename(unitF)
            ctx.run('systemctl', ['--user', 'disable', '--now', unit])
            rmSync(unitF, { force: true })
            ctx.run('systemctl', ['--user', 'daemon-reload'])
            ctx.run('systemctl', ['--user', 'reset-failed'])
          }
          out.push(rec(ctx.dry ? 'would' : 'removed', unitF))
        }
      } else if (svc.kind === 'runtime') {
        strataStop('runtime', 'stop', '--profile', m.preset || 'familiar-engine')
        out.push(rec(ctx.dry ? 'would' : 'removed', 'strata runtime (familiar-engine)'))
      } else out.push(rec('absent', 'Familiar engine service'))
    }
    // 2. 文件
    if (!m) { out.push(rec('absent', 'Strata install marker', 'not installed by Familiar')); return out }
    const low = (p) => nodePath.basename(nodePath.resolve(p)).toLowerCase()
    if (m.fresh_terminal === true) {
      const data = m.data_dir ?? ''
      if (!data || low(data) !== 'strata' || nodePath.dirname(nodePath.resolve(mf)) !== nodePath.resolve(data)) {
        out.push(rec('kept', data || mf, 'Strata folder is not in the standard place; delete it by hand'))
      } else {
        const bin = m.strata_bin ?? ''
        try {
          if (bin && lstatSync(bin).isSymbolicLink() && realpathSync(bin).startsWith(realpathSync(data) + nodePath.sep)) out.push(removePath(ctx, bin))
        } catch { /* 没有这个链接 */ }
        for (const key of ['state_dir', 'config_dir']) {
          const p = m[key] ?? ''
          if (p && low(p) === 'strata') out.push(removePath(ctx, p))
        }
        out.push(removePath(ctx, data))
        if (m.path_entry && ctx.platform === 'win32') {
          const ps = `$e='${String(m.path_entry).replace(/'/g, "''")}'; $u=[Environment]::GetEnvironmentVariable('Path','User'); $n=($u -split ';' | Where-Object { $_ -and $_ -ine $e }) -join ';'; [Environment]::SetEnvironmentVariable('Path',$n,'User')`
          if (ctx.dry) out.push(rec('would', `PATH ${m.path_entry}`))
          else out.push(ctx.run(ctx.cmd('powershell'), ['-NoProfile', '-NonInteractive', '-Command', ps], { timeout: 60000 }).code === 0 ? rec('removed', `PATH ${m.path_entry}`) : rec('failed', `PATH ${m.path_entry}`, 'powershell'))
        }
      }
    } else {
      const preset = m.preset || 'familiar-engine'
      const cfg = m.config_dir ?? ''
      if (cfg && low(cfg) === 'strata') for (const sub of ['profiles', 'presets']) out.push(removePath(ctx, nodePath.join(cfg, sub, `${preset}.json`)))
      out.push(removePath(ctx, mf))
      out.push(rec('kept', m.data_dir || 'Strata', 'Strata and its models were not installed by Familiar'))
    }
    return out
  },

  // ───────── 要和正在运行的服务 / 远程连接服务说话的几步 ─────────

  /** 先于任何删除：经本机回环请正在运行的 Familiar 服务撤销自己建的分享口令（设备密钥还在，才签得了名）。失败只提示 */
  async share_revoke(ctx, s, st) {
    const lang = ctx.lang
    const dirs = dataDirs(ctx, s.data_dirs ?? st.manifest.data_dirs_all)
    const out = []
    for (const d of dirs) {
      const info = readJson(nodePath.join(d, 'core.json'))
      if (!info || !info.port || !info.token) { out.push(rec('note', t(lang, 'n.share.none'))); continue }
      if (ctx.dry) { out.push(rec('would', `${d}: shares revoke-all`)); continue }
      try {
        const res = await ctx.fetch(`http://127.0.0.1:${info.port}/v1/local/cli`, {
          method: 'POST', headers: { 'content-type': 'application/json', 'X-Pam-Local': info.token },
          body: JSON.stringify({ argv: ['shares', 'revoke-all'] }), signal: AbortSignal.timeout(20000),
        })
        const text = await res.text()
        const frames = text.split('\n').filter(Boolean).map((l) => { try { return JSON.parse(l) } catch { return {} } })
        const exit = frames.find((f) => 'exit' in f)
        const outText = frames.map((f) => f.out ?? '').join('')
        const n = Number((outText.match(/revoked (\d+)/) || [])[1] ?? 0)
        if (res.ok && exit && exit.exit === 0) out.push(rec('note', t(lang, 'n.share.ok', { n })))
        else if (exit && exit.exit === 2) out.push(rec('note', t(lang, 'n.share.old')))
        else out.push(rec('note', t(lang, 'n.share.fail', { why: exit?.error || `HTTP ${res.status}` })))
      } catch (e) {
        out.push(rec('note', t(lang, 'n.share.fail', { why: String(e.message ?? e) })))
      }
    }
    return out.length ? out : [rec('absent', t(lang, 'n.share.none'))]
  },

  /** 解除远程连接登记：POST <地址>/unclaim {host_id, token}，token 是本机 secrets/relay.token（登记时服务给的，不是服务端的密钥）。404 = 线上还没升级，跳过并提示 */
  async relay_unclaim(ctx, s, st) {
    const lang = ctx.lang
    const out = []
    for (const d of dataDirs(ctx, s.data_dirs)) {
      const hostId = hostIdFromDataDir(d)
      const gw = readGatewayConfig(d)
      const tokenFile = gw.relay_token_file ? nodePath.resolve(expand(ctx, gw.relay_token_file)) : nodePath.join(d, 'secrets', 'relay.token')
      let token = ''
      try { token = readFileSync(tokenFile, 'utf8').trim() } catch { /* 没登记过 */ }
      if (!hostId || !token) { out.push(rec('absent', t(lang, 'n.relay.none'))); continue }
      const { url } = resolveRelayUrl(ctx, st.manifest, d, st.opts.relayUrl)
      if (ctx.dry) { out.push(rec('would', `${url}/unclaim ${hostId}`)); continue }
      try {
        const res = await ctx.fetch(`${url}/unclaim`, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ host_id: hostId, token }), signal: AbortSignal.timeout(10000) })
        if (res.status === 200) out.push(rec('removed', t(lang, 'n.relay.ok', { url })))
        else if (res.status === 404) out.push(rec('note', t(lang, 'n.relay.404', { url })))
        else out.push(rec('failed', t(lang, 'n.relay.refused', { status: res.status, url })))
      } catch {
        out.push(rec('note', t(lang, 'n.relay.net', { url })))
      }
    }
    return out.length ? out : [rec('absent', t(lang, 'n.relay.none'))]
  },

  /** 这台设备如果登录过别的 Familiar 服务，该向那边吊销本设备的登录；服务端没有这个接口（待补），这里只如实提示、不造协议 */
  device_logout(ctx) {
    let found = false
    if (ctx.platform === 'darwin') found = ctx.run('security', ['find-generic-password', '-s', 'dev.yoli.pam.refresh_token']).code === 0
    else if (ctx.platform === 'win32') {
      const dir = expand(ctx, '${APPDATA}/Familiar')
      try { found = readdirSync(dir).some((n) => /session/i.test(n)) } catch { found = false }
    }
    return [found ? rec('note', t(ctx.lang, 'n.logout.found')) : rec('absent', t(ctx.lang, 'n.logout.none'))]
  },
}

function readJson(f) { try { return JSON.parse(readFileSync(f, 'utf8')) } catch { return null } }

// ───────── Windows 卸载程序的注册表兜底（Python：uninstall_exec 的 _reg_value / parse_uninstall_string / _registry_uninstaller）─────────
// 用户改过安装目录时 dirs/exes 里那套默认路径落空，安装目录里就残留一个卸载程序。electron-builder 只装给当前用户
// （build.nsis.perMachine = false → SHELL_CONTEXT = HKCU）时在注册表里记着它：UninstallString（'"$INSTDIR\\Uninstall X.exe" /currentuser'）
// 与 InstallLocation（= $INSTDIR）。按 guid 读这两条，就找得到用户自己选的那个目录。

/** 读注册表一个值：['ok', 值] / ['absent', ''] / ['unreadable', '']。reg.exe 找不到键或值返回 1；命令没跑起来是 126 / 127 */
function regValue(ctx, key, name) {
  const r = ctx.run(ctx.cmd('reg'), ['query', key, '/v', name], { timeout: 30000 })
  if (r.code !== 0) return r.code === 1 ? ['absent', ''] : ['unreadable', '']
  const re = new RegExp('^\\s*' + name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '\\s+REG_(?:EXPAND_)?SZ\\s+(.*?)\\s*$', 'i')
  for (const ln of String(r.stdout ?? '').split(/\r?\n/)) {
    const m = re.exec(ln)
    if (m) return ['ok', m[1]]
  }
  return ['absent', '']
}

/** UninstallString → [exe, [参数]]。electron-builder 写的是 '"<安装目录>\\Uninstall X.exe" /currentuser'；解析不出来返回 ['', []] */
export function parseUninstallString(s) {
  const t = String(s ?? '').trim()
  if (!t) return ['', []]
  if (t[0] === '"') {
    const end = t.indexOf('"', 1)
    return end < 0 ? ['', []] : [t.slice(1, end), t.slice(end + 1).split(/\s+/).filter(Boolean)]
  }
  const parts = t.split(/\s+/).filter(Boolean)
  return parts.length ? [parts[0], parts.slice(1)] : ['', []]
}

/** 按 NSIS guid 读注册表里记着的卸载命令：[卸载程序路径, 参数, 原因码]；原因码 '' 表示读到了。
 *  读 <registry_keys.uninstall>\<guid> 的 UninstallString（electron-builder 写的是 '"$INSTDIR\Uninstall X.exe" /currentuser'，
 *  include/installer.nsh 的 registryAddInstallInfo），没有就退到 QuietUninstallString。/S 由调用方统一加。
 *  InstallLocation 在另一个键（<registry_keys.install>\<guid>），是卸载程序自己要读的 $INSTDIR，跑卸载用不到，不另读一次。 */
function registryUninstaller(ctx, s, guid) {
  const keys = s.registry_keys ?? {}
  const ukey = guidsKey(ctx, keys.uninstall, guid)
  if (!ukey) return ['', [], 'registry-key-absent']
  let [st, raw] = regValue(ctx, ukey, 'UninstallString')
  if (st === 'absent') [st, raw] = regValue(ctx, ukey, 'QuietUninstallString')
  if (st === 'unreadable') return ['', [], 'registry-unreadable']
  if (st !== 'ok') return ['', [], 'registry-key-absent']
  const [exe, args] = parseUninstallString(raw)
  if (!exe) return ['', [], 'registry-uninstall-string-unparsed']
  return [exe, args.filter((a) => a !== '/S'), '']
}

const guidsKey = (ctx, pattern, guid) => (pattern ? expand(ctx, String(pattern)).split('{guid}').join(guid) : '')

/** 同一个卸载程序不跑第二遍（Windows 路径不分大小写） */
const pathKey = (p) => nodePath.resolve(String(p)).toLowerCase()

// ───────── 执行引擎 ─────────

/** opts: { dry, keepData, only: [group…]（只做这些组，--fresh 用）, relayUrl, manifest } → { results, exitCode, plan } */
export async function runUninstall(ctx, opts = {}) {
  const manifest = opts.manifest ?? loadManifest()
  const skipGroups = new Set(opts.keepData ? [...manifest.groups.identity, ...manifest.groups.storage] : [])
  const dataDirsAll = [...new Set(manifest.steps.filter((s) => s.data_dirs).flatMap((s) => s.data_dirs))]
  manifest.data_dirs_all = dataDirsAll.length ? dataDirsAll : ['~/.pam-solo', '~/.pam-own']
  const subCtx = { ...ctx, dry: !!opts.dry }
  const st = { manifest, opts, own: ownContext(ctx, manifest.steps) }
  const results = []
  const steps = manifest.steps.filter((s) => s.platforms.includes(ctx.platform) && !skipGroups.has(s.group) && (!opts.only || opts.only.includes(s.group)))
  for (const s of steps) {
    let rs
    try {
      rs = await ops[s.op](subCtx, s, st)
    } catch (e) {
      rs = [rec('failed', s.id, String(e?.message ?? e))]
    }
    for (const r of rs) {
      r.id = s.id
      r.group = s.group
      results.push(r)
    }
    if (rs.length) {
      ctx.out(`• ${t(ctx.lang, 'u.title.' + s.id)}`)
      // kept / failed / skipped 都带原因：kept 是「认不出 / 不敢删」，skipped 是「命令行像但不是我们的、没动」，
      // 用户要知道下一步（absent 不带，那是正常的「没有」）
      for (const r of rs) ctx.out(`    ${mark(r.status)} ${r.what}${r.detail && ['failed', 'kept', 'skipped'].includes(r.status) ? `：${r.detail}` : ''}`)
    }
  }
  const failed = results.filter((r) => r.status === 'failed')
  return { results, exitCode: failed.length ? 1 : 0, plan: steps.map((s) => s.id) }
}

const mark = (s) => ({ removed: '✓', absent: '·', failed: '✗', kept: '=', skipped: '=', would: '→', note: '!' })[s] ?? '?'

export function printSummary(ctx, results, manifest, opts = {}) {
  const lang = ctx.lang
  const col = (status) => results.filter((r) => r.status === status || (status === 'removed' && r.status === 'would'))
  const short = (s) => String(s).split(ctx.home).join('~')
  const list = (rs) => (rs.length ? rs.map((r) => `    - ${short(r.what)}${r.detail && r.status === 'failed' ? `（${r.detail}）` : ''}`).join('\n') : `    ${t(lang, 'sum.none')}`)
  const compact = (rs) => (rs.length ? `    ${rs.map((r) => short(r.what)).join('、')}` : `    ${t(lang, 'sum.none')}`)
  ctx.out('')
  ctx.out(`== ${t(lang, 'sum.title')} ==`)
  ctx.out(`${t(lang, 'sum.removed')}（${col('removed').length}）\n${list(col('removed'))}`)
  ctx.out(`${t(lang, 'sum.absent')}（${col('absent').length}）\n${compact(col('absent'))}`)
  ctx.out(`${t(lang, 'sum.failed')}（${col('failed').length}）\n${list(col('failed'))}`)
  const notes = [...results.filter((r) => r.status === 'note' || r.status === 'kept' || r.status === 'skipped')]
  if (opts.keepData) notes.push(rec('note', t(lang, 'n.kept.keepdata')))
  if (notes.length) ctx.out(`${t(lang, 'sum.notes')}\n${notes.map((r) => `    ! ${r.what}${r.detail && r.status !== 'note' ? `（${r.detail}）` : ''}`).join('\n')}`)
  const verify = manifest.verify?.[ctx.platform] ?? []
  if (verify.length && !opts.dry) ctx.out(`\n${t(lang, 'verify.title')}\n${verify.map((v) => `    ${v}`).join('\n')}`)
  const nf = col('failed').length
  ctx.out('')
  ctx.out(opts.dry ? t(lang, 'dry.header') : nf ? t(lang, 'done.fail', { n: nf }) : opts.keepData ? t(lang, 'done.keep') : t(lang, 'done.ok'))
}

/** 命令入口：确认一次（--yes / --dry-run 不问）→ 执行 → 汇总。返回退出码 */
export async function uninstallCommand(ctx, opts) {
  const manifest = opts.manifest ?? loadManifest()
  if (opts.dry && !opts.json) ctx.out(t(ctx.lang, 'dry.header'))
  if (!opts.yes && !opts.dry) {
    if (!ctx.isTty()) { ctx.err(t(ctx.lang, 'confirm.noTty')); return 2 }
    const a = String(await ctx.prompt(t(ctx.lang, 'confirm'))).trim().toLowerCase()
    if (a !== 'yes') { ctx.out(t(ctx.lang, 'confirm.cancel')); return 1 }
  }
  const { results, exitCode, plan } = await runUninstall(opts.json ? { ...ctx, out: () => {} } : ctx, { ...opts, manifest })
  if (opts.json) ctx.out(JSON.stringify({ plan, results }))
  else printSummary(ctx, results, manifest, opts)
  return exitCode
}
