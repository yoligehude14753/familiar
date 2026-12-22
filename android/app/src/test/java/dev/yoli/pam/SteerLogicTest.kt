// 插入 / 排队 / 给任务补话（M52；CONTRACT chat.steer.updated、chat.queue.list 的 delivery、reply.prefs）：状态到字、排队行的标记、默认方式的归一。
package dev.yoli.pam

import dev.yoli.pam.net.Uploads
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.ui.QueueLogic
import dev.yoli.pam.ui.ReplyPrefs
import dev.yoli.pam.ui.SteerInfo
import dev.yoli.pam.ui.SteerLogic
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class SteerLogicTest {
    @Test fun parseReadsTargetKindAndState() {
        assertEquals(SteerInfo("phone", "delivered"), SteerLogic.parse(jsonOf("target" to jsonOf("kind" to "phone", "id" to "r1"), "state" to "delivered")))
        assertEquals(SteerInfo(null, "rejected"), SteerLogic.parse(jsonOf("state" to "rejected")))
        assertNull(SteerLogic.parse(null))
        assertNull(SteerLogic.parse(jsonOf("target" to jsonOf("kind" to "turn"))))
    }

    @Test fun turnAndTaskUseDifferentWords() {
        assertEquals(R.string.steer_turn_queued, SteerLogic.note(SteerInfo("turn", "queued")))
        assertEquals(R.string.steer_task_queued, SteerLogic.note(SteerInfo("phone", "queued")))
        assertEquals(R.string.steer_task_delivered, SteerLogic.note(SteerInfo("browser", "delivered")))
        assertEquals(R.string.steer_turn_delivered, SteerLogic.note(SteerInfo("turn", "delivered")))
        assertEquals(R.string.steer_turn_next, SteerLogic.note(SteerInfo("turn", "queued_for_next_turn")))
        assertEquals(R.string.steer_task_cancelled, SteerLogic.note(SteerInfo("phone", "cancelled")))
        assertEquals(R.string.steer_turn_rejected, SteerLogic.note(SteerInfo(null, "rejected")))
        assertNull(SteerLogic.note(SteerInfo("turn", "something_new")))
        assertNull(SteerLogic.note(null))
    }

    @Test fun modeLabels() {
        assertEquals(R.string.q_mode_steer, SteerLogic.modeLabel("steer"))
        assertEquals(R.string.q_mode_queue, SteerLogic.modeLabel("queue"))
        assertEquals(R.string.q_mode_queue, SteerLogic.modeLabel("whatever"))
    }

    @Test fun replyPrefsNormalize() {
        ReplyPrefs.set("steer"); assertEquals("steer", ReplyPrefs.busySend.value)
        ReplyPrefs.set(null); assertEquals("queue", ReplyPrefs.busySend.value)
        ReplyPrefs.set("junk"); assertEquals("queue", ReplyPrefs.busySend.value)
    }

    @Test fun queueListMarksSteerDelivery() {
        val items = listOf(jsonOf("message_id" to "a", "text" to "一", "delivery" to "steer"), jsonOf("message_id" to "b", "text" to "二", "delivery" to "queue"), jsonOf("message_id" to "c", "text" to "三"))
        val q = QueueLogic.parse(items) { emptyList<Uploads.Attachment>() }
        assertTrue(q[0].steer); assertFalse(q[1].steer); assertFalse(q[2].steer)
    }
}
