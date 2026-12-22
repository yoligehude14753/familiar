// 小米 / HyperOS 识别与「后台弹出界面」appop 取值（node/MiuiPerms.kt）。
package dev.yoli.pam.node

import android.app.AppOpsManager
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class MiuiPermsTest {
    @Test fun recognisesXiaomiFamilyByMakerBrandOrRomProps() {
        assertTrue(MiuiPerms.isMiui("Xiaomi", "Redmi", null, null))
        assertTrue(MiuiPerms.isMiui("unknown", "POCO", null, null))
        assertTrue(MiuiPerms.isMiui("", "", "V140", null)) // MIUI 版本号
        assertTrue(MiuiPerms.isMiui("", "", "", "OS2.0.1")) // HyperOS 版本号
        assertFalse(MiuiPerms.isMiui("Google", "google", null, ""))
        assertFalse(MiuiPerms.isMiui("samsung", "samsung", "", null))
    }

    @Test fun popupAllowedOnlyWhenOpIsAllowed() {
        assertEquals(true, MiuiPerms.allowed(AppOpsManager.MODE_ALLOWED))
        assertEquals(false, MiuiPerms.allowed(AppOpsManager.MODE_IGNORED)) // 小米默认：拒绝
        assertEquals(false, MiuiPerms.allowed(AppOpsManager.MODE_ERRORED))
        assertNull(MiuiPerms.allowed(null)) // 读不到（不是小米 / 接口变了）
    }

    @Test fun permEditorIsTheMiuiActionWithFallbackClasses() {
        assertEquals("miui.intent.action.APP_PERM_EDITOR", MiuiPerms.ACTION_PERM_EDITOR)
        assertEquals("com.miui.securitycenter", MiuiPerms.SECURITY_CENTER)
        assertEquals("com.miui.permcenter.permissions.PermissionsEditorActivity", MiuiPerms.PERM_EDITORS.first())
    }

    @Test fun lockscreenOpIsMiui10020() {
        assertEquals(10020, MiuiPerms.OP_LOCKSCREEN)
        assertEquals(10021, MiuiPerms.OP_BACKGROUND_START_ACTIVITY)
    }
}
