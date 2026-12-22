// net/BulkRoute.kt：大文件换路——直连连续失败两次或 TLS 失败 / 超时就换回隧道（同一个会话、偏移不归零）；下载按尝试次数轮流选路。纯 Kotlin。
package dev.yoli.pam.net

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.IOException
import kotlinx.serialization.json.int
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive

class BulkRouteTest {
    private val direct = BulkBase("https://a.example", true)
    private val tunnel = BulkBase("https://a.example", false)

    @Test fun directFailsTwiceThenTunnel() {
        val f = BulkRoute.Failover(listOf(direct, tunnel))
        assertEquals(direct, f.current)
        assertFalse(f.failed(IOException("reset")))     // 第一次失败：还在直连上重试
        assertEquals(direct, f.current)
        assertTrue(f.failed(IOException("reset")))      // 连续第二次：换到隧道
        assertEquals(tunnel, f.current)
    }

    @Test fun successResetsTheStreak() {
        val f = BulkRoute.Failover(listOf(direct, tunnel))
        f.failed(IOException()); f.ok()
        assertFalse(f.failed(IOException()))            // 失败不连续：不换
        assertEquals(direct, f.current)
    }

    @Test fun tlsFailureAndTimeoutSwitchAtOnce() {
        assertTrue(BulkRoute.Failover(listOf(direct, tunnel)).failed(javax.net.ssl.SSLHandshakeException("x")))
        assertTrue(BulkRoute.Failover(listOf(direct, tunnel)).failed(java.net.SocketTimeoutException("x")))
    }

    @Test fun nonDirectSwitchesOnEveryFailure() {
        val other = BulkBase("https://b.example", false)
        val f = BulkRoute.Failover(listOf(tunnel, other))
        assertTrue(f.failed(IOException()))
        assertEquals(other, f.current)
    }

    @Test fun downloadPickGivesDirectTwoTriesThenTunnel() {
        val l = listOf(direct, tunnel)
        assertEquals(listOf(direct, direct, tunnel, direct, direct, tunnel), (0..5).map { BulkRoute.pick(l, it) })
        assertEquals(listOf(tunnel, tunnel), (0..1).map { BulkRoute.pick(listOf(tunnel), it) }) // 没有直连入口：一直是原来的路
    }

    @Test fun secondConnectionRetriesThenFallsBackToChatTunnel() {
        val conn = BulkBase(BulkRoute.CONN_BASE, false, conn = true)
        val chat = BulkBase("https://a.example", false)
        val f = BulkRoute.Failover(listOf(conn, chat))
        assertFalse(f.failed(IOException("reset")))     // 第二条连接断了：同一条再取票重连，偏移不动
        assertEquals(conn, f.current)
        assertTrue(f.failed(IOException("reset")))      // 连续第二次：换到聊天隧道
        assertEquals(chat, f.current)
        assertEquals("conn", conn.header); assertEquals("1", direct.header); assertEquals(null, chat.header)
        assertEquals(listOf(conn, conn, chat), (0..2).map { BulkRoute.pick(listOf(conn, chat), it) })
    }

    /** 共享用例 proto/vectors/bulk_route.json（web / macOS 读同一份）：换路只往后走、到隧道为止，不回绕（S07-F3）。单测工作目录是 android/app */
    @Test fun sharedVectors() {
        val vec = kotlinx.serialization.json.Json.parseToJsonElement(java.io.File("../../proto/vectors/bulk_route.json").readText()).jsonObject
        for (c in vec["cases"]!!.jsonArray.map { it.jsonObject }) {
            val input = c["input"]!!.jsonObject
            val bases = input["bases"]!!.jsonArray.map { it.jsonPrimitive.content }.map { k ->
                when (k) { "direct" -> direct; "conn" -> BulkBase(BulkRoute.CONN_BASE, false, conn = true); else -> tunnel }
            }
            val f = BulkRoute.Failover(bases)
            val got = input["events"]!!.jsonArray.map { it.jsonPrimitive.content }.map { e ->
                when (e) { "ok" -> f.ok(); "hard" -> f.failed(java.net.SocketTimeoutException()); else -> f.failed(IOException()) }
                f.index.coerceAtMost(bases.size - 1)
            }
            assertEquals(c["name"]!!.jsonPrimitive.content, c["expect"]!!.jsonArray.map { it.jsonPrimitive.int }, got)
        }
    }

    @Test fun busyWaitFollowsRetryAfter() {
        assertEquals(3000L, BulkRoute.busyWaitMs("3"))
        assertEquals(2000L, BulkRoute.busyWaitMs(null))
        assertEquals(2000L, BulkRoute.busyWaitMs("abc"))
        assertEquals(1000L, BulkRoute.busyWaitMs("0"))
        assertEquals(30000L, BulkRoute.busyWaitMs("999"))
    }
}
