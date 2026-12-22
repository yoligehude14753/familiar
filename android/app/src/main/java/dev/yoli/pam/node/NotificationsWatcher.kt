// 主动上报「通知」源（Muse data_sources notifications）：订阅通知监听服务（notify/NotificationFeed），服务每来一条通知就调 onPosted、连上时对账。
// 用法：DataSourceWatchers 按开关 start / stop；开关关着时 onPosted 立即返回。1 s 去抖合并，按 key + 内容去重（同一条通知内容没变的更新只报一次，内容变了的每一版都报，见 queue）。
// 单条形状同 notifications.get（NotificationCommands.item）；跳过本 App 自己的通知和分组摘要，以及 reportable 判掉的系统噪声（Core inbox 同一套规则再兜底）。通知使用权没开时监听服务根本不会回调，不用另判。
// 对账（照 Muse reconcile）：监听服务断过（被系统杀、重绑、App 刚起）期间来的通知收不到回调；连上 / 开启 / 自愈时把托盘里比上次报到的更新的再过一遍 onPosted。
package dev.yoli.pam.node

import android.content.Context
import android.service.notification.StatusBarNotification
import android.util.Log
import dev.yoli.pam.notify.NotificationListener
import dev.yoli.pam.notify.NotificationSubscriber
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.contentOrNull

object NotificationsWatcher : DataWatcher, NotificationSubscriber<NotificationListener, StatusBarNotification> {
    override val source = DataSources.Source.Notifications
    private const val DEBOUNCE_MS = 1_000L
    /** 系统界面、系统服务的通知（USB、充电、下载进度等）：不是谁发给他的事，不上报 */
    private val IGNORE_PACKAGES = setOf("android", "com.android.systemui", "com.miui.systemui", "com.android.phone", "com.android.providers.downloads",
        "com.miui.securitycenter", "com.android.settings", "com.lbe.security.miui", "com.miui.powerkeeper", "com.xiaomi.xmsf")
    private val NOISE_CATEGORIES = setOf("progress", "service", "transport", "sys", "status", "navigation", "stopwatch", "location_sharing", "call")

    @Volatile private var active = false
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    /** 待报：key + 内容 → 那一版（LinkedHashMap 保持到达顺序） */
    private val pending = LinkedHashMap<String, JsonObject>()
    private var job: Job? = null
    /** 报到的最新一条通知的 postTime（对账水位） */
    private const val POSTED = "notifications.posted"

    override fun start(ctx: Context) { active = true; reconcile(ctx) }

    // 监听服务的事件：来了通知就报（开关关着时 onPosted 立即返回）；连上时托盘里对一遍账（断开期间来的通知没有回调）
    override fun posted(svc: NotificationListener, n: StatusBarNotification) = onPosted(svc, n)
    override fun connected(svc: NotificationListener) = reconcile(svc)

    /** 托盘里比水位新的通知补报一遍（Core 按 posted_at + 正文去重，重报也不会多一条） */
    fun reconcile(ctx: Context) {
        if (!active) return
        val svc = NotificationListener.instance ?: return
        val since = DataSources.cursor(ctx, POSTED)
        svc.all().filter { it.postTime > since }.sortedBy { it.postTime }.forEach { onPosted(ctx, it) }
    }

    override fun stop(ctx: Context) {
        active = false
        synchronized(pending) { pending.clear(); job?.cancel(); job = null }
    }

    fun onPosted(ctx: Context, sbn: StatusBarNotification) {
        if (!active) return
        if (!NotificationCommands.visible(ctx, sbn)) { noteBlocked(ctx, sbn); return }
        val item = runCatching { NotificationCommands.item(ctx, sbn) }.getOrElse { Log.w("PamDataSources", "notification item", it); return }
        if (!reportable(item)) return
        if (sbn.postTime > DataSources.cursor(ctx, POSTED)) DataSources.setCursor(ctx, POSTED, sbn.postTime)
        synchronized(pending) {
            queue(pending, sbn.key, item)
            job?.cancel()
            job = scope.launch {
                delay(DEBOUNCE_MS)
                val batch = synchronized(pending) { pending.values.toList().also { pending.clear() } }
                if (active) DataSources.publish(source.id, batch)
            }
        }
    }

    private var lastBlockedLog = 0L

    /** 被「设备通知」闸门（没同意 / 已断开）挡掉时留一条日志，10 分钟最多一条（不记包名外的任何内容）；其它过滤（自身、分组摘要、读取范围排除）是正常的，不打 */
    private fun noteBlocked(ctx: Context, sbn: StatusBarNotification) {
        if (sbn.packageName == ctx.packageName) return
        val why = dev.yoli.pam.notify.NotifyReadPrefs.get(ctx).blockReason() ?: return
        val now = System.currentTimeMillis()
        if (now - lastBlockedLog < BLOCKED_LOG_MS) return
        lastBlockedLog = now
        dev.yoli.pam.diag.AppLog.w("PamNotify", "通知没采集：读通知被挡（$why），设置 › 服务 › 设备通知 里开启")
    }

    private const val BLOCKED_LOG_MS = 10 * 60_000L

    /**
     * 放进待报：按「通知 key + 内容」去重，同一条通知内容没变的更新只留一份（排到后面），内容变了的每一版都留着。
     * 聊天类 App 常是一个会话一条通知、来新消息就更新它：只按 key 留最后一版，1 秒内连发的「看这个」+「[图片]」前一句就丢了。
     * 旧消息跟着更新再报一遍时 Core 按「会话 + 发言人 + 正文」去重，不会多入库。
     */
    internal fun queue(pending: LinkedHashMap<String, JsonObject>, key: String, item: JsonObject) {
        fun s(o: JsonObject?, k: String) = (o?.get(k) as? JsonPrimitive)?.contentOrNull.orEmpty()
        val last = (item["messages"] as? JsonArray)?.lastOrNull() as? JsonObject
        val id = listOf(key, s(item, "title"), s(item, "text"), s(last, "sender"), s(last, "text")).joinToString("\u0000")
        pending.remove(id)
        pending[id] = item
    }

    /** 值得上报的通知：不是系统包、不是常驻（ongoing）、不是进度 / 服务类、有正文或消息 */
    fun reportable(item: JsonObject): Boolean {
        fun s(k: String) = (item[k] as? JsonPrimitive)?.contentOrNull.orEmpty()
        if (s("package") in IGNORE_PACKAGES) return false
        if ((item["ongoing"] as? JsonPrimitive)?.booleanOrNull == true) return false
        if (s("category") in NOISE_CATEGORIES) return false
        return s("text").isNotBlank() || (item["messages"] as? JsonArray).orEmpty().isNotEmpty()
    }
}
