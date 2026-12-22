// 续传 PUT 回 409（偏移对不上）：Core 给了新偏移才算对齐；没给或给的就是刚才那个，要计失败、超限放弃，不能原地无限重发。
package dev.yoli.pam.net

import org.junit.Assert.assertEquals
import org.junit.Assert.fail
import org.junit.Test

class UploadConflictTest {
    @Test fun realOffsetFromCoreAlignsWithoutCountingFailure() {
        assertEquals(8L to 2, Uploads.alignAfterConflict(start = 16, reported = 8, fails = 2))
    }

    @Test fun noOffsetOrSameOffsetCountsAsFailureAndEventuallyGivesUp() {
        assertEquals(16L to 1, Uploads.alignAfterConflict(16, null, 0))
        assertEquals(16L to 4, Uploads.alignAfterConflict(16, 16, 3))
        var fails = 0
        try {
            repeat(20) { fails = Uploads.alignAfterConflict(16, null, fails).second }
            fail("连续没有进展应当放弃")
        } catch (e: IllegalStateException) { assertEquals(6, fails) }
    }
}
