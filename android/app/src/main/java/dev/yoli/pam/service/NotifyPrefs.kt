// 弹通知前读的本机偏好（pam_plain）：总开关（settings-notify-appearance §3.4），应用锁是否开着（app-lock §3.11），
// 以及 Core 的「推到系统通知的事」（push.settings 的 classes，连上时和 push.settings.updated 时写，手机自己发起的通知照它判）。
// 只读为主；总开关由「通知」设置页、应用锁由应用锁设置写。键名和 macOS 桥 notify_prefs 字段对应：enabled。
// 没写过的值一律按默认：通知开、应用锁关、三类都推。
package dev.yoli.pam.service

import android.content.Context
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.contentOrNull

object NotifyPrefs {
    const val FILE = "pam_plain"
    const val KEY_ENABLED = "notify_enabled"
    const val KEY_APP_LOCK = "app_lock_enabled"
    const val KEY_PUSH_CLASSES = "push_classes"

    private fun p(ctx: Context) = ctx.getSharedPreferences(FILE, Context.MODE_PRIVATE)

    /** 总开关开着。 */
    fun allowed(ctx: Context): Boolean = p(ctx).getBoolean(KEY_ENABLED, true)

    /** 应用锁开着（同 AppLock.enabled：只看这台手机自己的开关） */
    fun appLocked(ctx: Context): Boolean = p(ctx).getBoolean(KEY_APP_LOCK, false)

    /** 手机自己发起的通知（交给你亲手做、权限、到点提醒、地点提醒…）属于哪类，Core 的「推到系统通知的事」里这类开着才弹（不含总开关，调用方自己看） */
    fun pushes(ctx: Context, cls: String): Boolean = cls in PushGate.parseClasses(p(ctx).getString(KEY_PUSH_CLASSES, null))

    fun savePushClasses(ctx: Context, settings: JsonObject) {
        val cs = (settings["classes"] as? JsonArray) ?: return
        p(ctx).edit().putString(KEY_PUSH_CLASSES, cs.mapNotNull { (it as? JsonPrimitive)?.contentOrNull }.joinToString(",")).apply()
    }
}

/** Core 的站外通知判定（docs/design/push.md）在端上怎么照做：纯逻辑，单测直接调 */
object PushGate {
    val ALL = listOf("blocked", "asked", "urgent")

    /** 没存过（旧 Core、还没连上过）= 三类都推 */
    fun parseClasses(s: String?): Set<String> = s?.split(',')?.filter { it in ALL }?.toSet() ?: ALL.toSet()

    /** key：这件事的去重键，真弹出来了用它报 push.shown（旧 Core 不带） */
    data class Push(val cls: String, val alert: Boolean, val key: String? = null)

    /** 事件里的 push：null = 旧 Core 没盖戳（按旧规则）；Off = 只在站内；其余照弹 */
    sealed interface Stamp { object Legacy : Stamp; object Off : Stamp; data class On(val push: Push) : Stamp }

    fun stamp(payload: JsonObject): Stamp {
        if (!payload.containsKey("push")) return Stamp.Legacy
        val o = payload["push"] as? JsonObject ?: return Stamp.Off
        val cls = (o["cls"] as? JsonPrimitive)?.contentOrNull ?: return Stamp.Off
        val alert = (o["alert"] as? JsonPrimitive)?.booleanOrNull ?: true
        return Stamp.On(Push(cls, alert, (o["key"] as? JsonPrimitive)?.contentOrNull))
    }

    /** Core 放行的这条端上还弹不弹：Familiar 在前台就不弹（站内看得到）；你要的提醒只有正看着那个会话才不弹 */
    fun showNow(push: Push, foreground: Boolean, viewingSession: Boolean): Boolean =
        push.cls == "security" || !(foreground && (push.cls != "asked" || viewingSession)) // 登录安全通知（新设备加入、算力链接变更…）在前台也弹

    /** 断线超过这么久再连上，补推来的事件只弹还在等他点头的（blocked） */
    const val LONG_OFFLINE_MS = 10 * 60_000L

    /** 这条是离线超过 10 分钟后重连补推来的：只有卡在你身上的还弹，到点提醒、任务结果、主动消息不补、不汇总。
     *  「补推来的」按 seq 判：seq ≤ hello_ok.seq（连上那一刻 Core 的最大 seq）。不拿事件的 ts_ms（Core 钟）比本机钟（r2 S20-F1）。
     *  用例：proto/vectors/notify_replay.json（同 web notifyPrefs.ts、macOS PushGate） */
    fun replaySkips(seq: Long?, helloSeq: Long, offlineMs: Long, cls: String?): Boolean =
        offlineMs > LONG_OFFLINE_MS && seq != null && seq > 0 && seq <= helloSeq && cls != "blocked" && cls != "security"
}
