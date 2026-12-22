// 手机任务收尾后把手机还给 Familiar（K20 冒烟：答完 / 被停后手机还停在被操作的那一页，用户得自己切回来）。
// 只管在用户主屏上做的任务（channel=foreground；在后台屏上做的不挪回主屏，App 随屏关闭（TaskEndScreen），用户屏幕本来就没动）：
//  - 做完待续（AskKind.DONE）：结果已经交给 Familiar，立刻退回 Familiar 主界面；用户在待续期间回话要接着做时，先把刚才那个 App 重新打开（[onFollowUp]）。
//  - 任务收尾（做完 / 停下 / 失败）：还没退回的退回 Familiar；交给用户亲手做（handover）的不退——那一页就是要他接着做的。
//  - 用户在 Familiar 最后一次动手之后碰过屏幕（他接手了）且不是被停 / 失败收尾时不抢屏幕。
// 判断是纯函数 + 小状态（FamiliarReturnTest），真正切前台的动作在 [bring]（用无障碍服务起 MainActivity，和手机任务打开别的 App 同一条路）。
package dev.yoli.pam.hands

import android.content.Context
import android.content.Intent
import dev.yoli.pam.MainActivity
import dev.yoli.pam.accessibility.PamAccessibilityService

class FamiliarReturn(private val foreground: Boolean, private val own: String, private val userActive: () -> Boolean = { false }) {
    /** 已经退回 Familiar、手机现在不在任务页上 */
    var away = false
        private set
    private var reopen: String? = null

    private fun decide(top: String?, forced: Boolean, handover: Boolean): Boolean =
        foreground && !handover && top != null && top != own && (forced || !userActive())

    /** 做完待续：该不该现在退回 Familiar（top = 此刻前台 App 的包名）；退回时记下它，用户回话接着做时重新打开 */
    fun atDone(top: String?): Boolean = decide(top, forced = false, handover = false).also {
        if (it) { away = true; reopen = top }
    }

    /** 待续期间用户回话、要在原来那页接着做：返回要重新打开的 App 包名（没退回过为 null） */
    fun onFollowUp(): String? = reopen.also { if (it != null) away = false; reopen = null }

    /** 任务收尾：还没退回的要不要退（被停 / 失败时不看用户有没有接手手机——是用户或 Familiar 自己叫停的） */
    fun atEnd(top: String?, stoppedOrFailed: Boolean, handover: Boolean): Boolean =
        !away && decide(top, forced = stoppedOrFailed, handover = handover).also { if (it) away = true }

    companion object {
        /** 用户在 Familiar 最后一次动手（或任务开始）之后碰过屏幕 = 他接手了手机，别把 Familiar 推到他面前。点「现在可以」那一下在任务开始之前，不算。 */
        fun userTookOver(lastUserMs: Long, lastOwnMs: Long, startedMs: Long): Boolean = lastUserMs > maxOf(lastOwnMs, startedMs)

        /** 此刻前台 App 的包名；读不到为 null */
        fun topPackage(): String? = runCatching { PamAccessibilityService.get()?.rootInActiveWindow?.packageName?.toString() }.getOrNull()

        /** 把 Familiar 拉回前台（Familiar 的任务还在，不重建）；起不来返回 false */
        fun bring(ctx: Context): Boolean = runCatching {
            val i = Intent(ctx, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_REORDER_TO_FRONT or Intent.FLAG_ACTIVITY_SINGLE_TOP)
            (PamAccessibilityService.get() ?: ctx).startActivity(i)
        }.isSuccess

        /** 重新打开 [pkg]（用户回话要接着做时） */
        fun reopen(ctx: Context, pkg: String): Boolean = runCatching {
            val i = ctx.packageManager.getLaunchIntentForPackage(pkg)?.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK) ?: return@runCatching false
            (PamAccessibilityService.get() ?: ctx).startActivity(i)
            true
        }.getOrDefault(false)
    }
}
