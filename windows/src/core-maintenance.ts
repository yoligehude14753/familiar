// 覆盖安装（装新版本 = 整棵替换 resources\Core）的「先停 → 再换 → 再起」。
//
// 为什么必须停：本机核是一只长驻 Python 进程，`PYTHONPATH` 直接指着包内 Core 源码树
// （local-core.ts coreEnv：`<runtime>\core\src`，Windows 上就是 `…\resources\Core\core\src`），
// 它整个会话都在从这棵树里惰性 import：后台循环每跑一轮就可能 import 一个还没进过内存的模块、
// 读一次 runs.toml / policy。安装程序解压新文件的那十几秒里，这只进程看到的是「旧模块已经在内存里 + 半新半旧的文件」。
// V4 真机上的现场：覆盖窗口 2025-12 / 09:10:35–09:10:47 后台循环连报 6 次
// `KeyError: 执行资源 'heavy' 没有在 runs.toml [work.resources] 里给容量`（core/src/pam/jobs/policy.py:114），
// 装完（新看护看到 core-build 变了，把它换成新代码）才自愈。跨 build 覆盖时「旧模块 + 新文件」的风险更高。
//
// 为什么不选「让核自己发现源码被换了再重启」：
//   1) 判据只能来自「文件变了」，而文件变化发生在替换过程中——核要能提前知道自己将被换，只能靠外部先告诉它；
//      等到它察觉（下次 import / 下次读文件）时，第一个半新半旧的 import 已经发生了，KeyError 已经报了。
//   2) 停核这件事本来就有唯一入口（local-core.ts quiesce：pid 文件 + 归属证据内的残留核 + 等端口放开），
//      重起也有唯一入口（core-keeper 每 10 s 一拍 / 安装完 customInstall 起看护）；外面多一条「自己重启」的路
//      会和它们抢同一个 pid 文件与端口。
//   3) 覆盖窗口的发起者是壳（起安装程序）或安装程序本身，它们知道「现在要换文件」；核不知道，也不该知道。
// 所以主修是「谁来换文件，谁先停」：本模块把顺序钉死成 stop → replace → (start)，main.ts 用它包住起安装程序那一步。
//
// 顺序不能反：看护活着的时候停核是不行的——它 10 s 一拍，看到端口没了就再起一只（core-keeper.ts CHECK_MS），
// 于是又变成「一边 import 一边被换文件」。所以 stop 这一步的实现必须先停看护（haltKeeper）、再停核。

/** 一步的结果：
 *  taken-over = 交接出去了（Windows 安装程序装完自己拉起新版；.deb 交给系统安装器），这一侧不用再 start；
 *  replaced   = 文件已经换好、但没人替我们重启（AppImage 原子替换），要 start；
 *  failed     = 没换成，要 start 把这一版的核拉回来（否则壳在、核没了） */
export type ReplaceStep = 'taken-over' | 'replaced' | 'failed'

/** 覆盖安装的三步。IO 全部由调用方注入：测试用假件断言「谁先谁后」，不真的装、不真的起进程 */
export interface MaintenanceSteps {
  /** 停：先停看护（它会重起核），再停本机核，并等端口真的放开。停不干净就抛 */
  stop: () => Promise<void> | void
  /** 换：真正替换 resources\Core 的那一步（起安装程序 / 原子换文件） */
  replace: () => Promise<ReplaceStep> | ReplaceStep
  /** 起：换完没人接管、或者没换成的时候，把核与看护拉回来。
   *  带着 why 进来是有意的：**同一个 start 不能同时当成「换好了重启」和「没换成回滚」**——
   *  replaced 才该 relaunch，failed 只该把这一版的核拉起来（见 installCoreUpdate）。 */
  start: (why: 'replaced' | 'failed') => Promise<void> | void
}

/** 最后落到哪：blocked = 停不下来，这次不换（宁可这版放着，也不让正在跑的核读半新源码）；
 *  installing = 安装程序已接管，调用方可以退出了；replaced = 换好了、已经拉起来；failed = 没换成、已回滚 */
export type MaintenanceOutcome = 'blocked' | 'installing' | 'replaced' | 'failed'

const why = (e: unknown): string => (e instanceof Error ? e.message : String(e))

/** 按不可颠倒的顺序做一次覆盖安装。**任何一步失败都不会跳过 stop**：
 *  stop 抛了就不 replace（这就是 D-2 的护栏），replace 抛了/失败就 start 回滚。 */
export async function replaceCoreSafely(
  steps: MaintenanceSteps,
  log: (message: string) => void = () => {},
): Promise<MaintenanceOutcome> {
  try {
    await steps.stop()
  } catch (e) {
    log(`覆盖安装：本机 Familiar 与看护没停下来，这次不换文件（${why(e)}）`)
    return 'blocked'
  }
  let how: ReplaceStep
  try {
    how = await steps.replace()
  } catch (e) {
    log(`覆盖安装：换文件这一步失败（${why(e)}）`)
    how = 'failed'
  }
  if (how === 'taken-over') return 'installing'
  try {
    await steps.start(how)
  } catch (e) {
    log(`覆盖安装：${how === 'failed' ? '回滚时本机核没能拉起来' : '换完了但本机核没能拉起来'}（${why(e)}）`)
    if (how === 'replaced') return 'failed'
  }
  return how === 'replaced' ? 'replaced' : 'failed'
}

/** 装新版这条路的三步收尾（两条平台共用：Windows 起安装程序、Linux 换 AppImage / 交给系统安装器）。
 *  三件事必须在这一处钉死，否则就是「停完核、换完文件，界面和核都不知道」：
 *  1) replaced：文件换好了、没人替我们重启（AppImage 就地原子替换）——**只有这时才 relaunch**；
 *  2) failed：没换成、已回滚——只把这一版的核拉回可用（rollback），绝不能顺手把壳重启掉；
 *  3) blocked / failed：界面必须收到 fail（update.ts 的 installFailed），否则「重启更新」按下去毫无反应。 */
export interface UpdateInstallSteps {
  stop: MaintenanceSteps['stop']
  replace: MaintenanceSteps['replace']
  /** 换好了、没人接管（AppImage）：重启自己。Windows 这条路不会有 replaced（安装程序带 --force-run 接管） */
  relaunch: () => void
  /** 没换成（replace 抛了 / 安装程序没起来）：把这一版的核拉回可用，别让用户落到「壳开着、核没了」 */
  rollback: () => Promise<void> | void
  /** 报给界面（update.ts installFailed）：记下 this.failed，页面 state 变 install_failed */
  fail: (reason: string) => void
}

/** 失败用的原因码：取既有词表（web src/lib/bridge.ts 的 UpdateStatus 注释）里的 launch_failed——「这次没装起来」。
 *  不新造 stop_failed：页面对 install_failed 只认 state，按钮是「没装上，点击重试」，reason 只进日志/排障。
 *  停不干净（blocked）也用它：这次安装没有发生，界面上同样是「没装上」。 */
export const UPDATE_FAILED = 'launch_failed'

/** 走一次「停 → 换 → 收尾」，并把结局报给界面。返回值就是 replaceCoreSafely 的结局：
 *  installing 时调用方自己负责退出（安装程序接手了），这里不碰壳的生命周期。 */
export async function installCoreUpdate(
  steps: UpdateInstallSteps,
  log: (message: string) => void = () => {},
): Promise<MaintenanceOutcome> {
  const outcome = await replaceCoreSafely({
    stop: steps.stop,
    replace: steps.replace,
    // 分岔就在这里：replaced 才重启壳；failed 只把核拉回来（以前两条路共用一个 start，回滚反而重启了壳，
    // 壳一退，紧接着那句 installFailed('launch_failed') 也跟着没了，页面永远停在 ready）
    start: async (how) => { if (how === 'replaced') steps.relaunch(); else await steps.rollback() },
  }, log)
  // blocked = 停不干净，这次连文件都没换；failed = 没换成、已回滚。两种都得让界面知道
  if (outcome === 'blocked' || outcome === 'failed') steps.fail(UPDATE_FAILED)
  return outcome
}
