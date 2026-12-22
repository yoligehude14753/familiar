// InspirationApi 通过真实 WS 帧验证 RPC 参数与响应，固定添加/准备/确认运行的边界。
// 运行：Android testCnDebugUnitTest --tests dev.yoli.pam.InspirationApiTest。
// 依赖：现有 CoreClient、JUnit、协程与 MockWebServer，无需 Android 设备或真实 Core。
package dev.yoli.pam

import dev.yoli.pam.net.ConnState
import dev.yoli.pam.net.CoreClient
import dev.yoli.pam.net.Credentials
import dev.yoli.pam.net.InspirationApi
import dev.yoli.pam.net.inspirationActive
import dev.yoli.pam.proto.Backoff
import dev.yoli.pam.proto.FrameCodec
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.str
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlinx.serialization.json.JsonObject
import okhttp3.OkHttpClient
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit

class InspirationApiTest {
    private lateinit var server: MockWebServer
    private lateinit var scope: CoroutineScope
    private val http = OkHttpClient()
    private val clients = mutableListOf<CoreClient>()
    private val catalogId = "sales-deck"

    /** 与 CoreClientTest 一样完成 hello/ping，额外保留每一条 req，避免跳过意外的运行请求。 */
    private class FakeCore(
        private val coreId: String = "inspiration-test",
        private val respond: (JsonObject) -> JsonObject,
    ) : WebSocketListener() {
        val requests = LinkedBlockingQueue<JsonObject>()

        override fun onMessage(webSocket: WebSocket, text: String) {
            val frame = FrameCodec.json.parseToJsonElement(text) as JsonObject
            when (frame.str("type")) {
                "hello" -> webSocket.send(jsonOf("type" to "hello_ok", "core_id" to coreId, "seq" to 0).toString())
                "ping" -> webSocket.send(jsonOf("type" to "pong").toString())
                "req" -> {
                    // 连上就同步一次后台总暂停（BackgroundPause），和灵感无关，不算进这里检查的请求
                    if (frame.str("method") != "background.status") requests.put(frame)
                    webSocket.send(jsonOf(
                        "type" to "res", "id" to frame.str("id"), "ok" to true,
                        "result" to respond(frame),
                    ).toString())
                }
            }
        }

        override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
            webSocket.close(code, null)
        }

        fun assertRequest(method: String, params: JsonObject) {
            val frame = requests.poll(5, TimeUnit.SECONDS) ?: error("Missing request: $method")
            assertEquals(method, frame.str("method"))
            assertEquals(params, frame.obj("params"))
            assertTrue("RPC frame must have an id", !frame.str("id").isNullOrBlank())
        }

        fun assertNoRequests() {
            assertNull("Unexpected RPC (adding/preparing/recovering must not run a demo)", requests.poll(150, TimeUnit.MILLISECONDS))
        }
    }

    @Before fun setUp() {
        server = MockWebServer()
        server.start()
        scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    }

    @After fun tearDown() {
        clients.forEach { it.stop() }
        scope.cancel()
        runCatching { server.close() }
        http.connectionPool.evictAll()
        http.dispatcher.executorService.shutdown()
    }

    private suspend fun connect(core: FakeCore): CoreClient {
        server.enqueue(MockResponse().withWebSocketUpgrade(core))
        val client = CoreClient(
            http, scope,
            credentials = { Credentials(server.url("/v1/ws").toString().replace("http", "ws"), "tok", "node-1") },
            refreshAuth = { false },
            seqStore = object : CoreClient.SeqStore { override var lastSeq: Long = 0 },
            backoff = Backoff(initialMs = 50, maxMs = 200),
        )
        clients.add(client)
        client.start()
        withTimeout(5_000) { client.state.first { it is ConnState.Connected } }
        return client
    }

    private fun runRecord(status: String = "running", outputs: List<JsonObject> = emptyList()) = jsonOf(
        "run_id" to "run-1", "catalog_id" to catalogId, "catalog_version" to "1",
        "fixture_version" to "1", "request_id" to "persisted-request-1", "session_id" to "session-1",
        "status" to status, "blockers" to emptyList<JsonObject>(), "outputs" to outputs,
        "error" to null, "created_at" to 1_793_740_000_000L, "updated_at" to 1_793_740_001_000L,
    )

    @Test fun listAndGetPreserveServerEntriesAndDetails() = runBlocking {
        val entry = jsonOf("id" to catalogId, "adoption" to null, "actions" to jsonOf("add" to true, "run_demo" to true))
        val detail = jsonOf("entry" to entry, "prerequisites" to emptyList<JsonObject>(), "fixture" to null,
            "media" to null, "runs" to listOf(runRecord()))
        val core = FakeCore { frame ->
            if (frame.str("method") == "inspiration.get") detail
            else jsonOf("catalog_version" to "1", "entries" to listOf(entry))
        }
        val api = InspirationApi(connect(core))

        assertEquals(listOf(entry), api.list())
        core.assertRequest("inspiration.list", jsonOf("added_only" to false))
        assertEquals(listOf(entry), api.list(addedOnly = true))
        core.assertRequest("inspiration.list", jsonOf("added_only" to true))
        assertEquals(detail, api.get(catalogId))
        core.assertRequest("inspiration.get", jsonOf("catalog_id" to catalogId))
        core.assertNoRequests()
    }

    @Test fun addOnlyInstallsAndDoesNotStartDemoOrChat() = runBlocking {
        val adoption = jsonOf("catalog_id" to catalogId, "version" to "1", "enabled" to true,
            "added_at" to 1_793_740_000_000L, "skill_ref" to "inspiration_sales_deck", "package_status" to "installed")
        val core = FakeCore { adoption }
        val api = InspirationApi(connect(core))

        assertEquals(adoption, api.add(catalogId))
        core.assertRequest("inspiration.add", jsonOf("catalog_id" to catalogId))
        core.assertNoRequests()
    }

    @Test fun setEnabledSendsExactBooleanParametersForBothDirections() = runBlocking {
        val core = FakeCore { frame ->
            jsonOf("catalog_id" to catalogId, "enabled" to frame.obj("params")!!["enabled"])
        }
        val api = InspirationApi(connect(core))

        for (enabled in listOf(false, true)) {
            val params = jsonOf("catalog_id" to catalogId, "enabled" to enabled)
            assertEquals(params, api.enabled(catalogId, enabled))
            core.assertRequest("inspiration.set_enabled", params)
        }
        core.assertNoRequests()
    }

    @Test fun prepareIsSeparateFromRunAndRunKeepsIdempotencyKey() = runBlocking {
        val prepared = jsonOf("catalog_id" to catalogId, "fixture" to jsonOf("version" to "1"),
            "readiness" to jsonOf("ready" to true, "blockers" to emptyList<JsonObject>()), "requires_confirmation" to false)
        val run = runRecord()
        val core = FakeCore { frame ->
            if (frame.str("method") == "inspiration.demo.prepare") prepared
            else jsonOf("run" to run, "reused" to true)
        }
        val api = InspirationApi(connect(core))

        assertEquals(prepared, api.prepare(catalogId))
        core.assertRequest("inspiration.demo.prepare", jsonOf("catalog_id" to catalogId))
        core.assertNoRequests() // api.prepare 本身只发 prepare；就绪后接着发 demo.run 是 ViewModel 的事。

        repeat(2) { // 同一次操作的重试必须原样复用持久化的 request_id；不再带 confirmed
            assertEquals(run, api.run(catalogId, "persisted-request-1"))
            core.assertRequest("inspiration.demo.run", jsonOf("catalog_id" to catalogId, "request_id" to "persisted-request-1"))
        }
        core.assertNoRequests()
    }

    @Test fun runGetRecoversStatusAndOutputsAfterReconnectWithoutAnotherRun() = runBlocking {
        val started = runRecord()
        val first = FakeCore { jsonOf("run" to started, "reused" to false) }
        val client = connect(first)
        val api = InspirationApi(client)
        assertEquals(started, api.run(catalogId, "persisted-request-1"))
        first.assertRequest("inspiration.demo.run", jsonOf("catalog_id" to catalogId, "request_id" to "persisted-request-1"))

        val finished = runRecord("succeeded", listOf(jsonOf("artifact_id" to "artifact-1", "title" to "Sales deck", "ext" to "pptx")))
        val reconnected = FakeCore("reconnected") { jsonOf("run" to finished) }
        server.enqueue(MockResponse().withWebSocketUpgrade(reconnected))
        client.forceReconnect()
        withTimeout(5_000) { client.state.first { it == ConnState.Connected("reconnected") } }

        assertEquals(finished, api.runGet("run-1"))
        reconnected.assertRequest("inspiration.demo.get", jsonOf("run_id" to "run-1"))
        first.assertNoRequests()
        reconnected.assertNoRequests()
    }

    @Test fun runPreservesFailedReadinessWithoutStartingChat() = runBlocking {
        val failed = JsonObject(runRecord("failed") + jsonOf("session_id" to null,
            "blockers" to listOf(jsonOf("id" to "mail", "code" to "connection_required"))))
        val core = FakeCore { jsonOf("run" to failed, "reused" to false) }
        val api = InspirationApi(connect(core))

        assertEquals(failed, api.run(catalogId, "persisted-request-1"))
        core.assertRequest("inspiration.demo.run", jsonOf("catalog_id" to catalogId, "request_id" to "persisted-request-1"))
        core.assertNoRequests()
    }

    @Test fun onlyQueuedRunningAndNeedsUserRunsAreActive() {
        for (status in listOf("queued", "running", "needs_user")) assertTrue(status, runRecord(status).inspirationActive())
        for (status in listOf("succeeded", "failed", "cancelled")) assertTrue(status, !runRecord(status).inspirationActive())
    }

    @Test fun readinessSendsDemoDefaultsAndUserMaterialFileIds() = runBlocking {
        val blocked = jsonOf("catalog_id" to catalogId, "ready" to false,
            "blockers" to listOf(jsonOf("id" to "source", "type" to "material", "code" to "material_required",
                "message" to "Upload source", "setup" to jsonOf())), "checks" to emptyList<JsonObject>())
        val ready = jsonOf("catalog_id" to catalogId, "ready" to true,
            "blockers" to emptyList<JsonObject>(), "checks" to emptyList<JsonObject>())
        val core = FakeCore { frame -> if (frame.obj("params")!!.str("mode") == "user") ready else blocked }
        val api = InspirationApi(connect(core))

        assertEquals(blocked, api.readiness(catalogId))
        core.assertRequest("inspiration.readiness", jsonOf("catalog_id" to catalogId, "mode" to "demo", "materials" to jsonOf()))
        val materials = jsonOf("source" to "upl_0123456789ab", "brand" to "upl_abcdef012345")
        assertEquals(ready, api.readiness(catalogId, mode = "user", materials = materials))
        core.assertRequest("inspiration.readiness", jsonOf("catalog_id" to catalogId, "mode" to "user", "materials" to materials))
        core.assertNoRequests()
    }

    @Test fun executeIdeaSendsUploadedMaterialFileIds() = runBlocking {
        val core = FakeCore { jsonOf("session_id" to "session-idea", "status" to "accepted") }
        val api = InspirationApi(connect(core))

        val result = api.executeIdea("idea-1", mapOf("source" to "upl_0123456789ab"))
        assertEquals("session-idea", result.str("session_id"))
        core.assertRequest("ideas.execute", jsonOf("idea_id" to "idea-1", "materials" to jsonOf("source" to "upl_0123456789ab")))
        core.assertNoRequests()
    }

    @Test fun cancelTargetsRunSessionThroughChatCancel() = runBlocking {
        val core = FakeCore { jsonOf() }
        val api = InspirationApi(connect(core))

        api.cancel("session-1")
        core.assertRequest("chat.cancel", jsonOf("session_id" to "session-1"))
        core.assertNoRequests()
    }
}
