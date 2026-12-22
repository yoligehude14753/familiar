// 健康命令（Health Connect，dev-contract-v1 §3 T14 health）：health.read 读步数、心率、睡眠、距离、卡路里、体重、锻炼、血氧。
// 用法：NodeExecutor.modules 里登记 HealthCommands()；走三档组 Health（读，默认允许），授权走 Health Connect 自己的授权页（HealthPermissions）。
// HealthData 是读取 / 成型的公共部分，HealthWatcher 定时上报时复用。aggregate=true 时累计量按天汇总、心率给 min/avg/max、体重给最近值。
package dev.yoli.pam.node

import android.content.Context
import androidx.health.connect.client.HealthConnectClient
import androidx.health.connect.client.records.ActiveCaloriesBurnedRecord
import androidx.health.connect.client.records.DistanceRecord
import androidx.health.connect.client.records.ExerciseSessionRecord
import androidx.health.connect.client.records.HeartRateRecord
import androidx.health.connect.client.records.OxygenSaturationRecord
import androidx.health.connect.client.records.Record
import androidx.health.connect.client.records.RestingHeartRateRecord
import androidx.health.connect.client.records.SleepSessionRecord
import androidx.health.connect.client.records.StepsRecord
import androidx.health.connect.client.records.TotalCaloriesBurnedRecord
import androidx.health.connect.client.records.WeightRecord
import androidx.health.connect.client.request.AggregateGroupByPeriodRequest
import androidx.health.connect.client.request.AggregateRequest
import androidx.health.connect.client.request.ReadRecordsRequest
import androidx.health.connect.client.time.TimeRangeFilter
import dev.yoli.pam.App
import dev.yoli.pam.R
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull
import java.time.Duration
import java.time.Instant
import java.time.LocalDate
import java.time.LocalDateTime
import java.time.Period
import java.time.ZoneId
import kotlin.math.roundToLong
import kotlin.reflect.KClass

internal object HealthData {
    /** 按天汇总最多多少天 */
    const val MAX_DAYS = 92
    /** aggregate=false 时每个指标默认 / 最多返回多少条明细 */
    const val DEFAULT_LIMIT = 200
    const val MAX_LIMIT = 1000
    /** 睡眠、锻炼会话最多列多少段 */
    const val MAX_SESSIONS = 50

    /** 别名 → 正式指标名 */
    private val ALIASES = mapOf(
        "step" to "steps", "hr" to "heart_rate", "heartrate" to "heart_rate", "resting_hr" to "resting_heart_rate",
        "spo2" to "oxygen_saturation", "oxygen" to "oxygen_saturation", "calories" to "active_calories",
        "workout" to "exercise", "workouts" to "exercise",
    )

    fun canonical(m: String): String = m.trim().lowercase().replace('-', '_').let { ALIASES[it] ?: it }

    private val SLEEP_STAGES = mapOf(
        SleepSessionRecord.STAGE_TYPE_UNKNOWN to "unknown", SleepSessionRecord.STAGE_TYPE_AWAKE to "awake",
        SleepSessionRecord.STAGE_TYPE_SLEEPING to "sleeping", SleepSessionRecord.STAGE_TYPE_OUT_OF_BED to "out_of_bed",
        SleepSessionRecord.STAGE_TYPE_LIGHT to "light", SleepSessionRecord.STAGE_TYPE_DEEP to "deep",
        SleepSessionRecord.STAGE_TYPE_REM to "rem", SleepSessionRecord.STAGE_TYPE_AWAKE_IN_BED to "awake_in_bed",
    )

    /** 常见锻炼类型（库里的 int→名称表是 RestrictTo，不直接用）；不在表里的报 type_<数字> */
    private val EXERCISE_TYPES = mapOf(
        ExerciseSessionRecord.EXERCISE_TYPE_OTHER_WORKOUT to "other_workout", ExerciseSessionRecord.EXERCISE_TYPE_WALKING to "walking",
        ExerciseSessionRecord.EXERCISE_TYPE_RUNNING to "running", ExerciseSessionRecord.EXERCISE_TYPE_RUNNING_TREADMILL to "running_treadmill",
        ExerciseSessionRecord.EXERCISE_TYPE_BIKING to "biking", ExerciseSessionRecord.EXERCISE_TYPE_BIKING_STATIONARY to "biking_stationary",
        ExerciseSessionRecord.EXERCISE_TYPE_HIKING to "hiking", ExerciseSessionRecord.EXERCISE_TYPE_SWIMMING_POOL to "swimming_pool",
        ExerciseSessionRecord.EXERCISE_TYPE_SWIMMING_OPEN_WATER to "swimming_open_water", ExerciseSessionRecord.EXERCISE_TYPE_YOGA to "yoga",
        ExerciseSessionRecord.EXERCISE_TYPE_PILATES to "pilates", ExerciseSessionRecord.EXERCISE_TYPE_STRENGTH_TRAINING to "strength_training",
        ExerciseSessionRecord.EXERCISE_TYPE_HIGH_INTENSITY_INTERVAL_TRAINING to "hiit", ExerciseSessionRecord.EXERCISE_TYPE_ELLIPTICAL to "elliptical",
        ExerciseSessionRecord.EXERCISE_TYPE_ROWING_MACHINE to "rowing_machine", ExerciseSessionRecord.EXERCISE_TYPE_STAIR_CLIMBING to "stair_climbing",
        ExerciseSessionRecord.EXERCISE_TYPE_DANCING to "dancing", ExerciseSessionRecord.EXERCISE_TYPE_BADMINTON to "badminton",
        ExerciseSessionRecord.EXERCISE_TYPE_BASKETBALL to "basketball", ExerciseSessionRecord.EXERCISE_TYPE_SOCCER to "soccer",
        ExerciseSessionRecord.EXERCISE_TYPE_TABLE_TENNIS to "table_tennis",
    )

    private val zone: ZoneId get() = ZoneId.systemDefault()
    private fun ldt(ms: Long): LocalDateTime = LocalDateTime.ofInstant(Instant.ofEpochMilli(ms), zone)
    private fun iso(i: Instant) = NodeExecutor.iso(i.toEpochMilli())
    private fun Record.source(): String = metadata.dataOrigin.packageName
    private fun r1(v: Double) = (v * 10).roundToLong() / 10.0

    /** 今天 0 点（本地时区）的毫秒 */
    fun startOfToday(): Long = LocalDate.now(zone).atStartOfDay(zone).toInstant().toEpochMilli()

    /** 分页读一种记录，最多 cap 条；返回 (记录, 是否还有没读完的) */
    suspend fun <T : Record> read(
        c: HealthConnectClient, type: KClass<T>, filter: TimeRangeFilter, cap: Int, ascending: Boolean = true,
    ): Pair<List<T>, Boolean> {
        val out = ArrayList<T>()
        var token: String? = null
        do {
            val page = c.readRecords(ReadRecordsRequest(type, filter, ascendingOrder = ascending, pageSize = (cap - out.size).coerceIn(1, 1000), pageToken = token))
            out += page.records
            token = page.pageToken
        } while (token != null && out.size < cap)
        return (if (out.size > cap) out.subList(0, cap) else out) to (token != null || out.size > cap)
    }

    /** 步数 / 距离 / 卡路里按天汇总：{unit, total, days:[{date, value}]}，没有数据的天不列 */
    suspend fun daily(c: HealthConnectClient, metric: String, from: Long, to: Long): JsonObject {
        val m = when (metric) {
            "steps" -> StepsRecord.COUNT_TOTAL
            "distance" -> DistanceRecord.DISTANCE_TOTAL
            "active_calories" -> ActiveCaloriesBurnedRecord.ACTIVE_CALORIES_TOTAL
            else -> TotalCaloriesBurnedRecord.ENERGY_TOTAL
        }
        val groups = c.aggregateGroupByPeriod(AggregateGroupByPeriodRequest(setOf(m), TimeRangeFilter.between(ldt(from), ldt(to)), Period.ofDays(1)))
        var total = 0.0
        val days = groups.mapNotNull { g ->
            val v: Double = when (metric) {
                "steps" -> g.result[StepsRecord.COUNT_TOTAL]?.toDouble()
                "distance" -> g.result[DistanceRecord.DISTANCE_TOTAL]?.inMeters
                "active_calories" -> g.result[ActiveCaloriesBurnedRecord.ACTIVE_CALORIES_TOTAL]?.inKilocalories
                else -> g.result[TotalCaloriesBurnedRecord.ENERGY_TOTAL]?.inKilocalories
            } ?: return@mapNotNull null
            total += v
            jsonOf("date" to g.startTime.toLocalDate().toString(), "value" to if (metric == "steps") v.roundToLong() else r1(v))
        }
        return jsonOf(
            "metric" to metric, "unit" to unitOf(metric),
            "total" to if (metric == "steps") total.roundToLong() else r1(total),
            "days" to JsonArray(days), "count" to days.size,
        )
    }

    fun unitOf(metric: String) = when (metric) {
        "steps" -> "count"
        "distance" -> "m"
        "active_calories", "total_calories" -> "kcal"
        "heart_rate", "resting_heart_rate" -> "bpm"
        "weight" -> "kg"
        "oxygen_saturation" -> "%"
        else -> "minutes"
    }

    /** 最近一条心率采样（time ≤ to）；没有返回 null */
    suspend fun latestHeartRate(c: HealthConnectClient, from: Long, to: Long): Pair<Instant, Long>? {
        val (recs, _) = read(c, HeartRateRecord::class, TimeRangeFilter.between(Instant.ofEpochMilli(from), Instant.ofEpochMilli(to)), 1, ascending = false)
        val s = recs.firstOrNull()?.samples?.filter { it.time.toEpochMilli() <= to }?.maxByOrNull { it.time } ?: return null
        return s.time to s.beatsPerMinute
    }

    private suspend fun heartRate(c: HealthConnectClient, from: Long, to: Long, aggregate: Boolean, limit: Int): JsonObject {
        val range = TimeRangeFilter.between(Instant.ofEpochMilli(from), Instant.ofEpochMilli(to))
        if (aggregate) {
            val a = c.aggregate(AggregateRequest(setOf(HeartRateRecord.BPM_MIN, HeartRateRecord.BPM_AVG, HeartRateRecord.BPM_MAX, HeartRateRecord.MEASUREMENTS_COUNT), range))
            val latest = latestHeartRate(c, from, to)
            return jsonOf(
                "metric" to "heart_rate", "unit" to "bpm",
                "min" to a[HeartRateRecord.BPM_MIN], "avg" to a[HeartRateRecord.BPM_AVG], "max" to a[HeartRateRecord.BPM_MAX],
                "samples_count" to (a[HeartRateRecord.MEASUREMENTS_COUNT] ?: 0L),
                "latest" to latest?.let { jsonOf("time" to iso(it.first), "bpm" to it.second) },
            )
        }
        // 明细：把各记录里的采样摊平，按时间排，最多 limit 条
        val (recs, more) = read(c, HeartRateRecord::class, range, limit)
        val samples = recs.flatMap { r -> r.samples.map { s -> Triple(s.time, s.beatsPerMinute, r.source()) } }
            .filter { it.first.toEpochMilli() in from..to }.sortedBy { it.first }
        val shown = samples.take(limit)
        return jsonOf(
            "metric" to "heart_rate", "unit" to "bpm", "count" to shown.size,
            "samples" to JsonArray(shown.map { jsonOf("time" to iso(it.first), "bpm" to it.second, "source" to it.third) }),
            "truncated" to (more || samples.size > limit),
        )
    }

    private suspend fun restingHeartRate(c: HealthConnectClient, from: Long, to: Long, aggregate: Boolean, limit: Int): JsonObject {
        val range = TimeRangeFilter.between(Instant.ofEpochMilli(from), Instant.ofEpochMilli(to))
        val (recs, more) = read(c, RestingHeartRateRecord::class, range, if (aggregate) MAX_LIMIT else limit)
        if (aggregate) {
            val a = c.aggregate(AggregateRequest(setOf(RestingHeartRateRecord.BPM_MIN, RestingHeartRateRecord.BPM_AVG, RestingHeartRateRecord.BPM_MAX), range))
            val last = recs.maxByOrNull { it.time }
            return jsonOf(
                "metric" to "resting_heart_rate", "unit" to "bpm",
                "min" to a[RestingHeartRateRecord.BPM_MIN], "avg" to a[RestingHeartRateRecord.BPM_AVG], "max" to a[RestingHeartRateRecord.BPM_MAX],
                "records_count" to recs.size,
                "latest" to last?.let { jsonOf("time" to iso(it.time), "bpm" to it.beatsPerMinute) },
            )
        }
        return jsonOf(
            "metric" to "resting_heart_rate", "unit" to "bpm", "count" to recs.size,
            "records" to JsonArray(recs.map { jsonOf("time" to iso(it.time), "bpm" to it.beatsPerMinute, "source" to it.source()) }),
            "truncated" to more,
        )
    }

    /** 睡眠：跨午夜的那段从前一天傍晚开始，所以往前多查 18 小时，保留结束时间落在范围内的会话 */
    private suspend fun sleep(c: HealthConnectClient, from: Long, to: Long): JsonObject {
        val range = TimeRangeFilter.between(Instant.ofEpochMilli(from - 18 * 3_600_000L), Instant.ofEpochMilli(to))
        val (all, more) = read(c, SleepSessionRecord::class, range, MAX_SESSIONS * 2)
        val sessions = all.filter { it.endTime.toEpochMilli() > from }.sortedBy { it.startTime }
        val shown = sessions.takeLast(MAX_SESSIONS)
        var totalMin = 0L
        val list = shown.map { s ->
            val minutes = Duration.between(s.startTime, s.endTime).toMinutes()
            totalMin += minutes
            val byStage = LinkedHashMap<String, Long>()
            val stages = s.stages.sortedBy { it.startTime }.map { st ->
                val name = SLEEP_STAGES[st.stage] ?: "unknown"
                val m = Duration.between(st.startTime, st.endTime).toMinutes()
                byStage[name] = (byStage[name] ?: 0L) + m
                jsonOf("stage" to name, "start" to iso(st.startTime), "end" to iso(st.endTime), "minutes" to m)
            }
            jsonOf(
                "start" to iso(s.startTime), "end" to iso(s.endTime), "duration_minutes" to minutes,
                "title" to s.title, "stage_minutes" to JsonObject(byStage.mapValues { JsonPrimitive(it.value) }),
                "stages" to JsonArray(stages), "source" to s.source(),
            )
        }
        return jsonOf(
            "metric" to "sleep", "unit" to "minutes", "count" to list.size, "total_minutes" to totalMin,
            "sessions" to JsonArray(list), "truncated" to (more || sessions.size > shown.size),
        )
    }

    private suspend fun exercise(c: HealthConnectClient, from: Long, to: Long): JsonObject {
        val range = TimeRangeFilter.between(Instant.ofEpochMilli(from), Instant.ofEpochMilli(to))
        val (recs, more) = read(c, ExerciseSessionRecord::class, range, MAX_SESSIONS)
        var totalMin = 0L
        val list = recs.sortedBy { it.startTime }.map { e ->
            val minutes = Duration.between(e.startTime, e.endTime).toMinutes()
            totalMin += minutes
            jsonOf(
                "type" to (EXERCISE_TYPES[e.exerciseType] ?: "type_${e.exerciseType}"), "title" to e.title,
                "start" to iso(e.startTime), "end" to iso(e.endTime), "duration_minutes" to minutes, "source" to e.source(),
            )
        }
        return jsonOf("metric" to "exercise", "unit" to "minutes", "count" to list.size, "total_minutes" to totalMin, "sessions" to JsonArray(list), "truncated" to more)
    }

    /** 体重：aggregate 给截止 end 的最近一次（范围内没有也往前找），否则列范围内明细 */
    private suspend fun weight(c: HealthConnectClient, from: Long, to: Long, aggregate: Boolean, limit: Int): JsonObject {
        if (aggregate) {
            val (recs, _) = read(c, WeightRecord::class, TimeRangeFilter.before(Instant.ofEpochMilli(to)), 1, ascending = false)
            val w = recs.firstOrNull()
            return jsonOf(
                "metric" to "weight", "unit" to "kg",
                "latest" to w?.let { jsonOf("time" to iso(it.time), "kg" to r1(it.weight.inKilograms), "source" to it.source()) },
                "in_range" to (w != null && w.time.toEpochMilli() >= from),
            )
        }
        val (recs, more) = read(c, WeightRecord::class, TimeRangeFilter.between(Instant.ofEpochMilli(from), Instant.ofEpochMilli(to)), limit)
        return jsonOf(
            "metric" to "weight", "unit" to "kg", "count" to recs.size,
            "records" to JsonArray(recs.map { jsonOf("time" to iso(it.time), "kg" to r1(it.weight.inKilograms), "source" to it.source()) }),
            "truncated" to more,
        )
    }

    /** 血氧没有库内汇总指标：aggregate 时从明细算 min/avg/max + 最近一次 */
    private suspend fun oxygen(c: HealthConnectClient, from: Long, to: Long, aggregate: Boolean, limit: Int): JsonObject {
        val range = TimeRangeFilter.between(Instant.ofEpochMilli(from), Instant.ofEpochMilli(to))
        val (recs, more) = read(c, OxygenSaturationRecord::class, range, if (aggregate) MAX_LIMIT else limit)
        if (aggregate) {
            val v = recs.map { it.percentage.value }
            val last = recs.maxByOrNull { it.time }
            return jsonOf(
                "metric" to "oxygen_saturation", "unit" to "%",
                "min" to v.minOrNull()?.let(::r1), "avg" to (if (v.isEmpty()) null else r1(v.average())), "max" to v.maxOrNull()?.let(::r1),
                "records_count" to recs.size, "partial" to more,
                "latest" to last?.let { jsonOf("time" to iso(it.time), "percent" to r1(it.percentage.value)) },
            )
        }
        return jsonOf(
            "metric" to "oxygen_saturation", "unit" to "%", "count" to recs.size,
            "records" to JsonArray(recs.map { jsonOf("time" to iso(it.time), "percent" to r1(it.percentage.value), "source" to it.source()) }),
            "truncated" to more,
        )
    }

    /** 累计量的明细：每条记录 {start, end, value, source} */
    private suspend fun cumulativeRecords(c: HealthConnectClient, metric: String, from: Long, to: Long, limit: Int): JsonObject {
        val range = TimeRangeFilter.between(Instant.ofEpochMilli(from), Instant.ofEpochMilli(to))
        fun row(s: Instant, e: Instant, v: Any, src: String) = jsonOf("start" to iso(s), "end" to iso(e), "value" to v, "source" to src)
        val (rows, more) = when (metric) {
            "steps" -> read(c, StepsRecord::class, range, limit).let { (l, m) -> l.map { row(it.startTime, it.endTime, it.count, it.source()) } to m }
            "distance" -> read(c, DistanceRecord::class, range, limit).let { (l, m) -> l.map { row(it.startTime, it.endTime, r1(it.distance.inMeters), it.source()) } to m }
            "active_calories" -> read(c, ActiveCaloriesBurnedRecord::class, range, limit).let { (l, m) -> l.map { row(it.startTime, it.endTime, r1(it.energy.inKilocalories), it.source()) } to m }
            else -> read(c, TotalCaloriesBurnedRecord::class, range, limit).let { (l, m) -> l.map { row(it.startTime, it.endTime, r1(it.energy.inKilocalories), it.source()) } to m }
        }
        return jsonOf("metric" to metric, "unit" to unitOf(metric), "count" to rows.size, "records" to JsonArray(rows), "truncated" to more)
    }

    suspend fun readMetric(c: HealthConnectClient, metric: String, from: Long, to: Long, aggregate: Boolean, limit: Int): JsonObject = when (metric) {
        "steps", "distance", "active_calories", "total_calories" ->
            if (aggregate) daily(c, metric, from, to) else cumulativeRecords(c, metric, from, to, limit)
        "heart_rate" -> heartRate(c, from, to, aggregate, limit)
        "resting_heart_rate" -> restingHeartRate(c, from, to, aggregate, limit)
        "sleep" -> sleep(c, from, to)
        "exercise" -> exercise(c, from, to)
        "weight" -> weight(c, from, to, aggregate, limit)
        else -> oxygen(c, from, to, aggregate, limit)
    }
}

class HealthCommands : CommandModule {
    override val specs = listOf(
        CommandSpec(
            "health.read",
            "读手机 Health Connect 里的健康数据（手表、手环、运动 App 写进去的）。" +
                "metrics 必填，数组或逗号分隔字符串，取值：steps（步数）、distance（距离，米）、active_calories（活动消耗，千卡）、total_calories（总消耗，千卡）、" +
                "heart_rate（心率）、resting_heart_rate（静息心率）、sleep（睡眠）、exercise（锻炼记录）、weight（体重，千克）、oxygen_saturation（血氧，%）。" +
                "start_date / end_date 可选，ISO 日期或时间（如 2026-11-01 或 2026-11-01T08:00:00+08:00），默认今天 0 点到现在；只给日期的 end_date 包含当天整天；汇总时最长 ${HealthData.MAX_DAYS} 天。" +
                "aggregate 默认 true：steps / distance / 卡路里返回 total 和 days[{date, value}]（按本地日期，没数据的天不列）；" +
                "heart_rate / resting_heart_rate 返回 min、avg、max 和 latest{time, bpm}；weight 返回截止 end_date 的最近一次 latest{time, kg}（in_range=false 表示那次在范围之前）；" +
                "oxygen_saturation 返回 min / avg / max / latest。aggregate=false 时返回明细 records（或心率 samples），每条带 source（写入数据的 App 包名），最多 limit 条，truncated=true 表示还有更多、请缩小时间范围。" +
                "sleep 和 exercise 不受 aggregate 影响，总是列 sessions：睡眠每段带 start、end、duration_minutes、stage_minutes（deep / light / rem / awake 等分期合计分钟）和 stages 明细，" +
                "查「昨晚睡得怎样」时取今天的范围即可（会包含昨晚开始、今天结束的那段）；锻炼每段带 type、title、start、end、duration_minutes。" +
                "返回 results 数组（每项一个指标，带 metric、unit），count 是指标个数；没授权的指标在 missing_permissions，读失败的在 errors。" +
                "时间都是手机本地时区的 ISO 时间，向用户报时按本地时间说。results 里某指标为空（如 days 为空、latest 为 null）表示 Health Connect 里没有这段时间的数据，" +
                "直说没有记录，不要编造或估算；Health Connect 默认只能读到首次授权前 30 天以内的数据。",
            required = mapOf("metrics" to arr("要读的指标：数组或逗号分隔，如 [\"steps\",\"sleep\"] 或 \"steps,heart_rate\"")),
            optional = mapOf(
                "start_date" to str("开始，ISO 日期或时间，默认今天 0 点"),
                "end_date" to str("结束，ISO 日期或时间，默认现在；只给日期时包含当天"),
                "aggregate" to bool("是否汇总，默认 true；false 返回明细"),
                "limit" to int("aggregate=false 时每个指标最多返回多少条，默认 ${HealthData.DEFAULT_LIMIT}，上限 ${HealthData.MAX_LIMIT}"),
            ),
            permissions = listOf("health"),
            hitl = NodePolicy.Group.Health,
        ),
    )

    override suspend fun run(command: String, p: JsonObject, x: NodeCtx): JsonObject = when (command) {
        "health.read" -> read(p, x)
        else -> invalid("不支持的命令：$command")
    }

    /** metrics：数组、逗号分隔字符串、或数组的 JSON 字符串；"all" 表示全部 */
    private fun metrics(p: JsonObject): List<String> {
        val v = p["metrics"] ?: invalid("缺少 metrics")
        val raw: List<String> = when {
            v is JsonArray -> v.mapNotNull { (it as? JsonPrimitive)?.contentOrNull }
            v is JsonPrimitive && v.contentOrNull?.trim()?.startsWith("[") == true ->
                runCatching { Json.parseToJsonElement(v.content) as JsonArray }.getOrElse { invalid("metrics 不是合法 JSON 数组") }
                    .mapNotNull { (it as? JsonPrimitive)?.contentOrNull }
            v is JsonPrimitive -> v.contentOrNull?.split(',', '，', ' ').orEmpty()
            else -> invalid("metrics 应是数组或逗号分隔字符串")
        }
        val names = raw.map { HealthData.canonical(it) }.filter { it.isNotEmpty() }
        if (names.any { it == "all" }) return HealthPermissions.BY_METRIC.keys.toList()
        val bad = names.filter { it !in HealthPermissions.BY_METRIC }
        if (bad.isNotEmpty()) invalid("不支持的 metrics：${bad.joinToString()}；可选：${HealthPermissions.BY_METRIC.keys.joinToString()}")
        if (names.isEmpty()) invalid("metrics 为空")
        return names.distinct()
    }

    private suspend fun read(p: JsonObject, x: NodeCtx): JsonObject {
        val metrics = metrics(p)
        val now = System.currentTimeMillis()
        val from = p.str("start_date")?.let { NodeExecutor.parseTime(it) ?: invalid("start_date 无法解析：$it") } ?: HealthData.startOfToday()
        val to = (p.str("end_date")?.let { NodeExecutor.parseTime(it, endOfDay = true) ?: invalid("end_date 无法解析：$it") } ?: now).coerceAtMost(now)
        if (to <= from) invalid("end_date 要晚于 start_date（且开始时间不能在未来）")
        val aggregate = p.bool("aggregate") ?: true
        val limit = (p.long("limit") ?: HealthData.DEFAULT_LIMIT.toLong()).toInt().coerceIn(1, HealthData.MAX_LIMIT)
        if (aggregate && (to - from) > HealthData.MAX_DAYS * 86_400_000L) invalid("汇总最长 ${HealthData.MAX_DAYS} 天，请缩小 start_date / end_date")

        val ctx = x.ctx
        when (HealthPermissions.status(ctx)) {
            HealthConnectClient.SDK_AVAILABLE -> Unit
            HealthConnectClient.SDK_UNAVAILABLE_PROVIDER_UPDATE_REQUIRED ->
                fail("unavailable", "手机上没有可用的 Health Connect（Android 13 及以下要先从应用商店安装或更新「Health Connect」App），装好后再试。告诉用户需要安装 / 更新 Health Connect，不要猜数据。")
            else -> fail("unavailable", "这台手机不支持 Health Connect（系统版本过低或在工作资料里），读不了健康数据。")
        }

        val label = tr(R.string.nd_health_perm)
        val need = metrics.map { HealthPermissions.BY_METRIC.getValue(it) }.toSet()
        var granted = HealthPermissions.granted(ctx)
        if (!granted.containsAll(need)) {
            if (x.isForeground() && dev.yoli.pam.SystemGrantPolicy.appMayChangeSystemGrants) {
                // 前台：弹 Health Connect 授权页，留 3 s 给读数据和回传；官方版只提醒，由用户自己去开
                granted = HealthPermissions.request(ctx, need - granted + HealthPermissions.background(ctx), x.remainingMs() - 3_000)
            } else {
                App.graph.notifier.permissionNeeded(label, "health")
            }
        }
        val usable = metrics.filter { HealthPermissions.BY_METRIC.getValue(it) in granted }
        val missing = metrics - usable.toSet()
        if (usable.isEmpty()) fail("permission_denied", tr(R.string.perm_denied_fmt, label) + "（未授权：${missing.joinToString()}）")

        val c = HealthPermissions.client(ctx)
        val results = ArrayList<JsonObject>()
        val errors = ArrayList<JsonObject>()
        for (m in usable) {
            runCatching { HealthData.readMetric(c, m, from, to, aggregate, limit) }
                .onSuccess { results += it }
                .onFailure { e ->
                    if (e is kotlinx.coroutines.CancellationException) throw e
                    val why = if (e is SecurityException && !x.isForeground())
                        "Health Connect 不允许 Familiar 在后台读取（${e.message}），请用户打开 Familiar 后再试"
                    else "${e.javaClass.simpleName}: ${e.message}"
                    errors += jsonOf("metric" to m, "error" to why)
                }
        }
        if (results.isEmpty() && errors.isNotEmpty()) fail("read_failed", "健康数据读取失败：" + errors.joinToString("；") { "${it.str("metric")}: ${it.str("error")}" })
        return jsonOf(
            "start_date" to NodeExecutor.iso(from), "end_date" to NodeExecutor.iso(to), "timezone" to ZoneId.systemDefault().id,
            "aggregate" to aggregate, "count" to results.size, "results" to JsonArray(results),
            "missing_permissions" to (if (missing.isEmpty()) null else missing),
            "errors" to (if (errors.isEmpty()) null else JsonArray(errors)),
        )
    }
}
