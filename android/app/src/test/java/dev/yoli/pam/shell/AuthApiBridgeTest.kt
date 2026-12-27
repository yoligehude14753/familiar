// 原生传输桥候选登录：不带 bound 不回落到当前绑定、不校验当前绑定、不提前换票/落盘；带 bound 时仍严格核对。
package dev.yoli.pam.shell

import dev.yoli.pam.net.AuthApi
import dev.yoli.pam.net.WrongCoreException

import kotlinx.coroutines.runBlocking
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Before
import org.junit.Test

class AuthApiBridgeTest {
    private val hostA = "aaaaaaaaaaaaaaaa"
    private val hostB = "bbbbbbbbbbbbbbbb"
    private lateinit var core: MockWebServer
    private var bound = ""
    private val api = AuthApi(OkHttpClient()).also { it.bound = { bound } }
    private fun url() = core.url("/").toString().trimEnd('/')
    private fun auth(host: String?) = """{"access_token":"pat","refresh_token":"prt","device_secret":"pds","expires_in":3600,"owner_id":"o1","roster":[]${host?.let { ""","host_id":"$it"""" } ?: ""}}"""
    private fun reply(body: String) = core.enqueue(MockResponse().setResponseCode(200).setBody(body))

    @Before fun up() {
        core = MockWebServer().apply { start() }
        AuthApi.clearTicket()
        AuthApi.attachDeviceSecret("", { })
        bound = hostA
    }

    @After fun down() { runCatching { core.shutdown() }; AuthApi.clearTicket() }

    @Test fun candidateLoginOmitsBoundAndDoesNotMutateBoundCheckOrTicket() = runBlocking {
        var written: String? = null
        AuthApi.attachDeviceSecret("", { written = it })
        reply(auth(hostB))
        val result = api.loginBridge(url(), "node-1", "Phone", "phone", bound = null)
        assertEquals(hostB, result.session.hostId)
        assertEquals("prt", result.refreshToken)
        assertEquals("pds", result.deviceSecret)
        val body = core.takeRequest().body.readUtf8()
        assertFalse("候选登录不应发送 bound，也不能发 bound:null", body.contains("\"bound\""))
        assertNull("候选登录未确认前不能换票", AuthApi.ticket())
        assertNull("候选登录未确认前不能写 device_secret", written)
    }

    @Test fun explicitBoundStillChecksResponseHost() = runBlocking {
        reply(auth(hostB))
        try {
            api.loginBridge(url(), "node-1", "Phone", "phone", bound = hostA)
            fail("bound 与响应 host_id 对不上应抛 WrongCoreException")
        } catch (_: WrongCoreException) {
        }
        val body = core.takeRequest().body.readUtf8()
        assertTrue(body.contains("\"bound\":\"$hostA\""))
        assertTrue("带 bound 的响应也不得提前落票", AuthApi.ticket() == null)
    }

    @Test fun deviceBridgeCandidateAlsoOmitsBoundAndDoesNotSwapTicket() = runBlocking {
        var written: String? = null
        AuthApi.attachDeviceSecret("", { written = it })
        reply(auth(hostB))
        val result = api.deviceBridge(url(), "pds-old", "node-1", "Phone", bound = null)
        assertEquals(hostB, result.session.hostId)
        assertEquals("prt", result.refreshToken)
        val body = core.takeRequest().body.readUtf8()
        assertFalse(body.contains("\"bound\""))
        assertNull(AuthApi.ticket())
        assertNull(written)
    }

    @Test fun blankBoundIsTreatedAsCandidateNoBoundField() = runBlocking {
        reply(auth(hostB))
        val result = api.loginBridge(url(), "node-1", "Phone", "phone", bound = " ")
        assertEquals(hostB, result.session.hostId)
        val body = core.takeRequest().body.readUtf8()
        assertFalse(body.contains("\"bound\""))
    }
}
