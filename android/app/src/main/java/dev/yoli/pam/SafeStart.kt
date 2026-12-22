// 出处：nanoMuse android/src/android/app/src/main/java/com/openminis/app/share/ShareHandoffPolicy.kt（GPL-3.0-or-later，commit f86708a）
// 拉起主界面的降级阶梯：vivo / OriginOS 自由窗口下带 NEW_TASK | CLEAR_TOP 的 startActivity 会在系统侧
// VivoActivityStarterImpl.generateLaunchFreeFormOption 里 NPE，异常回到我们主线程就把 App 带崩。
// 先按原 flags 启动，抛了就去掉 CLEAR_TOP 只留 NEW_TASK 再试一次，还不行返回 false（调用方提示用户自己打开），本身从不抛。
package dev.yoli.pam

import android.content.Context
import android.content.Intent

object SafeStart {
    enum class Outcome { Launched, LaunchedViaFallback, Failed }

    /** 降级阶梯（纯逻辑，单测用）：primary 抛了试 fallback；两步都吞掉 Throwable，onError 自己抛了也吞掉 */
    fun ladder(primary: () -> Unit, fallback: () -> Unit, onError: (String, Throwable) -> Unit = { _, _ -> }): Outcome {
        try { primary(); return Outcome.Launched } catch (t: Throwable) { runCatching { onError("primary", t) } }
        try { fallback(); return Outcome.LaunchedViaFallback } catch (t: Throwable) { runCatching { onError("fallback", t) } }
        return Outcome.Failed
    }

    /** 启动 Activity；返回是否启动成功 */
    fun activity(ctx: Context, intent: Intent): Boolean = ladder(
        primary = { ctx.startActivity(intent) },
        fallback = {
            ctx.startActivity(Intent(intent).apply {
                flags = (flags and (Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP).inv()) or Intent.FLAG_ACTIVITY_NEW_TASK
            })
        },
        onError = { stage, t -> dev.yoli.pam.diag.AppLog.w("SafeStart", "startActivity $stage 失败", t) },
    ) != Outcome.Failed
}
