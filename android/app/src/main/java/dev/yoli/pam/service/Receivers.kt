// 开机自启（BOOT_COMPLETED / MY_PACKAGE_REPLACED）与通知内动作（直接回复、拒绝 / 批准、划掉）。
// 照 Muse HatchBootReceiver、NotificationReplyReceiver、AgentApprovalActionReceiver、HatchNotificationDismissReceiver：
// 按钮广播只判应用锁、先更新通知，再把动作交给前台服务 CoreService 执行（NotificationReplyService 的做法，specs/notifications-delivery.md §3.2 f）。
package dev.yoli.pam.service

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import androidx.core.app.RemoteInput
import dev.yoli.pam.App
import dev.yoli.pam.R
import kotlinx.coroutines.launch

class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action != Intent.ACTION_BOOT_COMPLETED && intent.action != Intent.ACTION_MY_PACKAGE_REPLACED) return
        dev.yoli.pam.diag.AppLog.i("Boot", intent.action ?: "")
        if (dev.yoli.pam.diag.CrashGuard.safeMode) { dev.yoli.pam.diag.CrashGuard.notifyBlocked(context); return } // 崩溃频发安全模式：开机不拉服务，发通知说明
        KeepAliveWorker.schedule(context)
        CoreService.start(context)
        runCatching { dev.yoli.pam.node.GeofenceStore.restoreAll(context) } // 重启 / 覆盖安装会清掉系统里的围栏登记（node/LocationCommands.kt）
        runCatching { dev.yoli.pam.node.ReminderStore.restoreAll(context) } // 重启 / 覆盖安装会清掉 AlarmManager 里的本地提醒（node/ReminderCommands.kt）
        // 重启、升级都会带走手机助手（升级后 APK 换了路径，旧助手跟着退出）：配对过就在广播时限内用新 APK 把它连回来（照 Mika BootRestoreHandler）
        val pending = goAsync()
        kotlinx.coroutines.CoroutineScope(kotlinx.coroutines.Dispatchers.IO).launch {
            try {
                val back = runCatching { dev.yoli.pam.hands.shell.ShellChannel.restoreAfterBoot(context) }.getOrDefault(false)
                dev.yoli.pam.diag.AppLog.i("Boot", "helper restore after ${intent.action}: $back")
            } finally { pending.finish() }
        }
    }
}

class NotificationActionReceiver : BroadcastReceiver() {
    companion object {
        const val ACTION_REPLY = "dev.yoli.pam.REPLY"
        const val ACTION_DISMISS = "dev.yoli.pam.DISMISS"
        const val ACTION_HAND_BACK = "dev.yoli.pam.HAND_BACK" // 手机任务交给用户那一步做好了：点「好了」交还
        const val ACTION_PHONE_STOP = "dev.yoli.pam.PHONE_STOP" // 「Familiar 正在操作」常驻通知上的停止：停下手机上 Familiar 交办的任务
    }

    override fun onReceive(context: Context, intent: Intent) {
        if (dev.yoli.pam.diag.CrashGuard.safeMode) return
        val n = App.graph.notifier
        val locked = NotifyPrefs.appLocked(context)
        when (intent.action) {
            ACTION_HAND_BACK -> intent.getStringExtra(Notifier.EXTRA_RUN)?.let { dev.yoli.pam.hands.PhoneTaskRunner.handBack(it) }
            ACTION_PHONE_STOP -> dev.yoli.pam.hands.PhoneTaskRunner.cancel(null, context.getString(R.string.phone_step_stop_notification))
            ACTION_DISMISS -> intent.getStringExtra(Notifier.EXTRA_APPROVAL)?.let { n.approvalDismissed(it.ifEmpty { null }) }
                ?: n.dismissed(intent.getIntExtra(Notifier.EXTRA_KIND, 0), intent.getStringExtra(Notifier.EXTRA_SESSION))
            ACTION_REPLY -> {
                val kind = Notifier.Kind.byId(intent.getIntExtra(Notifier.EXTRA_KIND, 0)) ?: Notifier.Kind.Other
                val sid = intent.getStringExtra(Notifier.EXTRA_SESSION) ?: "main"
                if (locked) { n.replyLocked(kind, sid); return }
                val text = RemoteInput.getResultsFromIntent(intent)?.getCharSequence(Notifier.KEY_REPLY)?.toString()?.trim()
                if (text.isNullOrEmpty()) return
                n.appendMine(kind, sid, text)
                handOff(context, Intent(intent).apply { putExtra(Notifier.EXTRA_TEXT, text) })
            }
        }
    }

    /** 交给前台服务执行；点通知按钮属于后台启动 FGS 的豁免。真被拦了交给加急 Worker（回复最长约 70 s，超过广播时限，不在 goAsync 里跑）。 */
    private fun handOff(context: Context, src: Intent) {
        val svc = Intent(context, CoreService::class.java).apply {
            action = src.action
            src.extras?.let { putExtras(it) }
        }
        val ok = runCatching { CoreService.launch(context, svc) }.isSuccess
        if (!ok) NotificationActionWorker.enqueueOrFail(context, svc)
    }
}
