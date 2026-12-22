// 截图引擎（S1）的 Android 侧接线：VisionEngine（PhoneEngine，每次任务按 phone.task 的 vision 参数新建，交给 PhoneEngines.run 当兜底）、
// AndroidVisionPort（AccessibilityService.takeScreenshot 对绑定的副屏或主屏实时截屏，压成 JPEG + 灰度格；读屏与手势复用节点树引擎的 MikaScreen：dispatchGesture 点 / 滑、
// ACTION_SET_TEXT 输入、全局返回 / 回桌面）、VisionRpc（phone.vision.step，凭本次 run_token）、VisionTraceFile（同一个 trace.jsonl，engine=s1）。
package dev.yoli.pam.hands.vision

import dev.yoli.pam.hands.Settle

import android.content.Context
import android.graphics.Bitmap
import android.os.Build
import android.os.SystemClock
import android.util.Base64
import dev.yoli.pam.App
import dev.yoli.pam.accessibility.PamAccessibilityService
import dev.yoli.pam.hands.ForegroundApps
import dev.yoli.pam.hands.GuardedVisionPort
import dev.yoli.pam.hands.PhoneCoreLink
import dev.yoli.pam.hands.PhoneEngine
import dev.yoli.pam.hands.MainYield
import dev.yoli.pam.hands.PhoneEngines
import dev.yoli.pam.hands.PhoneLink
import dev.yoli.pam.hands.PhoneTaskRequest
import dev.yoli.pam.hands.PhoneTaskResult
import dev.yoli.pam.hands.PhoneTrace
import dev.yoli.pam.hands.StopSignal
import dev.yoli.pam.hands.display.AgentScreen
import dev.yoli.pam.hands.mika.ActResult
import dev.yoli.pam.hands.mika.MikaAction
import dev.yoli.pam.hands.mika.MikaScreen
import dev.yoli.pam.hands.mika.ScreenReader
import dev.yoli.pam.hands.mika.ScreenSnapshot
import dev.yoli.pam.hands.observe.ObserveRules
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.str
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.longOrNull
import java.io.ByteArrayOutputStream

class VisionEngine(
    private val ctx: Context,
    private val trace: PhoneTrace,
    private val gate: VisionGate,
    private val token: String,
    private val screen: AgentScreen? = null,
    private val settle: Settle.Config = Settle.Config(),
) : PhoneEngine {
    override val name = PhoneEngines.S1

    override fun unavailable(sdk: Int): String? = gate.why(sdk, PamAccessibilityService.get() != null)

    override suspend fun run(req: PhoneTaskRequest, link: PhoneCoreLink, stop: StopSignal): PhoneTaskResult = withContext(Dispatchers.IO) {
        val port = AndroidVisionPort(ctx, screen, req.links, MainYield(ctx, stop, req.screenGate) { why -> runCatching { link.progress(0, why) } })
        VisionLoop(
            // 换引擎不绕过前台核对：同一件任务的 guard 随 req 带过来，每个会碰屏的动作先核对前台是不是目标 App
            req.guard?.let { GuardedVisionPort(port, it) { why -> runCatching { link.progress(0, why) } } } ?: port, VisionRpc(token),
            approve = { risk, label, app, reason, detail, action ->
                link.approvalAction = action
                link.approve(risk, label, app, reason, detail)
            },
            progress = { step, text -> link.progress(step, text) }, trace = VisionTraceFile(trace),
            ask = { kind, question, options, front -> link.ask(kind, question, options, front) }, settle = settle,
            onFramed = ForegroundApps::unlearn,
        ).run(req, stop)
    }

    /** phone.task 结果里的 vision：这次有没有截图模式、没有的原因（Core 照实转给模型，没有就不说有截图兜底）。 */
    fun report(sdk: Int): JsonObject = unavailable(sdk).let { jsonOf("available" to (it == null), "reason" to it.orEmpty()) }

    companion object {
        fun gate(p: JsonObject): VisionGate = p.obj("vision").let { v -> VisionGate(v?.bool("available"), v?.str("reason")) }
    }
}

internal class AndroidVisionPort(ctx: Context, private val display: AgentScreen? = null, links: List<PhoneLink> = emptyList(), share: MainYield? = null) : VisionPort {
    private val screen = MikaScreen(ctx, display, links, share)

    override suspend fun observe(): ScreenSnapshot = screen.observe()

    override fun watchTree(before: Long): Settle.Tree = screen.watchTree(before)

    override suspend fun act(a: MikaAction, s: ScreenSnapshot): ActResult = screen.act(a, s)

    override suspend fun foreground(): String? = screen.foreground()

    override suspend fun handToUser(): Boolean = screen.handToUser()

    override suspend fun takeBack() = screen.takeBack()

    override fun appLabel(pkg: String): String? = screen.appLabel(pkg)

    override suspend fun holdForCall(stop: StopSignal): String? = screen.holdForCall(stop)

    override val background: Boolean get() = display != null

    private var captureSequence = 0L

    override val requiresObservationStamp: Boolean get() = true

    override suspend fun observationStamp(): ObservationStamp? {
        val svc = PamAccessibilityService.get() ?: return null
        val windows = screen.windowsOrNull(svc) ?: return null
        val window = ScreenReader.topAppWindow(windows)
        val (width, height) = screen.size()
        return ObservationStamp(display?.displayId ?: android.view.Display.DEFAULT_DISPLAY, window?.id ?: -1,
            window?.root?.packageName?.toString(), width, height, ScreenReader.hash(windows), SystemClock.uptimeMillis())
    }

    override suspend fun capture(): Shot {
        // 副屏与主屏一样发起系统截图请求。预览缓存没有窗口采集身份，不能作为动作观察。
        val displayId = display?.displayId ?: android.view.Display.DEFAULT_DISPLAY
        if (Build.VERSION.SDK_INT < VisionGate.MIN_SDK) return Shot(null, error = "Android 11 以下不能用无障碍截屏")
        val svc = PamAccessibilityService.get() ?: return Shot(null, error = "无障碍服务没在运行")
        var r = svc.captureScreenshot(displayId)
        if (r.bitmap == null && r.errorMessage?.contains("code=$INTERVAL_TOO_SHORT") == true) { // 两次截屏间隔太短（系统限每秒约 3 张）
            delay(400)
            r = svc.captureScreenshot(displayId)
        }
        val bmp = r.bitmap ?: return if (r.errorMessage?.contains("code=${PhoneTrace.SECURE_WINDOW}") == true) {
            screen.foreground()?.let(ObserveRules::markSecure)
            Shot(null, secure = true)
        } else Shot(null, error = r.errorMessage ?: r.errorCode)
        return try { encode(bmp, CaptureIdentity(displayId, ++captureSequence, r.capturedAtUptimeMs)) } finally { bmp.recycle() }
    }

    override suspend fun peek(): IntArray? {
        if (display != null) {
            val bmp = display.frame(PEEK_WIDTH) ?: return null
            return try { grid(bmp) } finally { bmp.recycle() }
        }
        if (Build.VERSION.SDK_INT < VisionGate.MIN_SDK) return null
        val svc = PamAccessibilityService.get() ?: return null
        var r = svc.captureScreenshot()
        if (r.bitmap == null && r.errorMessage?.contains("code=$INTERVAL_TOO_SHORT") == true) {
            delay(400)
            r = svc.captureScreenshot()
        }
        val bmp = r.bitmap ?: return null
        return try { grid(bmp) } finally { bmp.recycle() }
    }

    private fun grid(bmp: Bitmap): IntArray {
        val (gw, gh) = if (bmp.width <= bmp.height) GRID_SHORT to GRID_LONG else GRID_LONG to GRID_SHORT
        val tiny = Bitmap.createScaledBitmap(bmp, gw, gh, true)
        val px = IntArray(gw * gh)
        tiny.getPixels(px, 0, gw, 0, 0, gw, gh)
        if (tiny !== bmp) tiny.recycle()
        return IntArray(px.size) { i -> val c = px[i]; (((c shr 16) and 0xff) * 299 + ((c shr 8) and 0xff) * 587 + (c and 0xff) * 114) / 1000 }
    }

    private fun encode(bmp: Bitmap, identity: CaptureIdentity): Shot {
        val w = bmp.width
        val h = bmp.height
        val scale = minOf(1f, SHORT_SIDE / minOf(w, h).coerceAtLeast(1), LONG_SIDE / maxOf(w, h).coerceAtLeast(1))
        val small = if (scale < 1f) Bitmap.createScaledBitmap(bmp, (w * scale).toInt().coerceAtLeast(1), (h * scale).toInt().coerceAtLeast(1), true) else bmp
        val out = ByteArrayOutputStream()
        small.compress(Bitmap.CompressFormat.JPEG, JPEG_QUALITY, out)
        val sw = small.width
        val sh = small.height
        if (small !== bmp) small.recycle()
        return Shot(Base64.encodeToString(out.toByteArray(), Base64.NO_WRAP), sw, sh, w, h, grid(bmp), captureIdentity = identity)
    }

    private companion object {
        const val SHORT_SIDE = 720f
        const val LONG_SIDE = 1600f
        const val JPEG_QUALITY = 70
        const val GRID_SHORT = 18
        const val GRID_LONG = 32
        /** peek 先把副屏帧缩到这么宽再缩成格子，免得每 350 ms 复制一整帧高分辨率 */
        const val PEEK_WIDTH = 144
        /** AccessibilityService.ERROR_TAKE_SCREENSHOT_INTERVAL_TIME_SHORT */
        const val INTERVAL_TOO_SHORT = 3
    }
}

internal class VisionRpc(private val token: String) : VisionBrain {
    override suspend fun step(req: PhoneTaskRequest, ask: VisionAsk): VisionReply {
        val p = jsonOf(
            "run_token" to token, "step" to ask.step, "max_steps" to ask.maxSteps,
            "image_b64" to ask.shot.b64, "image_mime" to "image/jpeg", "image_w" to ask.shot.imageW, "image_h" to ask.shot.imageH,
            "screen_w" to ask.shot.screenW, "screen_h" to ask.shot.screenH, "package" to ask.packageName, "nodes" to ask.nodes, "page_text" to ask.pageText.ifBlank { null },
            "history" to ask.history.takeLast(12), "feedback" to ask.feedback, "wrap_up" to ask.wrapUp, "wrap_reason" to ask.wrapReason, "notes" to ask.notes,
            "goal" to req.goal, "constraints" to req.constraints, "app_hint" to req.appHint, "language" to req.language,
            "links" to true, // 这个版本会 open_link：Core 才把使用知识里的可直达页面列给模型
        )
        val r = App.graph.client.request("phone.vision.step", p, timeoutMs = MODEL_TIMEOUT_MS, waitConnectedMs = 15_000)
        val timing = r.obj("timing")?.mapNotNull { (k, v) -> (v as? JsonPrimitive)?.longOrNull?.let { k to it } }?.toMap().orEmpty()
        return VisionReply(r.obj("action")?.toString(), r.str("thought").orEmpty(), r.str("risk"), r.str("error"), r.str("note"), timing)
    }

    private companion object {
        const val MODEL_TIMEOUT_MS = 120_000L
    }
}

/** 同一个 trace.jsonl（engine=s1），经 [PhoneTrace.append] 写，带分段的行同样交给 Core。 */
internal class VisionTraceFile(private val trace: PhoneTrace) : VisionTrace {
    override fun step(step: Int, digest: Long, action: String, risk: String?, result: String, ms: Long) =
        timed(step, digest, action, risk, result, ms, emptyMap())

    override fun timed(step: Int, digest: Long, action: String, risk: String?, result: String, ms: Long, t: Map<String, Any>) =
        trace.append(PhoneTrace.line(PhoneEngines.S1, step, digest, action, risk, result, ms, t))
}
