// 闹钟命令（照 Muse alarm.*，muse-android 逆向 §1.3）：alarm.set / update / dismiss / list / dismiss_all。
// 用法：NodeExecutor.modules 里登记 AlarmCommands()；命令不设 hitl（Muse 表：HITL 无），timeout 10 s。
// Android 没有读写第三方闹钟的公开 API，只能发 AlarmClock intent 交给系统时钟 App；App 在后台时 Android 10+ 禁止启动 Activity，改发通知让用户点。
package dev.yoli.pam.node

import android.content.Context
import android.content.Intent
import android.provider.AlarmClock
import dev.yoli.pam.R
import dev.yoli.pam.proto.bool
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
import kotlinx.serialization.json.longOrNull
import kotlinx.serialization.json.put
import java.time.DayOfWeek
import java.time.LocalTime
import java.time.ZonedDateTime
import java.util.Calendar

/** 闹钟真设上没有（T-173）：打开了时钟 App 才算设上；只发了「点这里设闹钟」通知的等用户点开。纯函数。 */
object AlarmVia {
    fun set(via: String): Boolean = via != "notification"

    /** 修改要不要落登记：没碰时钟（unchanged）或真交给了时钟才算；只发通知的不算 */
    fun applied(via: String): Boolean = via == "unchanged" || set(via)

    fun note(waiting: Int): String? = if (waiting == 0) null else
        "其中 $waiting 个还没设上：Familiar 在后台，只发了通知「点击设置闹钟」，用户点开才会真正设上，也不在 Familiar 设过的闹钟里；" +
            "不要说已经设好，请提醒用户去点通知"
}

class AlarmCommands : CommandModule {
    override val specs = listOf(
        CommandSpec(
            "alarm.set",
            "在手机系统时钟 App 里设闹钟（交给 AlarmClock.ACTION_SET_ALARM，不是 Familiar 自己响铃）。alarms_json 是数组（JSON 字符串或直接传数组都行），每项：" +
                "hour（必填，0–23）、minute（必填，0–59）、label（可选，闹钟标签）、days（可选，周几重复，数组，1=周一…7=周日，不给或空数组表示只响一次）、" +
                "vibrate（可选，true / false，默认 true）、skip_ui（可选，默认 true，跳过时钟 App 的确认界面；false 会打开设置页让用户检查，适合重要闹钟）。" +
                "App 在前台时直接打开时钟 App；后台时发通知「点这里设闹钟」（Android 10+ 禁止后台启动 Activity），点开才设上，结果里带 via: notification。" +
                "via=notification 的那项 set=false、没有 alarm_id，还没设上，不要说成已设。" +
                "一次最多 10 个闹钟（太多会连开多个时钟页面）。返回 results 数组（顺序同输入），每项：index、ok（true / false）、set（真设上了没有）、alarm_id（本地记录 id，update / dismiss 用）、" +
                "hour、minute、label、days、next_trigger_local（下次响铃的本地时间，ISO 格式；只响一次的算成明天或后天那个时刻）、via（opened_clock_app 或 notification）；" +
                "ok=false 时带 error。整体返回 count / succeeded / failed / note（后台 + 通知权限关着时会说明打不开）。" +
                "注意：时钟 App 不会回传设置结果，无法确认用户是否真的点了「保存」；用 alarm.list 可以看系统下一个闹钟（所有 App 的）和 Familiar 设过的记录。",
            required = mapOf("alarms_json" to arr("闹钟数组，每项 {hour, minute, label?, days?, vibrate?, skip_ui?}")),
        ),
        CommandSpec(
            "alarm.update",
            "修改 Familiar 设过的闹钟（先 dismiss 旧的再 set 新的；只能改 Familiar 自己设的，改不了用户在时钟 App 里手动加的）。updates_json 是数组，每项：" +
                "alarm_id（必填，来自 alarm.set 或 alarm.list 的 alarm_id）、hour / minute / label / days / vibrate / skip_ui（可选，给哪个字段就改哪个字段，没给的不动）、" +
                "enabled（可选，false 表示关掉这个闹钟，true 表示重新打开；不给默认 true）。改时间时会先关掉旧时间的闹钟再设新时间；App 在后台时发两条通知（关旧 + 设新）。" +
                "返回 results，每项：index、ok、alarm_id、hour、minute、label、days、enabled、via（opened_clock_app / notification / failed）；ok=false 时带 error。",
            required = mapOf("updates_json" to arr("修改数组，每项 {alarm_id, 要改的字段…}")),
        ),
        CommandSpec(
            "alarm.dismiss",
            "关掉闹钟（交给 AlarmClock.ACTION_DISMISS_ALARM；重复闹钟可能只关下一次响铃，不同厂商时钟 App 行为不同）。targets_json 是数组，每项三选一：" +
                "{alarm_id}（Familiar 设过的）、{hour, minute}（按时间匹配，关掉这个时间点的闹钟）、{label}（按标签匹配）。" +
                "返回 results，每项：index、ok（找到并交给时钟 App 就算 ok）、target（复述查询条件）、via；ok=false 时带 error。" +
                "注意：部分时钟 App 在关闭时仍会弹确认界面；按 hour/minute 或 label 匹配可能关掉多个闹钟（不只是 Familiar 设的）。",
            required = mapOf("targets_json" to arr("目标数组，每项 {alarm_id} 或 {hour, minute} 或 {label}")),
        ),
        CommandSpec(
            "alarm.list",
            "列出 Familiar 设过的闹钟记录（存在本地；用户在时钟 App 里手动加的看不到），以及系统下一个即将响的闹钟（所有 App 的，包括用户手动设的）。" +
                "返回：alarms 数组（Familiar 的记录，每项 alarm_id / hour / minute / label / days / enabled / next_trigger_local），count（alarms 数组长度），" +
                "next_system_alarm（系统下一个闹钟：next_alarm_local 时间 / next_alarm_app 哪个 App 设的；没有闹钟时为 null）。",
        ),
        CommandSpec(
            "alarm.dismiss_all",
            "关掉所有闹钟（AlarmClock.ACTION_DISMISS_ALARM + ALARM_SEARCH_MODE_ALL，会关掉手机上所有 App 设的所有闹钟，不只是 Familiar 设的；部分时钟 App 会弹确认框）。" +
                "返回 dismissed: true、via（opened_clock_app / notification），以及 note 说明影响范围。",
        ),
    )

    override suspend fun run(command: String, p: JsonObject, x: NodeCtx): JsonObject = when (command) {
        "alarm.set" -> set(p, x)
        "alarm.update" -> update(p, x)
        "alarm.dismiss" -> dismiss(p, x)
        "alarm.list" -> list(x)
        "alarm.dismiss_all" -> dismissAll(x)
        else -> invalid("不支持的命令：$command")
    }

    private suspend fun set(p: JsonObject, x: NodeCtx): JsonObject = withContext(Dispatchers.IO) {
        val items = PimArgs.items(p, "alarms_json")
        if (items.size > 10) invalid("alarms_json 一次最多 10 个闹钟（每个都要打开一次时钟 App），当前 ${items.size} 个，请分批")
        val results = items.mapIndexed { i, o ->
            try {
                val hour = o.long("hour")?.toInt()?.takeIf { it in 0..23 } ?: throw PimArgs.ItemError("hour 必须是 0–23")
                val minute = o.long("minute")?.toInt()?.takeIf { it in 0..59 } ?: throw PimArgs.ItemError("minute 必须是 0–59")
                val label = o.str("label")?.take(200) ?: ""
                val days = ((o["days"] as? JsonArray) ?: emptyList()).mapNotNull { (it as? JsonPrimitive)?.longOrNull?.toInt()?.takeIf { d -> d in 1..7 } }
                val vibrate = o.bool("vibrate") ?: true
                val skipUi = o.bool("skip_ui") ?: true
                val intent = Intent(AlarmClock.ACTION_SET_ALARM).apply {
                    putExtra(AlarmClock.EXTRA_HOUR, hour)
                    putExtra(AlarmClock.EXTRA_MINUTES, minute)
                    if (label.isNotBlank()) putExtra(AlarmClock.EXTRA_MESSAGE, label)
                    if (days.isNotEmpty()) putIntegerArrayListExtra(AlarmClock.EXTRA_DAYS, ArrayList(days.map { if (it == 7) Calendar.SUNDAY else it + 1 }))
                    putExtra(AlarmClock.EXTRA_VIBRATE, vibrate)
                    putExtra(AlarmClock.EXTRA_SKIP_UI, skipUi)
                    addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                }
                val desc = "${hour.toString().padStart(2, '0')}:${minute.toString().padStart(2, '0')}" + if (label.isNotBlank()) " $label" else ""
                val via = deliver(x, intent, tr(R.string.nd_alarm_tap_set_title), tr(R.string.nd_alarm_tap_set_body, desc)).orFail()
                // 只发了「点这里设闹钟」通知：用户点开才设上，不记进 Familiar 设过的闹钟（T-173），alarm.list 不把它列成已设
                val alarmId = if (AlarmVia.set(via)) AlarmStore.add(x.ctx, hour, minute, label, days, vibrate) else null
                jsonOf("index" to i, "ok" to true, "set" to AlarmVia.set(via), "alarm_id" to alarmId, "hour" to hour, "minute" to minute, "label" to label,
                    "days" to days, "vibrate" to vibrate, "next_trigger_local" to NodeExecutor.iso(nextTrigger(hour, minute, days)), "via" to via)
            } catch (e: PimArgs.ItemError) {
                jsonOf("index" to i, "ok" to false, "error" to e.message)
            } catch (e: kotlinx.coroutines.CancellationException) {
                throw e
            } catch (e: Exception) {
                jsonOf("index" to i, "ok" to false, "error" to "设置失败：${e.message ?: e.javaClass.simpleName}")
            }
        }
        val ok = results.count { it["ok"] == JsonPrimitive(true) }
        val waiting = results.count { it["via"] == JsonPrimitive("notification") }
        jsonOf("count" to results.size, "succeeded" to ok, "set" to ok - waiting, "waiting_user" to waiting, "failed" to results.size - ok,
            "results" to JsonArray(results), "note" to AlarmVia.note(waiting))
    }

    private suspend fun update(p: JsonObject, x: NodeCtx): JsonObject = withContext(Dispatchers.IO) {
        val items = PimArgs.items(p, "updates_json")
        val results = items.mapIndexed { i, o ->
            try {
                val alarmId = o.str("alarm_id")?.trim()?.takeIf { it.isNotBlank() } ?: throw PimArgs.ItemError("缺少 alarm_id")
                val old = AlarmStore.get(x.ctx, alarmId) ?: throw PimArgs.ItemError("找不到 alarm_id=$alarmId（用 alarm.list 查看）")
                val hour = if (o.containsKey("hour")) o.long("hour")?.toInt()?.takeIf { it in 0..23 } ?: throw PimArgs.ItemError("hour 必须是 0–23") else old.hour
                val minute = if (o.containsKey("minute")) o.long("minute")?.toInt()?.takeIf { it in 0..59 } ?: throw PimArgs.ItemError("minute 必须是 0–59") else old.minute
                val label = if (o.containsKey("label")) o.str("label")?.take(200) ?: "" else old.label
                val days = if (o.containsKey("days")) ((o["days"] as? JsonArray) ?: emptyList()).mapNotNull { (it as? JsonPrimitive)?.longOrNull?.toInt()?.takeIf { d -> d in 1..7 } } else old.days
                val vibrate = o.bool("vibrate") ?: old.vibrate
                val enabled = o.bool("enabled") ?: true
                val skipUi = o.bool("skip_ui") ?: true
                var via = "unchanged"
                // 先关旧的再设新的：只改标签 / 重复日也得这样，否则时钟 App 里会多出一个
                if (old.enabled) {
                    val dismissIntent = Intent(AlarmClock.ACTION_DISMISS_ALARM).apply {
                        putExtra(AlarmClock.EXTRA_ALARM_SEARCH_MODE, AlarmClock.ALARM_SEARCH_MODE_TIME)
                        putExtra(AlarmClock.EXTRA_HOUR, old.hour)
                        putExtra(AlarmClock.EXTRA_MINUTES, old.minute)
                        addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                    }
                    val oldDesc = "${old.hour.toString().padStart(2, '0')}:${old.minute.toString().padStart(2, '0')}" + if (old.label.isNotBlank()) " ${old.label}" else ""
                    via = deliver(x, dismissIntent, tr(R.string.nd_alarm_tap_dismiss_title), tr(R.string.nd_alarm_tap_dismiss_body, oldDesc)).orFail()
                }
                if (enabled) {
                    val setIntent = Intent(AlarmClock.ACTION_SET_ALARM).apply {
                        putExtra(AlarmClock.EXTRA_HOUR, hour)
                        putExtra(AlarmClock.EXTRA_MINUTES, minute)
                        if (label.isNotBlank()) putExtra(AlarmClock.EXTRA_MESSAGE, label)
                        if (days.isNotEmpty()) putIntegerArrayListExtra(AlarmClock.EXTRA_DAYS, ArrayList(days.map { if (it == 7) Calendar.SUNDAY else it + 1 }))
                        putExtra(AlarmClock.EXTRA_VIBRATE, vibrate)
                        putExtra(AlarmClock.EXTRA_SKIP_UI, skipUi)
                        addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                    }
                    val desc = "${hour.toString().padStart(2, '0')}:${minute.toString().padStart(2, '0')}" + if (label.isNotBlank()) " $label" else ""
                    via = deliver(x, setIntent, tr(R.string.nd_alarm_tap_set_title), tr(R.string.nd_alarm_tap_set_body, desc)).orFail()
                }
                if (AlarmVia.applied(via)) AlarmStore.update(x.ctx, alarmId, hour, minute, label, days, vibrate, enabled) // 只发了通知：时钟里还是旧的，登记保持旧的
                val next = if (enabled) NodeExecutor.iso(nextTrigger(hour, minute, days)) else null
                jsonOf("index" to i, "ok" to true, "alarm_id" to alarmId, "hour" to hour, "minute" to minute, "label" to label,
                    "days" to days, "vibrate" to vibrate, "enabled" to enabled, "next_trigger_local" to next, "via" to via)
            } catch (e: PimArgs.ItemError) {
                jsonOf("index" to i, "ok" to false, "error" to e.message)
            } catch (e: kotlinx.coroutines.CancellationException) {
                throw e
            } catch (e: Exception) {
                jsonOf("index" to i, "ok" to false, "error" to "修改失败：${e.message ?: e.javaClass.simpleName}")
            }
        }
        val ok = results.count { it["ok"] == JsonPrimitive(true) }
        jsonOf("count" to results.size, "succeeded" to ok, "failed" to results.size - ok, "results" to JsonArray(results))
    }

    private suspend fun dismiss(p: JsonObject, x: NodeCtx): JsonObject = withContext(Dispatchers.IO) {
        val items = PimArgs.items(p, "targets_json")
        val results = items.mapIndexed { i, o ->
            try {
                val alarmId = o.str("alarm_id")
                val hour = o.long("hour")?.toInt()
                val minute = o.long("minute")?.toInt()
                val label = o.str("label")
                val (intent, target, forget) = when {
                    alarmId != null -> {
                        val a = AlarmStore.get(x.ctx, alarmId) ?: throw PimArgs.ItemError("找不到 alarm_id=$alarmId")
                        Triple(Intent(AlarmClock.ACTION_DISMISS_ALARM).apply {
                            putExtra(AlarmClock.EXTRA_ALARM_SEARCH_MODE, AlarmClock.ALARM_SEARCH_MODE_TIME)
                            putExtra(AlarmClock.EXTRA_HOUR, a.hour)
                            putExtra(AlarmClock.EXTRA_MINUTES, a.minute)
                            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                        }, "alarm_id=$alarmId", { AlarmStore.remove(x.ctx, alarmId) })
                    }
                    hour != null && minute != null -> {
                        Triple(Intent(AlarmClock.ACTION_DISMISS_ALARM).apply {
                            putExtra(AlarmClock.EXTRA_ALARM_SEARCH_MODE, AlarmClock.ALARM_SEARCH_MODE_TIME)
                            putExtra(AlarmClock.EXTRA_HOUR, hour)
                            putExtra(AlarmClock.EXTRA_MINUTES, minute)
                            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                        }, "${hour.toString().padStart(2, '0')}:${minute.toString().padStart(2, '0')}", { AlarmStore.removeByTime(x.ctx, hour, minute) })
                    }
                    label != null -> {
                        Triple(Intent(AlarmClock.ACTION_DISMISS_ALARM).apply {
                            putExtra(AlarmClock.EXTRA_ALARM_SEARCH_MODE, AlarmClock.ALARM_SEARCH_MODE_LABEL)
                            putExtra(AlarmClock.EXTRA_MESSAGE, label)
                            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                        }, "label=$label", { AlarmStore.removeByLabel(x.ctx, label) })
                    }
                    else -> throw PimArgs.ItemError("需要 alarm_id、{hour, minute} 或 {label} 之一")
                }
                val via = deliver(x, intent, tr(R.string.nd_alarm_tap_dismiss_title), tr(R.string.nd_alarm_tap_dismiss_body, target)).orFail()
                if (AlarmVia.set(via)) forget() // 只发了「点这里关闹钟」通知：时钟里的闹钟还在，登记不能先删
                jsonOf("index" to i, "ok" to true, "target" to target, "via" to via)
            } catch (e: PimArgs.ItemError) {
                jsonOf("index" to i, "ok" to false, "error" to e.message)
            } catch (e: kotlinx.coroutines.CancellationException) {
                throw e
            } catch (e: Exception) {
                jsonOf("index" to i, "ok" to false, "error" to "关闭失败：${e.message ?: e.javaClass.simpleName}")
            }
        }
        val ok = results.count { it["ok"] == JsonPrimitive(true) }
        jsonOf("count" to results.size, "succeeded" to ok, "failed" to results.size - ok, "results" to JsonArray(results))
    }

    private suspend fun list(x: NodeCtx): JsonObject = withContext(Dispatchers.IO) {
        val alarms = AlarmStore.list(x.ctx).map { a ->
            val next = if (a.enabled) nextTrigger(a.hour, a.minute, a.days) else null
            jsonOf("alarm_id" to a.id, "hour" to a.hour, "minute" to a.minute, "label" to a.label, "days" to a.days,
                "vibrate" to a.vibrate, "enabled" to a.enabled, "next_trigger_local" to (next?.let { NodeExecutor.iso(it) }))
        }
        val nextSystem = AlarmsWatcher.snapshot(x.ctx)
        jsonOf("count" to alarms.size, "alarms" to JsonArray(alarms), "next_system_alarm" to nextSystem)
    }

    private suspend fun dismissAll(x: NodeCtx): JsonObject {
        val intent = Intent(AlarmClock.ACTION_DISMISS_ALARM).apply {
            putExtra(AlarmClock.EXTRA_ALARM_SEARCH_MODE, AlarmClock.ALARM_SEARCH_MODE_ALL)
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        val via = deliver(x, intent, tr(R.string.nd_alarm_tap_dismiss_all_title), tr(R.string.nd_alarm_tap_dismiss_all_body))
        if (via.startsWith("failed:")) fail("unavailable", "没能交给时钟 App：${via.removePrefix("failed:")}")
        AlarmStore.clear(x.ctx)
        return jsonOf("dismissed" to true, "via" to via, "note" to "已交给时钟 App 关闭所有闹钟（包括用户手动设的和其他 App 设的，不只是 Familiar 的）；部分时钟 App 会弹确认框")
    }

    /** 发 intent：前台打开 Activity，后台发通知；返回 "opened_clock_app" / "notification" / "failed:原因" */
    private suspend fun deliver(x: NodeCtx, intent: Intent, notifTitle: String, notifBody: String): String {
        if (intent.resolveActivity(x.ctx.packageManager) == null && intent.action == AlarmClock.ACTION_SET_ALARM)
            return "failed:手机没有时钟 App"
        return if (x.isForeground()) {
            withContext(Dispatchers.Main) {
                runCatching { x.ctx.startActivity(intent) }.fold({ "opened_clock_app" }, { "failed:${it.message ?: it.javaClass.simpleName}" })
            }
        } else {
            if (x.notifier.nodeIntent(notifTitle, notifBody, intent)) "notification"
            else "failed:Familiar 在后台（系统不许后台打开时钟 App），且通知被关了发不出「点这里」的通知；请用户打开 Familiar 或开启通知后重试"
        }
    }

    /** deliver 失败时让这一项报错（不记进登记表） */
    private fun String.orFail(): String = if (startsWith("failed:")) throw PimArgs.ItemError(removePrefix("failed:")) else this

    /** 算下次响铃时刻（本地时区）；days 空表示只响一次（算成今天或明天这个时刻）；有 days 就找最近的那个 day */
    private fun nextTrigger(hour: Int, minute: Int, days: List<Int>): Long {
        val now = ZonedDateTime.now()
        val today = now.toLocalDate()
        val time = LocalTime.of(hour, minute)
        if (days.isEmpty()) {
            val candidate = today.atTime(time).atZone(now.zone)
            return (if (candidate.isAfter(now)) candidate else candidate.plusDays(1)).toInstant().toEpochMilli()
        }
        val daySet = days.map { if (it == 7) DayOfWeek.SUNDAY else DayOfWeek.of(it) }.toSet()
        for (offset in 0..7) {
            val candidate = today.plusDays(offset.toLong()).atTime(time).atZone(now.zone)
            if (candidate.dayOfWeek in daySet && candidate.isAfter(now)) return candidate.toInstant().toEpochMilli()
        }
        return today.plusDays(1).atTime(time).atZone(now.zone).toInstant().toEpochMilli()
    }
}

/** 本地闹钟记录（Familiar 设过的；用户在时钟 App 里手动加的看不到）：SharedPreferences 存 JSON 数组 */
private object AlarmStore {
    private const val PREFS = "pam_node_alarms"
    private const val KEY = "list"
    private const val MAX = 100

    data class Alarm(val id: String, val hour: Int, val minute: Int, val label: String, val days: List<Int>, val vibrate: Boolean, val enabled: Boolean)

    private fun sp(ctx: Context) = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    @Synchronized fun list(ctx: Context): List<Alarm> {
        val s = sp(ctx).getString(KEY, "[]") ?: "[]"
        return runCatching {
            (Json.parseToJsonElement(s) as JsonArray).mapNotNull { (it as? JsonObject)?.let { o ->
                Alarm(
                    o.str("id") ?: return@mapNotNull null,
                    o.long("hour")?.toInt() ?: return@mapNotNull null,
                    o.long("minute")?.toInt() ?: return@mapNotNull null,
                    o.str("label") ?: "",
                    ((o["days"] as? JsonArray) ?: emptyList()).mapNotNull { (it as? JsonPrimitive)?.longOrNull?.toInt() },
                    o.bool("vibrate") ?: true,
                    o.bool("enabled") ?: true,
                )
            } }
        }.getOrElse { emptyList() }
    }

    @Synchronized private fun save(ctx: Context, list: List<Alarm>) {
        val pruned = if (list.size > MAX) list.sortedByDescending { if (it.enabled) 1 else 0 }.take(MAX) else list
        val arr = JsonArray(pruned.map { a ->
            buildJsonObject {
                put("id", a.id)
                put("hour", a.hour)
                put("minute", a.minute)
                put("label", a.label)
                put("days", JsonArray(a.days.map { JsonPrimitive(it) }))
                put("vibrate", a.vibrate)
                put("enabled", a.enabled)
            }
        })
        sp(ctx).edit().putString(KEY, arr.toString()).apply()
    }

    @Synchronized fun add(ctx: Context, hour: Int, minute: Int, label: String, days: List<Int>, vibrate: Boolean): String {
        val id = "alm_${java.util.UUID.randomUUID().toString().take(8)}"
        save(ctx, list(ctx) + Alarm(id, hour, minute, label, days, vibrate, enabled = true))
        return id
    }

    @Synchronized fun get(ctx: Context, id: String): Alarm? = list(ctx).find { it.id == id }

    @Synchronized fun update(ctx: Context, id: String, hour: Int, minute: Int, label: String, days: List<Int>, vibrate: Boolean, enabled: Boolean) {
        val all = list(ctx)
        save(ctx, all.map { if (it.id == id) Alarm(id, hour, minute, label, days, vibrate, enabled) else it })
    }

    @Synchronized fun remove(ctx: Context, id: String) = save(ctx, list(ctx).filter { it.id != id })
    @Synchronized fun removeByTime(ctx: Context, hour: Int, minute: Int) = save(ctx, list(ctx).filter { it.hour != hour || it.minute != minute })
    @Synchronized fun removeByLabel(ctx: Context, label: String) = save(ctx, list(ctx).filter { it.label != label })
    @Synchronized fun clear(ctx: Context) = save(ctx, emptyList())
}
