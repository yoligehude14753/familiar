// 主动上报数据源（照 Muse data_sources，muse-android 逆向 §1.4；dev-contract-v1 §4）：12 个源（0.3.9.2 起多了相册 photos）各自单独开关，默认全开（C0 设计 §2.1 D/E/I，用户 11-10 定），
// 但只在 Core 的 phone 和数据来源（ingest）模块没确定关着、Core 也没回过这个源 source_off 时才算开（active，R3-25）。
// 用法：各领域在数据变化时调 DataSources.publish("sms", items)；开关关着、phone 模块关着、或这台手机没登录时直接丢。
// 上报走 Core RPC device.data.publish {device_id, source, items, queue, seqs, device_now_ms}，Core 在事件总线发 device.data。
// 先落持久队列（DataOutbox，0.3.9.13 起；之前是内存队列，进程一死、断线久了就丢），连上后 flush 按源按序补传，Core 认了（acked_seq）才删。
// 存量回填（DataBackfill）不走这个队列：逐批等 Core 确认再推进水位。
// 开关存本地（键名不跟版本走）；注册能力时把 data_sources{source: {description, emits_proactively, supports_backfill, is_permission_granted}} 一起报给 Core。
package dev.yoli.pam.node

import android.content.Context
import android.util.Log
import dev.yoli.pam.App
import dev.yoli.pam.R
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import java.util.concurrent.atomic.AtomicBoolean

object DataSources {
    /** 数据源 id（Muse knownDataSourceIds，去掉已退役的 network_state）；label/desc 是权限页「主动上报」那一行；
     *  backfill：首次开启时回填存量（DataBackfill 有对应计划），其余只报增量。
     *  只收走 device.data.publish 的源：录音、视频（Core 的 android.recordings / android.videos）由 MediaTextReader 自己 POST /v1/ingest/media，
     *  读取开关在 Core 那边（sources.list），端上没有本地开关、也没有 watcher / 回填计划，所以不在这里——「立即同步」的映射在 SyncKick */
    enum class Source(val id: String, val label: Int, val desc: Int, val sysPerm: String?, val backfill: Boolean = false) {
        Alarms("alarms", R.string.ds_alarms, R.string.ds_alarms_desc, null),
        Battery("battery", R.string.ds_battery, R.string.ds_battery_desc, null),
        Calendar("calendar", R.string.ds_calendar, R.string.ds_calendar_desc, android.Manifest.permission.READ_CALENDAR, backfill = true),
        CallLog("call_log", R.string.ds_call_log, R.string.ds_call_log_desc, android.Manifest.permission.READ_CALL_LOG, backfill = true),
        Contacts("contacts", R.string.ds_contacts, R.string.ds_contacts_desc, android.Manifest.permission.READ_CONTACTS, backfill = true),
        Geofences("geofences", R.string.ds_geofences, R.string.ds_geofences_desc, null),
        Health("health", R.string.ds_health, R.string.ds_health_desc, null),
        Location("location", R.string.ds_location, R.string.ds_location_desc, android.Manifest.permission.ACCESS_COARSE_LOCATION),
        Notifications("notifications", R.string.ds_notifications, R.string.ds_notifications_desc, null),
        Photos("photos", R.string.ds_photos, R.string.ds_photos_desc, null, backfill = true),
        Reminders("reminders", R.string.ds_reminders, R.string.ds_reminders_desc, null),
        Sms("sms", R.string.ds_sms, R.string.ds_sms_desc, android.Manifest.permission.READ_SMS, backfill = true),
        // 无障碍被动观察的前台界面摘要（hands/observe/，C0-9）；要在系统 无障碍 里开 Familiar
        Screen("screen", R.string.ds_screen, R.string.ds_screen_desc, null),
        // 后台副屏只读巡视订单 / 未读会话（hands/watch/）；要 shell 通道（手机助手）和无障碍
        AppWatch("app_watch", R.string.ds_app_watch, R.string.ds_app_watch_desc, null);

        companion object { fun of(id: String) = entries.firstOrNull { it.id == id } }
    }

    /** 没动过开关时的默认值 */
    const val DEFAULT_ON = true
    /** 数据源随这个 Core 模块：模块表确定它关着时一律不采集、不上报 */
    const val MODULE = "phone"

    private const val PREFS = "pam_node_datasources"
    private val _version = MutableStateFlow(0)
    /** 开关变了 +1：权限页刷新、各采集器重新挂 / 摘监听（DataSourceWatchers） */
    val version: StateFlow<Int> = _version
    @Volatile private var store: OutboxStore? = null
    private val draining = Mutex()
    private val again = AtomicBoolean(false)

    private fun sp(ctx: Context) = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
    fun outbox(ctx: Context): OutboxStore = store ?: synchronized(this) { store ?: SqliteOutbox(ctx).also { store = it } }
    /** 用户开关（权限页那一行） */
    fun enabled(ctx: Context, s: Source): Boolean = sp(ctx).getBoolean("on.${s.id}", DEFAULT_ON)
    /** 模块表没确定 phone 关着（未知按开：首次连上前也先挂监听，攒进持久队列） */
    fun moduleOn(): Boolean = !dev.yoli.pam.ui.ModuleStore.state.value.isOff(MODULE)
    /** Core 落库看的「数据来源」模块没确定关着（R3-25：手机采集和 Core 落库看同一个开关） */
    fun ingestOn(): Boolean = !dev.yoli.pam.ui.ModuleStore.state.value.isOff(INGEST)
    /** 真正采集 / 上报：开关开着、phone 和数据来源模块不是关着、这个源所属的高敏模块（PhoneModules，短信 / 通话 / 通知 / 健康 等）开着、Core 最近没回过这个源 source_off */
    fun active(ctx: Context, s: Source): Boolean =
        moduleOn() && ingestOn() && PhoneModules.sourceAllowed(s.id) && enabled(ctx, s) && !coreOff(s.id)

    const val INGEST = "ingest"
    /** device.data.publish 的错误码：数据来源模块关着或这个源关了读取，这批没收 */
    const val SOURCE_OFF = "source_off"
    /** Core 回 source_off 后停多久再自动试一次：5→10→20→30 分钟（CoreOffGate）；数据源页开回来时 Core 发 ingest.updated、重新连上 Core、自愈，也都当场再试 */
    internal val gate = CoreOffGate()
    fun coreOff(source: String, now: Long = System.currentTimeMillis()): Boolean = gate.isOff(source, now)
    /** Core 说这个源关着：停采、丢掉队列里这个源的（关着期间的不补，原则 29），回填停在原水位；到点定时器放开再试（不再等用户回前台） */
    fun markCoreOff(ctx: Context, source: String, now: Long = System.currentTimeMillis()) {
        val wait = gate.mark(source, now) ?: return
        runCatching { outbox(ctx).drop(source) }
        Log.w(TAG, "Core 回了 source_off：$source 停采，${wait / 60_000} 分钟后自动再试（连续第 ${gate.strikes(source)} 次）")
        _version.value++
        runCatching { App.graph.scope.launch { kotlinx.coroutines.delay(wait); retryCoreOff(source, "到点") } }
    }
    /** 到点 / 连上 Core / 自愈：放开这个源（或全部）按 Core 现在的开关再试一次；Core 还关着会再回 source_off，于是再停、退避更久 */
    fun retryCoreOff(source: String?, why: String) {
        if (gate.release(source)) { Log.i(TAG, "停采恢复尝试（$why）：${source ?: "全部源"}"); _version.value++ }
    }
    /** 数据源页开回来了（ingest.updated change=settings）或数据来源模块变了：用户明确改了开关，马上按 Core 现在的开关再试，退避从头算 */
    fun clearCoreOff(source: String? = null) {
        if (gate.release(source, resetStrikes = true)) _version.value++
    }
    private const val TAG = "PamDataSources"
    private const val OK_PREFIX = "lastok."
    /** 这个源最近一次被 Core 认下的时间（持久，进程重启不丢；0＝从没成功过） */
    fun lastOkAt(ctx: Context, source: String): Long = sp(ctx).getLong(OK_PREFIX + source, 0L)
    internal fun noteOk(ctx: Context, source: String, now: Long = System.currentTimeMillis()) {
        gate.ok(source)
        sp(ctx).edit().putLong(OK_PREFIX + source, now).apply()
    }
    fun setEnabled(ctx: Context, s: Source, on: Boolean) {
        sp(ctx).edit().putBoolean("on.${s.id}", on).apply()
        if (!on) runCatching { outbox(ctx).drop(s.id) }
        _version.value++
        runCatching { App.graph.reportCapabilities() } // 让 Core 知道这个源开没开
    }

    /** 各领域的增量水位（上次报到哪），采集器自己存取，避免每次全量 */
    fun cursor(ctx: Context, key: String): Long = sp(ctx).getLong("cur.$key", 0L)
    fun setCursor(ctx: Context, key: String, v: Long) = sp(ctx).edit().putLong("cur.$key", v).apply()

    /** 有变化就报。items 每条是给模型看的一条记录（和对应读命令的返回同一形状）。先落持久队列再试着发。
     *  返回 true = 这批已经处理完（进了持久队列，或开关关着按规矩丢掉），采集器这时才推进游标；false = 没进队列（入队出错、App 还没起来），
     *  游标别动，下次扫描重读这几条（S18-F2）。重读的那几条 Core 按内容去重（短信、通话按号码+时间，日程按正文），不会多出观察 */
    fun publish(source: String, items: List<JsonObject>): Boolean {
        if (items.isEmpty()) return true
        val g = runCatching { App.graph }.getOrNull() ?: return false
        val s = Source.of(source) ?: return true
        if (!active(g.app, s)) return true
        val queued = runCatching { outbox(g.app).add(source, items, System.currentTimeMillis()) }
            .onFailure { Log.w("PamDataSources", "outbox add $source", it) }.isSuccess
        flush()
        return queued
    }

    /** 队列里还有几条没被 Core 认（自愈命令回给 Core 看） */
    fun pending(ctx: Context, source: String): Int = runCatching { outbox(ctx).count(source) }.getOrDefault(0)

    /** 连上 Core 后调（App.registerNode 之后）、每次 publish 后调、自愈命令里调：按源按序补传，Core 认了才删。同一时间只跑一轮，跑的时候又被叫就再跑一轮 */
    fun flush() {
        val g = runCatching { App.graph }.getOrNull() ?: return
        if (g.client.state.value !is dev.yoli.pam.net.ConnState.Connected) return
        again.set(true)
        g.scope.launch {
            draining.withLock {
                while (again.getAndSet(false)) {
                    val sender = OutboxSender(outbox(g.app)) { source, queue, items, seqs ->
                        runCatching {
                            val r = g.client.request("device.data.publish",
                                jsonOf("device_id" to g.nodeId, "source" to source, "items" to JsonArray(items), "queue" to queue,
                                    "seqs" to JsonArray(seqs.map { JsonPrimitive(it) }),
                                    "device_now_ms" to System.currentTimeMillis()), // 手机钟不准时 Core 按它把发生时间挪到 Core 钟上（G-C8-08）
                                timeoutMs = 15_000, waitConnectedMs = 0)
                            (r.long("acked_seq") ?: seqs.max()).also { noteOk(g.app, source) } // 旧 Core 不认 queue：收下了就是全收了
                        }.getOrElse { e ->
                            // 读取关了：这个源停采、丢掉队列；Core 回了别的错（落库出错 store_failed 等）：这个源这轮跳过、不删，别的源照发；
                            // 不在线、超时（不是 Core 回的错）：整轮停下，下次再发
                            when {
                                e is dev.yoli.pam.net.RpcException && e.code == SOURCE_OFF -> { markCoreOff(g.app, source); OutboxSender.OFF }
                                e is dev.yoli.pam.net.RpcException && e.remote -> OutboxSender.SKIP
                                else -> null
                            }
                        }
                    }
                    runCatching { sender.drain({ id -> Source.of(id)?.let { active(g.app, it) } == true }) }
                        .onFailure { Log.w("PamDataSources", "outbox drain", it) }
                }
            }
        }
    }

    /** client.register_capabilities 的 data_sources 段 */
    suspend fun capabilities(ctx: Context): JsonObject = JsonObject(Source.entries.associate { s ->
        s.id to jsonOf(
            "description" to dev.yoli.pam.tr(s.desc),
            "emits_proactively" to active(ctx, s),
            "supports_backfill" to s.backfill,
            "is_permission_granted" to permissionGranted(ctx, s),
        )
    })

    /** 这个源要的系统授权给了没有 */
    suspend fun permissionGranted(ctx: Context, s: Source): Boolean = when (s) {
        Source.Notifications -> dev.yoli.pam.notify.SystemPerms.isListenerGranted(ctx)
        Source.Health -> HealthPermissions.granted(ctx).any { it in HealthPermissions.ALL }
        Source.Screen -> dev.yoli.pam.accessibility.PamAccessibilityService.get() != null
        Source.AppWatch -> dev.yoli.pam.hands.shell.ShellChannel.running && dev.yoli.pam.accessibility.PamAccessibilityService.get() != null
        Source.Photos -> MediaRows.granted(ctx)
        Source.Geofences -> androidx.core.content.ContextCompat.checkSelfPermission(ctx, android.Manifest.permission.ACCESS_FINE_LOCATION) == android.content.pm.PackageManager.PERMISSION_GRANTED
        else -> s.sysPerm == null || androidx.core.content.ContextCompat.checkSelfPermission(ctx, s.sysPerm) == android.content.pm.PackageManager.PERMISSION_GRANTED
    }
}
