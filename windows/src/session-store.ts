// 会话文件的读写：令牌先经 codec（主进程里是 safeStorage / DPAPI）加密，再由 private-json 原子替换、0600。删除当前绑定即退出，绝不从旧备份复活。
// 不依赖 Electron，测试里换假 codec。
import { entryUrl } from './entry'
import { rmSync } from 'node:fs'
import { readPrivateJson, writePrivateJson } from './private-json'
import { isRelayUrl } from './entry'
import { sameLoopbackOrigin } from './transport/route'
import { validCoreUrl } from './custom-entry'

/** 页面 session.save 发来的整份会话（web lib/bridge.ts StoredSession），壳不挑字段原样存 */
export type StoredSession = Record<string, unknown> & { base: string }

export interface Codec {
  available(): boolean
  encrypt(text: string): Buffer
  decrypt(data: Buffer): string
}

type Envelope =
  | { v: 1; enc: 'safeStorage'; data: string }
  | { v: 1; enc: 'none'; session: StoredSession }

function isRecord(x: unknown): x is StoredSession {
  return !!x && typeof x === 'object' && !Array.isArray(x) && typeof (x as { base?: unknown }).base === 'string'
}

export interface LocalInstallation { installed: boolean; url: string; readonly hostId: string }
const nonempty = (value: unknown): value is string => typeof value === 'string' && !!value.trim()

/** 运行中的服务可以暂时离线。这里只检查恢复绑定必需的本地事实，不发任何网络请求。
 *  原生传输壳（transport_protocol=1）的会话由原生刷新令牌持有，页面拿到的是不含 refresh_token 的 NativeSession；
 *  这类记录允许 refresh_token 缺失，其余旧页面会话仍要求 refresh_token 非空。 */
export function isStoredSession(x: unknown, local?: LocalInstallation): x is StoredSession {
  if (!isRecord(x) || !validCoreUrl(x.base) || !nonempty(x.access_token) || !nonempty(x.node_id)) return false
  const nativeSession = x.transport_protocol === 1
  if (!nativeSession && !nonempty(x.refresh_token)) return false
  if (nativeSession && x.refresh_token !== undefined && x.refresh_token !== '' && !nonempty(x.refresh_token)) return false
  if (local && sameLoopbackOrigin(x.base, local.url)) {
    if (!local.installed) return false
    // 同端口不代表还是同一台主机。已知身份的绑定不能拿去唤起被替换或残缺的本机数据目录。
    if (nonempty(x.host_id) && (local.hostId ?? '').toLowerCase() !== x.host_id.toLowerCase()) return false
  }
  if (isRelayUrl(x.base) && (!nonempty(x.core_pub) || !nonempty(x.host_id) || new URL(x.base).pathname.split('/')[2] !== x.host_id)) return false
  if (x.roster != null && (!Array.isArray(x.roster) || x.roster.some((r) => !validCoreUrl(r?.url)))) return false
  return true
}

const TOKEN_FIELDS = ['access_token', 'refresh_token', 'token', 'access', 'refresh'] as const

/** 磁盘上可读的会话（兼容旧壳 token/access/refresh 字段，缺令牌的残缺记录不算）。
 *  登录绑定是否为当前有效会话仍由 isStoredSession 判定；这里只负责解码时别把合法旧记录当坏的扔掉。 */
export function isReadableSession(x: unknown): x is StoredSession {
  if (!isRecord(x)) return false
  if (x.base === '' && typeof x.secret === 'string' && x.secret) return true
  if (!entryUrl(x.base)) return false
  return TOKEN_FIELDS.some((key) => nonempty(x[key]))
}

function decode(raw: unknown, codec: Codec, accept: (value: unknown) => value is StoredSession): { session: StoredSession; plain: boolean } | undefined {
  if (!raw || typeof raw !== 'object') return undefined
  const r = raw as Record<string, unknown>
  if (r.enc === 'safeStorage') {
    if (typeof r.data !== 'string' || !codec.available()) return undefined
    try {
      const s: unknown = JSON.parse(codec.decrypt(Buffer.from(r.data, 'base64')))
      return accept(s) ? { session: s, plain: false } : undefined
    } catch {
      return undefined
    }
  }
  if (r.enc === 'none') return accept(r.session) ? { session: r.session, plain: true } : undefined
  // 旧版壳直接 writeFileSync 的明文会话
  return accept(raw) ? { session: raw, plain: true } : undefined
}

export function writeSession(path: string, session: StoredSession, codec: Codec): void {
  const body: Envelope = codec.available()
    ? { v: 1, enc: 'safeStorage', data: codec.encrypt(JSON.stringify(session)).toString('base64') }
    : { v: 1, enc: 'none', session }
  writePrivateJson(path, body, false)
}

/** 只读当前记录。旧明文能加密时原地升级，不再轮换出一份旧会话。 */
export function readSession(path: string, codec: Codec): StoredSession | null {
  return readEncryptedRecord(path, codec, isReadableSession)
}

// 分享口令和已处理清单沿用同一密文格式，但不是登录会话。
export function readShareRecord(path: string, codec: Codec): StoredSession | null {
  return readEncryptedRecord(path, codec, (x): x is StoredSession => (x as StoredSession | null)?.base === '')
}

function readEncryptedRecord(path: string, codec: Codec, accept: (value: unknown) => value is StoredSession): StoredSession | null {
  const got = readPrivateJson(path, (raw) => decode(raw, codec, accept), false)
  if (!got) return null
  if (got.plain && codec.available()) {
    try {
      writeSession(path, got.session, codec)
      rmSync(`${path}.bak`, { force: true })
    } catch {
      // 改写失败下次启动再试，这次照样能用
    }
  }
  return got.session
}

export function clearSessionFiles(path: string): void {
  rmSync(path, { force: true })
  rmSync(`${path}.bak`, { force: true })
}

/** 设备长期凭据（device_secret）与 session 同一份加密存储格式（0600、原子替换）。 */
export function writeDeviceSecret(path: string, secret: string, codec: Codec): void {
  writeSession(path, { base: '', node_id: '', access_token: '', secret }, codec)
}

export function readDeviceSecret(path: string, codec: Codec): string | null {
  const saved = readSession(path, codec) as { secret?: unknown } | null
  return typeof saved?.secret === 'string' && saved.secret ? saved.secret : null
}

export function clearDeviceSecretFile(path: string): void {
  clearSessionFiles(path)
}
