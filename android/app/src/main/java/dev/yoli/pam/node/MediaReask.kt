// 相册命令发现要的那类媒体（图片 / 视频）没授权时补问一次（bugs-0.3.9.3 A14）。
// 受限模式（默认）走统一的按需询问（PermissionAsks.askOnDemand，同 NodeCtx.need）：App 在前台就弹系统框，在后台发「Familiar 想用照片和视频」通知；
// 和权限页、首启共用 guided_v.photos，全程只问一次；通知发不出去、框也没弹出来时不记问过，下次用到再问。
// 无限制模式保留原流程：每类每个版本问一次（记当时的 versionCode），前台直接打开 设置 › 权限 并定位到「照片和视频」，后台发通知；通知发不出去时不记。
// 之后只在工具结果里说清缺什么。规则是纯逻辑，测试：AndroidR4Test、PermissionAsksTest。
package dev.yoli.pam.node

import android.content.Context
import android.content.Intent
import dev.yoli.pam.MainActivity
import dev.yoli.pam.SystemGrantPolicy
import dev.yoli.pam.service.Notifier
import dev.yoli.pam.ui.SysPerms

object MediaReask {
    private const val PREFS = "pam_media_reask"
    const val ITEM = "photos"

    /** 无限制模式这一类还要不要问：记的是别的版本（或没记）就还要问 */
    fun due(stored: Long?, build: Long): Boolean = stored != build

    /** 这次算不算「手机上已经提示了用户」（工具结果据此说「已经弹出补开提示」）：系统框弹着 / 刚给了、或通知发出去了；同一项正在被另一条命令问也算 */
    fun prompted(reply: PermGuide.Reply?): Boolean = when (reply) {
        null, PermGuide.Reply.Proceed, PermGuide.Reply.NotificationSent, PermGuide.Reply.AwaitingAnswer -> true
        PermGuide.Reply.Denied -> false
    }

    /** 缺的几类里有没问过的就问一次，返回这次有没有提示到用户。问完调用方要重读授权（前台弹框可能已经给了） */
    suspend fun maybeAsk(x: NodeCtx, missing: List<String>): Boolean {
        if (missing.isEmpty()) return false
        val label = missing.joinToString("和", transform = MediaRows::kindLabel)
        if (SystemGrantPolicy.userOnlySystemGrants) {
            // 按整行申请（图片、视频、部分照片一起）：缺的只是其中一类时，anyOf 会把已给的那类当成「有了」而不弹框
            val reply = x.askOnce(ITEM, label, SysPerms.runtimePerms(ITEM).asList(), anyOf = false)
            return prompted(reply)
        }
        return askUnrestricted(x, missing, label)
    }

    private fun askUnrestricted(x: NodeCtx, missing: List<String>, label: String): Boolean {
        val ctx = x.ctx.applicationContext
        val sp = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        val build = runCatching { ctx.packageManager.getPackageInfo(ctx.packageName, 0).longVersionCode }.getOrDefault(0L)
        val todo = missing.filter { due(sp.all["asked.$it"] as? Long, build) }
        if (todo.isEmpty()) return false
        val opened = x.isForeground() && runCatching {
            ctx.startActivity(Intent(ctx, MainActivity::class.java)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP)
                .putExtra(Notifier.EXTRA_TAB, "permissions:$ITEM"))
        }.isSuccess
        if (!opened) {
            if (!x.notifier.canAsk()) return false // 通知发不出去：什么也没问到，不记
            x.notifier.permissionNeeded(label, ITEM)
        }
        sp.edit().apply { todo.forEach { putLong("asked.$it", build) } }.apply()
        return true
    }
}
