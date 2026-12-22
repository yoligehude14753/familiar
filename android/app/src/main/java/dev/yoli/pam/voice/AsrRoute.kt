// 语音输入走本机还是服务器（docs/design/voice-input.md「本地和服务器自动切换」，用户 11-12 定；11-17 定自带模型为主、卡时交给 Core，系统本机识别不参与）。
// 识别方式（每台设备各自设，「语音输入」功能的详情页，ui/VoiceRecognitionMode.kt）：自动（默认）/ 只用这台手机 / 只用服务器。
// 「自动」：自带模型能用就用它；模型没下完、引擎启动失败 / 模型损坏过、可用内存低、识别跟不上说话速度时改走服务器（Core）；
// 服务器不可用（没连上、Core 不支持或关着、路数满了）就留在本机；两边都不行如实说原因。只在开始听的那一刻选，一次听写中途不换。
// Core 的模型还没下好（reason = no_model）不算不可用：照常发请求，Core 由此开始下，这一次点击显示进度（ServerDictationEngine）。
// 阈值随 hello_ok.voice.client 由 Core 下发（policies/voice.toml [client]），读不到用 [Policy] 的默认值。这里是不碰系统的纯逻辑。
package dev.yoli.pam.voice

import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.str
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.doubleOrNull

object AsrRoute {
    enum class Mode(val key: String) { Auto("auto"), Local("local"), Server("server");
        companion object { fun of(k: String?): Mode = entries.firstOrNull { it.key == k } ?: Auto }
    }

    data class Policy(val minAvailMemMb: Long = 400, val slowRtf: Double = 1.0, val slowWindowS: Double = 3.0,
                      val retryLocalAfterS: Long = 1800, val autoDownload: String = "unmetered") {
        companion object {
            /** hello_ok.voice.client；缺的键、类型不对的键用默认值 */
            fun from(o: JsonObject?): Policy {
                val d = Policy()
                if (o == null) return d
                fun num(k: String) = (o[k] as? JsonPrimitive)?.doubleOrNull?.takeIf { it > 0 }
                return Policy(num("min_avail_mem_mb")?.toLong() ?: d.minAvailMemMb, num("slow_rtf") ?: d.slowRtf, num("slow_window_s") ?: d.slowWindowS,
                    num("retry_local_after_s")?.toLong() ?: d.retryLocalAfterS,
                    (o["model_auto_download"] as? JsonPrimitive)?.contentOrNull?.takeIf { it in setOf("unmetered", "always", "never") } ?: d.autoDownload)
            }
        }
    }

    /** Core 自己那份识别模型的状态（hello_ok.voice.server.model / voice.model 事件）：[state] missing | downloading | ready，[error] 上次下载为什么没成。 */
    data class CoreModel(val state: String, val have: Long, val size: Long, val error: String? = null, val ask: Boolean = false) {
        val ready: Boolean get() = state == "ready" && error == null
        companion object {
            /** {state, have, size, error?}；没有 state 当没有 */
            fun of(o: JsonObject?): CoreModel? {
                val st = o?.str("state") ?: return null
                return CoreModel(st, o.long("have") ?: 0, o.long("size") ?: 0, o.str("error"), o.bool("ask") == true)
            }
        }
    }

    /** 服务器识别的状态：[reason] 不可用时为什么（offline / off / no_engine / no_model / engine_failed）；可用时为 null。[model] Core 模型的下载状态。 */
    data class Server(val available: Boolean, val reason: String? = null, val model: CoreModel? = null) {
        /** 能不能去请求：可用，或只是 Core 的模型还没下好（请求会让 Core 开始下） */
        val usable: Boolean get() = available || reason == NO_MODEL

        /** 收到 voice.model 事件后的状态：Core 的模型下好了（原来只差模型）就变成可用；下载中 / 失败更新进度；别的不可用原因（关着、没装引擎）不变。 */
        fun after(m: CoreModel?): Server = when {
            m == null -> this
            m.ready && reason == NO_MODEL -> Server(true, null, m)
            !m.ready && available -> Server(false, NO_MODEL, m)
            else -> copy(model = m)
        }
        companion object {
            const val NO_MODEL = "no_model"
            val OFFLINE = Server(false, "offline")
        }
    }

    /** 在等 Core 下模型（这一次点击没开始）时，收到新的模型状态怎么办：继续等（更新进度）/ 下好了（收起等待，用户再点一次）/ 带 error（按服务器出错显示） */
    enum class CoreWait { Keep, Ready, Failed }

    fun coreWait(m: CoreModel?): CoreWait = when {
        m == null -> CoreWait.Keep
        m.error != null -> CoreWait.Failed
        m.ready -> CoreWait.Ready
        else -> CoreWait.Keep
    }

    /** 本机这阵子出过的问题（进程内记着）：引擎启动失败、跟不上的时刻（单调时钟 ms）；过了 retry_local_after_s 再试本机。 */
    data class Health(val failedAt: Long? = null, val slowAt: Long? = null)

    enum class Use { Local, Server, None }

    /** 为什么用服务器（[Use.Server]）或为什么都不行（[Use.None]，[local] / [server] 各一条原因，界面拼一句话）。 */
    enum class Because { Ready, ModelNotReady, LocalFailed, LowMemory, Slow, LocalNone, ServerOnly }

    data class Decision(val use: Use, val because: Because, val server: String = "")

    /** 本机引擎（VoiceInput.choose 的结果）能不能直接开始听。 */
    fun localReady(e: VoiceInput.Engine): Boolean = e == VoiceInput.Engine.Sherpa

    /** 本机这次为什么不该用（「自动」下改走服务器的理由）；null = 本机好好的。 */
    fun localTrouble(local: VoiceInput.Engine, lowMemory: Boolean, h: Health, now: Long, p: Policy): Because? {
        val win = p.retryLocalAfterS * 1000
        return when {
            local == VoiceInput.Engine.Offer || local == VoiceInput.Engine.Pending -> Because.ModelNotReady
            !localReady(local) -> Because.LocalNone
            h.failedAt != null && now - h.failedAt < win -> Because.LocalFailed
            lowMemory -> Because.LowMemory
            h.slowAt != null && now - h.slowAt < win -> Because.Slow
            else -> null
        }
    }

    fun decide(mode: Mode, local: VoiceInput.Engine, server: Server, lowMemory: Boolean, h: Health, now: Long, p: Policy = Policy()): Decision =
        when (mode) {
            Mode.Local -> if (localReady(local)) Decision(Use.Local, Because.Ready) else Decision(Use.None, localTrouble(local, false, h, now, p) ?: Because.LocalNone)
            Mode.Server -> if (server.usable) Decision(Use.Server, Because.ServerOnly, server.reason.orEmpty()) else Decision(Use.None, Because.ServerOnly, server.reason.orEmpty())
            Mode.Auto -> {
                val trouble = localTrouble(local, lowMemory, h, now, p)
                when {
                    trouble == null -> Decision(Use.Local, Because.Ready)
                    server.usable -> Decision(Use.Server, trouble, server.reason.orEmpty())
                    localReady(local) -> Decision(Use.Local, Because.Ready, server.reason.orEmpty()) // 本机不太好，但服务器也不行：留在本机
                    else -> Decision(Use.None, trouble, server.reason.orEmpty())
                }
            }
        }

    /** 这次失败算不算「这个引擎不可用」（可以换另一边）：本机 = 引擎起不来 / 模型损坏；服务器 = 忙 / 用不了。没给权限、麦克风被占是用户或硬件的事，换引擎没用。 */
    fun engineFault(failed: Use, why: VoiceInput.Why): Boolean = when (failed) {
        Use.Local -> why == VoiceInput.Why.EngineFailed || why == VoiceInput.Why.ModelCorrupt
        Use.Server -> why == VoiceInput.Why.ServerBusy || why == VoiceInput.Why.ServerDown
        Use.None -> false
    }

    /**
     * 开始后马上失败（还没认出一个字）时这一下要不要换另一边接着听：「自动」下，本机引擎不可用（起不来、模型损坏）就试服务器，服务器忙 / 不可用 / 断了就试本机。
     * 已经认出字以后不换（一次听写中途不换引擎）；用户或硬件类的原因不换。
     */
    fun fallback(mode: Mode, failed: Use, why: VoiceInput.Why, heardAny: Boolean, local: VoiceInput.Engine, server: Server): Use? = when {
        mode != Mode.Auto || heardAny || !engineFault(failed, why) -> null
        failed == Use.Local && server.usable -> Use.Server
        failed == Use.Server && localReady(local) -> Use.Local
        else -> null
    }

    /** 「自动」时要不要在后台下本机模型（系统识别不参与，每台手机都要自带模型）：只用服务器、只用本机（本机模式照旧用户点了才下）不自动下；按 policy 看网络。 */
    fun autoDownload(mode: Mode, p: Policy, metered: Boolean): Boolean = mode == Mode.Auto && when (p.autoDownload) {
        "always" -> true
        "never" -> false
        else -> !metered
    }

    /** 本机识别跟不上：处理耗时 / 音频时长持续 [Policy.slowWindowS] 秒超过 [Policy.slowRtf]（每块累计，中间有一块跟得上就重新算）。 */
    class SlowMeter(private val p: Policy) {
        private var overMs = 0.0
        var tripped = false; private set

        /** 送进一块：[audioMs] 这块音频多长，[workMs] 处理用了多久。返回是否已判为跟不上。 */
        fun add(audioMs: Double, workMs: Double): Boolean {
            if (audioMs <= 0) return tripped
            if (workMs / audioMs > p.slowRtf) overMs += audioMs else overMs = 0.0
            if (overMs >= p.slowWindowS * 1000) tripped = true
            return tripped
        }
    }

    // ---- 进程里的状态（输入栏和设置页共用）----
    private val _mode = MutableStateFlow(Mode.Auto)
    val mode: StateFlow<Mode> = _mode
    @Volatile var health = Health(); private set

    private const val PREFS = "asr_route"
    @Volatile private var loaded = false
    fun load(ctx: android.content.Context) {
        if (loaded) return
        loaded = true
        _mode.value = Mode.of(ctx.getSharedPreferences(PREFS, android.content.Context.MODE_PRIVATE).getString("mode", null))
    }
    fun setMode(ctx: android.content.Context, m: Mode) {
        ctx.getSharedPreferences(PREFS, android.content.Context.MODE_PRIVATE).edit().putString("mode", m.key).apply()
        loaded = true
        _mode.value = m
    }

    fun markFailed(now: Long) { health = health.copy(failedAt = now) }
    fun markSlow(now: Long) { health = health.copy(slowAt = now) }
    fun clearFailed() { if (health.failedAt != null) health = health.copy(failedAt = null) }
}
