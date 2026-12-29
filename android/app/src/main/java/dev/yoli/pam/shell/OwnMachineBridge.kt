// OwnMachine SSH 桥：React OwnMachine/AddServer 的 ownmachine.ssh.* 消息 → 现有 Android OwnMachineSetup /
// OwnMachineInstaller / SshJsch / OwnMachineNet。保留原生 SSH 安装（6 步进度、主机指纹 TOFU、信任新指纹、
// 取消、断线重连、模型引擎规划/安装/启动），不再保留重复的原生 OwnMachineScreen 路由。
package dev.yoli.pam.shell

import dev.yoli.pam.Graph
import dev.yoli.pam.net.ConnState
import dev.yoli.pam.ownmachine.InstallProgress
import dev.yoli.pam.ownmachine.OwnMachineInstaller
import dev.yoli.pam.ownmachine.OwnMachineSetup
import dev.yoli.pam.ownmachine.ReadyChecks
import dev.yoli.pam.ownmachine.SshTarget
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.launch
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonNull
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
            "ownmachine.ssh.cancel", "ownmachine.ssh.engine_cancel" -> {
                if (type == "ownmachine.ssh.engine_cancel" || msg.jStr("scope") == "engine") {
                    rpcAsync("models.engine_cancel", buildJsonObject {}, 30_000, reply)
                } else reply(ops.cancel(msg.jStr("scope") ?: "install"))
            }
            "ownmachine.ssh.retry" -> reply(ops.retry())
            "ownmachine.ssh.trust_host_key" -> reply(ops.trustHostKey())
            "ownmachine.ssh.engine_plan" -> rpcAsync("models.engine_plan", buildJsonObject {}, 60_000, reply, wrapPlan = true)
            "ownmachine.ssh.engine_install" -> rpcAsync("models.engine_install", buildJsonObject {}, 65_000, reply)
            "ownmachine.ssh.engine_start" -> {
                val key = msg.jStr("key") ?: return reply(ShellContract.error("bad_request", "key required"))
                val params = if (key in KNOWN_ENGINE_KINDS) buildJsonObject { put("kind", key) }
                else buildJsonObject { put("engine_id", key) }
                rpcAsync("models.engine_start", params, 35_000, reply)
            }
            "ownmachine.ssh.engine_skip" -> reply(ShellContract.ok("skipped" to JsonPrimitive(msg.jStr("key").orEmpty())))
            "ownmachine.ssh.model_test" -> {
                val key = msg.jStr("key") ?: ""
                val url = msg.jStr("url") ?: msg.jStr("base_url") ?: key
                val model = msg.jStr("model") ?: ""
                val params = buildJsonObject {
                    if (key.isNotBlank() && key != url) put("id", key)
                    if (url.startsWith("http://", true) || url.startsWith("https://", true)) put("base_url", url)
                    else if (key.isNotBlank()) put("id", key)
                    put("model", model)
                }
                rpcAsync("models.test", params, 300_000, reply)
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
            if (r.jBool("ok") == false) { reply(r); return@launch }
            reply(ShellContract.ok(if (wrapPlan) r + ("plan" to r) else r))
        }
    }

    companion object {
        private val KNOWN_ENGINE_KINDS = setOf("ollama", "lmstudio", "vllm", "llamacpp", "llama_cpp", "mlx", "strata", "sglang", "openai")

        internal fun modelFields(list: JsonObject?): JsonObject = buildJsonObject {
            // 引擎在运行不代表已有可用来源。旧版 models.list 只有明确返回来源列表时才能据此判断。
            val verified = list?.takeIf {
                it.jBool("ok") != false && (it.jBool("usable") != null || it.jArr("sources") != null)
            }?.let(ReadyChecks::models)
            put("model_ready", verified?.first?.let(::JsonPrimitive) ?: JsonNull)
            if (verified != null) put("share_available", verified.second)
            put("can_auto_setup", false) // Android 的 model_test 只测试，不保存
        }

        fun eventPayload(state: OwnMachineSetup.State, models: JsonObject? = null): JsonObject {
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
                    modelFields(models).forEach { (key, value) -> put(key, value) }
                    put("engine_states", engineStatesOf(p?.detect))
                }
                put("payload", payload)
            }
        }

        /** 从 DETECT_RESULT JSON（progress.detect）生成引擎状态表：键与 Web 归一一致（base_url / start_cmd / kind）。 */
        fun engineStatesOf(detect: String?): JsonObject {
            val root = detect?.let { runCatching { Json.parseToJsonElement(it) as? JsonObject }.getOrNull() } ?: return buildJsonObject {}
            val engines = root["engines"] as? JsonArray ?: return buildJsonObject {}
            return buildJsonObject {
                for (el in engines) {
                    val e = el as? JsonObject ?: continue
                    val baseUrl = e.jStr("base_url").orEmpty()
                    val startCmd = e.jStr("start_cmd")
                    val kind = e.jStr("kind").orEmpty()
                    val key = baseUrl.ifBlank { startCmd ?: kind }
                    if (key.isBlank()) continue
                    put(key, if (e.jStr("state") == "running") "running" else "stopped")
                }
            }
        }
    }
}

class AndroidOwnMachineOps(private val graph: Graph) : OwnMachineOps {
    private var modelFields = OwnMachineBridge.modelFields(null)
    private var verifiedGeneration = 0L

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
            val current = st.phase == OwnMachineSetup.Phase.READY && verifiedGeneration != 0L &&
                verifiedGeneration == graph.client.connectionGeneration && graph.client.lastHelloRaw?.jStr("host_id") == st.hostId
            (if (current) modelFields else OwnMachineBridge.modelFields(null)).forEach { (key, value) -> put(key, value) }
            put("engine_states", OwnMachineBridge.engineStatesOf(p?.detect))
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
        if (OwnMachineSetup.state.value.phase == OwnMachineSetup.Phase.READY) OwnMachineSetup.reset()
        return ShellContract.ok()
    }

    override suspend fun rpc(method: String, params: JsonObject, timeoutMs: Long?): JsonObject {
        val total = (timeoutMs ?: 30_000L).coerceAtLeast(1)
        return graph.client.request(method, params, timeoutMs = total, waitConnectedMs = minOf(15_000L, total))
    }

    override fun observe(scope: CoroutineScope, onEvent: (JsonObject) -> Unit) {
        scope.launch {
            OwnMachineSetup.state.collectLatest { st ->
                verifiedGeneration = 0L
                if (st.phase != OwnMachineSetup.Phase.READY || st.hostId.isNullOrBlank()) {
                    onEvent(OwnMachineBridge.eventPayload(st))
                    return@collectLatest
                }
                // 认领完成后连接仍可能在切换，不能拿上一台机器的模型列表。
                val client = graph.client
                combine(client.generationFlow, client.state) { generation, connection ->
                    if (connection is ConnState.Connected) generation else 0L
                }.distinctUntilChanged().collectLatest check@{ generation ->
                    verifiedGeneration = 0L
                    onEvent(OwnMachineBridge.eventPayload(st))
                    if (generation == 0L || generation != client.connectionGeneration ||
                        client.lastHelloRaw?.jStr("host_id") != st.hostId) return@check
                    val (list, error) = shellTrySuspend {
                        client.request("models.list", waitConnectedMs = 0, expectedGeneration = generation)
                    }
                    if (generation != client.connectionGeneration || OwnMachineSetup.state.value !== st) return@check
                    if (error != null || list?.jBool("ok") == false) {
                        android.util.Log.w("pam", "SSH models.list failed: ${error?.jObj("error")?.jStr("code") ?: "rejected"}")
                        return@check
                    }
                    modelFields = OwnMachineBridge.modelFields(list)
                    verifiedGeneration = generation
                    onEvent(OwnMachineBridge.eventPayload(st, list))
                }
            }
        }
    }
}
