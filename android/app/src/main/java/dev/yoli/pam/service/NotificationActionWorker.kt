// 通知按钮动作（回复 / 批准 / 拒绝）的兜底执行：前台服务起不来时交给 WorkManager 加急任务跑（specs/notifications-delivery.md §3.2 f）。
// 不在广播 goAsync 里跑（回复最长约 70 s，超过广播时限），也不让没进前台的服务带着动作跑（会被系统按后台服务回收）。
// 用法：NotificationActionWorker.enqueue(ctx, intent)；intent 是 NotificationActionReceiver 转交给 CoreService 的那个。
package dev.yoli.pam.service

import android.content.Context
import android.content.Intent
import androidx.work.CoroutineWorker
import androidx.work.Data
import androidx.work.ForegroundInfo
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.OutOfQuotaPolicy
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import dev.yoli.pam.App
import dev.yoli.pam.R
import dev.yoli.pam.tr

/** WorkManager 的 Data 整份不能超过 10 KB，超了 build() 会抛异常（在广播 / 服务回调里直接崩进程）。回复正文是用户随便粘的，先量一下 */
object ActionPayload {
    const val MAX_BYTES = 8_000
    fun fits(parts: List<String?>): Boolean = parts.sumOf { (it ?: "").toByteArray(Charsets.UTF_8).size } <= MAX_BYTES
}

class NotificationActionWorker(ctx: Context, params: WorkerParameters) : CoroutineWorker(ctx, params) {
    override suspend fun doWork(): Result {
        val d = inputData
        val i = Intent(d.getString(K_ACTION) ?: return Result.success()).apply {
            putExtra(Notifier.EXTRA_KIND, d.getInt(Notifier.EXTRA_KIND, 0))
            STR_KEYS.forEach { k -> d.getString(k)?.let { putExtra(k, it) } }
        }
        App.graph.client.start()
        App.graph.actions.run(i)
        return Result.success()
    }

    /** Android 12 以下加急任务以前台服务方式跑，要一条通知；用常驻通知那一条 */
    override suspend fun getForegroundInfo(): ForegroundInfo =
        ForegroundInfo(Notifier.ID_CONN, App.graph.notifier.connection(tr(R.string.connecting)))

    companion object {
        private const val K_ACTION = "action"
        private val STR_KEYS = listOf(Notifier.EXTRA_SESSION, Notifier.EXTRA_TEXT, Notifier.EXTRA_MESSAGE, Notifier.EXTRA_APPROVAL)

        /** 排进加急任务；内容太大放不进去返回 false（调用方走 [enqueueOrFail]） */
        fun enqueue(ctx: Context, src: Intent): Boolean {
            if (!ActionPayload.fits(STR_KEYS.map { src.getStringExtra(it) })) return false
            val data = Data.Builder().putString(K_ACTION, src.action).putInt(Notifier.EXTRA_KIND, src.getIntExtra(Notifier.EXTRA_KIND, 0))
            STR_KEYS.forEach { k -> src.getStringExtra(k)?.let { data.putString(k, it) } }
            WorkManager.getInstance(ctx).enqueue(
                OneTimeWorkRequestBuilder<NotificationActionWorker>()
                    .setExpedited(OutOfQuotaPolicy.RUN_AS_NON_EXPEDITED_WORK_REQUEST)
                    .setInputData(data.build())
                    .build(),
            )
            return true
        }

        /** 放不进去就照实告诉用户这句没发出去（点通知回主聊天，原话预填好），不崩 */
        fun enqueueOrFail(ctx: Context, src: Intent) {
            if (enqueue(ctx, src)) return
            val kind = Notifier.Kind.byId(src.getIntExtra(Notifier.EXTRA_KIND, 0)) ?: Notifier.Kind.Other
            runCatching { App.graph.notifier.replyFailed(kind, src.getStringExtra(Notifier.EXTRA_SESSION) ?: "main", src.getStringExtra(Notifier.EXTRA_TEXT).orEmpty()) }
        }
    }
}
