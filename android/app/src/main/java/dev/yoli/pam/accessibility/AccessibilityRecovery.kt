// 出处：nanoMuse android/src/android/app/src/main/java/com/openminis/app/accessibility/AccessibilityRecoveryManager.kt（GPL-3.0-or-later，commit f86708a）
// 只留「认出授权被吊销」：强行停止（设置里的「强行停止」、部分 ROM 的一键清理）会让系统把本服务从
// ENABLED_ACCESSIBILITY_SERVICES 里删掉，且不会自愈，用户得回「设置 → 无障碍」重开。
// nanoMuse 的 Shizuku 一键修复与对话框流程不搬（FAMILIAR 没有 Shizuku），这里只给状态，引导由权限页和命令错误文案给。
package dev.yoli.pam.accessibility

import android.content.Context
import android.provider.Settings

object AccessibilityRecovery {
    private const val PREFS = "a11y_recovery"
    private const val KEY_EVER_GRANTED = "ever_granted"

    enum class State { RUNNING, BINDING, REVOKED, NEVER_GRANTED }

    /** 本机装上后用户是否开过一次；用来区分「被吊销」和「从没开过」。 */
    fun hasEverBeenGranted(context: Context): Boolean =
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getBoolean(KEY_EVER_GRANTED, false)

    fun markGranted(context: Context) {
        val p = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        if (!p.getBoolean(KEY_EVER_GRANTED, false)) p.edit().putBoolean(KEY_EVER_GRANTED, true).apply()
        A11yGrant.clearDeclined(context)
    }

    /** 系统设置里还有没有本服务；读失败不算吊销。 */
    fun isListed(context: Context): Boolean = try {
        val enabled = Settings.Secure.getString(context.contentResolver, Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES)
        !isRevokedIn(enabled, context.packageName, PamAccessibilityService::class.java.name)
    } catch (_: Throwable) {
        true
    }

    fun state(context: Context): State = when {
        PamAccessibilityService.get() != null -> State.RUNNING
        isListed(context) -> State.BINDING
        hasEverBeenGranted(context) -> State.REVOKED
        else -> State.NEVER_GRANTED
    }

    /**
     * [enabledValue] 是冒号分隔的 ENABLED_ACCESSIBILITY_SERVICES 原值；不含本组件就是没开。
     * 系统改写时会把 `pkg/pkg.Class` 缩成 `pkg/.Class`，两种都认，大小写不敏感。
     */
    fun isRevokedIn(enabledValue: String?, pkg: String, serviceClass: String): Boolean {
        if (enabledValue.isNullOrBlank()) return true
        val fq = "$pkg/$serviceClass"
        val short = "$pkg/.${serviceClass.removePrefix("$pkg.")}"
        return enabledValue.split(':').none { entry ->
            val e = entry.trim()
            e.equals(fq, ignoreCase = true) || e.equals(short, ignoreCase = true)
        }
    }
}
