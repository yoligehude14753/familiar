package dev.yoli.pam.accessibility

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class A11yGrantTest {
    private val me = "dev.yoli.pam/dev.yoli.pam.accessibility.PamAccessibilityService"
    private val mika = "com.wangzan101.mika/com.wangzan101.mika.a11y.MikaAccessibilityService"

    @Test fun emptyOrNullBecomesJustFamiliar() {
        assertEquals(me, A11yGrant.withService(null, me))
        assertEquals(me, A11yGrant.withService("", me))
        assertEquals(me, A11yGrant.withService("null", me))
    }

    @Test fun keepsOtherServicesAndAppends() {
        assertEquals("$mika:$me", A11yGrant.withService(mika, me))
        assertEquals("$mika:$me", A11yGrant.withService(" $mika ::", me))
    }

    @Test fun alreadyListedInFullOrShortFormIsUnchanged() {
        assertEquals("$mika:$me", A11yGrant.withService("$mika:$me", me))
        val short = "dev.yoli.pam/.accessibility.PamAccessibilityService"
        assertEquals("$short:$mika", A11yGrant.withService("$short:$mika", me))
    }

    @Test fun globalPackageIsItsOwnEntry() {
        val global = "dev.yoli.pam.global/dev.yoli.pam.accessibility.PamAccessibilityService"
        assertEquals("$me:$global", A11yGrant.withService(me, global))
    }

    @Test fun restoreOnlyWhenRevokedNotDeclinedAndAllowed() {
        assertTrue(A11yGrant.shouldRestore(everGranted = true, listed = false, declined = false, canWrite = true))
        assertFalse(A11yGrant.shouldRestore(everGranted = true, listed = false, declined = false, canWrite = false))
        assertFalse(A11yGrant.shouldRestore(everGranted = true, listed = false, declined = true, canWrite = true))
        assertFalse(A11yGrant.shouldRestore(everGranted = true, listed = true, declined = false, canWrite = true))
        assertFalse(A11yGrant.shouldRestore(everGranted = false, listed = false, declined = false, canWrite = true))
    }

    @Test fun shortcutTargetsDropOnlyFamiliar() {
        // bugs-0.3.9.2 P5：accessibility_button_targets 里有 Familiar 时屏幕边上常驻半截 Familiar 图标
        assertEquals("", A11yGrant.withoutService(me, "dev.yoli.pam"))
        assertEquals(mika, A11yGrant.withoutService("$mika:$me", "dev.yoli.pam"))
        assertEquals(mika, A11yGrant.withoutService("dev.yoli.pam/.accessibility.PamAccessibilityService:$mika", "dev.yoli.pam"))
        assertEquals("", A11yGrant.withoutService("null", "dev.yoli.pam"))
        assertEquals("", A11yGrant.withoutService(null, "dev.yoli.pam"))
        // global 包只摘自己的
        assertEquals(me, A11yGrant.withoutService("$me:dev.yoli.pam.global/dev.yoli.pam.accessibility.PamAccessibilityService", "dev.yoli.pam.global"))
        assertTrue("accessibility_button_targets" in A11yGrant.SHORTCUT_KEYS)
    }
}
