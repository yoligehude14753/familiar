// 主动上报数据源 geofences：事件本身在 GeofenceReceiver 里发（DataSources.publish("geofences", …)，开关关着时 DataSources 直接丢）。
// 这里只负责开关打开时确认已登记的围栏都挂在系统上（GeofenceStore.restoreAll，先摘再挂，幂等；缺定位权限时什么都不做）。
// stop 不摘围栏：围栏是 geofence.set 设的提醒，关掉上报开关后本地通知照常。
package dev.yoli.pam.node

import android.content.Context

object GeofencesWatcher : DataWatcher {
    override val source = DataSources.Source.Geofences

    override fun start(ctx: Context) = GeofenceStore.restoreAll(ctx)

    override fun stop(ctx: Context) {}
}
