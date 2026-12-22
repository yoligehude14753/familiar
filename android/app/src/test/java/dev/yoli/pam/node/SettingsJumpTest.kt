package dev.yoli.pam.node

import dev.yoli.pam.node.SettingsJump.Act
import org.junit.Assert.assertEquals
import org.junit.Test

class SettingsJumpTest {
    @Test fun alreadyOnNeverJumpsWhateverElse() {
        assertEquals(Act.AlreadyOn, SettingsJump.decide(alreadyOn = true, canDoItself = false))
        assertEquals(Act.AlreadyOn, SettingsJump.decide(alreadyOn = true, canDoItself = true))
    }

    @Test fun doItselfBeforeSendingTheUserAnywhere() {
        assertEquals(Act.Direct, SettingsJump.decide(alreadyOn = false, canDoItself = true))
    }

    @Test fun jumpOnlyWhenOffAndCannotDoItself() {
        assertEquals(Act.Jump, SettingsJump.decide(alreadyOn = false, canDoItself = false))
    }

    // 权限页「手动」点一行：只会跳设置页的这几项，已经开着就不跳（PermissionsScreen.manual 的守卫用同一张表）
    @Test fun permissionsPageOnlySettingsJumpRowsAreGuarded() {
        assertEquals(setOf("background", "notifications_access", "usage_access", "accessibility"), dev.yoli.pam.ui.SETTINGS_JUMP_ITEMS)
        assertEquals(Act.AlreadyOn, SettingsJump.decide(alreadyOn = "accessibility" in dev.yoli.pam.ui.SETTINGS_JUMP_ITEMS, canDoItself = false))
        assertEquals(Act.Jump, SettingsJump.decide(alreadyOn = "autostart" in dev.yoli.pam.ui.SETTINGS_JUMP_ITEMS, canDoItself = false))
    }
}
