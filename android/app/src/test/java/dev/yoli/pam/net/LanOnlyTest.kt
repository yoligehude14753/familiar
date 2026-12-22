// 明文只给自己的网络：公网 http 入口不进候选、带令牌的明文公网请求被拦；
// 匿名探活（GET /v1/health、不带任何凭据）放行——拦了只会把一条能用的公网明文入口说成「不可达」。
// OkHttp 请求随协程取消而断开。
package dev.yoli.pam.net

import kotlinx.coroutines.async
import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import okhttp3.Dns
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.SocketPolicy
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.net.InetAddress
import java.net.Proxy

class LanOnlyTest {
    @Test fun plainHttpOnlyForOwnNetwork() {
        for (ok in listOf("http://10.10.11.198:18810", "http://172.20.1.1", "http://192.168.1.5:18810", "http://100.70.1.2:18810",
            "http://169.254.3.4", "http://[fd00::5]:18810", "http://[fe80::1]", "http://localhost:18810", "http://127.0.0.1:18810",
            "http://mymac:18810", "http://familiar.local", "http://box.lan", "http://core.tail1234.ts.net", "http://nas.home.arpa",
            "https://8.8.8.8", "https://familiar.example.org", "wss://relay.example.net/h/abcdefghijklmnop")) assertNull(ok, LanOnly.refusedHost(ok))
        assertEquals("8.8.8.8", LanOnly.refusedHost("http://8.8.8.8:18810"))
        assertEquals("146.235.203.240", LanOnly.refusedHost("ws://146.235.203.240:18810/v1/ws"))
        assertEquals("familiar.example.org", LanOnly.refusedHost("http://familiar.example.org"))
        assertEquals("100.128.0.1", LanOnly.refusedHost("http://100.128.0.1")) // 100.64/10 之外
        assertEquals("2001:db8::1", LanOnly.refusedHost("http://[2001:db8::1]:18810"))
        assertEquals("172.32.0.1", LanOnly.refusedHost("http://172.32.0.1"))
    }

    @Test fun candidatesDropPublicPlainHttp() {
        val c = AuthApi.candidates(listOf("http://8.8.8.8:18810", "http://192.168.1.20:18810", "https://core.example.org"), "http://8.8.4.4:18810")
        assertFalse(c.any { it.startsWith("http://8.8.") })
        assertTrue("http://192.168.1.20:18810" in c && "https://core.example.org" in c)
        assertFalse(AuthApi.known.any { it.startsWith("http://8.8.") })
    }

    @Test fun interceptorRefusesTokenOverPublicPlainHttp() {
        val http = OkHttpClient.Builder().proxy(Proxy.NO_PROXY).addInterceptor(LanOnly.interceptor).build()
        val e = runCatching {
            http.newCall(Request.Builder().url("http://8.8.8.8:18810/v1/files").header("Authorization", "Bearer t").build()).execute()
        }.exceptionOrNull()
        assertTrue(e is LanOnly.Refused)
        val q = runCatching { http.newCall(Request.Builder().url("http://8.8.8.8:18810/v1/files/x?access_token=t").build()).execute() }.exceptionOrNull()
        assertTrue(q is LanOnly.Refused)
        // 本机（MockWebServer）、不带令牌的照常放行
        val s = MockWebServer().apply { enqueue(MockResponse().setBody("ok")); enqueue(MockResponse().setBody("ok")); start() }
        http.newCall(Request.Builder().url(s.url("/v1/health")).header("Authorization", "Bearer t").build()).execute().use { assertEquals(200, it.code) }
        s.shutdown()
    }

    /**
     * 公网明文入口的匿名探活必须放行：AuthApi.healthy 探的就是 GET /v1/health、不带任何凭据（它只是问「这台在不在」）。
     * 拦截器以前连它一起拒，probeFail 就记成「网络不通」，界面于是把一条能用的入口报成不可达。
     * 这里用一个非本地域名，并用 dns 覆盖把它真连到本机 MockWebServer：LanOnly 不查 DNS，按主机名判它就是「公网明文」，
     * 所以测的确实是「公网明文地址上的匿名探活」，不是本机回环的漏网。OkHttp 对 IP 字面量不走自定义 Dns，端到端用例要用域名。
     */
    @Test fun anonymousHealthProbePassesOnPublicPlainHttp() {
        val toLocal = object : Dns {
            override fun lookup(hostname: String) = listOf(InetAddress.getByName("127.0.0.1"))
        }
        val s = MockWebServer().apply { enqueue(MockResponse().setBody("""{"ok":true}""")); start() }
        val pub = "http://public.example.test:" + s.port
        assertEquals("规则里这条地址就是公网明文", "public.example.test", LanOnly.refusedHost(pub))
        val http = OkHttpClient.Builder().dns(toLocal).proxy(Proxy.NO_PROXY).addInterceptor(LanOnly.interceptor).build()
        val probe = Request.Builder().url(pub + LanOnly.HEALTH_PATH).get().build()
        assertTrue("匿名探活的判据不能把 GET /v1/health 算成带凭据", LanOnly.isAnonymousProbe(probe))
        assertFalse(LanOnly.carriesCredentials(probe))
        http.newCall(probe).execute().use { assertEquals("匿名探活要能走到网络", 200, it.code) }
        s.shutdown()
    }

    /** 带凭据的明文公网请求照旧全拒（硬约束：令牌 / 设备凭据不出手机）——头、地址参数、请求体三条路都算 */
    @Test fun credentialedPlainHttpToPublicStillRefused() {
        val http = OkHttpClient.Builder().proxy(Proxy.NO_PROXY).addInterceptor(LanOnly.interceptor).build()
        val base = "http://8.8.8.8:18810"
        val body = """{"refresh_token":"r"}""".toRequestBody("application/json".toMediaType())
        val requests = listOf(
            Request.Builder().url(base + LanOnly.HEALTH_PATH).header("Authorization", "Bearer t").build(),
            Request.Builder().url(base + LanOnly.HEALTH_PATH).header("Cookie", "s=1").build(),
            Request.Builder().url(base + LanOnly.HEALTH_PATH).header("X-Platform-Token", "t").build(),
            Request.Builder().url("http://user:pass@8.8.8.8:18810" + LanOnly.HEALTH_PATH).build(),
            Request.Builder().url(base + LanOnly.HEALTH_PATH + "?sig=t").build(),
            Request.Builder().url(base + "/v1/files?access_token=t").build(),
            Request.Builder().url(base + "/v1/auth/refresh").post(body).build(),
        )
        for (req in requests) {
            assertTrue("带凭据的明文公网请求不许放过：$req", LanOnly.carriesCredentials(req))
            assertFalse(LanOnly.isAnonymousProbe(req))
            assertTrue("要抛 Refused：$req", runCatching { http.newCall(req).execute() }.exceptionOrNull() is LanOnly.Refused)
        }
    }

    @Test fun awaitReadsAndCancelsWithCoroutine() = runBlocking {
        val s = MockWebServer().apply {
            enqueue(MockResponse().setBody("hello"))
            enqueue(MockResponse().setSocketPolicy(SocketPolicy.NO_RESPONSE)) // 一直不回
            start()
        }
        val http = OkHttpClient()
        assertEquals("hello", http.newCall(Request.Builder().url(s.url("/a")).build()).await { it.body!!.string() })
        val call = http.newCall(Request.Builder().url(s.url("/b")).build())
        val job = async { call.await { it.body!!.string() } }
        delay(300)
        job.cancel()
        delay(200)
        assertTrue(call.isCanceled()) // 取消协程即取消请求，不会一直挂着
        s.shutdown()
    }
}
