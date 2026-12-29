// 手机任务的 Android 侧接线（契约「手机无障碍服务」§5、§8）：CoreRpcLink（llm.proxy / phone.task.approve / phone.task.progress）、
// MikaEngine（节点树引擎 = MikaScreen + MikaLoop；有 shell 通道时在副屏 AgentScreen 上做）、PhoneTrace（<filesDir>/traces/<run_id>/trace.jsonl + 最后一屏截图）、
// PhoneTaskRunner（在跑的几件任务；喊停、强制结束、让路、Core 重启后接回、后台巡视让路）。
package dev.yoli.pam.hands

import android.app.KeyguardManager
import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.os.Build
import android.os.PowerManager
import android.util.Base64
import dev.yoli.pam.App
import dev.yoli.pam.R
import dev.yoli.pam.accessibility.PamAccessibilityService
import dev.yoli.pam.hands.display.AgentScreen
import dev.yoli.pam.hands.mika.MikaLoop
import dev.yoli.pam.hands.mika.MikaScreen
import dev.yoli.pam.hands.mika.MikaTrace
import dev.yoli.pam.hands.observe.ObserveRules
import dev.yoli.pam.node.hands.RiskClass
import dev.yoli.pam.net.Reconnect
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.str
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.longOrNull
import java.io.ByteArrayOutputStream
import java.io.File
/** [appName]：包名 → 桌面上显示的 App 名（审批卡写「拼多多」，不写包名）。
 *  model / approve 跨短暂断线重试（bugs-0.3.9.2 A9：等审批时手机断线 6 秒，整件任务作废）：approve 每次带同一个 approve_key，Core 认出是同一次审批，不再出第二张卡。 */
/** 手机这边各段等多久，由 Core 随 phone.task 的 waits 下发（core phone_use.waits）：审批、问答回包、任务总长、做完的结果留多久。
 *  没带（旧 Core）或值不像话时用 [DEFAULT]，和以前写死的一样。 */
data class PhoneWaits(val approveMs: Long, val askMs: Long, val maxRunMs: Long, val keepResultMs: Long) {
    companion object {
        val DEFAULT = PhoneWaits(660_000L, 35 * 60_000L, 3 * 60 * 60_000L, 10 * 60_000L)

        fun parse(o: JsonObject?): PhoneWaits {
            if (o == null) return DEFAULT
            fun ms(k: String, d: Long, lo: Long, hi: Long) = (o[k] as? JsonPrimitive)?.longOrNull?.takeIf { it in lo..hi } ?: d
            return PhoneWaits(
                approveMs = ms("approve_ms", DEFAULT.approveMs, 30_000L, 3 * 60 * 60_000L),
                askMs = ms("ask_ms", DEFAULT.askMs, 30_000L, 6 * 60 * 60_000L),
                maxRunMs = ms("max_run_ms", DEFAULT.maxRunMs, 60_000L, 24 * 60 * 60_000L),
                keepResultMs = ms("keep_result_ms", DEFAULT.keepResultMs, 0L, 24 * 60 * 60_000L),
            )
        }
    }
}

class CoreRpcLink(private val token: String, private val waits: PhoneWaits = PhoneWaits.DEFAULT, private val appName: (String) -> String? = { null }) : PhoneCoreLink {
    private val client get() = App.graph.client

    override suspend fun model(system: String, messages: List<Pair<String, String>>): String {
        val arr = JsonArray(messages.map { (role, content) -> jsonOf("role" to role, "content" to content) })
        val r = Reconnect.retrying {
            client.request("llm.proxy", jsonOf("run_token" to token, "system" to system, "messages" to arr, "links" to true, "knowledge" to "inline"), // links：这个版本会 open_link；knowledge：App 知识接在这一屏后面回来，系统提示不动
                timeoutMs = MODEL_TIMEOUT_MS, waitConnectedMs = 15_000)
        }
        lastInline = r.str("inline")?.takeIf { it.isNotBlank() }
        lastTiming = (r["timing"] as? JsonObject)?.mapNotNull { (k, v) -> (v as? JsonPrimitive)?.longOrNull?.let { k to it } }?.toMap().orEmpty()
        return r.str("text") ?: error("llm.proxy 没有返回 text")
    }

    @Volatile override var lastTiming: Map<String, Long> = emptyMap()
        private set

    @Volatile override var lastInline: String? = null
        private set

    /** 这件任务里出过付款卡（risk=money）：留存策略按它判付款类（见 [PhoneTrace.isPayment]） */
    @Volatile var moneyCarded = false

    override var approvalAction: String = ""

    override suspend fun approve(risk: RiskClass, label: String, app: String?, reason: String, detail: String?): PhoneApproval =
        approve(risk, label, app, reason, detail, unlabeled = false)

    override suspend fun approve(risk: RiskClass, label: String, app: String?, reason: String, detail: String?, unlabeled: Boolean): PhoneApproval =
        approve(risk, label, app, reason, detail, unlabeled, null)

    override suspend fun approve(risk: RiskClass, label: String, app: String?, reason: String, detail: String?, unlabeled: Boolean, riskSource: String?): PhoneApproval {
        if (risk == RiskClass.MONEY) moneyCarded = true
        // 资金安全的前提（S16-F1）：每次 approve 一个新 key；同一 key 只在断线（Reconnect.TRANSIENT）时重发，说明上次回包没收到、也就没点；
        // Core 对同一 key 的重发回原结果，循环对一次 approve 的返回最多执行一次 act。改这里要同时守住这三条。
        val key = java.util.UUID.randomUUID().toString()
        val params = jsonOf("run_token" to token, "risk" to risk.wire, "label" to label, "app" to app, "app_name" to app?.let(appName),
            "reason" to reason, "detail" to detail, "approve_key" to key, "action" to approvalAction, "unlabeled" to (if (unlabeled) true else null), "risk_source" to riskSource)
        keyFrameLater()
        val r = Reconnect.retrying { client.request("phone.task.approve", params, timeoutMs = waits.approveMs, waitConnectedMs = 15_000) }
        return PhoneApproval(r.bool("allowed") == true, r.str("message").orEmpty(), r.str("decision").orEmpty())
    }

    override suspend fun progress(step: Int, text: String) = progress(step, text, null)

    /** 不等回包（以前每步同步等这一趟，约 0.4 s）：在后台按顺序发，排着的旧步被新步顶掉。 */
    override suspend fun progress(step: Int, text: String, app: String?) = progress(step, text, app, null)

    override suspend fun progress(step: Int, text: String, app: String?, page: String?) {
        latest.set(step)
        sends.launch {
            sending.withLock {
                if (latest.get() != step) return@withLock
                val rows = synchronized(timings) { timings.toList() }
                val r = withTimeoutOrNull(6_000) {
                    runCatching {
                        client.request("phone.task.progress", jsonOf("run_token" to token, "step" to step, "text" to text, "app" to app, "page" to page,
                            "screen" to if (frames != null) "display" else "foreground", "timings" to JsonArray(rows)), timeoutMs = 5_000, waitConnectedMs = 1_000)
                    }.getOrNull()
                }
                if (r != null) synchronized(timings) { repeat(minOf(rows.size, timings.size)) { timings.removeFirst() } }
                // 有人看着：每步都有、并接着隔一会儿传；没人看：按 [frameRule] 和网络计不计流量定这一步传不传
                if (r?.bool("frame") == true) startFrames()
                else if (r != null) { framing?.cancel(); if (frameRule.afterStep(step, metered())) sends.launch { sendFrame(force = false) } }
            }
        }
    }

    /** 每一步的 trace 行（带分段）：随下一次进展带给 Core，记进任务记录；没带走的随结果带（[drainTimings]） */
    private val timings = ArrayDeque<JsonObject>()

    fun timing(line: JsonObject) = synchronized(timings) {
        timings.addLast(line)
        while (timings.size > MAX_TIMINGS) timings.removeFirst()
    }

    fun drainTimings(): JsonArray = synchronized(timings) { JsonArray(timings.toList()).also { timings.clear() } }

    /** 后台屏的一帧（JPEG）；在主屏上做、没有后台屏时为 null，聊天里的卡画占位。 */
    @Volatile var frames: (() -> ByteArray?)? = null
    private var framing: Job? = null

    /** 有人在看这件事的手机卡时，Core 在进展回包里给 frame=true（docs/design/phone-card.md）：隔 FRAME_EVERY_MS 传一帧后台屏
     *  （和上一帧一样就不传，同 Mika CapsulePreview.previewFrames，每 FRAME_REFRESH 轮照样传一次好问还要不要），回包 watch=false 就停。 */
    private fun startFrames() {
        if (frames == null || framing?.isActive == true) return
        framing = sends.launch {
            var idle = 0
            while (true) {
                val watch = sendFrame(force = ++idle >= FRAME_REFRESH)
                if (watch != null) idle = 0
                if (watch == false) break
                delay(FRAME_EVERY_MS)
            }
        }
    }

    @Volatile private var lastFrame = 0

    /** 传一帧后台屏；和上一帧一样（[force] 除外）不传。回 Core 说的还有没有人看，没传为 null。 */
    private suspend fun sendFrame(force: Boolean): Boolean? {
        val jpg = runCatching { frames?.invoke() }.getOrNull() ?: return null
        val h = jpg.contentHashCode()
        if (h == lastFrame && !force) return null
        val o = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        BitmapFactory.decodeByteArray(jpg, 0, jpg.size, o)
        val r = runCatching {
            client.request("phone.task.frame", jsonOf("run_token" to token, "jpeg_b64" to Base64.encodeToString(jpg, Base64.NO_WRAP), "w" to o.outWidth, "h" to o.outHeight),
                timeoutMs = 8_000, waitConnectedMs = 1_000)
        }.getOrNull() ?: return null
        lastFrame = h
        return r.bool("watch") == true
    }

    /** Core 下发的每步传帧规则（policy `[phone_frames]`） */
    @Volatile var frameRule = FrameRule()
    /** 当前网络按流量计费；读不到按计费算 */
    @Volatile var metered: () -> Boolean = { true }

    /** 最后一步、停下等用户：没人看时按 [FrameRule.keyMoment] 也传一帧，卡上停在这一刻的画面 */
    suspend fun keyFrame() {
        if (frames != null && (framing?.isActive == true || frameRule.keyMoment(metered()))) withTimeoutOrNull(KEY_FRAME_MS) { sendFrame(force = false) }
    }

    private fun keyFrameLater() { sends.launch { keyFrame() } }

    /** 任务结束：不再传帧。 */
    fun close() { framing?.cancel(); frames = null }

    /** ask_key 同 approve_key：断线重连后用同一个 key 重发，Core 接着等原来那一次，不出第二张卡。 */
    override suspend fun ask(kind: AskKind, question: String, options: List<String>, foreground: Boolean): PhoneAsk {
        val params = jsonOf("run_token" to token, "kind" to kind.wire, "question" to question.takeIf { kind != AskKind.DONE },
            "answer" to question.takeIf { kind == AskKind.DONE }, "options" to JsonArray(options.map { JsonPrimitive(it) }),
            "foreground" to foreground, "moved_checked" to true, "locked" to locked(App.graph.app),
            "ask_key" to java.util.UUID.randomUUID().toString())
        keyFrameLater()
        val r = try {
            Reconnect.retrying { client.request("phone.task.ask", params, timeoutMs = waits.askMs, waitConnectedMs = 15_000) }
        } catch (e: RpcException) {
            if (e.code == "unknown_method") return PhoneAsk.Unsupported
            throw e
        }
        return when {
            r.bool("stop") == true -> PhoneAsk.Stop
            r.bool("close") == true -> PhoneAsk.Close
            r.bool("timeout") == true -> PhoneAsk.Timeout
            else -> PhoneAsk.Reply(r.str("text").orEmpty(), handedBack = r.bool("handed_back") == true)
        }
    }

    /** 手机锁着屏或黑着屏：交给用户时如实告诉 Core「解锁后才看得到」。 */
    private fun locked(ctx: Context): Boolean {
        val keyguard = ctx.getSystemService(KeyguardManager::class.java)?.isKeyguardLocked == true
        val dark = ctx.getSystemService(PowerManager::class.java)?.isInteractive == false
        return keyguard || dark
    }

    /** 用户在手机通知上点了「好了」：交还给在等的那一步。 */
    suspend fun handback(): String? = runCatching {
        client.request("phone.task.handback", jsonOf("run_token" to token), timeoutMs = 10_000, waitConnectedMs = 5_000).str("receipt")
    }.getOrNull()
    private val sends = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val sending = Mutex()
    private val latest = java.util.concurrent.atomic.AtomicInteger(0)

    companion object {
        const val MODEL_TIMEOUT_MS = 120_000L
        const val FRAME_EVERY_MS = 1_500L
        /** 没送到 Core 的 trace 行最多攒这么多（同 Core phone_timing.MAX_ROWS） */
        const val MAX_TIMINGS = 60
        const val FRAME_REFRESH = 8
        /** 最后一步那一帧最多等这么久，不拖住结果 */
        const val KEY_FRAME_MS = 3_000L
        /** 卡上的小画面只有 68–76dp 宽、点开放大看个大概：360 宽、质量 60 约 20–40 KB，远低于 Core 的 FRAME_MAX_B64 */
        const val FRAME_WIDTH = 360
        const val FRAME_QUALITY = 60
    }
}

class PhoneTrace(ctx: Context, runId: String) : MikaTrace {
    val dir = File(ctx.filesDir, "traces/${safe(runId)}").apply { mkdirs() }
    private val file = File(dir, "trace.jsonl")

    init { runCatching { prune(dir.parentFile!!, System.currentTimeMillis()) } }

    companion object {
        /** AccessibilityService.ERROR_TAKE_SCREENSHOT_SECURE_WINDOW */
        const val SECURE_WINDOW = 5
        /** 过程文件的留存策略（和 Core 的 phone-runs 同一口径：PAM_PHONE_RUN_KEEP / PAM_PHONE_RUN_KEEP_S 默认值） */
        const val KEEP = 5
        const val MAX_AGE_MS = 3L * 24 * 3600 * 1000
        const val LAST_SCREEN = "last.jpg"

        /** 删 [dir] 下的最后一屏截图。删不掉不影响任务结果，记一条日志；返回是否已经没有这张图 */
        fun dropScreen(dir: File): Boolean {
            val f = File(dir, LAST_SCREEN)
            if (!f.exists()) return true
            val ok = runCatching { f.delete() }.getOrDefault(false) && !f.exists()
            if (!ok) runCatching { dev.yoli.pam.diag.AppLog.w("hands", "付款类任务的最后一屏没删掉：${dir.name}") }
            return ok
        }

        /** 付款类：Core 派任务时 intent=buy，或这件任务里出过付款卡（risk=money）。只看这两个事实，不看模型怎么说 */
        fun isPayment(kind: TaskKind, moneyCarded: Boolean): Boolean = kind == TaskKind.PAY || moneyCarded

        private fun safe(runId: String) = runId.replace(Regex("[^A-Za-z0-9_-]"), "_")

        /** 过程文件（轨迹、最后一屏）只留最近 KEEP 次、且不超过 MAX_AGE_MS；返回删掉的目录名 */
        fun prune(root: File, now: Long, keep: Int = KEEP, maxAgeMs: Long = MAX_AGE_MS): List<String> {
            val dirs = root.listFiles { f -> f.isDirectory }.orEmpty().sortedByDescending { it.lastModified() }
            val gone = dirs.filterIndexed { i, d -> i >= keep || now - d.lastModified() > maxAgeMs }
            gone.forEach { it.deleteRecursively() }
            return gone.map { it.name }
        }

        /** Core 删了这些手机任务（phone.runs.deleted：所在对话删了、或被忘掉）：本机的过程文件一起删 */
        fun drop(ctx: Context, runIds: List<String>) {
            for (id in runIds) runCatching { File(ctx.filesDir, "traces/${safe(id)}").deleteRecursively() }
        }

        fun line(engine: String, step: Int, digest: Long, action: String, risk: String?, result: String, ms: Long, t: Map<String, Any>): JsonObject =
            jsonOf("step" to step, "ts_ms" to System.currentTimeMillis(), "engine" to engine, "screen_digest" to java.lang.Long.toHexString(digest),
                "action" to action, "risk" to risk, "result" to result, "ms" to ms, "t" to t.takeIf { it.isNotEmpty() }?.let { m -> JsonObject(m.mapValues { when (val v = it.value) { is Number -> JsonPrimitive(v); else -> JsonPrimitive(v.toString()) } }) })
    }

    override fun step(step: Int, screenHash: Long, action: String, risk: String?, result: String, ms: Long) =
        timed(step, screenHash, action, risk, result, ms, emptyMap())

    override fun timed(step: Int, screenHash: Long, action: String, risk: String?, result: String, ms: Long, t: Map<String, Any>) =
        append(line(PhoneEngines.MIKA, step, screenHash, action, risk, result, ms, t))

    /** 每一行 trace 也交给 [tee]（CoreRpcLink.timing：随下一次进展带给 Core，记进任务记录 phone/<run>/steps.jsonl） */
    @Volatile var tee: ((JsonObject) -> Unit)? = null

    fun append(line: JsonObject) {
        runCatching { file.appendText(line.toString() + "\n") }
        if (line["t"] != null) runCatching { tee?.invoke(line) }
    }

    val relative: String get() = "traces/${dir.name}/trace.jsonl"

    /** 付款类任务做完：删掉最后一屏截图，只留 trace.jsonl（删除逻辑在 [dropScreen]） */
    fun dropScreen(): Boolean = dropScreen(dir)

    /** 最后一屏截图：在副屏上做的取副屏最新一帧；否则无障碍截主屏（API 30+），安全窗口（FLAG_SECURE）截不到时把该包记进被动观察的跳过表。 */
    fun lastScreen(screen: AgentScreen? = null): String? {
        if (screen != null) return screen.jpeg()?.let { jpg ->
            runCatching { File(dir, LAST_SCREEN).writeBytes(jpg) }
            Base64.encodeToString(jpg, Base64.NO_WRAP)
        }
        if (Build.VERSION.SDK_INT < 30) return null
        val svc = PamAccessibilityService.get() ?: return null
        val shot = svc.captureScreenshot()
        val bmp = shot.bitmap
        if (bmp == null) {
            if (shot.errorMessage?.contains("code=$SECURE_WINDOW") == true) svc.foregroundPackage().first?.let(ObserveRules::markSecure)
            return null
        }
        return try {
            val scale = 720f / maxOf(bmp.width, 1)
            val small = if (scale < 1f) Bitmap.createScaledBitmap(bmp, 720, (bmp.height * scale).toInt(), true) else bmp
            val out = ByteArrayOutputStream()
            small.compress(Bitmap.CompressFormat.JPEG, 70, out)
            runCatching { File(dir, LAST_SCREEN).writeBytes(out.toByteArray()) }
            if (small !== bmp) small.recycle()
            Base64.encodeToString(out.toByteArray(), Base64.NO_WRAP)
        } finally {
            bmp.recycle()
        }
    }
}

/** [canLook]：这次有截图模式兜底——节点树读不全或模型说找不到目标时交给它（outcome=fallback）；没有时不提、不交。 */
class MikaEngine(private val ctx: Context, private val trace: PhoneTrace, private val canLook: Boolean = false, private val screen: AgentScreen? = null) : PhoneEngine {
    override val name = PhoneEngines.MIKA

    override fun unavailable(sdk: Int): String? = when {
        sdk < PhoneEngines.MIKA_MIN_SDK -> phoneText(R.string.phone_step_android12)
        PamAccessibilityService.get() == null -> phoneText(R.string.phone_step_a11y_setup)
        else -> null
    }

    override suspend fun run(req: PhoneTaskRequest, link: PhoneCoreLink, stop: StopSignal): PhoneTaskResult =
        withContext(Dispatchers.IO) {
            val port = MikaScreen(ctx, screen, req.links, MainYield(ctx, stop, req.screenGate) { why -> runCatching { link.progress(0, why) } })
            val guarded = req.guard?.let { GuardedMikaPort(port, it) { why -> runCatching { link.progress(0, why) } } } ?: port
            MikaLoop(guarded, link, trace, canLook = canLook, shots = dev.yoli.pam.hands.vision.ShotFirst.shared).run(req, stop)
        }
}

/**
 * 手机上在跑的任务。谁先谁后、同时几件由 Core 的任务中心定（core/src/pam/phone/phone_center.py，照搬 Mika TaskRegistry / ResourceScheduler）；
 * 这里只守住手机自己的底线：每件各占一块后台屏，在主屏上做的（没有 shell 通道、或微信这类只能前台做的）同一时间只有一件，最多 [MAX_RUNS] 件；
 * 后台巡视只在空着时跑，用户交办的来了它让路。被动观察在有任务时暂停。
 */
object PhoneTaskRunner {
    /** 后台巡视（hands/watch/AppWatch）占位时用的 engine 名：用户交办的任务来了它让路 */
    const val WATCH = "watch"
    const val MAX_RUNS = 4
    /** 做完的结果默认留这么久（Core 下发的 waits.keep_result_ms 优先）：Core 重启后经 phone.task.attach 来取 */
    const val KEEP_RESULT_MS = 10 * 60_000L

    /** [token]：这件任务的 run_token（通知上点「好了」时凭它交还）；[foreground]：在用户的主屏上做。 */
    data class Current(val runId: String, val engine: String, val startedMs: Long, val stop: StopSignal, val token: String? = null) {
        /** 目标（「Familiar 正在操作」常驻通知上写在做什么） */
        @Volatile var goal = ""
        @Volatile var foreground = false
        @Volatile var step = 0
        @Volatile var last: String? = null
        /** 跑这件任务的协程：强制结束时取消它，收尾（关后台屏、放开占位）在它的 finally 里 */
        @Volatile var job: Job? = null
        /** 被强制结束的（Core 带 force 取消，或喊停后超过宽限还没收尾） */
        @Volatile var forced = false
        /** 做完的结果留多久（Core 下发） */
        @Volatile var keepResultMs = KEEP_RESULT_MS
        /** 用户在这件任务里点「现在可以」的时刻（毫秒）；随结果交回 Core，同一件事的续做 run 凭它不再问 */
        @Volatile var consentAtMs = 0L
        /** 让路（phone.task.pause）：调模型、审批、问用户前挂着 */
        val gate = PauseGate()
        /** 结果：phone.task 自己交，Core 重启后 phone.task.attach 也从这里等 */
        val result = CompletableDeferred<JsonObject>()
        val background: Boolean get() = engine == WATCH
    }

    private val runs = LinkedHashMap<String, Current>()
    /** run_id → (留到什么时候, 结果) */
    private val done = HashMap<String, Pair<Long, JsonObject>>()
    /** 第二块后台屏建不出来过：报给 Core，之后按一次一件排（Mika ParallelCapability） */
    @Volatile var secondDisplayFailed = false

    val running: Boolean get() = synchronized(this) { runs.isNotEmpty() }
    fun all(): List<Current> = synchronized(this) { runs.values.toList() }
    fun get(runId: String): Current? = synchronized(this) { runs[runId] }
    /** 占着的那件（多件时取最早的用户任务）：旧版 status 的单件字段用 */
    fun now(): Current? = all().let { l -> l.firstOrNull { !it.background } ?: l.firstOrNull() }

    @Synchronized fun claim(c: Current): Boolean {
        // 同一个 run_id 已经在跑（Core 重发 / 重连后又发了一遍 phone.task）：不能占第二次。原来会把登记表里那件换成新的，老的那件还在操作手机，
        // 却再也喊不停、收不到暂停（cancel / pause 按 run_id 找，找到的是新的），两件同时点同一个页面
        if (runs.containsKey(c.runId)) return false
        if (runs.isEmpty()) { runs[c.runId] = c; notice(); return true }
        val others = runs.values
        if (c.background || others.any { it.background }) return false // 巡视只在空着时跑；占着的巡视先 yieldBackground
        if (others.size >= MAX_RUNS || c.foreground || others.any { it.foreground }) return false
        runs[c.runId] = c
        notice()
        return true
    }

    @Synchronized fun release(c: Current) {
        if (runs[c.runId] === c) runs.remove(c.runId)
        notice()
    }

    /** 「Familiar 正在操作」常驻通知跟着在做的交办任务走（后台巡视不算）；单测里没有 App.graph，发不出就算了。 */
    private fun notice() {
        val goals = runs.values.filter { !it.background }.map { it.runId to it.goal }
        runCatching { dev.yoli.pam.App.graph.notifier.phoneOperating(goals) }
    }

    /** 这件任务改在主屏上做（后台屏没建出来）：主屏上同时只能有一件，别的在跑就不行，记下第二块屏建不出来。 */
    @Synchronized fun toForeground(c: Current): Boolean {
        if (runs.values.any { it !== c }) { secondDisplayFailed = true; return false }
        c.foreground = true
        return true
    }

    /** 做完了：交给在等的（phone.task 自己、或 Core 重启后的 phone.task.attach），并留 [Current.keepResultMs]。 */
    @Synchronized fun finished(c: Current, out: JsonObject, nowMs: Long = System.currentTimeMillis()) {
        check(runs[c.runId] !== c) { "任务占位尚未释放，不能交回结束结果" }
        c.result.complete(out)
        done.entries.removeAll { it.value.first < nowMs }
        if (c.keepResultMs > 0) done[c.runId] = (nowMs + c.keepResultMs) to out
    }

    /** Core 重启后接回：还在跑的等它做完，刚做完、还在留的直接给；都没有为 null。 */
    suspend fun attach(runId: String, nowMs: Long = System.currentTimeMillis()): JsonObject? {
        val (cur, kept) = synchronized(this) { runs[runId] to done[runId]?.takeIf { it.first >= nowMs }?.second }
        return cur?.result?.await() ?: kept
    }

    /** 喊停：规划循环在当前动作后停，等审批 / 等模型 / 等用户的那一下立刻返回。[runId] 不给 = 停所有用户交办的。[force]：不等它自己收尾，直接取消跑它的协程。 */
    fun cancel(runId: String?, why: String, force: Boolean = false): Boolean {
        val hit = all().filter { if (runId != null) it.runId == runId else !it.background }
        for (c in hit) {
            c.stop.request(why)
            if (force) force(c)
        }
        return hit.isNotEmpty()
    }

    fun force(c: Current) {
        c.forced = true
        c.job?.cancel()
    }

    fun pause(runId: String): Boolean = get(runId)?.gate?.let { it.pause(); true } ?: false
    fun resume(runId: String): Boolean = get(runId)?.gate?.let { it.resume(); true } ?: false

    /** 交给用户的通知上点了「好了」：凭这件任务的 run_token 交还给 Core 在等的那一步。 */
    fun handBack(runId: String) {
        val c = get(runId) ?: return App.graph.notifier.cancelPhoneHandover(runId)
        val token = c.token ?: return
        App.graph.scope.launch {
            CoreRpcLink(token).handback()
            App.graph.notifier.cancelPhoneHandover(runId)
        }
    }

    /** 用户交办的任务来了：占着的是后台巡视就让它停下，最多等 [waitMs] 它放手。返回巡视是不是已经让开（空着为 true；只有用户任务在跑为 false）。 */
    suspend fun yieldBackground(waitMs: Long = 15_000, pollMs: Long = 100): Boolean {
        val l = all()
        if (l.isEmpty()) return true
        val bg = l.firstOrNull { it.background } ?: return false
        bg.stop.request("用户交办的手机任务来了，巡视让路")
        var waited = 0L
        while (get(bg.runId) === bg && waited < waitMs) {
            delay(pollMs)
            waited += pollMs
        }
        return get(bg.runId) == null
    }
}
