// OwnMachine SSH bridge tests: ownmachine.ssh.* dispatch over the existing installer/service and
// structured errors / deprecated ownmachine.open compatibility.
package dev.yoli.pam.shell

import dev.yoli.pam.ownmachine.OwnMachineSetup
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit

class OwnMachineBridgeTest {
    private class FakeOps : OwnMachineOps {
        var statusReply = buildJsonObject { put("ok", true); put("phase", "idle") }
        var startHost: String? = null
        var startPort: Int? = null
        var startUser: String? = null
        var startPassword: String? = null
        var cancelScope: String? = null
        var retryResult: JsonObject = ShellContract.ok()
        var trustCalls = 0
        var forgetCalls = 0
        var finishCalls = 0
        var rpcResult = buildJsonObject { put("status", "choose"); put("candidates", kotlinx.serialization.json.buildJsonArray {}) }
        var rpcMethod: String? = null
        var rpcParams: JsonObject? = null
        var onEvent: ((JsonObject) -> Unit)? = null
        override fun status(): JsonObject = statusReply
        override fun start(host: String, port: Int?, user: String?, password: String): JsonObject {
            startHost = host; startPort = port; startUser = user; startPassword = password
            return ShellContract.ok()
        }
        override fun cancel(scope: String): JsonObject { cancelScope = scope; return ShellContract.ok() }
        override fun retry(): JsonObject = retryResult
        override fun trustHostKey(): JsonObject { trustCalls++; return ShellContract.ok() }
        override fun forgetPending(): JsonObject { forgetCalls++; return ShellContract.ok() }
        override fun finish(): JsonObject { finishCalls++; return ShellContract.ok() }
        override suspend fun rpc(method: String, params: JsonObject, timeoutMs: Long?): JsonObject {
            rpcMethod = method; rpcParams = params; return rpcResult
        }
        override fun observe(scope: CoroutineScope, onEvent: (JsonObject) -> Unit) { this.onEvent = onEvent }
    }

    private val ops = FakeOps()
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private val pushes = LinkedBlockingQueue<String>()
    private val bridge = OwnMachineBridge(ops, scope, { pushes.add(it) })

    @After fun tearDown() { scope.cancel() }

    private fun call(msg: JsonObject): JsonObject = runBlocking {
        val done = CompletableDeferred<JsonObject>()
        bridge.handleMessage(msg) { done.complete(it) }
        withTimeout(3000) { done.await() }
    }

    @Test fun statusStartCancelRetryTrustForget() {
        assertEquals("idle", call(buildJsonObject { put("type", "ownmachine.ssh.status") }).jStr("phase"))
        val started = call(buildJsonObject {
            put("type", "ownmachine.ssh.start"); put("host", "100.64.0.2"); put("port", 2222)
            put("user", "ubuntu"); put("password", "pw")
        })
        assertEquals(true, started.jBool("ok"))
        assertEquals("100.64.0.2", ops.startHost); assertEquals(2222, ops.startPort)
        assertEquals("ubuntu", ops.startUser); assertEquals("pw", ops.startPassword)
        assertEquals(true, call(buildJsonObject { put("type", "ownmachine.ssh.cancel"); put("scope", "install") }).jBool("ok"))
        assertEquals("install", ops.cancelScope)
        ops.retryResult = ShellContract.error("bad_request", "fill again")
        assertEquals("bad_request", call(buildJsonObject { put("type", "ownmachine.ssh.retry") }).jObj("error")!!.jStr("code"))
        assertEquals(true, call(buildJsonObject { put("type", "ownmachine.ssh.trust_host_key") }).jBool("ok"))
        assertEquals(1, ops.trustCalls)
        assertEquals(true, call(buildJsonObject { put("type", "ownmachine.ssh.forget_pending") }).jBool("ok"))
        assertEquals(1, ops.forgetCalls)
    }

    @Test fun enginePlanInstallStartTestAndDeprecatedOpen() {
        val plan = call(buildJsonObject { put("type", "ownmachine.ssh.engine_plan") })
        assertEquals(true, plan.jBool("ok"))
        assertEquals("choose", plan.jStr("status"))
        assertEquals("choose", plan.jObj("plan")!!.jStr("status"))
        assertEquals("models.engine_plan", ops.rpcMethod)

        val inst = call(buildJsonObject { put("type", "ownmachine.ssh.engine_install") })
        assertEquals(true, inst.jBool("ok"))
        assertEquals("models.engine_install", ops.rpcMethod)

        val startKind = call(buildJsonObject { put("type", "ownmachine.ssh.engine_start"); put("key", "ollama") })
        assertEquals(true, startKind.jBool("ok"))
        assertEquals("models.engine_start", ops.rpcMethod)
        assertEquals("ollama", ops.rpcParams!!.jStr("kind"))

        val startId = call(buildJsonObject { put("type", "ownmachine.ssh.engine_start"); put("key", "eng_abc123") })
        assertEquals(true, startId.jBool("ok"))
        assertEquals("eng_abc123", ops.rpcParams!!.jStr("engine_id"))

        val test = call(buildJsonObject { put("type", "ownmachine.ssh.model_test"); put("key", "eng_1"); put("model", "qwen3") })
        assertEquals(true, test.jBool("ok"))
        assertEquals("models.test", ops.rpcMethod)
        assertEquals("qwen3", ops.rpcParams!!.jStr("model"))

        val skip = call(buildJsonObject { put("type", "ownmachine.ssh.engine_skip"); put("key", "eng_1") })
        assertEquals(true, skip.jBool("ok"))
        val cancelEngine = call(buildJsonObject { put("type", "ownmachine.ssh.engine_cancel") })
        assertEquals(true, cancelEngine.jBool("ok"))
        assertEquals(true, call(buildJsonObject { put("type", "ownmachine.ssh.finish") }).jBool("ok"))
        assertEquals(1, ops.finishCalls)

        val deprecated = call(buildJsonObject { put("type", "ownmachine.open") })
        assertFalse(deprecated.jBool("ok") == true)
        assertEquals("unsupported", deprecated.jObj("error")!!.jStr("code"))
    }

    @Test fun progressEventShapeMatchesContract() {
        val payload = OwnMachineBridge.eventPayload(OwnMachineSetup.State(
            phase = OwnMachineSetup.Phase.RUNNING,
            progress = dev.yoli.pam.ownmachine.InstallProgress(2, "running", reconnecting = true, detect = "{}"),
        ))
        assertEquals("ownmachine.ssh.event", payload.jStr("event"))
        val p = payload.jObj("payload")!!
        assertEquals("running", p.jStr("phase"))
        assertEquals(2L, p.jLong("step"))
        assertEquals(6L, p.jLong("total"))
        assertEquals("running", p.jStr("state"))
        assertEquals(true, p.jBool("reconnecting"))
        assertEquals("{}", p.jStr("detect"))

        val failed = OwnMachineBridge.eventPayload(OwnMachineSetup.State(
            phase = OwnMachineSetup.Phase.FAILED,
            progress = dev.yoli.pam.ownmachine.InstallProgress(3, "error", error = "认证失败", code = "authFailed"),
            hostKeyChanged = true,
        ))
        val fp = failed.jObj("payload")!!
        assertEquals("failed", fp.jStr("phase")); assertEquals("authFailed", fp.jStr("code"))
        assertEquals("认证失败", fp.jStr("error")); assertEquals(true, fp.jBool("host_key_changed"))

        ops.onEvent!!.invoke(failed)
        val raw = pushes.poll(1, TimeUnit.SECONDS)!!
        val frame = ShellContract.parse(raw)!!
        assertEquals("ownmachine", frame.jStr("channel"))
        assertEquals("ownmachine.ssh.event", frame.jObj("data")!!.jStr("event"))
    }

    @Test fun unsupportedOwnMachineMessage() {
        val r = call(buildJsonObject { put("type", "ownmachine.ssh.nope") })
        assertEquals("unsupported", r.jObj("error")!!.jStr("code"))
    }
}
