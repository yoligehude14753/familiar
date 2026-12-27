// OwnMachine SSH 桥：React OwnMachine/AddServer 的 ownmachine.ssh.* 消息 → 现有 Android OwnMachineSetup /
// OwnMachineInstaller / SshJsch / OwnMachineNet。保留原生 SSH 安装（6 步进度、主机指纹 TOFU、信任新指纹、
// 取消、断线重连、模型引擎规划/安装/启动），不再保留重复的原生 OwnMachineScreen 路由。
package dev.yoli.pam.shell

import dev.yoli.pam.Graph
import dev.yoli.pam.R
import dev.yoli.pam.ownmachine.InstallProgress
import dev.yoli.pam.ownmachine.OwnMachineInstaller
import dev.yoli.pam.ownmachine.OwnMachineSetup
import dev.yoli.pam.ownmachine.SshTarget
import dev.yoli.pam.tr
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

interface OwnMachineOps {
    fun status(): JsonObject
    fun start(host: String, port: Int?, user: String?, password: String): JsonObject
    fun cancel(scope: String): JsonObject
    fun retry(): JsonObject
    fun trustHostKey(): JsonObject
    fun forgetPending(): JsonObject
    fun finish(): JsonObject
    suspend fun rpc(method: String, params: JsonObject, timeoutMs: Long?): JsonObject
    fun observe(scope: CoroutineScope, onEvent: (JsonObject) -> Unit)
}

class OwnMachineBridge(
    private val ops: OwnMachineOps,
    private val scope: CoroutineScope,
    private val push: (String) -> Unit,
) {
    init {
        ops.observe(scope) { payload -> pushJson(buildJsonObject { put("channel", "ownmachine"); put("data", payload) }) }
    }

    private fun pushJson(frame: JsonObject) { push(frame.toString()) }

    fun handleMessage(msg: JsonObject, reply: (JsonObject) -> Unit) {
        val type = msg.jStr("type") ?: return reply(ShellContract.error("bad_request", "missing type"))
        when (type) {
            "ownmachine.ssh.status" -> reply(ops.status())
            "ownmachine.ssh.start" -> {
                val host = msg.jStr("host") ?: return reply(ShellContract.error("bad_request", "host required"))
                val port = msg.jLong("port")?.toInt()
                val user = msg.jStr("user")
                val password = msg.jStr("password") ?: ""
                reply(ops.start(host, port, user, password))
            }
            "ownmachine.ssh.cancel" -> reply(ops.cancel(msg.jStr("scope") ?: "install"))
            "ownmachine.ssh.retry" -> reply(ops.retry())
            "ownmachine.ssh.trust_host_key" -> reply(ops.trustHostKey())
            "ownmachine.ssh.engine_plan" -> rpcAsync("models.engine_plan", buildJsonObject {}, 60_000, reply, wrapPlan = true)
            "ownmachine.ssh.engine_install" -> rpcAsync("models.engine_install", buildJsonObject {}, 65_000, reply)
            "ownmachine.ssh.engine_cancel" -> rpcAsync("models.engine_cancel", buildJsonObject {}, 30_000, reply)
            "ownmachine.ssh.engine_start" -> {
                val key = msg.jStr("key") ?: return reply(ShellContract.error("bad_request", "key required"))
                val params = if (key in KNOWN_ENGINE_KINDS) buildJsonObject { put("kind", key) }
                else buildJsonObject { put("engine_id", key) }
                rpcAsync("models.engine_start", params, 35_000, reply)
            }
            "ownmachine.ssh.engine_skip" -> reply(ShellContract.ok("skipped" to JsonPrimitive(msg.jStr("key").orEmpty())))
            "ownmachine.ssh.model_test" -> {
                val key = msg.jStr("key") ?: ""
                val model = msg.jStr("model") ?: ""
                rpcAsync("models.test", buildJsonObject { put("id", key); put("model", model) }, 300_000, reply)
            }
            "ownmachine.ssh.finish" -> reply(ops.finish())
            "ownmachine.ssh.forget_pending" -> reply(ops.forgetPending())
            "ownmachine.open" -> reply(ShellContract.error("unsupported", "ownmachine.open is replaced by ownmachine.ssh.*"))
            else -> reply(ShellContract.error("unsupported", "unknown ownmachine message: $type"))
        }
    }

    private fun rpcAsync(method: String, params: JsonObject, timeoutMs: Long, reply: (JsonObject) -> Unit, wrapPlan: Boolean = false) {
        scope.launch {
            val (r, err) = shellTrySuspend { ops.rpc(method, params, timeoutMs) }
            if (err != null || r == null) { reply(err ?: ShellContract.error("unknown")); return@launch }
            val fields = LinkedHashMap<String, kotlinx.serialization.json.JsonElement>()
            fields["ok"] = JsonPrimitive(true)
            if (wrapPlan) fields["plan"] = r
            for ((k, v) in r) if (k != "ok") fields[k] = v
            reply(ShellContract.ok(fields))
        }
    }

    companion object {
        private val KNOWN_ENGINE_KINDS = setOf("ollama", "lmstudio", "vllm", "llamacpp", "llama_cpp", "mlx", "strata", "sglang", "openai")

        fun eventPayload(state: OwnMachineSetup.State): JsonObject {
            val p: InstallProgress? = state.progress
            return buildJsonObject {
                put("event", "ownmachine.ssh.event")
                val phase = state.phase.name.lowercase()
                val payload = buildJsonObject {
                    put("phase", phase)
                    if (p != null) {
                        put("step", p.step)
                        put("total", 6)
                        put("state", p.state)
                        if (p.error != null) put("error", p.error)
                        if (p.code != null) put("code", p.code)
                        if (p.detect != null) put("detect", p.detect)
                        if (p.reconnecting) put("reconnecting", true)
                    } else {
                        put("step", 0)
                        put("total", 6)
                        put("state", phase)
                    }
                    if (state.hostKeyChanged) put("host_key_changed", true)
                    if (state.hostId != null) put("host_id", state.hostId)
                }
                put("payload", payload)
            }
        }
    }
}

class AndroidOwnMachineOps(private val graph: Graph) : OwnMachineOps {
    override fun status(): JsonObject {
        val st = OwnMachineSetup.state.value
        val p = st.progress
        return buildJsonObject {
            put("ok", true)
            put("phase", st.phase.name.lowercase())
            put("host_key_changed", st.hostKeyChanged)
            if (st.hostId != null) put("host_id", st.hostId)
            if (p != null) {
                put("progress", buildJsonObject {
                    put("step", p.step)
                    put("state", p.state)
                    if (p.error != null) put("error", p.error)
                    if (p.code != null) put("code", p.code)
                    if (p.detect != null) put("detect", p.detect)
                    put("reconnecting", p.reconnecting)
                })
            }
            val pending = OwnMachineSetup.pending(graph)
            if (pending != null) {
                put("pending", buildJsonObject {
                    put("host", pending.host)
                    put("port", pending.port)
                    put("user", pending.user)
                    put("step", pending.step)
                })
            }
        }
    }

    override fun start(host: String, port: Int?, user: String?, password: String): JsonObject {
        if (OwnMachineSetup.state.value.phase == OwnMachineSetup.Phase.RUNNING) {
            return ShellContract.error("too_many", "install already running")
        }
        val target = SshTarget.parse(host.trim()) ?: SshTarget.parse("${user ?: "root"}@$host")
        val h = target?.host ?: host.trim()
        val p = port ?: target?.port ?: 22
        val u = user?.trim()?.takeIf { it.isNotEmpty() } ?: target?.user ?: "root"
        val bad = OwnMachineInstaller.validate(h, p, u, password)
        if (bad != null) return ShellContract.error("bad_request", bad)
        OwnMachineSetup.start(graph, h, p, u, password)
        return ShellContract.ok()
    }

    override fun cancel(scope: String): JsonObject {
        if (scope == "engine") {
            runCatching { graph.scope.launch { graph.client.request("models.engine_cancel", buildJsonObject {}, timeoutMs = 30_000, waitConnectedMs = 5_000) } }
            return ShellContract.ok()
        }
        OwnMachineSetup.reset()
        return ShellContract.ok()
    }

    override fun retry(): JsonObject {
        if (OwnMachineSetup.retry(graph)) return ShellContract.ok()
        return ShellContract.error("bad_request", "no remembered server credentials; fill the form again")
    }

    override fun trustHostKey(): JsonObject {
        OwnMachineSetup.trustNewHostKey()
        return ShellContract.ok()
    }

    override fun forgetPending(): JsonObject {
        OwnMachineSetup.forgetPending(graph)
        return ShellContract.ok()
    }

    override fun finish(): JsonObject {
        OwnMachineSetup.finish(graph)
        return ShellContract.ok()
    }

    override suspend fun rpc(method: String, params: JsonObject, timeoutMs: Long?): JsonObject {
        val total = (timeoutMs ?: 30_000L).coerceAtLeast(1)
        return graph.client.request(method, params, timeoutMs = total, waitConnectedMs = minOf(15_000L, total))
    }

    override fun observe(scope: CoroutineScope, onEvent: (JsonObject) -> Unit) {
        scope.launch {
            OwnMachineSetup.state.collect { st ->
                onEvent(OwnMachineBridge.eventPayload(st))
            }
        }
    }
}
