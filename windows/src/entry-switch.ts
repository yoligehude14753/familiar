// 加入 / 换一台 Familiar 之后的入口切换（src/entry-switch.ts）：先切成功，再退休本机核；失败整体回滚。
//
// 顺序是硬要求：先把入口切成功（entry.json + custom-entry 写完、新入口真的加载出来），再退休本机核。
// 切不成就整体回滚（入口原样、自选入口原样、本机核不动），留一个可重试的失败结果给 main.ts 弹提示。
// 中继远端（session.base 是 <relay>/h/<host_id>）：中继只转 Noise WS，没有可加载的网页 ——
//   custom-entry 照常记中继（供 CoreClient / 设置页用），entry.json 写包内分流页 FIRST_OPEN_URL，
//   窗口重新加载包内前端（即便 before 已经是 FIRST_OPEN_URL / null 也要 load，让 preload 重新注入 firstOpen:false + 新 session 并清掉 #join= hash）。
// 纯逻辑 + 注入的读写 / 导航 / 退休，测试直接调。
import { FIRST_OPEN_URL, entryUrl, isRelayUrl } from './entry'
import { isStoredSession, type StoredSession } from './session-store'
import { coreBaseKey } from './transport/route'

export interface SwitchDeps {
  restoreSession?(): void
  clearEntry?(): void
  discardSwitchBackups?(wroteCustom: boolean): void
  stop?(): void
  timeoutMs?: number
  /** 当前入口（entry.json） */
  entry(): string | null
  /** 当前自选入口（custom-entry.json）；回滚时原样写回 */
  customEntry(): unknown
  /** 写 entry.json；失败（磁盘满 / 权限）返回 false，不抛 */
  saveEntry(url: string): boolean
  /** 写 custom-entry（custom-entry.ts 的形状）；失败返回 false */
  saveCustomEntry(entry: unknown): boolean
  /** 让窗口加载 url：真的站上去了才 resolve true（main.ts 的 load） */
  load(url: string): Promise<boolean>
  /** 退休本机核（LocalCore.retireIfOther），返回是否真的退休了 */
  retire(hostId: string): Promise<unknown>
  log(message: string, ...rest: unknown[]): void
}

export type SwitchOutcome =
  /** switched：入口被改成了 url（已经在那台 Familiar 上时 false）；retired：本机核真的退休了 */
  | { ok: true; url?: string; switched?: boolean; retired?: boolean }
  /** no_base：会话里没有可用地址；write：入口写不进去；load：远端页面没加载出来（两种都整体回滚、本机核不退休） */
  | { ok: false; reason: 'no_base' | 'write' | 'load'; url?: string }
  /** Wave5 兼容路径：会话不完整时只拒绝重载，不写入口。 */
  | { ok: false; reason: 'invalid_session' }

/** 自选入口的形状（custom-entry.ts cleanCustomEntry）：host_id / core_pub 有就带上，设置页据此认「用我自己的机器」 */
export function customEntryFor(url: string, session: StoredSession, now: number = Date.now()): Record<string, unknown> {
  const out: Record<string, unknown> = { url }
  if (typeof session.host_id === 'string' && session.host_id) out.host_id = session.host_id
  if (typeof session.core_pub === 'string' && session.core_pub) out.core_pub = session.core_pub
  out.saved_at = now
  return out
}

/** 退休本机核：失败只记日志（会话已经切好，连接是好的），不影响切换结果 */
async function retire(deps: SwitchDeps, hostId: string): Promise<boolean> {
  if (!hostId) return false
  try {
    return !!(await deps.retire(hostId))
  } catch (err) {
    deps.log('join: 退休本机核失败（连接不受影响）', err)
    return false
  }
}

/** 先结算超时，再 stop，避免同步触发的 ERR_ABORTED 抢走超时结果。 */
export async function boundedLoad(start: () => Promise<boolean>, stop?: () => void, ms = 12_000): Promise<boolean> {
  let timer: ReturnType<typeof setTimeout> | undefined
  const deadline = new Promise<boolean>((resolve) => {
    timer = setTimeout(() => {
      resolve(false)
      try { stop?.() } catch (err) { console.error('停止导航失败', err) }
    }, ms)
  })
  try { return await Promise.race([start(), deadline]) }
  finally { clearTimeout(timer) }
}

/** session.save 和 firstopen.done 共用同一把锁。失败先恢复磁盘，再让包内页读取恢复后的会话。 */
export class JoinSwitch {
  active: Promise<SwitchOutcome> | null = null

  run(session: StoredSession, deps: SwitchDeps): Promise<SwitchOutcome> {
    if (this.active) return this.active
    this.active = new Promise<void>((resolve) => setImmediate(resolve)).then(async () => {
      const outcome = await switchToJoinedCore(session, deps)
      if (!outcome.ok) await boundedLoad(() => deps.load(FIRST_OPEN_URL), deps.stop, deps.timeoutMs)
      return outcome
    }).finally(() => { this.active = null })
    return this.active
  }
}

/** 会话存下来之后把入口切到会话那台 Familiar 上：先切成功，再退休本机核 */
export async function switchToJoinedCore(
  session: StoredSession | null | undefined,
  deps: SwitchDeps,
  reload?: boolean,
): Promise<SwitchOutcome> {
  // 兼容 bundled-only 模式（Wave5）：只重载包内页面，不写磁盘入口、不参与退休本机核。
  if (reload !== undefined || typeof deps.entry !== 'function' || typeof deps.saveEntry !== 'function' || typeof deps.saveCustomEntry !== 'function') {
    if (!isStoredSession(session)) return { ok: false, reason: 'invalid_session' }
    if (reload === false) return { ok: true }
    try {
      if (!await deps.load(FIRST_OPEN_URL)) return { ok: false, reason: 'load' }
    } catch (err) {
      deps.log('join: 加载包内页面失败', err)
      return { ok: false, reason: 'load' }
    }
    return { ok: true }
  }
  let committed = false
  try {
    const result = await switchEntry(session, deps)
    committed = result.ok
    return result
  } finally {
    if (!committed) deps.restoreSession?.()
  }
}

async function switchEntry(session: StoredSession | null | undefined, deps: SwitchDeps): Promise<SwitchOutcome> {
  const target = entryUrl(session?.base)
  if (!session || !target) {
    deps.log('join: 会话里没有可用的入口地址，入口不动、本机核不退休')
    return { ok: false, reason: 'no_base' }
  }
  const relay = isRelayUrl(target)
  /** 真正写进 entry.json、并让窗口加载的地址：中继远端落包内分流页（绝不把中继 URL 写进 entry.json / 交给 loadURL） */
  const entryTarget = relay ? FIRST_OPEN_URL : target
  const hostId = typeof session.host_id === 'string' ? session.host_id : ''
  const before = deps.entry()
  const beforeCustom = deps.customEntry()
  // 已经站在这台 Familiar 上（刷新令牌 / 同一条加入链接又来一次）：不切，但绑定已经换了，本机核照样要退休。
  // 中继不走这条捷径：before 即使已经是 FIRST_OPEN_URL / null（或旧脏数据里的中继地址），也必须重新 load 包内前端。
  if (!relay && coreBaseKey(entryUrl(before) ?? '') === coreBaseKey(target)) {
    return { ok: true, url: target, switched: false, retired: await retire(deps, hostId) }
  }

  let wroteEntry = false, wroteCustom = false, loaded = false
  try {
    wroteEntry = deps.saveEntry(entryTarget)
    if (!wroteEntry) {
      deps.log('join: entry.json 写不进去，本机核不退休')
      return { ok: false, reason: 'write', url: entryTarget }
    }
    wroteCustom = deps.saveCustomEntry(customEntryFor(target, session))
    if (!wroteCustom) {
      deps.log('join: custom-entry 写不进去，本机核不退休')
      return { ok: false, reason: 'write', url: entryTarget }
    }
    try {
      loaded = await boundedLoad(() => deps.load(entryTarget), deps.stop, deps.timeoutMs)
    } catch (err) {
      deps.log('join: 加载新入口抛错', err)
    }
    if (!loaded) return { ok: false, reason: 'load', url: entryTarget }
  } finally {
    if (wroteEntry && !loaded) {
      let restored = true
      if (before === null && deps.clearEntry) deps.clearEntry()
      else restored = deps.saveEntry(before ?? FIRST_OPEN_URL)
      const customRestored = !wroteCustom || deps.saveCustomEntry(beforeCustom ?? null)
      if (restored && customRestored) deps.discardSwitchBackups?.(wroteCustom)
      deps.log(restored && customRestored ? 'join: 入口已回滚，本机核不退休' : 'join: 入口回滚写入失败')
    }
  }

  // 切成功了才退休本机核
  return { ok: true, url: entryTarget, switched: true, retired: await retire(deps, hostId) }
}

/** 切入口失败、回滚之后给用户的提示（main.ts 弹框：重试 = 再走一次同一条切换） */
export function switchFailedText(locale: string | undefined): { message: string; detail: string; retry: string; later: string } {
  return /^en/i.test(locale ?? '')
    ? {
      message: 'Could not switch to the Familiar you just joined',
      detail: 'Try again or choose another Agent Computer in Settings.',
      retry: 'Try again',
      later: 'Later',
    }
    : {
      message: '没能切到刚加入的 Familiar',
      detail: '请重试，或在设置里选择其他 Agent Computer。',
      retry: '重试',
      later: '稍后',
    }
}
