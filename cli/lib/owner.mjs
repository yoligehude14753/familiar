// npx @yoliyoli/familiar owner set-passphrase / reset-passphrase / recovery-code：忘了登录口令、所有设备都丢了、又没有恢复码时，在运行 Familiar 的这台电脑上找回（Mac、Windows、Linux 服务器同一条命令）。
// 做法 = 和 `pam owner …` 同一份命令实现，但不用找 Python 和数据目录：读正在运行的 Familiar 的 <数据目录>/core.json（端口 + 本机回环口令，只有同一用户读得到），
// 经 127.0.0.1 请它执行（core/src/pam/cli_local.py 的 POST /v1/local/cli，逐行流回输出）。所以必须先打开 Familiar；没在运行就说清楚怎么办，绝不新建一个空的数据库。
// 数据目录：--data-dir > PAM_HOME > ~/.pam-solo（Mac / Windows 桌面版）> ~/.pam-own（自己的服务器）> ~/.pam，取第一个有 core.json 且连得上的。
import { existsSync, readFileSync } from 'node:fs'
import * as nodePath from 'node:path'
import { t } from './i18n.mjs'
import { MAX_LINE_CHARS } from './ctx.mjs'

export const OWNER_OPS = ['set-passphrase', 'reset-passphrase', 'recovery-code']
// 要先读新口令再交给 Familiar 的操作（set-passphrase：设口令 / 改口令，不问旧口令，所有设备退出登录；reset-passphrase：同时换发恢复码）
const NEEDS_SECRET = ['set-passphrase', 'reset-passphrase']
const HEADER = 'X-Pam-Local'

/** 要找哪些数据目录（有顺序）；指定了就只找指定的 */
export function candidateDirs(ctx, o) {
  if (o.dataDir) return [nodePath.resolve(o.dataDir)]
  const home = ctx.home
  const list = [ctx.env.PAM_HOME, nodePath.join(home, '.pam-solo'), nodePath.join(home, '.pam-own'), nodePath.join(home, '.pam')]
  return [...new Set(list.filter(Boolean).map((d) => nodePath.resolve(d.replace(/^~(?=$|[\\/])/, home))))]
}

function readCoreJson(dir) {
  try {
    const v = JSON.parse(readFileSync(nodePath.join(dir, 'core.json'), 'utf8'))
    return v && Number(v.port) > 0 && typeof v.token === 'string' && v.token ? { port: Number(v.port), token: v.token } : null
  } catch { return null }
}

/** 把命令行交给正在运行的 Familiar，输出原样写到终端。返回 { code } 或 { unreachable: true }（没连上，换下一个目录再试） */
async function callRunning(ctx, info, argv, secret) {
  let res
  try {
    res = await ctx.fetch(`http://127.0.0.1:${info.port}/v1/local/cli`, {
      method: 'POST', headers: { 'content-type': 'application/json', [HEADER]: info.token },
      body: JSON.stringify({ argv, ...(secret !== undefined ? { secret } : {}) }),
    })
  } catch { return { unreachable: true } }
  if (res.status !== 200) { ctx.err(t(ctx.lang, 'owner.denied', { status: res.status })); return { code: 1 } }
  let code = 1, buf = ''
  const take = (line) => {
    if (!line.trim()) return
    const f = JSON.parse(line)
    if (typeof f.out === 'string') ctx.write(f.out)
    if ('exit' in f) { code = Number(f.exit); if (f.error) ctx.err(String(f.error)) }
  }
  const dec = new TextDecoder()
  for await (const chunk of res.body) {
    buf += typeof chunk === 'string' ? chunk : dec.decode(chunk, { stream: true })
    let i
    while ((i = buf.indexOf('\n')) >= 0) { take(buf.slice(0, i)); buf = buf.slice(i + 1) }
  }
  take(buf)
  return { code }
}

async function readSecret(ctx, o) {
  if (o.stdin || !ctx.isTty()) return (await ctx.readLine()).replace(/\r?\n$/, '')
  const pw = await ctx.promptHidden(t(ctx.lang, 'owner.pw'))
  if (await ctx.promptHidden(t(ctx.lang, 'owner.pw2')) !== pw) throw new Error(t(ctx.lang, 'owner.mismatch'))
  return pw
}

export async function ownerCommand(ctx, o) {
  if (!OWNER_OPS.includes(o.op)) { ctx.err(t(ctx.lang, 'owner.unknown', { op: o.op || '' })); ctx.err(t(ctx.lang, 'usage')); return 2 }
  const dirs = candidateDirs(ctx, o)
  const live = dirs.map((d) => ({ d, info: readCoreJson(d) })).filter((x) => x.info)
  if (!live.length) {
    const seen = dirs.filter((d) => existsSync(nodePath.join(d, 'pam.db')))
    ctx.err(t(ctx.lang, seen.length ? 'owner.notrunning' : 'owner.nodata', { dir: (seen[0] ?? dirs[0]) ?? '' }))
    return 1
  }
  const argv = ['owner', o.op]
  let secret
  if (NEEDS_SECRET.includes(o.op)) {
    try { secret = await readSecret(ctx, o) } catch (e) { ctx.err(e.message); return 1 }
    if (secret.length > MAX_LINE_CHARS) { ctx.err(t(ctx.lang, 'owner.long', { max: MAX_LINE_CHARS })); return 1 }
    if (secret.length < 8) { ctx.err(t(ctx.lang, 'owner.short')); return 1 }
  }
  for (const { info } of live) {
    const r = await callRunning(ctx, info, argv, secret)
    if (!r.unreachable) return r.code
  }
  ctx.err(t(ctx.lang, 'owner.notrunning', { dir: live[0].d }))
  return 1
}
