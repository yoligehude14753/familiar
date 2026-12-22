// 服务器识别的一次听写（voice/ServerDictationEngine）：假连接 + 假录音源，虚拟时钟。
// 帧格式、partial 写进框、Core 判说完就停、用户点停、忙 / 不可用报原因（由输入栏换本机）、只有 code 的错误帧映射、start 返回之前不送音频、
// 就绪回调、Core 模型没下好时回调进度（不算失败）、中途断了已认出的字留着、取消。
package dev.yoli.pam

import dev.yoli.pam.net.RpcException
import dev.yoli.pam.proto.Frame
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.voice.AsrRoute
import dev.yoli.pam.voice.DictationEngine
import dev.yoli.pam.voice.ServerDictationEngine
import dev.yoli.pam.voice.VoiceInput.Why
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.JsonObject
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

@OptIn(ExperimentalCoroutinesApi::class)
class ServerDictationEngineTest {
    private class Rec : DictationEngine.Callback {
        val partials = mutableListOf<String>()
        var done: String? = null
        var failed: Why? = null
        var finishing = false
        var ready = false
        var coreModel: AsrRoute.CoreModel? = null
        /** 回调发生的顺序（就绪 / 部分结果 / 完成），验「就绪在第一块音频之前」 */
        val events = mutableListOf<String>()
        override fun onReady() { ready = true; events += "ready" }
        override fun onCoreModel(model: AsrRoute.CoreModel) { coreModel = model; events += "core_model" }
        override fun onPartial(text: String) { partials += text }
        override fun onLevel(rmsDb: Float) {}
        override fun onFinishing() { finishing = true }
        override fun onDone(text: String) { done = text }
        override fun onFailed(why: Why) { failed = why }
    }

    /** 假 Core：start 回 id；每收到一块音频调 [onChunk]（第几块）决定推什么帧；finish 回 [finalText] */
    private class FakeLink(val startError: String? = null, val finalText: String? = "最终文字", val startModel: JsonObject? = null,
                          /** 不为 null 时 start 一直等到它完成才返回 */
                          val startGate: kotlinx.coroutines.CompletableDeferred<Unit>? = null) : ServerDictationEngine.Link {
        val calls = mutableListOf<String>()
        val chunks = mutableListOf<ByteArray>()
        val bus = MutableSharedFlow<Frame.Voice>(extraBufferCapacity = 64)
        var onChunk: (Int) -> Unit = {}
        var sendOk = true
        override val frames = bus
        override suspend fun request(method: String, params: JsonObject): JsonObject {
            calls += method
            return when (method) {
                "voice.dictation.start" -> {
                    startGate?.await()
                    startError?.let { throw RpcException(it, shown = it, model = startModel) }
                    assertEquals(null, params["partial"]) // 不再带 partial（一律流式）
                    jsonOf("dictation_id" to "d1", "stream_no" to 7)
                }
                "voice.dictation.finish" -> finalText?.let { jsonOf("text" to it, "backend" to "server") } ?: throw RpcException("internal", shown = "x")
                else -> jsonOf()
            }
        }
        override fun sendBinary(b: ByteArray): Boolean {
            if (!sendOk) return false
            chunks += b; onChunk(chunks.size); return true
        }
        fun partial(text: String, endpoint: Boolean = false, id: String = "d1") {
            bus.tryEmit(Frame.Voice("voice.transcript", id, jsonOf("type" to "voice.transcript", "id" to id, "text" to text, "endpoint" to if (endpoint) true else null)))
        }
        /** voice.error 帧：只有 code，没有 message */
        fun error(code: String = "engine_failed") { bus.tryEmit(Frame.Voice("voice.error", "d1", jsonOf("type" to "voice.error", "id" to "d1", "error" to jsonOf("code" to code)))) }
    }

    /** 假录音源：给 [chunks] 块 100 ms 的样本后读到头（0）；[failAt] 那块报错 */
    private class FakePcm(val chunks: Int = 50, val failAt: Int = -1) : ServerDictationEngine.Pcm {
        var reads = 0; var closed = false
        override fun read(buf: ShortArray): Int {
            reads++
            if (reads == failAt) return -1
            if (reads > chunks) return 0
            for (i in buf.indices) buf[i] = (reads % 100).toShort()
            return buf.size
        }
        override fun close() { closed = true }
    }

    private fun TestScope.engine(link: FakeLink, rec: Rec, pcm: FakePcm? = FakePcm()): ServerDictationEngine {
        val d = StandardTestDispatcher(testScheduler)
        return ServerDictationEngine(link, this, rec, mic = { pcm }, post = { it() }, io = d)
    }

    @Test fun frameIsTagStreamNoThenLittleEndianPcm() {
        val f = ServerDictationEngine.frame(0x01020304, shortArrayOf(1, -2, 0x1234), 2)
        assertArrayEquals(byteArrayOf(0x56, 1, 2, 3, 4, 1, 0, 0xFE.toByte(), 0xFF.toByte()), f)
    }

    @Test fun partialsThenEndpointStopsAndFinishGivesFinalText() = runTest {
        val link = FakeLink(); val rec = Rec(); val pcm = FakePcm()
        link.onChunk = { n -> when (n) { 3 -> link.partial("帮我"); 5 -> link.partial("帮我查天气"); 8 -> link.partial("帮我查天气", endpoint = true) } }
        engine(link, rec, pcm).start(); advanceUntilIdle()
        assertEquals(listOf("帮我", "帮我查天气"), rec.partials)
        assertEquals("最终文字", rec.done)
        assertTrue(rec.finishing)
        assertTrue("endpoint 之后很快停（${link.chunks.size} 块）", link.chunks.size in 8..9)
        assertEquals(listOf("voice.dictation.start", "voice.dictation.finish"), link.calls)
        assertTrue(pcm.closed)
        assertEquals(5 + 2 * ServerDictationEngine.CHUNK, link.chunks[0].size)
        assertEquals(7, link.chunks[0][4].toInt())
    }

    @Test fun otherDictationsFramesAreIgnored() = runTest {
        val link = FakeLink(); val rec = Rec()
        link.onChunk = { n -> if (n == 2) link.partial("别人的", endpoint = true, id = "d9") }
        engine(link, rec, FakePcm(chunks = 5)).start(); advanceUntilIdle()
        assertEquals(emptyList<String>(), rec.partials)
        assertEquals(5, link.chunks.size)
        assertEquals("最终文字", rec.done)
    }

    @Test fun userStopFinishes() = runTest {
        val link = FakeLink(); val rec = Rec()
        lateinit var e: ServerDictationEngine
        link.onChunk = { n -> if (n == 2) link.partial("你好"); if (n == 4) e.stop() }
        e = engine(link, rec); e.start(); advanceUntilIdle()
        assertEquals(4, link.chunks.size)
        assertEquals("最终文字", rec.done)
    }

    @Test fun emptyFinalFallsBackToLastPartialOrNoSpeech() = runTest {
        val link = FakeLink(finalText = ""); val rec = Rec()
        link.onChunk = { n -> if (n == 2) link.partial("半句") }
        engine(link, rec, FakePcm(chunks = 3)).start(); advanceUntilIdle()
        assertEquals("半句", rec.done)
        val rec2 = Rec()
        engine(FakeLink(finalText = ""), rec2, FakePcm(chunks = 3)).start(); advanceUntilIdle()
        assertEquals(Why.NoSpeech, rec2.failed)
    }

    @Test fun busyAndUnavailableReportReasonsWithoutOpeningMic() = runTest {
        var opened = 0
        for ((code, why) in listOf("busy" to Why.ServerBusy, "not_available" to Why.ServerDown, "offline" to Why.ServerDown, "timeout" to Why.ServerDown)) {
            val rec = Rec()
            ServerDictationEngine(FakeLink(startError = code), this, rec, mic = { opened++; FakePcm() }, post = { it() }, io = StandardTestDispatcher(testScheduler)).start()
            advanceUntilIdle()
            assertEquals(code, why, rec.failed)
        }
        assertEquals(0, opened)
    }

    @Test fun serverErrorMidwayKeepsTextAndSaysLost() = runTest {
        val link = FakeLink(); val rec = Rec()
        link.onChunk = { n -> if (n == 3) link.partial("已经认出"); if (n == 5) link.error() }
        engine(link, rec).start(); advanceUntilIdle()
        assertEquals(listOf("已经认出"), rec.partials)
        assertEquals(Why.ServerLost, rec.failed)
        assertEquals(null, rec.done)
        assertTrue("voice.dictation.finish" !in link.calls)
    }

    @Test fun connectionDropBeforeAnyTextIsServerDown() = runTest {
        val link = FakeLink(); val rec = Rec()
        link.sendOk = false
        engine(link, rec).start(); advanceUntilIdle()
        assertEquals(Why.ServerDown, rec.failed)
    }

    @Test fun finishFailureAfterTextIsLost() = runTest {
        val link = FakeLink(finalText = null); val rec = Rec()
        link.onChunk = { n -> if (n == 2) link.partial("一半") }
        engine(link, rec, FakePcm(chunks = 4)).start(); advanceUntilIdle()
        assertEquals(Why.ServerLost, rec.failed)
        assertTrue("voice.dictation.cancel" in link.calls)
    }

    @Test fun micUnavailableCancelsRemote() = runTest {
        val link = FakeLink(); val rec = Rec()
        engine(link, rec, pcm = null).start(); advanceUntilIdle()
        assertEquals(Why.MicBusy, rec.failed)
        assertEquals(listOf("voice.dictation.start", "voice.dictation.cancel"), link.calls)
    }

    @Test fun cancelStopsWithoutCallbacks() = runTest {
        val link = FakeLink(); val rec = Rec()
        lateinit var e: ServerDictationEngine
        link.onChunk = { n -> if (n == 2) link.partial("嗯"); if (n == 3) e.cancel() }
        e = engine(link, rec); e.start(); advanceUntilIdle()
        assertEquals(3, link.chunks.size)
        assertEquals(null, rec.done); assertEquals(null, rec.failed)
        assertTrue("voice.dictation.cancel" in link.calls)
        assertTrue("voice.dictation.finish" !in link.calls)
    }

    @Test fun maxDurationStops() = runTest {
        val link = FakeLink(); val rec = Rec()
        ServerDictationEngine(link, this, rec, mic = { FakePcm(chunks = 1000) }, post = { it() }, maxMs = 1_000, io = StandardTestDispatcher(testScheduler)).start()
        advanceUntilIdle()
        assertEquals(10, link.chunks.size)
        assertEquals("最终文字", rec.done)
    }

    // 只有 code 的错误码映射到原因：busy → 忙；idle_timeout → 中断；其余 → 服务器不可用
    @Test fun errorCodesMapToReasons() {
        assertEquals(Why.ServerBusy, ServerDictationEngine.whyOf("busy"))
        assertEquals(Why.ServerLost, ServerDictationEngine.whyOf("idle_timeout"))
        for (c in listOf("engine_failed", "bad_frame", "not_available", "offline", "timeout")) assertEquals(c, Why.ServerDown, ServerDictationEngine.whyOf(c))
    }

    @Test fun voiceErrorFrameWithOnlyCodeBeforeAnyTextReportsByCode() = runTest {
        for ((code, why) in listOf("engine_failed" to Why.ServerDown, "bad_frame" to Why.ServerDown, "busy" to Why.ServerBusy, "idle_timeout" to Why.ServerLost)) {
            val link = FakeLink(); val rec = Rec()
            link.onChunk = { n -> if (n == 2) link.error(code) }
            engine(link, rec).start(); advanceUntilIdle()
            assertEquals(code, why, rec.failed)
        }
    }

    @Test fun finishReturningCodeReportsByCode() = runTest {
        // finish 回 idle_timeout（Core 判这一路作废）：没认出字时按码说
        val link = object : ServerDictationEngine.Link {
            val inner = FakeLink()
            override val frames = inner.bus
            override suspend fun request(method: String, params: JsonObject): JsonObject =
                if (method == "voice.dictation.finish") throw RpcException("idle_timeout", shown = "x") else inner.request(method, params)
            override fun sendBinary(b: ByteArray) = inner.sendBinary(b)
        }
        val rec = Rec()
        val d = StandardTestDispatcher(testScheduler)
        ServerDictationEngine(link, this, rec, mic = { FakePcm(chunks = 3) }, post = { it() }, io = d).start(); advanceUntilIdle()
        assertEquals(Why.ServerLost, rec.failed)
    }

    // start 返回之前不送音频、不开录音；返回之后才开录音、回报就绪、再送音频
    @Test fun noAudioBeforeStartReturns() = runTest {
        val gate = kotlinx.coroutines.CompletableDeferred<Unit>()
        val link = FakeLink(startGate = gate); val rec = Rec()
        var opened = 0
        link.onChunk = { n -> if (n == 1) assertTrue("第一块音频之前必须已就绪", rec.ready) }
        ServerDictationEngine(link, this, rec, mic = { opened++; FakePcm(chunks = 3) }, post = { it() }, io = StandardTestDispatcher(testScheduler)).start()
        runCurrent() // 不推进虚拟时间：start 的 8 秒超时不能触发
        assertEquals(0, opened); assertEquals(0, link.chunks.size); assertEquals(false, rec.ready)
        gate.complete(Unit); advanceUntilIdle()
        assertEquals(1, opened)
        assertEquals(3, link.chunks.size)
        assertEquals("ready", rec.events.first())
        assertEquals("最终文字", rec.done)
    }

    // Core 的模型没下好：start 回 not_available 并带 model → 回调进度，不开录音、不报失败；之后不再有回调
    @Test fun coreModelNotReadyReportsProgressNotFailure() = runTest {
        val model = jsonOf("state" to "downloading", "have" to 30, "size" to 100)
        val link = FakeLink(startError = "not_available", startModel = model); val rec = Rec()
        var opened = 0
        ServerDictationEngine(link, this, rec, mic = { opened++; FakePcm() }, post = { it() }, io = StandardTestDispatcher(testScheduler)).start()
        advanceUntilIdle()
        assertEquals(AsrRoute.CoreModel("downloading", 30, 100), rec.coreModel)
        assertEquals(null, rec.failed); assertEquals(null, rec.done); assertEquals(false, rec.ready)
        assertEquals(0, opened)
        assertEquals(listOf("voice.dictation.start"), link.calls)
        // 带 error（下载失败过）也照样交给界面，由界面按 ServerDown 显示
        val rec2 = Rec()
        ServerDictationEngine(FakeLink(startError = "not_available", startModel = jsonOf("state" to "missing", "have" to 0, "size" to 100, "error" to "network")), this, rec2,
            mic = { FakePcm() }, post = { it() }, io = StandardTestDispatcher(testScheduler)).start()
        advanceUntilIdle()
        assertEquals("network", rec2.coreModel!!.error)
        assertEquals(AsrRoute.CoreWait.Failed, AsrRoute.coreWait(rec2.coreModel))
    }
}
