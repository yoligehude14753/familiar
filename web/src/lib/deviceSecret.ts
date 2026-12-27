// 干什么：这台设备的"长期凭据"（Core 登录成功时发的 pds_…）存在哪、怎么用（docs/design/device-secret.md）。
// 为什么要有：令牌一存不住（清缓存 / 无痕 / iOS 的站点数据清理），Core 就把这部手机当新设备，要另一台设备批准；
// 而"同一台手机不该重新配"是产品口径。凭据换令牌不需要口令、不需要别的设备。
//
// 三处冗余，按活得久的顺序试：
//   1. HttpOnly cookie `pam_device` —— 页面读不到，由 Core 种；清"缓存"通常不动它（iOS 的 7 天清理只管脚本可写存储）
//   2. localStorage —— 同步、最先被清
//   3. IndexedDB —— 比 localStorage 晚被清，用来在 localStorage 丢掉时把它补回来
//
// 怎么跑：web/test/run_all.sh deviceSecret
// 需要：浏览器（无 IndexedDB 时降级成只有 localStorage，不报错）。
const LS_KEY = 'pam.device_secret'
const RESET_KEY = 'pam.first_open_after_reset'
const bundled = () => typeof location !== 'undefined' && location.protocol === 'app:'
/** Contract v1: in native transport mode the native shell is the single owner of refresh tokens and device secrets. */
const nativeOwned = () => {
  try {
    const t = (globalThis as any).window?.__PAM_NATIVE__?.transport
    return !!t && t.protocol === 1 && t.mode === 'native'
  } catch { return false }
}
let generation = 0
const IDB_NAME = 'pam'
const IDB_STORE = 'kv'

function idb(): Promise<IDBDatabase | null> {
  return new Promise((res) => {
    try {
      if (typeof indexedDB === 'undefined') return res(null)
      const r = indexedDB.open(IDB_NAME, 1)
      r.onupgradeneeded = () => { if (!r.result.objectStoreNames.contains(IDB_STORE)) r.result.createObjectStore(IDB_STORE) }
      r.onsuccess = () => res(r.result)
      r.onerror = () => res(null)
    } catch { res(null) }
  })
}

async function idbGet(key: string): Promise<string | null> {
  const db = await idb()
  if (!db) return null
  return new Promise((res) => {
    try {
      const tx = db.transaction(IDB_STORE, 'readonly').objectStore(IDB_STORE).get(key)
      tx.onsuccess = () => res(typeof tx.result === 'string' ? tx.result : null)
      tx.onerror = () => res(null)
    } catch { res(null) } finally { db.close() }
  })
}

async function idbSet(key: string, value: string | null): Promise<void> {
  const db = await idb()
  if (!db) return
  try {
    await new Promise<void>((done) => {
      const tx = db.transaction(IDB_STORE, 'readwrite')
      tx.oncomplete = tx.onabort = () => done()
      const os = tx.objectStore(IDB_STORE)
      if (value) os.put(value, key); else os.delete(key)
    })
  } catch { /* 存储受限时仍可使用同步存储 */ } finally { db.close() }
}

/** 同步能拿到的那份（localStorage）；IndexedDB 那份用 loadDeviceSecret 异步补 */
export function syncDeviceSecret(): string | null {
  if (bundled() || nativeOwned() || browserResetPending()) return null
  try { return localStorage.getItem(LS_KEY) } catch { return null }
}

/** 存凭据：localStorage 同步写，IndexedDB 异步兜底。返回是否至少写进了一处 */
export function saveDeviceSecret(secret: string | undefined | null): boolean {
  if (!secret || bundled() || nativeOwned()) return false
  let ok = false
  try { localStorage.setItem(LS_KEY, secret); ok = true } catch { /* 配额满 / 无痕 */ }
  void idbSet('device_secret', secret)
  return ok
}

export function clearDeviceSecret(): Promise<void> {
  generation++
  try { localStorage.removeItem(LS_KEY) } catch { /* 存储不可用 */ }
  return idbSet('device_secret', null)
}
export const nativeOwnsDeviceSecret = nativeOwned

// HttpOnly 的 pam_device 只能由 Core 改写。用户明确重置后，重新加入前不再尝试自动登录。
export function browserResetPending(): boolean {
  try { return localStorage.getItem(RESET_KEY) === '1' } catch { return false }
}

export function resetBrowserLogin(): Promise<void> {
  try { localStorage.setItem(RESET_KEY, '1') } catch { /* 仍清除设备凭据 */ }
  return clearDeviceSecret()
}

export function finishBrowserSetup(): void {
  try { localStorage.removeItem(RESET_KEY) } catch { /* 存储不可用 */ }
}

// app: 上不同主机共享同一个页面源。凭据归原生会话所有，升级后也清掉旧版写入的副本。
if (bundled()) {
  try { localStorage.removeItem('pam.session') } catch { /* 存储不可用 */ }
  void clearDeviceSecret()
}

/** 启动时用：localStorage 没有就去 IndexedDB 捞，捞到顺手写回 localStorage（下次同步就能拿到） */
export async function loadDeviceSecret(): Promise<string | null> {
  if (bundled() || nativeOwned() || browserResetPending()) return null
  const ls = syncDeviceSecret()
  if (ls) return ls
  const before = generation
  const v = await idbGet('device_secret')
  if (before !== generation || browserResetPending()) return null
  if (v) { try { localStorage.setItem(LS_KEY, v) } catch { /* ignore */ } }
  return v
}
