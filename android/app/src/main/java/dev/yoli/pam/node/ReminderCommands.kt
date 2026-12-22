// 提醒命令（照 Muse reminder.*，muse-android 逆向 §1.3）：reminder.set / update / dismiss / snooze / list / dismiss_all。
// 用法：NodeExecutor.modules 里登记 ReminderCommands()；命令不设 hitl、无 permission tag（Muse 表：HITL 无），timeout 10 s。
// 本地提醒：AlarmManager 到点打 ReminderReceiver 发通知，记录存 SharedPreferences（ReminderStore）；开机 BootReceiver 调 ReminderStore.restoreAll 重挂。
package dev.yoli.pam.node

import android.app.AlarmManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import dev.yoli.pam.App
import dev.yoli.pam.R
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import java.time.Instant
import java.time.ZoneId

class ReminderCommands : CommandModule {
    override val specs = listOf(
        CommandSpec(
            "reminder.set",
            "在手机上设本地提醒：到点由 Familiar 弹一条通知（不是时钟 App 的响铃闹钟；要响铃叫醒用 alarm.set）。" +
                "reminders_json 是数组（JSON 字符串或直接传数组都行），一次最多 ${PimArgs.MAX_ITEMS} 个，每项：" +
                "title（必填，通知标题，写清要做的事，如「给妈妈打电话」）、time（必填，提醒时刻，带时区的 ISO 时间如 2026-11-05T09:00:00+08:00，" +
                "不带时区按手机本地时区；也可传 Unix 秒 / 毫秒）、body（可选，通知正文）、repeat（可选，none / daily / weekly，默认 none 只提醒一次）。" +
                "time 已过去时：repeat=none 这一项报错；daily / weekly 自动顺延到下一次。" +
                "返回 results（顺序同输入），每项：index、ok、reminder 对象（reminder_id、title、body、time_local、repeat、status）；ok=false 时带 error。" +
                "可能带 warning：精确闹钟权限没开时会晚几分钟；通知权限关着时到点不会弹出。向用户报时间按 time_local（手机本地时区）说。" +
                "同一件事不要重复设：先 reminder.list 看是否已有。",
            required = mapOf("reminders_json" to arr("提醒数组，每项 {title, time, body?, repeat?}")),
        ),
        CommandSpec(
            "reminder.update",
            "修改 Familiar 设过的提醒。updates_json 是数组，每项：reminder_id（必填，来自 reminder.set / reminder.list）加上要改的字段：" +
                "title、body、time、repeat，格式同 reminder.set；没给的字段不动，body 传空字符串表示清空。" +
                "改了 time 会按新时间重新挂上（已触发过的也会重新变成 scheduled）；新 time 已过去且 repeat=none 时这一项报错。" +
                "返回 results，每项 ok=true 时带改后的 reminder，ok=false 时带 error。",
            required = mapOf("updates_json" to arr("修改数组，每项 {reminder_id, 要改的字段…}")),
        ),
        CommandSpec(
            "reminder.dismiss",
            "删除提醒（取消还没到点的，并从列表移除，不可撤销）。targets_json 是数组，每项 {reminder_id}。" +
                "返回 results，每项 index、reminder_id、ok（false 表示没找到，带 error）。",
            required = mapOf("targets_json" to arr("要删除的提醒，每项 {reminder_id}")),
        ),
        CommandSpec(
            "reminder.snooze",
            "把提醒推迟：从现在起过 minutes 分钟再提醒一次。targets_json 是数组，每项：reminder_id（必填）、minutes（可选，1–1440，默认 10）。" +
                "重复提醒推迟后，下一次触发完会照原来的 daily / weekly 节奏继续（从推迟后的时刻算起）。" +
                "返回 results，每项 ok=true 时带推迟后的 reminder（time_local 是新的提醒时刻），ok=false 时带 error。",
            required = mapOf("targets_json" to arr("要推迟的提醒，每项 {reminder_id, minutes?}")),
        ),
        CommandSpec(
            "reminder.list",
            "列出 Familiar 设过的提醒（只有 Familiar 自己的，不含日历提醒、其他 App 的提醒）。" +
                "返回 count 和 reminders 数组（还没到点的在前、按时间排；已触发的在后），每项：reminder_id、title、body、time_local（下次或上次提醒的本地时刻）、" +
                "repeat、status（scheduled 等待中 / fired 已触发的一次性提醒，保留 7 天）。",
        ),
        CommandSpec(
            "reminder.dismiss_all",
            "删除 Familiar 设过的全部提醒（含已触发的记录，不可撤销）。只在用户明确说「全部删掉」时用。返回 dismissed（删了几个）。",
        ),
    )

    override suspend fun run(command: String, p: JsonObject, x: NodeCtx): JsonObject = when (command) {
        "reminder.set" -> batch(p, "reminders_json") { set(x, it) }.withWarning(x)
        "reminder.update" -> batch(p, "updates_json") { update(x, it) }.withWarning(x)
        "reminder.dismiss" -> batch(p, "targets_json") { dismiss(x, it) }
        "reminder.snooze" -> batch(p, "targets_json") { snooze(x, it) }.withWarning(x)
        "reminder.list" -> withContext(Dispatchers.IO) {
            val list = ReminderStore.list(x.ctx).sortedWith(compareBy<ReminderStore.Reminder>({ it.status != ReminderStore.SCHEDULED }, { it.time }))
            jsonOf("count" to list.size, "reminders" to JsonArray(list.map { it.json() }))
        }
        "reminder.dismiss_all" -> withContext(Dispatchers.IO) { jsonOf("dismissed" to ReminderStore.clear(x.ctx)) }
        else -> invalid("不支持的命令：$command")
    }

    /** 批量命令公共部分：逐项执行、单项失败只记在该项 */
    private suspend fun batch(p: JsonObject, key: String, one: (JsonObject) -> JsonObject): JsonObject {
        val items = PimArgs.items(p, key)
        return withContext(Dispatchers.IO) {
            val results = items.mapIndexed { i, o ->
                try {
                    JsonObject(jsonOf("index" to i, "ok" to true) + one(o))
                } catch (e: PimArgs.ItemError) {
                    jsonOf("index" to i, "ok" to false, "error" to e.message)
                } catch (e: kotlinx.coroutines.CancellationException) {
                    throw e
                } catch (e: Exception) {
                    jsonOf("index" to i, "ok" to false, "error" to "手机端出错：${e.message ?: e.javaClass.simpleName}")
                }
            }
            val ok = results.count { it["ok"] == JsonPrimitive(true) }
            jsonOf("count" to results.size, "succeeded" to ok, "failed" to results.size - ok, "results" to JsonArray(results))
        }
    }

    /** 精确闹钟没授权（API 31+）、通知发不出时，在结果里告诉模型 */
    private fun JsonObject.withWarning(x: NodeCtx): JsonObject {
        val w = buildList {
            if (!ReminderStore.canExact(x.ctx)) add("系统没给 Familiar「闹钟和提醒」（精确闹钟）权限，提醒可能晚几分钟才弹出")
            if (!x.notifier.canRemind()) add("Familiar 的通知权限或「到点提醒」通知渠道被关了，到点不会弹出通知，请用户在系统设置里打开")
        }
        return if (w.isEmpty()) this else JsonObject(this + ("warning" to JsonPrimitive(w.joinToString("；"))))
    }

    private fun set(x: NodeCtx, o: JsonObject): JsonObject {
        val title = o.str("title")?.trim()?.takeIf { it.isNotEmpty() }?.take(200) ?: throw PimArgs.ItemError("缺少 title")
        val time = parseTime(o) ?: throw PimArgs.ItemError("缺少或无法解析 time（要 ISO 时间，如 2026-11-05T09:00:00+08:00）")
        val repeat = repeatOf(o.str("repeat")) ?: ReminderStore.NONE
        val at = futureOrFail(time, repeat)
        if (ReminderStore.count(x.ctx) >= ReminderStore.MAX) throw PimArgs.ItemError("提醒已有 ${ReminderStore.MAX} 个上限，先用 reminder.dismiss 删掉不要的")
        val r = ReminderStore.add(x.ctx, title, o.str("body")?.take(1000) ?: "", at, repeat)
        return jsonOf("reminder" to r.json())
    }

    private fun update(x: NodeCtx, o: JsonObject): JsonObject {
        val id = idOf(o)
        val old = ReminderStore.get(x.ctx, id) ?: throw PimArgs.ItemError("找不到 reminder_id=$id（用 reminder.list 查看）")
        val title = if (o.containsKey("title")) o.str("title")?.trim()?.takeIf { it.isNotEmpty() }?.take(200) ?: throw PimArgs.ItemError("title 不能为空") else old.title
        val body = if (o.containsKey("body")) o.str("body")?.take(1000) ?: "" else old.body
        val repeat = if (o.containsKey("repeat")) repeatOf(o.str("repeat")) ?: throw PimArgs.ItemError("repeat 只能是 none / daily / weekly") else old.repeat
        val newTime = if (o.containsKey("time")) parseTime(o) ?: throw PimArgs.ItemError("无法解析 time") else null
        val r = if (newTime != null) ReminderStore.put(x.ctx, old.copy(title = title, body = body, repeat = repeat, time = futureOrFail(newTime, repeat), status = ReminderStore.SCHEDULED), "updated")
        else ReminderStore.put(x.ctx, old.copy(title = title, body = body, repeat = repeat), "updated")
        return jsonOf("reminder" to r.json())
    }

    private fun dismiss(x: NodeCtx, o: JsonObject): JsonObject {
        val id = idOf(o)
        ReminderStore.remove(x.ctx, id) ?: throw PimArgs.ItemError("找不到 reminder_id=$id")
        return jsonOf("reminder_id" to id)
    }

    private fun snooze(x: NodeCtx, o: JsonObject): JsonObject {
        val id = idOf(o)
        val old = ReminderStore.get(x.ctx, id) ?: throw PimArgs.ItemError("找不到 reminder_id=$id")
        val minutes = (o.long("minutes") ?: 10L).coerceIn(1L, 1440L)
        val r = ReminderStore.put(x.ctx, old.copy(time = System.currentTimeMillis() + minutes * 60_000L, status = ReminderStore.SCHEDULED), "snoozed")
        return jsonOf("minutes" to minutes, "reminder" to r.json())
    }

    private fun idOf(o: JsonObject) = o.str("reminder_id")?.trim()?.takeIf { it.isNotEmpty() } ?: throw PimArgs.ItemError("缺少 reminder_id")

    private fun parseTime(o: JsonObject): Long? = NodeExecutor.parseTime(PimArgs.prim(o["time"])?.trim())

    private fun repeatOf(s: String?): String? = when (s?.trim()?.lowercase()) {
        null, "", "none", "once" -> ReminderStore.NONE
        "daily", "day" -> ReminderStore.DAILY
        "weekly", "week" -> ReminderStore.WEEKLY
        else -> null
    }

    /** 已过去：一次性的报错，重复的顺延到下一次 */
    private fun futureOrFail(time: Long, repeat: String): Long {
        val now = System.currentTimeMillis()
        if (time > now) return time
        if (repeat == ReminderStore.NONE) throw PimArgs.ItemError("time ${NodeExecutor.iso(time)} 已经过去了，一次性提醒请给将来的时间")
        return ReminderStore.nextOccurrence(time, repeat, now)
    }
}

/** 提醒记录与 AlarmManager 登记。所有写入都经这里，顺便向数据源 reminders 报变更（RemindersWatcher） */
object ReminderStore {
    const val NONE = "none"
    const val DAILY = "daily"
    const val WEEKLY = "weekly"
    const val SCHEDULED = "scheduled"
    const val FIRED = "fired"
    const val MAX = 200
    const val ACTION_FIRE = "dev.yoli.pam.REMINDER_FIRE"
    const val EXTRA_ID = "reminder_id"

    private const val PREFS = "pam_node_reminders"
    private const val KEY = "list"
    /** 已触发的一次性提醒保留多久（给 reminder.list 看） */
    private const val FIRED_KEEP_MS = 7 * 86_400_000L

    data class Reminder(val id: String, val title: String, val body: String, val time: Long, val repeat: String, val status: String) {
        /** 给模型看的一条；数据源 reminders 上报也是这个形状（另加 event / timestamp_local） */
        fun json(): JsonObject = jsonOf(
            "reminder_id" to id, "title" to title, "body" to body, "time_local" to NodeExecutor.iso(time),
            "repeat" to repeat, "status" to status,
        )
    }

    private fun sp(ctx: Context) = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    @Synchronized fun list(ctx: Context): List<Reminder> {
        val s = sp(ctx).getString(KEY, null) ?: return emptyList()
        val now = System.currentTimeMillis()
        return runCatching {
            (Json.parseToJsonElement(s) as JsonArray).mapNotNull { e ->
                val o = e as? JsonObject ?: return@mapNotNull null
                Reminder(
                    o.str("id") ?: return@mapNotNull null, o.str("title") ?: "", o.str("body") ?: "",
                    o.long("time") ?: return@mapNotNull null, o.str("repeat") ?: NONE, o.str("status") ?: SCHEDULED,
                )
            }.filter { it.status == SCHEDULED || it.time > now - FIRED_KEEP_MS }
        }.getOrElse { emptyList() }
    }

    @Synchronized private fun save(ctx: Context, list: List<Reminder>) {
        val arr = JsonArray(list.map { r ->
            buildJsonObject {
                put("id", r.id); put("title", r.title); put("body", r.body)
                put("time", r.time); put("repeat", r.repeat); put("status", r.status)
            }
        })
        sp(ctx).edit().putString(KEY, arr.toString()).apply()
    }

    @Synchronized fun get(ctx: Context, id: String): Reminder? = list(ctx).firstOrNull { it.id == id }

    @Synchronized fun count(ctx: Context): Int = list(ctx).size

    @Synchronized fun add(ctx: Context, title: String, body: String, time: Long, repeat: String): Reminder {
        val r = Reminder("rem_" + java.util.UUID.randomUUID().toString().replace("-", "").take(12), title, body, time, repeat, SCHEDULED)
        save(ctx, list(ctx) + r)
        schedule(ctx, r)
        publish(r, "created")
        return r
    }

    /** 整条替换（update / snooze / 触发后改状态）；scheduled 的重新挂上，fired 的摘掉 */
    @Synchronized fun put(ctx: Context, r: Reminder, event: String): Reminder {
        save(ctx, list(ctx).map { if (it.id == r.id) r else it })
        if (r.status == SCHEDULED) schedule(ctx, r) else cancel(ctx, r.id)
        publish(r, event)
        return r
    }

    @Synchronized fun remove(ctx: Context, id: String): Reminder? {
        val all = list(ctx)
        val r = all.firstOrNull { it.id == id } ?: return null
        cancel(ctx, id)
        save(ctx, all - r)
        publish(r, "dismissed")
        return r
    }

    @Synchronized fun clear(ctx: Context): Int {
        val all = list(ctx)
        all.forEach { cancel(ctx, it.id) }
        save(ctx, emptyList())
        all.forEach { publish(it, "dismissed") }
        return all.size
    }

    /** 开机 / 覆盖安装后系统里的 AlarmManager 登记全没了：把 scheduled 的重挂一遍。
     *  关机期间错过的：一次性的马上补弹（5 秒后），重复的顺延到下一次 */
    @Synchronized fun restoreAll(ctx: Context) {
        val now = System.currentTimeMillis()
        val all = list(ctx)
        var changed = false
        val fixed = all.map { r ->
            if (r.status != SCHEDULED || r.time > now) r
            else { changed = true; r.copy(time = if (r.repeat == NONE) now + 5_000L else nextOccurrence(r.time, r.repeat, now)) }
        }
        if (changed) save(ctx, fixed)
        fixed.filter { it.status == SCHEDULED }.forEach { schedule(ctx, it) }
    }

    /** ReminderReceiver 到点调：发通知；重复的挂下一次，一次性的标 fired。报数据源 event=fired */
    @Synchronized fun fire(ctx: Context, id: String) {
        val r = get(ctx, id) ?: return
        if (r.status != SCHEDULED) return
        val body = r.body.ifBlank { tr(R.string.nd_reminder_due, NodeExecutor.iso(r.time)) }
        runCatching { App.graph.notifier.reminder(r.title, body) }
        val next = if (r.repeat == NONE) r.copy(status = FIRED) else r.copy(time = nextOccurrence(r.time, r.repeat, System.currentTimeMillis()))
        put(ctx, next, "fired")
    }

    /** 重复提醒在 now 之后的下一次（按本地时区加天 / 周，跨夏令时也保持钟点） */
    fun nextOccurrence(time: Long, repeat: String, now: Long): Long {
        if (repeat == NONE) return time
        val zone = ZoneId.systemDefault()
        var t = Instant.ofEpochMilli(time).atZone(zone)
        val step = if (repeat == WEEKLY) 7L else 1L
        // 先按整段跳过去，避免很久以前的时间逐天循环
        val behindDays = (now - time) / 86_400_000L
        if (behindDays > step) t = t.plusDays((behindDays / step - 1) * step)
        while (t.toInstant().toEpochMilli() <= now) t = t.plusDays(step)
        return t.toInstant().toEpochMilli()
    }

    fun canExact(ctx: Context): Boolean =
        Build.VERSION.SDK_INT < 31 || ctx.getSystemService(AlarmManager::class.java).canScheduleExactAlarms()

    private fun publish(r: Reminder, event: String) =
        DataSources.publish("reminders", listOf(JsonObject(r.json() + jsonOf("event" to event, "timestamp_local" to NodeExecutor.iso(System.currentTimeMillis())))))

    /** 每条提醒一个 PendingIntent：data URI 带 id，Intent.filterEquals 区分（request code 都用 0） */
    private fun pending(ctx: Context, id: String, flags: Int): PendingIntent? =
        PendingIntent.getBroadcast(
            ctx, 0,
            Intent(ctx, ReminderReceiver::class.java).setAction(ACTION_FIRE).setData(Uri.parse("pam-reminder://$id")).putExtra(EXTRA_ID, id),
            flags or PendingIntent.FLAG_IMMUTABLE,
        )

    private fun schedule(ctx: Context, r: Reminder) {
        val am = ctx.getSystemService(AlarmManager::class.java)
        val pi = pending(ctx, r.id, PendingIntent.FLAG_UPDATE_CURRENT) ?: return
        // 没有精确闹钟权限（API 31+ 用户可关）：退回非精确的 setAndAllowWhileIdle，Doze 下可能晚几分钟
        try {
            if (canExact(ctx)) am.setExactAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, r.time, pi)
            else am.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, r.time, pi)
        } catch (_: SecurityException) {
            am.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, r.time, pi)
        }
    }

    private fun cancel(ctx: Context, id: String) {
        val pi = pending(ctx, id, PendingIntent.FLAG_NO_CREATE) ?: return
        ctx.getSystemService(AlarmManager::class.java).cancel(pi)
        pi.cancel()
    }
}
