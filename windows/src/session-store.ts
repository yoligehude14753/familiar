// 会话文件的读写：令牌先经 codec（主进程里是 safeStorage / DPAPI）加密，再由 private-json 原子写、留 .bak、0600。
// 不依赖 Electron，测试里换假 codec。
import { entryUrl } from './entry'
import { rmSync } from 'node:fs'
import { readPrivateJson, writePrivateJson } from './private-json'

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

export function isStoredSession(x: unknown): x is StoredSession {
  if (!x || typeof x !== 'object' || Array.isArray(x)) return false
  const record = x as Record<string, unknown>
  return !!entryUrl(record.base) && ['access_token', 'refresh_token', 'token', 'access', 'refresh'].some((key) => {
    const value = record[key]
    return typeof value === 'string' && !!value.trim()
  })
}

function decode(raw: unknown, codec: Codec, accept: typeof isStoredSession): { session: StoredSession; plain: boolean } | undefined {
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
  writePrivateJson(path, body)
}

/** 读当前文件，坏了回退 .bak；读到明文且能加密时就地改写成密文，并删掉留着明文的 .bak */
export function readSession(path: string, codec: Codec): StoredSession | null {
  return readEncryptedRecord(path, codec, isStoredSession)
}

// 分享口令和已处理清单沿用同一密文格式，但不是登录会话。
export function readShareRecord(path: string, codec: Codec): StoredSession | null {
  return readEncryptedRecord(path, codec, (x): x is StoredSession => (x as StoredSession | null)?.base === '')
}

function readEncryptedRecord(path: string, codec: Codec, accept: typeof isStoredSession): StoredSession | null {
  const got = readPrivateJson(path, (raw) => decode(raw, codec, accept))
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
