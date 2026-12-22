// 来源自愈命令 datasource.heal（FAMILIAR 主动性设计 §2「输入要被监控」；Core source_health 巡检发现某个源超时没数据时调）。
// 每个源：开关关着 → disabled；缺系统授权 → permission + 修复入口；否则重挂采集器（短信、相册重挂时会补扫水位之后的）、补跑存量回填，
// 通知另外检查监听服务连没连上，没连上走 ListenerBind（重绑，不成再把组件禁用再启用），连上后把托盘里上次之后的通知对一遍账（NotificationsWatcher.reconcile）。
// 最后把持久队列补传一次，回每源 {ok, reason?, fix?, pending}。ok=true 只说明这边能收，有没有新东西不归它管。
package dev.yoli.pam.node

import android.content.Context
import dev.yoli.pam.notify.NotificationListener
import dev.yoli.pam.proto.jsonOf
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull

class DataSourceCommands : CommandModule {
    override val specs = listOf(
        CommandSpec(
            "datasource.heal",
            "让手机重新接上主动上报的数据源（Core 发现某个源很久没数据时自动调，一般不用手动调）：重挂监听、补扫、通知重绑监听服务、把断线期间攒下的补传。" +
                "返回 sources：每个源 {ok, state（collecting 在采 / core_off Core 关了读取 / consent 同意闸门挡了 / disabled）, last_ok_at（上次上报被 Core 认下的毫秒时间，0＝没有）, reason?（disabled 开关关着 / permission 缺授权 / consent 设备通知没同意或已断开 / listener 通知监听起不来）, fix?（device_notifications / notification_access / notification_toggle / app_permissions）, pending（还没传上去的条数）}。",
            required = mapOf("sources" to arr("源名数组，如 [\"notifications\", \"sms\"]")),
            timeoutOverrideMs = 30_000,
        ),
    )

    override suspend fun run(command: String, p: JsonObject, x: NodeCtx): JsonObject {
        val names = (p["sources"] as? JsonArray)?.mapNotNull { (it as? JsonPrimitive)?.contentOrNull } ?: invalid("sources 必须是源名数组")
        val out = names.associateWith { n ->
            // 先记下这一路现在的状态（回给 Core 看：在采 / 被 Core 关了 / 被同意闸门挡了 / 开关关了）和上次成功上报的时间，再自愈
            val before = state(x.ctx, n)
            heal(x.ctx, n) + mapOf("state" to JsonPrimitive(before), "last_ok_at" to JsonPrimitive(DataSources.lastOkAt(x.ctx, n)))
        }
        DataBackfill.kick(x.ctx)
        DataSources.flush()
        return jsonOf("sources" to JsonObject(out.mapValues { (n, r) -> JsonObject(r + mapOf("pending" to JsonPrimitive(DataSources.pending(x.ctx, n)))) }))
    }

    /** collecting 在采 / core_off Core 回过 source_off 停着 / consent 被设备通知同意闸门挡 / disabled 开关或模块关 */
    internal fun state(ctx: Context, name: String): String {
        val s = DataSources.Source.of(name) ?: return "unknown"
        return when {
            DataSources.coreOff(name) -> "core_off"
            !DataSources.active(ctx, s) -> "disabled"
            s == DataSources.Source.Notifications && dev.yoli.pam.notify.NotifyReadPrefs.get(ctx).blockReason() != null -> "consent"
            else -> "collecting"
        }
    }

    private suspend fun heal(ctx: Context, name: String): Map<String, JsonPrimitive> {
        fun bad(reason: String, fix: String? = null) = buildMap {
            put("ok", JsonPrimitive(false)); put("reason", JsonPrimitive(reason)); if (fix != null) put("fix", JsonPrimitive(fix))
        }
        val s = DataSources.Source.of(name) ?: return bad("unknown")
        // Core 之前回过 source_off：自愈本身就是一次再试（还关着 Core 会再回 source_off），不能再卡在 disabled 里永远不恢复
        DataSources.retryCoreOff(name, "自愈")
        if (!DataSources.active(ctx, s)) return bad("disabled")
        val notif = s == DataSources.Source.Notifications
        if (s == DataSources.Source.AppWatch) {
            // 副屏巡视缺的不是系统授权，是手机助手（shell 通道）：配对过就去连，连不上回 shell
            if (dev.yoli.pam.hands.shell.ShellChannel.ensure(ctx) == null) return bad("shell", "phone_helper")
            DataSourceWatchers.restart(ctx, s)
            dev.yoli.pam.hands.watch.AppWatch.kick()
            return mapOf("ok" to JsonPrimitive(true))
        }
        if (!DataSources.permissionGranted(ctx, s)) return bad("permission", if (notif) "notification_access" else "app_permissions")
        if (notif) dev.yoli.pam.notify.NotifyReadPrefs.get(ctx).blockReason()?.let { why ->
            // 有系统授权、监听也在，但「设备通知」没同意 / 已断开：每条通知都会被闸门拦下，不能报 ok
            dev.yoli.pam.diag.AppLog.w("PamNotify", "datasource.heal：读通知被挡（$why）")
            return bad("consent", "device_notifications")
        }
        DataSourceWatchers.restart(ctx, s)
        if (notif) {
            if (!NotificationListener.connected.value) {
                if (!dev.yoli.pam.notify.ListenerBind.ensure(ctx, "自愈", force = true)) return bad("listener", "notification_toggle")
            }
            NotificationsWatcher.reconcile(ctx)
        }
        return mapOf("ok" to JsonPrimitive(true))
    }

}
