// 摘要类节点命令（C0 设计 §2.1 D/I 行、§8「四个 summary 命令」）：给 Core 的摄取层和 agent 一次看清一类数据的全貌，不逐条翻页。
// contacts.summary：通讯录规模、星标、常见公司、近 30 天改过的；calendar.range：一段时间（默认 [-7 天, +30 天]）的全部事件实例与按日历计数；
// photos.meta_summary：相册元数据（按月 / 按天 / 相册 / 来源计数，抽样读 EXIF 聚成地点），不传图；usage.summary：应用使用时长（需「使用情况访问」特殊授权）；
// apps.list：装了哪些 App 与最近使用（只读、不弹授权，Core 的执行环境路由 pam.venue 据此判断某个 App 在不在手机上、常不常用）。
// 用法：NodeExecutor.modules 里列 SummaryCommands()；聚合逻辑在 Summaries（纯函数，单测直接测）。
package dev.yoli.pam.node

import android.Manifest
import android.app.AppOpsManager
import android.app.usage.UsageStatsManager
import android.content.ContentResolver
import android.content.ContentUris
import android.content.Context
import android.content.Intent
import android.media.ExifInterface
import android.os.Build
import android.os.Bundle
import android.os.Process
import android.provider.ContactsContract.CommonDataKinds.Email
import android.provider.ContactsContract.CommonDataKinds.Organization
import android.provider.ContactsContract.CommonDataKinds.Phone
import android.provider.ContactsContract.Contacts
import android.provider.ContactsContract.Data
import android.provider.MediaStore
import android.provider.Settings
import dev.yoli.pam.R
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonObject
import java.time.Instant
import java.time.ZoneId
import kotlin.math.roundToLong

/** 纯聚合：输入已读出的行，输出给模型看的 JSON 片段 */
object Summaries {
    fun <K> top(counts: Map<K, Int>, n: Int): List<Pair<K, Int>> =
        counts.entries.sortedWith(compareByDescending<Map.Entry<K, Int>> { it.value }.thenBy { it.key.toString() }).take(n).map { it.key to it.value }

    class Person(val name: String, val starred: Boolean, val updated: Long, val phones: Int, val emails: Int, val company: String?)

    fun contacts(rows: List<Person>, now: Long, topN: Int = 10): JsonObject {
        val companies = rows.mapNotNull { it.company?.trim()?.takeIf { c -> c.isNotEmpty() } }.groupingBy { it }.eachCount()
        val recent = rows.filter { it.updated >= now - 30 * DataBackfill.DAY_MS }.sortedByDescending { it.updated }
        return jsonOf(
            "total" to rows.size,
            "starred" to rows.count { it.starred },
            "with_phone" to rows.count { it.phones > 0 },
            "with_email" to rows.count { it.emails > 0 },
            "companies" to top(companies.filterValues { it >= 2 }, topN).map { (c, n) -> jsonOf("company" to c, "count" to n) },
            "starred_names" to rows.filter { it.starred }.map { it.name }.sorted().take(topN * 3),
            "updated_30d" to recent.size,
            "recently_updated" to recent.take(topN).map { jsonOf("name" to it.name, "last_updated" to NodeExecutor.iso(it.updated)) },
        )
    }

    class Photo(val taken: Long, val album: String?, val source: String, val lat: Double? = null, val lon: Double? = null, val video: Boolean = false)

    /** 地点按 ~0.05°（约 5 km）网格聚；按天计数只在范围 ≤ 62 天时给 */
    fun photos(rows: List<Photo>, start: Long, end: Long, zone: ZoneId, locSampled: Int, topN: Int = 10): JsonObject {
        fun date(ms: Long) = Instant.ofEpochMilli(ms).atZone(zone).toLocalDate()
        val byMonth = rows.groupingBy { date(it.taken).toString().take(7) }.eachCount().toSortedMap()
        val byDay = if (end - start <= 62 * DataBackfill.DAY_MS) rows.groupingBy { date(it.taken).toString() }.eachCount().toSortedMap() else null
        val located = rows.filter { it.lat != null && it.lon != null }
        val cells = located.groupBy { ((it.lat!! * 20).roundToLong()) to ((it.lon!! * 20).roundToLong()) }
        val places = cells.values.sortedByDescending { it.size }.take(topN).map { g ->
            jsonOf(
                "latitude" to Math.round(g.map { it.lat!! }.average() * 1e4) / 1e4,
                "longitude" to Math.round(g.map { it.lon!! }.average() * 1e4) / 1e4,
                "count" to g.size,
                "first" to date(g.minOf { it.taken }).toString(),
                "last" to date(g.maxOf { it.taken }).toString(),
            )
        }
        return jsonOf(
            "total" to rows.size,
            "videos" to rows.count { it.video },
            "first_taken" to rows.minOfOrNull { it.taken }?.let { NodeExecutor.iso(it) },
            "last_taken" to rows.maxOfOrNull { it.taken }?.let { NodeExecutor.iso(it) },
            "by_month" to JsonObject(byMonth.mapValues { kotlinx.serialization.json.JsonPrimitive(it.value) }),
            "by_day" to byDay?.let { m -> JsonObject(m.mapValues { kotlinx.serialization.json.JsonPrimitive(it.value) }) },
            "albums" to top(rows.groupingBy { it.album ?: "" }.eachCount().filterKeys { it.isNotEmpty() }, topN).map { (a, n) -> jsonOf("album" to a, "count" to n) },
            "sources" to JsonObject(rows.groupingBy { it.source }.eachCount().toSortedMap().mapValues { kotlinx.serialization.json.JsonPrimitive(it.value) }),
            "places" to places,
            "location_sampled" to locSampled,
            "location_found" to located.size,
        )
    }

    /** 有一类读不到时盖在 photos() 结果上：读不到的那类计数写「不可读」，不写 0（bugs-0.3.9.3 A14） */
    fun unreadable(g: MediaRows.Gate): JsonObject {
        val note = MediaRows.partialNote(g)
        if (note.isEmpty()) return JsonObject(emptyMap())
        return jsonOf(*(note + listOfNotNull(
            ("videos" to "不可读（没有视频权限）").takeIf { "video" in g.missing },
            ("total_note" to "total 只算读得到的${g.wanted.filterNot { it in g.missing }.joinToString("和", transform = MediaRows::kindLabel)}").takeIf { g.missing.isNotEmpty() },
        )).toTypedArray())
    }

    class AppUsage(val pkg: String, val label: String, val foregroundMs: Long, val lastUsed: Long)

    fun usage(rows: List<AppUsage>, limit: Int): JsonObject {
        val used = rows.filter { it.foregroundMs >= 60_000 }.sortedByDescending { it.foregroundMs }
        return jsonOf(
            "total_minutes" to used.sumOf { it.foregroundMs } / 60_000,
            "app_count" to used.size,
            "apps" to used.take(limit).map {
                jsonOf("package" to it.pkg, "app_name" to it.label, "minutes" to it.foregroundMs / 60_000,
                    "last_used" to (if (it.lastUsed > 0) NodeExecutor.iso(it.lastUsed) else null))
            },
        )
    }

    /** apps.list：桌面上能打开的 App（launchers = 包名 → 名称），有使用情况授权时带近 days 天的最近使用和前台分钟数；最近用过的排前，没用过的按名称 */
    fun apps(launchers: Map<String, String>, use: Map<String, AppUsage>?, limit: Int): JsonObject {
        val rows = launchers.entries.sortedWith(
            compareByDescending<Map.Entry<String, String>> { use?.get(it.key)?.lastUsed ?: 0L }.thenBy { it.value }.thenBy { it.key },
        )
        return jsonOf(
            "count" to rows.size,
            "usage_access" to (use != null),
            "apps" to rows.take(limit).map { (pkg, label) ->
                val u = use?.get(pkg)
                jsonOf("package" to pkg, "app_name" to label,
                    "last_used" to (u?.lastUsed?.takeIf { it > 0 }?.let(NodeExecutor::iso)),
                    "minutes" to (u?.let { it.foregroundMs / 60_000 }))
            },
        )
    }
}

class SummaryCommands : CommandModule {
    override val specs = listOf(
        CommandSpec(
            "contacts.summary",
            "手机通讯录概况（不列全部联系人）：total 总人数、starred 星标人数、with_phone / with_email 有电话 / 邮箱的人数、companies（≥2 人的公司及人数）、" +
                "starred_names 星标联系人名字、updated_30d 近 30 天新增或改过的人数、recently_updated（最近改过的 {name, last_updated}）。要找具体某人用 contacts.search。",
            permissions = listOf("contacts"), hitl = NodePolicy.Group.Contacts,
        ),
        CommandSpec(
            "calendar.range",
            "列出手机日历一段时间内的全部事件实例（不按关键词过滤）。start_date / end_date 可选，ISO 日期或时间，默认前 7 天到后 30 天，最长 366 天。" +
                "返回 events（字段同 calendar.search，按开始时间排）、count、by_calendar（每个日历的事件数）、truncated（超过 limit 时为 true，用 next_offset 翻页）。" +
                "定时事件按本地时间报给用户。",
            optional = mapOf(
                "start_date" to str("开始，ISO 日期或时间，默认 7 天前"),
                "end_date" to str("结束，ISO 日期或时间，默认 30 天后；只给日期时含当天"),
                "limit" to int("最多条数，默认 200，上限 500"),
                "offset" to int("从第几条开始，默认 0"),
            ),
            permissions = listOf("calendar"), hitl = NodePolicy.Group.Calendar,
        ),
        CommandSpec(
            "photos.meta_summary",
            "相册元数据概况，不传图、看不到内容：一段时间（start_date / end_date，默认近 30 天，最长 366 天）里照片和视频的 total（含视频）、videos（其中视频数）、first_taken / last_taken、" +
                "by_month（月 → 张数）、by_day（范围 ≤62 天时给）、albums（相册及张数）、sources（camera / screenshots / downloads / other 计数）、" +
                "places（抽样读拍摄地点，按约 5 公里聚合：{latitude, longitude, count, first, last}，只有授予「照片位置」权限才有）。要看具体照片用 photos.search。" +
                "没给视频权限时 videos 是「不可读」并带 permission_missing / access_note：那是读不到，不是没有视频。",
            optional = mapOf(
                "start_date" to str("开始，ISO 日期或时间，默认 30 天前"),
                "end_date" to str("结束，ISO 日期或时间，默认现在；只给日期时含当天"),
            ),
            permissions = listOf("photos"), hitl = NodePolicy.Group.Photos,
        ),
        CommandSpec(
            "usage.summary",
            "手机应用使用时长：days 天内（默认 1 = 今天 0 点起，最多 30）每个应用在前台的分钟数，按时长倒序，只列用过 ≥1 分钟的。" +
                "返回 total_minutes、app_count、apps[{package, app_name, minutes, last_used}]。需要用户在系统设置里给 Familiar「使用情况访问」权限，" +
                "没给时返回 permission_denied，照实告诉用户去哪里开，不要猜使用情况。",
            optional = mapOf("days" to int("统计几天，默认 1（今天），最多 30"), "limit" to int("最多列几个应用，默认 20，上限 100")),
        ),
        CommandSpec(
            "apps.list",
            "手机上装了哪些 App（桌面上能打开的），只读，不弹授权。返回 count、usage_access（有没有「使用情况访问」授权）、" +
                "apps[{package, app_name, last_used, minutes}]：有授权时带近 days 天（默认 7）的最近使用时间和前台分钟数，最近用过的排前；没授权时这两项为空、按名称排。",
            optional = mapOf("days" to int("看几天内的使用情况，默认 7，最多 30"), "limit" to int("最多列几个，默认 300，上限 500")),
        ),
    )

    override suspend fun run(command: String, p: JsonObject, x: NodeCtx): JsonObject = when (command) {
        "contacts.summary" -> contacts(x)
        "calendar.range" -> calendarRange(p, x)
        "photos.meta_summary" -> photos(p, x)
        "usage.summary" -> usage(p, x)
        "apps.list" -> apps(p, x)
        else -> invalid("不支持的命令：$command")
    }

    // ---------------- apps.list ----------------

    private suspend fun apps(p: JsonObject, x: NodeCtx): JsonObject = withContext(Dispatchers.IO) {
        val days = (p.long("days") ?: 7).toInt().coerceIn(1, 30)
        val limit = (p.long("limit") ?: 300).toInt().coerceIn(1, 500)
        val pm = x.ctx.packageManager
        @Suppress("DEPRECATION")
        val launchers = pm.queryIntentActivities(Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER), 0)
            .map { it.activityInfo.packageName }.filter { it != x.ctx.packageName }.distinct()
            .associateWith { runCatching { pm.getApplicationLabel(pm.getApplicationInfo(it, 0)).toString() }.getOrDefault(it) }
        val use = if (!usageGranted(x.ctx)) null else runCatching {
            val end = System.currentTimeMillis()
            val usm = x.ctx.getSystemService(Context.USAGE_STATS_SERVICE) as UsageStatsManager
            usm.queryAndAggregateUsageStats(end - days * DataBackfill.DAY_MS, end).values
                .associate { it.packageName to Summaries.AppUsage(it.packageName, "", it.totalTimeInForeground, it.lastTimeUsed) }
        }.getOrNull()
        Summaries.apps(launchers, use, limit)
    }

    // ---------------- contacts.summary ----------------

    private suspend fun contacts(x: NodeCtx): JsonObject {
        x.need(listOf(Manifest.permission.READ_CONTACTS), tr(R.string.perm_contacts), "contacts")
        return withContext(Dispatchers.IO) {
            val cr = x.ctx.contentResolver
            class Acc(val name: String, val starred: Boolean, val updated: Long) { var phones = 0; var emails = 0; var company: String? = null }
            val rows = HashMap<Long, Acc>()
            cr.query(Contacts.CONTENT_URI, arrayOf(Contacts._ID, Contacts.DISPLAY_NAME_PRIMARY, Contacts.STARRED, Contacts.CONTACT_LAST_UPDATED_TIMESTAMP), null, null, null)
                ?.use { c -> while (c.moveToNext()) rows[c.getLong(0)] = Acc(c.getString(1) ?: "", c.getInt(2) == 1, c.getLong(3)) }
            cr.query(Data.CONTENT_URI, arrayOf(Data.CONTACT_ID, Data.MIMETYPE, Data.DATA1), "${Data.MIMETYPE} IN (?,?,?)",
                arrayOf(Phone.CONTENT_ITEM_TYPE, Email.CONTENT_ITEM_TYPE, Organization.CONTENT_ITEM_TYPE), null)?.use { c ->
                while (c.moveToNext()) {
                    val r = rows[c.getLong(0)] ?: continue
                    when (c.getString(1)) {
                        Phone.CONTENT_ITEM_TYPE -> r.phones++
                        Email.CONTENT_ITEM_TYPE -> r.emails++
                        else -> if (r.company == null) r.company = c.getString(2)
                    }
                }
            }
            Summaries.contacts(rows.values.map { Summaries.Person(it.name, it.starred, it.updated, it.phones, it.emails, it.company) }, System.currentTimeMillis())
        }
    }

    // ---------------- calendar.range ----------------

    private fun range(p: JsonObject, defBack: Long, defAhead: Long): Pair<Long, Long> {
        val now = System.currentTimeMillis()
        val start = p.str("start_date")?.takeIf { it.isNotBlank() }?.let { NodeExecutor.parseTime(it) ?: invalid("无法识别 start_date：$it") } ?: (now - defBack)
        val end = p.str("end_date")?.takeIf { it.isNotBlank() }?.let { NodeExecutor.parseTime(it, endOfDay = true) ?: invalid("无法识别 end_date：$it") } ?: (now + defAhead)
        if (end <= start) invalid("end_date 要晚于 start_date")
        if (end - start > 366 * DataBackfill.DAY_MS) invalid("时间跨度最长 366 天，请缩小范围")
        return start to end
    }

    private suspend fun calendarRange(p: JsonObject, x: NodeCtx): JsonObject {
        val (start, end) = range(p, DataBackfill.CALENDAR_PAST_DAYS * DataBackfill.DAY_MS, DataBackfill.CALENDAR_FUTURE_DAYS * DataBackfill.DAY_MS)
        val limit = (p.long("limit") ?: 200).toInt().coerceIn(1, 500)
        val offset = (p.long("offset") ?: 0).toInt().coerceAtLeast(0)
        x.need(listOf(Manifest.permission.READ_CALENDAR), tr(R.string.perm_calendar), "calendar")
        return withContext(Dispatchers.IO) {
            val rows = mutableListOf<CalendarData.InstanceRow>()
            val perCal = HashMap<String, Int>()
            var n = 0
            CalendarData.instances(x.ctx, start, end) { r ->
                perCal.merge(r.calendar.orEmpty(), 1, Int::plus)
                if (n++ >= offset && rows.size < limit) rows += r
                true
            }
            val rem = CalendarData.reminders(x.ctx, rows.map { it.eventId }.toSet())
            val more = n > offset + rows.size
            jsonOf(
                "start" to NodeExecutor.iso(start), "end" to NodeExecutor.iso(end),
                "events" to rows.map { it.json(rem[it.eventId]) },
                "count" to rows.size, "total" to n,
                "by_calendar" to Summaries.top(perCal, 50).map { (c, k) -> jsonOf("calendar" to c, "count" to k) },
                "truncated" to more, "next_offset" to (if (more) offset + rows.size else null),
                "timezone" to ZoneId.systemDefault().id,
            )
        }
    }

    // ---------------- photos.meta_summary ----------------

    private suspend fun photos(p: JsonObject, x: NodeCtx): JsonObject {
        val (start, end) = range(p, 30 * DataBackfill.DAY_MS, 0L)
        val firstGate = MediaRows.gate(MediaRows.reach(x.ctx), "all")
        val asked = MediaReask.maybeAsk(x, firstGate.missing)
        val gate = if (firstGate.missing.isEmpty()) firstGate else MediaRows.gate(MediaRows.reach(x.ctx), "all") // 前台弹框可能刚给了
        if (gate.blocked) fail("permission_denied", MediaRows.blockedMessage(gate, asked))
        val mediaLoc = x.granted(Manifest.permission.ACCESS_MEDIA_LOCATION)
        return withContext(Dispatchers.IO) {
            val cr = x.ctx.contentResolver
            class R0(val id: Long, val taken: Long, val album: String?, val path: String?, val video: Boolean)
            val raw = mutableListOf<R0>()
            val taken = MediaStore.MediaColumns.DATE_TAKEN
            val added = MediaStore.MediaColumns.DATE_ADDED
            val q = Bundle().apply {
                putString(ContentResolver.QUERY_ARG_SQL_SELECTION, "${MediaRows.mediaClause(null)} AND (($taken >= ? AND $taken < ?) OR ($taken IS NULL AND $added >= ? AND $added < ?))")
                putStringArray(ContentResolver.QUERY_ARG_SQL_SELECTION_ARGS, arrayOf(start.toString(), end.toString(), (start / 1000).toString(), (end / 1000).toString()))
                putString(ContentResolver.QUERY_ARG_SQL_SORT_ORDER, "$taken DESC")
            }
            cr.query(MediaRows.FILES, arrayOf(MediaStore.MediaColumns._ID, taken, added, MediaStore.MediaColumns.BUCKET_DISPLAY_NAME, MediaStore.MediaColumns.RELATIVE_PATH, MediaRows.C_TYPE), q, null)?.use { c ->
                while (c.moveToNext() && raw.size < PHOTO_MAX) {
                    val t = if (c.isNull(1) || c.getLong(1) <= 0) c.getLong(2) * 1000 else c.getLong(1)
                    raw += R0(c.getLong(0), t, c.getString(3), c.getString(4), c.getInt(5) == MediaRows.TYPE_VIDEO)
                }
            }
            // 地点：均匀抽样最多 LOC_SAMPLE 张读 EXIF（逐张开原图，不能全读）
            val step = if (raw.size <= LOC_SAMPLE) 1 else raw.size / LOC_SAMPLE
            val locs = HashMap<Long, Pair<Double, Double>>()
            var sampled = 0
            if (mediaLoc) for (i in raw.indices step step) {
                if (sampled >= LOC_SAMPLE) break
                sampled++
                MediaRows.location(x.ctx, raw[i].id, raw[i].video)?.let { locs[raw[i].id] = it }
            }
            val rows = raw.map { r -> Summaries.Photo(r.taken, r.album, MediaRows.sourceOf(r.path, r.album), locs[r.id]?.first, locs[r.id]?.second, r.video) }
            JsonObject(Summaries.photos(rows, start, end, ZoneId.systemDefault(), sampled) + Summaries.unreadable(gate) + listOfNotNull(
                "start" to kotlinx.serialization.json.JsonPrimitive(NodeExecutor.iso(start)),
                "end" to kotlinx.serialization.json.JsonPrimitive(NodeExecutor.iso(end)),
                ("truncated" to kotlinx.serialization.json.JsonPrimitive(true)).takeIf { raw.size >= PHOTO_MAX },
                ("location_note" to kotlinx.serialization.json.JsonPrimitive("手机未授予「照片位置」权限，没有拍摄地点。")).takeIf { !mediaLoc },
            ))
        }
    }

    // ---------------- usage.summary ----------------

    private fun usageGranted(ctx: Context): Boolean {
        val ops = ctx.getSystemService(Context.APP_OPS_SERVICE) as AppOpsManager
        val mode = if (Build.VERSION.SDK_INT >= 29) ops.unsafeCheckOpNoThrow(AppOpsManager.OPSTR_GET_USAGE_STATS, Process.myUid(), ctx.packageName)
        else @Suppress("DEPRECATION") ops.checkOpNoThrow(AppOpsManager.OPSTR_GET_USAGE_STATS, Process.myUid(), ctx.packageName)
        return mode == AppOpsManager.MODE_ALLOWED
    }

    private suspend fun usage(p: JsonObject, x: NodeCtx): JsonObject {
        val days = (p.long("days") ?: 1).toInt().coerceIn(1, 30)
        val limit = (p.long("limit") ?: 20).toInt().coerceIn(1, 100)
        if (!usageGranted(x.ctx)) {
            // 特殊授权只能在系统设置里开：在前台就直接跳过去
            if (x.isForeground()) runCatching {
                x.ctx.startActivity(Intent(Settings.ACTION_USAGE_ACCESS_SETTINGS).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
            }
            fail("permission_denied", tr(R.string.nd_usage_denied))
        }
        return withContext(Dispatchers.IO) {
            val zone = ZoneId.systemDefault()
            val end = System.currentTimeMillis()
            val start = java.time.LocalDate.now(zone).minusDays((days - 1).toLong()).atStartOfDay(zone).toInstant().toEpochMilli()
            val usm = x.ctx.getSystemService(Context.USAGE_STATS_SERVICE) as UsageStatsManager
            val pm = x.ctx.packageManager
            val rows = usm.queryAndAggregateUsageStats(start, end).values.filter { it.packageName != x.ctx.packageName }.map { u ->
                val label = runCatching { pm.getApplicationLabel(pm.getApplicationInfo(u.packageName, 0)).toString() }.getOrDefault(u.packageName)
                Summaries.AppUsage(u.packageName, label, u.totalTimeInForeground, u.lastTimeUsed)
            }
            JsonObject(Summaries.usage(rows, limit) + mapOf(
                "start" to kotlinx.serialization.json.JsonPrimitive(NodeExecutor.iso(start)),
                "end" to kotlinx.serialization.json.JsonPrimitive(NodeExecutor.iso(end)),
            ))
        }
    }

    companion object {
        private val IMAGES = MediaStore.Images.Media.EXTERNAL_CONTENT_URI
        /** 一次最多统计多少张；地点最多抽样读多少张的 EXIF */
        const val PHOTO_MAX = 20_000
        const val LOC_SAMPLE = 200
    }
}
