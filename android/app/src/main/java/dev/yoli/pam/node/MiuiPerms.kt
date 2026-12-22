// 小米 / Redmi / POCO（MIUI、HyperOS）专属的开关：「后台弹出界面」（默认拒，Familiar 从后台打开拼多多等 App 会被静默拦下）、
// 「锁屏显示」（默认拒，锁屏上弹不出界面）与「自启动」。首次打开的引导页（ui/PermGuideHost.kt）列一项 PermGuide.MIUI_POPUP
// （和通知类短信在同一页，一次开齐），权限页各有一行；
// 允许后系统还会按「Familiar → 目标 App」弹「Familiar 想要打开 X」（关联启动），那个由用户自己点「始终允许」，Familiar 不替点。
// 规则部分是纯逻辑，测试：android/app/src/test/java/dev/yoli/pam/node/MiuiPermsTest.kt
package dev.yoli.pam.node

import android.app.AppOpsManager
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Process
import android.provider.Settings

object MiuiPerms {
    /** MIUI 的「后台弹出界面」appop（AppOpsManager 里没有公开常量） */
    const val OP_BACKGROUND_START_ACTIVITY = 10021
    /** MIUI 的「锁屏显示」appop（默认拒） */
    const val OP_LOCKSCREEN = 10020
    const val SECURITY_CENTER = "com.miui.securitycenter"
    const val ACTION_PERM_EDITOR = "miui.intent.action.APP_PERM_EDITOR"
    /** 应用权限编辑页（「后台弹出界面」在这页），新旧系统类名不同，按顺序试 */
    val PERM_EDITORS = listOf(
        "com.miui.permcenter.permissions.PermissionsEditorActivity",
        "com.miui.permcenter.permissions.AppPermissionsEditorActivity",
    )

    fun isMiui(manufacturer: String?, brand: String?, miuiVersion: String?, hyperOsVersion: String?): Boolean =
        listOf(manufacturer, brand).any { it?.trim()?.lowercase() in setOf("xiaomi", "redmi", "poco") } ||
            !miuiVersion.isNullOrBlank() || !hyperOsVersion.isNullOrBlank()

    fun isMiui(): Boolean = isMiui(Build.MANUFACTURER, Build.BRAND, prop("ro.miui.ui.version.name"), prop("ro.mi.os.version.name"))

    /** HyperOS：通知类短信、锁屏显示、后台弹出界面不在应用权限页首屏，要点「其他权限」再滑到「设置相关」。
     *  那一页（com.miui.permcenter.settings.OtherPermissionsActivity）要系统签名权限才能打开，应用只能跳到应用权限页、写清路径 */
    fun isHyperOs(): Boolean = !prop("ro.mi.os.version.name").isNullOrBlank()

    /** appop 取值 → 允没允许；读不到（不是 MIUI、接口变了）为 null */
    fun allowed(mode: Int?): Boolean? = when (mode) {
        null -> null
        AppOpsManager.MODE_ALLOWED -> true
        else -> false
    }

    /** 「后台弹出界面」开没开；null = 读不到 */
    fun backgroundPopupAllowed(ctx: Context): Boolean? = opAllowed(ctx, OP_BACKGROUND_START_ACTIVITY)

    /** 「锁屏显示」开没开（到点提醒、来电类界面在锁屏上弹出要它）；null = 读不到 */
    fun lockscreenAllowed(ctx: Context): Boolean? = opAllowed(ctx, OP_LOCKSCREEN)

    private fun opAllowed(ctx: Context, op: Int): Boolean? {
        if (!isMiui()) return null
        val mode = runCatching {
            val ops = ctx.getSystemService(Context.APP_OPS_SERVICE) as AppOpsManager
            AppOpsManager::class.java.getMethod("checkOpNoThrow", Int::class.javaPrimitiveType, Int::class.javaPrimitiveType, String::class.java)
                .invoke(ops, op, Process.myUid(), ctx.packageName) as Int
        }.getOrNull()
        return allowed(mode)
    }

    /** 跳到 Familiar 的小米应用权限页（「后台弹出界面」在这页）；都打不开就退到应用信息页 */
    fun openPopupSettings(ctx: Context) {
        val pkg = ctx.packageName
        val tries = PERM_EDITORS.map { Intent(ACTION_PERM_EDITOR).setClassName(SECURITY_CENTER, it) } +
            Intent(ACTION_PERM_EDITOR).setPackage(SECURITY_CENTER)
        for (i in tries) {
            if (runCatching { ctx.startActivity(i.putExtra("extra_pkgname", pkg).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }.isSuccess) return
        }
        runCatching { ctx.startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:$pkg")).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }
    }

    private fun prop(key: String): String? = runCatching {
        Class.forName("android.os.SystemProperties").getMethod("get", String::class.java).invoke(null, key) as? String
    }.getOrNull()
}
