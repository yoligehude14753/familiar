// R-A17：系统分享填进输入框后直接点发送。分享把 App 拉回前台时正在重连，那几秒点发送以前什么都不做；
// 现在没连上 → 等连上自动发（有提示），附件没传完 / 失败 → 提示原因；判断与 Uploads.canSend 一致。
package dev.yoli.pam

import dev.yoli.pam.net.Uploads
import dev.yoli.pam.net.Uploads.Status
import dev.yoli.pam.ui.SendGate
import dev.yoli.pam.ui.SendGate.Verdict
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ShareSendGateTest {
    private val shared = "把我拼多多上能领的好评返现都领了"

    @Test fun sharedTextSendsWhenConnected() {
        assertEquals(Verdict.Send, SendGate.verdict(online = true, turnActive = false, text = shared, statuses = emptyList()))
    }

    @Test fun sharedTextWhileReconnectingWaitsInsteadOfDropping() {
        // 回前台重连中（online = false）：不是 Empty / 静默忽略，而是 Offline → 提示并连上后自动发
        assertEquals(Verdict.Offline, SendGate.verdict(online = false, turnActive = false, text = shared, statuses = emptyList()))
        assertEquals(Verdict.Offline, SendGate.verdict(online = false, turnActive = false, text = "", statuses = listOf(Status.Done)))
    }

    @Test fun resumesOnlyInSameChatWithText() {
        assertTrue(SendGate.resumeAfterOnline("main", "main", shared, emptyList()))
        assertTrue(SendGate.resumeAfterOnline("main", "main", "", listOf(Status.Done)))
        assertFalse(SendGate.resumeAfterOnline("main", "sess_2", shared, emptyList())) // 等的时候切了会话：不往别的会话发
        assertFalse(SendGate.resumeAfterOnline("main", "main", "  ", emptyList()))       // 等的时候把字删了：不发
    }

    @Test fun pendingOrFailedAttachmentsExplainWhy() {
        assertEquals(Verdict.Uploading, SendGate.verdict(true, false, shared, listOf(Status.Uploading)))
        assertEquals(Verdict.Uploading, SendGate.verdict(false, false, shared, listOf(Status.Waiting)))
        assertEquals(Verdict.Uploading, SendGate.verdict(true, false, "", listOf(Status.Preparing)))
        assertEquals(Verdict.UploadFailed, SendGate.verdict(true, false, shared, listOf(Status.Done, Status.Error)))
    }

    @Test fun emptyStaysQuietBusyQueues() {
        assertEquals(Verdict.Empty, SendGate.verdict(true, false, "  ", emptyList()))
        assertEquals(Verdict.Empty, SendGate.verdict(false, false, "", emptyList()))
        assertEquals(Verdict.Send, SendGate.verdict(true, true, shared, emptyList()))   // 回复中照发：进排队列表（T-019），不再静默吞掉
        assertEquals(Verdict.Send, SendGate.verdict(true, true, "/stop", emptyList()))  // 回复中的斜杠命令照发
        assertEquals(Verdict.Empty, SendGate.verdict(true, true, "", emptyList()))
    }

    @Test fun sendVerdictMatchesCanSend() {
        val texts = listOf("", " ", shared, "/usage on")
        val sets = listOf(emptyList(), listOf(Status.Done), listOf(Status.Error), listOf(Status.Uploading), listOf(Status.Done, Status.Waiting), listOf(Status.Preparing))
        for (online in listOf(true, false)) for (t in texts) for (s in sets)
            assertEquals("online=$online text='$t' statuses=$s", Uploads.canSend(online, t, s), SendGate.verdict(online, false, t, s) == Verdict.Send)
    }
}
