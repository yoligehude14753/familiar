// Health Connect 读权限（health.read 和 HealthWatcher 共用）：每种指标要哪条读权限、现在给了哪些、在前台时请求授权并等结果。
// 用法：granted(ctx) 查已授权；request(ctx, perms, timeoutMs) 把请求放进 asks，MainActivity 在 STARTED 时收集并用
// PermissionController.createRequestPermissionResultContract() 弹 Health Connect 授权页，结果回 Ask.result；App 不在前台时没人收，按超时返回。
package dev.yoli.pam.node

import android.content.Context
import androidx.health.connect.client.HealthConnectClient
import androidx.health.connect.client.permission.HealthPermission
import androidx.health.connect.client.records.ActiveCaloriesBurnedRecord
import androidx.health.connect.client.records.DistanceRecord
import androidx.health.connect.client.records.ExerciseSessionRecord
import androidx.health.connect.client.records.HeartRateRecord
import androidx.health.connect.client.records.OxygenSaturationRecord
import androidx.health.connect.client.records.RestingHeartRateRecord
import androidx.health.connect.client.records.SleepSessionRecord
import androidx.health.connect.client.records.StepsRecord
import androidx.health.connect.client.records.TotalCaloriesBurnedRecord
import androidx.health.connect.client.records.WeightRecord
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.withTimeoutOrNull

object HealthPermissions {
    /** 一次授权请求：perms 是要请求的 Health Connect 权限串，result 回用户授权后的已授权集合 */
    class Ask(val perms: Set<String>, val result: CompletableDeferred<Set<String>>)

    /** health.read 的 metrics 取值 → 对应的读权限（Manifest 里已声明的那 10 条） */
    val BY_METRIC: Map<String, String> = linkedMapOf(
        "steps" to HealthPermission.getReadPermission(StepsRecord::class),
        "heart_rate" to HealthPermission.getReadPermission(HeartRateRecord::class),
        "resting_heart_rate" to HealthPermission.getReadPermission(RestingHeartRateRecord::class),
        "sleep" to HealthPermission.getReadPermission(SleepSessionRecord::class),
        "distance" to HealthPermission.getReadPermission(DistanceRecord::class),
        "active_calories" to HealthPermission.getReadPermission(ActiveCaloriesBurnedRecord::class),
        "total_calories" to HealthPermission.getReadPermission(TotalCaloriesBurnedRecord::class),
        "weight" to HealthPermission.getReadPermission(WeightRecord::class),
        "exercise" to HealthPermission.getReadPermission(ExerciseSessionRecord::class),
        "oxygen_saturation" to HealthPermission.getReadPermission(OxygenSaturationRecord::class),
    )

    /** 后台读取是可选能力；系统支持时才随指标权限一起申请。 */
    fun background(ctx: Context): Set<String> {
        if (!available(ctx)) return emptySet()
        val features = client(ctx).features
        return if (features.getFeatureStatus(androidx.health.connect.client.HealthConnectFeatures.FEATURE_READ_HEALTH_DATA_IN_BACKGROUND) ==
            androidx.health.connect.client.HealthConnectFeatures.FEATURE_STATUS_AVAILABLE)
            setOf(HealthPermission.PERMISSION_READ_HEALTH_DATA_IN_BACKGROUND) else emptySet()
    }

    /** 全部读权限 */
    val ALL: Set<String> = BY_METRIC.values.toSet()

    private val _asks = MutableSharedFlow<Ask>(extraBufferCapacity = 4)
    /** MainActivity 在 STARTED 时收集；没人收集时 emit 的请求直接丢掉，request 按超时返回 */
    val asks: SharedFlow<Ask> = _asks

    /** Health Connect 能不能用（Android 14+ 是系统组件；13 及以下要装 Health Connect App） */
    fun status(ctx: Context): Int = HealthConnectClient.getSdkStatus(ctx)

    fun available(ctx: Context): Boolean = status(ctx) == HealthConnectClient.SDK_AVAILABLE

    /** 只在 available 时调 */
    fun client(ctx: Context): HealthConnectClient = HealthConnectClient.getOrCreate(ctx)

    /** 已授权的 Health Connect 权限；不可用或查询出错时为空 */
    suspend fun granted(ctx: Context): Set<String> {
        if (!available(ctx)) return emptySet()
        return runCatching { client(ctx).permissionController.getGrantedPermissions() }.getOrDefault(emptySet())
    }

    /** 请求授权并在 timeoutMs 内等用户操作完；返回之后实际已授权的集合（以 Health Connect 查询为准） */
    suspend fun request(ctx: Context, perms: Set<String>, timeoutMs: Long): Set<String> {
        if (perms.isEmpty() || !available(ctx)) return granted(ctx)
        val ask = Ask(perms, CompletableDeferred())
        try {
            if (_asks.tryEmit(ask)) withTimeoutOrNull(timeoutMs.coerceAtLeast(0)) { ask.result.await() }
        } finally {
            // 超时 / 被取消时也要结束这次请求，MainActivity 那边等它的收集才能接着处理下一个
            ask.result.complete(emptySet())
        }
        return granted(ctx)
    }
}
