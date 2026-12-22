// 健康数据主动上报（Muse data_sources health）：开关打开后每 2 小时读一次今天的步数汇总和最近心率，有变化就报 {metric, value, unit, period_start, period_end}。
// 用法：DataSourceWatchers.all 里登记了 HealthWatcher；开关打开时 sync 调 start（幂等），关掉调 stop。用 App.graph.scope 跑循环。
// 每次 start 后第一轮只记水位不报；Health Connect 不可用或步数 / 心率读权限都没给时循环直接结束（静默不挂），权限页回前台 sync 时会再 start。
package dev.yoli.pam.node

import android.content.Context
import androidx.health.connect.client.HealthConnectClient
import androidx.health.connect.client.records.StepsRecord
import androidx.health.connect.client.request.AggregateRequest
import androidx.health.connect.client.time.TimeRangeFilter
import dev.yoli.pam.App
import dev.yoli.pam.proto.jsonOf
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId

object HealthWatcher : DataWatcher {
    override val source = DataSources.Source.Health
    private const val PERIOD_MS = 2 * 3_600_000L
    /** 水位键：今天的日期（epochDay）+ 步数、最近心率采样的时间 */
    private const val K_DAY = "health.steps_day"
    private const val K_STEPS = "health.steps"
    private const val K_HR = "health.hr_time"
    private var job: Job? = null

    @Synchronized override fun start(ctx: Context) {
        if (job?.isActive == true) return
        if (!HealthPermissions.available(ctx)) return
        job = App.graph.scope.launch {
            var first = true
            while (isActive) {
                val c = HealthPermissions.client(ctx)
                val granted = HealthPermissions.granted(ctx)
                val steps = HealthPermissions.BY_METRIC.getValue("steps") in granted
                val hr = HealthPermissions.BY_METRIC.getValue("heart_rate") in granted
                if (!steps && !hr) break
                runCatching { tick(ctx, c, steps, hr, first) }
                first = false
                delay(PERIOD_MS)
            }
        }
    }

    @Synchronized override fun stop(ctx: Context) {
        job?.cancel()
        job = null
    }

    /** baseline=true：只更新水位不上报（每次 start 后第一轮） */
    private suspend fun tick(ctx: Context, c: HealthConnectClient, steps: Boolean, hr: Boolean, baseline: Boolean) {
        val now = System.currentTimeMillis()
        val zone = ZoneId.systemDefault()
        val today = LocalDate.now(zone)
        val midnight = today.atStartOfDay(zone).toInstant().toEpochMilli()
        val out = ArrayList<kotlinx.serialization.json.JsonObject>()

        if (steps && now > midnight) runCatching {
            val a = c.aggregate(AggregateRequest(setOf(StepsRecord.COUNT_TOTAL), TimeRangeFilter.between(Instant.ofEpochMilli(midnight), Instant.ofEpochMilli(now))))
            val v = a[StepsRecord.COUNT_TOTAL] ?: 0L
            val day = today.toEpochDay()
            val changed = DataSources.cursor(ctx, K_DAY) != day || DataSources.cursor(ctx, K_STEPS) != v
            // 新的一天还没走路（0 步）不报，只换水位
            if (!baseline && changed && v > 0) out += jsonOf(
                "metric" to "steps", "value" to v, "unit" to "count",
                "period_start" to NodeExecutor.iso(midnight), "period_end" to NodeExecutor.iso(now),
            )
            DataSources.setCursor(ctx, K_DAY, day)
            DataSources.setCursor(ctx, K_STEPS, v)
        }

        if (hr) runCatching {
            // 最近 24 小时里最新的一次心率采样；比水位新才报
            val latest = HealthData.latestHeartRate(c, now - 24 * 3_600_000L, now) ?: return@runCatching
            val t = latest.first.toEpochMilli()
            if (!baseline && t > DataSources.cursor(ctx, K_HR)) out += jsonOf(
                "metric" to "heart_rate", "value" to latest.second, "unit" to "bpm",
                "period_start" to NodeExecutor.iso(t), "period_end" to NodeExecutor.iso(t),
            )
            DataSources.setCursor(ctx, K_HR, maxOf(t, DataSources.cursor(ctx, K_HR)))
        }

        DataSources.publish(source.id, out)
    }
}
