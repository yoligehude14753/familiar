// 归档等于先停（T-154）：session.archive 回包里还有事在做时先确认件数；归档后撤掉这条会话的通知。
package dev.yoli.pam

import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.ui.archiveNeedsConfirm
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ArchiveConfirmTest {
    @Test fun busyAsksWithCount() {
        assertEquals(3, archiveNeedsConfirm(jsonOf("archived" to false, "needs_confirm" to "busy", "busy_count" to 3)))
        assertEquals(1, archiveNeedsConfirm(jsonOf("archived" to false, "needs_confirm" to "busy")))
    }

    @Test fun archivedNeedsNoConfirm() {
        assertNull(archiveNeedsConfirm(jsonOf("archived" to true, "stopped" to 2)))
        assertNull(archiveNeedsConfirm(jsonOf()))
    }

    @Test fun archivedClearsSessionNotifications() {
        assertTrue("archived" in SESSION_CLEARS && "deleted" in SESSION_CLEARS && "seen" in SESSION_CLEARS)
    }
}
