// E3（WebView 桥加固）的来源判定：只有「页面来源 == 授权 Core 入口来源」才可信。
// 对齐 macos/Sources/PamMac/ShellTrust.swift 的语义（入口写进用户名、scheme / 端口不同、about:blank 都不算同源）。
// 纯 JVM：只用 okhttp 的 HttpUrl 解析，不碰 Android WebView。
package dev.yoli.pam.ui

import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class BrowserTrustTest {

    private val entry = "http://192.168.1.5:18810/v1/browser/vnc?task=t1&embed=1#access_token=SECRET"

    @Test fun `同一来源（换路径 查询 片段）都可信`() {
        assertTrue(BrowserTrust.trusted("http://192.168.1.5:18810/v1/browser/vnc?task=t2&embed=1", entry))
        assertTrue(BrowserTrust.trusted("http://192.168.1.5:18810/", entry))
        assertTrue(BrowserTrust.navigationAllowed("http://192.168.1.5:18810/v1/browser/file?task=t1", entry))
    }

    @Test fun `换主机 换端口 换 scheme 都不可信`() {
        assertFalse(BrowserTrust.trusted("http://192.168.1.5:18811/", entry))
        assertFalse(BrowserTrust.trusted("https://192.168.1.5:18810/", entry))
        assertFalse(BrowserTrust.trusted("http://evil.example/", entry))
        assertFalse(BrowserTrust.trusted("http://192.168.1.6:18810/", entry))
        // 外站被拦：导航不允许
        assertFalse(BrowserTrust.navigationAllowed("http://evil.example/", entry))
    }

    @Test fun `把入口写进用户名不算同源`() {
        // 解析后 host 是 evil.example，与入口来源不同
        assertFalse(BrowserTrust.trusted("http://192.168.1.5:18810@evil.example/", entry))
    }

    @Test fun `默认端口按解析结果归一`() {
        assertTrue(BrowserTrust.trusted("http://core.lan/", "http://core.lan:80/x"))
        assertTrue(BrowserTrust.trusted("https://core.example/", "https://core.example:443/x"))
        assertFalse(BrowserTrust.trusted("https://core.example:8443/", "https://core.example/x"))
    }

    @Test fun `IPv6 字面量按解析后的 host 比`() {
        assertTrue(BrowserTrust.trusted("http://[::1]:18810/x", "http://[::1]:18810/y"))
        assertFalse(BrowserTrust.trusted("http://[::1]:18811/x", "http://[::1]:18810/y"))
    }

    @Test fun `about blank 与空地址没有来源 导航放行但桥不接`() {
        assertTrue(BrowserTrust.isOwnPage("about:blank"))
        assertTrue(BrowserTrust.isOwnPage(""))
        assertTrue(BrowserTrust.isOwnPage(null))
        assertTrue(BrowserTrust.navigationAllowed("about:blank", entry))
        assertFalse("about:blank 不能碰桥", BrowserTrust.trusted("about:blank", entry))
        assertFalse(BrowserTrust.trusted(null, entry))
    }

    @Test fun `入口还没定的时候一律不可信`() {
        assertFalse(BrowserTrust.trusted("http://192.168.1.5:18810/x", null))
        assertFalse(BrowserTrust.trusted("http://192.168.1.5:18810/x", ""))
        assertFalse(BrowserTrust.navigationAllowed("http://192.168.1.5:18810/x", null))
    }

    @Test fun `非 http 协议的页面没有来源`() {
        assertNull(BrowserTrust.originOf("file:///etc/passwd"))
        assertNull(BrowserTrust.originOf("javascript:alert(1)"))
        assertNull(BrowserTrust.originOf("data:text/html,<script>alert(1)</script>"))
        assertFalse(BrowserTrust.trusted("file:///etc/passwd", entry))
        assertFalse(BrowserTrust.navigationAllowed("file:///etc/passwd", entry))
        assertFalse(BrowserTrust.navigationAllowed("intent://x", entry))
    }

    @Test fun `origin 只看 scheme host port`() {
        val a = BrowserTrust.originOf("http://core.lan:18810/x?y#z")
        val b = BrowserTrust.originOf("http://CORE.lan:18810/other")
        assertTrue(a == b)
        assertNull(BrowserTrust.originOf(null))
    }
}
