// 搜索结果高亮（ui/SearchScreen.kt highlight）：小写后长度变了的字符（如「İ」）不能让下标越过原文、高亮抛异常。
package dev.yoli.pam.ui

import androidx.compose.ui.text.SpanStyle
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class SearchHighlightTest {
    private val st = SpanStyle()

    @Test fun lengthChangingLowercaseDoesNotThrowOrOverrun() {
        val text = "İİİİ abc"  // lowercase() 后每个「İ」变两个字符
        val r = highlight(text, listOf("abc"), st)
        assertEquals(text, r.text)
        assertTrue(r.spanStyles.all { it.start in 0..text.length && it.end in 0..text.length && it.start <= it.end })
        assertEquals(1, r.spanStyles.size)
        assertEquals(text.indexOf("abc"), r.spanStyles[0].start)
    }

    @Test fun plainCaseInsensitiveAndAdjacentMatchesStillMerge() {
        val r = highlight("Hello World", listOf("hello", "world"), st)
        assertEquals(listOf(0 to 5, 6 to 11), r.spanStyles.map { it.start to it.end })
        val m = highlight("abab", listOf("ab"), st)
        assertEquals(listOf(0 to 4), m.spanStyles.map { it.start to it.end })
    }
}
