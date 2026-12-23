import { shareInvite } from './share-code'
import { app, safeStorage } from 'electron'
import { randomBytes } from 'crypto'
import { existsSync, rmSync, writeFileSync, mkdirSync } from 'fs'
import * as path from 'path'
import { readPrivateJson, writePrivateJson } from './private-json'
import { Codec, StoredSession, clearSessionFiles, readSession, readShareRecord, writeSession } from './session-store'
import { CustomEntry, readCustomEntry, writeCustomEntry } from './custom-entry'

export type { StoredSession } from './session-store'

const codec: Codec = {
  available: () => safeStorage.isEncryptionAvailable(),
  encrypt: (text) => safeStorage.encryptString(text),
  decrypt: (data) => safeStorage.decryptString(data),
}

const dataPath = (name: string) => path.join(app.getPath('userData'), name)
const SESSION = 'session.json'
const NODE = 'node.json'
const ENTRY = 'entry.json'
const CUSTOM_ENTRY = 'custom-entry.json'
const MORNING_FLAG = 'morning_opt_in_done'
const FIRST_RUN_FLAG = 'first_run'
const LOGIN_ITEM_FLAG = 'login_item_set'
const KEEPER_LOGIN_FLAG = 'core_keeper_login_set'

export function loadSession(): StoredSession | null {
  try {
    return readSession(dataPath(SESSION), codec)
  } catch (err) {
    console.error('Failed to load session:', err)
    return null
  }
}

export function saveSession(session: StoredSession): boolean {
  try {
    writeSession(dataPath(SESSION), session, codec)
    return true
  } catch (err) {
    console.error('Failed to save session:', err)
    return false
  }
}

export function clearSession(): void {
  try {
    clearSessionFiles(dataPath(SESSION))
  } catch (err) {
    console.error('Failed to clear session:', err)
  }
}

/** 本机节点号的前缀：装的是 Windows 包就是 win-，Linux 包就是 linux-（同一台机器装两个包时两个号互不相干） */
export const nodePrefix = (platform: NodeJS.Platform = process.platform): string => (platform === 'linux' ? 'linux' : 'win')

/** 本机节点号：首次生成后固定，重新配置也保留（同 macOS clearForReconfigure 保留 node_id） */
export function loadNodeId(): string {
  const file = dataPath(NODE)
  const saved = readPrivateJson(file, (raw) => {
    const id = (raw as { node_id?: unknown } | null)?.node_id
    return typeof id === 'string' && id ? id : undefined
  })
  if (saved) return saved
  const id = `${nodePrefix()}-${randomBytes(6).toString('hex')}`
  try {
    writePrivateJson(file, { node_id: id })
  } catch (err) {
    console.error('Failed to save node id:', err)
  }
  return id
}

/** 用户在首次打开分流页选定的入口（窗口加载的地址） */
export function loadEntry(): string | null {
  return readPrivateJson(dataPath(ENTRY), (raw) => {
    const url = (raw as { url?: unknown } | null)?.url
    return typeof url === 'string' && url ? url : undefined
  }) ?? null
}

/** 写入口：失败（磁盘满 / 权限）返回 false —— 切入口失败时本机核不许退休（entry-switch.ts） */
export function saveEntry(url: string): boolean {
  try {
    writePrivateJson(dataPath(ENTRY), { url })
    return true
  } catch (err) {
    console.error('Failed to save entry:', err)
    return false
  }
}

/** 设置 › 用我自己的机器配好的自选入口（custom-entry.ts） */
export function loadCustomEntry(): CustomEntry | null {
  return readCustomEntry(dataPath(CUSTOM_ENTRY))
}

export function saveCustomEntry(entry: unknown): boolean {
  try {
    return writeCustomEntry(dataPath(CUSTOM_ENTRY), entry)
  } catch (err) {
    console.error('Failed to save custom entry:', err)
    return false
  }
}

export function clearEntry(): void {
  rmSync(dataPath(ENTRY), { force: true })
  rmSync(`${dataPath(ENTRY)}.bak`, { force: true })
}

/** 回滚写入会把失败的值轮换到 .bak，不能让下次读取再把它救回来。 */
export function restoreSession(before: StoredSession | null): void {
  if (!before) return clearSessionFiles(dataPath(SESSION))
  writeSession(dataPath(SESSION), before, codec)
  rmSync(dataPath(SESSION) + '.bak', { force: true })
}

export function discardSwitchBackups(wroteCustom: boolean): void {
  rmSync(dataPath(ENTRY) + '.bak', { force: true })
  if (wroteCustom) rmSync(dataPath(CUSTOM_ENTRY) + '.bak', { force: true })
}

/** 开机自启只在第一次运行时登记一次（之后用户在系统里关了就不再打开） */
export function loginItemDone(): boolean {
  return existsSync(dataPath(LOGIN_ITEM_FLAG))
}

export function setLoginItemDone(): void {
  setFlag(LOGIN_ITEM_FLAG)
}

/** 本机核看护的登录自启同样只登记一次（core-keeper.ts） */
export function keeperLoginDone(): boolean {
  return existsSync(dataPath(KEEPER_LOGIN_FLAG))
}

export function setKeeperLoginDone(): void {
  setFlag(KEEPER_LOGIN_FLAG)
}

function setFlag(name: string): void {
  try {
    mkdirSync(app.getPath('userData'), { recursive: true })
    writeFileSync(dataPath(name), '1', 'utf-8')
  } catch (err) {
    console.error(`Failed to set ${name}:`, err)
  }
}

export function morningOptInDone(): boolean {
  return existsSync(dataPath(MORNING_FLAG))
}

export function setMorningOptInDone(): boolean {
  try {
    mkdirSync(app.getPath('userData'), { recursive: true })
    writeFileSync(dataPath(MORNING_FLAG), '1', 'utf-8')
    return true
  } catch (err) {
    console.error('Failed to set morning flag:', err)
    return false
  }
}

/** 「重新配置本设备」：删会话（含 .bak）、入口、晨间标记、首启标记，保留 node_id；撤销退休标记，保留存档 */
export function clearLocalForReconfigure(coreHome: string): { ok: boolean; error?: string } {
  try {
    clearSessionFiles(dataPath(SESSION))
    clearEntry()
    writeCustomEntry(dataPath(CUSTOM_ENTRY), null)
    rmSync(path.join(coreHome, 'retired.json'), { force: true })
    pendingJoinLink = null
    rmSync(dataPath(MORNING_FLAG), { force: true })
    rmSync(dataPath(FIRST_RUN_FLAG), { force: true })
    return { ok: true }
  } catch (err) {
    return { ok: false, error: String(err) }
  }
}

/** 待接收的共享口令沿用会话的加密存储；完成首次配置后也不会因页面换域丢失。 */
export function loadPendingShare(): string | null {
  const saved = readShareRecord(dataPath('pending-share.json'), codec)
  return shareInvite(saved?.code)
}
export function savePendingShare(text: unknown): string | null {
  const code = shareInvite(text)
  if (code) writeSession(dataPath('pending-share.json'), { base: '', code }, codec)
  return code
}
export function clearPendingShare(): void { clearSessionFiles(dataPath('pending-share.json')) }

/** 已处理过的算力口令（最多 50 条、最新在前；macOS 的 Store.handledShareCodes 同一语义）。
 *  用户点过「不用这条算力」/ 确认框显示过 / Core 说已经加过，页面就经桥 `share.pending.clear {handled}` 记到这里。
 *  为什么要壳记：装完本机核入口变成 127.0.0.1:<端口>，与分流页 app://familiar 不同源，web 自己那份清单读不到，
 *  剪贴板里那条码还留着的话「接受算力分享」会再弹一次。规则本身在 share-pending.ts（纯函数、有单测）。 */
const HANDLED_SHARE = 'handled-share.json'
export function loadHandledShares(): string[] {
  const saved = readShareRecord(dataPath(HANDLED_SHARE), codec)
  const codes = (saved as { codes?: unknown } | null)?.codes
  return Array.isArray(codes) ? codes.filter((x): x is string => typeof x === 'string') : []
}
export function saveHandledShares(list: string[]): void {
  writeSession(dataPath(HANDLED_SHARE), { base: '', codes: list }, codec)
}
/** share-pending.ts 要的存储口子：已处理清单的读写（bridge 把它们接起来） */
export const handledShareStore = { load: loadHandledShares, save: saveHandledShares }

// 加入链接只在这次启动期间暂存，成功登录后不再进入首次页。
let pendingJoinLink: string | null = null
export const loadPendingJoin = () => pendingJoinLink
export function savePendingJoin(link: string): void { pendingJoinLink = link }
