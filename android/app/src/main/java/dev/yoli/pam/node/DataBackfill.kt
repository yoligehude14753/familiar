// 数据源存量回填（C0 设计 §2.1 D/E 行「首次回填」）：源第一次开启且系统授权给了，把手机里已有的数据分批报给 Core，之后只靠各 Watcher 报增量。
// 策略：全量、从新到旧。通讯录整本（按 _ID 升序）；短信、通话记录、相册照片和视频全部（按 _ID 从新到旧）；日历全部过去的事件实例和未来一年的（按开始时间从新到旧）；
// 通知等其余源不回填。两批之间照 Core 回应里的 history.wait_ms 歇（用户在前台时 Core 让等更久，policies/ingest.toml [history]），旧 Core 没给就歇 PAUSE_MS。
// 读取范围带规则版本（RULES）：以前只回填过窗口（近 90 天 / 7 天、日历 [-7, +30]）的，升级后按新规则再报一遍，读过的 Core 按 dedup_key 去重，等于接着往更早读。
// 上报走 device.data.publish，多带 mode=backfill，最后一批 done=true（可以是空批）；每批等 Core 确认才推进水位，失败就停，下次连上（registerNode）或回前台再接着报。
// 读不全（A14：小米没给「通知类短信」，系统只返回一部分）时最后一批改报 done=false + partial=<原因>，本地记成 partial 不再重跑；
// 每次开跑记下读取范围（access：授权、通知类短信开关等），之后范围变了（用户去开了权限）就作废水位从头再报一遍（Core 按 dedup_key 去重）。
// 水位存 prefs pam_node_backfill，按 Core 身份（corePub / ownerId）分：换了 Core 重新回填。用法：DataSourceWatchers.sync 和 App 登记节点后调 kick(ctx)；
// Core 发 ingest.sync_requested 时 App 调 resync(ctx, source)。
// CORE-135：开跑之前先查一次 sources.list，把 Core 的 read_enabled 同步到本地（DataSources.markCoreOff）。Core 已经关了读取的源直接跳过本地读取与上报——
// 以前是先白扫一遍 ContentResolver（短信 / 通话 / 相册在大库上很痛），逐批上报到 Core 回了 source_off 才知道白干了。查不到（断网、Core 不在线）照旧扫。
package dev.yoli.pam.node

import android.content.Context
import android.provider.CallLog
import android.provider.ContactsContract.Contacts
import android.provider.Telephony
import android.util.Log
import dev.yoli.pam.App
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive

object DataBackfill {
    const val BATCH = 100
    /** 两批之间歇一下，不和前台抢 IO */
    const val PAUSE_MS = 1_000L
    const val DAY_MS = 86_400_000L
    /** 日历摘要（SummaryCommands）的默认范围；回填不受它限制 */
    const val CALENDAR_PAST_DAYS = 7
    const val CALENDAR_FUTURE_DAYS = 30
    /** 日历回填：过去的全部，加上未来这么多天 */
    const val CALENDAR_AHEAD_DAYS = 365
    /** 回填规则版本：窗口改成全量（0.3.9.33），版本变了读取范围就变，已回填过的源从头按新规则再报 */
    const val RULES = "all"

    /** 一页：next=null 表示读完了 */
    class Page(val items: List<JsonObject>, val next: String?)

    /** 水位存取（单测注入内存实现） */
    interface Store {
        fun cursor(source: String): String
        fun setCursor(source: String, c: String)
        fun done(source: String): Boolean
        fun setDone(source: String)
        /** 读到底了但没读全（见 partial 回调），等读取范围变了再重跑 */
        fun partial(source: String): Boolean
        fun setPartial(source: String)
        /** 开跑时的读取范围；旧版本留下的 done 没有记录，是 null */
        fun access(source: String): String?
        fun setAccess(source: String, a: String)
        /** 水位、done、partial、access 全清，从头再报 */
        fun reset(source: String)
    }

    /** 一个源从水位接着报到读完。page(cursor) 读下一页（cursor="" 是开头）；send(items, done, partial) 返回 Core 是否收下；
     *  读到最后一页时问一次 partial()：非 null 说明没读全，最后一批报 done=false + 这个原因，本地记 partial 而不是 done。
     *  keepGoing 每批前问一次（开关被关、phone 模块被关就停）。读到底返回 true；中途失败或被叫停返回 false，水位停在最后一批成功处 */
    suspend fun runSource(
        source: String, store: Store, page: (String) -> Page,
        send: suspend (List<JsonObject>, Boolean, String?) -> Boolean,
        keepGoing: () -> Boolean = { true }, pauseMs: Long = PAUSE_MS,
        partial: () -> String? = { null }, nextPause: () -> Long = { pauseMs },
    ): Boolean {
        if (store.done(source) || store.partial(source)) return true
        var cursor = store.cursor(source)
        while (true) {
            if (!keepGoing()) return false
            val p = page(cursor)
            val last = p.next == null
            val why = if (last) partial() else null
            if ((p.items.isNotEmpty() || last) && !send(p.items, last && why == null, why)) return false
            if (last) { if (why == null) store.setDone(source) else store.setPartial(source); return true }
            cursor = p.next!!
            store.setCursor(source, cursor)
            nextPause().let { if (it > 0) delay(it) }
        }
    }

    /** 读过（读完或读到一半没读全）且当时的读取范围和现在不一样：作废重来。旧版本的 done 没记范围，也重来一次 */
    fun needsRestart(done: Boolean, partial: Boolean, access: String?, now: String): Boolean = (done || partial) && access != now

    /** 一个源这次开跑前的整理：范围变了就清掉重来；还没读完就记下这次的范围。返回要不要跑 */
    fun prepare(store: Store, source: String, access: String): Boolean {
        if (needsRestart(store.done(source), store.partial(source), store.access(source), access)) store.reset(source)
        if (store.done(source) || store.partial(source)) return false
        store.setAccess(source, access)
        return true
    }

    // ---------------- 各源的读法 ----------------

    /** 水位格式 "a|b|c"：数字段，缺的按 0 */
    internal fun parts(c: String, n: Int): LongArray = LongArray(n) { i -> c.split('|').getOrNull(i)?.toLongOrNull() ?: 0L }

    /** 日历范围：过去的全部到未来一年，以第一次回填的时刻为准，之后续报不漂移 */
    fun calendarWindow(t0: Long): Pair<Long, Long> = 0L to (t0 + CALENDAR_AHEAD_DAYS * DAY_MS)

    private fun page(ctx: Context, s: DataSources.Source, cursor: String, now: Long): Page = when (s) {
        DataSources.Source.Contacts -> contacts(ctx, cursor)
        DataSources.Source.Calendar -> calendar(ctx, cursor, now)
        DataSources.Source.Sms -> sms(ctx, cursor, now)
        DataSources.Source.CallLog -> callLog(ctx, cursor, now)
        DataSources.Source.Photos -> photos(ctx, cursor, now)
        else -> Page(emptyList(), null)
    }

    /** 读取范围：变了（给了权限、开了小米「通知类短信」、相册从只给图片到也给了视频）就从头再报 */
    private fun access(ctx: Context, s: DataSources.Source): String = when (s) {
        DataSources.Source.Sms -> "$RULES|" + SmsAccess.fingerprint(ctx)
        DataSources.Source.Photos -> "$RULES|media:" + MediaRows.access(ctx)
        DataSources.Source.CallLog, DataSources.Source.Calendar -> RULES
        else -> "1"
    }

    private fun partialReason(ctx: Context, s: DataSources.Source): String? = when (s) {
        DataSources.Source.Sms -> SmsAccess.partialReason(ctx)
        else -> null
    }

    /** 水位同短信："起点时间|上限 _ID|上一批最小 _ID"，照片和视频按 Files 表的同一个 _ID 序列从新到旧 */
    private fun photos(ctx: Context, cursor: String, now: Long): Page {
        val (since, ceil, below) = idWindow(cursor, now) { MediaRows.maxId(ctx.contentResolver) }
        val items = mutableListOf<JsonObject>()
        var rows = 0
        var low = below
        val mediaLoc = androidx.core.content.ContextCompat.checkSelfPermission(ctx, android.Manifest.permission.ACCESS_MEDIA_LOCATION) ==
            android.content.pm.PackageManager.PERMISSION_GRANTED
        val taken = android.provider.MediaStore.MediaColumns.DATE_TAKEN
        val added = android.provider.MediaStore.MediaColumns.DATE_ADDED
        ctx.contentResolver.query(
            MediaRows.FILES, MediaRows.ROW_COLS,
            "${MediaRows.mediaClause(null)} AND ${android.provider.MediaStore.MediaColumns._ID}<? AND ($taken>=? OR ($taken IS NULL AND $added>=?))",
            arrayOf(below.toString(), since.toString(), (since / 1000).toString()), "${android.provider.MediaStore.MediaColumns._ID} DESC",
        )?.use { c -> while (c.moveToNext() && rows < BATCH) { rows++; low = c.getLong(0); items += MediaRows.item(ctx, c, mediaLoc) } }
        return Page(items, if (rows < BATCH) null else "$now|$ceil|$low")
    }

    /** 水位 = 上一批最后的 Contacts._ID */
    private fun contacts(ctx: Context, cursor: String): Page {
        val after = parts(cursor, 1)[0]
        val ids = mutableListOf<Long>()
        ctx.contentResolver.query(Contacts.CONTENT_URI, arrayOf(Contacts._ID), "${Contacts._ID}>?", arrayOf(after.toString()), "${Contacts._ID} ASC")
            ?.use { c -> while (c.moveToNext() && ids.size < BATCH) ids += c.getLong(0) }
        val items = ContactsData.load(ctx, ids).map { JsonObject(it + ("change" to JsonPrimitive("upsert"))) }
        return Page(items, if (ids.size < BATCH) null else ids.last().toString())
    }

    /** 水位 = "t0|已报实例数"：Instances 没有稳定 id，按开始时间从新到旧排序后跳过已报的 */
    private fun calendar(ctx: Context, cursor: String, now: Long): Page {
        val (t, skip) = parts(cursor, 2).let { (if (it[0] > 0) it[0] else now) to it[1] }
        val (from, to) = calendarWindow(t)
        val rows = mutableListOf<CalendarData.InstanceRow>()
        var seen = 0L
        CalendarData.instances(ctx, from, to, newestFirst = true) { r -> if (seen++ >= skip) rows += r; rows.size < BATCH }
        val rem = CalendarData.reminders(ctx, rows.map { it.eventId }.toSet())
        val items = rows.map { JsonObject(it.json(rem[it.eventId]) + ("change" to JsonPrimitive("upsert"))) }
        return Page(items, if (rows.size < BATCH) null else "$t|${skip + rows.size}")
    }

    /** 水位 = "起点时间|上限 _ID|上一批最小 _ID"：只报开始回填那一刻已有的（之后的归 SmsWatcher），从新到旧 */
    private fun sms(ctx: Context, cursor: String, now: Long): Page {
        val (since, ceil, below) = idWindow(cursor, now) { maxId(ctx, Telephony.Sms.CONTENT_URI, Telephony.Sms._ID) }
        val items = mutableListOf<JsonObject>()
        var rows = 0
        var low = below
        val names = NumberNames(ctx)
        ctx.contentResolver.query(Telephony.Sms.CONTENT_URI, SmsRows.COLS, smsWindow(below, since), null, "${Telephony.Sms._ID} DESC")?.use { c ->
            while (c.moveToNext() && rows < BATCH) {
                rows++; low = c.getLong(0)
                val type = c.getInt(5)
                if (type == Telephony.Sms.MESSAGE_TYPE_INBOX || type == Telephony.Sms.MESSAGE_TYPE_SENT) items += SmsRows.item(c, names)
            }
        }
        Log.i("PamDataBackfill", "sms below=$below since=$since rows=$rows items=${items.size}")
        return Page(items, if (rows < BATCH) null else "$now|$ceil|$low")
    }

    /** 短信库的条件把数字直接写进语句，不用 ? 绑定：绑定的参数一律是字符串，短信库对外给的不一定是原表（非默认短信 App 读的是视图，
     *  小米另有改动），列没有整数类型时「整数 >= 字符串」恒假、一行都不返回，回填就报 0 条还标成读完（T1）；写成数字和类型无关。 */
    internal fun smsWindow(below: Long, since: Long): String = "${Telephony.Sms._ID}<$below AND ${Telephony.Sms.DATE}>=$since"

    /** 同上：SmsWatcher 取水位之后的新短信 */
    internal fun smsAfter(id: Long): String = "${Telephony.Sms._ID}>$id"

    private fun callLog(ctx: Context, cursor: String, now: Long): Page {
        val (since, ceil, below) = idWindow(cursor, now) { maxId(ctx, CallLog.Calls.CONTENT_URI, CallLog.Calls._ID) }
        val items = mutableListOf<JsonObject>()
        var low = below
        ctx.contentResolver.query(
            CallLog.Calls.CONTENT_URI, CallRows.COLS, "${CallLog.Calls._ID}<? AND ${CallLog.Calls.DATE}>=?",
            arrayOf(below.toString(), since.toString()), "${CallLog.Calls._ID} DESC",
        )?.use { c -> while (c.moveToNext() && items.size < BATCH) { low = c.getLong(0); items += CallRows.item(c) } }
        return Page(items, if (items.size < BATCH) null else "$now|$ceil|$low")
    }

    /** 首次：起点时间 = 0（不设下限，全量），上限 = 当前最大 _ID，从上限 +1 往下读；之后照水位（第一段是开跑时刻，只用来认出水位已经有了）。
     *  旧版水位第一段是窗口起点（now - 90 天）：换规则时 prepare 已经整个清掉，不会接着用 */
    internal fun idWindow(cursor: String, now: Long, maxId: () -> Long): Triple<Long, Long, Long> {
        val p = parts(cursor, 3)
        if (p[0] > 0) return Triple(0L, p[1], p[2])
        val ceil = maxId()
        return Triple(0L, ceil, ceil + 1)
    }

    private fun maxId(ctx: Context, uri: android.net.Uri, col: String): Long =
        ctx.contentResolver.query(uri, arrayOf(col), null, null, "$col DESC")?.use { c -> if (c.moveToFirst()) c.getLong(0) else 0L } ?: 0L

    /** Core 回应里的 history.wait_ms（下一批前等多久；用户在前台时更久）；旧 Core 没给用 PAUSE_MS */
    internal fun waitMs(r: JsonObject): Long =
        ((r["history"] as? JsonObject)?.get("wait_ms") as? JsonPrimitive)?.content?.toLongOrNull()?.coerceIn(0L, 10 * 60_000L) ?: PAUSE_MS

    // ---------------- 调度 ----------------

    private const val PREFS = "pam_node_backfill"
    private var job: Job? = null

    /** sources.list 里 Core 已关读取的源（本地 id，如 sms）：整源 read_enabled=false，或本机那台设备的 read_enabled=false。
     *  控制视图的 devices 只列关着的设备（缺行 = 开），旧 Core 忽略 control_only 回完整行，两种形状都按同一规则判。
     *  返回 null = 回应里没有源列表（旧 Core / 不是这个方法的回应），调用方按旧行为照常扫。
     *  别的设备的开关不算：那台手机自己会照它的开关跳，这里只按本机（deviceId）判断。Core 那边的源名是 android.<源>。 */
    internal fun coreOffSources(r: JsonObject?, deviceId: String): Set<String>? {
        val rows = (r?.get("sources") as? JsonArray)?.mapNotNull { it as? JsonObject } ?: return null
        return rows.mapNotNull { row ->
            val core = row.str("source")?.takeIf { it.startsWith("android.") } ?: return@mapNotNull null
            val mineOff = row.objs("devices").any { it.str("device_id") == deviceId && it.bool("read_enabled") == false }
            core.removePrefix("android.").takeIf { row.bool("read_enabled") == false || mineOff }
        }.toSet()
    }

    /** 开扫前问一次 Core 哪些源还让读（CORE-135）：Core 已关读取的源记进 DataSources 的停采状态，本轮不读不报，等退避到点 / 数据源页改开关再试。
     *  只有「问到了、并且明确说关了」才跳：断网、Core 不在线、旧 Core 没这个方法都按旧行为照常扫，不能因为问不到就把所有源都停了。 */
    private suspend fun syncCoreOff(ctx: Context, g: dev.yoli.pam.Graph) {
        val r = runCatching { g.client.request("sources.list", jsonOf("control_only" to true), timeoutMs = 20_000, waitConnectedMs = 0) }
            .onFailure { Log.w("PamDataBackfill", "查 sources.list 没成，本轮按旧行为照常回读", it) }
            .getOrNull()
        for (id in coreOffSources(r, g.nodeId) ?: return) {
            val s = DataSources.Source.of(id)?.takeIf { it.backfill } ?: continue
            if (DataSources.coreOff(id)) continue // 已经停着（等退避到点 / 用户在数据源页关着）：不重复记一次
            Log.i("PamDataBackfill", "Core 已关闭「${dev.yoli.pam.tr(s.label).ifBlank { s.id }}」的读取（read_enabled=false），本轮回填跳过本地读取与上报")
            DataSources.markCoreOff(ctx, id)
        }
    }

    private class PrefsStore(ctx: Context) : Store {
        private val sp = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        override fun cursor(source: String) = sp.getString("cur.$source", "") ?: ""
        override fun setCursor(source: String, c: String) { sp.edit().putString("cur.$source", c).apply() }
        override fun done(source: String) = sp.getBoolean("done.$source", false)
        override fun setDone(source: String) { sp.edit().putBoolean("done.$source", true).remove("cur.$source").remove("partial.$source").apply() }
        override fun partial(source: String) = sp.getBoolean("partial.$source", false)
        override fun setPartial(source: String) { sp.edit().putBoolean("partial.$source", true).remove("cur.$source").apply() }
        override fun access(source: String): String? = sp.getString("acc.$source", null)
        override fun setAccess(source: String, a: String) { sp.edit().putString("acc.$source", a).apply() }
        override fun reset(source: String) {
            sp.edit().remove("done.$source").remove("cur.$source").remove("partial.$source").remove("acc.$source").apply()
        }
        /** 换了 Core（或重新登录到别的账号）：水位作废，重新回填 */
        fun bindOwner(owner: String) {
            if (sp.getString("owner", null) == owner) return
            sp.edit().clear().putString("owner", owner).apply()
        }
    }

    /** Core 设置 › 数据源点了「立即同步」（事件 ingest.sync_requested，source = android.<源>）：回填类的源从头再报一遍（Core 按 dedup_key 去重），再重挂采集器。
     *  只管回填类：录音 / 视频（android.recordings / android.videos）不在 DataSources.Source 里，这里照旧直接返回 —— 它们的「立即同步」由
     *  SyncKick.run 接上（D13：过去这两个源点同步是空转，现在会真踢一轮 MediaTextReader，踢不动的记 skipped 给上层显示）。 */
    fun resync(ctx: Context, source: String?) {
        val s = source?.removePrefix("android.")?.let { DataSources.Source.of(it) } ?: return
        if (s.backfill) PrefsStore(ctx.applicationContext).reset(s.id)
        DataSourceWatchers.syncLater(ctx)
    }

    /** 有要回填的源就起一个后台任务按顺序报（同时只跑一个）；没连上、没登录就什么都不做，等下次 kick。
     *  读完过的源也每次核对读取范围（权限变了要重来），所以只要有开着的回填源就会起任务 */
    @Synchronized fun kick(ctx: Context) {
        if (job?.isActive == true) return
        val g = runCatching { App.graph }.getOrNull() ?: return
        if (g.client.state.value !is dev.yoli.pam.net.ConnState.Connected) return
        val session = g.store.session() ?: return
        val store = PrefsStore(ctx.applicationContext).also { it.bindOwner(session.corePub.ifBlank { session.ownerId }) }
        val c = ctx.applicationContext
        // 开着（没被 Core 停采）的回填源一个都没有：不起任务，也不白问一次 sources.list
        if (DataSources.Source.entries.none { it.backfill && DataSources.active(c, it) }) return
        job = g.scope.launch(kotlinx.coroutines.Dispatchers.IO) {
            syncCoreOff(c, g) // 先同步 Core 的 read_enabled：已关读取的源 active 变 false，下面整轮都不读不报
            for (s in DataSources.Source.entries.filter { it.backfill && DataSources.active(c, it) }) {
                if (!DataSources.permissionGranted(c, s)) continue // 授权后回前台 sync 会再 kick
                if (!runCatching { prepare(store, s.id, access(c, s)) }.getOrDefault(false)) continue
                var wait = PAUSE_MS
                val ok = runCatching {
                    runSource(s.id, store, { cur -> page(c, s, cur, System.currentTimeMillis()) }, { items, done, why ->
                        runCatching {
                            g.client.request("device.data.publish", jsonOf(
                                "device_id" to g.nodeId, "source" to s.id, "items" to JsonArray(items), "mode" to "backfill", "done" to done,
                                "partial" to why, "device_now_ms" to System.currentTimeMillis(),
                            ).let { o -> JsonObject(o.filterValues { it !is kotlinx.serialization.json.JsonNull }) }, timeoutMs = 30_000, waitConnectedMs = 0)
                        }.onSuccess { r -> wait = waitMs(r) }.onFailure { e ->
                            // Core 说这个源关着：水位不动，停采，开回来后从这里接着读
                            if (e is dev.yoli.pam.net.RpcException && e.code == DataSources.SOURCE_OFF) DataSources.markCoreOff(c, s.id)
                        }.isSuccess
                    }, keepGoing = { DataSources.active(c, s) }, partial = { partialReason(c, s) }, nextPause = { wait })
                }.onFailure { Log.w("PamDataBackfill", "backfill ${s.id}", it) }.getOrDefault(false)
                if (!ok && g.client.state.value !is dev.yoli.pam.net.ConnState.Connected) break
            }
        }
    }
}
