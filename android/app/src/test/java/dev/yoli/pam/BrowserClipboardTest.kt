// 云浏览器剪贴板桥（Browser.kt BrowserClipboard）：vnc 页 {clipboard_write} 解析、paste(text) 的 JS 生成对任意字符安全
package dev.yoli.pam

import dev.yoli.pam.ui.BrowserClipboard
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class BrowserClipboardTest {
    private fun obj(s: String) = Json.parseToJsonElement(s).jsonObject

    @Test fun writeFromCloudCopy() {
        assertEquals("hello world", BrowserClipboard.toWrite(obj("""{"type":"pam-browser","clipboard_write":"hello world","written":false}""")))
        assertEquals("你好世界 🌍\n第二行", BrowserClipboard.toWrite(obj("""{"clipboard_write":"你好世界 🌍\n第二行"}""")))
    }

    @Test fun noWriteForStateOrEmpty() {
        assertNull(BrowserClipboard.toWrite(obj("""{"type":"pam-browser","conn":"connected","clipboard":true}""")))
        assertNull(BrowserClipboard.toWrite(obj("""{"clipboard_write":""}""")))
    }

    /** pasteJs 的参数是 JSON 字符串字面量：解回来必须和原文一字不差（引号、反斜杠、换行、</script>、U+2028、生僻字） */
    @Test fun pasteJsRoundTrips() {
        for (t in listOf("plain", "it's \"q\"", "a\\b", "l1\nl2\r\nl3", "</script><b>x</b>", "x y z", "𠮷野家·龘·Café", "tab\there")) {
            val js = BrowserClipboard.pasteJs(t)
            val prefix = "window.pamBrowser.paste("
            assertTrue(js, js.startsWith("window.pamBrowser && window.pamBrowser.paste && $prefix") && js.endsWith(")"))
            val lit = js.substringAfter(prefix).removeSuffix(")")
            assertEquals(t, (Json.parseToJsonElement(lit) as JsonPrimitive).content)
            assertTrue("literal must stay on one line", !lit.contains('\n') && !lit.contains('\r'))
        }
    }

    @Test fun copyJsCallsCopy() {
        assertTrue(BrowserClipboard.COPY_JS.endsWith("window.pamBrowser.copy()"))
    }
}
