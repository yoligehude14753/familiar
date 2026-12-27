// WebView 安全边界纯逻辑：只认 https://appassets.androidplatform.net，外部链接不带凭据，通知/分享落到正确 hash 路由。
package dev.yoli.pam.shell

import dev.yoli.pam.ui.OpenRequest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ShellWebSecurityTest {
    @Test fun onlyHttpsAppassetsOriginIsTrusted() {
        assertTrue(ShellWebSecurity.isTrustedShellUrl("https://appassets.androidplatform.net/index.html"))
        assertTrue(ShellWebSecurity.isTrustedShellUrl("https://appassets.androidplatform.net:443/assets/a.js"))
        assertTrue(ShellWebSecurity.isTrustedOrigin("https://appassets.androidplatform.net"))
        assertTrue(ShellWebSecurity.isTrustedOrigin("https://appassets.androidplatform.net/"))

        assertFalse(ShellWebSecurity.isTrustedShellUrl("http://appassets.androidplatform.net/index.html"))
        assertFalse(ShellWebSecurity.isTrustedShellUrl("https://evil.test/index.html"))
        assertFalse(ShellWebSecurity.isTrustedShellUrl("https://appassets.androidplatform.net:8443/index.html"))
        assertFalse(ShellWebSecurity.isTrustedShellUrl("https://user@appassets.androidplatform.net/index.html"))
        assertFalse(ShellWebSecurity.isTrustedShellUrl("file:///android_asset/index.html"))
        assertFalse(ShellWebSecurity.isTrustedShellUrl("data:text/html,<h1>x</h1>"))
        assertFalse(ShellWebSecurity.isTrustedShellUrl(null))
        assertFalse(ShellWebSecurity.isTrustedOrigin("null"))
        assertFalse(ShellWebSecurity.isTrustedOrigin("https://appassets.androidplatform.net/other"))
        assertFalse(ShellWebSecurity.isTrustedOrigin("https://appassets.androidplatform.net:8443"))
        assertFalse(ShellWebSecurity.isTrustedOrigin("http://appassets.androidplatform.net"))
    }

    @Test fun externalOpenRejectsTokensAndUnsafeSchemes() {
        assertTrue(ShellWebSecurity.isSafeExternalUrl("https://example.test/page?q=1#part"))
        assertTrue(ShellWebSecurity.isSafeExternalUrl("mailto:a@example.test"))
        assertFalse(ShellWebSecurity.isSafeExternalUrl("https://example.test/p?access_token=SECRET"))
        assertFalse(ShellWebSecurity.isSafeExternalUrl("https://example.test/p?refresh_token=SECRET"))
        assertFalse(ShellWebSecurity.isSafeExternalUrl("https://example.test/p?device_secret=SECRET"))
        assertFalse(ShellWebSecurity.isSafeExternalUrl("https://example.test/p?ticket=SECRET"))
        assertFalse(ShellWebSecurity.isSafeExternalUrl("https://user:pw@example.test/p"))
        assertFalse(ShellWebSecurity.isSafeExternalUrl("javascript:alert(1)"))
        assertFalse(ShellWebSecurity.isSafeExternalUrl("data:text/html,hi"))
        assertFalse(ShellWebSecurity.isSafeExternalUrl("file:///etc/passwd"))
        assertFalse(ShellWebSecurity.isSafeExternalUrl("content://x/y"))
        assertFalse(ShellWebSecurity.isSafeExternalUrl("about:blank"))
        assertFalse(ShellWebSecurity.isSafeExternalUrl(null))
    }

    @Test fun openRequestMapsTabsSessionApprovalAndPrefill() {
        assertEquals(
            "#/chat?s=s1&m=m1",
            ShellWebSecurity.openRequestHash(OpenRequest("s1", "chat", 1L, messageId = "m1")),
        )
        assertEquals(
            "#/chat?s=s1&a=a1",
            ShellWebSecurity.openRequestHash(OpenRequest("s1", "chat", 2L, approvalId = "a1")),
        )
        assertEquals(
            "#/settings?p=permissions&hl=microphone",
            ShellWebSecurity.openRequestHash(OpenRequest(null, "permissions:microphone", 3L)),
        )
        assertEquals(
            "#/settings?p=about",
            ShellWebSecurity.openRequestHash(OpenRequest(null, "settings:about", 4L)),
        )
        assertEquals(
            "#/feed",
            ShellWebSecurity.openRequestHash(OpenRequest(null, "feed", 5L)),
        )
        assertEquals("__main__" to "hello", ShellWebSecurity.openRequestPrefill(OpenRequest(null, "chat", 6L, prefill = "hello")))
        assertEquals("side-9" to "hi", ShellWebSecurity.openRequestPrefill(OpenRequest("side-9", "chat", 7L, prefill = "hi", share = true)))
        assertNull(ShellWebSecurity.openRequestPrefill(OpenRequest("s1", "chat", 8L)))
    }
}
