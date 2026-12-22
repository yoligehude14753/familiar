package dev.yoli.pam.hands

import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

private typealias HOutcome = HandoffJudge.Outcome

class HandoffWatchTest {
    private val captcha = listOf("请完成安全验证", "点击图中的汉字", "刷新", "确认", "12:30", "60")
    private val home = listOf("首页", "车票预订", "我的", "常用联系人", "订单")

    private fun tracker() = HandoffJudge.Tracker("com.x", "pam", 0)

    @Test fun `features keep text and drop clocks and long strings`() {
        val f = HandoffJudge.features(captcha + "a".repeat(31) + " " + "刷新")
        assertEquals(setOf("请完成安全验证", "点击图中的汉字", "刷新", "确认"), f)
    }

    @Test fun `page too thin to recognise is not judged but the other two still apply`() {
        val t = tracker()
        assertNull(t.feed(0, "com.x", listOf("好了", "返回")))
        assertFalse(t.captured)
        assertNull(t.feed(HandoffJudge.CAPTURE_MS, "com.x", captcha))
        assertFalse(t.captured)
        // 页面太薄没记到特征，但 expectedPkg 在前台待满 ARM_MS 后回 Familiar，照样算处理完
        assertNull(t.feed(HandoffJudge.ARM_MS + 1_000, "com.x", listOf("好了", "返回")))
        assertNull(t.feed(HandoffJudge.ARM_MS + 2_000, "pam", home))
        assertEquals(HOutcome.FAMILIAR_FRONT, t.feed(HandoffJudge.ARM_MS + 3_000, "pam", home))
    }

    @Test fun `features gone for several scans in a row counts as left`() {
        val t = tracker()
        assertNull(t.feed(0, "com.x", captcha))
        assertTrue(t.captured)
        repeat(HandoffJudge.CONFIRM_SCANS - 1) { assertNull(t.feed(1, "com.x", home)) }
        assertEquals(HOutcome.PAGE_LEFT, t.feed(2, "com.x", home))
    }

    @Test fun `page still there or a single blip is not left`() {
        val t = tracker()
        t.feed(0, "com.x", captcha)
        repeat(10) { assertNull(t.feed(1, "com.x", captcha)) }
        t.feed(2, "com.x", home); t.feed(3, "com.x", home)
        t.feed(4, "com.x", captcha)
        assertNull(t.feed(5, "com.x", home))
    }

    @Test fun `user going to another app or an unreadable screen is not left`() {
        val t = tracker()
        t.feed(0, "com.x", captcha)
        repeat(10) {
            assertNull(t.feed(1, "com.sms", home))
            assertNull(t.feed(1, "com.x", emptyList()))
            assertNull(t.feed(1, null, home))
        }
    }

    @Test fun `familiar in front twice after the user stayed on the page settles it and a single glance does not`() {
        val t = tracker()
        val s = HandoffJudge.ARM_MS
        t.feed(0, "com.x", captcha)
        assertNull(t.feed(s, "com.x", captcha))
        assertNull(t.feed(s + 1, "pam", home))
        assertNull(t.feed(s + 2, "com.x", captcha))
        assertNull(t.feed(s + 3, "pam", home))
        assertEquals(HOutcome.FAMILIAR_FRONT, t.feed(s + 4, "pam", home))
    }

    /** 回归（去处理跳转）：交接那一刻用户就在 Familiar（点通知 / 读任务卡 / 点「我来处理」），这不是处理完；以前连续两次读到 Familiar 就收回副屏、关屏，那一页没了 */
    @Test fun `familiar in front right after handoff is not done however long it stays`() {
        val t = tracker()
        t.feed(0, "com.x", captcha) // 刚挪到主屏的那一页
        for (i in 1..40) assertNull(t.feed(i * 1_000L, "pam", home)) // 用户读卡、点按钮，在 Familiar 里停很久
    }

    @Test fun `familiar first then page then familiar needs the page to be stayed on again`() {
        val t = tracker()
        t.feed(0, "pam", home)
        t.feed(2_000, "pam", home)
        t.feed(3_000, "com.x", captcha) // 点「我来处理」，那一页到了前台
        assertNull(t.feed(3_000 + 5_000, "pam", home)) // 只待了 5 秒就回 Familiar：还没处理
        assertNull(t.feed(3_000 + 6_000, "pam", home))
        assertNull(t.feed(3_000 + 7_000, "com.x", captcha))
        assertNull(t.feed(3_000 + 7_000 + HandoffJudge.ARM_MS, "com.x", captcha))
        assertNull(t.feed(3_000 + 7_000 + HandoffJudge.ARM_MS + 1, "pam", home))
        assertEquals(HOutcome.FAMILIAR_FRONT, t.feed(3_000 + 7_000 + HandoffJudge.ARM_MS + 2, "pam", home))
    }

    @Test fun `familiar in front is not taken as the handed page`() {
        val t = HandoffJudge.Tracker(null, "pam", 0)
        t.feed(0, "pam", captcha)
        assertFalse(t.captured)
    }

    @Test fun `times out at the limit when nothing else happened`() {
        val t = tracker()
        t.feed(0, "com.x", captcha)
        assertNull(t.feed(HandoffJudge.WATCH_MS - 1, "com.x", captcha))
        assertEquals(HOutcome.TIMEOUT, t.feed(HandoffJudge.WATCH_MS, "com.x", captcha))
    }

    @Test fun `page left right at the limit still counts as done rather than timeout`() {
        val t = tracker()
        t.feed(0, "com.x", captcha)
        repeat(HandoffJudge.CONFIRM_SCANS - 1) { t.feed(HandoffJudge.WATCH_MS, "com.x", home) }
        assertEquals(HOutcome.PAGE_LEFT, t.feed(HandoffJudge.WATCH_MS, "com.x", home))
    }

    @Test fun `app that is not the handed one is not recorded`() {
        val t = tracker()
        t.feed(0, "com.other", captcha)
        assertFalse(t.captured)
    }

    private class Clock {
        var now = 0L
        val pause: suspend (Long) -> Unit = { now += it }
    }

    @Test fun `after the task already ended the scan still finds the page left`() = runBlocking {
        val c = Clock()
        val r = HandoffJudge.await("com.x", "pam", { "com.x" to (if (c.now < 20_000) captcha else home) }, { c.now }, c.pause)
        assertEquals(HOutcome.PAGE_LEFT, r)
        assertTrue(c.now in 20_000..30_000)
    }

    @Test fun `user switching to familiar settles even though the page never changed`() = runBlocking {
        val c = Clock()
        val r = HandoffJudge.await("com.x", "pam", { if (c.now < 60_000) "com.x" to captcha else "pam" to home }, { c.now }, c.pause)
        assertEquals(HOutcome.FAMILIAR_FRONT, r)
    }

    @Test fun `never settling ends the scan at the ten minute limit`() = runBlocking {
        val c = Clock()
        assertEquals(HOutcome.TIMEOUT, HandoffJudge.await("com.x", "pam", { "com.x" to captcha }, { c.now }, c.pause))
        assertTrue(c.now in HandoffJudge.WATCH_MS..HandoffJudge.WATCH_MS + HandoffJudge.SCAN_MS)
    }

    @Test fun `read failures keep scanning without settling`() = runBlocking {
        val c = Clock()
        var n = 0
        val r = HandoffJudge.await(null, "pam", { if (n++ == 1) error("boom") else "com.x" to (if (n < 5) captcha else home) }, { c.now }, c.pause)
        assertEquals(HOutcome.PAGE_LEFT, r)
    }
}
