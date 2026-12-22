// 日历主动上报（数据源 calendar，muse-android 逆向 §1.4）：监听系统日历变化，去抖 2 s 后报新增 / 修改 / 删除的事件。
// Events 表没有修改时间列，所以按「未来 30 天 Instances 快照」比对（每个事件取最近一次发生，连同提醒算指纹），另按 Events._ID 水位补 30 天外新建的。
// 用法：DataSourceWatchers 按开关调 start / stop；首次 start 只记快照不上报。条目形状同 calendar.search 单条加 change=upsert；删除的是 {event_id, change=delete}。
package dev.yoli.pam.node

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.database.ContentObserver
import android.os.Handler
import android.os.HandlerThread
import android.provider.CalendarContract.Events
import android.util.Log
import androidx.core.content.ContextCompat
import dev.yoli.pam.proto.jsonOf
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive

object CalendarWatcher : DataWatcher {
    override val source = DataSources.Source.Calendar

    private const val DEBOUNCE_MS = 2_000L
    private const val WINDOW_MS = 30 * 86_400_000L
    /** 快照最多记多少个事件；一次最多报多少条 */
    private const val SNAPSHOT_MAX = 1_000
    private const val BATCH_MAX = 100
    private const val CUR_ID = "calendar.max_id"
    /** 快照：event_id → 指纹（单独的 prefs，DataSources.cursor 只存数字） */
    private const val PREFS = "pam_node_calendar_watch"
    private const val KEY_SNAPSHOT = "snapshot"

    private var thread: HandlerThread? = null
    private var handler: Handler? = null
    private var observer: ContentObserver? = null
    private var app: Context? = null
    private val scan = Runnable { app?.let { runCatching { scanNow(it, report = true) }.onFailure { e -> Log.w("PamCalendarWatcher", "scan", e) } } }

    @Synchronized override fun start(ctx: Context) {
        if (observer != null) return
        val c = ctx.applicationContext
        if (ContextCompat.checkSelfPermission(c, Manifest.permission.READ_CALENDAR) != PackageManager.PERMISSION_GRANTED) return
        val t = HandlerThread("pam-calendar-watch").also { it.start() }
        val h = Handler(t.looper)
        val o = object : ContentObserver(h) {
            override fun onChange(selfChange: Boolean) {
                h.removeCallbacks(scan)
                h.postDelayed(scan, DEBOUNCE_MS)
            }
        }
        app = c; thread = t; handler = h; observer = o
        // 首次（没有快照）：只记快照；之后：补报离线期间的变化
        h.post {
            runCatching { scanNow(c, report = DataSources.cursor(c, CUR_ID) > 0L) }.onFailure { Log.w("PamCalendarWatcher", "init", it) }
        }
        c.contentResolver.registerContentObserver(Events.CONTENT_URI, true, o)
    }

    @Synchronized override fun stop(ctx: Context) {
        observer?.let { ctx.applicationContext.contentResolver.unregisterContentObserver(it) }
        handler?.removeCallbacks(scan)
        thread?.quitSafely()
        observer = null; handler = null; thread = null; app = null
    }

    private fun sp(ctx: Context) = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    private fun loadSnapshot(ctx: Context): Map<Long, Int> =
        sp(ctx).getString(KEY_SNAPSHOT, null).orEmpty().split(',').mapNotNull { e ->
            val i = e.indexOf(':'); if (i <= 0) null else e.substring(0, i).toLongOrNull()?.let { id -> e.substring(i + 1).toIntOrNull()?.let { id to it } }
        }.toMap()

    private fun saveSnapshot(ctx: Context, m: Map<Long, Int>) =
        sp(ctx).edit().putString(KEY_SNAPSHOT, m.entries.joinToString(",") { "${it.key}:${it.value}" }).apply()

    /** 指纹：事件单条 JSON（含最近一次发生的时间和提醒）的哈希，内容不变就不变 */
    private fun fingerprint(o: JsonObject): Int = o.toString().hashCode()

    private fun scanNow(ctx: Context, report: Boolean) {
        if (ContextCompat.checkSelfPermission(ctx, Manifest.permission.READ_CALENDAR) != PackageManager.PERMISSION_GRANTED) return
        val now = System.currentTimeMillis()

        // 未来 30 天每个事件的最近一次发生
        val first = LinkedHashMap<Long, CalendarData.InstanceRow>()
        CalendarData.instances(ctx, now, now + WINDOW_MS) { r -> first.putIfAbsent(r.eventId, r); first.size < SNAPSHOT_MAX }
        val rem = CalendarData.reminders(ctx, first.keys)
        val current = LinkedHashMap<Long, JsonObject>()
        for ((id, r) in first) current[id] = r.json(rem[id])
        val snap = current.mapValues { fingerprint(it.value) }

        val maxId = ctx.contentResolver.query(Events.CONTENT_URI, arrayOf(Events._ID), null, null, "${Events._ID} DESC")
            ?.use { c -> if (c.moveToFirst()) c.getLong(0) else 0L } ?: 0L

        if (!report) {
            saveSnapshot(ctx, snap)
            DataSources.setCursor(ctx, CUR_ID, maxId.coerceAtLeast(1L))
            return
        }

        val old = loadSnapshot(ctx)
        val items = mutableListOf<JsonObject>()
        // 一次最多报 BATCH_MAX 条；超出的不能丢：记进 deferred，快照里保留它们「上次的样子」，下一轮扫描会再发现并继续报
        val deferred = mutableSetOf<Long>()
        fun room() = items.size < BATCH_MAX
        fun upsert(id: Long, o: JsonObject) { if (room()) items += JsonObject(o + ("change" to JsonPrimitive("upsert"))) else deferred += id }

        // 窗口内：新出现或指纹变了
        for ((id, o) in current) if (old[id] != snap[id]) upsert(id, o)

        // 窗口外新建的（_ID 水位之后、不在本次快照里）：水位只推进到真正处理过的那一条
        val lastId = DataSources.cursor(ctx, CUR_ID)
        var newCursor = maxId
        if (maxId > lastId) {
            val newIds = mutableListOf<Long>()
            ctx.contentResolver.query(
                Events.CONTENT_URI, arrayOf(Events._ID), "${Events._ID}>? AND ${Events.DELETED}=0", arrayOf(lastId.toString()), "${Events._ID} ASC",
            )?.use { c ->
                while (c.moveToNext()) {
                    val id = c.getLong(0)
                    if (id in current) continue
                    if (newIds.size >= BATCH_MAX - items.size) { newCursor = CalendarBatch.cursorBefore(id, lastId); break }
                    newIds += id
                }
            }
            val rows = CalendarData.events(ctx, newIds)
            val rr = CalendarData.reminders(ctx, rows.keys)
            newIds.mapNotNull { rows[it] }.forEach { upsert(it.id, it.json(rr[it.id])) }
        }

        // 上次在、这次不在：删了就报删除；挪到 30 天之后的报修改；自然过去的不报
        val gone = old.keys.filter { it !in current }
        if (gone.isNotEmpty()) {
            val rows = CalendarData.events(ctx, gone)
            val rr = CalendarData.reminders(ctx, rows.keys)
            for (id in gone) {
                val e = rows[id]
                when {
                    e == null -> if (room()) items += jsonOf("event_id" to id.toString(), "change" to "delete") else deferred += id
                    e.end > now && !e.recurring -> upsert(id, e.json(rr[id]))
                }
            }
        }

        if (!DataSources.publish(source.id, items)) return // 没进队列：快照和游标都不动，下次重新比出这几条（S18-F2）
        saveSnapshot(ctx, CalendarBatch.nextSnapshot(old, snap, deferred))
        if (newCursor > lastId) DataSources.setCursor(ctx, CUR_ID, newCursor)
        if (deferred.isNotEmpty() || newCursor < maxId) handler?.let { it.removeCallbacks(scan); it.postDelayed(scan, DEBOUNCE_MS) } // 还有没报完的：隔一会儿接着报
    }
}

/** 日历主动上报的分批账（纯函数）：一次超过上限时，没报的那几条不能随快照整体推进而永久丢失 */
internal object CalendarBatch {
    /** 存下去的快照：没报完的 id 退回「上次的样子」（上次没有就不记），下一轮对比仍然有差，会继续报 */
    fun nextSnapshot(old: Map<Long, Int>, snap: Map<Long, Int>, deferred: Set<Long>): Map<Long, Int> {
        if (deferred.isEmpty()) return snap
        val m = LinkedHashMap(snap)
        for (id in deferred) { val o = old[id]; if (o != null) m[id] = o else m.remove(id) }
        return m
    }

    /** 新建事件水位：这一条没处理，水位停在它前面一格（下一轮 _ID>水位 从它开始），但不倒退到上次水位之下 */
    fun cursorBefore(firstUnprocessed: Long, last: Long): Long = (firstUnprocessed - 1).coerceAtLeast(last)
}
