package dev.yoli.pam.hands.mika

import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager

/** App 名或包名 → 包名：先认包名，再按桌面显示名完全相等、包含。open_app 和前台核对（ForegroundGuard 解析 app_hint）用同一份，两处认的是同一个 App。 */
object AppResolve {
    fun resolve(ctx: Context, app: String): String? {
        val pm = ctx.packageManager
        val q = app.trim()
        if (q.isEmpty()) return null
        if (runCatching { pm.getPackageInfo(q, 0) }.isSuccess) return q
        val apps = launchableApps(pm, ctx.packageName)
        return apps.firstOrNull { it.second.equals(q, ignoreCase = true) }?.first
            ?: apps.firstOrNull { it.second.contains(q, ignoreCase = true) || q.contains(it.second, ignoreCase = true) && it.second.length >= 2 }?.first
    }

    /** 桌面上能打开的 App(包名,显示名),不含 Familiar 自己。 */
    private fun launchableApps(pm: PackageManager, ownPackage: String): List<Pair<String, String>> {
        val launcher = Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER)
        return pm.queryIntentActivities(launcher, 0)
            .map { it.activityInfo.packageName to it.loadLabel(pm).toString() }
            .filter { it.first != ownPackage }
            .distinctBy { it.first }
            .sortedBy { it.second }
    }
}
