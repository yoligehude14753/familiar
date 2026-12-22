package dev.yoli.pam.hands.shell

import dev.yoli.pam.SystemGrantPolicy
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/** 退出登录时只把「Familiar 自己打开的」无线调试写回关着（install-uninstall.md §3.4）。除 officialEditionNeverWritesTheSwitchOn 外都按日常版行为测。 */
class WirelessDebuggingRestoreTest {

    @Before fun useDailyGrantPolicy() { SystemGrantPolicy.userOnlySystemGrants = false }

    @After fun restoreBuiltGrantPolicy() { SystemGrantPolicy.resetForTest() }

    @Test
    fun officialEditionNeverWritesTheSwitchOn() {
        SystemGrantPolicy.userOnlySystemGrants = true
        val sw = Fake(on = false)
        val mark = Mark()
        assertFalse(restore(sw, mark).turnOn())
        assertTrue(sw.writes.isEmpty())
        assertFalse(mark.byFamiliar)
    }

    private class Fake(var on: Boolean?) {
        var refuse = false
        var throws = false
        val writes = mutableListOf<Boolean>()

        fun read(): Boolean? = on

        fun write(v: Boolean): Boolean {
            writes += v
            if (throws) throw SecurityException("denied")
            if (refuse) return false
            on = v
            return true
        }
    }

    private class Mark : WirelessDebuggingRestore.Marker {
        override var byFamiliar = false
    }

    private fun restore(sw: Fake, mark: Mark = Mark()) = WirelessDebuggingRestore(sw::read, sw::write, mark)

    @Test
    fun turnsOffWhatFamiliarTurnedOn() {
        val sw = Fake(on = false)
        val mark = Mark()
        val r = restore(sw, mark)
        assertTrue(r.turnOn())
        assertTrue(mark.byFamiliar)
        assertEquals(RestoreResult.TurnedOff, r.restore())
        assertEquals(false, sw.on)
        assertFalse(mark.byFamiliar)
        assertEquals(listOf(true, false), sw.writes)
    }

    @Test
    fun neverTurnsOffWhatTheUserTurnedOn() {
        val sw = Fake(on = true)
        val mark = Mark()
        val r = restore(sw, mark)
        assertTrue(r.turnOn())
        assertFalse(mark.byFamiliar)
        assertEquals(RestoreResult.NotOurs, r.restore())
        assertEquals(true, sw.on)
        assertEquals(listOf(true), sw.writes)
    }

    @Test
    fun settingNeverWrittenCountsAsOff() {
        val sw = Fake(on = null)
        val mark = Mark()
        val r = restore(sw, mark)
        assertTrue(r.turnOn())
        assertTrue(mark.byFamiliar)
        assertEquals(RestoreResult.TurnedOff, r.restore())
    }

    @Test
    fun aRefusedWriteLeavesNoMark() {
        val sw = Fake(on = false).apply { refuse = true }
        val mark = Mark()
        val r = restore(sw, mark)
        assertFalse(r.turnOn())
        assertFalse(mark.byFamiliar)
        // 之后用户自己打开了：没有记号，退出登录不会去关
        sw.refuse = false
        sw.on = true
        assertEquals(RestoreResult.NotOurs, r.restore())
        assertEquals(true, sw.on)

        val thrower = Fake(on = false).apply { throws = true }
        assertFalse(restore(thrower, mark).turnOn())
        assertFalse(mark.byFamiliar)
    }

    @Test
    fun markSurvivesASecondTurnOnWhileItIsStillOn() {
        val sw = Fake(on = false)
        val mark = Mark()
        val r = restore(sw, mark)
        r.turnOn()
        // 系统没把它关掉，Familiar 再写一次（开关此刻已是开）：记号不能被冲掉，否则退出登录关不回去
        r.turnOn()
        assertTrue(mark.byFamiliar)
        assertEquals(RestoreResult.TurnedOff, r.restore())
    }

    @Test
    fun alreadyOffJustClearsTheMark() {
        val sw = Fake(on = false)
        val mark = Mark()
        val r = restore(sw, mark)
        r.turnOn()
        sw.on = false // 换了 Wi-Fi、系统自己关了
        assertEquals(RestoreResult.AlreadyOff, r.restore())
        assertFalse(mark.byFamiliar)
        assertEquals(listOf(true), sw.writes)
    }

    @Test
    fun withoutPermissionTheMarkStaysForNextTime() {
        val sw = Fake(on = false)
        val mark = Mark()
        val r = restore(sw, mark)
        r.turnOn()
        sw.refuse = true
        assertEquals(RestoreResult.Refused, r.restore())
        assertTrue(mark.byFamiliar)
        assertEquals(true, sw.on)
        sw.refuse = false
        assertEquals(RestoreResult.TurnedOff, r.restore())
        assertFalse(mark.byFamiliar)
    }

    @Test
    fun nothingToDoWhenFamiliarNeverTurnedItOn() {
        val sw = Fake(on = false)
        val r = restore(sw)
        assertEquals(RestoreResult.NotOurs, r.restore())
        assertTrue(sw.writes.isEmpty())
    }
}
