// 删排着的话（QueueLogic.coreIdToDelete）：本端没收到 ack 的那条 Core 可能已排上，要按 client_message_id 通知 Core 删。
package dev.yoli.pam.ui

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class QueueDeleteTest {
    @Test fun localUnackedRowIsDeletedByItsClientMessageId() {
        assertEquals("cm_abc12345", QueueLogic.coreIdToDelete(QueuedMsg("local3", "hi", local = true, error = "x", cmid = "cm_abc12345")))
    }

    @Test fun ackedRowUsesCoreIdAndNeverSentRowNeedsNoCoreCall() {
        assertEquals("msg_9", QueueLogic.coreIdToDelete(QueuedMsg("msg_9", "hi", cmid = "cm_abc12345")))
        assertNull(QueueLogic.coreIdToDelete(QueuedMsg("local4", "hi", local = true)))
    }
}
