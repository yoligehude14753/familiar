// 聊天和普通页面的顶栏高度，操作行与消息视口的边界由设备截图验收。
package dev.yoli.pam

import androidx.compose.ui.unit.dp
import dev.yoli.pam.ui.Tab
import dev.yoli.pam.ui.compactTopBar
import dev.yoli.pam.ui.topBarMinHeight
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ChromeLayout0392Test {
    @Test fun onlyChatKeepsTheBigAvatar() {
        assertFalse(compactTopBar(Tab.Chat))
        Tab.entries.filter { it != Tab.Chat }.forEach { assertTrue("$it 应该用紧凑顶栏", compactTopBar(it)) }
    }

    @Test fun compactTopBarIsAboutHalfTheHeight() {
        assertEquals(104.dp, topBarMinHeight(compact = false, hasStatus = false))
        assertEquals(120.dp, topBarMinHeight(compact = false, hasStatus = true))
        // 800dp 高的手机上 104dp ≈ 13%；紧凑版 54dp ≈ 7%，有第二行也不变高
        assertEquals(54.dp, topBarMinHeight(compact = true, hasStatus = false))
        assertEquals(54.dp, topBarMinHeight(compact = true, hasStatus = true))
    }
}
