// 小窝手势判定（ui/den/Den）的纯 Kotlin 检查：轻点、点脸蛋、连点 3 下 / 6 下、来回摸、按住拎起、熟悉度增长、同一句不连着说、小窝开没开。
// 和 web/test/den.test.ts 是同一组用例。时钟、定时器、存储都注入，不依赖 Compose。
// 跑：cd android && ./gradlew testCnDebugUnitTest --tests 'dev.yoli.pam.DenTest'
package dev.yoli.pam

import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.ui.Modules
import dev.yoli.pam.ui.den.Bond
import dev.yoli.pam.ui.den.Den
import dev.yoli.pam.ui.den.Gesture
import dev.yoli.pam.ui.den.denOn
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class DenTest {
    private val lines = mapOf("tap" to listOf("t1", "t2"), "tapShy" to listOf("shy"), "tickle" to listOf("tk"), "pet" to listOf("pet"),
        "dizzy" to listOf("dz"), "lifted" to listOf("up"), "land" to listOf("land"), "heart" to listOf("♥"))

    private class Timer(val f: () -> Unit, val at: Double, var on: Boolean = true)
    private inner class Rig(bond0: Double = 0.5, rng: Double = 0.9) {
        var now = 0.0
        val timers = ArrayList<Timer>()
        val store = object : Bond { override var v = bond0 }
        val den = Den(store, { lines }, now = { now }, rng = { rng },
            setTimer = { ms, f -> Timer(f, now + ms / 1000.0).also { timers += it } }, clearTimer = { (it as? Timer)?.on = false }) {}
        /** 时钟走到 t 秒，到点的定时器按顺序触发 */
        fun go(t: Double) { for (h in timers.sortedBy { it.at }) if (h.on && h.at <= t) { now = h.at; h.on = false; h.f() }; now = t }
        fun tap(x: Double = 0.5, y: Double = 0.4): Gesture? { den.pointerDown(x, y); go(now + 0.05); return den.pointerUp() }
    }

    /** 熟悉度落盘次数：摸头每个触点都改值，不能每次都写盘，手指抬起才写一次 */
    private class CountingBond(var cur: Double = 0.5) : Bond { var flushes = 0; override var v: Double
        get() = cur
        set(x) { cur = x }
        override fun flush() { flushes++ } }

    @Test fun petFlushesOnlyWhenFingerLifts() {
        val b = CountingBond(); val timers = ArrayList<Pair<Double, () -> Unit>>()
        val den = Den(b, { lines }, now = { 0.0 }, rng = { 0.9 }, setTimer = { ms, f -> timers += (ms / 1000.0) to f; null }, clearTimer = {}) {}
        den.pointerDown(0.5, 0.5)
        for (i in 1..40) den.pointerMove(0.5 + (i % 2) * 0.1, 0.5)       // 来回摸 40 下
        assertEquals(0, b.flushes)
        assertTrue(b.cur > 0.5)
        assertEquals(Gesture.Pet, den.pointerUp())
        assertEquals(1, b.flushes)
    }

    @Test fun tapAndDisposeAlsoFlush() {
        val r = Rig()
        r.tap()
        val b = CountingBond(); val den = Den(b, { lines }, setTimer = { _, _ -> null }, clearTimer = {}) {}
        den.dispose()
        assertEquals(1, b.flushes)
        assertEquals(Gesture.Tap, r.tap())
    }

    @Test fun zones() {
        assertEquals("cheek", Den.zoneOf(0.35, 0.40)); assertEquals("cheek", Den.zoneOf(0.65, 0.40))
        assertEquals("face", Den.zoneOf(0.5, 0.45)); assertEquals("face", Den.zoneOf(0.5, 0.66))
    }

    @Test fun tapSaysALineAndNeverRepeats() {
        val r = Rig()
        assertEquals(Gesture.Tap, r.tap())
        assertNull(r.den.out.face)                                        // 轻点不换脸
        val first = r.den.out.line!!
        assertTrue(first in lines.getValue("tap"))
        assertEquals(0.503, r.store.v, 1e-9)                              // 熟悉度涨一点
        r.go(r.now + 5)
        r.tap()
        assertNotEquals(first, r.den.out.line)
        assertEquals(2, r.den.out.lineN)
    }

    @Test fun shyWhenNotClose() {
        val shy = Rig(0.1, 0.1); shy.tap()
        assertEquals("shy", shy.den.out.line)
        val bold = Rig(0.1, 0.9); bold.tap()
        assertTrue(bold.den.out.line in lines.getValue("tap"))
    }

    @Test fun cheekTickles() {
        val r = Rig()
        r.tap(0.35, 0.40)
        assertEquals("playful", r.den.out.face); assertEquals("tk", r.den.out.line)
        r.go(r.now + 1)
        assertNull(r.den.out.face)                                        // 0.9 秒后换回
    }

    @Test fun threeTapsHappySixSurprised() {
        val r = Rig()
        r.tap(); r.tap()
        assertNull(r.den.out.face)
        r.tap()
        assertEquals("happy", r.den.out.face); assertEquals("♥", r.den.out.line)
        assertTrue(r.store.v > 0.515)
        r.tap(); r.tap(); r.tap()
        assertEquals("surprised", r.den.out.face); assertEquals("dz", r.den.out.line)
        r.go(r.now + 2.0)
        assertEquals("surprised", r.den.out.face)
        r.go(r.now + 0.5)
        assertNull(r.den.out.face)
        r.go(r.now + 4)
        r.tap()
        assertNull(r.den.out.face)                                        // 隔久了重新从第 1 下数
    }

    @Test fun strokeIsPetting() {
        val r = Rig()
        r.den.pointerDown(0.3, 0.3); r.den.pointerMove(0.5, 0.3)
        assertEquals("happy", r.den.out.face); assertEquals("pet", r.den.out.line)
        val b0 = r.store.v
        r.den.pointerMove(0.3, 0.3); r.den.pointerMove(0.5, 0.3)
        assertTrue(r.store.v > b0)                                        // 熟悉度随摸的距离涨
        assertEquals(Gesture.Pet, r.den.pointerUp())                      // 松手不算点击
        r.go(r.now + 3.9)
        assertEquals("happy", r.den.out.face)                             // 松手后再留 4 秒
        r.go(r.now + 0.2)
        assertNull(r.den.out.face)
    }

    @Test fun holdStillLifts() {
        val r = Rig()
        r.den.pointerDown(0.5, 0.5)
        r.go(0.34)
        assertNull(r.den.out.face)
        r.go(0.36)
        assertEquals("surprised", r.den.out.face); assertEquals("up", r.den.out.line)
        r.den.pointerMove(0.6, 0.3)
        assertEquals(0.1f, r.den.out.liftX, 1e-6f); assertEquals(-0.2f, r.den.out.liftY, 1e-6f)   // 跟着手指走
        r.den.pointerMove(2.0, -2.0)
        assertEquals(0.25f, r.den.out.liftX, 0f); assertEquals(-0.33f, r.den.out.liftY, 0f)      // 有边界
        assertEquals(Gesture.Lift, r.den.pointerUp())
        assertEquals(0f, r.den.out.liftX, 0f); assertEquals(0f, r.den.out.liftY, 0f)
        assertNull(r.den.out.face); assertEquals("land", r.den.out.line)
    }

    @Test fun pettingNeverBecomesLiftAndLongPressIsNotATap() {
        val a = Rig()
        a.den.pointerDown(0.3, 0.3); a.den.pointerMove(0.5, 0.3)
        a.go(0.5)
        assertEquals("happy", a.den.out.face)
        val b = Rig()
        b.den.pointerDown(0.5, 0.5); b.den.pointerMove(0.56, 0.5)        // 挪了一点：不算不动，也还没到摸
        b.go(0.5)
        assertNull(b.den.pointerUp())
        assertNull(b.den.out.line)
    }

    @Test fun bondLevels() =
        assertEquals(listOf("new", "new", "friend", "friend", "close", "close"), listOf(0.0, 0.29, 0.3, 0.69, 0.7, 1.0).map(Den::bondLevel))

    // 小窝默认关：表还不知道、旧 Core 的表里没有这一项都当关着；只有这一项确实开着才出现
    @Test fun denOnlyWhenModuleIsOn() {
        assertFalse(denOn(Modules()))
        assertFalse(denOn(Modules.parse(jsonOf("soul" to jsonOf("enabled" to true)))!!))
        assertFalse(denOn(Modules.parse(jsonOf("pupu_avatar" to jsonOf("enabled" to false)))!!))
        assertTrue(denOn(Modules.parse(jsonOf("pupu_avatar" to jsonOf("enabled" to true)))!!))
    }
}
