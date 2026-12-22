// 超长文字（qa-chat）：粘贴 / 分享超过 15000 字转 txt 附件的门槛与文件名；正文超过 Core 上限（text_too_long）时显示 Core 的话、不给重发。
package dev.yoli.pam

import dev.yoli.pam.ui.ChatLogic
import dev.yoli.pam.ui.ChatMsg
import dev.yoli.pam.ui.LongText
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class LongTextTest {
    @Test fun attachThreshold() {
        assertEquals(15_000, LongText.ATTACH_FROM) // 与 web lib/longText.ts 同
        assertFalse(LongText.shouldAttach(null))
        assertFalse(LongText.shouldAttach("a".repeat(LongText.ATTACH_FROM)))
        assertTrue(LongText.shouldAttach("字".repeat(LongText.ATTACH_FROM + 1)))
        assertEquals("shared-text-42.txt", LongText.fileName("shared", 42))
        assertEquals("pasted-text-42.txt", LongText.fileName("pasted", 42))
    }

    @Test fun foldPreview() {
        val small = "x".repeat(LongText.FOLD_FROM)
        assertNull(LongText.preview(small, streaming = false, expanded = false))
        val big = ("第一行内容\n" + "y".repeat(100) + "\n").repeat(LongText.FOLD_FROM / 50)
        assertNull(LongText.preview(big, streaming = true, expanded = false))
        assertNull(LongText.preview(big, streaming = false, expanded = true))
        val p = LongText.preview(big, streaming = false, expanded = false)!!
        assertTrue(p.length <= LongText.PREVIEW && p.length > LongText.PREVIEW / 2)
        assertTrue(big.startsWith(p))
        assertEquals(1, LongText.kb("a"))
    }

    @Test fun textTooLongShowsCoreMessageWithoutResend() {
        val said = "这条消息太长了（200018 字，最多 60000 字），请把内容存成文件，用附件发送"
        assertEquals(said, ChatLogic.coreSaid("text_too_long", said))
        assertNull(ChatLogic.coreSaid("text_too_long", ""))      // Core 没带话：调用方落到本地那句
        assertNull(ChatLogic.coreSaid("text_too_long", null))
        assertNull(ChatLogic.coreSaid("internal", "Traceback…")) // 其余错误码不显示 Core 原文
        assertNull(ChatLogic.coreSaid("busy", said))
        assertFalse(ChatLogic.canResend("text_too_long"))
        assertTrue(ChatLogic.canResend("busy"))
        assertTrue(ChatLogic.canResend("internal"))
        assertTrue(ChatLogic.canResend(null)) // 断线 / 超时照旧给重发
        assertFalse(ChatMsg("local1", "user", "x").noResend)
    }
}
