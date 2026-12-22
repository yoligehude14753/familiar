package dev.yoli.pam.node

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** browser.open / navigate 的网址：「主机:端口」不是协议，真正的非 http 协议照旧挡掉。 */
class BrowserUrlSchemeTest {
    @Test fun hostWithPortHasNoScheme() {
        assertNull(LocalBrowserCommands.schemeOf("example.com:8080/path"))
        assertNull(LocalBrowserCommands.schemeOf("example.com:8080"))
        assertNull(LocalBrowserCommands.schemeOf("localhost:3000"))
        assertNull(LocalBrowserCommands.schemeOf("LocalHost:3000/x?y=1"))
        assertNull(LocalBrowserCommands.schemeOf("192.168.1.1:80"))
        assertNull(LocalBrowserCommands.schemeOf("example.com"))
    }

    @Test fun realSchemesAreStillSchemes() {
        assertEquals("http", LocalBrowserCommands.schemeOf("HTTP://example.com"))
        assertEquals("https", LocalBrowserCommands.schemeOf("https://example.com:8443/"))
        assertEquals("javascript", LocalBrowserCommands.schemeOf("javascript:alert(1)"))
        assertEquals("javascript", LocalBrowserCommands.schemeOf("javascript:1"))
        assertEquals("file", LocalBrowserCommands.schemeOf("file:///data/data/x"))
        assertEquals("intent", LocalBrowserCommands.schemeOf("intent://scan/#Intent;end"))
        assertEquals("tel", LocalBrowserCommands.schemeOf("tel:10086"))
        assertEquals("example.com", LocalBrowserCommands.schemeOf("example.com:abc"))
    }
}
