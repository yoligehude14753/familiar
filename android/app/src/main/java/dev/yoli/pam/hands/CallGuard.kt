// 来电 / 通话时手机任务停下（T-169，原则 9 不替用户做决定、原则 16）：响铃、通话中（含网络语音通话）时规划循环每步开头挂着等，
// 一下都不点，通话结束后提醒模型先看屏再接着做；来电界面所在的包进 PhoneGuard 的「不碰」名单，接听、挂断、静音都不替用户点。
// 判通话用 AudioManager.getMode（不要电话权限）。纯 Kotlin 的判定在 [CallGuard]，Android 读数在 [CallState]。
package dev.yoli.pam.hands

import android.content.Context
import android.media.AudioManager
import kotlinx.coroutines.delay

object CallGuard {
    /** 来电 / 通话界面所在的包（各家系统的来电页；拨号盘本身不在内，用户让 Familiar 查通话记录照常做） */
    val CALL_UI = setOf(
        "com.android.incallui", "com.google.android.incallui", "com.samsung.android.incallui", "com.huawei.incallui",
        "com.android.server.telecom", "com.oplus.incallui", "com.coloros.incallui", "com.vivo.incallui",
    )

    const val WAIT_NOTE = "手机来电了，Familiar 先停下，不碰接听和挂断，通话结束后接着做"
    const val RESUMED = "刚才手机来电 / 在通话，Familiar 停下了，一下都没点；现在通话结束了，页面可能变了，先看这一屏再接着做"
    const val UNTOUCHABLE = "这是来电 / 通话界面：接听、挂断由你自己决定，Familiar 不碰。通话结束后告诉我，我接着做。"

    /** AudioManager 的模式里算在打电话的：响铃、通话中、网络语音通话 */
    fun inCall(mode: Int): Boolean = mode == AudioManager.MODE_RINGTONE || mode == AudioManager.MODE_IN_CALL || mode == AudioManager.MODE_IN_COMMUNICATION

    fun callScreen(pkg: String?): Boolean = pkg != null && pkg in CALL_UI

    /**
     * 每步动手前：在通话就挂着等到通话结束（[busy] 每 [pollMs] 看一次），返回给模型的那句；没在通话返回 null。
     * 第一次要等时 [onWait] 推一句进展给聊天里的卡；被喊停当下返回 null（由循环照停）。
     */
    suspend fun hold(stop: StopSignal, busy: () -> Boolean, onWait: suspend (String) -> Unit = {}, pollMs: Long = 1_000, sleep: suspend (Long) -> Unit = { delay(it) }): String? {
        if (!busy()) return null
        runCatching { onWait(WAIT_NOTE) }
        while (stop.requested == null && busy()) sleep(pollMs)
        return if (stop.requested == null) RESUMED else null
    }
}

/** 这台手机此刻在不在打电话：音频模式在通话类，或主屏最上面是来电界面。 */
object CallState {
    fun busy(ctx: Context, topPackage: () -> String? = { null }): Boolean {
        val mode = runCatching { ctx.getSystemService(AudioManager::class.java)?.mode }.getOrNull() ?: AudioManager.MODE_NORMAL
        return CallGuard.inCall(mode) || CallGuard.callScreen(runCatching(topPackage).getOrNull())
    }
}
