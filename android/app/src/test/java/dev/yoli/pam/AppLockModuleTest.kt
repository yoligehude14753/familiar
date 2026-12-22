package dev.yoli.pam

import dev.yoli.pam.ui.Modules
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** 应用锁和「应用锁」模块：模块关掉只是不能再打开，已开着的锁照常生效、设置行还在（进去解锁后自己关，别的设备解除不了）；T-367：何时锁的规则 */
class AppLockModuleTest {
    private fun table(on: Boolean) = Modules.parse(buildJsonObject { put("app_lock", buildJsonObject { put("enabled", JsonPrimitive(on)) }) })!!

    @Test fun moduleOffOnlyBlocksTurningOn() {
        assertFalse(AppLock.canTurnOn(table(false)))
        assertTrue(AppLock.canTurnOn(table(true)))
        assertTrue(AppLock.canTurnOn(Modules())) // 模块表还不知道：照常能开
    }

    @Test fun lockedDeviceKeepsItsSettingsRow() {
        assertTrue(AppLock.rowShown(configured = true, modules = table(false)))  // 锁开着：模块关了也要能进去关
        assertFalse(AppLock.rowShown(configured = false, modules = table(false)))
        assertTrue(AppLock.rowShown(configured = false, modules = table(true)))
    }

    @Test fun lockTiming() {
        assertEquals(null, LockRules.leave(enabled = false, locked = false, afterMs = 0L))
        assertEquals(null, LockRules.leave(enabled = true, locked = true, afterMs = 0L))
        assertEquals(true, LockRules.leave(enabled = true, locked = false, afterMs = 0L)) // 「立即」：离开当场锁
        assertEquals(false, LockRules.leave(enabled = true, locked = false, afterMs = 60_000L))
        assertFalse(LockRules.comeBack(leftAt = 1_000L, now = 60_999L, afterMs = 60_000L))
        assertTrue(LockRules.comeBack(leftAt = 1_000L, now = 61_000L, afterMs = 60_000L))
    }
}
