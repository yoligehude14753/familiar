// 只记录本机用户已确认的「主机、账号」组合，权限档位仍由 Core 决定。
// 由原生桥传入当前会话和 userData 下的文件，主进程同步落盘后才答复。
// 依赖 Node 和 private-json，运行 windows/test/bridge.test.mjs 验证。
import { createHash } from 'node:crypto'
import { readPrivateJson, writePrivateJson } from './private-json'
import type { StoredSession } from './session-store'

export function execModeConfirmation(path: string, session: StoredSession | null, key: unknown, save: boolean) {
  const host_id = session?.host_id, owner_id = session?.owner_id
  if (typeof host_id !== 'string' || !host_id.trim() || typeof owner_id !== 'string' || !owner_id.trim() ||
      key !== 'pam.execMode.full.' + JSON.stringify([host_id, owner_id])) {
    return { ok: false, error: 'invalid_scope' }
  }
  const digest = createHash('sha256').update(key).digest('hex')
  const scopes = readPrivateJson(path, raw => Array.isArray(raw) && raw.every(x =>
    typeof x === 'string' && /^[0-9a-f]{64}$/.test(x)) ? raw : undefined) ?? []
  const confirmed = scopes.includes(digest)
  if (!save) return { ok: true, confirmed }
  try {
    if (!confirmed) writePrivateJson(path, [...scopes, digest])
    return { ok: true }
  } catch {
    return { ok: false, error: 'write_failed' }
  }
}
