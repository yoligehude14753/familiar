// 主动上报数据源 location（照 Muse data_sources，muse-android 逆向 §1.4）：开关打开后按 15 分钟 / 500 米挂系统定位更新，每次报 {latitude, longitude, accuracy_m, timestamp_local}。
// 用 Looper.getMainLooper 的 listener，只在进程活着时收（CoreService 前台服务保活）；start 幂等（同一个 listener 重复 request 系统只更新参数）。
// 缺定位权限时静默不挂；首次 start 只记水位（当前最近位置的时间），不补报历史。
package dev.yoli.pam.node

import android.Manifest
import android.annotation.SuppressLint
import android.content.Context
import android.content.pm.PackageManager
import android.location.Location
import android.location.LocationListener
import android.location.LocationManager
import android.os.Looper
import androidx.core.content.ContextCompat

object LocationWatcher : DataWatcher {
    override val source = DataSources.Source.Location
    private const val MIN_INTERVAL_MS = 15 * 60_000L
    private const val MIN_DISTANCE_M = 500f
    private const val CURSOR = "location"
    @Volatile private var app: Context? = null

    private val listener = object : LocationListener {
        override fun onLocationChanged(location: Location) { report(location) }
        override fun onProviderEnabled(provider: String) {}
        override fun onProviderDisabled(provider: String) {}
    }

    private fun report(loc: Location) {
        val ctx = app ?: return
        if (loc.time <= DataSources.cursor(ctx, CURSOR)) return
        DataSources.setCursor(ctx, CURSOR, loc.time)
        DataSources.publish(source.id, listOf(LocationCommands.locationJson(loc)))
    }

    @SuppressLint("MissingPermission")
    override fun start(ctx: Context) {
        val granted = listOf(Manifest.permission.ACCESS_FINE_LOCATION, Manifest.permission.ACCESS_COARSE_LOCATION)
            .any { ContextCompat.checkSelfPermission(ctx, it) == PackageManager.PERMISSION_GRANTED }
        if (!granted) return
        val lm = ctx.getSystemService(LocationManager::class.java) ?: return
        val first = app == null
        app = ctx.applicationContext
        if (first) LocationCommands.lastKnown(lm)?.let { l ->
            if (l.time > DataSources.cursor(ctx, CURSOR)) DataSources.setCursor(ctx, CURSOR, l.time)
        }
        val provider = listOf(LocationManager.FUSED_PROVIDER, LocationManager.NETWORK_PROVIDER)
            .firstOrNull { runCatching { lm.allProviders.contains(it) }.getOrDefault(false) } ?: LocationManager.PASSIVE_PROVIDER
        lm.requestLocationUpdates(provider, MIN_INTERVAL_MS, MIN_DISTANCE_M, listener, Looper.getMainLooper())
    }

    override fun stop(ctx: Context) {
        runCatching { ctx.getSystemService(LocationManager::class.java)?.removeUpdates(listener) }
        app = null
    }
}
