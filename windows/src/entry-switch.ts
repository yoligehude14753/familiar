// 加入链接接上远端 Core 之后，桌面壳的入口必须跟着会话走（beta28 L2-llmin 的 P0）。
//
// 以前只有「设置 › 用我自己的机器」那条路写自选入口（entry.custom.set → saveCustomEntry）：join 只写了 session.json
// （bridge session.save），entry.json 一直指着本机核；而 session.save 里同一行又直接 retireIfOther() 把本机核退休了。
// 结果：本机核按设计退休（retired.json → installed=false → startKeeper 不再执行），入口却还指着它的 18820 端口，
// 窗口下次启动永久停在「暂时连不上 Familiar，正在重试…」。
//
// 顺序是硬要求：先把入口切成功（entry.json + custom-entry 写完、新入口真的加载出来），再退休本机核。
// 切不成就整体回滚（入口原样、自选入口原样、本机核不动），留一个可重试的失败结果给 main.ts 弹提示。
// 中继远端（session.base 是 <relay>/h/<host_id>）：中继只转 Noise WS，没有可加载的网页 ——
//   custom-entry 照常记中继（供 CoreClient / 设置页用），entry.json 写包内分流页 FIRST_OPEN_URL，
//   窗口重新加载包内前端（即便 before 已经是 FIRST_OPEN_URL / null 也要 load，让 preload 重新注入 firstOpen:false + 新 session 并清掉 #join= hash）。
// 纯逻辑 + 注入的读写 / 导航 / 退休，测试直接调。
import { FIRST_OPEN_URL, entryUrl, isRelayUrl } from './entry'
import type { StoredSession } from './session-store'

export interface SwitchDeps {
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
  | { ok: true; url: string; switched: boolean; retired: boolean }
  /** no_base：会话里没有可用地址；write：入口写不进去；load：远端页面没加载出来（两种都整体回滚、本机核不退休） */
  | { ok: false; reason: 'no_base' | 'write' | 'load'; url?: string }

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

/** 会话存下来之后把入口切到会话那台 Familiar 上：先切成功，再退休本机核 */
export async function switchToJoinedCore(session: StoredSession | null | undefined, deps: SwitchDeps): Promise<SwitchOutcome> {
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
  if (!relay && entryUrl(before) === target) return { ok: true, url: target, switched: false, retired: await retire(deps, hostId) }

  // 1) 先写入口：entry.json 与 custom-entry 一起写，写不进去就整体不动（本机核不退休）
  if (!deps.saveEntry(entryTarget)) {
    deps.log(`join: entry.json 写不进去，入口原样留着（${before ?? '没有入口'}），本机核不退休`)
    return { ok: false, reason: 'write', url: entryTarget }
  }
  // custom-entry 保留会话真实的中继 url + host_id + core_pub（CoreClient 连中继、设置页认「用我自己的机器」都要它）
  if (!deps.saveCustomEntry(customEntryFor(target, session))) {
    deps.saveEntry(before ?? FIRST_OPEN_URL)
    deps.log('join: custom-entry 写不进去，entry.json 已回滚，本机核不退休')
    return { ok: false, reason: 'write', url: entryTarget }
  }

  // 2) 再让窗口真的站到新入口上；站不上去就整体回滚
  let loaded = false
  try {
    loaded = await deps.load(entryTarget)
  } catch (err) {
    deps.log(`join: 加载新入口 ${entryTarget} 抛错`, err)
  }
  if (!loaded) {
    deps.saveEntry(before ?? FIRST_OPEN_URL)
    deps.saveCustomEntry(beforeCustom ?? null)
    deps.log(`join: 切到 ${entryTarget} 没成功，入口回滚成 ${before ?? FIRST_OPEN_URL}，本机核不退休`)
    return { ok: false, reason: 'load', url: entryTarget }
  }

  // 3) 切成功了才退休本机核
  return { ok: true, url: entryTarget, switched: true, retired: await retire(deps, hostId) }
}

/** 切入口失败、回滚之后给用户的提示（main.ts 弹框：重试 = 再走一次同一条切换） */
export function switchFailedText(locale: string | undefined): { message: string; detail: string; retry: string; later: string } {
  return /^en/i.test(locale ?? '')
    ? {
      message: 'Could not switch to the Familiar you just joined',
      detail: 'The old entry is back and Familiar on this computer was not retired. Try again, or pick another entry in Settings.',
      retry: 'Try again',
      later: 'Later',
    }
    : {
      message: '没能切到刚加入的 Familiar',
      detail: '入口已经退回原来的地址，这台电脑上的 Familiar 没有退休。可以重试，或在设置里换一个入口。',
      retry: '重试',
      later: '稍后',
    }
}
