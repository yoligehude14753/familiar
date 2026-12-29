package dev.yoli.pam.hands

import dev.yoli.pam.hands.MainShare.Presence
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** 和用户同时用手机（T-030）：用户在不在用、主屏上做时要不要让、什么时候接着做。 */
class MainShareTest {
    @get:org.junit.Rule val strings = PhoneTextRule()

    private val t = 1_000_000L

    @Test fun userTouchesCountOnlyOnTheMainScreenAndNotRightAfterFamiliarActs() {
        assertTrue(Presence.userEvent("TYPE_VIEW_CLICKED", 0, t, lastOwn = t - 5_000))
        assertTrue(Presence.userEvent("TYPE_VIEW_TEXT_CHANGED", 0, t, lastOwn = 0))  // 在 Familiar 里打字也算在用
        assertFalse(Presence.userEvent("TYPE_VIEW_CLICKED", 0, t, lastOwn = t - 500))  // Familiar 自己刚点过：是它弄出来的
        assertFalse(Presence.userEvent("TYPE_VIEW_CLICKED", 7, t, lastOwn = 0))  // 后台屏上的事件
        assertFalse(Presence.userEvent("TYPE_VIEW_SCROLLED", 0, t, lastOwn = 0))  // 轮播图自己会滚
    }

    @Test fun idleWhenScreenOffLockedOrTwoMinutesUntouched() {
        assertFalse(Presence.idle(t, interactive = true, locked = false, lastUser = t - 30_000))
        assertTrue(Presence.idle(t, interactive = true, locked = false, lastUser = t - MainShare.IDLE_MS))
        assertTrue(Presence.idle(t, interactive = false, locked = false, lastUser = t))
        assertTrue(Presence.idle(t, interactive = true, locked = true, lastUser = t))
    }

    @Test fun consentIsTheButtonOrAPlainYes() {
        assertTrue(Presence.consented(MainShare.consentOptions.first()))
        assertFalse(Presence.consented("  "))
        assertTrue(Presence.consented("Yes"))
        assertFalse(Presence.consented("Later"))
        assertTrue(Presence.consented("可以"))
        assertTrue(Presence.consented("好的，现在做吧"))
        assertFalse(Presence.consented(MainShare.consentOptions.last()))
        assertFalse(Presence.consented("等一下"))
        assertFalse(Presence.consented("不行"))
        assertFalse(Presence.consented("待会再说"))
        // 反问不算同意（含「可以」「行」「现在」这些肯定词，但是在问对方）
        assertFalse(Presence.consented("我在用手机，可以吗？"))
        assertFalse(Presence.consented("现在行吗"))
        assertFalse(Presence.consented("ok?"))
        assertTrue(Presence.consented("行，现在做吧"))
        assertTrue(Presence.consented("OK"))
    }

    @Test fun consentIsInheritedOnlyWithinTheWindow() {
        val ttl = 30 * 60_000L
        val now = t + 10 * ttl
        assertTrue(Presence.inherits(now, now - 60_000, ttl))
        assertTrue(Presence.inherits(now, now - ttl + 1, ttl))
        assertFalse(Presence.inherits(now, now - ttl, ttl))
        assertFalse(Presence.inherits(now, 0, ttl))
        assertFalse(Presence.inherits(now, now - 60_000, 0))
        assertFalse(Presence.inherits(now, now + 5_000, ttl))
    }

    @Test fun onTheMainScreenYieldOnTouchOrLockAndResumeAfterTheUserStops() {
        assertFalse(Presence.mustYield(interactive = true, locked = false, lastUser = t - 10_000, since = t - 2_000))
        assertTrue(Presence.mustYield(interactive = true, locked = false, lastUser = t - 1_000, since = t - 2_000))  // Familiar 上一下之后他碰了
        assertTrue(Presence.mustYield(interactive = true, locked = true, lastUser = 0, since = t))
        assertFalse(Presence.canResume(t, interactive = true, locked = false, lastUser = t - 1_000))
        assertTrue(Presence.canResume(t, interactive = true, locked = false, lastUser = t - MainShare.QUIET_MS))
        assertFalse(Presence.canResume(t, interactive = true, locked = true, lastUser = 0))  // 还锁着
    }

    @Test fun aYieldedTouchIsNotYieldedForAgain() {
        val touch = t - 20_000
        assertTrue(Presence.mustYield(interactive = true, locked = false, lastUser = touch, since = Presence.since(lastOwn = t - 30_000, startedMs = t - 40_000, lastYield = 0)))
        assertFalse(Presence.mustYield(interactive = true, locked = false, lastUser = touch, since = Presence.since(lastOwn = t - 30_000, startedMs = t - 40_000, lastYield = t - 10_000)))
        assertTrue(Presence.mustYield(interactive = true, locked = false, lastUser = t - 5_000, since = Presence.since(lastOwn = t - 30_000, startedMs = t - 40_000, lastYield = t - 10_000)))
    }
}
