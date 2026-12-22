// 地理围栏触发（LocationManager.addProximityAlert 的 PendingIntent 打到这里，GeofenceStore 登记）：读 KEY_PROXIMITY_ENTERING 判进 / 出。
// 按围栏的 trigger 过滤后：发本地通知（标题 notification_label 或 label），并 DataSources.publish("geofences", [事件])；非 persistent 的触发后删除。
// 刚设好时人已在围栏里，系统会立刻报一次进入：在 ignore_enter_until 之前的进入不算（LocationCommands.set 里写）。
package dev.yoli.pam.node

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.location.LocationManager
import dev.yoli.pam.App
import dev.yoli.pam.R
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.dbl
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr

class GeofenceReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val id = intent.getStringExtra(GeofenceStore.EXTRA_ID) ?: intent.data?.host ?: return
        if (!intent.hasExtra(LocationManager.KEY_PROXIMITY_ENTERING)) return
        val entering = intent.getBooleanExtra(LocationManager.KEY_PROXIMITY_ENTERING, false)
        val f = GeofenceStore.get(context, id) ?: run { GeofenceStore.unregister(context, id); return } // 已删的围栏：摘掉残留登记
        val now = System.currentTimeMillis()
        if (entering && now < (f.long("ignore_enter_until") ?: 0L)) return
        val trigger = f.str("trigger") ?: "enter"
        if (trigger == "enter" && !entering) return
        if (trigger == "exit" && entering) return

        val label = f.str("label") ?: ""
        val title = f.str("notification_label") ?: label
        val body = tr(if (entering) R.string.nd_location_fence_enter_fmt else R.string.nd_location_fence_exit_fmt, label)
        runCatching { App.graph.notifier.nodeNotify(title, body, cls = "asked") }
        DataSources.publish("geofences", listOf(jsonOf(
            "id" to id, "label" to label, "event" to if (entering) "enter" else "exit",
            "timestamp_local" to NodeExecutor.iso(now),
            "latitude" to f.dbl("latitude"), "longitude" to f.dbl("longitude"),
        )))
        if (f.bool("persistent") != true) GeofenceStore.remove(context, id)
    }
}
