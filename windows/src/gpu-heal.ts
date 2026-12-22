// Linux 壳的 GPU 崩溃自愈（P10）。GNOME 会话重建、远程桌面 / Xvfb、老 Mesa 驱动上，Electron 的 GPU 子进程会连着崩，
// 崩到第二、三次时整只壳直接 SIGTRAP ImmediateCrash（用户看到的是「点开就没了」，日志里只有一行 child-process-gone）。
//
// 自愈只有一条路：**下一次启动**带软件渲染的开关。app.commandLine 只在 app ready 之前有效，进程内已经来不及，
// 所以这里是纯逻辑 + 一份标记文件（<userData>/gpu-crash.json）。
//
// v2 的关键：**启动哨兵**。只靠 child-process-gone 计数救不了「一次都没画出界面就整壳 Abort」——那条路上 JS 根本没
// 机会跑，计数器永远是 0，用户点几次崩几次。所以建窗**之前**先同步落盘 `booting: true`（writeFileSync + fsyncSync，
// 进程缓冲里的那几十字节不会被 SIGTRAP 带走），窗口真的 did-finish-load（且不是壳自己的启动底）才写回 `booting: false`，
// 正常退出（will-quit）也写回 `booting: false`。于是「文件里还留着 booting: true」这件事本身就是证据：上一次启动
// 没走到界面就整个进程没了。下一次启动读到它，直接按软件渲染起（GPU_BOOT_CRASH_THRESHOLD = 1），用户点第二次就稳。
//
// 状态机（v2；v1 的老文件照旧解析，booting 视为 false —— 老文件里没有哨兵，不能凭空当成「上次没出帧」）：
//   booting: true  ──did-finish-load──▶ booting: false, count: 0（soft 保留）
//        │
//        ├─ 进程在这里没了（SIGTRAP / Abort / 被硬杀）→ 文件里还是 booting: true
//        │     └─ 下次启动：!soft → 计数 +1 且 soft = true（阈值 1）→ 这一轮就带软渲染开关
//        │                  soft  → 已是软渲染还没出帧：不再加码、绝不 relaunch（否则开开关关死循环），只记日志
//        └─ will-quit（托盘退出 / 装更新 / 注销）──▶ booting: false（正常关闭不背 GPU 的锅）
//   运行期 child-process-gone(type === 'GPU')：窗口期内连崩到 GPU_CRASH_THRESHOLD(2) → soft = true 并 relaunch 自己
//   （开关只有 ready 之前加上才生效）；已经 soft 还崩 = 软渲染也救不回来，不再自动重启，只记日志。
//
// 不 import electron：纯函数，测试直接跑（windows/test/gpu-heal.test.mjs）。

/** 崩溃计数与降级状态（落盘的形状；version 留给以后改结构） */
export interface GpuCrashState {
  /** 结构版本：2 = 带启动哨兵（booting / bootStartedAt）；1 = 老文件，parseGpuState 读完一律升到 2 */
  version: 2
  /** 窗口期内连续崩了几次 */
  count: number
  /** 最后一次记账的时间（毫秒） */
  at: number
  /** 已经降级成软件渲染（下一次启动带下面的开关） */
  soft: boolean
  /** 启动哨兵：这次启动写过哨兵、还没画出界面。文件里留着 true = 上次没走到界面就整个进程没了 */
  booting: boolean
  /** 写哨兵的时刻（毫秒）：日志里能把「哪一次启动暴毙」对上，也留给以后做「启动悬挂超时」 */
  bootStartedAt: number
}

/** 运行期 GPU 子进程窗口期内崩到这么多次就降级 */
export const GPU_CRASH_THRESHOLD = 2
/** 启动哨兵发现「上次没出帧就整壳暴毙」时的阈值：1 次就够——那条路不会误报（正常关闭会撤哨兵），
 *  而且用户不该为了降级先连崩两次：第 1 次暴毙落哨兵，第 2 次启动就带软渲染起 */
export const GPU_BOOT_CRASH_THRESHOLD = 1
/** 「连续」的窗口：十分钟内不崩就算这一轮过去了（成功画出界面时会清零，这个窗口只是兜底） */
export const GPU_CRASH_WINDOW_MS = 10 * 60_000

/** 降级开关（P10 定的两个）：--disable-gpu-compositing 让合成走 CPU（GNOME 会话重建下最常见的那条），
 *  --disable-gpu 连 WebGL / 光栅化的 GPU 进程都不用起——GPU 进程都不存在了，自然不会再 SIGTRAP */
export const GPU_SOFT_SWITCHES = ['disable-gpu-compositing', 'disable-gpu'] as const

export const emptyGpuState = (now = 0): GpuCrashState => ({ version: 2, count: 0, at: now, soft: false, booting: false, bootStartedAt: 0 })

/** 标记文件读成结构：读不出 / 形状不对一律当「没崩过、没降级、没哨兵」（不能因为一份坏文件就整天跑软渲染）。
 *  v1 的老文件（没有 booting / bootStartedAt）读上来 booting 就是 false，version 归一到 2：老文件从没写过哨兵，
 *  把它当成「上次没出帧」会让升级后的第一次启动白白丢掉硬件加速。 */
export function parseGpuState(json: string | undefined): GpuCrashState {
  let raw: Record<string, unknown>
  try { raw = JSON.parse(json ?? '') as Record<string, unknown> } catch { return emptyGpuState() }
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return emptyGpuState()
  const n = (v: unknown) => (typeof v === 'number' && Number.isFinite(v) && v >= 0 ? Math.floor(v) : 0)
  return {
    version: 2,
    count: n(raw.count),
    at: n(raw.at),
    soft: raw.soft === true,
    booting: raw.booting === true,
    bootStartedAt: n(raw.bootStartedAt),
  }
}

/** GPU 子进程运行期崩了一次之后的新状态：窗口期内累加，跨过窗口从头数；到阈值就置 soft（已是 soft 就保持）。
 *  哨兵不动：这一轮是不是已经画出界面由 did-finish-load / will-quit 说了算，运行期崩一次不代表没出帧。 */
export function gpuAfterCrash(prev: GpuCrashState, now: number): GpuCrashState {
  const count = now - prev.at > GPU_CRASH_WINDOW_MS ? 1 : prev.count + 1
  return { version: 2, count, at: now, soft: prev.soft || count >= GPU_CRASH_THRESHOLD, booting: prev.booting, bootStartedAt: prev.bootStartedAt }
}

/** 启动期哨兵发现「上一次没出帧就整个进程没了」：按崩了一次记账。阈值是 GPU_BOOT_CRASH_THRESHOLD(1)——
 *  这条路上有哨兵作证，不存在「偶发」一说，所以这一次就把 soft 置上，本轮直接带软渲染起。
 *  已经 soft 还这样：soft 保持、计数照记（日志里看得见），绝不因此再多加开关或重启（那是死循环的开头）。 */
export function gpuAfterBootCrash(prev: GpuCrashState, now: number): GpuCrashState {
  const count = now - prev.at > GPU_CRASH_WINDOW_MS ? 1 : prev.count + 1
  return {
    version: 2,
    count,
    at: now,
    soft: prev.soft || count >= GPU_BOOT_CRASH_THRESHOLD,
    booting: false,
    bootStartedAt: prev.bootStartedAt,
  }
}

/** 建窗**之前**要落盘的那份：先把哨兵举起来（booting: true + 这次的时间），其余字段原样带着 */
export function gpuBootSentinel(prev: GpuCrashState, now: number): GpuCrashState {
  return { version: 2, count: prev.count, at: prev.at, soft: prev.soft, booting: true, bootStartedAt: now }
}

/** 界面真的画出来了（did-finish-load 且不是壳自己的启动底）：这一轮没崩，计数清零、哨兵撤掉；降级标记保留
 *  （软渲染可以一直用下去，不必来回切） */
export function gpuAfterHealthyLoad(prev: GpuCrashState, now: number): GpuCrashState {
  return { version: 2, count: 0, at: now, soft: prev.soft, booting: false, bootStartedAt: prev.bootStartedAt }
}

/** 正常退出（will-quit / 托盘退出 / 装更新）：撤哨兵。不撤的话「打开就关掉」会被下一次启动当成 GPU 暴毙，
 *  平白丢掉硬件加速。count / soft 不动——它们记的是真崩过的事。 */
export function gpuAfterQuit(prev: GpuCrashState): GpuCrashState {
  return prev.booting ? { ...prev, version: 2, booting: false } : prev
}

/** 这次启动要不要按「上次没出帧就暴毙」处理：文件里还留着哨兵就是。实现只认这一个条件，
 *  「要不要再降级」由调用方按 soft 分（已 soft 就只记日志）。 */
export const gpuBootAbandoned = (state: GpuCrashState): boolean => state.booting === true

/** 这次启动要追加的 Electron 开关：只有 Linux 且已经降级才加软渲染（Windows / macOS 上 GPU 崩是另一类问题，
 *  不该在这里被默默关掉硬件加速） */
export function gpuSwitches(state: GpuCrashState, platform: NodeJS.Platform = process.platform): string[] {
  return platform === 'linux' && state.soft ? [...GPU_SOFT_SWITCHES] : []
}

/** 这次崩溃之后该不该重启自己：只有「刚翻成 soft」的那一次值得重启（重启后才带得上开关）；
 *  已经 soft 还崩 = 软渲染也救不回来，不再自动重启，免得开开关关死循环 */
export function shouldRelaunchForGpu(prev: GpuCrashState, next: GpuCrashState, platform: NodeJS.Platform = process.platform): boolean {
  return platform === 'linux' && next.soft && !prev.soft
}

/** 启动期的全部决定（main.ts 只按这个结果走，判定不留第二份） */
export interface BootPlan {
  /** 建窗前要同步落盘的哨兵状态（booting: true） */
  state: GpuCrashState
  /** 上一次启动没出帧就整个进程没了（文件里还留着哨兵） */
  abandoned: boolean
  /** 上一次死在哨兵上、而且当时已经按软渲染在跑（软渲染也救不了：这一轮不再加码、不重启） */
  softAlready: boolean
  /** 这一轮要追加的开关 */
  switches: string[]
}

/** 启动期判定：读到的状态进 → 这一轮怎么起。顺序固定：先判上次暴毙（可能翻 soft）→ 再举这一次的哨兵 → 再算开关，
 *  所以「建窗前落哨兵」和「开关按这一轮的决定加」不会互相盖掉。 */
export function gpuBootPlan(prev: GpuCrashState, now: number, platform: NodeJS.Platform = process.platform): BootPlan {
  const abandoned = gpuBootAbandoned(prev)
  const softAlready = abandoned && prev.soft
  const after = abandoned && !prev.soft ? gpuAfterBootCrash(prev, now) : prev
  const state = gpuBootSentinel(after, now)
  return { state, abandoned, softAlready, switches: gpuSwitches(state, platform) }
}
