// 回归：断线不重放旧 hello、Relay HTTP 剥离 /h/<id>、401 刷新重试、语音 capability/事件、CSP blob/B站、
// OTA 真实状态、OwnMachine 模型测试参数与状态字段、系统分享与登出全清。
package dev.yoli.pam.shell

import dev.yoli.pam.R
import dev.yoli.pam.ownmachine.InstallProgress
import dev.yoli.pam.ownmachine.OwnMachineSetup
import dev.yoli.pam.ota.Updater
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.withTimeout
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit

class ShellBoundaryFix0642Test {
    private class FakeHost : TransportHost {
        override val nodeId = "android-test"
        override val displayName = "Test Phone"
        var status = buildJsonObject {
            put("state", "connected"); put("via", "http://192.168.1.5:18810")
            put("via_relay", false); put("uses_relay_http", false); put("http_base", "http://192.168.1.5:18810"); put("seq", 1)
        }
        var onState: ((JsonObject) -> Unit)? = null
        var onHello: ((JsonObject) -> Unit)? = null
        override fun sessionSnapshot(): JsonObject? = null
        override fun saveSession(session: JsonObject, customEntry: JsonObject?): JsonObject = ShellContract.ok()
        override suspend fun clearSession(): JsonObject = buildJsonObject {
            put("transport", true); put("session", true); put("device_secret", true); put("tunnel", true)
        }
        override fun startTransport(session: JsonObject, lastSeq: Long?, role: String?): JsonObject = ShellContract.ok()
        override fun stopTransport(reason: String): JsonObject = ShellContract.ok()
        override fun statusSnapshot(): JsonObject = status
        override fun currentHello(): JsonObject? = null
        override suspend fun rpc(method: String, params: JsonObject, timeoutMs: Long?): JsonObject = buildJsonObject {}
        override suspend fun httpRequest(method: String, path: String, headers: Map<String, String>, auth: String, body: ByteArray?, timeoutMs: Long?): HttpResult =
            HttpResult(200, emptyMap(), ByteArray(0))
        override fun sendBinary(bytes: ByteArray): Boolean = true
        override fun openWs(id: String, path: String, protocols: List<String>, onOpen: (String) -> Unit, onMessage: (String?, ByteArray?) -> Unit, onClose: (Int, String) -> Unit, onError: (String, String) -> Unit): Boolean = true
        override fun wsSend(id: String, bytes: ByteArray?, text: Boolean): Boolean = true
        override fun wsClose(id: String, code: Int?, reason: String?) {}
        override suspend fun authLogin(base: String, nodeId: String?, displayName: String?, deviceFamily: String?, bound: String?): JsonObject = buildJsonObject {}
        override suspend fun authDevice(secret: String, base: String?, nodeId: String?, displayName: String?, bound: String?): JsonObject = buildJsonObject {}
        override suspend fun authRefresh(): JsonObject = buildJsonObject {}
        override suspend fun authJoin(link: String, nodeId: String?, displayName: String?, platform: String?): JsonObject = buildJsonObject {}
        override fun authCancel(id: String?) {}
        override fun observe(scope: CoroutineScope, onEvent: (JsonObject) -> Unit, onState: (JsonObject) -> Unit, onHello: (JsonObject) -> Unit, onSession: (JsonObject?) -> Unit) {
            this.onState = onState; this.onHello = onHello
        }
        override suspend fun mintFileTicket(path: String): String? = null
        override suspend fun downloadFile(path: String, name: String, key: String, headers: Map<String, String>, onProgress: (Int) -> Unit): JsonObject = buildJsonObject {}
    }

    private class FakeOwnMachineOps : OwnMachineOps {
        var rpcResult = buildJsonObject { put("ok", true); put("checks", kotlinx.serialization.json.JsonArray(emptyList())) }
        var rpcMethod: String? = null
        var rpcParams: JsonObject? = null
        var lastEvent: ((JsonObject) -> Unit)? = null
        override fun status(): JsonObject = buildJsonObject { put("ok", true); put("phase", "ready") }
        override fun start(host: String, port: Int?, user: String?, password: String): JsonObject = ShellContract.ok()
        override fun cancel(scope: String): JsonObject = ShellContract.ok()
        override fun retry(): JsonObject = ShellContract.ok()
        override fun trustHostKey(): JsonObject = ShellContract.ok()
        override fun forgetPending(): JsonObject = ShellContract.ok()
        override fun finish(): JsonObject = ShellContract.ok()
        override suspend fun rpc(method: String, params: JsonObject, timeoutMs: Long?): JsonObject {
            rpcMethod = method; rpcParams = params
            return rpcResult
        }
        override fun observe(scope: CoroutineScope, onEvent: (JsonObject) -> Unit) { lastEvent = onEvent }
    }

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    @After fun tearDown() { scope.cancel() }

    @Test fun telemetryOldHelloNotReplayedAfterDisconnect() = runBlocking {
        val host = FakeHost()
        val pushes = LinkedBlockingQueue<String>()
        val bridge = NativeTransportBridge(host, scope, { pushes.add(it) })
        host.onHello!!.invoke(buildJsonObject { put("coreId", "core-1"); put("seq", 1L) })
        pushes.clear()
        host.status = buildJsonObject { put("state", "reconnecting"); put("seq", 2) }
        host.onState!!.invoke(host.status)
        pushes.clear()
        val reply = CompletableDeferred<JsonObject>()
        bridge.handleMessage(buildJsonObject {
            put("type", "transport.start")
            put("session", ShellContract.nativeSessionJson("http://core", "n1", "tok"))
            put("last_seq", 0L)
        }) { reply.complete(it as JsonObject) }
        assertTrue(withTimeout(2000) { reply.await() }.jBool("ok") == true)
        var sawHello = false
        while (true) {
            val raw = pushes.poll(100, TimeUnit.MILLISECONDS) ?: break
            if (ShellContract.parse(raw)?.jStr("channel") == "transport.hello") sawHello = true
        }
        assertFalse("断开后 transport.start 不能重放旧 hello", sawHello)
    }

    @Test fun ownMachineModelTestUsesBaseUrlAndStatusHasModelFields() = runBlocking {
        val ops = FakeOwnMachineOps()
        val bridge = OwnMachineBridge(ops, scope, {})
        val reply = CompletableDeferred<JsonObject>()
        bridge.handleMessage(buildJsonObject {
            put("type", "ownmachine.ssh.model_test")
            put("key", "http://192.168.1.9:11434/v1")
            put("model", "qwen3")
        }) { reply.complete(it) }
        assertTrue(withTimeout(2000) { reply.await() }.jBool("ok") == true)
        assertEquals("models.test", ops.rpcMethod)
        assertEquals("http://192.168.1.9:11434/v1", ops.rpcParams!!.jStr("base_url"))
        assertNull(ops.rpcParams!!.jStr("id"))
        assertEquals("qwen3", ops.rpcParams!!.jStr("model"))

        val detect = """{"engines":[{"kind":"ollama","base_url":"http://127.0.0.1:11434/v1","state":"running"},{"kind":"vllm","base_url":"http://127.0.0.1:8000/v1","state":"stopped"}]}"""
        val ev = OwnMachineBridge.eventPayload(OwnMachineSetup.State(
            phase = OwnMachineSetup.Phase.READY,
            progress = InstallProgress(5, "done", detect = detect),
        ))
        val p = ev.jObj("payload")!!
        assertEquals(JsonNull, p["model_ready"])
        assertEquals(false, p.jBool("can_auto_setup"))
        assertFalse(p.containsKey("model_link"))
        assertFalse("ownmachine.ssh.model_link" in ShellContract.NATIVE_TYPES)
        assertEquals("running", p.jObj("engine_states")!!.jStr("http://127.0.0.1:11434/v1"))
        assertEquals("stopped", p.jObj("engine_states")!!.jStr("http://127.0.0.1:8000/v1"))
    }

    @Test fun modelReadinessNeedsEvidenceFromModelsList() {
        for (usable in listOf(true, false)) {
            val list = buildJsonObject { put("usable", usable); put("share", buildJsonObject { put("available", true) }) }
            val p = OwnMachineBridge.eventPayload(OwnMachineSetup.State(OwnMachineSetup.Phase.READY), list).jObj("payload")!!
            assertEquals(usable, p.jBool("model_ready"))
            assertEquals(true, p.jBool("share_available"))
            assertEquals(false, p.jBool("can_auto_setup"))
        }
        assertEquals(JsonNull, OwnMachineBridge.modelFields(ShellContract.ok())["model_ready"])
        assertEquals(JsonNull, OwnMachineBridge.modelFields(buildJsonObject { put("ok", false); put("usable", false) })["model_ready"])
    }

    @Test fun businessFailuresAreNeverWrappedAsSuccessfulTestsOrPlans() = runBlocking {
        val ops = FakeOwnMachineOps()
        val bridge = OwnMachineBridge(ops, scope, {})
        ops.rpcResult = buildJsonObject { put("ok", false); put("error", "unavailable"); put("reason", "offline") }
        for (action in listOf("model_test", "engine_plan", "engine_install", "engine_cancel", "cancel")) {
            val reply = CompletableDeferred<JsonObject>()
            bridge.handleMessage(buildJsonObject {
                put("type", "ownmachine.ssh.$action")
                if (action == "cancel") put("scope", "engine")
            }) { reply.complete(it) }
            assertEquals(ops.rpcResult, withTimeout(2000) { reply.await() })
            if (action.endsWith("cancel")) assertEquals("models.engine_cancel", ops.rpcMethod)
        }
    }

    @Test fun logoutDeletesCarryAndOnlyAcknowledgesSuccessfulStorageOperations() {
        assertTrue("indexedDB.deleteDatabase('pam-carry')" in LOGOUT_STORAGE_JS)
        assertFalse("indexedDB.open('pam-carry'" in LOGOUT_STORAGE_JS)
        assertTrue("carry.onsuccess = cleared" in LOGOUT_STORAGE_JS)
        assertTrue("carry.onerror = carry.onblocked = fail" in LOGOUT_STORAGE_JS)
        assertTrue("tx.onerror = tx.onabort = fail" in LOGOUT_STORAGE_JS)
        assertTrue("result.done = false" in LOGOUT_STORAGE_JS && "result.done === null" in LOGOUT_STORAGE_JS)
        assertTrue("pam.participant.v1" in LOGOUT_STORAGE_JS)
    }

    @Test fun logoutOnlyAcceptsAnExplicitSuccessReceipt() = runTest {
        val pending = listOf("null", "true").iterator()
        assertTrue(awaitLogoutStorage { pending.next() })
        assertFalse(awaitLogoutStorage { "false" })
        assertFalse(awaitLogoutStorage { null })
        assertFalse(awaitLogoutStorage { "null" })
    }

    @Test fun shareCountsRejectedNullEmptyIoAndDeniedButStillCopiesReadableFiles() {
        val batch = ShareBatch(denied = 1)
        val file = File.createTempFile("share", ".bin")
        try {
            assertFalse(batch.copy(file) { throw SecurityException() })
            assertEquals(R.string.pick_share_denied_fmt, batch.messageRes)
            assertFalse(batch.copy(file) { null })
            assertFalse(batch.copy(file) { byteArrayOf().inputStream() })
            assertFalse(batch.copy(file) { throw java.io.IOException() })
            assertFalse(file.exists())
            assertTrue(batch.copy(file) { "readable".byteInputStream() })
            assertEquals("readable", file.readText())
            assertEquals(2, batch.denied)
            assertEquals(3, batch.unreadable)
            assertEquals(5, batch.failed)
            assertEquals(R.string.pick_share_read_failed_fmt, batch.messageRes)
            batch.undelivered = 1
            assertEquals(6, batch.failed)
            assertEquals(R.string.pick_share_mixed_failed_fmt, batch.messageRes)
        } finally {
            file.delete()
        }
    }

    @Test fun shareDeliveryChecksComposerAndActualAttachmentCount() {
        val js = shareDeliveryScript("batch", listOf(buildJsonObject { put("name", "photo.png") }))
        assertTrue("photo.png" in js && ".composer-add" in js && "DragEvent('drop'" in js)
        assertTrue(".attach-item" in js && "batch.pending--" in js && "batch.count =" in js)
        val batch = ShareBatch()
        batch.undelivered = 2
        assertEquals(R.string.pick_share_delivery_failed_fmt, batch.messageRes)
        assertEquals(2, batch.failed)
    }

    @Test fun shareDeliveryCountsOnlyConfirmedItemsIncludingAtTimeout() = runTest {
        val batch = ShareBatch()
        repeat(2) { batch.items.add(buildJsonObject {}) }
        batch.awaitDelivery({ "false" }, { error("composer never ready") })
        assertEquals(2, batch.failed)
        batch.awaitDelivery({ "true" }, { """{"count":1,"pending":1}""" })
        assertEquals(1, batch.failed)
        batch.awaitDelivery({ "true" }, { null })
        assertEquals(2, batch.failed)
        batch.awaitDelivery({ "true" }, { """{"count":2,"pending":0}""" })
        assertEquals(0, batch.failed)
    }

    @Test fun otaOffPassesRealReasonAndNewerInstalledHasRealState() {
        assertEquals("disabled", ShellPlatformLogic.updateStatus(Updater.Check.Off("disabled"), Updater.State.None).jStr("reason"))
        val n = ShellPlatformLogic.updateStatus(Updater.Check.NewerInstalled("1.2.3", "1.2.0"), Updater.State.None)
        assertEquals("newer_installed", n.jStr("state"))
        assertEquals("1.2.3", n.jStr("installed"))
        assertEquals("1.2.0", n.jStr("latest"))
    }

    @Test fun cspAndBilibiliBoundary() {
        assertTrue("blob:" in WebAssetServer.CSP)
        assertTrue("frame-src 'self' blob:" in WebAssetServer.CSP)
        assertTrue("https://player.bilibili.com" in WebAssetServer.CSP)
        assertTrue(ShellWebSecurity.isBilibiliPlayerUrl("https://player.bilibili.com/player.html?bvid=BV1xx"))
        assertTrue(ShellWebSecurity.isBilibiliResourceUrl("https://s1.hdslb.com/bfs/player.js"))
        assertFalse(ShellWebSecurity.isBilibiliResourceUrl("https://evil.test/player.js"))
        assertFalse(ShellWebSecurity.isBilibiliPlayerUrl("http://player.bilibili.com/player.html"))
    }

    @Test fun voiceCapabilityAndShellSourceWiring() {
        assertTrue("mic" in ShellContract.CAPABILITIES)
        fun src(rel: String): String {
            val candidates = listOf(File("src/$rel"), File("app/src/$rel"), File("android/app/src/$rel"))
            return candidates.firstOrNull { it.isFile }?.readText() ?: error("missing $rel")
        }
        val bridge = src("main/java/dev/yoli/pam/shell/NativeTransportBridge.kt")
        assertTrue("非控制顶层帧（含 voice.*）统一经 events 透明转 transport.event",
            "graph.client.events.collect" in bridge && "\"event\", ev.event" in bridge && "\"payload\", ev.payload" in bridge &&
            "graph.client.voice.collect" !in bridge)
        assertTrue("Relay HTTP 剥离 /h/<host_id>", "relayPathPrefix" in bridge && "relayOrigin(base)" in bridge)
        assertTrue("http/rpc/download 401 刷新后重试一次", "refreshAuthAfter401" in bridge &&
            "res.status == 401" in bridge && "r.retryAuth" in bridge && "isUnauthorizedCode(e.code)" in bridge)
        val core = src("main/java/dev/yoli/pam/net/CoreClient.kt")
        assertTrue("CoreClient 仍把合法 voice.* 喂给原生听写", "f.event == \"voice.transcript\"" in core && "_voice.tryEmit" in core)
        assertTrue("HTTP refreshAuth 成功后重置 noiseTok", "noiseTok = null" in core)
        val host = src("main/java/dev/yoli/pam/shell/ShellWebHost.kt")
        assertTrue("登出清 sessionStorage / IndexedDB / pam.carry.*", "sessionStorage" in host && "indexedDB.deleteDatabase('pam-carry')" in host && "pam.carry." in host)
        assertTrue("OTA 状态主动推 WebView", "Updater.checkState" in host && "update_status" in host && "setUpdateStatus" in host)
        assertTrue("系统分享附件走 WebView 会话", "ShareRequest" in host && "DragEvent('drop'" in host && "__pam_share/" in src("main/java/dev/yoli/pam/shell/WebAssetServer.kt"))
        val activity = src("main/java/dev/yoli/pam/MainActivity.kt")
        assertFalse("分享不再写旧 Compose Uploads", "Uploads.add" in activity)
        val graphHost = bridge.substringAfter("class GraphTransportHost")
        assertTrue("原生登出清 pendingShareCode/customEntry/lastSeq/dataEpoch",
            "pendingShareCode = null" in graphHost && "clearCustomEntry()" in graphHost && "lastSeq = 0L" in graphHost && "dataEpoch = null" in graphHost)
    }
}
