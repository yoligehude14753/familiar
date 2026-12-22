// 整页状态居中文字的断行：在最靠中间的句读后换行（UiKit.splitAtMiddlePunct）。
// 运行：./gradlew :app:testCnDebugUnitTest --tests dev.yoli.pam.PageStateTextTest
package dev.yoli.pam

import dev.yoli.pam.ui.splitAtMiddlePunct
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class PageStateTextTest {
    @Test fun splitsOfflineAtComma() =
        assertEquals("你现在没有联网，\n联网后会自动重新连接。", splitAtMiddlePunct("你现在没有联网，联网后会自动重新连接。"))

    @Test fun splitsEnglishAfterSentence() =
        assertEquals("You're offline.\nFamiliar will reconnect when your network is back.",
            splitAtMiddlePunct("You're offline. Familiar will reconnect when your network is back."))

    @Test fun trailingPunctOnlyGivesNull() = assertNull(splitAtMiddlePunct("没加载出来。"))

    @Test fun picksCutClosestToMiddle() =
        assertEquals("一二，三四五六。\n七八九十", splitAtMiddlePunct("一二，三四五六。七八九十"))
}
