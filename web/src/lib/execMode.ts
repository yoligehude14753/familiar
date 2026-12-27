// Agent 执行模式三挡（P16 双层权限的**下层**，跨路契约第 2 条）：只管「Agent 对本机文件读写与命令行 exec 的自主范围」，
// 严格小于**上层**「软件权限与安全底线」（各端 OS 能力开关 / 数据源开关 / credpaths 凭据隔离 / 对外发送与付款审批 / C1 外泄拦截）。
// 铁律：execution_mode = "full" 也绝不突破上层总闸——上层关掉的能力、凭据文件、对外动作审批、外泄拦截照常生效。
//
// 服务端（W02）：配置键 [permissions] execution_mode，枚举严格为 "read_only" | "workspace" | "full"（默认 workspace）；
// RPC 优先 permissions.execution_mode.get / permissions.execution_mode.set；退一步认 permissions.index 里的 execution_mode
// 与 permissions.set_execution_mode；状态变化 Core 发 permissions.updated。
// 老 Core 一样都没有（unknown_method）→ supported=false，界面上整块不出现（不画一个点了没用的假开关）。
import { useEffect, useSyncExternalStore } from 'react'
import type { EventFrame } from './types'
import type { CoreClient } from './client'
import { t } from './i18n'
import { userMessage } from './errors'
import { nativeCall, shellCan } from './bridge'

export type ExecMode = 'read_only' | 'workspace' | 'full'
/** 顺序 = 界面上的顺序 = 从紧到松；默认 workspace（工作区内修改） */
export const EXEC_MODES: readonly ExecMode[] = ['read_only', 'workspace', 'full']
export const DEFAULT_EXEC_MODE: ExecMode = 'workspace'

export const isExecMode = (v: unknown): v is ExecMode => typeof v === 'string' && (EXEC_MODES as readonly string[]).includes(v)

/** 挡位名（三端同口径：Web / Android / 壳） */
export const EXEC_MODE_LABEL: Record<ExecMode, string> = {
  read_only: t('仅查看'),
  workspace: t('工作区修改'),
  full: t('完全权限'),
}

/** 本机只记住确认过风险的账号和主机。权限本身仍由 Core 决定。 */
export function fullModeKey(c: CoreClient): string | null {
  const { host_id, owner_id } = c.session ?? {}
  return host_id && owner_id ? 'pam.execMode.full.' + JSON.stringify([host_id, owner_id]) : null
}

export async function fullModeConfirmed(key: string | null): Promise<boolean> {
  if (!key) return false
  if (shellCan('exec_mode_confirmation')) {
    const r = await nativeCall<{ ok: boolean; confirmed: boolean }>({ type: 'exec_mode.confirmation.get', key })
    return r?.ok === true && r.confirmed === true
  }
  try { return localStorage.getItem(key) === '1' } catch { return false }
}

async function saveFullModeConfirmation(key: string): Promise<boolean> {
  if (shellCan('exec_mode_confirmation')) {
    const r = await nativeCall<{ ok: boolean }>({ type: 'exec_mode.confirmation.save', key })
    return r?.ok === true
  }
  try { localStorage.setItem(key, '1'); return true } catch { return false }
}

type ModeState = {
  /** 现在这一挡；null = 还不知道（没问完 / 老 Core 没有这个能力） */
  mode: ExecMode | null
  /** Core 认不认这套接口：false 时界面整块不显示（老 Core） */
  supported: boolean
  /** 正在写；写入过程中按钮不再收点击（避免连点把挡位打到别的档） */
  saving: boolean
  /** 写失败的短提示（给人看的，不透出 Core 原文） */
  err: string
  /** read_only 那一挡的提示语（Core 的 read_only_message，逐字来自 permissions.execution_mode.get）：
   *  给聊天框旁的挡位条直接用，前端不再自己编一句、也不翻译。老 Core 没给就是空串。 */
  readOnly: string
  /** 这一次没读到（断线、超时、没有权限、回包形状不认）：**不是**「没有这个能力」。
   *  允许手动重试，下一次握手完成也会重新读取。 */
  failed: boolean
}

const INIT: ModeState = { mode: null, supported: true, saving: false, err: '', readOnly: '', failed: false }
/** 每个 Core 连接一份：挡位属于这台 Familiar 的配置，换 Core 就是另一份 */
const states = new WeakMap<CoreClient, ModeState>()
const subs = new Set<() => void>()
const get = (c: CoreClient) => states.get(c) ?? INIT
const put = (c: CoreClient, p: Partial<ModeState>) => { states.set(c, { ...get(c), ...p }); subs.forEach((f) => f()) }
const subscribe = (f: () => void) => { subs.add(f); return () => { subs.delete(f) } }

/** 老 Core / 模块关着：当「没有这个能力」，不提示（和 engineSetup.noEngineSetup 同一口径） */
const NO_CAP = new Set(['unknown_method', 'method_not_found', 'not_implemented', 'not_supported', 'module_disabled'])
const noCap = (e: unknown) => NO_CAP.has((e as { code?: string } | null)?.code ?? '')

/** 从各种可能的回包形状里抠出挡位：{execution_mode} / {mode} / {permissions:{execution_mode}} 都认，认不出返回 null */
export function modeOf(raw: unknown): ExecMode | null {
  if (isExecMode(raw)) return raw
  if (!raw || typeof raw !== 'object') return null
  const o = raw as Record<string, unknown>
  const p = o.permissions && typeof o.permissions === 'object' ? (o.permissions as Record<string, unknown>) : null
  for (const v of [o.execution_mode, o.mode, p?.execution_mode, p?.mode]) if (isExecMode(v)) return v
  return null
}

/** 回包里的 read_only_message（Core 自己写的那句「当前为仅可查看模式…」）：有就用，没有就不显示 */
export function readOnlyNoteOf(raw: unknown): string {
  if (!raw || typeof raw !== 'object') return ''
  const v = (raw as Record<string, unknown>).read_only_message
  return typeof v === 'string' ? v.trim() : ''
}

const pendingReads = new WeakMap<CoreClient, symbol>()
const READ_METHODS = ['permissions.execution_mode.get', 'permissions.index', 'permissions.list'] as const

/** 只在握手后读。断线期间可能换了主机或错过权限变化，旧连接的结果不再生效。 */
export async function loadExecMode(c: CoreClient): Promise<void> {
  if (c.info.state !== 'connected' && c.info.state !== 'local') return
  if (pendingReads.has(c)) return
  const id = Symbol()
  pendingReads.set(c, id)
  if (get(c).failed) put(c, { failed: false })
  try {
    let answered = false
    for (const method of READ_METHODS) {
      let raw: unknown
      try {
        raw = await c.request<unknown>(method, {})
      } catch (e) {
        if (pendingReads.get(c) !== id) return
        if (noCap(e)) continue
        put(c, { failed: true })
        return
      }
      if (pendingReads.get(c) !== id) return
      answered = true
      const mode = modeOf(raw)
      if (mode) {
        put(c, { mode, supported: true, failed: false, err: '', readOnly: readOnlyNoteOf(raw) })
        return
      }
    }
    // 只有三个接口都明确不支持时才隐藏入口。收到异常格式仍允许手动重试。
    put(c, answered ? { failed: true } : { mode: null, supported: false, failed: false })
  } finally {
    if (pendingReads.get(c) === id) pendingReads.delete(c)
  }
}

/** Manual retry discards a pending read so a stuck loading state can issue a fresh request. */
export async function retryExecMode(c: CoreClient): Promise<void> {
  pendingReads.delete(c)
  await loadExecMode(c)
}

/** 切挡位：先就地改（点了立刻是那一挡，不等往返），写失败再退回原来的挡位并把原因挂出来。
 *  写入 RPC 认 permissions.execution_mode.set，老一点的回 unknown_method 再试 permissions.set_execution_mode。 */
export async function setExecMode(c: CoreClient, next: ExecMode, confirmedKey?: string | null, onSaveFailure?: () => void): Promise<boolean> {
  const cur = get(c)
  if (cur.saving || !isExecMode(next)) return false
  if (cur.mode === next) return true
  const prev = cur.mode
  const key = fullModeKey(c)
  if (confirmedKey !== undefined && key !== confirmedKey) return false
  put(c, { mode: next, saving: true, err: '' })
  const write = async (method: string) => {
    const raw = await c.request<unknown>(method, { execution_mode: next })
    return { mode: modeOf(raw), note: readOnlyNoteOf(raw) }
  }
  try {
    let applied: ExecMode | null
    let note = ''
    try { const r = await write('permissions.execution_mode.set'); applied = r.mode; note = r.note } catch (e) {
      if (!noCap(e)) throw e
      if (fullModeKey(c) !== key) return false
      const r = await write('permissions.set_execution_mode'); applied = r.mode; note = r.note
    }
    if (fullModeKey(c) !== key) return false
    const ok = applied === next
    const remember = ok && next === 'full' && !!confirmedKey
    put(c, { mode: applied ?? prev, supported: true, saving: remember, failed: false,
      err: ok ? '' : t('权限切换失败，请重试'), ...(note ? { readOnly: note } : {}) })
    if (remember) {
      const saved = await saveFullModeConfirmation(confirmedKey)
      if (fullModeKey(c) !== key) return false
      // 写盘期间可能收到了别的设备发起的权限变更，不再覆盖档位。
      put(c, { saving: false })
      if (!saved) onSaveFailure?.()
    }
    return ok
  } catch (e) {
    if (fullModeKey(c) !== key) return false
    put(c, { mode: prev, saving: false, err: noCap(e) ? t('这个版本还改不了执行模式，先升级 Familiar') : userMessage(e) })
    return false
  } finally {
    if (fullModeKey(c) !== key) { put(c, INIT); void loadExecMode(c) }
  }
}

/** 只接受 Core 的权限变更通知，其他事件中的同名字段不改变当前档位。 */
export function applyExecModeEvent(c: CoreClient, e: EventFrame): void {
  if (e.event === '_disconnected') {
    pendingReads.delete(c)
    put(c, INIT)
    return
  }
  if (e.event === '_connected') { void loadExecMode(c); return }
  if (e.event !== 'permissions.updated') return
  const m = modeOf(e.payload)
  if (m) pendingReads.delete(c)
  const cur = get(c)
  if (m && (m !== cur.mode || !cur.supported || cur.failed)) put(c, { mode: m, supported: true, failed: false, err: '' })
}

/** 已连接时立即读，尚未握手时由 CoreClient 的 _connected 事件启动首读。 */
export function watchExecMode(c: CoreClient): () => void {
  const off = c.on((e) => applyExecModeEvent(c, e))
  const offState = c.onState((info) => {
    if (info.state === 'connected' || info.state === 'local') {
      const cur = get(c)
      if (cur.mode === null && !cur.failed) void loadExecMode(c)
    } else {
      pendingReads.delete(c)
    }
  })
  void loadExecMode(c)
  return () => { off(); offState() }
}

/** 聊天栏和设置页共用同一台 Core 的权限状态。 */
export function useExecMode(c: CoreClient | null | undefined): ModeState {
  const st = useSyncExternalStore(subscribe, () => (c ? get(c) : INIT))
  useEffect(() => { if (c) return watchExecMode(c) }, [c])
  return c ? st : INIT
}
