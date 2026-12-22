// 日历命令（照 Muse calendar.*，muse-android 逆向 §1.3）：search / reminders.list 读，events.create|update|delete、reminders.set|remove 写。
// 用法：NodeExecutor.modules 里登记 CalendarCommands()；读走三档组 Calendar，写走 CalendarWrite；读写都走系统 CalendarContract（各账户日历都在里面）。
// CalendarData 是查询/成型的公共部分，CalendarWatcher 上报变化时用同一个形状。全天事件按日期（YYYY-MM-DD，结束日含当天）报，定时事件按本地时区 ISO 报。
package dev.yoli.pam.node

import android.Manifest
import android.content.ContentUris
import android.content.ContentValues
import android.content.Context
import android.provider.CalendarContract.Calendars
import android.provider.CalendarContract.Events
import android.provider.CalendarContract.Instances
import android.provider.CalendarContract.Reminders
import dev.yoli.pam.R
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import java.time.Instant
import java.time.LocalDate
import java.time.LocalDateTime
import java.time.ZoneId
import java.time.ZoneOffset

private const val DAY_MS = 86_400_000L
private const val HOUR_MS = 3_600_000L
/** 描述太长时截断，给模型看够用 */
private const val DESC_MAX = 2_000
/** 提醒最多提前 4 周（系统日历 App 的上限） */
private const val REMINDER_MAX_MINUTES = 28 * 24 * 60

internal object CalendarData {
    /** 对外的提醒方式名 ↔ Reminders.METHOD_* */
    val METHODS = linkedMapOf(
        "default" to Reminders.METHOD_DEFAULT, "alert" to Reminders.METHOD_ALERT, "email" to Reminders.METHOD_EMAIL,
        "sms" to Reminders.METHOD_SMS, "alarm" to Reminders.METHOD_ALARM,
    )

    fun methodName(m: Int) = METHODS.entries.firstOrNull { it.value == m }?.key ?: "alert"

    /** 全天事件的时间存的是 UTC 零点：按 UTC 取日期；end 是开区间，报成最后一天（含） */
    fun allDayDate(ms: Long, isEnd: Boolean): String =
        Instant.ofEpochMilli(if (isEnd) ms - 1 else ms).atZone(ZoneOffset.UTC).toLocalDate().toString()

    fun timeOut(ms: Long, allDay: Boolean, isEnd: Boolean): String = if (allDay) allDayDate(ms, isEnd) else NodeExecutor.iso(ms)

    /** RFC 2445 时长（P3600S、PT1H30M、P1D、P2W），重复事件用它代替 DTEND；解析不了返回 null */
    fun durationMs(s: String?): Long? {
        if (s.isNullOrBlank()) return null
        val m = Regex("""^([+-])?P(?:(\d+)W)?(?:(\d+)D)?(?:T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$""").matchEntire(s.trim().uppercase()) ?: return null
        val g = m.groupValues
        fun n(i: Int) = g[i].toLongOrNull() ?: 0L
        val ms = n(2) * 7 * DAY_MS + n(3) * DAY_MS + n(4) * HOUR_MS + n(5) * 60_000L + n(6) * 1000L
        return if (g[1] == "-") -ms else ms
    }

    /** 事件的提醒：event_id → [{reminder_id, minutes, method}] */
    fun reminders(ctx: Context, eventIds: Collection<Long>): Map<Long, List<JsonObject>> {
        if (eventIds.isEmpty()) return emptyMap()
        val out = HashMap<Long, MutableList<JsonObject>>()
        ctx.contentResolver.query(
            Reminders.CONTENT_URI, arrayOf(Reminders._ID, Reminders.EVENT_ID, Reminders.MINUTES, Reminders.METHOD),
            "${Reminders.EVENT_ID} IN (${eventIds.joinToString(",")})", null, "${Reminders.MINUTES} ASC",
        )?.use { c ->
            while (c.moveToNext()) out.getOrPut(c.getLong(1)) { mutableListOf() } +=
                jsonOf("reminder_id" to c.getLong(0).toString(), "minutes" to c.getInt(2), "method" to methodName(c.getInt(3)))
        }
        return out
    }

    /** 一条事件给模型看的形状（search、写命令结果、CalendarWatcher 上报共用） */
    fun eventJson(
        id: Long, title: String?, begin: Long, end: Long, allDay: Boolean, location: String?, calendar: String?, calendarId: Long,
        description: String?, recurring: Boolean, timezone: String?, reminders: List<JsonObject>?,
    ): JsonObject {
        val desc = description.orEmpty()
        return jsonOf(
            "event_id" to id.toString(),
            "title" to title.orEmpty(),
            "start" to timeOut(begin, allDay, false),
            "end" to timeOut(if (end > begin) end else begin + if (allDay) DAY_MS else 0L, allDay, true),
            "all_day" to allDay,
            "location" to location.orEmpty(),
            "calendar" to calendar.orEmpty(),
            "calendar_id" to calendarId.toString(),
            "description" to if (desc.length > DESC_MAX) desc.take(DESC_MAX) + "…" else desc,
            "recurring" to recurring,
            "timezone" to timezone.orEmpty(),
            "has_reminders" to !reminders.isNullOrEmpty(),
            "reminders" to JsonArray(reminders.orEmpty()),
        )
    }

    /** 某一段时间里的事件实例（重复事件每次发生各一条），按开始时间排；filter 返回 false 的跳过 */
    fun instances(ctx: Context, start: Long, end: Long, newestFirst: Boolean = false, each: (InstanceRow) -> Boolean) {
        val uri = Instances.CONTENT_URI.buildUpon().also { ContentUris.appendId(it, start); ContentUris.appendId(it, end) }.build()
        ctx.contentResolver.query(
            uri,
            arrayOf(
                Instances.EVENT_ID, Instances.TITLE, Instances.BEGIN, Instances.END, Instances.ALL_DAY, Instances.EVENT_LOCATION,
                Instances.CALENDAR_DISPLAY_NAME, Instances.CALENDAR_ID, Instances.DESCRIPTION, Instances.RRULE, Instances.EVENT_TIMEZONE,
                Instances.HAS_ALARM,
            ),
            null, null, "${Instances.BEGIN} " + if (newestFirst) "DESC" else "ASC",
        )?.use { c ->
            while (c.moveToNext()) {
                val r = InstanceRow(
                    c.getLong(0), c.getString(1), c.getLong(2), c.getLong(3), c.getInt(4) == 1, c.getString(5), c.getString(6),
                    c.getLong(7), c.getString(8), !c.getString(9).isNullOrBlank(), c.getString(10), c.getInt(11) == 1,
                )
                if (!each(r)) break
            }
        }
    }

    class InstanceRow(
        val eventId: Long, val title: String?, val begin: Long, val end: Long, val allDay: Boolean, val location: String?,
        val calendar: String?, val calendarId: Long, val description: String?, val recurring: Boolean, val timezone: String?,
        val hasAlarm: Boolean,
    ) {
        fun json(reminders: List<JsonObject>?) =
            eventJson(eventId, title, begin, end, allDay, location, calendar, calendarId, description, recurring, timezone, reminders)
    }

    /** Events 表里的一条（不展开重复），写命令改之前读原值、改完读回用 */
    class EventRow(
        val id: Long, val title: String?, val dtStart: Long, val dtEnd: Long?, val duration: String?, val allDay: Boolean,
        val location: String?, val calendar: String?, val calendarId: Long, val description: String?, val rrule: String?,
        val timezone: String?, val accessLevel: Int,
    ) {
        /** 结束时间：有 DTEND 用它，重复事件用 DTSTART + DURATION */
        val end: Long get() = dtEnd?.takeIf { it > 0 } ?: (dtStart + (durationMs(duration) ?: if (allDay) DAY_MS else HOUR_MS))
        val recurring: Boolean get() = !rrule.isNullOrBlank()
        val writable: Boolean get() = accessLevel >= Calendars.CAL_ACCESS_CONTRIBUTOR

        fun json(reminders: List<JsonObject>?) =
            eventJson(id, title, dtStart, end, allDay, location, calendar, calendarId, description, recurring, timezone, reminders)
    }

    fun events(ctx: Context, ids: Collection<Long>): Map<Long, EventRow> {
        if (ids.isEmpty()) return emptyMap()
        val out = HashMap<Long, EventRow>()
        ctx.contentResolver.query(
            Events.CONTENT_URI,
            arrayOf(
                Events._ID, Events.TITLE, Events.DTSTART, Events.DTEND, Events.DURATION, Events.ALL_DAY, Events.EVENT_LOCATION,
                Events.CALENDAR_DISPLAY_NAME, Events.CALENDAR_ID, Events.DESCRIPTION, Events.RRULE, Events.EVENT_TIMEZONE,
                Events.CALENDAR_ACCESS_LEVEL,
            ),
            "${Events._ID} IN (${ids.joinToString(",")}) AND ${Events.DELETED}=0", null, null,
        )?.use { c ->
            while (c.moveToNext()) out[c.getLong(0)] = EventRow(
                c.getLong(0), c.getString(1), c.getLong(2), if (c.isNull(3)) null else c.getLong(3), c.getString(4), c.getInt(5) == 1,
                c.getString(6), c.getString(7), c.getLong(8), c.getString(9), c.getString(10), c.getString(11), c.getInt(12),
            )
        }
        return out
    }

    /** 可写的可见日历：主日历在前 */
    fun writableCalendars(ctx: Context): List<Pair<Long, String>> =
        ctx.contentResolver.query(
            Calendars.CONTENT_URI, arrayOf(Calendars._ID, Calendars.CALENDAR_DISPLAY_NAME, Calendars.ACCOUNT_NAME),
            "${Calendars.CALENDAR_ACCESS_LEVEL}>=? AND ${Calendars.VISIBLE}=1", arrayOf(Calendars.CAL_ACCESS_CONTRIBUTOR.toString()),
            "${Calendars.IS_PRIMARY} DESC, ${Calendars._ID} ASC",
        )?.use { c ->
            buildList { while (c.moveToNext()) add(c.getLong(0) to listOfNotNull(c.getString(1), c.getString(2)?.let { "($it)" }).joinToString(" ")) }
        }.orEmpty()
}

class CalendarCommands : CommandModule {
    override val specs = listOf(
        CommandSpec(
            "calendar.search",
            "查手机日历里某段时间的事件（手机上所有账户的日历都算）。start_date 必填，ISO 日期（2026-11-05，表示当天 0 点）或带时区的时间；" +
                "end_date 可选，默认 start_date 之后 7 天，只给日期时含当天，最长跨度 366 天；query 可选，按标题、地点、描述里的关键词过滤（不区分大小写）。" +
                "返回 events 数组，按开始时间排，每项：event_id（改、删、加提醒用）、title、start、end、all_day、location、calendar（日历名）、calendar_id、" +
                "description、recurring（是否重复事件，重复事件每次发生各占一条，event_id 相同）、timezone、has_reminders、reminders[{reminder_id, minutes, method}]。" +
                "定时事件的 start/end 是本地时区 ISO 时间，告诉用户时按这个本地时间报，不要换算成 UTC；全天事件的 start/end 是日期，end 是最后一天（含当天）。" +
                "count 是本页条数，truncated=true 时用 next_offset 翻页。",
            required = mapOf("start_date" to str("开始，ISO 日期或时间")),
            optional = mapOf(
                "end_date" to str("结束，ISO 日期或时间，默认开始后 7 天"),
                "query" to str("标题 / 地点 / 描述关键词"),
                "limit" to int("每页最多条数，默认 50，上限 200"),
                "offset" to int("从第几条开始，默认 0"),
            ),
            permissions = listOf("calendar"),
            hitl = NodePolicy.Group.Calendar,
        ),
        CommandSpec(
            "calendar.events.create",
            "在手机日历新建事件。events_json 是数组（JSON 字符串或直接传数组都行），一次最多 ${PimArgs.MAX_ITEMS} 个，每项：" +
                "title（必填）、start（必填，ISO 时间如 2026-11-05T15:00 或 2026-11-05T15:00+08:00；全天事件写日期）、" +
                "end（可选，定时事件默认 start 后 1 小时；全天事件写最后一天，含当天，默认同一天）、all_day（可选，默认 false）、" +
                "location、description（可选）、calendar_id（可选，来自 calendar.search；不给就用手机上第一个可写日历，优先主日历）、" +
                "timezone（可选，IANA 时区如 Asia/Shanghai；不带偏移的时间按它解释，默认手机时区）。" +
                "返回 results，顺序同输入，ok=true 时带新事件（含 event_id），ok=false 时带 error。" +
                "新建前如用户说的时间有歧义（只说「下午」「周五」）要先确认；不要同一件事建两次，失败了先用 calendar.search 看是否已建上。" +
                "要提醒用 calendar.reminders.set 另加。",
            required = mapOf("events_json" to arr("要新建的事件数组")),
            permissions = listOf("calendar"),
            hitl = NodePolicy.Group.CalendarWrite,
            durable = true,
        ),
        CommandSpec(
            "calendar.events.update",
            "修改已有日历事件。updates_json 是数组，每项：event_id（必填，来自 calendar.search）加上要改的字段：title、start、end、all_day、location、" +
                "description、timezone，格式同 calendar.events.create；没给的字段不动，只改 start 不改 end 时整体平移保持时长。" +
                "重复事件改的是整个系列（所有发生），改之前要跟用户说明。返回 results，ok=true 时带改后的事件，ok=false 时带 error（如只读日历）。",
            required = mapOf("updates_json" to arr("修改列表，每项 {event_id, 要改的字段…}")),
            permissions = listOf("calendar"),
            hitl = NodePolicy.Group.CalendarWrite,
            durable = true,
        ),
        CommandSpec(
            "calendar.events.delete",
            "删除日历事件。targets_json 是数组，每项 {event_id}（来自 calendar.search）。重复事件会删掉整个系列；同步账户里的事件会同步删除，不可撤销。" +
                "删除前要先跟用户确认是哪一个事件。返回 results，每项 event_id、title、ok（false 带 error）。",
            required = mapOf("targets_json" to arr("要删除的事件，每项 {event_id}")),
            permissions = listOf("calendar"),
            hitl = NodePolicy.Group.CalendarWrite,
            durable = true,
        ),
        CommandSpec(
            "calendar.reminders.set",
            "给日历事件加提醒。reminders_json 是数组，每项：event_id（必填）、minutes（必填，提前多少分钟，0 表示开始时，最大 $REMINDER_MAX_MINUTES）、" +
                "method（可选，alert 通知（默认）/ email / sms / alarm / default）。同一事件已有相同 minutes 和 method 的提醒时不重复加，原样返回。" +
                "返回 results，ok=true 时带 reminder_id、event_id、minutes、method、fires_at（下一次提醒的本地时间，算不出时为 null）。",
            required = mapOf("reminders_json" to arr("提醒列表，每项 {event_id, minutes, method?}")),
            permissions = listOf("calendar"),
            hitl = NodePolicy.Group.CalendarWrite,
        ),
        CommandSpec(
            "calendar.reminders.list",
            "列出日历事件的提醒。targets_json 可选，每项 {event_id}，只看这些事件；不给就列从现在起 7 天内有提醒的事件。" +
                "返回 events 数组，每项是事件（字段同 calendar.search，start/end 是最近一次发生）加 reminders[{reminder_id, minutes, method, fires_at}]；" +
                "不给 targets_json 时另有 without_reminders（这 7 天里没有提醒的事件数）。",
            optional = mapOf("targets_json" to arr("只看这些事件，每项 {event_id}")),
            permissions = listOf("calendar"),
            hitl = NodePolicy.Group.Calendar,
        ),
        CommandSpec(
            "calendar.reminders.remove",
            "删除日历事件的提醒。targets_json 是数组，每项 {reminder_id}（删这一条），或 {event_id}（删这个事件的全部提醒），" +
                "或 {event_id, minutes}（只删提前这么多分钟的）。reminder_id 来自 calendar.reminders.list 或 calendar.search。" +
                "返回 results，每项 removed（删掉了几条）和 ok。",
            required = mapOf("targets_json" to arr("要删的提醒，每项 {reminder_id} 或 {event_id, minutes?}")),
            permissions = listOf("calendar"),
            hitl = NodePolicy.Group.CalendarWrite,
        ),
    )

    override suspend fun run(command: String, p: JsonObject, x: NodeCtx): JsonObject = when (command) {
        "calendar.search" -> search(p, x)
        "calendar.events.create" -> write(p, x, "events_json", this::create)
        "calendar.events.update" -> write(p, x, "updates_json", this::update)
        "calendar.events.delete" -> write(p, x, "targets_json", this::delete)
        "calendar.reminders.set" -> write(p, x, "reminders_json", this::setReminder)
        "calendar.reminders.list" -> listReminders(p, x)
        "calendar.reminders.remove" -> write(p, x, "targets_json", this::removeReminder)
        else -> invalid("不支持的命令：$command")
    }

    private suspend fun readPerm(x: NodeCtx) = x.need(listOf(Manifest.permission.READ_CALENDAR), tr(R.string.perm_calendar), "calendar")

    private suspend fun search(p: JsonObject, x: NodeCtx): JsonObject {
        val start = NodeExecutor.parseTime(p.str("start_date")) ?: invalid("缺少或无法识别 start_date（用 ISO 日期如 2026-11-05 或时间如 2026-11-05T09:00）")
        val end = p.str("end_date")?.takeIf { it.isNotBlank() }?.let { NodeExecutor.parseTime(it, endOfDay = true) ?: invalid("无法识别 end_date：$it") }
            ?: (start + 7 * DAY_MS)
        if (end <= start) invalid("end_date 要晚于 start_date")
        if (end - start > 366 * DAY_MS) invalid("时间跨度最长 366 天，请缩小范围")
        val q = p.str("query")?.trim()?.lowercase()?.takeIf { it.isNotEmpty() }
        val limit = (p.long("limit") ?: 50).toInt().coerceIn(1, 200)
        val offset = (p.long("offset") ?: 0).toInt().coerceAtLeast(0)
        readPerm(x)
        return withContext(Dispatchers.IO) {
            val rows = mutableListOf<CalendarData.InstanceRow>()
            var matched = 0
            var more = false
            CalendarData.instances(x.ctx, start, end) { r ->
                if (q != null && listOf(r.title, r.location, r.description).none { it?.lowercase()?.contains(q) == true }) return@instances true
                matched++
                when {
                    matched <= offset -> true
                    rows.size < limit -> { rows += r; true }
                    else -> { more = true; false }
                }
            }
            val rem = CalendarData.reminders(x.ctx, rows.map { it.eventId }.toSet())
            val list = rows.map { it.json(rem[it.eventId]) }
            jsonOf(
                "start" to NodeExecutor.iso(start), "end" to NodeExecutor.iso(end), "query" to q,
                "count" to list.size, "events" to JsonArray(list),
                "truncated" to more, "next_offset" to (if (more) offset + limit else null),
            )
        }
    }

    /** 写命令公共部分：要读写权限、逐项执行、单项失败只记在该项 */
    private suspend fun write(p: JsonObject, x: NodeCtx, key: String, one: (Context, JsonObject) -> JsonObject): JsonObject {
        val items = PimArgs.items(p, key)
        x.need(listOf(Manifest.permission.READ_CALENDAR, Manifest.permission.WRITE_CALENDAR), tr(R.string.perm_calendar), "calendar_write")
        return withContext(Dispatchers.IO) {
            val results = items.mapIndexed { i, o ->
                ensureActive() // Core 停了这一轮（invoke.cancel）：没写的不再写
                try {
                    JsonObject(mapOf<String, JsonElement>("index" to JsonPrimitive(i), "ok" to JsonPrimitive(true)) + one(x.ctx, o))
                } catch (e: PimArgs.ItemError) {
                    jsonOf("index" to i, "ok" to false, "error" to e.message)
                } catch (e: RpcException) {
                    throw e // 整条命令做不了（如没有可写日历），不按单项报
                } catch (e: kotlinx.coroutines.CancellationException) {
                    throw e
                } catch (e: Exception) {
                    jsonOf("index" to i, "ok" to false, "error" to "系统日历拒绝了这次写入：${e.message ?: e.javaClass.simpleName}")
                }
            }
            val ok = results.count { it["ok"] == JsonPrimitive(true) }
            jsonOf("count" to results.size, "succeeded" to ok, "failed" to results.size - ok, "results" to JsonArray(results))
        }
    }

    // ---- 时间解析 ----

    private fun zoneOf(o: JsonObject): ZoneId? = o.str("timezone")?.trim()?.takeIf { it.isNotEmpty() }?.let {
        runCatching { ZoneId.of(it) }.getOrElse { _ -> throw PimArgs.ItemError("无法识别 timezone：$it（用 IANA 名，如 Asia/Shanghai）") }
    }

    /** 定时事件的时间：不带偏移的 LocalDateTime 按 zone 解释，其余交给 parseTime */
    private fun timeMs(s: String, zone: ZoneId?, field: String): Long {
        if (zone != null) runCatching { LocalDateTime.parse(s.trim()) }.getOrNull()?.let { return it.atZone(zone).toInstant().toEpochMilli() }
        return NodeExecutor.parseTime(s.trim()) ?: throw PimArgs.ItemError("无法识别 $field：$s（用 ISO 时间如 2026-11-05T15:00）")
    }

    /** 全天事件的日期：给的是日期就取日期，给的是时间就取它在本地（或 zone）的日期 */
    private fun dateOf(s: String, zone: ZoneId?, field: String): LocalDate {
        runCatching { LocalDate.parse(s.trim()) }.getOrNull()?.let { return it }
        val ms = timeMs(s, zone, field)
        return Instant.ofEpochMilli(ms).atZone(zone ?: ZoneId.systemDefault()).toLocalDate()
    }

    private fun utcMidnight(d: LocalDate) = d.atStartOfDay(ZoneOffset.UTC).toInstant().toEpochMilli()

    /** 算出 DTSTART / 结束（开区间）；全天事件结束日含当天，存成次日 UTC 零点 */
    private fun span(startS: String, endS: String?, allDay: Boolean, zone: ZoneId?, keepDurationMs: Long?): Pair<Long, Long> {
        if (allDay) {
            val sd = dateOf(startS, zone, "start")
            val ed = endS?.takeIf { it.isNotBlank() }?.let { dateOf(it, zone, "end") }
            val endExclusive = when {
                ed != null -> { if (ed < sd) throw PimArgs.ItemError("end 不能早于 start"); ed.plusDays(1) }
                keepDurationMs != null -> sd.plusDays((keepDurationMs / DAY_MS).coerceAtLeast(1))
                else -> sd.plusDays(1)
            }
            return utcMidnight(sd) to utcMidnight(endExclusive)
        }
        val s = timeMs(startS, zone, "start")
        val e = endS?.takeIf { it.isNotBlank() }?.let { timeMs(it, zone, "end") } ?: (s + (keepDurationMs ?: HOUR_MS))
        if (e <= s) throw PimArgs.ItemError("end 要晚于 start")
        return s to e
    }

    /** 写入时间：重复事件用 DURATION（系统要求），普通事件用 DTEND */
    private fun putTimes(v: ContentValues, start: Long, end: Long, allDay: Boolean, tz: String, recurring: Boolean) {
        v.put(Events.DTSTART, start)
        v.put(Events.ALL_DAY, if (allDay) 1 else 0)
        v.put(Events.EVENT_TIMEZONE, if (allDay) "UTC" else tz)
        if (recurring) {
            v.putNull(Events.DTEND)
            v.put(Events.DURATION, if (allDay) "P${((end - start) / DAY_MS).coerceAtLeast(1)}D" else "P${(end - start) / 1000}S")
        } else {
            v.put(Events.DTEND, end)
            v.putNull(Events.DURATION) // 系统不许 DTEND 和 DURATION 同时有值
        }
    }

    private fun eventId(o: JsonObject): Long =
        o.str("event_id")?.trim()?.toLongOrNull() ?: throw PimArgs.ItemError("缺少或无效的 event_id（用 calendar.search 返回的 event_id）")

    private fun loadEvent(ctx: Context, id: Long): CalendarData.EventRow =
        CalendarData.events(ctx, listOf(id))[id] ?: throw PimArgs.ItemError("找不到 event_id=$id 的事件，可能已被删除")

    private fun readBack(ctx: Context, id: Long): JsonObject {
        val e = CalendarData.events(ctx, listOf(id))[id] ?: throw PimArgs.ItemError("已写入但读回失败，稍后用 calendar.search 查看")
        return jsonOf("event" to e.json(CalendarData.reminders(ctx, listOf(id))[id]))
    }

    // ---- 事件 ----

    private fun create(ctx: Context, o: JsonObject): JsonObject {
        val title = o.str("title")?.trim()?.takeIf { it.isNotEmpty() } ?: throw PimArgs.ItemError("缺少 title")
        val startS = o.str("start")?.takeIf { it.isNotBlank() } ?: throw PimArgs.ItemError("缺少 start")
        val allDay = o.bool("all_day") ?: false
        val zone = zoneOf(o)
        val cals = CalendarData.writableCalendars(ctx)
        if (cals.isEmpty()) fail("unavailable", "手机上没有可写的日历（可能只登录了只读日历账户），没法新建事件。请用户在手机日历 App 里添加一个账户或本地日历。")
        val calId = o.str("calendar_id")?.trim()?.takeIf { it.isNotEmpty() }?.let { s ->
            val id = s.toLongOrNull() ?: throw PimArgs.ItemError("calendar_id 无效：$s")
            if (cals.none { it.first == id })
                throw PimArgs.ItemError("calendar_id=$id 不存在或不可写；可写的日历：" + cals.joinToString("；") { "${it.first} ${it.second}" })
            id
        } ?: cals.first().first
        val (start, end) = span(startS, o.str("end"), allDay, zone, null)
        val v = ContentValues().apply {
            put(Events.CALENDAR_ID, calId)
            put(Events.TITLE, title)
            o.str("location")?.let { put(Events.EVENT_LOCATION, it) }
            o.str("description")?.let { put(Events.DESCRIPTION, it) }
            putTimes(this, start, end, allDay, (zone ?: ZoneId.systemDefault()).id, recurring = false)
        }
        val uri = ctx.contentResolver.insert(Events.CONTENT_URI, v) ?: throw PimArgs.ItemError("系统日历没有返回新事件")
        return readBack(ctx, ContentUris.parseId(uri))
    }

    private fun update(ctx: Context, o: JsonObject): JsonObject {
        val id = eventId(o)
        val old = loadEvent(ctx, id)
        if (!old.writable) throw PimArgs.ItemError("这个事件所在的日历（${old.calendar.orEmpty()}）是只读的，改不了")
        val v = ContentValues()
        if (o.containsKey("title")) v.put(Events.TITLE, o.str("title")?.trim()?.takeIf { it.isNotEmpty() } ?: throw PimArgs.ItemError("title 不能清空"))
        if (o.containsKey("location")) v.put(Events.EVENT_LOCATION, o.str("location").orEmpty())
        if (o.containsKey("description")) v.put(Events.DESCRIPTION, o.str("description").orEmpty())
        val startS = o.str("start")?.takeIf { it.isNotBlank() }
        val endS = o.str("end")?.takeIf { it.isNotBlank() }
        val allDay = o.bool("all_day") ?: old.allDay
        val zone = zoneOf(o)
        if (startS != null || endS != null || allDay != old.allDay || zone != null) {
            // 没给 start 时用原开始时间（全天事件用原日期）；只给 start 时保持原时长
            val baseStart = startS ?: if (old.allDay) CalendarData.allDayDate(old.dtStart, false) else NodeExecutor.iso(old.dtStart)
            val keep = if (endS == null) (old.end - old.dtStart).takeIf { allDay == old.allDay } else null
            val (s, e) = span(baseStart, endS, allDay, zone, keep)
            putTimes(v, s, e, allDay, (zone?.id ?: old.timezone?.takeIf { !old.allDay } ?: ZoneId.systemDefault().id), old.recurring)
        }
        if (v.size() == 0) throw PimArgs.ItemError("没有要改的字段（可改 title、start、end、all_day、location、description、timezone）")
        val n = ctx.contentResolver.update(ContentUris.withAppendedId(Events.CONTENT_URI, id), v, null, null)
        if (n <= 0) throw PimArgs.ItemError("系统日历没有改动这条事件")
        return readBack(ctx, id)
    }

    private fun delete(ctx: Context, o: JsonObject): JsonObject {
        val id = eventId(o)
        val old = loadEvent(ctx, id)
        if (!old.writable) throw PimArgs.ItemError("这个事件所在的日历（${old.calendar.orEmpty()}）是只读的，删不了")
        val n = ctx.contentResolver.delete(ContentUris.withAppendedId(Events.CONTENT_URI, id), null, null)
        if (n <= 0) throw PimArgs.ItemError("系统日历没有删掉这条事件")
        return jsonOf("event_id" to id.toString(), "title" to old.title.orEmpty(), "recurring" to old.recurring)
    }

    // ---- 提醒 ----

    /** 下一次（从现在起）发生的开始时间；没有就 null */
    private fun nextBegin(ctx: Context, e: CalendarData.EventRow): Long? {
        val now = System.currentTimeMillis()
        if (!e.recurring) return e.dtStart.takeIf { e.end > now }
        var next: Long? = null
        CalendarData.instances(ctx, now, now + 366 * DAY_MS) { r -> if (r.eventId == e.id) { next = r.begin; false } else true }
        return next
    }

    /** 全天事件的提醒按本地当天 0 点往前算（系统日历 App 的做法） */
    private fun firesAt(begin: Long?, allDay: Boolean, minutes: Int): String? {
        begin ?: return null
        val base = if (allDay) Instant.ofEpochMilli(begin).atZone(ZoneOffset.UTC).toLocalDate().atStartOfDay(ZoneId.systemDefault()).toInstant().toEpochMilli() else begin
        return NodeExecutor.iso(base - minutes * 60_000L)
    }

    private fun setReminder(ctx: Context, o: JsonObject): JsonObject {
        val id = eventId(o)
        val minutes = o.long("minutes")?.toInt() ?: throw PimArgs.ItemError("缺少 minutes（提前多少分钟）")
        if (minutes !in 0..REMINDER_MAX_MINUTES) throw PimArgs.ItemError("minutes 要在 0 到 $REMINDER_MAX_MINUTES 之间")
        val methodName = o.str("method")?.trim()?.lowercase()?.takeIf { it.isNotEmpty() } ?: "alert"
        val method = CalendarData.METHODS[methodName] ?: throw PimArgs.ItemError("method 只能是 ${CalendarData.METHODS.keys.joinToString(" / ")}")
        val e = loadEvent(ctx, id)
        if (!e.writable) throw PimArgs.ItemError("这个事件所在的日历（${e.calendar.orEmpty()}）是只读的，加不了提醒")
        val existing = CalendarData.reminders(ctx, listOf(id))[id].orEmpty()
            .firstOrNull { it.long("minutes")?.toInt() == minutes && it.str("method") == methodName }
        val reminderId = existing?.str("reminder_id") ?: run {
            val v = ContentValues().apply {
                put(Reminders.EVENT_ID, id); put(Reminders.MINUTES, minutes); put(Reminders.METHOD, method)
            }
            val uri = ctx.contentResolver.insert(Reminders.CONTENT_URI, v) ?: throw PimArgs.ItemError("系统日历没有返回新提醒")
            ContentUris.parseId(uri).toString()
        }
        return jsonOf(
            "reminder_id" to reminderId, "event_id" to id.toString(), "title" to e.title.orEmpty(),
            "minutes" to minutes, "method" to methodName, "already_existed" to (existing != null),
            "fires_at" to firesAt(nextBegin(ctx, e), e.allDay, minutes),
        )
    }

    private suspend fun listReminders(p: JsonObject, x: NodeCtx): JsonObject {
        val targets = PimArgs.items(p, "targets_json", required = false)
        val ids = targets.map { it.str("event_id")?.trim()?.toLongOrNull() ?: invalid("targets_json 每项要有有效的 event_id") }.distinct()
        readPerm(x)
        return withContext(Dispatchers.IO) {
            val ctx = x.ctx
            fun withFires(ev: JsonObject, begin: Long?, allDay: Boolean, rem: List<JsonObject>) = JsonObject(
                ev + ("reminders" to JsonArray(rem.map { r ->
                    JsonObject(r + ("fires_at" to (firesAt(begin, allDay, r.long("minutes")?.toInt() ?: 0)?.let { JsonPrimitive(it) } ?: JsonNull)))
                })),
            )
            if (ids.isNotEmpty()) {
                val evs = CalendarData.events(ctx, ids)
                val rem = CalendarData.reminders(ctx, ids)
                val list = ids.mapNotNull { id ->
                    val e = evs[id] ?: return@mapNotNull null
                    val r = rem[id].orEmpty()
                    val next = nextBegin(ctx, e)
                    // 重复事件报最近一次发生的时间
                    val ev = if (next != null && e.recurring)
                        CalendarData.eventJson(e.id, e.title, next, next + (e.end - e.dtStart), e.allDay, e.location, e.calendar, e.calendarId, e.description, true, e.timezone, r)
                    else e.json(r)
                    withFires(ev, next, e.allDay, r)
                }
                val missing = ids.filter { it !in evs }.map { it.toString() }
                return@withContext jsonOf("count" to list.size, "events" to JsonArray(list), "not_found" to missing)
            }
            val now = System.currentTimeMillis()
            val firstByEvent = LinkedHashMap<Long, CalendarData.InstanceRow>()
            CalendarData.instances(ctx, now, now + 7 * DAY_MS) { r -> firstByEvent.putIfAbsent(r.eventId, r); firstByEvent.size < 500 }
            val rem = CalendarData.reminders(ctx, firstByEvent.keys)
            val list = firstByEvent.values.filter { !rem[it.eventId].isNullOrEmpty() }.map { r ->
                val rs = rem.getValue(r.eventId)
                withFires(r.json(rs), r.begin, r.allDay, rs)
            }
            jsonOf(
                "start" to NodeExecutor.iso(now), "end" to NodeExecutor.iso(now + 7 * DAY_MS),
                "count" to list.size, "events" to JsonArray(list), "without_reminders" to firstByEvent.size - list.size,
            )
        }
    }

    private fun removeReminder(ctx: Context, o: JsonObject): JsonObject {
        val rid = o.str("reminder_id")?.trim()?.takeIf { it.isNotEmpty() }
        if (rid != null) {
            val id = rid.toLongOrNull() ?: throw PimArgs.ItemError("reminder_id 无效：$rid")
            val n = ctx.contentResolver.delete(ContentUris.withAppendedId(Reminders.CONTENT_URI, id), null, null)
            if (n <= 0) throw PimArgs.ItemError("找不到 reminder_id=$id 的提醒，可能已被删除")
            return jsonOf("reminder_id" to id.toString(), "removed" to n)
        }
        if (o.str("event_id") == null) throw PimArgs.ItemError("每项要给 reminder_id 或 event_id")
        val id = eventId(o)
        val e = loadEvent(ctx, id)
        if (!e.writable) throw PimArgs.ItemError("这个事件所在的日历（${e.calendar.orEmpty()}）是只读的，删不了提醒")
        val minutes = o.long("minutes")?.toInt()
        val (sel, args) = if (minutes != null) "${Reminders.EVENT_ID}=? AND ${Reminders.MINUTES}=?" to arrayOf(id.toString(), minutes.toString())
            else "${Reminders.EVENT_ID}=?" to arrayOf(id.toString())
        val n = ctx.contentResolver.delete(Reminders.CONTENT_URI, sel, args)
        return jsonOf("event_id" to id.toString(), "title" to e.title.orEmpty(), "minutes" to minutes, "removed" to n)
    }
}
