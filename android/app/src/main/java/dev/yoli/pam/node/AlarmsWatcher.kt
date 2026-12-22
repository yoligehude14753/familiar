// 闹钟主动上报（数据源 alarms，照 Muse BroadcastReceiverHost）：动态注册 AlarmManager.ACTION_NEXT_ALARM_CLOCK_CHANGED，系统下一个闹钟变了就报。
// 用法：DataSourceWatchers 按开关调 start / stop；首次 start 只记水位（下一个闹钟的 triggerTime），不报当前状态。
// 上报条目 {next_alarm_local, next_alarm_app} 和 alarm.list 的 next_system_alarm 同形；没有闹钟时 next_alarm_local 为 null。
package dev.yoli.pam.node

import android.app.AlarmManager
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import androidx.core.content.ContextCompat
import dev.yoli.pam.proto.jsonOf
import kotlinx.serialization.json.JsonObject

object AlarmsWatcher : DataWatcher {
    override val source = DataSources.Source.Alarms

    private const val KEY = "alarms"
    private var receiver: BroadcastReceiver? = null

    /** 系统下一个闹钟（所有 App 的）；没有返回 null。next_alarm_app 是设它的 App 包名，拿不到为 null */
    fun snapshot(ctx: Context): JsonObject? {
        val info = ctx.getSystemService(AlarmManager::class.java)?.nextAlarmClock ?: return null
        return jsonOf(
            "next_alarm_local" to NodeExecutor.iso(info.triggerTime),
            "next_alarm_app" to runCatching { info.showIntent?.creatorPackage }.getOrNull(),
        )
    }

    private fun triggerTime(ctx: Context): Long = ctx.getSystemService(AlarmManager::class.java)?.nextAlarmClock?.triggerTime ?: 0L

    @Synchronized override fun start(ctx: Context) {
        if (receiver != null) return
        val app = ctx.applicationContext
        DataSources.setCursor(app, KEY, triggerTime(app))
        val r = object : BroadcastReceiver() {
            override fun onReceive(c: Context, i: Intent) = check(app)
        }
        // 系统发的广播：要 RECEIVER_EXPORTED 才收得到（NOT_EXPORTED 只收本 App 的）
        ContextCompat.registerReceiver(app, r, IntentFilter(AlarmManager.ACTION_NEXT_ALARM_CLOCK_CHANGED), ContextCompat.RECEIVER_EXPORTED)
        receiver = r
    }

    @Synchronized override fun stop(ctx: Context) {
        receiver?.let { runCatching { ctx.applicationContext.unregisterReceiver(it) } }
        receiver = null
    }

    @Synchronized private fun check(ctx: Context) {
        val t = triggerTime(ctx)
        if (t == DataSources.cursor(ctx, KEY)) return
        DataSources.setCursor(ctx, KEY, t)
        DataSources.publish(KEY, listOf(snapshot(ctx) ?: jsonOf("next_alarm_local" to null, "next_alarm_app" to null)))
    }
}
