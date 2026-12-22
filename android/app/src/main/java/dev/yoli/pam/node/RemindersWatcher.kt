// 提醒主动上报（数据源 reminders）：变更都是 Familiar 自己写的，ReminderStore 每次 created / updated / snoozed / dismissed / fired 时直接 DataSources.publish。
// 用法：DataSourceWatchers 按开关调 start / stop；这里不用挂监听，start 时把 scheduled 的提醒重挂一遍，确保进程被杀、系统清过登记后仍会到点。
// 上报条目和 reminder.list 单条同形，另加 event、timestamp_local；开关关着时 DataSources.publish 自己丢弃。
package dev.yoli.pam.node

import android.content.Context

object RemindersWatcher : DataWatcher {
    override val source = DataSources.Source.Reminders

    override fun start(ctx: Context) = ReminderStore.restoreAll(ctx.applicationContext)

    /** 关上报不等于关提醒：提醒照常到点，只是 DataSources.publish 看到开关关着不再报给 Core；没有监听要摘，所以什么都不做 */
    override fun stop(ctx: Context) = Unit
}
