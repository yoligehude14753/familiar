// OTA 安装回执：Updater.commitSession 提交的 PackageInstaller 会话结果。要用户确认时系统给一个确认页 Intent，直接打开；
// 失败记日志交给 Updater.onSessionResult：被系统拒了（MIUI 12.5 一打开确认页就退出）退回 ACTION_VIEW 再试，其余按回执说原因、撤掉可安装标记；用户取消不提示。成功后进程会被新版替换。在 AndroidManifest 里注册，不导出。
package dev.yoli.pam.ota

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageInstaller
import android.os.Build
import android.util.Log

class InstallReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val status = intent.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE)
        if (status == PackageInstaller.STATUS_PENDING_USER_ACTION) {
            val confirm = if (Build.VERSION.SDK_INT >= 33) intent.getParcelableExtra(Intent.EXTRA_INTENT, Intent::class.java)
                          else @Suppress("DEPRECATION") intent.getParcelableExtra(Intent.EXTRA_INTENT)
            Updater.confirmLaunched()
            confirm?.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)?.let { runCatching { context.startActivity(it) }.onFailure { e -> Log.w("Updater", "打不开安装确认页", e) } }
            return
        }
        if (status != PackageInstaller.STATUS_SUCCESS) {
            val msg = intent.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE)
            Log.w("Updater", "安装失败 status=$status $msg")
            Updater.onSessionResult(context.applicationContext, status, msg) // 被系统拒了退回 ACTION_VIEW；用户在确认页点取消不算失败
        }
    }
}
