// B:react-ui 纯逻辑：点/换/撤销、本地只改 by=user、旧格式引用、复制去记号、长按可见框求交集、选择器数据
package dev.yoli.pam

import androidx.compose.ui.geometry.Rect
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.ui.ChatMsg
import dev.yoli.pam.ui.Reaction
import dev.yoli.pam.ui.Reactions
import dev.yoli.pam.ui.pressFrame
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ReactionsTest {
    @Test fun toggleReplaceUndo() {
        assertEquals("❤️", Reactions.next(null, "❤️"))
        assertEquals("😂", Reactions.next("❤️", "😂"))
        assertNull(Reactions.next("😂", "😂"))
        val l = listOf(Reaction("assistant", "🙏"), Reaction("user", "👍"))
        assertEquals(listOf(Reaction("assistant", "🙏"), Reaction("user", "❤️")), Reactions.withUser(l, "❤️"))
        assertEquals(listOf(Reaction("assistant", "🙏")), Reactions.withUser(l, null))
    }

    @Test fun legacyQuoteAndStableId() {
        val m = ChatMsg("msg_1", "user", "> 第一行\n> 第二行\n\n好的")
        assertEquals("第一行 第二行", m.shownQuote?.text)
        assertNull(m.shownQuote?.messageId)
        assertEquals("好的", m.body)
        assertNull(ChatMsg("msg_2", "assistant", "> 引用\n\n正文").shownQuote) // Familiar 的不拆
        assertTrue(m.stable)
        assertFalse(ChatMsg("local3", "user", "x").stable)
        assertFalse(ChatMsg("h12", "user", "x").stable)
        assertFalse(ChatMsg("msg_1:tools", "assistant", "x").stable)
    }

    @Test fun copyPlainStripsMarks() {
        assertEquals("要点\n• 加粗 一项\n• 第二项 链接", Reactions.copyPlain("## 要点\n- **加粗** 一项\n* 第二项 [链接](https://x.y)"))
        assertEquals("a\n\nb", Reactions.copyPlain("a<message_break/>b[[pres_1]]"))
    }

    @Test fun visibleFrameIsIntersection() {
        val vp = Rect(0f, 100f, 400f, 800f)
        val f = pressFrame(Rect(10f, -300f, 300f, 400f), vp)!! // 长气泡顶部滚出屏幕
        assertEquals(100f, f.frame.top); assertEquals(400f, f.frame.bottom)
        assertNull(pressFrame(Rect(10f, 0f, 300f, 90f), vp))
    }

    @Test fun pickerData() {
        assertEquals(listOf("👍", "❤️", "😂", "😮", "😢", "🙏"), Reactions.QUICK)
        assertEquals(8, Reactions.CATEGORIES.size)
        val all = Reactions.CATEGORIES.flatMap { it.emojis }
        assertEquals(403, all.size)
        Reactions.CATEGORIES.forEach { c -> assertEquals(c.emojis.size, c.emojis.toSet().size) }
    }

    @Test fun tonesComeFromCoreReactionTone() {
        val o = jsonOf("reactions" to listOf(jsonOf("by" to "user", "emoji" to "❤️", "tone" to "red"), jsonOf("by" to "assistant", "emoji" to "😢")))
        val l = Reactions.parse(o)!!
        assertEquals(listOf("red", null), l.map { it.tone })  // 没给 tone 就是没有：不在端上按 emoji 猜
        assertEquals("red", ChatMsg(id = "m", role = "user", text = "x", reactions = l).userTone)
        assertEquals("blue", Reactions.withUser(emptyList(), "😢", "blue").first().tone)
        assertEquals(listOf(0, 1, 2, 3, 3), listOf("red", "yellow", "blue", "accent", null).map { Reactions.burstColor(it) })
    }
}
