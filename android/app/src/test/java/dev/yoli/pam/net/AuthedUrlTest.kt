// 带令牌取资源：相对路径带令牌；绝对地址只有和 Core 入口同源才带，别的主机（含长得像的）一律不带
package dev.yoli.pam.net

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class AuthedUrlTest {
    private val base = "https://familiar.example.com"
    private val origins = listOf("https://familiar.example.com", "http://192.168.1.5:18810")

    @Test fun relativePathGetsCoreBaseAndToken() {
        val t = AuthedUrl.resolve("/v1/files/f1?inline=1", base, origins)
        assertEquals("https://familiar.example.com/v1/files/f1?inline=1", t.url)
        assertTrue(t.bearer)
    }

    @Test fun absoluteUrlOnCoreOriginKeepsToken() {
        assertTrue(AuthedUrl.resolve("https://familiar.example.com/v1/files/f1", base, origins).bearer)
        assertTrue(AuthedUrl.resolve("http://192.168.1.5:18810/v1/files/f1", base, origins).bearer)
    }

    @Test fun foreignHostNeverGetsToken() {
        // 机器人头像写成别人的图片地址：能取图，但令牌不能发过去
        val t = AuthedUrl.resolve("https://cdn.evil.test/a.png", base, origins)
        assertEquals("https://cdn.evil.test/a.png", t.url)
        assertFalse(t.bearer)
    }

    @Test fun lookalikeHostsAreForeign() {
        assertFalse(AuthedUrl.resolve("https://familiar.example.com.evil.test/x", base, origins).bearer)
        assertFalse(AuthedUrl.resolve("https://familiar.example.com@evil.test/x", base, origins).bearer)
        assertFalse(AuthedUrl.resolve("http://familiar.example.com/x", base, origins).bearer) // 协议不同
        assertFalse(AuthedUrl.resolve("http://192.168.1.5:9999/x", base, origins).bearer) // 端口不同
        assertFalse(AuthedUrl.resolve("HTTPS://not a url", base, origins).bearer)
    }
}
