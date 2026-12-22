// Markdown 表格（ui/Markdown.kt Md.blocks）：对齐行只认表头后的第二行，数据行里整行「-」占位不能被当成对齐行吞掉。
package dev.yoli.pam.ui

import org.junit.Assert.assertEquals
import org.junit.Test

class MarkdownTableTest {
    private fun table(src: String) = Md.blocks(src).filterIsInstance<MdBlock.Table>().single()

    @Test fun dashPlaceholderRowIsKept() {
        val t = table("| 名称 | 价格 |\n| --- | --- |\n| 苹果 | 3 |\n| - | - |\n| 梨 | 4 |")
        assertEquals(listOf(listOf("名称", "价格"), listOf("苹果", "3"), listOf("-", "-"), listOf("梨", "4")), t.rows)
        assertEquals(listOf("left", "left"), t.align)
    }

    @Test fun normalAlignRowStillParsedAndNotShownAsData() {
        val t = table("| a | b | c |\n|:--|:-:|--:|\n| 1 | 2 | 3 |")
        assertEquals(listOf(listOf("a", "b", "c"), listOf("1", "2", "3")), t.rows)
        assertEquals(listOf("left", "center", "right"), t.align)
    }
}
