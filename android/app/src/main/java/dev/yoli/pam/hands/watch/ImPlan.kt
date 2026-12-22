// 消息巡检（im-patrol，docs/design/im-patrol.md）手机一侧的安排与闸门（纯 Kotlin，不碰 Android）：
// ImPlan：Core im_patrol.plan 回来的安排（读不读、多久一轮、安静时段、读哪些 App、锁屏怎么办、微信主屏补读的条件）。
// ImGate：这一轮读不读聊天 App、锁屏 / 灭屏时能不能在副屏上读、微信能不能在主屏上补读。
// 测试：android/app/src/test/java/dev/yoli/pam/hands/watch/ImPatrolTest.kt
package dev.yoli.pam.hands.watch

import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.longOrNull

data class ImPlan(
    val enabled: Boolean = true,
    val intervalMs: Long = DEFAULT_INTERVAL_MS,
    val inQuiet: Boolean = false,
    val quietUntilMs: Long? = null,
    /** 在后台副屏上读会话列表的 App；null = Core 没给（旧 Core）：脚本里的聊天 App 都读（微信除外） */
    val apps: Set<String>? = null,
    val whenLocked: String = "auto",
    /** 锁屏下读失败一次后这么久之内锁屏 / 熄屏不巡（policy read.lock_fail_backoff_hours） */
    val lockFailBackoffMs: Long = 7 * 24 * 3_600_000L,
    val wechat: Wechat = Wechat(),
    val fetchedAt: Long = 0,
) {
    /** [confirmBackoffMs]：系统弹了打开确认、Familiar 不点之后这么久不再试 */
    data class Wechat(val enabled: Boolean = true, val idleMs: Long = 5 * 60_000L, val needCharging: Boolean = true, val minIntervalMs: Long = 60 * 60_000L,
                      val confirmBackoffMs: Long = 24 * 3_600_000L)

    /** 只在主屏读的脚本（WatchScript.mainOnly）不归这里管，AppWatch 先筛掉 */
    fun reads(pkg: String): Boolean = enabled && (apps == null || pkg in apps)

    fun toJson(): JsonObject = JsonObject(buildMap {
        put("enabled", JsonPrimitive(enabled)); put("interval_s", JsonPrimitive(intervalMs / 1000)); put("in_quiet", JsonPrimitive(inQuiet))
        quietUntilMs?.let { put("quiet_until_ms", JsonPrimitive(it)) }
        apps?.let { a -> put("apps", JsonArray(a.map { JsonPrimitive(it) })) }
        put("when_locked", JsonPrimitive(whenLocked)); put("lock_fail_backoff_s", JsonPrimitive(lockFailBackoffMs / 1000))
        put("wechat", JsonObject(mapOf("enabled" to JsonPrimitive(wechat.enabled), "idle_s" to JsonPrimitive(wechat.idleMs / 1000),
            "need_charging" to JsonPrimitive(wechat.needCharging), "min_interval_s" to JsonPrimitive(wechat.minIntervalMs / 1000),
            "confirm_backoff_s" to JsonPrimitive(wechat.confirmBackoffMs / 1000))))
        put("fetched_at", JsonPrimitive(fetchedAt))
    })

    companion object {
        const val DEFAULT_INTERVAL_MS = 60 * 60_000L
        /** 模块关着（Core 回 module_disabled、或手机上的模块开关关着）、policy 热关 */
        val OFF = ImPlan(enabled = false)
        /** 缓存的安排超过这么久不再用（安静时段算的是那时候的） */
        const val STALE_MS = 6 * 3_600_000L

        private fun JsonObject.p(k: String) = this[k] as? JsonPrimitive
        private fun JsonObject.num(k: String) = p(k)?.longOrNull
        private fun JsonObject.flag(k: String) = p(k)?.booleanOrNull

        fun parse(o: JsonObject, now: Long): ImPlan {
            if (o.flag("enabled") == false) return OFF.copy(fetchedAt = now)
            val wx = o["wechat"] as? JsonObject
            val d = Wechat()
            val dp = ImPlan()
            return ImPlan(
                enabled = true,
                intervalMs = (o.num("interval_s")?.times(1000) ?: DEFAULT_INTERVAL_MS).coerceAtLeast(5 * 60_000L),
                inQuiet = o.flag("in_quiet") == true,
                quietUntilMs = o.num("quiet_until_ms"),
                apps = (o["apps"] as? JsonArray)?.mapNotNull { (it as? JsonPrimitive)?.contentOrNull }?.toSet(),
                whenLocked = o.p("when_locked")?.contentOrNull ?: "auto",
                lockFailBackoffMs = o.num("lock_fail_backoff_s")?.times(1000) ?: dp.lockFailBackoffMs,
                wechat = if (wx == null) d else Wechat(wx.flag("enabled") ?: d.enabled, wx.num("idle_s")?.times(1000) ?: d.idleMs,
                    wx.flag("need_charging") ?: d.needCharging, wx.num("min_interval_s")?.times(1000) ?: d.minIntervalMs,
                    wx.num("confirm_backoff_s")?.times(1000) ?: d.confirmBackoffMs),
                fetchedAt = o.num("fetched_at") ?: now,
            )
        }
    }
}

object ImGate {
    /** Android 13 起受信副屏能带 ALWAYS_UNLOCKED（ShellService.displayFlags），锁屏时副屏上的 App 才有可能照常显示 */
    const val LOCKED_MIN_SDK = 33
    /** 小米「Familiar 想要打开 X」系统确认框所在的包（同 MikaScreen）：出现了就收手，Familiar 不替他点 */
    const val SYSTEM_CONFIRM = "com.miui.securitycenter"

    /** 这一轮读不读聊天 App：模块 / policy 开着、不在安静时段。 */
    fun chatsNow(plan: ImPlan, now: Long): Boolean = plan.enabled && !(plan.inQuiet && now < (plan.quietUntilMs ?: Long.MAX_VALUE))

    /** 锁屏或灭屏时能不能在副屏上读：policy 是 auto、系统够新、最近没在锁屏下读失败过。 */
    fun lockedOk(plan: ImPlan, sdk: Int, lockFailUntil: Long, now: Long): Boolean =
        plan.enabled && plan.whenLocked == "auto" && sdk >= LOCKED_MIN_SDK && now >= lockFailUntil

    /** 锁屏下读的这一次算不算「锁屏时副屏用不了」：等不到它到副屏最上面、读不到东西（建不出副屏这类 ERROR 和锁屏无关，不算）。 */
    fun lockedFailure(outcome: String): Boolean = outcome == Outcome.NOT_OPENED || outcome == Outcome.UNREADABLE

    data class Main(val screenOn: Boolean, val locked: Boolean, val charging: Boolean, val userIdleMs: Long, val phoneTask: Boolean, val wechatOnTop: Boolean)

    /** 微信能不能在主屏上补读：返回 null = 可以，否则是不读的原因。解锁亮屏、（要求时）在充电、他至少 idle 没碰、离上次够久、没有手机任务、微信不在前台。 */
    fun wechatMain(plan: ImPlan, m: Main, lastMs: Long, now: Long): String? = when {
        !plan.enabled || !plan.wechat.enabled -> "off"
        !m.screenOn -> "screen_off"
        m.locked -> "locked"
        plan.wechat.needCharging && !m.charging -> "not_charging"
        m.phoneTask -> "phone_task"
        m.wechatOnTop -> "in_use"
        m.userIdleMs < plan.wechat.idleMs -> "user_active"
        now - lastMs < plan.wechat.minIntervalMs -> "too_soon"
        else -> null
    }

    /** 主屏补读时，算用户碰了屏的界面事件：点、长按、滚动、输入（Familiar 只读、不滚，读的时候自己不会产生这些） */
    val USER_TYPES = setOf("TYPE_VIEW_CLICKED", "TYPE_VIEW_LONG_CLICKED", "TYPE_VIEW_SCROLLED", "TYPE_VIEW_TEXT_CHANGED", "TYPE_TOUCH_INTERACTION_START",
        "TYPE_GESTURE_DETECTION_START", "TYPE_VIEW_CONTEXT_CLICKED")

    /** 主屏补读期间的一条界面事件算不算用户动了：别的 App 换上来了（他按了 Home、切走了）或在别处点了，或者微信里有点击 / 滚动 / 输入。
     *  Familiar 自己打开微信、点导航后 [ownUntil] 之内的都不算（被换下去的那个 App 这时也会发几条事件）。 */
    fun mainTouched(type: String, pkg: String?, wechat: String, ownPkgs: Set<String>, at: Long, ownUntil: Long): Boolean = when {
        pkg == null || pkg in ownPkgs || at < ownUntil -> false
        pkg != wechat -> type in USER_TYPES || type == "TYPE_WINDOW_STATE_CHANGED"
        else -> type in USER_TYPES
    }
}
