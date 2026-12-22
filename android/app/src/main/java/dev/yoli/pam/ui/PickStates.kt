// 系统选择器「交回了什么」的三态判定与降级状态机（pick-resilience，K20 P1 修复）。
//
// 2026-12-14 在 K20（Android 11 / MIUI 12.5.6.0.RFKCNXM）上量到的真值：发送侧在 com.miui.gallery 进程 hook
// `Activity.setResult`、接收侧在本 App 进程 hook `ActivityThread.deliverResults`，两边同时打 logcat：
//
//   路径                                              图库 setResult                 本 App 收到
//   ① ACTION_PICK **经系统 chooser**（「仅此一次」）   rc=-1 clip=1 uri flags=1       rc=0  intent=null
//   ① ACTION_PICK **直连**（chooser 被「始终」记住）   rc=-1 clip=1 uri flags=1       rc=-1 uri，正常挂附件
//   ② 图库内「相册」→ 相机 → PickAlbumDetailActivity   rc=-1 clip=1 uri（父子转交）    rc=-1 uri，正常
//   ③ SAF OpenDocument（DocumentsUI）                   —                              rc=-1 content://…/document/image:1762
//
// 结论：MIUI 的图库**确实交回了 uri**；但**经系统 chooser 转交时结果会被丢掉**，到调用方手里变成
// 「RESULT_CANCELED + null」—— 和用户按返回键取消一模一样。旧代码把「结果为空」一律当取消静默掉，于是只走
// chooser 的用户看到的是「点了没反应」（附件不挂、不降级、不提示）。根子是**两件事用了一个判据**。
//
// 判据拆成两层：
//   结果层：PICKED 有地址 / EMPTY 交回了空结果 / CANCELED 用户取消；
//   过程层（只用来把「真取消」和「被吞掉的确定」分开）：
//     chooserRisk —— 拉起前就知道这次会不会被系统插 chooser（应答者不唯一）；
//     wentAway   —— 这次拉起之后本 App 是否真的离开过前台（选择器确实起来了、用户有机会点确定）。
//   · 直连路径（chooserRisk=false）下 RESULT_CANCELED+null 就是真取消 → 静默，不提示、不降级；
//   · chooser 路径（chooserRisk=true）且确实离开过 → 判 EMPTY：降级一次到文档选择器并说清楚。
//   **误判面**：chooser 路径上用户真按返回，也会被判成 EMPTY —— 多降一次级（相册 → 文件）并弹一句提示，
//   不会丢文件、不会挂错东西；修好之后默认走显式组件直连，这条路只剩「多入口无法定夺」时才会走到。
//
// 另外「读不开」（地址交回来了，但 openInputStream 抛）不走降级链：那是「这张图读不出来，换一张」，
// 与「选择器没把图交回来」是两件事，给的提示也不同。
//
// 本文件不碰 Android：三态、降级顺序、下一步该做什么、该说哪句文案全部是纯逻辑，
// 单测（PickStatesTest）直接在 JVM 上跑真代码，不靠 Robolectric。
package dev.yoli.pam.ui

import dev.yoli.pam.R

/** 与 `Activity.RESULT_OK` / `Activity.RESULT_CANCELED` 同值；本文件不依赖 Android，单测里钉住这两个数。 */
internal const val PICK_RESULT_OK = -1
internal const val PICK_RESULT_CANCELED = 0

/** 档位：0 自动、1 文档选择器（SAF）、2 相册入口（照片选择器 / 图库，不经 DocumentsUI）。 */
object PickTier {
    const val AUTO = 0
    const val DOC = 1
    const val ALBUM = 2
}

/** 一次选择交回来的是哪一态。**空不等于取消**（见文件头）。 */
enum class PickOutcome { PICKED, EMPTY, CANCELED }

/** 这一档没交出东西的原因。只影响「怎么跟用户说」，不影响往哪一档降。 */
enum class PickTrigger {
    /** 拉不起来：没有能应答的应用、被系统拦、或调试里假装坏掉 */
    LAUNCH_FAIL,

    /** 拉起来了、也交回了结果，但结果里没有地址（MIUI 经 chooser 转交时被吞、或 RESULT_OK 却没 data） */
    EMPTY,
}

/** 一个结果之后该做什么。降级只走一步，[Exhausted] 表示没有下一档了。 */
sealed class PickStep {
    /** 有地址：直传 */
    object Pass : PickStep()

    /** 用户自己取消：静默收工，不提示、不降级 */
    object Cancel : PickStep()

    /** 换下一档，并说清楚换到哪儿 */
    data class Degrade(val from: Int, val to: Int, val trigger: PickTrigger) : PickStep()

    /** 没有下一档了：要么给一句可读提示（[trigger] == EMPTY），要么弹三档对话框 */
    data class Exhausted(val last: Int, val trigger: PickTrigger) : PickStep()
}

/**
 * 这次要试的顺序。图片场景相册优先（不经 DocumentsUI），文件场景只有文档选择器；
 * [force]（三档对话框的「重试 / 换入口」、`pick_tier` 调试开关）排最前；上次坏掉的那档排最后，不让用户再撞一次。
 */
internal fun pickOrder(imageOnly: Boolean, force: Int = PickTier.AUTO, lastFail: Int = PickTier.AUTO): List<Int> {
    val all = if (imageOnly) listOf(PickTier.ALBUM, PickTier.DOC) else listOf(PickTier.DOC)
    if (force == PickTier.DOC || force == PickTier.ALBUM) return listOf(force) + all.filter { it != force }
    if (lastFail != PickTier.DOC && lastFail != PickTier.ALBUM) return all
    return all.filter { it != lastFail } + all.filter { it == lastFail }
}

/**
 * 用 launcher 交回来的原始字段判三态 —— **不是**「结果为空就当取消」，也**不是**「空就当被吞」。
 *
 * @param resultCode `Activity.RESULT_OK` / `RESULT_CANCELED` / `RESULT_FIRST_USER`…
 * @param hasData activity result 的 Intent 是否为 null（哪怕里面没有地址，也算「带回来了东西」）
 * @param hasClip clipData 是否非 null（有的图库把多选塞在 clipData 里，data 是空的）
 * @param uriCount 从 clipData + data 里一共取出来的地址个数
 * @param launchedByApp 这一次是本 App 主动拉起、且还没收到过取消信号（`settle()` 里按当前档位对得上算 true）
 * @param chooserRisk 这次拉起会被系统插 chooser（应答者不唯一）：K20 上正是这条路会把 MIUI 图库的
 *   `RESULT_OK + uri` 吞成 `RESULT_CANCELED + null`（见文件头真值表）
 * @param wentAway 这次拉起之后本 App 确实离开过前台（选择器起来了、用户有机会在返回前点「确定」）
 */
internal fun classifyPick(
    resultCode: Int,
    hasData: Boolean,
    uriCount: Int,
    hasClip: Boolean = false,
    launchedByApp: Boolean = true,
    chooserRisk: Boolean = false,
    wentAway: Boolean = false,
): PickOutcome {
    if (uriCount > 0) return PickOutcome.PICKED
    // 不是这次拉起的（对不上档位的迟到结果）：当取消处理，不动状态
    if (!launchedByApp) return PickOutcome.CANCELED
    if (resultCode == PICK_RESULT_CANCELED && !hasData && !hasClip) {
        // 结果层分不开的两种情形：用户按了返回 / MIUI 经 chooser 把「确定」的结果丢了。
        // 只能靠过程证据：这次会被插 chooser，而且确实离开过去选择器 —— 有被吞的风险，按 EMPTY 处理
        // （宁可比用户多点一次，也不静默吞掉已经勾好的图）；直连路径下这就是真取消。
        return if (chooserRisk && wentAway) PickOutcome.EMPTY else PickOutcome.CANCELED
    }
    // 其余都是「交回了一次空结果」：RESULT_OK 但没 data、clipData 0 项、data 有但 uri 空、
    // 甚至 RESULT_CANCELED 却带着一个空 intent —— 用户确实点过「确定」，不能静默吞掉
    return PickOutcome.EMPTY
}

/**
 * 一次选择的状态机：顺序固定、只降一次、每个结果只会产生一个 [PickStep]。
 * 不持有 Compose 状态，也不碰 Android（`PickFlowState` 里那份是给重组用的）。
 */
internal class PickTurn(private val order: List<Int>) {
    init {
        require(order.isNotEmpty()) { "pick order must not be empty" }
    }

    /** 现在停在第几档 */
    var index = 0
        private set

    /** 现在这一档 */
    val current: Int get() = order[index.coerceIn(0, order.size - 1)]

    /** 还有下一档可以降吗（降级只做一次：相册 → 文档选择器，走到底就停） */
    val canDegrade: Boolean get() = index + 1 < order.size

    /** 整条链走完了吗 */
    val done: Boolean get() = index >= order.size

    /** launcher 交回来一个结果：[PickOutcome.PICKED] 直传、[PickOutcome.CANCELED] 静默、[PickOutcome.EMPTY] 降级 */
    fun onOutcome(outcome: PickOutcome): PickStep = when (outcome) {
        PickOutcome.PICKED -> PickStep.Pass
        PickOutcome.CANCELED -> PickStep.Cancel
        PickOutcome.EMPTY -> fail(PickTrigger.EMPTY)
    }

    /** 这一档没交出东西（拉不起来 / 空结果）：有下一档就换过去，没有就交出去让调用方提示 */
    fun fail(trigger: PickTrigger): PickStep {
        val bad = current
        if (!canDegrade) {
            index = order.size // 链走完，后面的迟到结果一律不认
            return PickStep.Exhausted(bad, trigger)
        }
        index++
        return PickStep.Degrade(bad, current, trigger)
    }
}

/** 降级时那句提示的资源 id（换到哪儿、为什么换，两种说法）。 */
internal fun degradeNoticeRes(trigger: PickTrigger): Int =
    if (trigger == PickTrigger.EMPTY) R.string.pick_fallback_empty_fmt else R.string.pick_fallback_fmt

/**
 * 地址交回来了、但一个都读不开时那句话（「这张图读不出来，换一张」）。
 * 和「选择器没把图交回来」是两件事：不降级、不换入口，用户在同一条路上换一张图重试就行。
 */
internal fun readFailedNoticeRes(): Int = R.string.pick_read_failed

/** 用户看得见的效果：直传 / 静默取消 / 一句提示 / 三档对话框。单测对这四态断言，不用起 Android。 */
internal enum class PickEffect {
    /** 有地址：交给验读再直传，界面上什么都不用说 */
    NONE,

    /** 用户自己取消：静默收工，**不提示** */
    CANCEL,

    /** 降级说一句，或空结果走到底给一句能照着做的提示 */
    NOTICE,

    /** 选择器根本没起来：三档对话框（重试 / 换入口 / 取消） */
    DIALOG,
}

/**
 * 一个 [PickStep] 对用户意味着什么。降级一律是 [PickEffect.NOTICE]；
 * 走到底时只区分**空结果**（[PickEffect.NOTICE]，K20 那条路）和**根本没起来**（[PickEffect.DIALOG]）。
 */
internal fun effectOf(step: PickStep): PickEffect = when (step) {
    PickStep.Pass -> PickEffect.NONE
    PickStep.Cancel -> PickEffect.CANCEL
    is PickStep.Degrade -> PickEffect.NOTICE
    is PickStep.Exhausted -> if (step.trigger == PickTrigger.EMPTY) PickEffect.NOTICE else PickEffect.DIALOG
}
