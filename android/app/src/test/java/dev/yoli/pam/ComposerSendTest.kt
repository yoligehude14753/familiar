// 输入框发送规则（qa-chat）：传失败的附件不静默丢、有失败项不能发；引用已删除的消息时不带 reply_to。
package dev.yoli.pam

import dev.yoli.pam.net.Uploads
import dev.yoli.pam.net.Uploads.Status
import dev.yoli.pam.proto.Frame
import dev.yoli.pam.proto.FrameCodec
import dev.yoli.pam.ui.ChatLogic
import dev.yoli.pam.ui.MsgQuote
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ComposerSendTest {
    private data class D(val id: String, val status: Status, val att: Uploads.Attachment?)
    private fun att(id: String) = Uploads.Attachment(id, "$id.png", "image/png", 1, "image", "/v1/files/$id")

    @Test fun takeKeepsFailedAndPending() {
        val list = listOf(D("a", Status.Done, att("f1")), D("b", Status.Error, null), D("c", Status.Done, att("f2")), D("d", Status.Uploading, null))
        val (out, left) = Uploads.splitSent(list, { it.status }, { it.att })
        assertEquals(listOf("f1", "f2"), out.map { it.fileId })
        assertEquals(listOf("b", "d"), left.map { it.id })
    }

    @Test fun chunkDigestIsLowercaseHexLikeCore() {
        val d = java.security.MessageDigest.getInstance("SHA-256").digest(byteArrayOf(0, 1, 2, 3))
        assertEquals("054edec1d0211f624fed0cbca9d4f9400b0e491c43742af2c5b0abebf0c990d8", Uploads.hex(d))
    }

    @Test fun takeAllDoneLeavesNothing() {
        val (out, left) = Uploads.splitSent(listOf(D("a", Status.Done, att("f1"))), { it.status }, { it.att })
        assertEquals(1, out.size)
        assertTrue(left.isEmpty())
    }

    @Test fun canSendBlockedByFailedAttachment() {
        assertFalse(Uploads.canSend(true, "hi", listOf(Status.Done, Status.Error)))
        assertFalse(Uploads.canSend(true, "hi", listOf(Status.Error)))
        assertTrue(Uploads.canSend(true, "hi", listOf(Status.Done)))
        assertTrue(Uploads.canSend(true, "", listOf(Status.Done)))
        assertTrue(Uploads.canSend(true, "hi", emptyList()))
        assertFalse(Uploads.canSend(true, " ", emptyList()))
        assertFalse(Uploads.canSend(true, "hi", listOf(Status.Uploading)))
        assertFalse(Uploads.canSend(true, "hi", listOf(Status.Waiting)))
        assertFalse(Uploads.canSend(true, "hi", listOf(Status.Preparing)))
        assertFalse(Uploads.canSend(false, "hi", emptyList()))
    }

    @Test fun replyToSkipsDeletedQuote() {
        assertNull(ChatLogic.replyTo(null))
        assertEquals("m1", ChatLogic.replyTo(MsgQuote("m1", "user", "x")))
        assertEquals("p1", ChatLogic.replyTo(MsgQuote("m1", "assistant", "x", presentationId = "p1")))
        assertNull(ChatLogic.replyTo(MsgQuote("m1", null, "", deleted = true)))
        assertNull(ChatLogic.replyTo(MsgQuote("m1", "user", "x"), setOf("m1")))
        assertNull(ChatLogic.replyTo(MsgQuote("m1", "assistant", "x", presentationId = "p1"), setOf("m1")))
        assertEquals("m2", ChatLogic.replyTo(MsgQuote("m2", "user", "x"), setOf("m1")))
    }

    @Test fun resendAfterDeleteDropsReplyTo() {
        // 失败的本地气泡引用 m1；m1 随后被删 → removeMessage 把引用标成已删，重发时不带 reply_to
        val msgs = listOf(dev.yoli.pam.ui.ChatMsg("m1", "assistant", "原文"), dev.yoli.pam.ui.ChatMsg("local0", "user", "回你", quote = MsgQuote("m1", "assistant", "原文")))
        val after = ChatLogic.removeMessage(msgs, "m1")
        val failed = after.single { it.id == "local0" }
        assertTrue(failed.quote!!.deleted)
        assertNull(ChatLogic.replyTo(failed.quote))
    }

    @Test fun sideAskKeepsAttachmentsOnlyWithQuestion() {
        // ChatComposer：普通消息带附件；命令里只有「/side 问题」带（命令名不论大小写，同 ChatViewModel.send 的 normCommand）
        assertTrue(ChatLogic.sendsAttachments("看图"))
        assertTrue(ChatLogic.sendsAttachments(""))
        assertTrue(ChatLogic.sendsAttachments("/side 看图"))
        assertTrue(ChatLogic.sendsAttachments("/SIDE 看图"))
        assertTrue(ChatLogic.sendsAttachments("/side\n看图"))
        assertFalse(ChatLogic.sendsAttachments("/side"))
        assertFalse(ChatLogic.sendsAttachments("/side   "))
        assertFalse(ChatLogic.sendsAttachments("/usage on"))
        assertFalse(ChatLogic.sendsAttachments("/fork 继续"))
    }

    // 麦克风是否放由输入栏按模块和识别方式定（ui/Dictation.available）：不放时空输入右侧是灰掉的发送键；放时照旧
    @Test fun micHiddenWhenDictationUnavailable() {
        assertEquals(listOf(ChatLogic.ComposerKey.Send), ChatLogic.composerKeys(mic = false, turnActive = false))
        assertEquals(listOf(ChatLogic.ComposerKey.Mic, ChatLogic.ComposerKey.Send), ChatLogic.composerKeys(mic = true, turnActive = false))
    }

    // T-390：麦克风和发送 / 停止分开，回复进行中三个都在，顺序 麦克风 发送 停止（同 web）；框里有字也不收麦克风（入参里没有「有没有字」）
    @Test fun micStaysDuringReply() {
        assertEquals(listOf(ChatLogic.ComposerKey.Mic, ChatLogic.ComposerKey.Send, ChatLogic.ComposerKey.Stop), ChatLogic.composerKeys(mic = true, turnActive = true))
        assertEquals(listOf(ChatLogic.ComposerKey.Send, ChatLogic.ComposerKey.Stop), ChatLogic.composerKeys(mic = false, turnActive = true))
    }
}
