// 权限变化不等回前台（A16）：第一次只记快照；之后有项变了（含新增、消失）才报。
package dev.yoli.pam.service

import org.junit.Assert.assertEquals
import org.junit.Test

class PermWatchTest {
    @Test fun firstSnapshotIsNotAChange() {
        assertEquals(emptyList<String>(), PermWatch.diff(null, mapOf("sms" to "granted")))
    }

    @Test fun reportsChangedKeys() {
        val a = mapOf("sms" to "granted", "notifications_access" to "denied", "miui_notif_sms" to "false")
        assertEquals(emptyList<String>(), PermWatch.diff(a, a))
        val b = a + mapOf("notifications_access" to "granted", "miui_notif_sms" to "true")
        assertEquals(listOf("miui_notif_sms", "notifications_access"), PermWatch.diff(a, b))
        assertEquals(listOf("health"), PermWatch.diff(a, a + ("health" to "granted")))
        assertEquals(listOf("sms"), PermWatch.diff(a, a - "sms"))
    }
}
