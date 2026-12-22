// 本地提醒到点（ReminderStore 用 AlarmManager 挂的 PendingIntent 打到这里；Manifest 已声明，exported=false）。
// 用法：不直接调；ReminderStore.fire 发通知、重复的挂下一次、一次性的标 fired，并向数据源 reminders 报 event=fired。
// 写 SharedPreferences 和挂闹钟都很快，直接在 onReceive 里做，不开 goAsync。
package dev.yoli.pam.node

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent

class ReminderReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action != ReminderStore.ACTION_FIRE) return
        val id = intent.getStringExtra(ReminderStore.EXTRA_ID) ?: intent.data?.host ?: return
        ReminderStore.fire(context.applicationContext, id)
    }
}
