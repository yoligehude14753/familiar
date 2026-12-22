package dev.yoli.pam.hands

import dev.yoli.pam.hands.mika.WindowScope
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class WindowScopeTest {
    @Test fun statusBarAndNotificationWindowsAreNotContent() {
        assertFalse(WindowScope.isContent("com.android.systemui", false))
        assertFalse(WindowScope.isContent("com.android.keyguard", false))
        assertFalse(WindowScope.isContent("com.miui.systemui", false))
        assertFalse(WindowScope.isContent("miui.systemui.plugin", false))
        assertFalse(WindowScope.isContent("com.vendor.systemui", false))
    }

    @Test fun theOperatedAppAndItsPopupsAreContent() {
        assertTrue(WindowScope.isContent("com.MobileTicket", true))
        assertTrue(WindowScope.isContent("com.MobileTicket", false))
        assertTrue(WindowScope.isContent("com.android.permissioncontroller", true))
        assertTrue(WindowScope.isContent(null, true))
    }

    @Test fun systemUiOwnActivityStaysContent() {
        assertTrue(WindowScope.isContent("com.android.systemui", true))
    }
}
