// 截图引擎（S1，契约「手机操作器」引擎选择 / phone.vision.step）的规划循环：截屏 → 经 Core 的 phone.vision.step 让能看图的模型定动作（0–999 坐标）
// → 护栏 / 审批（同节点树引擎：PhoneGuard + Core 按按钮文字标的风险取更严，经 phone.task.approve）→ 用无障碍手势执行 → 下一屏比对效果，
// 直到 done / 问用户 / 做不到 / 停。节点树读不全时（小米桌面、自绘页面、WebView、游戏）由 Mika 交过来，或 Android 11 上直接用。
// 问用户（带选项）、交给用户亲手做、做完了和节点树引擎一样停在原页经 phone.task.ask 等，答复回来接着做（T-168）；Core 不认才结束。
// 安全窗口（FLAG_SECURE：支付、密码页）截不到或截出全黑时交给用户，不盲点。界面变没变看截图缩略灰度格（ScreenDiff），节点树变了也算。
// 设计自写：一步一个动作、每步只带当前一张截图和文字历史、到了目标页就交回原文、步数用完先收尾再报失败（思路参考 Open-AutoGLM / Mobile-Agent-v3 /
// AppAgent / droidrun，不含它们的代码）。纯 Kotlin：屏幕经 VisionPort、模型经 VisionBrain，单测用假实现驱动。
package dev.yoli.pam.hands.vision

import dev.yoli.pam.R
import dev.yoli.pam.hands.phoneText
import dev.yoli.pam.hands.phoneAppName
import dev.yoli.pam.hands.Settle
import dev.yoli.pam.hands.AskKind
import dev.yoli.pam.hands.ModelRetry
import dev.yoli.pam.hands.PageBounce
import dev.yoli.pam.hands.UserDenials
import dev.yoli.pam.hands.PhoneApproval
import dev.yoli.pam.hands.PhoneAsk
import dev.yoli.pam.hands.PhoneEngines
import dev.yoli.pam.hands.PhoneGuard
import dev.yoli.pam.hands.PhoneTaskRequest
import dev.yoli.pam.hands.PhoneTaskResult
import dev.yoli.pam.hands.StallClock
import dev.yoli.pam.hands.StopSignal
import dev.yoli.pam.hands.StoppableLink
import dev.yoli.pam.hands.mika.ActResult
import dev.yoli.pam.hands.mika.MikaAction
import dev.yoli.pam.hands.mika.ScreenSnapshot
import dev.yoli.pam.hands.mika.ScreenText
import dev.yoli.pam.hands.mika.StepTiming
import dev.yoli.pam.hands.mika.denormalize
import dev.yoli.pam.hands.mika.normalize
import dev.yoli.pam.node.hands.RiskClass
import kotlinx.coroutines.delay
import kotlin.math.abs

/** 一张截图。[b64] 是发给模型的 JPEG（base64），尺寸 [imageW]×[imageH]；[screenW]×[screenH] 是原始屏幕像素；[grid] 是缩成小格的灰度（0–255），
 *  判断界面变没变、是不是全黑。截不到时 [b64]=null：[secure] = 系统说是安全窗口，其余原因在 [error]。 */
class Shot(
    val b64: String?,
    val imageW: Int = 0,
    val imageH: Int = 0,
    val screenW: Int = 0,
    val screenH: Int = 0,
    val grid: IntArray = IntArray(0),
    val secure: Boolean = false,
    val error: String? = null,
    val captureIdentity: CaptureIdentity? = null,
)

/** Identity returned by the platform capture request, never inferred from the current window. */
data class CaptureIdentity(val displayId: Int, val sequence: Long, val capturedAtUptimeMs: Long)

/**
 * 一次观察的屏幕身份标识，用于校验 [VisionPort.capture] 和 [VisionPort.observe] 属于同一屏幕状态。
 * [displayId] 屏幕编号，[activeWindowId] 前台 App 窗口 ID，[packageName] 前台包名，
 * [width]/[height] 屏幕像素尺寸，[treeHash] 节点树内容指纹（ScreenReader.hash）。
 * [isCompatibleWith] 比较窗口、尺寸与节点内容；[sampledAtUptimeMs] 只标记采样时间。
 */
data class ObservationStamp(
    val displayId: Int,
    val activeWindowId: Int,
    val packageName: String?,
    val width: Int,
    val height: Int,
    val treeHash: Long,
    val sampledAtUptimeMs: Long = 0,
) {
    fun isCompatibleWith(other: ObservationStamp): Boolean = isSameWindowAs(other) && treeHash == other.treeHash

    /** 动作前只核对设备和窗口身份，不复核页面内容。 */
    fun isSameWindowAs(other: ObservationStamp): Boolean =
        displayId == other.displayId &&
        activeWindowId == other.activeWindowId &&
        packageName == other.packageName &&
        width == other.width &&
        height == other.height
}

interface VisionPort {
    suspend fun capture(): Shot
    /** 只取当前一帧的灰度格（不压 JPEG），动作后等画面落定用（[Settle]）；取不到 / 不支持为 null，就不等。 */
    suspend fun peek(): IntArray? = null
    /** 能读到的节点树（截图模式下可能只有几个元素），护栏和审批的落点文字用它。 */
    suspend fun observe(): ScreenSnapshot
    suspend fun act(a: MikaAction, s: ScreenSnapshot): ActResult
    fun watchTree(before: Long): Settle.Tree? = null
    /** 同 MikaPort：把这一页交给用户（后台屏上的挪到主屏），返回它现在是不是在前台；[takeBack] 用户做好了挪回来 */
    suspend fun handToUser(): Boolean = true
    suspend fun takeBack() {}
    fun appLabel(pkg: String): String? = null
    /** 来电 / 通话中（T-169）：挂着等到通话结束，返回给模型的那句；没在通话为 null */
    suspend fun holdForCall(stop: StopSignal): String? = null
    /** 被操作的那块屏最上面的 App 包名（同 MikaPort.foreground），动作前的前台核对用；读不到为 null */
    suspend fun foreground(): String? = null
    /** 在后台屏（shell 通道的副屏）上做：这里全黑多半是 App 不让在后台屏上看，不是安全窗口 */
    val background: Boolean get() = false
    /**
     * 读取当前屏幕的身份标识（displayId、活动窗口 ID、包名、尺寸、树哈希）。
     * [capture] 前后各调一次，两次不兼容说明截图和节点树来自不同窗口状态，该帧应丢弃重采。
     * 旧实现或测试桩返回 null 时不做一致性校验，行为与之前相同。
     */
    suspend fun observationStamp(): ObservationStamp? = null
    /** 支持标记的端口读不到窗口时须重采，不能当成不支持标记的端口放行。 */
    val requiresObservationStamp: Boolean get() = false
}

/** 一步要交给模型的东西；[wrapUp] = 不能再动手，只能 done / infeasible / ask_user。 */
class VisionAsk(
    val step: Int,
    val maxSteps: Int,
    val shot: Shot,
    val packageName: String?,
    val nodes: String,
    val history: List<String>,
    val feedback: String?,
    val wrapUp: Boolean = false,
    val wrapReason: String? = null,
    /** 前面几屏模型记下的、要带回的内容（截图翻过去就看不到了） */
    val notes: List<String> = emptyList(),
    /** 整页文字（[PhoneGuard.checkoutDetail]：从上往下取、底栏几行单独留）。不进模型的提示，只给 Core 读付款页的金额：[nodes] 只有前 1200 字，底栏的实付金额常在被截掉的尾部 */
    val pageText: String = "",
)

/** Core 回的一步：[action] 是 MikaAction 认的 JSON（坐标是截图上的 0–999）；[risk] 是模型报的风险（money / outbound / destructive / none，缺或不合法为 null，手机端按缺失送审）；拿不到动作时 [error] 说明。 */
data class VisionReply(val action: String?, val thought: String = "", val risk: String? = null, val error: String? = null, val note: String? = null,
                       /** Core 这一步的分段（core_ms / model_ms / in_tok …，同 llm.proxy 的 timing） */
                       val timing: Map<String, Long> = emptyMap())

fun interface VisionBrain {
    suspend fun step(req: PhoneTaskRequest, ask: VisionAsk): VisionReply
}

/** 每步一行 trace（契约 §8，engine=s1）。 */
fun interface VisionTrace {
    fun step(step: Int, digest: Long, action: String, risk: String?, result: String, ms: Long)
    /** 带分段的一行，[t] 同节点树引擎的 StepTiming：read = 截图 + 读节点，model = 手机发出到收到 Core 的回复（含上传截图；减 core_core_ms 是线路和上传），
     *  approve / act / settle 同节点树；chars 是一起发的节点文字，img_kb 是截图 base64 的 KB 数，reask 是解析不了就地重问的次数。 */
    fun timed(step: Int, digest: Long, action: String, risk: String?, result: String, ms: Long, t: Map<String, Any>) =
        step(step, digest, action, risk, result, ms)
}

/** 截图缩略灰度格的比较。 */
object ScreenDiff {
    const val CELL_DELTA = 24
    /** 有这么多格亮度变了超过 [CELL_DELTA] 才算界面变了（光标闪烁、时钟跳一下不算） */
    const val MIN_CELLS = 3

    fun changed(a: IntArray, b: IntArray): Boolean {
        if (a.isEmpty() || a.size != b.size) return true
        return a.indices.count { abs(a[it] - b[it]) > CELL_DELTA } >= MIN_CELLS
    }

    /** 整屏几乎全黑：有的系统对安全窗口不报错、直接给黑图。 */
    fun blank(g: IntArray): Boolean = g.isNotEmpty() && g.max() < 16

    /** 内容区（去掉最上面 [TOP] 的状态栏 / 标题栏和最下面 [BOTTOM]）几乎是一种颜色：内嵌网页、列表还在加载的白屏 / 灰屏。
     *  灰度格按行存，按下标截一段就是按行截。 */
    fun plain(g: IntArray): Boolean {
        if (g.size < 16) return false
        val body = g.copyOfRange((g.size * TOP).toInt(), (g.size * (1 - BOTTOM)).toInt())
        val mid = body.sorted()[body.size / 2]
        return body.count { abs(it - mid) <= PLAIN_DELTA } >= body.size * PLAIN_SHARE
    }

    private const val TOP = 0.15
    private const val BOTTOM = 0.05
    private const val PLAIN_DELTA = 4
    private const val PLAIN_SHARE = 0.96

    fun digest(g: IntArray): Long = g.fold(1125899906842597L) { h, v -> 31 * h + (v shr 4) }
}

/** 截图模式里交给用户的系统确认框所在的包（权限框、小米「Familiar 想要打开 X」、安装确认）；与 Core 侧同一份名单。 */
object VisionSafety {
    val SYSTEM_DIALOGS = setOf(
        "com.miui.securitycenter", "com.lbe.security.miui", "com.android.permissioncontroller", "com.google.android.permissioncontroller",
        "com.android.packageinstaller", "com.google.android.packageinstaller",
    )
    private val permanentAllow = Regex("始终允许|总是允许|一律允许|永久允许|仅在使用中允许|使用时允许|always allow|allow all the time|while using the app", RegexOption.IGNORE_CASE)

    fun systemConfirm(a: MikaAction, pkg: String?): String? {
        val touches = a is MikaAction.Tap || a is MikaAction.Type || a is MikaAction.Swipe || a is MikaAction.Scroll || a is MikaAction.Enter || a is MikaAction.Clear
        if (!touches) return null
        if (pkg !in SYSTEM_DIALOGS && !(a is MikaAction.Tap && permanentAllow.containsMatchIn(a.label))) return null
        return phoneText(R.string.phone_step_confirm)
    }

    val SECURE get() = phoneText(R.string.phone_step_secure)
}

class VisionLoop(
    private val port: VisionPort,
    private val brain: VisionBrain,
    private val approve: suspend (RiskClass, String, String?, String, String?, String) -> PhoneApproval,
    private val progress: suspend (Int, String) -> Unit = { _, _ -> },
    private val trace: VisionTrace = VisionTrace { _, _, _, _, _, _ -> },
    private val now: () -> Long = { System.nanoTime() / 1_000_000 },
    private val pause: suspend (Long) -> Unit = { delay(it) },
    private val retry: ModelRetry = ModelRetry(),
    /** 挂在这一页等用户（同节点树引擎的 phone.task.ask：问用户带选项、交给用户亲手做、做完待续），答复回来在原页接着做；
     *  Core 不认 phone.task.ask 时回 Unsupported，照旧以 needs_user / done 结束 */
    private val ask: suspend (AskKind, String, List<String>, Boolean) -> PhoneAsk = { _, _, _, _ -> PhoneAsk.Unsupported },
    /** 动作后等画面落定的阈值（Core policy 下发） */
    private val settle: Settle.Config = Settle.Config(),
    /** 在后台屏上这个 App（包名）截出了正常画面：手机把它从「只走主屏」名单里移出（误学的纠正） */
    private val onFramed: (String) -> Unit = {},
) {
    companion object {
        const val DEFAULT_MAX_STEPS = 30
        /** 第一次重截（800ms）还黑之后，再隔这么久复测各一次：启动页、内嵌网页加载、App 冷启动动画通常几秒内出画面（11-18 12306 能在后台屏跑 16/41 步，误判过）。
         *  累计再等 8.5 秒仍黑、且节点树也读不到字，才算这个 App 不让在后台屏上看。 */
        val BLOCK_RECHECK_MS = listOf(1500L, 3000L, 4000L)
        /** 连续这么多步没推进（回复解析不了 / 动作没执行 / 界面没变）就收尾；第 [RETRY_AT] 步起提醒按 [RETRY_NOTE] 换做法 */
        const val MAX_FAILURES = 6
        const val RETRY_AT = 3
        const val RETRY_NOTE = "已经连续几步没推进。收尾前按这个顺序换做法，每样只试一次：" +
            "输入框就 type 带上它的 x、y；格子或列表行点它文字正中；back 回上一页再重新进来；open_app 从 App 首页重走。都试过还不行再 infeasible，写清卡在哪一页、试过什么。"
        /** 同一屏同一个动作：原样重试 [StallClock.RETRIES] 次（第 NOTE_AT 次提醒换做法），还要再做就收尾（T-170） */
        const val NOTE_AT = 3
        const val STOP_AT = StallClock.RETRIES + 2
        /** 截图模式里元素表只作参考（读不全才来的这里），带短一点：每步少几百 token */
        const val NODES_CHARS = 1200
        const val NOTE = "你已经在没变的屏幕上把同一个动作做了三次。不要再重复：要办的事已经做成、要带回的内容已经在截图上就 done（没看到的信息写一句没看到）；" +
            "否则换位置、滚动、返回，或者用 infeasible 结束并说明看到了什么。"
        const val MAX_NOTES = 10
        /** 往同一个方向连续翻这么多屏就提醒：多半已经翻过了要读的内容（订单列表下面接着的是无尽的推荐流） */
        const val SCROLL_NOTE_AT = 6
        const val SCROLL_NOTE = "已经往同一个方向连续翻了好几屏。要读的列表多半已经翻完了（下面是推荐流 / 广告就是到底了）：按记下的内容 done，没找到的写一句没找到，不要再翻。"
        /** 划了画面没变（这页是内嵌网页不吃划动，或已经到底）：第 2 次起提醒换办法，不要原样再划（真机 0.3.9.78 12306 车次列表划三次一点没动） */
        const val SCROLL_STUCK_NOTE = "刚才划了一下画面一点没变：这一页划不动，或者已经到底了。不要原样再划；页面上有「筛选」「排序」就用它们把要的内容排到前面（比如按时间筛 / 排序）再读，" +
            "还不行就按已经读到的 done，没读到的写一句没读到，不要编。"
        /** Core 认不出回复（不是合法动作 / 收尾时回了动作 / done 核对退回）时拿同一张截图就地重问几次，不算一步（真机 0.3.9.28 12306 两步 parse_error 白耗 10 秒） */
        const val REASK = 2
        const val REASK_NOTE = "上一条回复认不出来。只回一个 JSON 对象，比如 {\"action\":\"tap\",\"x\":500,\"y\":300,\"label\":\"按钮上的字\"}；done 的 answer 写在一行里。"
    }

    private class Pending(val desc: String, val before: IntArray, val nodeChanged: Boolean, val waited: Boolean, val message: String?, val note: String?,
                          val unconfirmed: Boolean = false)

    private data class Frame(val shot: Shot, val snapshot: ScreenSnapshot?, val stamp: ObservationStamp? = null, val shotMs: Long = 0, val treeMs: Long = 0)
    private var lastCaptureSequence = 0L

    /** 标记紧贴每次实际截图。丢弃的黑帧不读树；被采用的帧（包括最后一次黑屏复测）与读树一起核对。 */
    private suspend fun readFrame(recheckBlank: Boolean): Frame? {
        var shotMs = 0L
        var treeMs = 0L
        suspend fun stamp(): ObservationStamp? { val t = now(); return port.observationStamp().also { treeMs += now() - t } }
        suspend fun capture(): Shot { val t = now(); return port.capture().also { shotMs += now() - t } }
        repeat(2) {
            var before = stamp()
            var shot = capture()
            if (recheckBlank) {
                val delays = if (port.background) listOf(800L) + BLOCK_RECHECK_MS else listOf(800L)
                for (gap in delays) {
                    if (shot.b64 == null || !ScreenDiff.blank(shot.grid)) break
                    pause(gap)
                    before = stamp()
                    shot = capture()
                }
            }
            if (shot.b64 == null) return Frame(shot, null)
            if (before == null && port.requiresObservationStamp) return@repeat
            shot.captureIdentity?.let { identity ->
                if (before == null || identity.displayId != before.displayId ||
                    identity.sequence <= lastCaptureSequence ||
                    identity.capturedAtUptimeMs < before.sampledAtUptimeMs) return@repeat
                lastCaptureSequence = identity.sequence
            }
            val treeStart = now()
            val snapshot = port.observe()
            treeMs += now() - treeStart
            val after = stamp()
            if (before == null && after == null) return Frame(shot, snapshot, shotMs = shotMs, treeMs = treeMs)
            val treeWindow = snapshot.windows.firstOrNull { it.type == "application" && it.packageName != null }
            if (before != null && after != null && before.isCompatibleWith(after) &&
                (treeWindow == null || treeWindow.id == after.activeWindowId) &&
                snapshot.packageName == after.packageName && snapshot.width == after.width && snapshot.height == after.height &&
                snapshot.hash == after.treeHash) {
                return Frame(shot, snapshot, after, shotMs, treeMs)
            }
        }
        return null
    }

    suspend fun run(req: PhoneTaskRequest, stop: StopSignal): PhoneTaskResult {
        val maxSteps = if (req.maxSteps > 0) req.maxSteps else DEFAULT_MAX_STEPS
        val history = ArrayList<String>()
        val log = ArrayList<String>()
        val notices = ArrayList<String>()
        var failures = 0
        val retrySpent = ModelRetry.Spent()
        var feedback: String? = null
        var pending: Pending? = null
        var lastSig: String? = null
        var lastDigest = 0L
        var streak = 0
        var captureErrors = 0
        val notes = ArrayList<String>()
        var scrolls = 0
        var scrollDir: String? = null
        val said = ArrayList<String>()
        val stall = StallClock(now)
        var appName: String? = null
        var limit = maxSteps
        val bounce = PageBounce(req.bounceMax)
        val denials = UserDenials()
        val framed = HashSet<String>() // 这次截出过画面的 App：后来再全黑是到了安全页面，不是整个 App 不让在后台屏上看

        fun result(outcome: String, step: Int, answer: String? = null, question: String? = null, message: String? = null) =
            PhoneTaskResult(outcome, PhoneEngines.S1, answer = answer, question = question, message = message, steps = step, notices = notices,
                log = log.toList(), said = said.toList())

        /** 挂在这一页等用户（同 MikaLoop.waitUser）：拿到用户的话回 null，写进下一步的反馈、步数重新算，接着做；否则回 [otherwise]（停了回 stopped）。 */
        suspend fun waitUser(step: Int, kind: AskKind, question: String, options: List<String>, move: Boolean, otherwise: PhoneTaskResult): PhoneTaskResult? {
            val front = if (move) runCatching { port.handToUser() }.getOrDefault(false) else kind == AskKind.HANDOVER
            val got = stall.excluding { try { ask(kind, question, options, front) } catch (e: Exception) { PhoneAsk.Unsupported } }
            if (got !is PhoneAsk.Reply) {
                return if (got == PhoneAsk.Stop && kind != AskKind.DONE) result("stopped", step, message = stop.requested ?: StoppableLink.STOPPED) else otherwise
            }
            stall.moved()
            if (move) runCatching { port.takeBack() }
            feedback = when {
                got.handedBack -> "用户说交给他的那一步做好了。重新看截图，接着做原来的任务。"
                kind == AskKind.DONE -> "用户接着说：「${got.text}」。这是同一件事的后续，在当前这一页接着做，做完再 done。"
                kind == AskKind.HANDOVER -> "用户回来了，说：「${got.text}」。重新看截图，接着做。"
                else -> "用户回答：「${got.text}」。照这个在这一页接着做。"
            }
            log += if (got.handedBack) "用户做好了交还" else "用户：${got.text.take(60)}"
            if (!got.handedBack && got.text.isNotBlank()) said += got.text.trim().take(400)
            limit = step + maxSteps
            failures = 0
            streak = 0
            pending = null
            bounce.reset()
            return null
        }

        /** 后台屏上一打开某个 App 就全黑（这次还没截出过它的画面）：它不让在后台屏上看。不交给用户、不反复重截，照实收尾，
         *  手机记进只走主屏的名单（ForegroundApps.learn），Core 改到主屏重排。在主屏上、或这个 App 先前截出过画面的，回 null 照安全窗口办。 */
        fun backgroundBlocked(step: Int, tree: ScreenSnapshot): PhoneTaskResult? {
            if (!port.background) return null
            val pkg = tree.packageName?.takeIf { it.isNotBlank() && it !in framed } ?: return null
            val name = port.appLabel(pkg) ?: pkg
            // 帧黑但节点树读得到字：是这一页设了防截屏（付款 / 登录页），不是整个 App 不让在后台屏上看——不入名单，交给用户处理这一页
            if (!NodeSparse.blank(tree)) { log += "$name 截图全黑但节点树有内容，按受保护页面处理，不记入只走主屏名单"; return null }
            log += "$name 在后台屏上截图全黑"
            trace.step(step, 0, "截屏", null, "background_blocked", 0)
            return result("infeasible", step - 1, message = phoneText(R.string.phone_step_background_blocked, phoneAppName(name)))
                .copy(backgroundBlocked = pkg to name, noFallback = true)
        }

        /** 放弃前最后问一次：不动手，读到了就 done，做不完照实 infeasible；拿不到这几种就回 [otherwise]。 */
        suspend fun wrapUp(step: Int, why: String, otherwise: PhoneTaskResult): PhoneTaskResult {
            if (stop.requested != null) return otherwise
            val frame = readFrame(recheckBlank = false) ?: return otherwise
            val shot = frame.shot
            val snap = frame.snapshot ?: return otherwise
            if (ScreenDiff.blank(shot.grid)) return otherwise
            val reply = runCatching {
                brain.step(req, VisionAsk(step, maxSteps, shot, snap.packageName, ScreenText.render(snap, NODES_CHARS), history, null, wrapUp = true, wrapReason = why, notes = notes))
            }.getOrNull() ?: return otherwise
            return when (val a = reply.action?.let(MikaAction::parse)) {
                is MikaAction.Done -> {
                    trace.step(step, ScreenDiff.digest(shot.grid), a.describe(), null, "done", 0)
                    result("done", step, answer = a.answer, message = phoneText(R.string.phone_step_wrap, why.trimEnd('。', '.')))
                }
                is MikaAction.Infeasible -> result("infeasible", step, message = phoneText(R.string.phone_step_reason, a.reason.trimEnd('。', ' '), why.trimEnd('。', '.'))) // 先说做到哪、停在哪，再说为什么收了
                is MikaAction.AskUser -> result("needs_user", step, question = a.question)
                is MikaAction.HandToUser -> result("needs_user", step, question = a.reason).copy(handover = true)
                else -> otherwise
            }
        }

        suspend fun noProgress(step: Int, why: String): PhoneTaskResult? {
            failures++
            feedback = if (failures >= RETRY_AT) "$why\n$RETRY_NOTE" else why
            if (failures < MAX_FAILURES) return null
            val msg = phoneText(R.string.phone_step_paused_no_progress, failures, step)
            return wrapUp(step, msg, result("failed", step, message = msg))
        }

        var step = 0
        while (step < limit) {
            step++
            stop.requested?.let { return result("stopped", step - 1, message = it) }
            stall.excluding { port.holdForCall(stop) }?.let { feedback = listOfNotNull(feedback, it).joinToString("\n"); pending = null }
            stop.requested?.let { return result("stopped", step - 1, message = it) }
            if (stall.stalled) {
                log += "${StallClock.LIMIT_MS / 60_000} 分钟没有新进展，收尾"
                return result("failed", step - 1, message = StallClock.stuckLine(appName, step - 1)).copy(stuck = true, noFallback = true)
            }
            val t0 = now()
            val frame = readFrame(recheckBlank = true)
            if (frame == null) {
                return result("failed", step - 1, message = phoneText(R.string.phone_step_read_failed))
            }
            var shot = frame.shot
            if (shot.b64 != null && ScreenDiff.blank(shot.grid)) {
                backgroundBlocked(step, requireNotNull(frame.snapshot))?.let { return it }
                shot = Shot(null, secure = true)
            }
            if (shot.secure) {
                log += "截不到屏（安全窗口）"
                trace.step(step, 0, "截屏", null, "secure_window", now() - t0)
                waitUser(step - 1, AskKind.HANDOVER, VisionSafety.SECURE, emptyList(), move = true,
                    result("needs_user", step - 1, question = VisionSafety.SECURE).copy(handover = true))?.let { return it }
                continue
            }
            if (shot.b64 == null) {
                if (++captureErrors >= 2) {
                    shot.error?.let { log += "capture: $it" }
                    return result("failed", step - 1, message = phoneText(R.string.phone_step_capture_failed))
                }
                pause(600)
                continue
            }
            captureErrors = 0
            val snap = requireNotNull(frame.snapshot)
            snap.packageName?.let { framed += it; appName = port.appLabel(it)?.let(::phoneAppName) ?: appName; if (port.background) onFramed(it) }
            val digest = ScreenDiff.digest(shot.grid)
            val tRead = now()

            pending?.let { p ->
                val changed = p.nodeChanged || ScreenDiff.changed(p.before, shot.grid)
                // 已发出、没确认且画面没变：可能已经做了，不算没推进，也不让模型原样再来（同 MikaLoop.record，S15-F2 / PV-02）
                val unconfirmed = !changed && p.unconfirmed
                val effect = if (changed) "界面变了" else if (unconfirmed) "已发出、没确认" else "界面没变"
                history += "${p.desc} → $effect" + (p.message?.let { "（$it）" } ?: "")
                log += "${p.desc} → ${if (changed) "done" else if (unconfirmed) "unconfirmed" else "no_effect"}"
                if (changed) {
                    failures = 0
                    stall.moved()
                }
                when {
                    p.waited -> feedback = "已等待，重新观察倒计时；数字或画面变化不代表结束"
                    changed -> feedback = effect + (p.message?.let { "；$it" } ?: "")
                    unconfirmed -> feedback = "unconfirmed：动作已经发出去，但没确认结果" + (p.message?.let { "（$it）" } ?: "") + "。可能已经做了，先看这一屏再决定，不要原样重复。"
                    else -> noProgress(step - 1, "界面没有变化" + (p.message?.let { "（$it）" } ?: "") + "。不要原样重复：换位置、换做法。")?.let { return it }
                }
                p.note?.let { feedback = listOfNotNull(feedback, it).joinToString("\n") }
            }
            pending = null

            val nodes = ScreenText.render(snap, NODES_CHARS)
            suspend fun ask(feedback: String?): VisionReply {
                val ask = VisionAsk(step, maxSteps, shot, snap.packageName, nodes, history, feedback, notes = notes, pageText = PhoneGuard.checkoutDetail(snap))
                return retry.call(retrySpent, now, pause, giveUp = { stop.requested != null }) { brain.step(req, ask) }
            }
            fun parsed(r: VisionReply) = r.action?.let(MikaAction::parse)?.let { a -> if (a is MikaAction.Steps) a.steps.first().takeIf { it.text == null }?.action else a } // 截图模式一步一看
            var reasks = 0
            var reply = try { ask(feedback) } catch (e: Exception) {
                log += "model: ${e.message ?: e.javaClass.simpleName}"
                return result("failed", step - 1, message = ModelRetry.failureMessage(e)).copy(noFallback = true)
            }
            while (parsed(reply) == null && reasks < REASK && stop.requested == null) {
                reasks++
                log += "回复认不出，就地重问（${reply.error ?: "不是合法的 JSON 动作"}）"
                val why = listOfNotNull(feedback, reply.error ?: "上一条回复不是合法的 JSON 动作", REASK_NOTE).joinToString("\n")
                reply = try { ask(why) } catch (e: Exception) {
                    log += "model: ${e.message ?: e.javaClass.simpleName}"
                    return result("failed", step - 1, message = ModelRetry.failureMessage(e)).copy(noFallback = true)
                }
            }
            val tModel = now()
            feedback = null
            reply.note?.trim()?.takeIf { it.isNotEmpty() && it !in notes }?.let { notes += it.take(400); if (notes.size > MAX_NOTES) notes.removeAt(0) }
            val imgKb = (shot.b64?.length ?: 0) / 1024
            fun timing(approve: Long = 0, act: Long = 0, settle: Long = 0) =
                StepTiming.of(tRead - t0, tModel - tRead, approve, act, settle, nodes.length, reply.timing) + mapOf("img_kb" to imgKb.toLong(), "reask" to reasks.toLong(), "shot_ms" to frame.shotMs, "tree_ms" to frame.treeMs)
            val action = parsed(reply)
            if (action == null) {
                trace.timed(step, digest, "unparsed", null, "parse_error", now() - t0, timing())
                noProgress(step, reply.error ?: "上一条回复不是合法的 JSON 动作；只回一个 JSON 对象。")?.let { return it }
                continue
            }
            if (action is MikaAction.Wait) {
                stop.race { pause(action.ms) }
                stop.requested?.let { return result("stopped", step, message = it) }
                trace.timed(step, digest, action.describe(), null, "waited", now() - t0,
                    timing(act = now() - tModel, settle = now() - tModel) + ("wait" to action.ms))
                pending = Pending(action.describe(), shot.grid, false, true, null, null)
                continue
            }
            when (action) {
                is MikaAction.Done -> {
                    trace.timed(step, digest, action.describe(), null, "done", now() - t0, timing())
                    waitUser(step, AskKind.DONE, action.answer, emptyList(), move = false, result("done", step, answer = action.answer))?.let { return it }
                    continue
                }
                is MikaAction.AskUser -> {
                    trace.timed(step, digest, action.describe(), null, "ask", now() - t0, timing())
                    waitUser(step, AskKind.ASK, action.question, action.options, move = false, result("needs_user", step, question = action.question))?.let { return it }
                    continue
                }
                is MikaAction.HandToUser -> {
                    trace.timed(step, digest, action.describe(), null, "handover", now() - t0, timing())
                    waitUser(step, AskKind.HANDOVER, action.reason, emptyList(), move = true,
                        result("needs_user", step, question = action.reason).copy(handover = true))?.let { return it }
                    continue
                }
                is MikaAction.Infeasible -> return result("infeasible", step, message = action.reason)
                else -> {}
            }
            val desc = action.describe()
            streak = if (desc == lastSig && digest == lastDigest && action !is MikaAction.Wait) streak + 1 else 1
            lastSig = desc
            lastDigest = digest
            if (streak >= STOP_AT) {
                val why = StallClock.retryLine(step, action.said())
                return wrapUp(step, why, result("failed", step, message = why))
            }
            bounce.add(action)?.let { return result("infeasible", step, message = it) }
            if (streak >= 2) runCatching { progress(step, StallClock.retrying(streak - 1)) }
            if (action is MikaAction.Scroll && action.direction == scrollDir) scrolls++ else { scrolls = if (action is MikaAction.Scroll) 1 else 0; scrollDir = (action as? MikaAction.Scroll)?.direction }
            val note = bounce.note ?: if (action is MikaAction.Scroll && streak >= 2) SCROLL_STUCK_NOTE else if (streak >= NOTE_AT) NOTE else if (scrolls >= SCROLL_NOTE_AT) SCROLL_NOTE else null

            val act = toScreen(action, shot, snap)
            VisionSafety.systemConfirm(act, snap.packageName)?.let { q ->
                waitUser(step, AskKind.HANDOVER, q, emptyList(), move = false, result("needs_user", step, question = q))?.let { return it }
                continue
            }
            var risk: String? = null
            val tApprove0 = now()
            if (act is MikaAction.Tap && denials.blocks(act, snap.packageName, snap)) {
                val why = denials.feedback(act)
                trace.step(step, digest, desc, risk, "denied", now() - t0)
                history += "$desc → 用户刚拒绝过这个按钮，没有点"
                log += "$desc：用户刚拒绝过这个按钮，没有点"
                if (denials.hit() >= UserDenials.GIVE_UP) return result("needs_user", step, question = phoneText(R.string.phone_step_declined, act.label.trim().ifBlank { phoneText(R.string.phone_step_button) }))
                feedback = why
                continue
            }
            when (val v = verdict(act, snap, reply.risk)) {
                is PhoneGuard.Verdict.Handoff -> {
                    waitUser(step, AskKind.HANDOVER, v.reason, emptyList(), move = true,
                        result("needs_user", step, question = v.reason).copy(handover = true))?.let { return it }
                    continue
                }
                is PhoneGuard.Verdict.NeedsApproval -> {
                    risk = v.risk.wire
                    val ap = try {
                        val detail = if (v.risk == RiskClass.MONEY) PhoneGuard.checkoutDetail(snap) else PhoneGuard.detail(snap)
                        stall.excluding { approve(v.risk, v.label, snap.packageName, v.reason, detail.ifBlank { null }, act.toString()) }
                    } catch (e: Exception) {
                        log += "approval: ${e.message ?: e.javaClass.simpleName}"
                        return result("failed", step, message = phoneText(R.string.phone_step_approval_failed))
                    }
                    denials.record(act, snap.packageName, ap, snap)
                    if (!ap.allowed) {
                        trace.step(step, digest, desc, risk, "denied", now() - t0)
                        history += "$desc → ${ap.refusal()}"
                        log += "$desc：${ap.refusal()}"
                        feedback = ap.feedback(v.label)
                        continue
                    }

                    notices += phoneText(R.string.phone_step_approved, v.label)
                }
                PhoneGuard.Verdict.Ok -> {}
            }
            stop.requested?.let { return result("stopped", step - 1, message = it) }
            // 模型与审批都可能耗时；执行命令必须仍属于产生该命令的观察窗口。
            if (act !is MikaAction.Wait && frame.stamp != null) {
                val current = port.observationStamp()
                if (current == null || !frame.stamp.isSameWindowAs(current)) {
                    feedback = "页面已变化，上一屏的动作没有执行，请按当前页面重新决定"
                    trace.step(step, digest, desc, risk, "observation_expired", now() - t0)
                    continue
                }
            }
            val tAct0 = now()
            val r = try { port.act(act, snap) } catch (e: Exception) {
                log += "action: ${e.message ?: e.javaClass.simpleName}"
                ActResult(false, false)
            }
            val tActEnd = now()
            stall.credit(r.waitedMs)
            if (r.handoff != null) {
                trace.step(step, digest, desc, risk, "needs_user", now() - t0)
                log += "$desc → 交给用户检查当前页面"
                val move = act is MikaAction.Type || act is MikaAction.Clear
                waitUser(step, AskKind.HANDOVER, r.handoff, emptyList(), move = move, result("needs_user", step, question = r.handoff).copy(handover = move))?.let { return it }
                continue
            }
            val settled = if (r.ok) Settle.await(port.watchTree(snap.hash), shot.grid,
                { port.peek() }, now, pause, cfg = settle) else null
            val tEnd = now()
            val settleMs = settled?.ms ?: 0
            val waitNote = settled?.takeIf { it.loading }?.let { "等了 ${it.ms / 1000} 秒画面还是空白（可能还在加载）" }
            trace.timed(step, digest, desc, risk, if (r.ok) "sent" else "failed", tEnd - t0,
                timing(tAct0 - tApprove0, tEnd - tAct0, settleMs) + ("settle_by" to (settled?.by ?: "none")))
            runCatching { progress(step, action.said()) }
            if (!r.ok) {
                history += "$desc → 没执行成功" + (r.message?.let { "（$it）" } ?: "")
                log += "$desc → failed"
                noProgress(step, "动作没执行成功" + (r.message?.let { "：$it" } ?: "") + "。换个位置或做法。")?.let { return it }
                continue
            }
            pending = Pending(desc, shot.grid, r.changed || settled?.changed == true, action is MikaAction.Wait,
                listOfNotNull(r.message, waitNote).joinToString("；").ifEmpty { null }, note, unconfirmed = r.unconfirmed)
        }
        // 两种语言都保留主机识别续做所需的步数上限字样。
        val why = phoneText(R.string.phone_step_limit, maxSteps)
        return wrapUp(limit, why, result("failed", limit, message = phoneText(R.string.phone_step_limit_incomplete, maxSteps)))
    }

    /** 护栏：PhoneGuard（系统框、密码框、聊天回车）+ 点按的风险只看 Core 回的 risk（模型报的）；没回或不认识 → 送审。 */
    private fun verdict(a: MikaAction, s: ScreenSnapshot, coreRisk: String?): PhoneGuard.Verdict = PhoneGuard.checkWithRisk(a, s, coreRisk)

    /** 模型的坐标是截图上的 0–999；节点树快照的宽高和截图不一致时（个别系统窗口尺寸不含导航栏）换算到快照的 0–999 再执行。
     *  scroll 一律换成屏幕中部的滑动：按节点滚会落到第一个可滚动控件上，订单页那是横向的分类页（真机：拼多多「待收货」往下滚跳到了「评价」）。 */
    private fun toScreen(a: MikaAction, shot: Shot, s: ScreenSnapshot): MikaAction {
        if (a is MikaAction.Scroll) return scrollSwipe(a.direction)
        if (shot.screenW <= 1 || shot.screenH <= 1 || (shot.screenW == s.width && shot.screenH == s.height)) return a
        fun x(n: Int) = normalize(denormalize(n, shot.screenW), s.width)
        fun y(n: Int) = normalize(denormalize(n, shot.screenH), s.height)
        return when (a) {
            is MikaAction.Tap -> if (a.x != null && a.y != null) a.copy(x = x(a.x), y = y(a.y)) else a
            is MikaAction.Swipe -> MikaAction.Swipe(x(a.x1), y(a.y1), x(a.x2), y(a.y2))
            else -> a
        }
    }

    /** 看下面的内容 = 手指往上划；离开屏幕边缘（系统返回 / 通知栏手势区）。 */
    private fun scrollSwipe(direction: String): MikaAction.Swipe = when (direction) {
        "up" -> MikaAction.Swipe(500, 300, 500, 720)
        "right" -> MikaAction.Swipe(800, 500, 200, 500)
        "left" -> MikaAction.Swipe(200, 500, 800, 500)
        else -> MikaAction.Swipe(500, 720, 500, 300)
    }
}

/** 这次有没有截图模式：手机 Android 11+、无障碍开着、Core 说有能看图的免费模型（phone.task 的 vision 参数；旧 Core 不带 = 没有）。 */
data class VisionGate(val coreAvailable: Boolean?, val coreReason: String? = null) {
    fun why(sdk: Int, a11yOn: Boolean): String? = when {
        sdk < MIN_SDK -> phoneText(R.string.phone_step_android11)
        !a11yOn -> phoneText(R.string.phone_step_a11y_setup)
        coreAvailable == null -> phoneText(R.string.phone_step_update_host)
        !coreAvailable -> phoneText(R.string.phone_step_no_vision)
        else -> null
    }

    companion object {
        const val MIN_SDK = 30
    }
}

/** 节点树读不全的信号：一屏能读到的有字元素少于 [MIN_ELEMENTS]（小米桌面、自绘页面、WebView、游戏常这样）；连续 [STEPS] 屏这样（开 App 的启动页、加载中常只有一两屏）就换截图模式。
 *  空屏（副屏上还没有 App 的窗口，[ScreenSnapshot.emptyScreen]）不算：不是读不全，这时换截图模式也没有画面可截（Mika TreeQuality.ofTree 同）。 */
object NodeSparse {
    const val MIN_ELEMENTS = 3
    const val STEPS = 3

    fun sparse(s: ScreenSnapshot): Boolean = !s.emptyScreen && s.elements.count { it.name.isNotBlank() } < MIN_ELEMENTS

    /** 一个字都读不到：空屏或者有窗口没节点。打开过 App 之后还连着 [EMPTY_AFTER_OPEN] 屏这样（真机 0.3.9.28：拼多多在后台屏上读树一直为空），
     *  截图多半看得到，先换截图模式。还没打开过 App 的空屏不算（截图也没有画面）。 */
    fun blank(s: ScreenSnapshot): Boolean = s.emptyScreen || s.elements.none { it.name.isNotBlank() }

    const val EMPTY_AFTER_OPEN = 2

    /** 可读的字少于 [FEW_CHARS]（同 Core phone_knowledge 的 sparse_chars 默认值）：内嵌网页常有几个空名字的节点，按元素个数判不出来 */
    const val FEW_CHARS = 40

    fun fewChars(s: ScreenSnapshot): Boolean = !s.emptyScreen && s.elements.sumOf { it.name.trim().length } < FEW_CHARS
}
