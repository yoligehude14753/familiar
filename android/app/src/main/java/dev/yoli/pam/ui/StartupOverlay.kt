// 首启覆盖层的唯一状态机（P0-1）：同一时刻只有一个阶段，只画这个阶段对应的那一层覆盖层。
//
// 以前 FirstRunGuide / PermGuideHost / KeepAliveAfterGuide 三个平级 Composable 一起挂在 MainScaffold 里，
// 靠一个全局可变布尔单例（初值 false）互相让位：onboarding.state 首读还没回来的那一拍，
// 没人按住它，Android 11 / API 30（< ShellChannel.MIN_SDK = 31）必然先弹保活页或权限逐项引导，
// 于是「保活先出、五屏引导一屏未出」。先来后到靠的是两个 Composable 的 Composition 顺序 + 一个初值 false 的布尔，
// 只要读 Core 的往返多花一帧就会翻车 —— 那不是时序问题，是结构问题。
//
// 现在先后由这里的转移表说了算：CheckingGuide 期间一层都不画（读 onboarding.state 的探针不画任何东西），
// 读不出结论就一直停在这一阶段，谁也没有资格抢在前面弹。
package dev.yoli.pam.ui

/** 首启覆盖层此刻在哪个阶段。顺序即正常路径：读结论 → 五屏引导 →（API 30- 且没引导过）保活 → 权限逐项引导 → 收工 */
internal enum class StartupOverlayPhase { CheckingGuide, ShowingGuide, ShowingKeepAlive, ShowingPermGuide, Ready }

/** 这一刻该画哪一层。CheckingGuide / Ready 期间一层都不画 —— 「CheckingGuide 期间不渲染任何覆盖层」就是这条不变式 */
internal enum class StartupOverlayLayer { None, Guide, KeepAlive, PermGuide }

/**
 * 推进阶段的事件：全部来自各层的回调或 onboarding.state 的结论。
 * 没有隐式的全局开关，也没有「谁后挂谁在上面」这种隐性先后 —— 每一次推进都必须有人明确发一条事件。
 */
internal sealed interface StartupOverlayEvent {
    /** onboarding.state 首读有结论了：screens = 这一趟真有几屏要问（completed / 旧核收起时为 false） */
    data class GuideResolved(val screens: Boolean) : StartupOverlayEvent

    /** 设置里点了「重新看一遍引导」（§3 规则 3）：首启流程已经走完，这是唯一能把引导再叫回来的入口 */
    data object ReplayRequested : StartupOverlayEvent

    /** 引导走完 / 跳过 / 收起（含「另一台设备已完成」） */
    data object GuideClosed : StartupOverlayEvent

    /** 保活页点完「完成」 */
    data object KeepAliveClosed : StartupOverlayEvent

    /** 权限逐项引导点完 / 跳过 / 根本没有要问的 */
    data object PermGuideClosed : StartupOverlayEvent
}

/**
 * 纯转移表：不碰 Composable、不碰 Android Context、不碰 RPC，JVM 单测直接调（StartupOverlayTest）。
 *
 * [keepAliveNeeded] 是判据 `needsKeepAliveGuide(onboarded, ShellChannel.supported())` 那一刻的快照：
 * 引导之后要不要先出保活页只看它（API 30 及以下、还没引导过 → 出；API 31+ 有 shell 通道 → 直达权限引导）。
 * 表里没有的组合 = 自环：上一层的回调比阶段切换晚到（它已经被换掉、事件才来）时什么都不改，
 * 这是转移表自身的规则，不是兜底 —— 阶段只会沿表走，不会被迟到的事件带偏。
 */
internal object StartupOverlay {
    fun next(phase: StartupOverlayPhase, event: StartupOverlayEvent, keepAliveNeeded: Boolean): StartupOverlayPhase =
        when (phase) {
            StartupOverlayPhase.CheckingGuide -> when (event) {
                is StartupOverlayEvent.GuideResolved -> if (event.screens) StartupOverlayPhase.ShowingGuide else afterGuide(keepAliveNeeded)
                StartupOverlayEvent.GuideClosed -> afterGuide(keepAliveNeeded) // 探针的结论是「没有引导可看」：旧核收起 / 别处已完成
                StartupOverlayEvent.ReplayRequested -> StartupOverlayPhase.ShowingGuide // 落盘的「重新看一遍」请求，进程起来就在这一阶段读到
                else -> phase
            }
            StartupOverlayPhase.ShowingGuide -> when (event) {
                StartupOverlayEvent.GuideClosed -> afterGuide(keepAliveNeeded)
                else -> phase
            }
            StartupOverlayPhase.ShowingKeepAlive -> when (event) {
                StartupOverlayEvent.KeepAliveClosed -> StartupOverlayPhase.ShowingPermGuide
                else -> phase
            }
            StartupOverlayPhase.ShowingPermGuide -> when (event) {
                StartupOverlayEvent.PermGuideClosed -> StartupOverlayPhase.Ready
                StartupOverlayEvent.ReplayRequested -> StartupOverlayPhase.ShowingGuide // 权限引导还开着时点了重看：引导插队，关掉后按判据再回权限引导
                // 门禁没过（首读时还没连上 / 还是访客页）→ 条件齐了之后的这一次重读结论是「有步要走」，把导览补起来。
                // 模型不在这条判据里（Guide.gated 只看连接 / 访客 / completed）：模型配不配好都会补。
                is StartupOverlayEvent.GuideResolved -> if (event.screens) StartupOverlayPhase.ShowingGuide else phase
                else -> phase
            }
            StartupOverlayPhase.Ready -> when (event) {
                StartupOverlayEvent.ReplayRequested -> StartupOverlayPhase.ShowingGuide
                // 首启流程走完时门禁还没过（还没连上 / 访客页）→ 条件齐了之后的重读要把导览补起来。
                // screens=false 的自环保证「没有步要看」时不会被重读拉进 ShowingGuide。
                is StartupOverlayEvent.GuideResolved -> if (event.screens) StartupOverlayPhase.ShowingGuide else phase
                else -> phase
            }
        }

    /** 引导之后那一层：先判保活（API 30- 且没引导过），其余直接进权限引导 */
    fun afterGuide(keepAliveNeeded: Boolean): StartupOverlayPhase =
        if (keepAliveNeeded) StartupOverlayPhase.ShowingKeepAlive else StartupOverlayPhase.ShowingPermGuide

    fun layer(phase: StartupOverlayPhase): StartupOverlayLayer = when (phase) {
        StartupOverlayPhase.CheckingGuide, StartupOverlayPhase.Ready -> StartupOverlayLayer.None
        StartupOverlayPhase.ShowingGuide -> StartupOverlayLayer.Guide
        StartupOverlayPhase.ShowingKeepAlive -> StartupOverlayLayer.KeepAlive
        StartupOverlayPhase.ShowingPermGuide -> StartupOverlayLayer.PermGuide
    }
}
