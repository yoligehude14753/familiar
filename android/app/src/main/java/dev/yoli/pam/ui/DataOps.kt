// 恢复 / 重置换完库后（Core 推 data.replaced）：各页、ChatViewModel、缓存里都是旧数据，重启 App 全量重拉。
// 发起的这台自己在完成页之后重启（mine）；别的设备在前台就马上重启，在后台就等下次回前台（MainActivity.onStart）。
package dev.yoli.pam.ui

import android.app.Activity
import android.content.Context
import android.content.Intent
import dev.yoli.pam.AppLock
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlin.coroutines.resume

object DataOps {
    @Volatile var mine = false
    @Volatile private var pending = false

    /** 收到 data.replaced：发起的这台不管；返回要不要现在重启（false 时已记下，回前台再重启） */
    fun onReplaced(foreground: Boolean): Boolean {
        if (mine) return false
        if (!foreground) { pending = true; return false }
        return true
    }

    /** 回到前台：后台时别的设备恢复 / 重置过就重启 */
    fun takePending(): Boolean = pending.also { pending = false }

    /** 恢复、重置前在这台手机上过一次系统验证（R3-37，不看应用锁开没开）。取消、失败、正在弹别的验证 → false，不发请求 */
    suspend fun verify(act: Activity?): Boolean {
        if (act == null || AppLock.authenticating) return false
        return suspendCancellableCoroutine { k -> AppLock.authenticate(act, AppLock.Purpose.Toggle) { r -> if (k.isActive) k.resume(passes(r)) } }
    }

    /** 设备没设锁屏密码（NoCredential）没法验：放行，和 Mac 没设登录密码一样 */
    fun passes(r: AppLock.Result) = r == AppLock.Result.Success || r == AppLock.Result.NoCredential

    fun restartApp(ctx: Context) {
        val i = ctx.packageManager.getLaunchIntentForPackage(ctx.packageName)?.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TASK) ?: return
        ctx.startActivity(i)
        Runtime.getRuntime().exit(0)
    }
}
