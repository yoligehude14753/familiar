// RC6 跨端网络契约回归（纯 JVM / MockWebServer；本机不跑 Gradle，daheng 跑 testCnDebugUnitTest 收集）。
// 钉住：公网明文只放行“匿名 GET /v1/health”，任何凭据载体都不算匿名；
// AuthApi.healthy 实际发出去的探活确实没有认证头/查询参数；本地策略拒绝归 REFUSED、不进盲连池；
// 401/403/5xx 的登录态分类与网络诊断分离。
package dev.yoli.pam.net

import kotlinx.coroutines.runBlocking
import okhttp3.Dns
import okhttp3.Interceptor
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.net.InetAddress

class Rc6NetContractTest {
    private val publicBase = "http://public.example.test:18810"
    private val json = "application/json".toMediaType()

    private fun get(url: String) = Request.Builder().url(url).get().build()

    @Test fun anonymousProbeRequiresExactGetHealthWithoutAnyCredentialCarrier() {
        assertTrue(LanOnly.isAnonymousProbe(get(publicBase + "/v1/health")))
        assertFalse(LanOnly.carriesCredentials(get(publicBase + "/v1/health")))

        // 不是 GET / 不是 /v1/health / 带查询串（哪怕不含令牌）都不是匿名探活。
        assertFalse(LanOnly.isAnonymousProbe(Request.Builder().url(publicBase + "/v1/health")
            .post("{}".toRequestBody(json)).build()))
        for (url in listOf(
            publicBase + "/v1/healthz", publicBase + "/v1/health/x", publicBase + "/v2/health",
            publicBase + "/v1/health?probe=1", publicBase + "/v1/auth/refresh", publicBase + "/v1/files",
        )) assertFalse("只认唯一的 GET /v1/health：$url", LanOnly.isAnonymousProbe(get(url)))

        // 令牌可能藏在认证头、任意带 token/secret/auth/cookie 的头、userinfo、查询参数、请求体或 auth 路由里。
        val withHeader = listOf(
            "Authorization", "Proxy-Authorization", "Cookie", "X-Platform-Token", "X-Device-Secret",
            "X-Api-Key", "X-Session-Auth",
        ).map { name -> Request.Builder().url(publicBase + "/v1/health").header(name, "secret-value").get().build() }
        val withQuery = listOf(
            "access_token=t", "refresh_token=t", "auth_token=t", "token=t", "device_secret=s",
            "pairing_token=p", "ticket=t", "session=s", "password=p", "sig=s", "api_key=k",
            "apikey=k", "access_key=k", "my_token=t", "client_secret=s",
        ).map { get(publicBase + "/v1/health?$it") }
        val userInfo = Request.Builder().url("http://user:pass@public.example.test:18810/v1/health").get().build()
        val authRoute = get(publicBase + "/v1/auth/refresh")
        val postHealth = Request.Builder().url(publicBase + "/v1/health")
            .post("""{"refresh_token":"r"}""".toRequestBody(json)).build()
        for (req in withHeader + withQuery + listOf(userInfo, authRoute, postHealth)) {
            assertTrue("凭据载体必须识别：$req", LanOnly.carriesCredentials(req))
            assertFalse("带凭据的请求绝不能冒充匿名探活：$req", LanOnly.isAnonymousProbe(req))
        }
    }

    @Test fun healthyProbeOnPublicPlainHttpSendsNoHeadersOrQuery() = runBlocking {
        // 用非本地域名 + DNS 覆盖连到本机 MockWebServer：LanOnly 按主机名仍判定是公网明文。
        val toLocal = object : Dns {
            override fun lookup(hostname: String) = listOf(InetAddress.getByName("127.0.0.1"))
        }
        val server = MockWebServer()
        server.enqueue(MockResponse().setBody("""{"ok":true}"""))
        server.start()
        val pub = "http://public.example.test:${server.port}"
        val client = OkHttpClient.Builder().proxy(java.net.Proxy.NO_PROXY).dns(toLocal).addInterceptor(LanOnly.interceptor).build()
        AuthApi.stats.clear()
        AuthApi.probeFail.clear()
        try {
            assertEquals("这条地址在规则里是公网明文", "public.example.test", LanOnly.refusedHost(pub))
            assertEquals("匿名 health 应被放行并选中", pub, AuthApi(client).pick(listOf(pub)))
            val recorded = server.takeRequest()
            assertEquals("GET", recorded.method)
            assertEquals("/v1/health", recorded.path) // path 含 query：等于证明既无 query 也无额外路径
            assertNull(recorded.getHeader("Authorization"))
            assertNull(recorded.getHeader("Proxy-Authorization"))
            assertNull(recorded.getHeader("Cookie"))
            val credentialLike = recorded.headers.names().map { it.lowercase() }
                .filter { it == "authorization" || it == "proxy-authorization" || it == "cookie" ||
                    it.contains("token") || it.contains("secret") || it.contains("auth") || it.contains("api-key") || it.contains("apikey") }
            assertTrue("匿名探活不许携带任何凭据头，实际：$credentialLike", credentialLike.isEmpty())
            assertNull("探通后不留失败原因", AuthApi.probeReason(pub))
        } finally {
            server.shutdown()
            AuthApi.stats.clear()
            AuthApi.probeFail.clear()
        }
    }

    @Test fun policyRefusalIsNotNetworkUnreachableAndNeverEntersBlindRace() = runBlocking {
        val url = "http://public.example.test:18810"
        // 模拟请求被 LanOnly 本地策略拒绝：healthy 必须记 REFUSED，而不是 UNREACHABLE/TIMEOUT。
        val refusing = OkHttpClient.Builder().proxy(java.net.Proxy.NO_PROXY).addInterceptor(Interceptor { throw LanOnly.Refused("public.example.test") }).build()
        AuthApi.stats.clear()
        AuthApi.probeFail.clear()
        try {
            assertNull(AuthApi(refusing).pick(listOf(url)))
            assertEquals(RouteDiag.REFUSED, AuthApi.probeReason(url))
            assertNotEquals(RouteDiag.UNREACHABLE, AuthApi.probeReason(url))
            assertNotEquals(RouteDiag.TIMEOUT, AuthApi.probeReason(url))
            assertEquals(RouteDiag.REFUSED, RouteDiag.reasonOf(LanOnly.Refused("public.example.test")))
            val tried = listOf(RouteTry(url, "public", RouteDiag.reasonOf(LanOnly.Refused("public.example.test"))))
            assertNull("已经有结论的策略拒绝不参加 EntryRace 盲连", EntryRace.blindPick(tried, RouteStats(), 0))
        } finally {
            AuthApi.stats.clear()
            AuthApi.probeFail.clear()
        }

        // 凭据/权限错误不因为明文字段或 5xx 被混成同类：401 才 AuthN，403 AuthZ，5xx Other。
        assertEquals(ApiFailure.AuthN, ApiError.classify(401, "token_expired"))
        assertEquals(ApiFailure.AuthZ, ApiError.classify(403, "fence_denied"))
        assertEquals(ApiFailure.Other, ApiError.classify(503))
        assertEquals(ApiFailure.Other, ApiError.classify(429))
        assertTrue(ApiError.joinRequired(503))
        assertFalse("403 是授权拒绝，不是重新登录", ApiError.joinRequired(403))
        assertFalse(ApiError.isAuthN(403, "role_insufficient"))
    }

    @Test fun interceptorRefusesCredentialedHealthButKeepsAnonymousProbeAndLocalHosts() {
        val http = OkHttpClient.Builder().addInterceptor(LanOnly.interceptor).build()
        val healthWithToken = Request.Builder().url(publicBase + "/v1/health")
            .header("Authorization", "Bearer t").get().build()
        assertTrue(runCatching { http.newCall(healthWithToken).execute() }.exceptionOrNull() is LanOnly.Refused)

        val publicPlainWithQuery = get(publicBase + "/v1/health?probe=1")
        assertFalse(LanOnly.isAnonymousProbe(publicPlainWithQuery))
        assertTrue(runCatching { http.newCall(publicPlainWithQuery).execute() }.exceptionOrNull() is LanOnly.Refused)

        // 私网 / 本机明文入口不受限（不实际发请求，只看规则）。
        assertNull(LanOnly.refusedHost("http://192.168.1.10:18810/v1/files"))
        assertNull(LanOnly.refusedHost("http://127.0.0.1:18810/v1/files"))
        assertNull(LanOnly.refusedHost("https://core.example.org/v1/health"))
        // 未知方案与解析不了的字符串不归明文规则放行；这里确保非 http 公网不算本地。
        assertEquals("core.example.org", LanOnly.refusedHost("http://core.example.org/v1/health"))
    }
}
