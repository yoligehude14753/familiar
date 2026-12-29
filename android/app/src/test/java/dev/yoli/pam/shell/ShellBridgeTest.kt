// ShellBridge dispatch tests: bootstrap capability advertisement, legacy platform bridge messages, and
// ticketed file.open (path allowlist, tokenless URL, no untrusted Authorization forwarding).
package dev.yoli.pam.shell

import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit

class ShellBridgeTest {
    private class FakeRuntime : ShellRuntime {
        var app = buildJsonObject { put("version", "0.6.4"); put("build", "123"); put("notes", "- x") }
        var update: JsonObject? = null
        var updateCheckResult = buildJsonObject { put("state", "latest") }
        var updateStatusResult = buildJsonObject { put("state", "latest") }
        var permissions = buildJsonObject { put("notifications", "granted"); put("notifications_state", "granted") }
        var bootstrap = buildJsonObject {
            put("node_id", "android-test")
            put("display_name", "Test Phone")
            put("session", ShellContract.nativeSessionJson("http://core", "android-test", "tok"))
            put("custom_entry", JsonNull)
            put("pending_share_code", JsonNull)
            put("notify_prefs", buildJsonObject { put("enabled", true) })
            put("app_lock_on", false)
            put("core_base", "http://core")
        }
        var fileDeliverResult: JsonObject = ShellContract.ok()
        var delivered: Triple<String, String, String>? = null
        var deliverPath: String? = null
        var reveal = true
        var revealedPath: String? = null
        var evicted: List<String> = emptyList()
        var clipboard = buildJsonObject { put("code", JsonNull); put("from", JsonNull) }
        var appLock = buildJsonObject { put("enabled", false); put("after_s", 900); put("available", true); put("biometry", "none") }
        var appLockSetResult = ShellContract.ok()
        var deviceVerifyOk = true
        var firstOpenEntryReply = ShellContract.ok("url" to JsonPrimitive("http://core"))
        var firstOpenDoneCalled = false
        var firstOpenDoneReply = ShellContract.ok()
        var showFirstOpenCalled = false
        var resetCalled = false
        var retryCalled = false
        var customEntry: JsonObject? = null
        var notifyPrefs: JsonObject? = null
        var urlOpenResult = true
        var maxDelay = 0L

        override fun appInfo(): JsonObject = app
        override fun updateReady(): JsonObject? = update
        override suspend fun updateCheck(): JsonObject = updateCheckResult
        override fun updateStatus(): JsonObject = updateStatusResult
        override fun updateInstall(): JsonObject = ShellContract.ok()
        override fun permissionsGet(): JsonObject = permissions
        override fun permissionsOpen(kind: String?): JsonObject = ShellContract.ok()
        override fun windowShow(): JsonObject = ShellContract.ok()
        override fun urlOpen(url: String): JsonObject = ShellContract.ok("opened" to JsonPrimitive(urlOpenResult))
        override suspend fun fileDeliver(mode: String, path: String, name: String, mime: String): JsonObject {
            delivered = Triple(mode, path, name); deliverPath = mime; return fileDeliverResult
        }
        override fun fileReveal(path: String): Boolean { revealedPath = path; return reveal }
        override fun fileEvict(ids: List<String>): Boolean { evicted = ids; return true }
        override suspend fun clipboardShareCode(): JsonObject = clipboard
        override fun sharePendingSet(code: String): JsonObject = ShellContract.ok()
        override fun sharePendingClear(code: String?): JsonObject = ShellContract.ok()
        override fun entryCustomSet(entry: JsonObject?): JsonObject { customEntry = entry; return ShellContract.ok() }
        override fun notifyPrefsSet(prefs: JsonObject): JsonObject { notifyPrefs = prefs; return ShellContract.ok() }
        override fun notifyAuthRequest(): JsonObject = permissions
        override fun appLockGet(): JsonObject = appLock
        override suspend fun appLockSet(enabled: Boolean?, afterS: Long?): JsonObject = appLockSetResult
        override suspend fun appLockVerify(): JsonObject = ShellContract.ok()
        override suspend fun deviceVerify(): JsonObject = buildJsonObject { put("ok", deviceVerifyOk) }
        override fun firstOpenEntry(base: String?): JsonObject = firstOpenEntryReply
        override fun firstOpenDone(): JsonObject { firstOpenDoneCalled = true; return firstOpenDoneReply }
        override fun showFirstOpen(): JsonObject { showFirstOpenCalled = true; return ShellContract.ok() }
        override fun resetDevice(): JsonObject { resetCalled = true; return ShellContract.ok() }
        override fun sessionRetry(): JsonObject { retryCalled = true; return ShellContract.ok() }
        override fun bootstrapFields(firstOpen: Boolean): JsonObject = bootstrap
    }

    private class FakeHost : TransportHost {
        override val nodeId = "android-test"
        override val displayName = "Test Phone"
        var clearFlags = buildJsonObject {
            put("transport", true); put("session", true); put("device_secret", true); put("tunnel", true)
        }
        var clearCalls = 0
        var saved: JsonObject? = null
        var downloadPath: String? = null
        var downloadHeaders: Map<String, String> = emptyMap()
        var downloadCalls = 0
        var onProgress: ((Int) -> Unit)? = null
        var downloadResult: JsonObject = buildJsonObject { put("ok", true); put("path", "/tmp/shellfile"); put("mime", "text/plain"); put("size", 3) }
        override fun sessionSnapshot(): JsonObject? = null
        override fun saveSession(session: JsonObject, customEntry: JsonObject?): JsonObject { saved = session; return ShellContract.ok() }
        override suspend fun clearSession(): JsonObject { clearCalls++; return clearFlags }
        override fun startTransport(session: JsonObject, lastSeq: Long?, role: String?): JsonObject = ShellContract.ok()
        override fun stopTransport(reason: String): JsonObject = ShellContract.ok()
        override fun statusSnapshot(): JsonObject = buildJsonObject { put("state", "connected"); put("via_relay", false); put("uses_relay_http", false); put("http_base", ""); put("seq", 0) }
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
        override fun observe(scope: CoroutineScope, onEvent: (JsonObject) -> Unit, onState: (JsonObject) -> Unit, onHello: (JsonObject) -> Unit, onSession: (JsonObject?) -> Unit) {}
        override suspend fun mintFileTicket(path: String): String? = "tkt"
        override suspend fun downloadFile(path: String, name: String, key: String, headers: Map<String, String>, onProgress: (Int) -> Unit): JsonObject {
            downloadCalls++; downloadPath = path; downloadHeaders = headers; this.onProgress = onProgress
            onProgress(50)
            return downloadResult
        }
    }

    private val runtime = FakeRuntime()
    private val host = FakeHost()
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private val pushes = LinkedBlockingQueue<String>()
    private val transport = NativeTransportBridge(host, scope, { pushes.add(it) }, bootCacheClearer = { true })
    private val projects = ProjectMappingBridge()
    private val bridge = ShellBridge(runtime, transport, null, projects, scope, { pushes.add(it) })

    @After fun tearDown() { scope.cancel() }

    private fun callRaw(msg: JsonObject): JsonElement = runBlocking {
        val done = CompletableDeferred<JsonElement>()
        bridge.handleMessage(msg) { done.complete(it) }
        withTimeout(3000) { done.await() }
    }

    private fun call(msg: JsonObject): JsonObject = callRaw(msg) as JsonObject

    @Test fun bootstrapAdvertisesPlatformCapabilitiesTransportAndSession() {
        val boot = bridge.bootstrapJson(false)
        assertEquals("android", boot.jStr("platform"))
        assertEquals("android-test", boot.jStr("node_id"))
        assertEquals("Test Phone", boot.jStr("display_name"))
        assertEquals(false, boot.jBool("firstOpen"))
        assertEquals(false, boot.jBool("session_pending"))
        val caps = (boot["capabilities"] as JsonArray).jStrings()
        assertEquals(ShellContract.CAPABILITIES, caps)
        for (c in listOf("native_transport", "node_projects", "files", "custom_entry", "share_code", "app_lock", "first_run", "own_machine_ssh", "device_verify", "native_notify")) {
            assertTrue("capability $c", c in caps)
        }
        val t = boot.jObj("transport")!!
        assertEquals(1, t.jLong("protocol")?.toInt())
        assertEquals("native", t.jStr("mode"))
        assertEquals(listOf("login", "device", "refresh", "join"), t.jArr("auth")!!.jStrings())
        assertEquals(true, t.jBool("relay_tunnel")); assertEquals(true, t.jBool("ws_tunnel"))
        val s = boot.jObj("session")!!
        assertEquals("http://core", s.jStr("base"))
        assertEquals("tok", s.jStr("access_token"))
        assertNull(s.jStr("refresh_token"))
        assertEquals("0.6.4", boot.jObj("app")!!.jStr("version"))
        assertEquals("latest", boot.jObj("update_status")!!.jStr("state"))
        assertTrue(bridge.bootstrapJson(true).jBool("firstOpen") == true)
    }

    @Test fun dispatchRejectsBadJsonAndUnknownType() = runBlocking {
        val bad = CompletableDeferred<JsonElement>()
        bridge.dispatch("id1", "{not json") { bad.complete(it) }
        assertEquals("bad_request", (withTimeout(1000) { bad.await() } as JsonObject).jObj("error")!!.jStr("code"))
        val unknown = call(buildJsonObject { put("type", "no.such.message") })
        assertEquals(false, unknown.jObj("error") == null)
        assertEquals("unsupported", unknown.jObj("error")!!.jStr("code"))
    }

    @Test fun sessionClearThroughBridgeStopsAndAcksBootCache() = runBlocking {
        val done = CompletableDeferred<JsonElement>()
        bridge.handleMessage(buildJsonObject { put("type", "session.clear"); put("scope", "local"); put("clear_boot_cache", true) }) { done.complete(it) }
        val r = withTimeout(3000) { done.await() } as JsonObject
        assertEquals(true, r.jBool("ok"))
        assertEquals(1, host.clearCalls)
        val cl = r.jObj("cleared")!!
        assertTrue(cl.jBool("transport") == true && cl.jBool("session") == true && cl.jBool("device_secret") == true && cl.jBool("tunnel") == true)
        assertEquals(true, cl.jBool("boot_cache"))
    }

    @Test fun ticketedFileOpenSanitizesUrlAndStripsAuthHeaders() = runBlocking {
        val reply = call(buildJsonObject {
            put("type", "file.open"); put("mode", "open")
            put("url", "https://relay.example/h/abcdefghijklmnop/v1/artifacts/art_1/file?access_token=SECRET&inline=1&token=x")
            put("name", "report.txt"); put("key", "k1")
            put("headers", buildJsonObject {
                put("Authorization", "Bearer SECRET")
                put("Cookie", "pam_device=SECRET")
                put("X-Pam-Local", "local-secret")
                put("Range", "bytes=0-10")
            })
        })
        assertEquals(true, reply.jBool("ok"))
        assertEquals(1, host.downloadCalls)
        assertEquals("/v1/artifacts/art_1/file?inline=1", host.downloadPath)
        assertFalse(host.downloadPath!!.contains("access_token"))
        assertFalse(host.downloadPath!!.contains("SECRET"))
        assertEquals(mapOf("Range" to "bytes=0-10"), host.downloadHeaders)
        assertFalse(host.downloadHeaders.keys.any { it.equals("authorization", true) })
        assertEquals(Triple("open", "/tmp/shellfile", "report.txt"), runtime.delivered)
        val frames = ArrayList<JsonObject>()
        while (true) {
            val raw = pushes.poll(100, TimeUnit.MILLISECONDS) ?: break
            frames.add(ShellContract.parse(raw)!!)
        }
        val fileFrames = frames.filter { it.jStr("channel") == "file" }.map { it.jObj("data")!! }
        assertTrue(fileFrames.any { it.jStr("state") == "running" && it.jLong("percent") == 50L })
        assertTrue(fileFrames.any { it.jStr("state") == "open" })
    }

    @Test fun fileOpenRejectsNonAllowlistedAndReportsDeliverFailure() = runBlocking {
        val bad = call(buildJsonObject {
            put("type", "file.open"); put("mode", "open")
            put("url", "https://evil.example/v1/auth/refresh?access_token=SECRET")
            put("name", "x"); put("key", "k")
        })
        assertEquals(false, bad.jBool("ok"))
        assertEquals("other", bad.jStr("reason"))
        assertEquals(0, host.downloadCalls)

        val bad2 = call(buildJsonObject {
            put("type", "file.open"); put("mode", "open"); put("url", "/v1/artifacts/a/../../admin"); put("name", "x"); put("key", "k")
        })
        assertEquals(false, bad2.jBool("ok"))

        runtime.fileDeliverResult = buildJsonObject { put("ok", false); put("reason", "noapp") }
        val noapp = call(buildJsonObject {
            put("type", "file.open"); put("mode", "open"); put("url", "/v1/files/f1"); put("name", "x.txt"); put("key", "k2")
        })
        assertEquals(false, noapp.jBool("ok"))
        assertEquals("noapp", noapp.jStr("reason"))

        runtime.fileDeliverResult = ShellContract.ok()
        val saved = call(buildJsonObject {
            put("type", "file.open"); put("mode", "save"); put("url", "/v1/artifacts/art_2/file"); put("name", "a.bin"); put("key", "k3")
        })
        assertEquals(true, saved.jBool("ok"))
        assertEquals("save", runtime.delivered!!.first)

        runtime.reveal = false
        val rev = call(buildJsonObject { put("type", "file.reveal"); put("path", "/tmp/none") })
        assertEquals(false, rev.jBool("ok"))
        assertEquals("other", rev.jStr("reason"))
    }

    @Test fun legacyAppUpdatePermissionsAndClipboardMessages() = runBlocking {
        assertEquals("0.6.4", call(buildJsonObject { put("type", "app.get") }).jStr("version"))
        assertEquals(true, call(buildJsonObject { put("type", "ready") }).jBool("ok"))
        val ug = callRaw(buildJsonObject { put("type", "update.get") })
        assertTrue(ug is JsonNull)
        val uc = call(buildJsonObject { put("type", "update.check") })
        assertEquals("latest", uc.jStr("state"))
        val push = pushes.poll(1, TimeUnit.SECONDS)
        assertTrue(push != null && push.contains("update_status"))
        val pg = call(buildJsonObject { put("type", "permissions.get") })
        assertEquals("granted", pg.jStr("notifications"))
        assertEquals("unsupported", call(buildJsonObject { put("type", "the.unknown") }).jObj("error")!!.jStr("code"))
        val clip = call(buildJsonObject { put("type", "clipboard.share_code") })
        assertTrue(clip["code"] is JsonNull)
        val rst = call(buildJsonObject { put("type", "reset") })
        assertEquals(true, rst.jBool("ok")); assertTrue(runtime.resetCalled)
        val retry = call(buildJsonObject { put("type", "session.retry") })
        assertEquals(true, retry.jBool("ok")); assertTrue(runtime.retryCalled)
        val done = call(buildJsonObject { put("type", "firstopen.done") })
        assertEquals(true, done.jBool("ok")); assertTrue(runtime.firstOpenDoneCalled)
        val show = call(buildJsonObject { put("type", "firstopen") })
        assertEquals(true, show.jBool("ok")); assertTrue(runtime.showFirstOpenCalled)
        runtime.resetCalled = false
        val reset2 = call(buildJsonObject { put("type", "firstopen.show"); put("reset", true) })
        assertEquals(true, reset2.jBool("ok")); assertTrue(runtime.resetCalled)
        val ev = call(buildJsonObject { put("type", "file.evict"); put("ids", kotlinx.serialization.json.buildJsonArray { add(JsonPrimitive("a1")); add(JsonPrimitive("b2")) }) })
        assertEquals(true, ev.jBool("ok")); assertEquals(listOf("a1", "b2"), runtime.evicted)
        val proj = call(buildJsonObject { put("type", "node.projects.get") })
        assertEquals(true, proj.jBool("ok")); assertEquals(0, (proj["projects"] as JsonArray).size)
        val add = call(buildJsonObject { put("type", "node.projects.add"); put("path", "/tmp") })
        assertEquals("unsupported", add.jObj("error")!!.jStr("code"))
    }

    @Test fun bootstrapWithoutSessionNullAndOwnMachineUnsupportedWhenMissing() = runBlocking {
        val b = runtime.bootstrap
        runtime.bootstrap = JsonObject(b.filterKeys { it != "session" } + ("session" to JsonNull))
        assertTrue(bridge.bootstrapJson(false)["session"] is JsonNull)
        val om = call(buildJsonObject { put("type", "ownmachine.ssh.status") })
        assertEquals("unsupported", om.jObj("error")!!.jStr("code"))
    }
}
