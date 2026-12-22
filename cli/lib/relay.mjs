// 远程连接服务（中继）地址，安装和卸载共用。卸载要找「这台机器登记在哪个中继」：命令行 --relay-url > 这台机器登记过的地方（数据目录 kv 里的 relay.self_url、config.toml 的 [gateway] relay_url，是状态不是配置）
// > <数据目录>/familiar.env 的 PAM_RELAY_URL（配置表 docs/config-table.md）> 清单里的内置默认。进程环境变量不再是来源，没有「谁覆盖谁」的配置层。
// host_id 由设备公钥算出（同 core/src/pam/identity/keys.py）：base32(sha256(公钥)[:10]) 小写 16 位，纯 Node 算，不需要 Python。
import { createHash, createPrivateKey, createPublicKey } from 'node:crypto'
import { chmodSync, existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import * as nodePath from 'node:path'

/** config.toml 里 [gateway] 表的几个键（够用的小解析，不是完整 TOML） */
export function readGatewayConfig(dataDir) {
  const f = nodePath.join(dataDir, 'config.toml')
  const out = {}
  if (!existsSync(f)) return out
  let inGw = false
  for (const raw of readFileSync(f, 'utf8').split(/\r?\n/)) {
    const line = raw.trim()
    if (line.startsWith('[')) { inGw = line === '[gateway]'; continue }
    if (!inGw) continue
    const m = line.match(/^(\w+)\s*=\s*(.+?)\s*(#.*)?$/)
    if (!m) continue
    out[m[1]] = m[2].replace(/^"(.*)"$/, '$1')
  }
  return out
}

/** 数据目录 pam.db 的 kv（登记过的中继 relay.self_url 等状态）。读法：sqlite3 命令行，没有就用 python3 自带的 sqlite3；都没有当没设 */
export function readKv(ctx, dataDir, key) {
  const db = nodePath.join(dataDir, 'pam.db')
  if (!existsSync(db)) return ''
  const sql = `SELECT value FROM kv WHERE key='${key.replace(/'/g, '')}'`
  let r = ctx.run(ctx.cmd('sqlite3'), ['-readonly', db, sql], { timeout: 10000 })
  if (r.code === 0) return r.stdout.trim()
  const py = `import sqlite3,sys\nc=sqlite3.connect('file:'+sys.argv[1]+'?mode=ro',uri=True)\nr=c.execute("SELECT value FROM kv WHERE key=?",(sys.argv[2],)).fetchone()\nprint(r[0] if r and r[0] else '')`
  for (const p of [ctx.cmd('python3'), ctx.cmd('python')]) {
    r = ctx.run(p, ['-c', py, db, key], { timeout: 10000 })
    if (r.code === 0) return r.stdout.trim()
  }
  return ''
}

/** <数据目录>/familiar.env 里写着的变量（.env 格式：KEY=值，# 开头是注释，同名取最后一行）；没有文件 = 空 */
export function readFamiliarEnv(dataDir) {
  const out = {}
  const f = nodePath.join(dataDir, 'familiar.env')
  if (!dataDir || !existsSync(f)) return out
  for (const raw of readFileSync(f, 'utf8').split(/\r?\n/)) {
    const m = raw.match(/^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$/)
    if (m && !raw.trim().startsWith('#')) out[m[1]] = m[2].trim().replace(/^(["'])(.*)\1$/, '$2')
  }
  return out
}

/** 改写 <数据目录>/familiar.env：给了值的 KEY 写成 `KEY=值`（生效的那行原地改，没有就追加），其他行原样；文件权限 0600 */
export function upsertFamiliarEnv(dataDir, values) {
  const f = nodePath.join(dataDir, 'familiar.env')
  const lines = existsSync(f) ? readFileSync(f, 'utf8').split(/\r?\n/) : []
  while (lines.length && lines[lines.length - 1] === '') lines.pop()
  for (const [k, v] of Object.entries(values)) {
    const i = lines.findIndex((l) => !l.trim().startsWith('#') && new RegExp(`^\\s*(export\\s+)?${k}\\s*=`).test(l))
    if (i >= 0) lines[i] = `${k}=${v}`; else lines.push(`${k}=${v}`)
  }
  mkdirSync(dataDir, { recursive: true, mode: 0o700 })
  writeFileSync(f, lines.join('\n') + '\n', { mode: 0o600 })
  chmodSync(f, 0o600)
}

/** 返回 { url, source }；source ∈ flag / registered / config / file / default（registered = 数据目录里记着登记过的中继；file = familiar.env 的 PAM_RELAY_URL） */
export function resolveRelayUrl(ctx, manifest, dataDir = '', flag = '') {
  const clean = (u) => String(u || '').trim().replace(/\/+$/, '')
  if (clean(flag)) return { url: clean(flag), source: 'flag' }
  if (dataDir) {
    const kv = clean(readKv(ctx, dataDir, 'relay.self_url'))
    if (kv) return { url: kv, source: 'registered' }
    const gw = readGatewayConfig(dataDir)
    if (clean(gw.relay_url)) return { url: clean(gw.relay_url), source: 'config' }
    const file = clean(readFamiliarEnv(dataDir).PAM_RELAY_URL)
    if (file) return { url: file, source: 'file' }
  }
  return { url: clean(manifest.relay_default), source: 'default' }
}

const B32 = 'abcdefghijklmnopqrstuvwxyz234567'
export function base32(buf) {
  let bits = 0, val = 0, out = ''
  for (const b of buf) {
    val = (val << 8) | b
    bits += 8
    while (bits >= 5) { out += B32[(val >>> (bits - 5)) & 31]; bits -= 5 }
  }
  if (bits > 0) out += B32[(val << (5 - bits)) & 31]
  return out
}

/** 数据目录里 keys/noise.key（32 字节 X25519 私钥）→ host_id；没有或坏了返回 '' */
export function hostIdFromDataDir(dataDir) {
  const f = nodePath.join(dataDir, 'keys', 'noise.key')
  if (!existsSync(f)) return ''
  try {
    const raw = readFileSync(f)
    if (raw.length !== 32) return ''
    const pkcs8 = Buffer.concat([Buffer.from('302e020100300506032b656e04220420', 'hex'), raw])
    const pub = createPublicKey(createPrivateKey({ key: pkcs8, format: 'der', type: 'pkcs8' })).export({ format: 'der', type: 'spki' }).subarray(-32)
    return base32(createHash('sha256').update(pub).digest().subarray(0, 10))
  } catch { return '' }
}
