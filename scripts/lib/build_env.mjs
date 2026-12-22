// 构建脚本共用（Node 版，web/vite.config.ts、windows/scripts/build_win.mjs 用；shell 版是 scripts/lib/build_env.sh，Gradle 用同一规则）：
// 打包时的地址与口令（配置表 docs/config-table.md）从「构建配置文件」取，没写的变量用配置表（core/src/pam/data/config_table.json）里的默认值，没有别的来源。
// 构建配置文件 = .env 格式，和安装后的 <数据目录>/familiar.env 同一种写法；找法：FAMILIAR_ENV_FILE（指定路径）> $FAMILIAR_OVERLAY_DIR/secrets/familiar.env（私有覆盖层）> open 档另找 ops/secrets/familiar.env 与主工作区那份（日常线）> profiles/out/<档>.env（FAMILIAR_PROFILE，默认 open）；都没有就全用默认值。
// 值不合格（不是 https 地址、口令含怪字符）直接抛错，不悄悄改用默认。
// 用法：const be = buildEnv(); be.get('PAM_SITE_URL')；be.file（用了哪份文件，没有 = ''）；be.defaultEnvText()（打进安装包的默认 familiar.env 内容）。
import { spawnSync } from 'node:child_process'
import { existsSync, readFileSync } from 'node:fs'
import * as nodePath from 'node:path'
import { fileURLToPath } from 'node:url'

const HERE = nodePath.dirname(fileURLToPath(import.meta.url))
export const REPO = nodePath.resolve(HERE, '..', '..')
const REF = /\$\{([A-Za-z_][A-Za-z0-9_]*)\}/g

/** 壳、Core、Web 使用同一短提交号。归档目录不能借用上层仓库的 HEAD。 */
export function buildCommit(repo = REPO, env = process.env) {
  const given = (env.PAM_COMMIT || '').trim().toLowerCase()
  if (given && !/^[0-9a-f]{8,40}$/.test(given)) throw new Error('PAM_COMMIT 应为 8 至 40 位 Git 提交号')
  if (existsSync(nodePath.join(repo, '.git'))) {
    const git = spawnSync('git', ['-C', repo, 'rev-parse', '--verify', 'HEAD'], { encoding: 'utf8' })
    if (git.status === 0) {
      const head = git.stdout.trim()
      if (given && !head.startsWith(given)) throw new Error(`PAM_COMMIT=${given} 与源码 HEAD=${head} 不一致`)
      return head.slice(0, 8)
    }
  }
  return given.slice(0, 8)
}

export function parseEnv(text) {
  const out = {}
  for (const raw of String(text).split(/\r?\n/)) {
    if (!raw.trim() || raw.trim().startsWith('#')) continue
    const m = raw.match(/^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$/)
    if (m) out[m[1]] = m[2].trim().replace(/^(["'])(.*)\1$/, '$2')
  }
  return out
}

export function envFile(repo = REPO, env = process.env) {
  if (['official-cn', 'official-global'].includes(env.FAMILIAR_PROFILE)) {
    const compiled = nodePath.join(repo, 'profiles/out', `${env.FAMILIAR_PROFILE}.env`)
    if (!existsSync(compiled)) throw new Error(`缺少已编译的官方配置 ${env.FAMILIAR_PROFILE}`)
    return compiled
  }
  const profileId = env.FAMILIAR_PROFILE || 'open'
  // 日常线（open 档）沿用 0.4.0.8 的发版配置：本仓库 ops/secrets/familiar.env > 主工作区那份（worktree 里没有时回退）
  // 主工作区那份（worktree 里没有时回退）：仓库目录改名 Familiar147 前后的两个路径都认，新的在前（见 ops/RELEASE_HOWTO.md「仓库 / 目录改名同步清单」）
  const mainWorktree = ['Familiar147', 'personal-ai-muse'].map((d) => env.HOME && nodePath.join(env.HOME, 'Documents', d, 'ops/secrets/familiar.env'))
  const dailySecrets = profileId === 'open'
    ? [nodePath.join(repo, 'ops/secrets/familiar.env'), ...mainWorktree]
    : []
  for (const f of [env.FAMILIAR_ENV_FILE, env.FAMILIAR_OVERLAY_DIR && nodePath.join(env.FAMILIAR_OVERLAY_DIR, 'secrets/familiar.env'), ...dailySecrets, nodePath.join(repo, 'profiles/out', `${profileId}.env`)]) {
    if (f && existsSync(f)) return f
  }
  return ''
}

function checkUrl(name, v, origin) {
  let u
  try { u = new URL(v) } catch { throw new Error(`${name}：不是地址：${v}`) }
  const loop = ['localhost', '127.0.0.1', '[::1]'].includes(u.hostname)
  if (u.protocol !== 'https:' && !(u.protocol === 'http:' && loop)) throw new Error(`${name}：要写成 https://域名：${v}`)
  if (u.username || u.password || u.search || u.hash) throw new Error(`${name}：不能带账号、查询或片段：${v}`)
  if (origin && !(u.pathname === '' || u.pathname === '/')) throw new Error(`${name}：只写 https://域名，不带路径：${v}`)
}

export function buildEnv(repo = REPO, env = process.env) {
  const table = JSON.parse(readFileSync(nodePath.join(repo, 'core/src/pam/data/config_table.json'), 'utf8'))
  const vars = Object.fromEntries(table.groups.flatMap((g) => g.vars).map((v) => [v.name, v]))
  const file = envFile(repo, env)
  const written = file ? parseEnv(readFileSync(file, 'utf8')) : {}
  for (const k of Object.keys(written)) if (!vars[k]) throw new Error(`${file}：${k} 不在配置表里`)
  const get = (name) => {
    const v = vars[name]
    if (!v) throw new Error(`${name} 不在配置表里`)
    const w = (written[name] ?? undefined)
    const val = w !== undefined && (w.trim() || v.blank === 'empty') ? w.trim() : String(v.default ?? '').replace(REF, (_, n) => get(n).replace(/\/+$/, '')).trim()
    if (w !== undefined && val) {
      if (v.kind === 'origin' || v.kind === 'url') checkUrl(name, val, v.kind === 'origin')
      else if (v.kind === 'urls') val.split(/[,\s]+/).filter(Boolean).forEach((u) => checkUrl(name, u, false))
      else if (v.kind === 'token' && !/^[A-Za-z0-9._-]+$/.test(val)) throw new Error(`${name}：只能含字母、数字、. _ -`)
    }
    return val
  }
  /** 打进安装包的默认 familiar.env：文件里写了的取消注释，其余按默认值写成注释（同 python -m pam.conf.config_table env） */
  const defaultEnvText = () => {
    const out = ['# Familiar 配置：地址与口令的唯一来源。写了就用，没写就用默认值（去掉行首的 # 再改）。改完保存、重启 Familiar 后生效（设置页里有输入框的那几项保存后马上生效）；',
      '# 说明与完整变量表见 docs/config-table.md。这个文件含口令，只给本人读写。', '']
    for (const g of table.groups) {
      if (g.vars.every((v) => v.option)) continue
      out.push(`# —— ${g.title} ——`)
      for (const v of g.vars) {
        if (v.option) continue // 构建选项不进 familiar.env
        out.push(`# ${v.meaning}`)
        out.push(v.name in written ? `${v.name}=${written[v.name].trim()}` : `# ${v.name}=${v.default ?? ''}`)
      }
      out.push('')
    }
    return out.join('\n').replace(/\n+$/, '') + '\n'
  }
  return { file, get, defaultEnvText, vars }
}
