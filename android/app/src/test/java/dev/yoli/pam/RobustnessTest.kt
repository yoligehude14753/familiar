// 手机端健壮性小件：拉起主界面的降级阶梯、唤醒锁计数、超长文字转附件 / 折叠、复制 Markdown 原文。
package dev.yoli.pam

import dev.yoli.pam.service.WakeHold
import dev.yoli.pam.ui.LongText
import dev.yoli.pam.ui.Reactions
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class RobustnessTest {
    @Test fun ladderFallsBackAndNeverThrows() {
        val stages = mutableListOf<String>()
        assertEquals(SafeStart.Outcome.Launched, SafeStart.ladder({ stages += "p" }, { stages += "f" }))
        assertEquals(listOf("p"), stages)
        stages.clear()
        // vivo 自由窗口：系统侧 NPE 回到我们这里
        assertEquals(SafeStart.Outcome.LaunchedViaFallback, SafeStart.ladder({ throw NullPointerException() }, { stages += "f" }, { s, _ -> stages += s }))
        assertEquals(listOf("primary", "f"), stages)
        // 两步都失败、连记日志也抛：照样不抛
        assertEquals(SafeStart.Outcome.Failed, SafeStart.ladder({ throw RuntimeException() }, { throw Error() }, { _, _ -> throw IllegalStateException() }))
    }

    @Test fun wakeCounterAcquiresOnceAndReleasesAtZero() {
        var acquired = 0; var released = 0
        val c = WakeHold.Counter({ acquired++ }, { released++ })
        c.enter(); c.enter()
        assertEquals(1, acquired)
        c.exit()
        assertEquals(0, released)
        c.exit()
        assertEquals(1, released)
        c.exit() // 多放一次不会变负、不会重复放
        assertEquals(1, released)
        assertEquals(0, c.holders)
        c.enter()
        assertEquals(2, acquired)
    }

    @Test fun wakeCounterStaysHeldUntilLongWorkScopeEnds() = kotlinx.coroutines.test.runTest {
        var released = 0
        val c = WakeHold.Counter({}, { released++ })
        c.enter()
        kotlinx.coroutines.delay(31L * 60 * 1000)
        assertEquals(1, c.holders)
        assertEquals(0, released)
        c.exit()
        assertEquals(1, released)
    }

    @Test fun longTextAttachThreshold() {
        assertFalse(LongText.shouldAttach(null))
        assertFalse(LongText.shouldAttach("a".repeat(LongText.ATTACH_FROM)))
        assertTrue(LongText.shouldAttach("a".repeat(LongText.ATTACH_FROM + 1)))
        assertEquals("shared-text-42.txt", LongText.fileName("shared", 42))
    }

    @Test fun longMessageFoldsOnlyWhenDoneAndHuge() {
        val small = "x".repeat(LongText.FOLD_FROM)
        assertNull(LongText.preview(small, streaming = false, expanded = false))
        val big = ("第一行内容\n" + "y".repeat(100) + "\n").repeat(LongText.FOLD_FROM / 50)
        assertNull(LongText.preview(big, streaming = true, expanded = false))
        assertNull(LongText.preview(big, streaming = false, expanded = true))
        val p = LongText.preview(big, streaming = false, expanded = false)!!
        assertTrue(p.length <= LongText.PREVIEW && p.length > LongText.PREVIEW / 2)
        assertTrue(big.startsWith(p) && big[p.length] == '\n') // 切在换行处
        // 不切断代理对
        val emoji = "😀".repeat(LongText.FOLD_FROM)
        val e = LongText.preview(emoji, false, false)!!
        assertFalse(Character.isHighSurrogate(e.last()))
        assertEquals(1, LongText.kb("a"))
    }

    @Test fun copyMarkdownKeepsMarksDropsInternalTags() {
        val s = "## 标题\n\n**重点** 和 `代码` [[cite:1]]<message_break/>- 列表"
        assertEquals("## 标题\n\n**重点** 和 `代码`\n\n- 列表", Reactions.copyMarkdown(s))
        assertEquals("标题\n\n重点 和 代码\n\n• 列表", Reactions.copyPlain(s))
    }
}
