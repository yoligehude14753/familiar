// 「装到我的服务器」一次安装的进程级状态：安装跑在 Graph.scope 里，离开页面、转屏都不打断；页面只观察 [OwnMachineSetup.state]。
// 密码只作为 start 的参数交给这一次安装，不进状态、不存盘。就绪页的检查项逻辑在 [ReadyChecks]（单测 OwnMachineInstallTest）：
// 模型一行由 Core 自己探测登记（models.autosetup / models.adopt，docs/design/onboarding.md §3.1），这里只解析结果。
package dev.yoli.pam.ownmachine

import dev.yoli.pam.Graph
import dev.yoli.pam.R
import dev.yoli.pam.net.AuthApi
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull

object OwnMachineSetup {
    enum class Phase { IDLE, RUNNING, FAILED, READY }
    /** hostKeyChanged：SSH 主机密钥变化，由用户核对后决定是否继续（[trustNewHostKey]） */
    data class State(val phase: Phase = Phase.IDLE, val progress: InstallProgress? = null, val hostId: String? = null, val hostKeyChanged: Boolean = false)

    private val _state = MutableStateFlow(State())
    val state: StateFlow<State> = _state
    private var job: Job? = null
    /** 最近一次 start 的参数（只在内存，reset 时丢掉）：ownmachine.ssh.retry 用它重放，不落盘密码 */
    private var lastArgs: (() -> Unit)? = null
    /** 进度页正显示着（SshProgress 写）：正看着就不再发系统通知 */
    @Volatile var watching = false
    /** 主机密钥变了停下时留着这次的参数，用户确认后原样再装；密码只在内存，reset 时丢掉 */
    private var again: (() -> Unit)? = null

    @Synchronized fun start(g: Graph, host: String, port: Int, user: String, password: String) {
        if (job?.isActive == true) return
        lastArgs = { start(g, host, port, user, password) }
        again = null
        _state.value = State(Phase.RUNNING, InstallProgress(0))
        val kv = dev.yoli.pam.ui.PlainKv.of(g.app)
        Pending.save(kv, Pending(host.trim(), port, user.trim(), 0))
        job = g.scope.launch {
            val inst = OwnMachineInstaller(
                ssh = JschConnector(PrefsKnownHosts(g.app)),
                relay = HttpRelayApi(g.http),
                script = { downloadInstallScript(g.http) },
                adopt = { ClaimLogin.adopt(g, it) },
                onProgress = { p -> _state.update { it.copy(progress = p) }; Pending.save(kv, Pending(host.trim(), port, user.trim(), p.step)) },
            )
            try {
                val p = inst.run(host, port, user, password)
                Pending.clear(kv)
                synchronized(this@OwnMachineSetup) { lastArgs = null }
                _state.update { it.copy(phase = Phase.READY, hostId = p.hostId) }
            } catch (e: CancellationException) {
                synchronized(this@OwnMachineSetup) { lastArgs = null; again = null }
                _state.value = State(); throw e
            } catch (e: Throwable) {
                val changed = e is SshError.HostFingerprintMismatch
                if (changed) synchronized(this@OwnMachineSetup) {
                    again = { PrefsKnownHosts(g.app).remove(SshLogic.hostId(host.trim(), port)); start(g, host, port, user, password) }
                }
                _state.update { it.copy(phase = Phase.FAILED, hostKeyChanged = changed) } // 进度里已带 error / code
                notifyFailed(g, _state.value.progress)
            }
        }
    }

    /** 用户确认服务器身份后，忘掉这台服务器的旧密钥，用同样的地址、账号、密码从头接着装 */
    @Synchronized fun trustNewHostKey() { val f = again ?: return; again = null; job = null; f() }

    /** 回到表单（重试 / 离开就绪页）：还在跑就停掉；内存里的密码参数一起丢掉 */
    @Synchronized fun reset() { job?.cancel(); job = null; again = null; lastArgs = null; _state.value = State() }

    /** 用最近一次（仍在内存里的）参数重新装：没装过 / 已 reset 返回 false */
    @Synchronized fun retry(g: Graph): Boolean {
        if (job?.isActive == true) return true
        val f = lastArgs ?: return false
        again = null
        job = null
        f()
        return true
    }

    /** 不再续装（用户点了「不用了」或装好了）：待装记录与内存里的密码参数一起丢掉。 */
    @Synchronized fun forgetPending(g: Graph) {
        Pending.clear(dev.yoli.pam.ui.PlainKv.of(g.app))
        lastArgs = null
        again = null
    }

    /** 装好并结束（ownmachine.ssh.finish）：不再续装，清掉密码闭包。 */
    @Synchronized fun finish(g: Graph) {
        Pending.clear(dev.yoli.pam.ui.PlainKv.of(g.app))
        lastArgs = null
        again = null
    }
    /** 上次装到一半 App 被关掉 / 进程被杀：表单里预填、提示接着装（密码不存，要再填） */
    fun pending(g: Graph): Pending? = if (job?.isActive == true) null else Pending.load(dev.yoli.pam.ui.PlainKv.of(g.app))

    /** 装的时候离开了这一页：没装成发一条系统通知（受总开关和「推到系统通知的事」管），回到这一页还能看到原因 */
    private fun notifyFailed(g: Graph, p: InstallProgress?) {
        if (watching && g.isForeground()) return
        if (!dev.yoli.pam.service.NotifyPrefs.allowed(g.app) || !dev.yoli.pam.service.NotifyPrefs.pushes(g.app, "blocked")) return
        val why = p?.error ?: tr(InstallSteps.errorTextRes(p?.code) ?: R.string.oms_msg_failed)
        runCatching { g.notifier.installFailed(tr(R.string.oms_notify_failed), why) }
    }

    /** 预填进表单的「用户@地址[:端口]」 */
    fun serverText(p: Pending) = "${p.user}@${p.host}" + if (p.port != 22) ":${p.port}" else ""

    /** 装到一半的那台：只记地址、端口、用户名和装到第几步，密码不存 */
    data class Pending(val host: String, val port: Int, val user: String, val step: Int) {
        companion object {
            private const val KEY = "own_machine_pending"
            fun save(kv: dev.yoli.pam.ui.PlainKv, p: Pending) = kv.put(KEY, listOf(p.host, p.port, p.user, p.step).joinToString("\n"))
            fun clear(kv: dev.yoli.pam.ui.PlainKv) = kv.put(KEY, "")
            fun load(kv: dev.yoli.pam.ui.PlainKv): Pending? {
                val f = kv.get(KEY)?.split('\n') ?: return null
                if (f.size != 4 || f[0].isBlank() || f[2].isBlank()) return null
                return Pending(f[0], f[1].toIntOrNull() ?: return null, f[2], f[3].toIntOrNull() ?: 0)
            }
        }
    }
}

/** 就绪页每一行（同 Mac ReadyView.ReadyLine） */
sealed interface ReadyLine {
    data object Checking : ReadyLine
    data object Ok : ReadyLine
    data class Failed(val reason: String) : ReadyLine
    data class Unverified(val reason: String) : ReadyLine
}

/** models.autosetup 候选里的一台引擎：就绪页显示 [label] 和默认模型，「接上」时把 base_url / model 原样交给 models.adopt */
data class EngineChoice(val name: String, val host: String, val baseUrl: String, val model: String?) {
    val label: String get() {
        val title = when {
            name.equals("strata", ignoreCase = true) -> tr(R.string.mdl_platform)
            name.isBlank() -> tr(R.string.mdl_model)
            else -> name
        }
        return if (host.isBlank() || AuthApi.urlKind(baseUrl) == "local") title else "$title · $host"
    }
}

/** models.autosetup 回包。status：already / ok = 有可用来源了；choose = 局域网里找到候选，要用户点一下；none / failed = 没接上，reason 是原因 */
data class AutoSetup(val status: String, val reason: String, val candidates: List<EngineChoice>) {
    val connected: Boolean get() = status == "already" || status == "ok"
}

object ReadyChecks {
    private val DEAD_SHARE = setOf("invalid_token", "revoked", "kicked", "expired")
    private val AUTO_STATUS = setOf("already", "ok", "choose", "none", "failed")

    /** models.autosetup 回包 → [AutoSetup]；status 不认识返回 null（当作 Core 没有这个能力）。
     * 候选里没有 base_url 的、停着的（state=stopped，接不上）丢掉；默认模型没给时取 models 第一个 */
    fun autosetup(v: JsonObject): AutoSetup? {
        val status = v.str("status")?.takeIf { it in AUTO_STATUS } ?: return null
        val cands = (v["candidates"] as? JsonArray).orEmpty().mapNotNull { e ->
            val o = e as? JsonObject ?: return@mapNotNull null
            val url = o.str("base_url")?.takeIf { it.isNotBlank() && o.str("state") != "stopped" } ?: return@mapNotNull null
            val model = o.str("model")?.takeIf { it.isNotBlank() }
                ?: (o["models"] as? JsonArray)?.firstNotNullOfOrNull { m -> (m as? JsonPrimitive)?.takeIf { it.isString }?.content?.takeIf { it.isNotBlank() } }
            EngineChoice(o.str("name")?.takeIf { it.isNotBlank() } ?: o.str("kind").orEmpty(), o.str("host").orEmpty(), url, model)
        }
        return AutoSetup(status, v.str("reason").orEmpty().trim(), cands)
    }

    /** models.adopt 回包 → null 表示接上了（saved）；其余保留诊断原因，界面按渠道显示。 */
    fun adoptError(v: JsonObject): String? = if (v.bool("saved") == true) null else v.str("error").orEmpty().trim()

    /** 同 Core model_sources.usable（Mac ModelSetupEntry.usable）：开着、key 解得开；平台组要有 provider；共享来源没被踢 / 撤销 / 过期 */
    fun usable(rows: List<JsonObject>): Boolean = rows.any { r ->
        if (r.bool("enabled") != true || r.bool("unreadable") == true) return@any false
        if (r.str("kind") == "platform") return@any (r["providers"] as? JsonArray)?.isNotEmpty() == true
        if (r.str("kind") == "share" && r.str("state")?.let { it in DEAD_SHARE } == true) return@any false
        true
    }

    /** models.list 回包 → (有没有可用来源, 共享算力链接能不能用)；旧 Core 没有 usable 时按来源行自己算 */
    fun models(v: JsonObject): Pair<Boolean, Boolean> {
        val u = v.bool("usable") ?: usable((v["sources"] as? JsonArray).orEmpty().mapNotNull { it as? JsonObject })
        return u to ((v["share"] as? JsonObject)?.bool("available") ?: false)
    }

    /** GET /v1/browser/selfcheck → 云电脑一行：仅使用状态，说明由当前渠道提供 */
    fun browser(code: Int, body: String, unparsed: String, failedDefault: String): ReadyLine {
        if (code != 200) return ReadyLine.Unverified(unparsed)
        val o = runCatching { dev.yoli.pam.proto.FrameCodec.json.parseToJsonElement(body) as JsonObject }.getOrNull()
        return when (o?.str("status")) {
            "ok" -> ReadyLine.Ok
            "failed" -> ReadyLine.Failed(failedDefault)
            else -> ReadyLine.Unverified(unparsed)
        }
    }

    private fun JsonObject.bool(k: String): Boolean? = (this[k] as? JsonPrimitive)?.booleanOrNull
}
