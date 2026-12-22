// ota/ApkDownload.kt：安装包下载的断点续传和退避重试（MockWebServer 扮演 Core 的 /v1/app/<file>）。
// 验：下到一半断开后带 Range 接着下、不从头；服务端不认 Range（回 200）时从头覆盖；一直失败按 2→60 s 退避、到次数放弃且保留已下部分；
// 已下完的 .part 不再发请求；sha256 不对整份重下且只重下一次；416 丢掉半截重来。
package dev.yoli.pam

import dev.yoli.pam.ota.ApkDownload
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import okhttp3.mockwebserver.SocketPolicy
import okio.Buffer
import org.junit.After
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.io.File
import java.security.MessageDigest
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.TimeUnit

class ApkDownloadTest {
    private val server = MockWebServer()
    private val http = OkHttpClient.Builder().readTimeout(5, TimeUnit.SECONDS).build()
    private val data = ByteArray(600_000) { (it * 31 % 253).toByte() }
    private val sum = MessageDigest.getInstance("SHA-256").digest(data).joinToString("") { "%02x".format(it) }
    private val ranges = CopyOnWriteArrayList<String?>()
    private val sleeps = mutableListOf<Long>()
    private lateinit var part: File

    @Before fun up() { part = File.createTempFile("update-", ".apk.part").also { it.delete() } }
    @After fun down() { part.delete(); server.shutdown() }

    private fun req() = Request.Builder().url(server.url("/v1/app/android-cn.apk")).build()
    private fun run(size: Long = data.size.toLong(), sha: String = sum, onState: (Long, Boolean) -> Unit = { _, _ -> }) =
        ApkDownload.run(http, { req() }, part, size, sha, sleep = { sleeps += it }, onState = onState)

    /** 像 Core 的 FileResponse：带 Range 回 206 + Content-Range；[cutFirst] 时第一条不带 Range 的请求发到一半就断 */
    private fun serve(cutFirst: Boolean = false, honorRange: Boolean = true) {
        var cut = cutFirst
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                val range = request.getHeader("Range")
                ranges += range
                val from = range?.removePrefix("bytes=")?.removeSuffix("-")?.toIntOrNull()
                if (from != null && honorRange) {
                    return MockResponse().setResponseCode(206).setHeader("Content-Range", "bytes $from-${data.size - 1}/${data.size}")
                        .setBody(Buffer().write(data, from, data.size - from))
                }
                val r = MockResponse().setBody(Buffer().write(data))
                if (cut) { cut = false; r.socketPolicy = SocketPolicy.DISCONNECT_DURING_RESPONSE_BODY }
                return r
            }
        }
        server.start()
    }

    @Test fun resumesWithRangeAfterDisconnect() {
        serve(cutFirst = true)
        val states = mutableListOf<Pair<Long, Boolean>>()
        assertTrue(run { b, w -> states += b to w })
        assertArrayEquals(data, part.readBytes())
        assertEquals(2, ranges.size)
        assertNull(ranges[0])
        val from = ranges[1]!!.removePrefix("bytes=").removeSuffix("-").toLong()
        assertTrue("续传起点 $from", from in 1 until data.size) // 接着已下的部分，不是从头
        assertEquals(listOf(2_000L), sleeps) // 断了一次，等 2 s 就接着下
        val waiting = states.single { it.second } // 等重试时界面拿到「中断、正在继续」和当时的进度
        assertEquals(from, waiting.first)
        assertEquals(data.size.toLong(), states.last().first)
    }

    @Test fun serverIgnoringRangeRestartsFromZero() {
        serve(honorRange = false)
        part.writeBytes(ByteArray(1000) { 7 }) // 上次留下的半截（内容不对也无所谓：回 200 就整份覆盖）
        assertTrue(run())
        assertArrayEquals(data, part.readBytes())
        assertEquals(listOf<String?>("bytes=1000-"), ranges.toList())
    }

    @Test fun completePartIsVerifiedWithoutRequest() {
        serve()
        part.writeBytes(data)
        assertTrue(run())
        assertEquals(0, server.requestCount)
    }

    @Test fun givesUpAfterBackoffAndKeepsPart() {
        server.dispatcher = object : Dispatcher() { override fun dispatch(request: RecordedRequest) = MockResponse().setResponseCode(503) }
        server.start()
        part.writeBytes(data.copyOfRange(0, 1234))
        assertFalse(run())
        assertEquals(listOf(2_000L, 4_000L, 8_000L, 16_000L, 32_000L, 60_000L), sleeps) // 不是几秒一次无限重试
        assertEquals(ApkDownload.MAX_STALLS + 1, server.requestCount)
        assertEquals(1234L, part.length()) // 已下的部分留着，下次接着下
    }

    @Test fun shaMismatchRedownloadsOnceThenFails() {
        serve()
        assertFalse(run(sha = "00".repeat(32)))
        assertEquals(listOf<String?>(null, null), ranges.toList()) // 整份重下一次（不带 Range），再不对就停
        assertFalse(part.exists())
    }

    @Test fun manifestWithoutSha256IsRefused() {
        assertFalse(run(sha = ""))
        assertFalse(run(sha = "abc"))
        assertEquals(0, ranges.size) // 不发请求
        assertFalse(part.exists())
        assertTrue(ApkDownload.verifiable(sum) && ApkDownload.verifiable(sum.uppercase()) && !ApkDownload.verifiable("z".repeat(64)))
    }

    @Test fun rangeNotSatisfiableDropsPart() {
        var first = true
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse =
                if (first && request.getHeader("Range") != null) { first = false; MockResponse().setResponseCode(416) } else MockResponse().setBody(Buffer().write(data))
        }
        server.start()
        part.writeBytes(ByteArray(2000))
        assertTrue(run(size = 0)) // manifest 没给大小：半截文件对不对只能问服务端
        assertArrayEquals(data, part.readBytes())
    }

    @Test fun helpers() {
        assertEquals(listOf(2_000L, 4_000L, 8_000L, 16_000L, 32_000L, 60_000L, 60_000L), (1..7).map(ApkDownload::backoffMs))
        assertEquals(0, ApkDownload.percent(0, 117_835_803)); assertEquals(50, ApkDownload.percent(58_917_902, 117_835_803))
        assertEquals(100, ApkDownload.percent(117_835_803, 117_835_803)); assertNull(ApkDownload.percent(10, 0))
        assertEquals(1000L, ApkDownload.rangeStart("bytes 1000-599999/600000")); assertEquals(-1L, ApkDownload.rangeStart(null)); assertEquals(-1L, ApkDownload.rangeStart("items 0-1/2"))
    }
}
