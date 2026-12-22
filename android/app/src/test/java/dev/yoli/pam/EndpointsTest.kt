// 出厂地址的来源（Endpoints.kt）：只有构建时注入这一个（没有运行时设置那一层）；注入的不合格就用内置默认；官方默认站点写在文案里的，换了站点后开头换成它；登记算力链接没注入或为空 = 兼容算力链接。
package dev.yoli.pam

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class EndpointsTest {
    private val d = Endpoints.DEFAULT_RELAY_URL

    @Test fun builtValueThenDefaultAndNothingElse() {
        assertEquals("https://b.example", Endpoints.pick("https://b.example/", d))
        assertEquals(d, Endpoints.pick("", d))
        assertEquals(d, Endpoints.pick(null, d))
    }

    @Test fun badValueFallsToDefaultInsteadOfBreaking() {
        assertEquals(d, Endpoints.pick("http://relay.example.com", d))
        assertEquals(d, Endpoints.pick("https://u:p@b.example", d))
    }

    @Test fun noRuntimeLayer() {
        val methods = Endpoints::class.java.declaredMethods.map { it.name }
        assertFalse(methods.any { it == "setUserRelay" || it == "load" })
        assertFalse(Endpoints::class.java.declaredFields.any { it.name.startsWith("user") })
    }

    @Test fun joinTokenIsNeverEmptyAndFallsBackToTheCompatToken() {
        assertEquals("familiar-join-v1", Endpoints.DEFAULT_JOIN_TOKEN)
        assertEquals("familiar-join-v1", Endpoints.joinToken(""))
        assertEquals("familiar-join-v1", Endpoints.joinToken("   "))
        assertEquals("my-key", Endpoints.joinToken(" my-key "))
    }

    @Test fun checkOnlyAcceptsHttpsDomainOrLoopbackHttp() {
        assertEquals("https://relay.example.com", Endpoints.check(" https://relay.example.com/ "))
        assertEquals("http://127.0.0.1:8787", Endpoints.check("http://127.0.0.1:8787"))
        for (bad in listOf("http://relay.example.com", "https://u:p@x.example", "https://x.example/path", "https://x.example?a=1", "https://x.example#f", "x.example", "", "   "))
            assertNull(bad, Endpoints.check(bad))
        assertNull(Endpoints.check(null))
    }

    @Test fun defaultsStayOfficialWhenNothingInjected() {
        assertEquals(Endpoints.DEFAULT_SITE_URL, Endpoints.siteBase(""))
        assertEquals(Endpoints.DEFAULT_SITE_URL, Endpoints.siteBase(null))
        assertEquals("https://familiar.yoliyoli.uk", Endpoints.DEFAULT_SITE_URL) // 和 web / Core / 站点的内置默认同值，守卫测试 core/tests/test_endpoint_guard.py 会核
    }

    @Test fun rebaseSiteSwapsOnlyTheOfficialPrefix() {
        val dl = Endpoints.DEFAULT_SITE_URL + "/download?lang=en"
        assertEquals(dl, Endpoints.rebaseSite(dl, ""))
        assertEquals("https://my.example/download?lang=en", Endpoints.rebaseSite(dl, "https://my.example"))
        assertEquals("https://other.example/x", Endpoints.rebaseSite("https://other.example/x", "https://my.example"))
        assertEquals("my.example", Endpoints.siteHost("https://my.example"))
    }

    @Test fun rebaseTextSwapsAddressAndBareHost() {
        val t = "看 https://familiar.yoliyoli.uk/download ；familiar.yoliyoli.uk 连不上就换"
        assertEquals(t, Endpoints.rebaseText(t, ""))
        assertEquals("看 https://my.example/download ；my.example 连不上就换", Endpoints.rebaseText(t, "https://my.example"))
    }

    @Test fun siteHostFilterKeepsBothOfficialAndInjectedHosts() {
        assertTrue(Endpoints.isSiteHost("familiar.yoliyoli.uk"))
        assertFalse(Endpoints.isSiteHost("example.org"))
        assertFalse(Endpoints.isSiteHost(null))
    }
}
