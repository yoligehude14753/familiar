// T1 透明传输管道：hello_ok 全量公开字段透传且只剔除 type / 原生凭据控制面；
// 任意非控制顶层帧（含 future.push / stream.frame / voice.*）统一作为 Event 透传，不推进持久游标 lastSeq。
package dev.yoli.pam.net

import dev.yoli.pam.proto.Backoff
import dev.yoli.pam.proto.Frame
import dev.yoli.pam.proto.FrameCodec
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.str
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlinx.serialization.json.JsonObject
import okhttp3.OkHttpClient
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.concurrent.LinkedBlockingQueue

class ProtocolTransparentPipelineTest {
    @Test fun helloStrippedAndArbitraryTopLevelFramesPassThroughWithoutAdvancingCursor() = runBlocking {
        val server = MockWebServer()
        server.start()
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
        val received = LinkedBlockingQueue<JsonObject>()
        lateinit var coreWs: WebSocket
        val core = object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) { coreWs = webSocket }
            override fun onMessage(webSocket: WebSocket, text: String) {
                val o = FrameCodec.json.parseToJsonElement(text) as JsonObject
                received.put(o)
                when (o.str("type")) {
                    "hello" -> webSocket.send(
                        """{"type":"hello_ok","core_id":"c","seq":5,"future_feature":{"deep":{"flag":true}},"auth":{"access_token":"a","refresh_token":"r"},"refresh_token":"rt","device_secret":"pds"}"""
                    )
                    "ping" -> webSocket.send("""{"type":"pong"}""")
                    "req" -> webSocket.send("""{"type":"res","id":"${o.str("id")}","ok":true,"result":{}}""")
                }
            }
        }
        server.enqueue(MockResponse().withWebSocketUpgrade(core))
        val seqStore = object : CoreClient.SeqStore {
            override var lastSeq: Long = 3L
            override var epoch: String? = null
        }
        val client = CoreClient(
            OkHttpClient(), scope,
            credentials = { Credentials(server.url("/v1/ws").toString().replace("http", "ws"), "tok", "node-1", base = "http://core.test:18810") },
            refreshAuth = { false }, seqStore = seqStore,
            backoff = Backoff(initialMs = 50, maxMs = 200),
        )
        try {
            client.start()
            withTimeout(5_000) { client.state.first { it is ConnState.Connected } }
            val raw = client.lastHelloRaw!!
            assertEquals("c", raw.str("core_id"))
            assertEquals(true, raw.obj("future_feature")!!.obj("deep")!!["flag"].toString().toBoolean())
            for (k in listOf("type", "auth", "refresh_token", "device_secret", "access_token")) assertNull(k, raw[k])

            val events = java.util.concurrent.CopyOnWriteArrayList<Frame.Event>()
            val voices = java.util.concurrent.CopyOnWriteArrayList<Frame.Voice>()
            val ej = launch { client.events.collect { events.add(it) } }
            val vj = launch { client.voice.collect { voices.add(it) } }
            delay(200)

            coreWs.send("""{"type":"stream.frame","session_id":"s","message_id":"m","text":"hi","seq":777}""")
            coreWs.send("""{"type":"voice.transcript","id":"d1","text":"你好"}""")
            coreWs.send("""{"type":"future.push","payload":{"nested":{"k":"v"},"list":[1,2]},"seq":999999}""")
            val deadline = System.currentTimeMillis() + 2_000
            while (System.currentTimeMillis() < deadline &&
                (events.none { it.event == "future.push" } || voices.isEmpty())) delay(10)
            val stream = events.first { it.event == "stream.frame" }
            assertNull("stream.frame 不推进游标", stream.seq)
            assertEquals("stream.frame", stream.payload.str("type"))
            assertEquals("hi", stream.payload.str("text"))
            val voice = events.first { it.event == "voice.transcript" }
            assertNull("voice.transcript 不推进游标", voice.seq)
            assertEquals("你好", voice.payload.str("text"))
            assertEquals("d1", voices.single().id)
            val future = events.first { it.event == "future.push" }
            assertNull("future.push 顶层 seq 不得当作持久游标", future.seq)
            assertEquals("future.push", future.payload.str("type"))
            assertEquals(999999L, future.payload["seq"]!!.toString().toLong())
            assertEquals("v", future.payload.obj("payload")!!.obj("nested")!!.str("k"))
            assertEquals(3L, seqStore.lastSeq)

            // 显式控制帧 event 仍推进持久游标
            coreWs.send("""{"type":"event","event":"control.event","payload":{},"seq":10}""")
            val controlDeadline = System.currentTimeMillis() + 2_000
            while (System.currentTimeMillis() < controlDeadline && events.none { it.event == "control.event" }) delay(10)
            assertTrue(events.any { it.event == "control.event" })
            assertEquals(10L, seqStore.lastSeq)
            ej.cancel(); vj.cancel()
        } finally {
            client.stop()
            scope.cancel()
            runCatching { server.close() }
        }
    }
}
