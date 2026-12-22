// 权限变化不等回前台（A16）：通知使用权、通知权限、小米「通知类短信」、照片位置这些在系统设置里改了不会杀进程，也不会触发 onResume，
// 以前要等用户再打开 App 才报给 Core。前台服务活着时每分钟比一次快照，变了就重报权限 + 数据源授权、重挂采集器（顺带按新范围重跑回填）。
// 用法：CoreService.onCreate 里 PermWatch.run(scope, app)；比较是纯逻辑，测试：android/app/src/test/java/dev/yoli/pam/service/PermWatchTest.kt
package dev.yoli.pam.service

import android.content.Context
import dev.yoli.pam.App
import dev.yoli.pam.diag.AppLog
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

object PermWatch {
    const val INTERVAL_MS = 60_000L

    /** 变了的项（新增、删掉、值不同），按键排序；空 = 没变 */
    fun diff(prev: Map<String, String>?, now: Map<String, String>): List<String> {
        if (prev == null) return emptyList()
        return (prev.keys + now.keys).filter { prev[it] != now[it] }.sorted()
    }

    fun snapshot(ctx: Context): Map<String, String> = dev.yoli.pam.ui.SysPerms.report(ctx) + mapOf(
        "miui_notif_sms" to (dev.yoli.pam.node.SmsAccess.miuiNotifSmsAllowed(ctx)?.toString() ?: "-"),
        "media_access" to dev.yoli.pam.node.MediaRows.access(ctx),
        "media_location" to (androidx.core.content.ContextCompat.checkSelfPermission(ctx, android.Manifest.permission.ACCESS_MEDIA_LOCATION) ==
            android.content.pm.PackageManager.PERMISSION_GRANTED).toString(),
    )

    fun run(scope: CoroutineScope, app: Context) = scope.launch(Dispatchers.Default) {
        var last: Map<String, String>? = null
        while (isActive) {
            runCatching { dev.yoli.pam.notify.ListenerBind.ensure(app, "定时检查") }
            val now = runCatching { snapshot(app) }.getOrNull()
            if (now != null) {
                val changed = diff(last, now)
                if (changed.isNotEmpty()) {
                    AppLog.i("Perm", "授权变化：${changed.joinToString(",")}")
                    runCatching {
                        val g = App.graph
                        g.reportPermissions(); g.reportCapabilities()
                        dev.yoli.pam.node.DataSourceWatchers.syncLater(app)
                    }
                }
                last = now
            }
            delay(INTERVAL_MS)
        }
    }
}
