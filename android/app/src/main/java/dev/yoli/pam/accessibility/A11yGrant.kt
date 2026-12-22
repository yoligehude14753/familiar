// 持有 WRITE_SECURE_SETTINGS 时 Familiar 自己打开无障碍服务，不用用户去系统设置点开关（Mika 的「替我打开无障碍」同一做法：
// 写 ENABLED_ACCESSIBILITY_SERVICES + ACCESSIBILITY_ENABLED）。这个权限是 development 级，App 申请不到，只能由 shell 授予一次：
// 电脑上 `ops/android_grant_secure.sh`（adb shell pm grant <包名> android.permission.WRITE_SECURE_SETTINGS），覆盖安装、OTA 后仍在，卸载才没。
// 小米 / HyperOS 上 pm grant 要先开开发者选项里的「USB 调试（安全设置）」。由 Familiar 自己写设置也绕开了 Android 13+ 的「受限制的设置」。
// 没这个权限时什么都不做，仍走引导页 / 权限页跳系统设置。
// 用户在系统设置里亲手关掉的（服务收到 onUnbind）记 declined，之后启动不再自动打开；在 Familiar 里再点「去开启」或服务重新连上就清掉。
// 官方版（SystemGrantPolicy.userOnlySystemGrants）只读状态：下面每个会写系统设置的入口都直接返回，授权和撤销由用户在系统设置里完成。
// 测试：android/app/src/test/java/dev/yoli/pam/accessibility/A11yGrantTest.kt
package dev.yoli.pam.accessibility

import android.content.Context
import android.content.pm.PackageManager
import android.provider.Settings
import dev.yoli.pam.SystemGrantPolicy
import kotlinx.coroutines.sync.withLock

object A11yGrant {
    const val WRITE_SECURE_SETTINGS = "android.permission.WRITE_SECURE_SETTINGS"
    private const val PREFS = "a11y_recovery"
    private const val KEY_DECLINED = "user_declined"

    fun canWriteSecure(ctx: Context): Boolean =
        ctx.checkSelfPermission(WRITE_SECURE_SETTINGS) == PackageManager.PERMISSION_GRANTED

    fun component(pkg: String) = "$pkg/${PamAccessibilityService::class.java.name}"

    /** 把 [component] 加进冒号分隔的原值，别的服务原样保留；已经在（全名或 `pkg/.类名` 短名）就不动。`settings get` 对没写过的项给 "null" */
    fun withService(raw: String?, component: String): String {
        val list = raw?.trim().orEmpty().takeUnless { it == "null" }.orEmpty().split(':').map { it.trim() }.filter { it.isNotEmpty() }
        val pkg = component.substringBefore('/')
        val cls = component.substringAfter('/')
        if (!AccessibilityRecovery.isRevokedIn(list.joinToString(":"), pkg, cls)) return list.joinToString(":")
        return (list + component).joinToString(":")
    }

    /** 启动时要不要替用户打开：开过、现在不在列表里（强行停止 / 一键清理会被系统删掉）、不是用户亲手关的、有权限 */
    fun shouldRestore(everGranted: Boolean, listed: Boolean, declined: Boolean, canWrite: Boolean): Boolean =
        canWrite && everGranted && !listed && !declined

    fun declined(ctx: Context): Boolean = prefs(ctx).getBoolean(KEY_DECLINED, false)

    fun markDeclined(ctx: Context) {
        prefs(ctx).edit().putBoolean(KEY_DECLINED, true).apply()
        runCatching { dev.yoli.pam.hands.shell.ShellChannel.sendRestoreWish(ctx) } // 用户亲手关的：助手拉 Familiar 起来时也不替他开
    }

    fun clearDeclined(ctx: Context) {
        if (!declined(ctx)) return
        prefs(ctx).edit().putBoolean(KEY_DECLINED, false).apply()
        runCatching { dev.yoli.pam.hands.shell.ShellChannel.sendRestoreWish(ctx) }
    }

    /** 有权限就把 Familiar 的服务写进系统设置并返回 true（已经开着也算）；没权限或写失败返回 false，调用方退回跳系统设置 */
    fun enableSelf(ctx: Context): Boolean {
        if (SystemGrantPolicy.userOnlySystemGrants || !canWriteSecure(ctx)) return false
        return runCatching {
            val cr = ctx.contentResolver
            val current = Settings.Secure.getString(cr, Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES)
            val next = withService(current, component(ctx.packageName))
            if (next != current) Settings.Secure.putString(cr, Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES, next)
            Settings.Secure.putInt(cr, Settings.Secure.ACCESSIBILITY_ENABLED, 1)
            dropShortcut(ctx)
            clearDeclined(ctx)
            true
        }.getOrDefault(false)
    }

    /** 系统的无障碍快捷方式（悬浮按钮 / 导航栏按钮 / 音量键）登记在这两项里，冒号分隔；Familiar 列在里面时屏幕边上常驻一个半截的 Familiar 图标，
     *  点了也没用（服务不收按钮事件）。这两项是 @hide 键，读不到按没有处理 */
    val SHORTCUT_KEYS = listOf("accessibility_button_targets", "accessibility_shortcut_target_service")

    /** 从冒号分隔的原值里去掉 Familiar 的服务（全名或短名），别的原样保留 */
    fun withoutService(raw: String?, pkg: String): String =
        raw?.trim().orEmpty().takeUnless { it == "null" }.orEmpty().split(':').map { it.trim() }
            .filter { it.isNotEmpty() && !dev.yoli.pam.node.PermGuide.a11yOn(it, pkg) }.joinToString(":")

    /** 系统现在给 Familiar 挂着无障碍快捷方式没有 */
    fun shortcutShown(ctx: Context): Boolean = SHORTCUT_KEYS.any { k ->
        runCatching { dev.yoli.pam.node.PermGuide.a11yOn(Settings.Secure.getString(ctx.contentResolver, k), ctx.packageName) }.getOrDefault(false)
    }

    /** 有权限就把 Familiar 从无障碍快捷方式里摘掉（bugs-0.3.9.2 P5）；没权限时权限页提示用户去无障碍页关「快捷方式」 */
    fun dropShortcut(ctx: Context) {
        if (SystemGrantPolicy.userOnlySystemGrants || !canWriteSecure(ctx)) return
        val cr = ctx.contentResolver
        for (k in SHORTCUT_KEYS) runCatching {
            val raw = Settings.Secure.getString(cr, k)
            if (dev.yoli.pam.node.PermGuide.a11yOn(raw, ctx.packageName)) Settings.Secure.putString(cr, k, withoutService(raw, ctx.packageName))
        }
    }

    /** App 启动时调：被系统吊销的（开过、没被用户关）自动补回；顺带摘掉无障碍快捷方式 */
    fun restoreIfRevoked(ctx: Context) {
        if (SystemGrantPolicy.userOnlySystemGrants) return
        dropShortcut(ctx)
        val restore = shouldRestore(
            everGranted = AccessibilityRecovery.hasEverBeenGranted(ctx),
            listed = AccessibilityRecovery.isListed(ctx),
            declined = declined(ctx),
            canWrite = canWriteSecure(ctx),
        )
        if (restore) enableSelf(ctx)
    }

    /**
     * 无障碍服务没连着（被从列表里拿掉，或在列表里却没绑定——进程被杀后系统当它崩溃了）时修一次：先等 3 秒看系统自己连不连，
     * 再从列表里去掉、停 1 秒（第二次 2 秒）、加回，等 8 秒连上；最多 2 次（照 Mika AccessibilityRepair，数字在 hands/shell/HelperRestore.kt）。
     * 自己有修改系统设置的授权就自己写，没有就经 [sh]（shell 助手）写。返回最后连上没有。
     */
    suspend fun repairIfUnbound(ctx: Context, sh: dev.yoli.pam.shell.IPamShell? = null): Boolean {
        val rp = dev.yoli.pam.hands.shell.A11yRepair
        fun connected() = PamAccessibilityService.get() != null
        fun eligible() = rp.eligible(connected(), AccessibilityRecovery.hasEverBeenGranted(ctx), declined(ctx),
            ctx.getSystemService(android.os.UserManager::class.java)?.isUserUnlocked != false, canWriteSecure(ctx) || sh != null)
        suspend fun waitConnected(ms: Long): Boolean = kotlinx.coroutines.withTimeoutOrNull(ms) {
            while (!connected()) kotlinx.coroutines.delay(200)
            true
        } ?: false
        if (SystemGrantPolicy.userOnlySystemGrants || !eligible()) return connected()
        if (waitConnected(rp.GRACE_MS) || !eligible()) return connected()
        return repairLock.withLock {
            for (attempt in 1..rp.MAX_ATTEMPTS) {
                if (attempt > 1) {
                    kotlinx.coroutines.delay(rp.BACKOFF_MS * (attempt - 1))
                    if (!eligible()) return@withLock connected()
                }
                val ok = runCatching { rewrite(ctx, sh, rp.GAP_MS * attempt) }.getOrDefault(false)
                if (ok && waitConnected(rp.CONNECT_TIMEOUT_MS)) return@withLock true
            }
            connected()
        }
    }

    private val repairLock = kotlinx.coroutines.sync.Mutex()

    /** 把 Familiar 的服务从列表里去掉、停 [gapMs]、再加回并打开总开关；别的服务原样保留 */
    private suspend fun rewrite(ctx: Context, sh: dev.yoli.pam.shell.IPamShell?, gapMs: Long): Boolean {
        val key = Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES
        val pkg = ctx.packageName
        val current = Settings.Secure.getString(ctx.contentResolver, key)
        val without = withoutService(current, pkg)
        val with = withService(without, component(pkg))
        fun put(value: String): Boolean =
            if (canWriteSecure(ctx)) Settings.Secure.putString(ctx.contentResolver, key, value)
            else sh?.runCommand("settings put secure $key '$value'")?.getInt("exitCode", -1) == 0
        if (dev.yoli.pam.node.PermGuide.a11yOn(current, pkg)) {
            if (!put(without)) return false
            kotlinx.coroutines.delay(gapMs)
        }
        if (!put(with)) return false
        return if (canWriteSecure(ctx)) Settings.Secure.putInt(ctx.contentResolver, Settings.Secure.ACCESSIBILITY_ENABLED, 1)
        else sh?.runCommand("settings put secure accessibility_enabled 1")?.getInt("exitCode", -1) == 0
    }

    private fun prefs(ctx: Context) = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
}
