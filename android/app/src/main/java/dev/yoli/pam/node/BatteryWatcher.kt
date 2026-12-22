// 主动上报「电量」源（Muse data_sources battery）：动态注册 ACTION_BATTERY_CHANGED / POWER_CONNECTED / POWER_DISCONNECTED。
// 用法：DataSourceWatchers 按开关 start / stop。电量跨 10% 档、充电状态变化、首次降到 15% 以下时各报一次；单条形状同 battery.get（DeviceCommands.battery）。
// 水位（上次报的档位 / 充电状态）存 DataSources.cursor，首次 start 只记水位不上报。动态注册的接收器只在进程活着时有效。
package dev.yoli.pam.node

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.os.BatteryManager
import androidx.core.content.ContextCompat
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive

object BatteryWatcher : DataWatcher {
    override val source = DataSources.Source.Battery
    private const val LOW = 15
    private const val CUR_BUCKET = "battery.bucket"
    private const val CUR_CHARGING = "battery.charging"
    /** 1 = 已报过低电量，回到 15% 以上再清 */
    private const val CUR_LOW = "battery.low"
    /** 1 = 水位已经记过 */
    private const val CUR_INIT = "battery.init"

    private var receiver: BroadcastReceiver? = null

    @Synchronized override fun start(ctx: Context) {
        if (receiver != null) return
        val app = ctx.applicationContext
        val r = object : BroadcastReceiver() {
            override fun onReceive(c: Context, i: Intent) = check(app, if (i.action == Intent.ACTION_BATTERY_CHANGED) i else null, initial = false)
        }
        val f = IntentFilter().apply {
            addAction(Intent.ACTION_BATTERY_CHANGED)
            addAction(Intent.ACTION_POWER_CONNECTED)
            addAction(Intent.ACTION_POWER_DISCONNECTED)
        }
        // 先记水位再挂：注册时粘性的 BATTERY_CHANGED 会立刻回调一次，和水位一致就不报
        check(app, null, initial = true)
        ContextCompat.registerReceiver(app, r, f, ContextCompat.RECEIVER_NOT_EXPORTED)
        receiver = r
    }

    @Synchronized override fun stop(ctx: Context) {
        receiver?.let { runCatching { ctx.applicationContext.unregisterReceiver(it) } }
        receiver = null
    }

    @Synchronized private fun check(ctx: Context, i: Intent?, initial: Boolean) {
        val b = i ?: ctx.registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED)) ?: return
        val level = b.getIntExtra(BatteryManager.EXTRA_LEVEL, -1)
        val scale = b.getIntExtra(BatteryManager.EXTRA_SCALE, 100)
        if (level < 0 || scale <= 0) return
        val pct = level * 100 / scale
        val status = b.getIntExtra(BatteryManager.EXTRA_STATUS, -1)
        val charging = status == BatteryManager.BATTERY_STATUS_CHARGING || status == BatteryManager.BATTERY_STATUS_FULL
        val bucket = (pct / 10).toLong()
        val chargingL = if (charging) 1L else 0L
        val low = pct < LOW

        val prevBucket = DataSources.cursor(ctx, CUR_BUCKET)
        val prevCharging = DataSources.cursor(ctx, CUR_CHARGING)
        val prevLow = DataSources.cursor(ctx, CUR_LOW) == 1L
        // 水位从没存过（首次开开关）：cursor 默认 0，和真实值比没意义，只记不报
        val fresh = initial || !hasCursor(ctx)
        DataSources.setCursor(ctx, CUR_BUCKET, bucket)
        DataSources.setCursor(ctx, CUR_CHARGING, chargingL)
        DataSources.setCursor(ctx, CUR_LOW, if (low) 1L else 0L)
        DataSources.setCursor(ctx, CUR_INIT, 1L)
        if (fresh) return

        val reason = when {
            chargingL != prevCharging -> if (charging) "charging_started" else "charging_stopped"
            low && !prevLow -> "low_battery"
            bucket != prevBucket -> "level_changed"
            else -> return
        }
        DataSources.publish(source.id, listOf(withReason(DeviceCommands.battery(ctx, b), reason)))
    }

    private fun hasCursor(ctx: Context) = DataSources.cursor(ctx, CUR_INIT) == 1L

    /** 报的那条多带 reason：charging_started / charging_stopped / low_battery / level_changed */
    private fun withReason(o: JsonObject, reason: String) = JsonObject(o + ("reason" to JsonPrimitive(reason)))
}
