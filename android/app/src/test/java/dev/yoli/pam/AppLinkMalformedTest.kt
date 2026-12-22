// 消息正文里的端内链接来自 Core / 模型：坏的百分号写法不能让解析抛异常（消息渲染时调用，抛了整屏崩）
package dev.yoli.pam

import dev.yoli.pam.ui.AppLink
import dev.yoli.pam.ui.Md
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class AppLinkMalformedTest {
    @Test fun badPercentEscapesAreNotALinkAndDoNotThrow() {
        assertNull(AppLink.parse("#/chat?s=%zz"))
        assertNull(AppLink.parse("#/chat?s=abc%"))
    }

    @Test fun goodEscapesStillDecodeAndABadOptionalPairIsDropped() {
        assertEquals(AppLink.Chat("a b", null), AppLink.parse("#/chat?s=a%20b"))
        assertEquals(AppLink.Chat("ok", null), AppLink.parse("#/chat?s=ok&m=%zz"))
        assertEquals(AppLink.Artifact("中"), AppLink.parse("#/artifacts?a=%E4%B8%AD"))
    }

    @Test fun renderingATextWithABadLinkDoesNotThrow() {
        val a = Md.inline("看 [查看](#/chat?s=%zz&m=%) 这里", androidx.compose.ui.graphics.Color.Blue, androidx.compose.ui.graphics.Color.Gray, onApp = {})
        assertEquals("看 查看 这里", a.text)
    }
}
