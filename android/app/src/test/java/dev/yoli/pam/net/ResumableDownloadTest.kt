// net/ResumableDownload.kt：产物下载的断点续传（MockWebServer 扮演 Core 的 /v1/artifacts/<id>/file，行为同 aiohttp FileResponse：Range → 206，If-Range 对不上 → 200 整份）。
// 验：中途断开后带 Range / If-Range 接着下、不从头；每断一次只要有进展就不扣次数（连断五次也能下完）；
// 一个字节都没进展连续 maxStalls 次才放弃且保留 .part；服务端文件变了（If-Range 对不上）从头覆盖、不拼坏；服务端不认 Range（200）从头写；
// 隧道回应不带 Content-Length 时的半截回应算「断了」不算「大小不对」；401 / 404 不重试；5xx 重试；416 满了收尾 / 不满重下；大小对不上丢掉 .part 报 Size。
package dev.yoli.pam.net

import okhttp3.OkHttpClient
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
import org.junit.Assert.fail
import org.junit.Before
import org.junit.Test
import java.io.File
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.TimeUnit

class ResumableDownloadTest {
    private val server = MockWebServer()
    private val http = OkHttpClient.Builder().readTimeout(5, TimeUnit.SECONDS).build()
    private var data = ByteArray(800_000) { (it * 31 % 253).toByte() }
    private val ranges = CopyOnWriteArrayList<String?>()
    private val ifRanges = CopyOnWriteArrayList<String?>()
    private val sleeps = mutableListOf<Long>()
    private val progress = mutableListOf<Triple<Long, Long, Boolean>>()
    private lateinit var dir: File
    private lateinit var part: File
    private var lastModified = "Mon, 16 Nov 2026 08:00:00 GMT"

    @Before fun up() { dir = File.createTempFile("rd-", "").also { it.delete(); it.mkdirs() }; part = File(dir, "v1.mp4.part") }
    @After fun down() { dir.deleteRecursively(); server.shutdown() }

    private fun policy(maxStalls: Int = 6) = ResumableDownload.Policy(maxStalls = maxStalls, sleep = { sleeps += it })
    private fun run(size: Long = data.size.toLong(), exact: Boolean = true, pol: ResumableDownload.Policy = policy()) =
        ResumableDownload.run(http, "tok", part, size, exact, pol, url = { server.url("/v1/artifacts/art_1/file").toString() }) { d, t, r -> progress += Triple(d, t, r) }

    /** [cuts]：前几条请求回应发到一半就断；[contentLength]=false 模拟隧道（回应不带 Content-Length，靠连接收尾） */
    private fun serve(cuts: Int = 0, honorRange: Boolean = true, code: ((Int) -> Int?)? = null) {
        var n = 0
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                val idx = n++
                val range = request.getHeader("Range"); ranges += range; ifRanges += request.getHeader("If-Range")
                code?.invoke(idx)?.let { return MockResponse().setResponseCode(it) }
                val from = range?.removePrefix("bytes=")?.removeSuffix("-")?.toIntOrNull()
                val ifOk = request.getHeader("If-Range")?.let { it == lastModified } ?: true
                val r = if (from != null && honorRange && ifOk) {
                    if (from >= data.size) return MockResponse().setResponseCode(416).setHeader("Content-Range", "bytes */${data.size}")
                    MockResponse().setResponseCode(206).setHeader("Content-Range", "bytes $from-${data.size - 1}/${data.size}")
                        .setBody(Buffer().write(data, from, data.size - from))
                } else MockResponse().setBody(Buffer().write(data))
                r.setHeader("Last-Modified", lastModified)
                if (idx < cuts) r.socketPolicy = SocketPolicy.DISCONNECT_DURING_RESPONSE_BODY
                return r
            }
        }
    }

    @Test fun directRequestCarriesBulkHeader() {
        serve()
        ResumableDownload.run(http, "tok", part, data.size.toLong(), true, policy(), url = { server.url("/v1/artifacts/art_1/file").toString() }, direct = { true })
        assertEquals("1", server.takeRequest().getHeader(BulkRoute.HEADER)) // 直连的请求带 X-Pam-Bulk，Tunnel 拦截器据此放行
        assertArrayEquals(data, part.readBytes())
    }

    @Test fun fullDownloadInOneGo() {
        serve()
        val r = run()
        assertArrayEquals(data, part.readBytes())
        assertEquals(1, r.attempts); assertEquals(0, r.resumes)
        assertEquals(listOf<String?>(null), ranges.toList())
        assertFalse(File(part.path + ".v").exists())
    }

    @Test fun resumesWithRangeAndIfRangeAfterCut() {
        serve(cuts = 1)
        val r = run()
        assertArrayEquals(data, part.readBytes())
        assertEquals(2, r.attempts); assertEquals(1, r.resumes)
        assertNull(ranges[0]); assertTrue(ranges[1]!!.startsWith("bytes=") && ranges[1] != "bytes=0-")
        assertEquals(lastModified, ifRanges[1])
        // 断了之后回调 retrying = true，下完前有过 retrying=false 的进度
        assertTrue(progress.any { it.third }); assertTrue(progress.any { !it.third })
    }

    @Test fun repeatedCutsWithProgressAreNotCounted() {
        serve(cuts = 5)
        val r = run(pol = policy(maxStalls = 2)) // 即使只许两次「没进展」，五次有进展的断开也不算数
        assertArrayEquals(data, part.readBytes())
        assertEquals(6, r.attempts); assertEquals(5, r.resumes)
        assertTrue("有进展时不退避", sleeps.isEmpty())
    }

    @Test fun givesUpAfterMaxStallsWithoutProgress() {
        server.dispatcher = object : Dispatcher() { override fun dispatch(request: RecordedRequest) = MockResponse().setResponseCode(503) }
        try { run(pol = policy(maxStalls = 3)); fail() } catch (e: FileTransfer.DownloadException) { assertEquals(FileTransfer.Reason.Network, e.reason) }
        assertEquals(3, server.requestCount)
        assertEquals(listOf(500L, 1000L), sleeps) // 指数退避，第三次失败直接放弃
    }

    @Test fun keepsPartWhenGivingUpAndResumesLater() {
        serve(cuts = 1)
        // 第一轮：第一条回应下半截就断，之后全 503 → 放弃，part 留着
        var n = 0
        val inner = server.dispatcher
        server.dispatcher = object : Dispatcher() { override fun dispatch(request: RecordedRequest) = if (n++ == 0) inner.dispatch(request) else MockResponse().setResponseCode(503) }
        try { run(pol = policy(maxStalls = 2)); fail() } catch (_: FileTransfer.DownloadException) {}
        val kept = part.length(); assertTrue(kept > 0 && kept < data.size)
        serve()
        run()
        assertArrayEquals(data, part.readBytes())
        assertEquals("bytes=$kept-", ranges.last())
    }

    @Test fun changedFileRestartsInsteadOfSplicing() {
        serve(cuts = 1)
        var n = 0
        val inner = server.dispatcher
        server.dispatcher = object : Dispatcher() { override fun dispatch(request: RecordedRequest): MockResponse {
            if (n++ == 1) { data = ByteArray(data.size) { (it * 7 % 251).toByte() }; lastModified = "Mon, 16 Nov 2026 09:00:00 GMT" } // 第一次断开之后文件被改写
            return inner.dispatch(request)
        } }
        run()
        assertArrayEquals("不能把新旧两份拼在一起", data, part.readBytes())
    }

    @Test fun serverIgnoringRangeRestartsFromZero() {
        serve(cuts = 1, honorRange = false)
        run()
        assertArrayEquals(data, part.readBytes())
    }

    @Test fun shortBodyWithoutContentLengthIsACutNotSizeError() {
        // 回应用 chunked（不带 Content-Length），发到一半断；卡片 size 是对的 → 接着下，不是 Size 错
        var n = 0
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                val range = request.getHeader("Range"); ranges += range
                val from = range?.removePrefix("bytes=")?.removeSuffix("-")?.toIntOrNull() ?: 0
                val body = Buffer().write(data, from, data.size - from)
                return if (n++ == 0) MockResponse().setChunkedBody(body, 4096).setHeader("Last-Modified", lastModified).apply { socketPolicy = SocketPolicy.DISCONNECT_DURING_RESPONSE_BODY }
                else MockResponse().setResponseCode(if (from > 0) 206 else 200).apply { if (from > 0) setHeader("Content-Range", "bytes $from-${data.size - 1}/${data.size}") }.setChunkedBody(body, 4096)
            }
        }
        run()
        assertArrayEquals(data, part.readBytes())
        assertEquals(2, ranges.size)
    }

    @Test fun authAndGoneAreNotRetried() {
        serve(code = { 401 })
        try { run(); fail() } catch (e: FileTransfer.DownloadException) { assertEquals(FileTransfer.Reason.Auth, e.reason) }
        assertEquals(1, server.requestCount)
        serve(code = { 404 })
        try { run(); fail() } catch (e: FileTransfer.DownloadException) { assertEquals(FileTransfer.Reason.Gone, e.reason) }
    }

    @Test fun serverErrorsAreRetried() {
        serve(code = { if (it < 2) 502 else null })
        run()
        assertArrayEquals(data, part.readBytes())
        assertEquals(3, server.requestCount)
    }

    @Test fun completePartFinishesOn416() {
        part.writeBytes(data); File(part.path + ".v").writeText(lastModified)
        serve(code = null)
        // 卡片 size 不给（<=0）时要靠 416 判断：Content-Range */total 与 part 长度相等就收尾
        run(size = 0)
        assertArrayEquals(data, part.readBytes())
    }

    @Test fun oversizedPartIsDiscarded() {
        part.writeBytes(ByteArray(data.size + 100)); File(part.path + ".v").writeText(lastModified)
        serve()
        run()
        assertArrayEquals(data, part.readBytes())
    }

    @Test fun sizeMismatchDropsPartAndReportsSize() {
        serve()
        try { run(size = data.size + 5L); fail() } catch (e: FileTransfer.DownloadException) { assertEquals(FileTransfer.Reason.Size, e.reason) }
        assertFalse(part.exists())
    }

    @Test fun inexactSkipsSizeCheck() {
        serve()
        run(size = 1, exact = false)
        assertArrayEquals(data, part.readBytes())
    }

    @Test fun givesUpAfterTotalTimeout() {
        var t = 0L
        val pol = ResumableDownload.Policy(maxTotalMs = 1000, sleep = { t += 700 }, now = { t })
        server.dispatcher = object : Dispatcher() { override fun dispatch(request: RecordedRequest) = MockResponse().setResponseCode(503) }
        try { run(pol = pol); fail() } catch (e: java.io.IOException) {}
        assertTrue(server.requestCount in 2..3)
    }
}
