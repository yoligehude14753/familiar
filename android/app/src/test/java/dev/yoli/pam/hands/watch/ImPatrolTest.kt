package dev.yoli.pam.hands.watch

import dev.yoli.pam.hands.mika.UiTreeNode
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** 消息巡检（docs/design/im-patrol.md）手机一侧：im_patrol.plan 的解析、读不读聊天 App、锁屏闸门、微信主屏补读的条件与碰屏判断、免打扰识别、聊天 App 的固定间隔。 */
class ImPatrolTest {
    private fun plan(s: String, now: Long = 1_000L) = ImPlan.parse(Json.parseToJsonElement(s).jsonObject, now)

    @Test fun parsesPlanAndRoundTrips() {
        val p = plan("""{"enabled":true,"interval_s":1800,"in_quiet":true,"quiet_until_ms":5000,"quiet":{"start":"23:00","end":"08:00"},
            "apps":["com.tencent.mobileqq","org.telegram.messenger.web","com.tencent.mm"],"when_locked":"never","lock_fail_backoff_s":3600,
            "wechat":{"enabled":true,"idle_s":600,"need_charging":false,"min_interval_s":7200,"confirm_backoff_s":60}}""")
        assertEquals(30 * 60_000L, p.intervalMs)
        assertTrue(p.inQuiet)
        assertEquals(5000L, p.quietUntilMs)
        assertTrue(p.reads("org.telegram.messenger.web"))
        assertFalse(p.reads("com.whatsapp"))
        assertEquals("never", p.whenLocked)
        assertEquals(3_600_000L, p.lockFailBackoffMs)
        assertEquals(ImPlan.Wechat(true, 600_000L, false, 7_200_000L, 60_000L), p.wechat)
        assertEquals(p, ImPlan.parse(p.toJson(), 99_999L))
        // 关着：一个都不读
        assertEquals(false, plan("""{"enabled":false}""").enabled)
        assertFalse(plan("""{"enabled":false}""").reads("com.tencent.mobileqq"))
        // 旧 Core 没给 apps：脚本里的聊天 App 都读（只在主屏读的由 AppWatch 筛掉）；间隔下限 5 分钟，退避用默认
        val old = plan("""{"interval_s":10}""")
        assertTrue(old.reads("com.whatsapp"))
        assertEquals(ImPlan().lockFailBackoffMs, old.lockFailBackoffMs)
        assertEquals(5 * 60_000L, old.intervalMs)
    }

    @Test fun chatsNotReadInQuietHoursOrWhenOff() {
        val p = ImPlan(inQuiet = true, quietUntilMs = 10_000L)
        assertFalse(ImGate.chatsNow(p, 5_000L))
        assertTrue(ImGate.chatsNow(p, 10_000L)) // 缓存的安排：安静时段过了就照读
        assertTrue(ImGate.chatsNow(ImPlan(), 5_000L))
        assertFalse(ImGate.chatsNow(ImPlan.OFF, 5_000L))
    }

    @Test fun lockedOnlyOnNewSystemsAndNotAfterAFailure() {
        assertFalse(ImGate.lockedOk(ImPlan(), 30, 0L, 1L)) // K20 这类 Android 11：锁屏不读
        assertFalse(ImGate.lockedOk(ImPlan(), 32, 0L, 1L))
        assertTrue(ImGate.lockedOk(ImPlan(), 33, 0L, 1L))
        assertFalse(ImGate.lockedOk(ImPlan(), 34, 100L, 50L)) // 锁屏下读失败过：退避期内不试
        assertFalse(ImGate.lockedOk(ImPlan(whenLocked = "never"), 34, 0L, 1L))
        assertTrue(ImGate.lockedFailure(Outcome.NOT_OPENED) && ImGate.lockedFailure(Outcome.UNREADABLE))
        assertFalse(ImGate.lockedFailure(Outcome.OK) || ImGate.lockedFailure(Outcome.USER_BUSY) || ImGate.lockedFailure(Outcome.ERROR))
    }

    @Test fun gateOnLockedOrDarkScreen() {
        fun d(on: Boolean = true, locked: Boolean = false, ch: Boolean = false) = WatchGate.Device(on, 80, ch, 60_000L, false, locked = locked)
        assertEquals("熄屏", (WatchGate.check(d(on = false, locked = true)) as WatchGate.Decision.Defer).reason)
        assertEquals(WatchGate.Decision.Go, WatchGate.check(d(on = false, locked = true), lockedOk = true)) // Android 13 起受信副屏
        assertEquals(WatchGate.Decision.Go, WatchGate.check(d(on = false, locked = true, ch = true))) // 熄屏充电照巡（T-228）
        // 锁屏下读失败过：熄屏充电、亮着锁屏都等解锁
        assertEquals("熄屏", (WatchGate.check(d(on = false, locked = true, ch = true), lockFailed = true) as WatchGate.Decision.Defer).reason)
        assertEquals("锁屏", (WatchGate.check(d(locked = true), lockFailed = true) as WatchGate.Decision.Defer).reason)
        assertEquals(WatchGate.Decision.Go, WatchGate.check(d(), lockFailed = true))
        assertEquals("后台暂停中", (WatchGate.check(d().copy(paused = "后台暂停中"), lockedOk = true) as WatchGate.Decision.Defer).reason)
    }

    @Test fun wechatMainNeedsUnlockedChargingIdle() {
        val p = ImPlan()
        fun m(on: Boolean = true, locked: Boolean = false, ch: Boolean = true, idle: Long = 6 * 60_000L, task: Boolean = false, top: Boolean = false) =
            ImGate.Main(on, locked, ch, idle, task, top)
        val now = 10 * 3_600_000L
        assertNull(ImGate.wechatMain(p, m(), 0L, now))
        assertEquals("screen_off", ImGate.wechatMain(p, m(on = false), 0L, now))
        assertEquals("locked", ImGate.wechatMain(p, m(locked = true), 0L, now)) // 绝不替他解锁
        assertEquals("not_charging", ImGate.wechatMain(p, m(ch = false), 0L, now))
        assertNull(ImGate.wechatMain(p.copy(wechat = p.wechat.copy(needCharging = false)), m(ch = false), 0L, now))
        assertEquals("user_active", ImGate.wechatMain(p, m(idle = 60_000L), 0L, now))
        assertEquals("in_use", ImGate.wechatMain(p, m(top = true), 0L, now))
        assertEquals("phone_task", ImGate.wechatMain(p, m(task = true), 0L, now))
        assertEquals("too_soon", ImGate.wechatMain(p, m(), now - 30 * 60_000L, now))
        assertEquals("off", ImGate.wechatMain(p.copy(wechat = p.wechat.copy(enabled = false)), m(), 0L, now))
        assertEquals("off", ImGate.wechatMain(ImPlan.OFF, m(), 0L, now))
    }

    @Test fun mainTouchStopsOnUserInputNotOnOwnActions() {
        val wx = "com.tencent.mm"
        val own = setOf("com.android.systemui", "dev.yoli.pam")
        assertFalse(ImGate.mainTouched("TYPE_VIEW_CLICKED", wx, wx, own, 100L, 200L)) // Familiar 自己点导航后那一会儿
        assertTrue(ImGate.mainTouched("TYPE_VIEW_CLICKED", wx, wx, own, 300L, 200L))
        assertTrue(ImGate.mainTouched("TYPE_VIEW_SCROLLED", wx, wx, own, 300L, 200L))
        assertFalse(ImGate.mainTouched("TYPE_WINDOW_CONTENT_CHANGED", wx, wx, own, 300L, 200L)) // 来了新消息、列表刷新
        assertTrue(ImGate.mainTouched("TYPE_WINDOW_STATE_CHANGED", "com.miui.home", wx, own, 300L, 200L)) // 他按了 Home
        assertFalse(ImGate.mainTouched("TYPE_WINDOW_CONTENT_CHANGED", "com.other", wx, own, 300L, 200L))
        assertFalse(ImGate.mainTouched("TYPE_WINDOW_STATE_CHANGED", "com.android.systemui", wx, own, 300L, 200L)) // 通知栏来了通知
    }

    private fun t(text: String?, x1: Int = 0, x2: Int = 600, desc: String? = null) =
        UiTreeNode(role = "TextView", bounds = listOf(x1, 0, x2, 20), text = text, description = desc)
    private fun row(vararg kids: UiTreeNode) = UiTreeNode(role = "ViewGroup", bounds = listOf(0, 0, 999, 100), children = kids.toList())
    private fun list(vararg rows: UiTreeNode) = UiTreeNode(role = "RecyclerView", bounds = listOf(0, 0, 999, 999), scrollable = true, children = rows.toList())

    @Test fun mutedReadFromIconDescriptionOnly() {
        val page = listOf(list(
            row(t("球友群"), t("老李: 周六打球吗"), t("3", 120, 150), t(null, 900, 940, desc = "免打扰")),
            row(t("Alice"), t("muted", 800, 860), t("see you", 0, 600), t("1", 120, 150)),
            row(t("小林"), t("我把手机静音了"), t("1", 120, 150)), // 聊天内容里提到静音：不算
            row(t("家人"), t("吃饭了吗"), t("2", 120, 150)),
        ))
        val c = WatchRead.chats(page)
        assertEquals(listOf("球友群", "Alice", "小林", "家人"), c.map { it.conversation })
        assertEquals(listOf(true, true, false, false), c.map { it.muted })
        assertEquals("老李: 周六打球吗", c[0].preview)
        assertEquals("我把手机静音了", c[2].preview)
    }

    @Test fun chatAppsUseFixedInterval() {
        val now = 100 * 3_600_000L
        val read = AppState(readAt = now - 61 * 60_000L) // 没未读：平时 12 小时看一次
        assertTrue(WatchSchedule.due(mapOf("qq" to read), listOf("qq"), now).isEmpty())
        assertEquals(listOf("qq"), WatchSchedule.due(mapOf("qq" to read), listOf("qq"), now, mapOf("qq" to 60 * 60_000L)))
        assertEquals(29 * 60_000L, WatchSchedule.nextIn(mapOf("qq" to AppState(readAt = now - 31 * 60_000L)), listOf("qq"), now, mapOf("qq" to 60 * 60_000L)))
    }
}
