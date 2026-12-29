// Shell contract tests: file path allowlist/token stripping, ticketed URL building, NativeSession shape,
// and pure helpers used by WebView asset hosting / file chooser.
package dev.yoli.pam.shell

import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ShellContractTest {
    @Test fun filePathAllowlistAndTokenStripping() {
        assertEquals("/v1/artifacts/art_1/file", ShellContract.filePathForOpen("/v1/artifacts/art_1/file"))
        assertEquals("/v1/files/f1/member?download=1", ShellContract.filePathForOpen("https://core.test/v1/files/f1/member?download=1&access_token=SECRET"))
        assertEquals("/v1/artifacts/a2/member?path=x.txt", ShellContract.filePathForOpen("https://relay.test/h/abcdefghijklmnop/v1/artifacts/a2/member?path=x.txt&token=SECRET"))
        assertEquals("/v1/exports/e1", ShellContract.filePathForOpen("/h/abcdefghijklmnop/v1/exports/e1"))
        assertNull(ShellContract.filePathForOpen("/v1/auth/refresh"))
        // 绝对地址只取白名单路径（下载始终走原生当前 Core / 票据，不连页面给的陌生主机）
        assertEquals("/v1/artifacts/a/file", ShellContract.filePathForOpen("https://evil.test/v1/artifacts/a/file"))
        assertNull(ShellContract.filePathForOpen("/v1/artifacts/a/../../x"))
        assertNull(ShellContract.filePathForOpen("https://user:pw@core.test/v1/files/f1"))
        assertNull(ShellContract.filePathForOpen(""))
    }

    @Test fun appendTicketNeverKeepsAccessToken() {
        val url = ShellContract.appendTicket(
            "https://core.test/v1/artifacts/a1/file?access_token=OLD&inline=1",
            "tkt_1",
        )
        assertEquals("https://core.test/v1/artifacts/a1/file?inline=1&ticket=tkt_1", url)
        assertFalse(url.contains("access_token"))
        assertFalse(url.contains("OLD"))
        assertEquals("https://core.test/v1/artifacts/a1/file", ShellContract.appendTicket("https://core.test/v1/artifacts/a1/file", ""))
    }

    @Test fun sanitizePathStripsCredentialQueriesButKeepsBusinessQuery() {
        assertEquals("/v1/files/x?inline=1", ShellContract.sanitizePath("/v1/files/x?access_token=SECRET&inline=1#frag"))
        assertEquals("https://core.test/v1/x?sha256=abc", ShellContract.sanitizePath("https://core.test/v1/x?sha256=abc&token=SECRET"))
        assertNull(ShellContract.sanitizePath("//evil.test/x"))
        assertNull(ShellContract.sanitizePath("/v1/../etc/passwd"))
        assertNull(ShellContract.sanitizePath("https://u:p@core.test/v1/x"))
    }

    @Test fun nativeSessionHasProtocolAndNoRefreshToken() {
        val s = ShellContract.nativeSessionJson(
            base = "http://core", nodeId = "n1", accessToken = "tok", ownerId = "o1", expiresIn = 3600,
            roster = listOf("http://a" to "lan", "https://b" to "public"), corePub = "cp", hostId = "h1",
            customEntry = buildJsonObject { put("url", "x") },
        )
        assertEquals(1, s.jLong("transport_protocol")?.toInt())
        assertEquals("http://core", s.jStr("base"))
        assertEquals("n1", s.jStr("node_id"))
        assertEquals("tok", s.jStr("access_token"))
        assertEquals("o1", s.jStr("owner_id"))
        assertEquals("h1", s.jStr("host_id"))
        assertNull(s.jStr("refresh_token"))
        val roster = s.jArr("roster")!!
        assertEquals(2, roster.size)
        val first = roster[0] as kotlinx.serialization.json.JsonObject
        assertEquals("http://a", first.jStr("url"))
        assertEquals("lan", first.jStr("kind"))
        assertEquals(0L, first.jLong("priority"))
        assertEquals("x", s.jObj("custom_entry")!!.jStr("url"))
        val noCustom = ShellContract.nativeSessionJson("http://core", "n1", "tok")
        assertTrue(noCustom["custom_entry"] is JsonNull)
    }

    @Test fun fileReasonAndErrorMapping() {
        assertEquals("auth", ShellContract.fileReason("unauthorized"))
        assertEquals("auth", ShellContract.fileReason("token_expired"))
        assertEquals("gone", ShellContract.fileReason("not_found"))
        assertEquals("network", ShellContract.fileReason("timeout"))
        assertEquals("other", ShellContract.fileReason("weird"))
        val e = ShellContract.errorOf(dev.yoli.pam.net.RpcException("offline", "raw", "显示"))
        assertEquals(false, e.jBool("ok"))
        assertEquals("offline", e.jObj("error")!!.jStr("code"))
        assertEquals("raw", e.jObj("error")!!.jStr("raw"))
        val t = ShellContract.errorOf(java.util.concurrent.TimeoutException())
        assertEquals("timeout", t.jObj("error")!!.jStr("code"))
        val io = ShellContract.errorOf(java.io.IOException("down"))
        assertEquals("network", io.jObj("error")!!.jStr("code"))
    }

    @Test fun mimeAndFileChooserHelpers() {
        assertEquals("text/html", WebAssetServer.mimeOf("index.html"))
        assertEquals("application/javascript", WebAssetServer.mimeOf("assets/a.js"))
        assertEquals("application/wasm", WebAssetServer.mimeOf("x.wasm"))
        assertEquals("image/svg+xml", WebAssetServer.mimeOf("logo.svg"))
        assertEquals(listOf("image/*", "application/pdf"), FileChooserBridge.parseAcceptTypes(" image/* , application/pdf ")?.toList())
        assertNull(FileChooserBridge.parseAcceptTypes(" "))
    }

    @Test fun fileOpenStripsOldTicketAndRejectsDotSegments() {
        assertEquals(
            "/v1/artifacts/a/file?inline=1",
            ShellContract.filePathForOpen("https://core.test/v1/artifacts/a/file?ticket=OLD&inline=1"),
        )
        assertEquals(
            "/v1/artifacts/a/file?inline=1&ticket=NEW",
            ShellContract.appendTicket("/v1/artifacts/a/file?ticket=OLD&inline=1", "NEW"),
        )
        assertNull(ShellContract.filePathForOpen("/v1/artifacts/../file"))
        assertNull(ShellContract.filePathForOpen("/v1/files/./member"))
        assertNull(ShellContract.filePathForOpen("/v1/files/%2e%2e/member"))
        assertNull(ShellContract.sanitizePath("https://core.test/v1/../secret"))
        assertTrue(ShellContract.hasUnsafePathSegment("/v1/f/%2E%2E/x"))
    }

    @Test fun credentialGuardCoversQueryAndFragmentTokens() {
        assertTrue(ShellContract.carriesCredential("https://x.test/a?access_token=t"))
        assertTrue(ShellContract.carriesCredential("https://x.test/a#refresh_token=t"))
        assertTrue(ShellContract.carriesCredential("https://x.test/a?bar=1&ticket=t"))
        assertTrue(ShellContract.carriesCredential("familiar://join#token"))
        assertFalse(ShellContract.carriesCredential("https://x.test/a?inline=1#section"))
        assertEquals("inline=1", ShellContract.sanitizeQuery("access_token=x&inline=1&ticket=old&refresh_token=y"))
    }

    @Test fun contractCapabilitiesAndErrorCodesMatchShellTransportJson() {
        assertTrue("first_run" in ShellContract.CAPABILITIES)
        assertTrue("mic" in ShellContract.CAPABILITIES)
        assertFalse("dictation" in ShellContract.CAPABILITIES)
        assertTrue("too_large" in ShellContract.ERROR_CODES)
        assertTrue("overloaded" in ShellContract.ERROR_CODES)
        assertTrue("firstopen" in ShellContract.LEGACY_TYPES)
    }
}
