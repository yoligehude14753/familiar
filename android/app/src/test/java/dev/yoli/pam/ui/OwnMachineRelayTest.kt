// 「用我自己的机器」的中继与健康检查：非 2xx、404、429 这些不读包体的路径也要把响应关掉，连接不能一直占在池里（ui/OwnMachineScreen.kt）。
package dev.yoli.pam.ui

import kotlinx.coroutines.runBlocking
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test

class OwnMachineRelayTest {
    private fun client() = OkHttpClient()

    private fun idle(c: OkHttpClient) = c.connectionPool.idleConnectionCount()

    @Test fun joinRateLimitedAndServerErrorReleaseTheConnection() = runBlocking {
        MockWebServer().use { s ->
            val c = client()
            s.enqueue(MockResponse().setResponseCode(429).setBody("slow down"))
            try { relayJoin(c, s.url("/").toString().trimEnd('/')); fail() } catch (e: IllegalStateException) { assertEquals("rate_limited", e.message) }
            assertEquals(1, idle(c)) // 响应关了，连接回到池里
            s.enqueue(MockResponse().setResponseCode(500).setBody("oops"))
            try { relayJoin(c, s.url("/").toString().trimEnd('/')); fail() } catch (e: IllegalStateException) { assertEquals("join 500", e.message) }
            assertEquals(1, idle(c)) // 复用同一条，没有越攒越多
            assertEquals(1, c.connectionPool.connectionCount())
        }
    }

    @Test fun waitNotFoundAndHealthCodesReleaseTheConnection() = runBlocking {
        MockWebServer().use { s ->
            val c = client()
            val base = s.url("/").toString().trimEnd('/')
            s.enqueue(MockResponse().setResponseCode(404).setBody("{\"status\":\"not_found\"}"))
            assertTrue(relayWait(c, "abc", base) is OmWait.NotFound)
            assertEquals(1, idle(c))
            s.enqueue(MockResponse().setResponseCode(503).setBody("down"))
            assertEquals(OmMark.BAD, probeHealth(c, base))
            assertEquals(1, idle(c))
            s.enqueue(MockResponse().setResponseCode(200).setBody("ok"))
            assertEquals(OmMark.OK, probeHealth(c, base))
            assertEquals(1, idle(c))
            assertEquals(1, c.connectionPool.connectionCount())
        }
    }
}
