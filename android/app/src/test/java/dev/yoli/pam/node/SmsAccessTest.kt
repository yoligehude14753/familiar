// 短信读得全不全（A14）：小米「通知类短信」没给 → 不算完成；读不到开关时按可见比例判断；读取范围指纹变了 → 回填重来。
package dev.yoli.pam.node

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Test

class SmsAccessTest {
    @Test fun hiddenNotificationSmsIsPartial() {
        assertEquals(SmsAccess.PARTIAL_HIDDEN, SmsAccess.partialReason(miui = true, allowed = false, visible = 1, span = 500))
        assertNull(SmsAccess.partialReason(miui = true, allowed = true, visible = 1, span = 500)) // 开了：读到多少算多少（用户自己删过的）
    }

    @Test fun sparseRowsOnUnreadableMiuiIsPartial() {
        // 0.3.9.1 实测：系统里几百条，只读到 1 条
        assertEquals(SmsAccess.PARTIAL_SPARSE, SmsAccess.partialReason(miui = true, allowed = null, visible = 1, span = 480))
        assertNull(SmsAccess.partialReason(miui = true, allowed = null, visible = 300, span = 480))
        assertNull(SmsAccess.partialReason(miui = true, allowed = null, visible = 3, span = 50)) // 短信本来就少：不判
    }

    /** T-346：查短信的结果也标没读全，不让助理说「没有快递短信」 */
    @Test fun searchResultSaysNotReadInFull() {
        assertNull(SmsAccess.searchNote(null))
        val hidden = SmsAccess.searchNote(SmsAccess.PARTIAL_HIDDEN)!!
        assert(hidden.startsWith("没读全") && hidden.contains("通知类短信") && hidden.contains("不要说没有"))
        val sparse = SmsAccess.searchNote(SmsAccess.PARTIAL_SPARSE)!!
        assert(sparse.startsWith("可能没读全") && sparse.contains("不要说没有"))
    }

    @Test fun nonMiuiIsNeverPartial() {
        assertNull(SmsAccess.partialReason(miui = false, allowed = null, visible = 1, span = 10_000))
    }

    @Test fun fingerprintChangesWhenAccessChanges() {
        val before = SmsAccess.fingerprint(granted = true, miui = true, allowed = false, visible = 1, span = 480)
        val after = SmsAccess.fingerprint(granted = true, miui = true, allowed = true, visible = 470, span = 480)
        assertNotEquals(before, after)
        assertNotEquals(SmsAccess.fingerprint(false, false, null, 0, 0), SmsAccess.fingerprint(true, false, null, 0, 0))
    }

    @Test fun fingerprintIgnoresRowCountWhenSwitchIsKnown() {
        // 能读到开关状态 / 不是小米：新收短信不该让指纹变（否则每来一条就重跑回填）
        assertEquals(SmsAccess.fingerprint(true, true, true, 100, 200), SmsAccess.fingerprint(true, true, true, 180, 200))
        assertEquals(SmsAccess.fingerprint(true, false, null, 100, 200), SmsAccess.fingerprint(true, false, null, 190, 200))
    }

    @Test fun fingerprintUsesRatioWhenSwitchUnreadable() {
        val few = SmsAccess.fingerprint(true, true, null, 1, 480)
        val most = SmsAccess.fingerprint(true, true, null, 460, 480)
        assertNotEquals(few, most)
        assertEquals(few, SmsAccess.fingerprint(true, true, null, 2, 480))
    }
}
