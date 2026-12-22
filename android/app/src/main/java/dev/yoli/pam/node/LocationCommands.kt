// 位置与地理围栏命令（照 Muse location.get / geofence.set|remove|list，muse-android 逆向 §1.3）：取当前位置、按地址或经纬度设围栏。
// 围栏不依赖 Play 服务：LocationManager.addProximityAlert + PendingIntent → GeofenceReceiver；列表存 SharedPreferences（GeofenceStore）。
// 系统重启 / App 覆盖安装会清掉 proximity alert：BootReceiver 调 GeofenceStore.restoreAll(ctx) 重新挂，GeofencesWatcher.start 也会调一次。
package dev.yoli.pam.node

import android.Manifest
import android.annotation.SuppressLint
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.location.Address
import android.location.Geocoder
import android.location.Location
import android.location.LocationManager
import android.net.Uri
import android.os.Build
import android.os.Looper
import android.util.Log
import androidx.core.content.ContextCompat
import androidx.core.location.LocationManagerCompat
import dev.yoli.pam.R
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.dbl
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withTimeoutOrNull
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlin.coroutines.resume

class LocationCommands : CommandModule {
    override val specs = listOf(
        CommandSpec(
            "location.get",
            "取手机当前位置。返回 latitude / longitude（WGS84 十进制度）、accuracy_m（精度半径，米，越小越准）、provider（fused / gps / network）、" +
                "timestamp_local（定位时刻，本地时区 ISO 时间）、age_seconds（这次定位距现在多少秒）、stale。" +
                "stale=true 表示这次没拿到新定位，返回的是系统缓存的最近一次位置，向用户报位置时要说明是多久以前的。" +
                "只有粗略定位权限时精度可能在几百米到几公里。不要为了跟踪用户反复调用；需要持续位置用主动上报的 location 数据源。" +
                "手机定位开关关着会返回 location_disabled，请让用户打开定位。",
            permissions = listOf("location"),
            hitl = NodePolicy.Group.Location,
        ),
        CommandSpec(
            "geofence.set",
            "在手机上设一个地理围栏：用户进入或离开某地点时，手机弹一条本地通知，并通过 geofences 数据源上报这次事件（event=enter/exit）。" +
                "位置二选一：给 latitude + longitude（十进制度），或只给 address（地址或地名，手机用系统地理编码解析，结果见 resolved_address，请向用户确认解析出的地点）。" +
                "radius_meters 默认 150，建议不小于 100（手机定位精度有限，半径太小容易漏报）。" +
                "trigger：enter（进入时，默认）/ exit（离开时）/ both（进入和离开都提醒）。" +
                "persistent 默认 false：触发一次后自动删除；要每次到达都提醒（如「每次到公司提醒我打卡」）设 true。" +
                "notification_label 是通知标题，不填用 label。返回 id，删除时用 geofence.remove 传这个 id。" +
                "结果里有 warning 时要转告用户：没给「始终允许」后台定位时，只有 Familiar 在前台时围栏才可靠；设置时人已在围栏内，第一次进入事件会被忽略。",
            required = mapOf("label" to str("围栏名称，给用户看的，如「家」「公司」「超市」")),
            optional = mapOf(
                "address" to str("地址或地名；不给经纬度时必填"),
                "latitude" to num("纬度，-90 到 90"),
                "longitude" to num("经度，-180 到 180"),
                "radius_meters" to num("半径，米，默认 150，范围 1–100000"),
                "trigger" to str("enter / exit / both，默认 enter"),
                "persistent" to bool("true = 一直保留、每次都触发；默认 false = 触发一次后删除"),
                "notification_label" to str("通知标题，默认用 label"),
            ),
            permissions = listOf("location", "location_always"),
            hitl = NodePolicy.Group.Location,
        ),
        CommandSpec(
            "geofence.remove",
            "删除一个地理围栏。id 来自 geofence.set 的返回或 geofence.list。不知道 id 时先调 geofence.list 按 label 找。返回 removed 和剩余个数 count。",
            required = mapOf("id" to str("围栏 id")),
            permissions = listOf("location_always"),
            hitl = NodePolicy.Group.Location,
        ),
        CommandSpec(
            "geofence.list",
            "列出手机上已设置的全部地理围栏：id、label、latitude、longitude、radius_meters、trigger、persistent、notification_label、address、created_at_local。" +
                "count 是个数。background_location=false 表示没给后台定位，围栏只在 Familiar 在前台时可靠；location_enabled=false 表示手机定位开关关着，围栏不会触发。",
            permissions = listOf("location_always"),
            hitl = NodePolicy.Group.Location,
        ),
    )

    override suspend fun run(command: String, p: JsonObject, x: NodeCtx): JsonObject = when (command) {
        "location.get" -> location(x)
        "geofence.set" -> set(p, x)
        "geofence.remove" -> remove(p, x)
        "geofence.list" -> list(x)
        else -> throw RpcException("unknown_command", "不支持的命令：$command")
    }

    private suspend fun needLocation(x: NodeCtx) =
        x.need(listOf(Manifest.permission.ACCESS_FINE_LOCATION, Manifest.permission.ACCESS_COARSE_LOCATION), tr(R.string.perm_location), "location", anyOf = true)

    @SuppressLint("MissingPermission")
    private suspend fun location(x: NodeCtx): JsonObject {
        needLocation(x)
        val lm = x.ctx.getSystemService(LocationManager::class.java) ?: fail("unavailable", "这台手机没有定位服务")
        if (!LocationManagerCompat.isLocationEnabled(lm)) fail("location_disabled", "手机定位开关已关闭，请让用户在系统设置里打开定位")
        val provider = listOf(LocationManager.FUSED_PROVIDER, LocationManager.GPS_PROVIDER, LocationManager.NETWORK_PROVIDER)
            .firstOrNull { runCatching { lm.isProviderEnabled(it) }.getOrDefault(false) }
        // 等新定位最多 15 s，并给回落到缓存位置、回传结果留 2 s（授权框可能已用掉一部分预算）
        val wait = (x.remainingMs() - 2_000).coerceIn(1_000, 15_000)
        val fresh: Location? = provider?.let { pv ->
            withTimeoutOrNull(wait) {
                suspendCancellableCoroutine<Location?> { cont ->
                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                        val sig = android.os.CancellationSignal()
                        cont.invokeOnCancellation { sig.cancel() }
                        lm.getCurrentLocation(pv, sig, ContextCompat.getMainExecutor(x.ctx)) { if (cont.isActive) cont.resume(it) }
                    } else {
                        @Suppress("DEPRECATION")
                        lm.requestSingleUpdate(pv, { if (cont.isActive) cont.resume(it) }, Looper.getMainLooper())
                    }
                }
            }
        }
        val loc = fresh ?: lastKnown(lm) ?: fail("unavailable", "暂时拿不到位置（室内或刚开机时常见），可以稍后再试")
        return JsonObject(locationJson(loc) + jsonOf(
            "age_seconds" to ((System.currentTimeMillis() - loc.time) / 1000).coerceAtLeast(0L),
            "stale" to (fresh == null),
        ))
    }

    private suspend fun set(p: JsonObject, x: NodeCtx): JsonObject {
        val label = p.str("label")?.trim()?.takeIf { it.isNotEmpty() } ?: invalid("缺少 label")
        val address = p.str("address")?.trim()?.takeIf { it.isNotEmpty() }
        var lat = p.dbl("latitude")
        var lng = p.dbl("longitude")
        if ((lat == null) != (lng == null)) invalid("latitude 和 longitude 要一起给")
        if (lat == null && address == null) invalid("需要 latitude + longitude，或 address")
        if (lat != null && lat !in -90.0..90.0) invalid("latitude 要在 -90 到 90 之间")
        if (lng != null && lng !in -180.0..180.0) invalid("longitude 要在 -180 到 180 之间")
        val radius = p.dbl("radius_meters") ?: 150.0
        if (radius <= 0 || radius > 100_000) invalid("radius_meters 要在 1 到 100000 之间")
        val trigger = (p.str("trigger")?.trim()?.lowercase() ?: "enter").let { if (it == "enter_exit" || it == "enter_and_exit") "both" else it }
        if (trigger !in setOf("enter", "exit", "both")) invalid("trigger 只能是 enter、exit 或 both")
        val persistent = p.bool("persistent") ?: false
        val notifyLabel = p.str("notification_label")?.trim()?.takeIf { it.isNotEmpty() }
        if (GeofenceStore.all(x.ctx).size >= GeofenceStore.MAX) fail("limit_reached", "手机上已有 ${GeofenceStore.MAX} 个围栏，先用 geofence.list 找出不用的再 geofence.remove")

        needLocation(x)
        var resolved: String? = null
        if (lat == null) {
            val a = geocode(x, address!!) ?: fail("not_found", "没能把地址「$address」解析成坐标（可能没网或地址太模糊），请换个更具体的地址，或直接给经纬度")
            lat = a.latitude; lng = a.longitude
            resolved = (0..a.maxAddressLineIndex).mapNotNull { a.getAddressLine(it) }.joinToString(" ").ifBlank { null }
        }
        val la = lat ?: invalid("缺少 latitude")
        val lo = lng ?: invalid("缺少 longitude")

        val now = System.currentTimeMillis()
        val lm = x.ctx.getSystemService(LocationManager::class.java)
        // 设置时人已在围栏里：系统会立刻报一次「进入」，这一次不算（否则「到家提醒我」在家里一设就触发并删掉）
        val insideNow = lm?.let { lastKnown(it) }?.takeIf { now - it.time < 15 * 60_000 }?.let { l ->
            val d = FloatArray(1)
            Location.distanceBetween(l.latitude, l.longitude, la, lo, d)
            d[0] <= radius
        } ?: false
        val fence = jsonOf(
            "id" to "gf_" + now.toString(36) + (1000..9999).random(),
            "label" to label, "latitude" to la, "longitude" to lo, "radius_meters" to radius,
            "trigger" to trigger, "persistent" to persistent, "notification_label" to notifyLabel,
            "address" to address, "resolved_address" to resolved, "created_at" to now,
            "ignore_enter_until" to if (insideNow) now + 90_000 else 0L,
        )
        GeofenceStore.add(x.ctx, fence) // 先挂上：后面申请后台定位可能把预算用完，围栏也已经生效

        // 后台定位：Android 11+ 会跳到系统设置页让用户选「始终允许」；拒绝或在后台时照样设置，只给 warning
        if (!x.granted(Manifest.permission.ACCESS_BACKGROUND_LOCATION)) {
            try { x.need(listOf(Manifest.permission.ACCESS_BACKGROUND_LOCATION), tr(R.string.nd_location_perm_always), "location_always") }
            catch (e: RpcException) { android.util.Log.i("PamGeofence", "background location not granted: ${e.code}") }
        }
        val bg = x.granted(Manifest.permission.ACCESS_BACKGROUND_LOCATION)
        val enabled = lm?.let { LocationManagerCompat.isLocationEnabled(it) } ?: false
        val warnings = buildList {
            if (!bg) add("没有「始终允许」后台定位：只有 Familiar 在前台时围栏才可靠。可以让用户到 设置 > 权限 > 位置 改成始终允许。")
            if (!enabled) add("手机定位开关关着，打开之前围栏不会触发。")
            if (insideNow && trigger != "exit") add("设置时手机已在围栏范围内，这次的进入不算；离开再回来才会提醒。")
            if (radius < 100) add("半径小于 100 米，手机定位误差可能导致漏报。")
        }
        return JsonObject(GeofenceStore.view(fence) + jsonOf(
            "background_location" to bg, "location_enabled" to enabled,
            "warning" to warnings.joinToString(" ").ifEmpty { null },
        ))
    }

    private fun remove(p: JsonObject, x: NodeCtx): JsonObject {
        val id = p.str("id")?.trim()?.takeIf { it.isNotEmpty() } ?: invalid("缺少 id")
        val f = GeofenceStore.remove(x.ctx, id) ?: fail("not_found", "没有 id 为 $id 的围栏（可能已触发一次后自动删除），可以先调 geofence.list 看现有的")
        return jsonOf("removed" to true, "id" to id, "label" to f.str("label"), "count" to GeofenceStore.all(x.ctx).size)
    }

    private fun list(x: NodeCtx): JsonObject {
        val all = GeofenceStore.all(x.ctx)
        val lm = x.ctx.getSystemService(LocationManager::class.java)
        return jsonOf(
            "count" to all.size,
            "geofences" to JsonArray(all.map(GeofenceStore::view)),
            "background_location" to x.granted(Manifest.permission.ACCESS_BACKGROUND_LOCATION),
            "location_enabled" to (lm?.let { LocationManagerCompat.isLocationEnabled(it) } ?: false),
        )
    }

    /** 系统地理编码：API 33+ 用回调版，以下用阻塞版放在独立线程；最多等 20 s 且不超过剩余预算减 10 s（后面还要申请后台定位、回结果） */
    private suspend fun geocode(x: NodeCtx, address: String): Address? {
        if (!Geocoder.isPresent()) fail("unavailable", "这台手机没有系统地理编码服务，没法解析地址，请直接给 latitude / longitude")
        val g = Geocoder(x.ctx)
        val wait = (x.remainingMs() - 10_000).coerceIn(1_000, 20_000)
        val d = CompletableDeferred<List<Address>?>()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            g.getFromLocationName(address, 1, object : Geocoder.GeocodeListener {
                override fun onGeocode(addresses: MutableList<Address>) { d.complete(addresses) }
                override fun onError(errorMessage: String?) { d.complete(null) }
            })
        } else {
            Thread {
                @Suppress("DEPRECATION")
                d.complete(runCatching { g.getFromLocationName(address, 1) }.getOrNull())
            }.start()
        }
        return withTimeoutOrNull(wait) { d.await() }?.firstOrNull()
    }

    companion object {
        /** 各 provider 缓存里最新的一次 */
        @SuppressLint("MissingPermission")
        fun lastKnown(lm: LocationManager): Location? =
            lm.getProviders(true).mapNotNull { runCatching { lm.getLastKnownLocation(it) }.getOrNull() }.maxByOrNull { it.time }

        /** location.get 和 location 数据源共用的形状 */
        fun locationJson(loc: Location): JsonObject = jsonOf(
            "latitude" to loc.latitude, "longitude" to loc.longitude,
            "accuracy_m" to loc.accuracy.toDouble(), "provider" to loc.provider,
            "timestamp_local" to NodeExecutor.iso(loc.time),
        )
    }
}

/**
 * 地理围栏列表（SharedPreferences pam_node_geofences，键 list = JSON 数组）和系统 proximity alert 的登记。
 * 每个围栏一个 PendingIntent（data = pam-geofence://<id>，区分开），系统往里加 KEY_PROXIMITY_ENTERING，所以必须 FLAG_MUTABLE（显式 Intent，Android 14 允许）。
 * restoreAll：开机 / 覆盖安装后由 BootReceiver 调，GeofencesWatcher.start 也调；先摘再挂，重复调用不会挂两份；缺定位权限时什么都不做。
 */
object GeofenceStore {
    const val MAX = 100
    const val EXTRA_ID = "geofence_id"
    private const val PREFS = "pam_node_geofences"
    private const val TAG = "PamGeofence"

    private fun sp(ctx: Context) = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    @Synchronized fun all(ctx: Context): List<JsonObject> = runCatching {
        Json.parseToJsonElement(sp(ctx).getString("list", null) ?: "[]") as JsonArray
    }.getOrNull()?.mapNotNull { it as? JsonObject } ?: emptyList()

    @Synchronized private fun save(ctx: Context, list: List<JsonObject>) { sp(ctx).edit().putString("list", JsonArray(list).toString()).apply() }

    fun get(ctx: Context, id: String): JsonObject? = all(ctx).firstOrNull { it.str("id") == id }

    @Synchronized fun add(ctx: Context, f: JsonObject) {
        save(ctx, all(ctx) + f)
        register(ctx, f)
    }

    /** 删掉并摘系统登记，返回被删的那条 */
    @Synchronized fun remove(ctx: Context, id: String): JsonObject? {
        val list = all(ctx)
        val f = list.firstOrNull { it.str("id") == id }
        save(ctx, list.filterNot { it.str("id") == id })
        unregister(ctx, id)
        return f
    }

    @Synchronized fun restoreAll(ctx: Context) {
        if (!hasLocation(ctx)) return
        all(ctx).forEach { register(ctx, it) }
    }

    /** 给模型看的一条（去掉内部字段） */
    fun view(f: JsonObject): JsonObject = jsonOf(
        "id" to f.str("id"), "label" to f.str("label"),
        "latitude" to f.dbl("latitude"), "longitude" to f.dbl("longitude"), "radius_meters" to f.dbl("radius_meters"),
        "trigger" to f.str("trigger"), "persistent" to (f.bool("persistent") ?: false),
        "notification_label" to f.str("notification_label"), "address" to f.str("address"), "resolved_address" to f.str("resolved_address"),
        "created_at_local" to f.long("created_at")?.let { NodeExecutor.iso(it) },
    )

    private fun hasLocation(ctx: Context) = listOf(Manifest.permission.ACCESS_FINE_LOCATION, Manifest.permission.ACCESS_COARSE_LOCATION)
        .any { ContextCompat.checkSelfPermission(ctx, it) == PackageManager.PERMISSION_GRANTED }

    private fun intent(ctx: Context, id: String) = Intent(ctx, GeofenceReceiver::class.java)
        .setAction("dev.yoli.pam.GEOFENCE").setData(Uri.parse("pam-geofence://$id")).putExtra(EXTRA_ID, id)

    private fun pending(ctx: Context, id: String, create: Boolean): PendingIntent? = PendingIntent.getBroadcast(
        ctx, id.hashCode(), intent(ctx, id),
        PendingIntent.FLAG_MUTABLE or if (create) PendingIntent.FLAG_UPDATE_CURRENT else PendingIntent.FLAG_NO_CREATE,
    )

    @SuppressLint("MissingPermission")
    private fun register(ctx: Context, f: JsonObject) {
        if (!hasLocation(ctx)) return
        val id = f.str("id") ?: return
        val lat = f.dbl("latitude") ?: return
        val lng = f.dbl("longitude") ?: return
        val radius = (f.dbl("radius_meters") ?: 150.0).toFloat()
        val lm = ctx.getSystemService(LocationManager::class.java) ?: return
        val pi = pending(ctx, id, true) ?: return
        runCatching {
            lm.removeProximityAlert(pi)
            lm.addProximityAlert(lat, lng, radius, -1, pi)
        }.onFailure { Log.w(TAG, "register $id", it) }
    }

    fun unregister(ctx: Context, id: String) {
        val pi = pending(ctx, id, false) ?: return
        runCatching { ctx.getSystemService(LocationManager::class.java)?.removeProximityAlert(pi) }.onFailure { Log.w(TAG, "unregister $id", it) }
        pi.cancel()
    }
}
