// WorkManager 兜底：每 15 分钟检查一次；先试拉前台服务，被拦截就在 Worker 里短连 Core 30 s，
// 收补推事件（通知照常弹），然后断开（照搬 Muse NodeCommandFallbackWorker / AuraProactiveSyncWorker 的思路）。
package dev.yoli.pam.service

import android.content.Context
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import dev.yoli.pam.App
import dev.yoli.pam.net.ConnState
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.withTimeoutOrNull
import java.util.concurrent.TimeUnit

class KeepAliveWorker(ctx: Context, params: WorkerParameters) : CoroutineWorker(ctx, params) {
    override suspend fun doWork(): Result {
        if (dev.yoli.pam.diag.CrashGuard.safeMode) { dev.yoli.pam.diag.CrashGuard.notifyBlocked(applicationContext); return Result.success() } // 崩溃频发安全模式：不拉服务、不连，发通知说明
        val g = App.graph
        // 后台也跟上新版：Core 换了安装包却没重启（没有重连可借）时靠这一轮，最晚 15 分钟知道（ota/Updater.kt）
        runCatching { dev.yoli.pam.ota.Updater.check(g, auto = true) }
        runCatching { dev.yoli.pam.notify.ListenerBind.ensure(applicationContext, "保活 Worker") }
        if (CoreService.running) return Result.success()
        if (tryStartService()) return Result.success()
        // 前台服务起不来：短连收事件
        dev.yoli.pam.diag.AppLog.i("KeepAlive", "前台服务起不来，Worker 短连")
        g.client.start()
        val ok = withTimeoutOrNull(30_000) { g.client.state.first { it is ConnState.Connected } } != null
        if (ok) delay(25_000)
        if (!CoreService.running && !g.isForeground()) g.client.stop()
        return Result.success()
    }

    private fun tryStartService(): Boolean = try {
        androidx.core.content.ContextCompat.startForegroundService(
            applicationContext, android.content.Intent(applicationContext, CoreService::class.java),
        )
        true
    } catch (_: Exception) {
        false
    }

    companion object {
        private val net = Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build()

        fun schedule(ctx: Context) {
            WorkManager.getInstance(ctx).enqueueUniquePeriodicWork(
                "pam-keepalive", ExistingPeriodicWorkPolicy.KEEP,
                PeriodicWorkRequestBuilder<KeepAliveWorker>(15, TimeUnit.MINUTES).setConstraints(net).build(),
            )
        }

        fun enqueueNow(ctx: Context) {
            WorkManager.getInstance(ctx).enqueueUniqueWork(
                "pam-keepalive-now", ExistingWorkPolicy.REPLACE,
                OneTimeWorkRequestBuilder<KeepAliveWorker>().setConstraints(net).build(),
            )
        }

        fun cancel(ctx: Context) {
            WorkManager.getInstance(ctx).cancelUniqueWork("pam-keepalive")
        }
    }
}
