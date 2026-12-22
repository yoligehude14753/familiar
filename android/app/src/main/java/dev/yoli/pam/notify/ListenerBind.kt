// 通知监听的绑定保障：授权开着就必须绑上。系统把「已授权」和「服务已绑定」分开记，换包、被杀、厂商省电之后常见「开关亮着、服务没绑」，
// 光 requestRebind 在系统以为已绑定时是空操作，所以重绑不成就把组件先禁用再启用（逼系统重新走一遍绑定）。
// 每次启动、回前台、每分钟、15 分钟兜底 Worker、datasource.heal、换包广播都走同一个入口 [ensure]；决策是纯函数 [next]。
package dev.yoli.pam.notify

import android.content.Context
import android.content.pm.PackageManager
import android.service.notification.NotificationListenerService
import dev.yoli.pam.diag.AppLog
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withTimeoutOrNull

object ListenerBind {
    enum class Step { None, Rebind, Toggle }

    const val TOGGLE_GAP_MS = 10 * 60_000L
    private const val REBIND_WAIT_MS = 5_000L
    private const val TOGGLE_WAIT_MS = 8_000L

    /** 没授权或已绑上：不动；换包后第一次：直接切组件；其余先 requestRebind，不成再切（两次切之间隔 [TOGGLE_GAP_MS]，force 不受限） */
    fun next(granted: Boolean, bound: Boolean, replaced: Boolean, rebindTried: Boolean, lastToggleAt: Long, now: Long, force: Boolean): Step = when {
        !granted || bound -> Step.None
        replaced -> Step.Toggle
        !rebindTried -> Step.Rebind
        force || now - lastToggleAt >= TOGGLE_GAP_MS || lastToggleAt > now -> Step.Toggle
        else -> Step.None
    }

    /** 报给 Core 的 notifications_access：开着但没绑上是 not_running（nodes_rpc.PERMISSION_STATES） */
    fun wire(granted: Boolean, bound: Boolean): String = when {
        !granted -> "denied"
        bound -> "granted"
        else -> "not_running"
    }

    private val scope = kotlinx.coroutines.CoroutineScope(kotlinx.coroutines.SupervisorJob() + kotlinx.coroutines.Dispatchers.Default)
    fun kick(ctx: Context, why: String) { scope.launch { runCatching { ensure(ctx, why) } } }

    private val lock = Mutex()
    private fun prefs(ctx: Context) = ctx.applicationContext.getSharedPreferences("pam_listener_bind", Context.MODE_PRIVATE)
    fun bound(): Boolean = NotificationListener.connected.value

    private fun updateTime(ctx: Context): Long =
        runCatching { ctx.packageManager.getPackageInfo(ctx.packageName, 0).lastUpdateTime }.getOrDefault(0L)

    /** 保证绑上；返回结束时是否绑着。重入安全（同一时刻只跑一个） */
    suspend fun ensure(ctx: Context, why: String, force: Boolean = false): Boolean = lock.withLock {
        val app = ctx.applicationContext
        val p = prefs(app)
        var rebindTried = false
        repeat(2) {
            val granted = SystemPerms.isListenerGranted(app)
            val replaced = p.getLong("seen_update", -1L) != updateTime(app)
            val step = next(granted, bound(), replaced, rebindTried, p.getLong("toggle_at", 0L), System.currentTimeMillis(), force)
            if (step == Step.None) return@repeat
            AppLog.i("PamNotify", "监听没绑上（$why），$step")
            val cn = SystemPerms.listenerComponent(app)
            if (step == Step.Rebind) {
                rebindTried = true
                runCatching { NotificationListenerService.requestRebind(cn) }
                withTimeoutOrNull(REBIND_WAIT_MS) { NotificationListener.connected.first { it } }
            } else {
                val pm = app.packageManager
                runCatching {
                    pm.setComponentEnabledSetting(cn, PackageManager.COMPONENT_ENABLED_STATE_DISABLED, PackageManager.DONT_KILL_APP)
                    pm.setComponentEnabledSetting(cn, PackageManager.COMPONENT_ENABLED_STATE_ENABLED, PackageManager.DONT_KILL_APP)
                    runCatching { NotificationListenerService.requestRebind(cn) }
                }
                p.edit().putLong("toggle_at", System.currentTimeMillis()).putLong("seen_update", updateTime(app))
                    .putInt("toggles", p.getInt("toggles", 0) + 1).apply()
                withTimeoutOrNull(TOGGLE_WAIT_MS) { NotificationListener.connected.first { it } }
            }
        }
        val ok = bound()
        p.edit().putString("last", if (ok) "bound" else "unbound").putLong("last_at", System.currentTimeMillis()).apply()
        runCatching { dev.yoli.pam.App.graphIfBuilt()?.reportPermissions() }
        ok
    }
}
