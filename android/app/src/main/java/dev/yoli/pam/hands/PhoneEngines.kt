// 手机操作器的两个引擎与切换点（契约「手机无障碍服务」§6）：Mika（节点树为主，hands/mika/）优先，S1（nanoMuse 一步一截图 + 网格，android-hands 的 node/hands/）兜底。
// 切换：engine=auto 且 Android 12 以下 → 直接 S1；Mika 连续 MAX_PLAN_FAILURES 次规划失败（outcome=fallback）或以 failed 结束 → 带已做步骤交给 S1 一次。
// PhoneEngines.s1 是预留的外挂引擎位，目前没有代码往里挂（PhoneTaskCommands 里的 S1 路径由 vision 引擎承担）；没挂时 auto 只排 Mika、不宣称有兜底（bugs-0.3.9.2 A4：结果写「S1 还没装进这个版本」却仍排了它）。
// 两者共用同一无障碍服务、同一 PhoneCoreLink 和停止信号；有 shell 通道时两者都在同一块副屏上做（hands/display/AgentScreen）。纯 Kotlin。
package dev.yoli.pam.hands

import dev.yoli.pam.R
import dev.yoli.pam.node.hands.RiskClass
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.async
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.selects.select
import java.util.concurrent.atomic.AtomicReference

val NO_CONSTRAINTS: List<String> = emptyList()
val NO_SESSION: String? = null

data class PhoneTaskRequest(
    val goal: String,
    val runId: String,
    val appHint: String? = null,
    val constraints: List<String>,
    val maxSteps: Int = 0,
    val sessionId: String?,
    val language: String? = null,
    /** Core 随任务发来的可直达页面（App 使用知识里的 links）：open_link 只肯打开这张单子上的。 */
    val links: List<PhoneLink> = emptyList(),
    /** 在几页之间来回（含返回）同一圈：第二圈起把圈数写进操作器下一步的输入，超过这么多圈才停下交回（[PageBounce]；Core 的 policy phone.page_bounce_max），0 = 不查 */
    val bounceMax: Int = 0,
    /** 前台核对（[ForegroundGuard]）：一件任务一个，两个引擎共用——换引擎、重试、协助后切回都拿同一个，每个会碰屏的动作之前先核对前台是不是目标 App。
     *  生产里由 phone.task 的接线一定给出；只有单测里直接造请求时为 null（不核对） */
    val guard: ForegroundGuard? = null,
    /** 在主屏上做、又没有用户同意（开始时手机灭屏 / 锁着）的任务：每步动手前再判一次，用户回来用手机了就先问同意（[ScreenGate]）。 */
    val screenGate: ScreenGate? = null,
    val settle: Settle.Config = Settle.Config(),
) {
    /** 交给 S1 这类只收一句话的引擎：目标 + 条件 + 上一个引擎做到哪。 */
    /** 换引擎时交给接手那一个的目标：原目标、约束，用户中途说的话（[said]，按先后，最后一句是现在要做的），已经做了的。 */
    fun asText(previous: String? = null, said: List<String> = emptyList()): String = buildString {
        append(goal)
        if (constraints.isNotEmpty()) append("\n必须遵守：").append(constraints.joinToString("；"))
        if (said.isNotEmpty()) {
            append("\n用户后来说的（按先后，以最新的这句为准，它就是现在要做的事；和上面的目标不一样时照它做，在当前页面接着做）：")
            said.forEachIndexed { i, s -> append("\n- ").append(s).append(if (i == said.lastIndex) "（最新）" else "") }
        }
        if (!previous.isNullOrBlank()) append("\n之前已经做了：").append(previous)
    }
}

data class PhoneLink(val uri: String, val pkg: String?)

/**
 * open_link 能不能打开：只放行 Core 发来的单子上原样的那一条；intent: / file: / content: / javascript: / package: 一律不开，
 * 网页链接必须有指定的 App（不然会落到浏览器）。出处：Mika core/…/phone/LinkPolicy.kt 与 tools.allowLinks（Apache-2.0，commit 7172c913）改写。纯 Kotlin。
 */
object LinkGate {
    private val BLOCKED = setOf("intent", "file", "content", "javascript", "package")
    private val SCHEME = Regex("^([A-Za-z][A-Za-z0-9+.-]*):")

    sealed class Verdict {
        data class Open(val uri: String, val pkg: String?) : Verdict()
        data class Refuse(val why: String) : Verdict()
    }

    fun check(uri: String, allowed: List<PhoneLink>): Verdict {
        val link = allowed.firstOrNull { it.uri == uri } ?: return Verdict.Refuse("这个链接不在这次可以直达的页面里；只能打开使用知识里列出的那几条，原样照抄")
        val scheme = SCHEME.find(uri)?.groupValues?.get(1)?.lowercase() ?: return Verdict.Refuse("链接没有协议头")
        if (scheme in BLOCKED) return Verdict.Refuse("不打开 $scheme: 链接")
        if (scheme in setOf("http", "https") && link.pkg.isNullOrBlank()) return Verdict.Refuse("网页链接没有指定由哪个 App 打开")
        return Verdict.Open(link.uri, link.pkg?.takeIf { it.isNotBlank() })
    }
}

data class PhoneTaskResult(
    val outcome: String, // done / needs_user / infeasible / stopped / failed；引擎内部另有 fallback（要换引擎）
    val engine: String,
    val answer: String? = null,
    val question: String? = null,
    val message: String? = null,
    val steps: Int = 0,
    val notices: List<String> = emptyList(),
    val fallback: Pair<String, String>? = null,
    val trace: String? = null,
    val lastScreenB64: String? = null,
    /** 调模型一直出错（就地重试过了）：失败就是失败，不换截图模式从头再做一遍 */
    val noFallback: Boolean = false,
    /** 给接手引擎看的已做步骤摘要 */
    val log: List<String> = emptyList(),
    /** 用户在这件任务中途说的每一句（回答、做完后的接着说），换引擎时整段带过去 */
    val said: List<String> = emptyList(),
    /** needs_user 且要用户亲手在那个界面上做（登录、验证码、系统授权框）：在副屏上跑时结束前把 App 挪到用户的屏幕前台 */
    val handover: Boolean = false,
    /** 这次在哪块屏上做的：display（shell 通道的副屏，不占用户屏幕）/ foreground（用户的主屏，无障碍） */
    val channel: String? = null,
    /** 结束时这个 App 被挪到了用户的主屏（交给用户亲手做 / 用户明确要看）；默认留在后台屏上随屏关闭 */
    val returnedToMain: Boolean = false,
    /** 卡住了自己收的（T-170：5 分钟没有新进展）：message 写着卡在哪一页、第几步，不换引擎重做 */
    val stuck: Boolean = false,
    /** 在后台屏上一打开这个 App（包名 to 名字）截图就全黑：它不让在后台屏上看，已记进 [ForegroundApps]，Core 改到主屏重排 */
    val backgroundBlocked: Pair<String, String>? = null,
) {
    val ok: Boolean get() = outcome == "done"
}

/** 每个批准只执行当前动作；decision 描述拒绝、超时或已消费。 */
data class PhoneApproval(val allowed: Boolean, val message: String, val decision: String = "") {
    /** 是用户在卡上拒了 / 卡超时没人批。旧版 Core 不回 decision，按它那句「用户没有批准」认 */
    val byUser: Boolean get() = decision.startsWith("deny") || decision == "timed_out" || (decision.isEmpty() && message.startsWith("用户没有批准"))

    /** 记进日志和历史的一句：没点的原因。Familiar 按规则停下的照 Core 的说明写，不写成「用户没批准」 */
    fun refusal(): String = when {
        decision == "timed_out" -> "审批超时没人批，没有点"
        byUser -> "用户没批准，没有点"
        else -> "没有点：" + message.ifBlank { "Familiar 按规则停下" }.take(60)
    }

    /** 给操作器的话 */
    fun feedback(label: String): String =
        if (byUser) "用户没有批准「$label」（${message.ifBlank { "拒绝" }}），没有点。不要再点它；换做法，或用 infeasible / ask_user 结束。"
        else "没有点「$label」：${message.ifBlank { "Familiar 按规则停下了" }}（这是 Familiar 按规则停的，不是用户拒绝）。不要再点它；照这句做，或用 infeasible / ask_user 结束。"
}

/** phone.task.ask 的三种：问用户（带选项）/ 交给用户亲手做 / 做完了在这一页等下一句。 */
enum class AskKind(val wire: String) { ASK("ask"), HANDOVER("handover"), DONE("done") }

/** phone.task.ask 的答复（Mika RunInbox 的回执落到手机这边）：[Reply] 用户的话，在原来那一页接着做；[handedBack] 用户在交给他的那一步做好了。 */
sealed class PhoneAsk {
    data class Reply(val text: String, val handedBack: Boolean = false) : PhoneAsk()
    /** 没等到用户 */
    object Timeout : PhoneAsk()
    /** 做完待续闲置到点，或 Core 那边收尾了 */
    object Close : PhoneAsk()
    object Stop : PhoneAsk()
    /** Core 还不认 phone.task.ask（旧版）：照旧以 needs_user / done 结束任务 */
    object Unsupported : PhoneAsk()
}

/** 手机 → Core 的回调（llm.proxy / phone.task.approve / phone.task.progress / phone.task.ask），凭本次 run_token。
 *  approve 的 [detail]：点之前屏幕上的要点（商品、写好的评价正文），审批卡上给用户看要批的是什么。 */
interface PhoneCoreLink {
    suspend fun model(system: String, messages: List<Pair<String, String>>): String
    var approvalAction: String
        get() = ""
        set(value) {}
    suspend fun approve(risk: RiskClass, label: String, app: String?, reason: String, detail: String?): PhoneApproval
    /** [unlabeled]：点的元素在元素表里没有文字，[label] 是操作器认的；Core 在审批卡上如实写一行（PhoneGuard.Verdict.NeedsApproval.unlabeled）。 */
    suspend fun approve(risk: RiskClass, label: String, app: String?, reason: String, detail: String?, unlabeled: Boolean): PhoneApproval =
        approve(risk, label, app, reason, detail)
    /** [riskSource]：这次要审批是谁判的（model / words / missing，见 [RiskSource]）；节点树引擎每次都带，截图引擎不带。 */
    suspend fun approve(risk: RiskClass, label: String, app: String?, reason: String, detail: String?, unlabeled: Boolean, riskSource: String?): PhoneApproval =
        approve(risk, label, app, reason, detail, unlabeled)
    suspend fun progress(step: Int, text: String)
    /** 挂着等用户，答复回来在原来那一页接着做。[foreground]：那一页已经挪到用户的屏幕前台。 */
    suspend fun ask(kind: AskKind, question: String, options: List<String> = emptyList(), foreground: Boolean = false): PhoneAsk = PhoneAsk.Unsupported
    /** 带上这一步在哪个 App（显示名）；Core 把它推到聊天里那张工具卡的活动行。实现不能让这一步等它。 */
    suspend fun progress(step: Int, text: String, app: String?) = progress(step, text)
    /** 再带上模型说的这一屏是哪一页（「订单列表」）；Core 写成「第 3 步 · 美团 · 订单页 · 点了再来一单」 */
    suspend fun progress(step: Int, text: String, app: String?, page: String?) = progress(step, text, app)
    /** 上一次 model() 时 Core 回的分段计时（core_ms / model_ms / ttft_ms / in_tok / cached_tok…）；旧 Core 不回为空 */
    val lastTiming: Map<String, Long> get() = emptyMap()
    /** 上一次 model() 时 Core 接在最后一条用户消息后面的 App 使用知识（第一次进这个 App 时才有）：要记进历史，以后每次原样带着。旧 Core 为 null */
    val lastInline: String? get() = null
}

/** 让路（phone.task.pause）：调模型、审批、问用户之前过这道门，暂停时挂着等 resume，页面和做到哪都不动；喊停也放行。 */
class PauseGate {
    private val state = kotlinx.coroutines.flow.MutableStateFlow(false)
    val paused: Boolean get() = state.value
    fun pause() { state.value = true }
    fun resume() { state.value = false }

    suspend fun pass(stop: StopSignal) {
        if (!state.value) return
        stop.race { state.first { !it } }
    }
}

class StopSignal {
    private val reason = AtomicReference<String?>(null)
    private val fired = CompletableDeferred<String>()
    fun request(why: String) { if (reason.compareAndSet(null, why)) fired.complete(why) }
    val requested: String? get() = reason.get()
    /** 挂起到有人喊停，返回原因。 */
    suspend fun await(): String = fired.await()

    /**
     * 跑 [block]；中途有人喊停就不再等它（取消它），返回 null。
     * 规划循环只在两步之间看停止标记：停在等审批（最长 660 秒）或等模型回复时看不到，11-11 真机上取消回了 cancelled:true 任务却又占了手机 7 分钟。
     * 这两处等待都经它跑，喊停当下就返回。
     */
    suspend fun <T : Any> race(block: suspend () -> T): T? = coroutineScope {
        if (requested != null) return@coroutineScope null
        val work = async { block() }
        val halt = async { await() }
        try {
            select<T?> {
                work.onAwait { it }
                halt.onAwait { null }
            }
        } finally {
            work.cancel()
            halt.cancel()
        }
    }
}

/** 等模型、等审批、等用户这几处可能一等几分钟：都和停止信号赛跑，喊停当下就返回（审批按没批准算，不点）。[onProgress]：每步进展先记在本机再报 Core。
 *  [gate]：让路时在这几处之前挂着，resume 后接着做。 */
class StoppableLink(
    private val inner: PhoneCoreLink,
    private val stop: StopSignal,
    private val gate: PauseGate = PauseGate(),
    private val onProgress: (Int, String) -> Unit = { _, _ -> },
) : PhoneCoreLink {
    override suspend fun model(system: String, messages: List<Pair<String, String>>): String {
        gate.pass(stop)
        return stop.race { inner.model(system, messages) } ?: error(STOPPED)
    }

    override var approvalAction: String = ""

    override suspend fun approve(risk: RiskClass, label: String, app: String?, reason: String, detail: String?): PhoneApproval =
        approve(risk, label, app, reason, detail, unlabeled = false)

    override suspend fun approve(risk: RiskClass, label: String, app: String?, reason: String, detail: String?, unlabeled: Boolean): PhoneApproval =
        approve(risk, label, app, reason, detail, unlabeled, null)

    override suspend fun approve(risk: RiskClass, label: String, app: String?, reason: String, detail: String?, unlabeled: Boolean, riskSource: String?): PhoneApproval {
        gate.pass(stop)
        inner.approvalAction = approvalAction
        return stop.race { inner.approve(risk, label, app, reason, detail, unlabeled, riskSource) } ?: PhoneApproval(false, STOPPED)
    }

    override suspend fun ask(kind: AskKind, question: String, options: List<String>, foreground: Boolean): PhoneAsk {
        gate.pass(stop)
        return stop.race { inner.ask(kind, question, options, foreground) } ?: PhoneAsk.Stop
    }

    override suspend fun progress(step: Int, text: String) {
        onProgress(step, text)
        inner.progress(step, text)
    }

    override suspend fun progress(step: Int, text: String, app: String?) {
        onProgress(step, text)
        inner.progress(step, text, app)
    }

    override suspend fun progress(step: Int, text: String, app: String?, page: String?) {
        onProgress(step, text)
        inner.progress(step, text, app, page)
    }

    override val lastTiming: Map<String, Long> get() = inner.lastTiming
    override val lastInline: String? get() = inner.lastInline

    companion object {
        val STOPPED get() = phoneText(R.string.phone_step_stopped)
    }
}

interface PhoneEngine {
    val name: String
    /** null = 可用；否则不可用的原因。 */
    fun unavailable(sdk: Int): String?
    suspend fun run(req: PhoneTaskRequest, link: PhoneCoreLink, stop: StopSignal): PhoneTaskResult
}

/**
 * 不走副屏的 App：有 shell 通道也整件任务在用户的主屏上用无障碍做（和没有 shell 时同一条路，nanoMuse / Tapilot 的做法）。
 * 微信在虚拟屏上会把整个窗口设成防截屏（真机：副屏的帧全黑、节点树读不全，12 件任务全没成）；Mika 没有这样的名单，它对这种屏只会交给用户。
 * 静态名单只放真机上确认过在副屏上做不了的；其余的由真实结果学：截图模式在后台屏上一打开某个 App 就全黑，并且复测确认过
 * （VisionLoop：多次间隔重截仍黑、节点树也读不到字；启动页 / 内嵌网页加载中的黑屏过几秒就有画面，不入名单），才 [learn]，以后它的任务也走主屏。
 * 学到的存在手机上（[restore] / [persist]）。学错的代价是该 App 每个任务都先问用户占屏，所以三道保险：
 * [ttlMs] 到期重新试（默认 [LEARN_TTL_MS]）；后台屏上这个 App 任一次截出正常画面就 [unlearn]；用户随时能在「设置 › 权限」里 [clearLearned]。
 */
object ForegroundApps {
    /** 包名 → 用户和模型会怎么叫它（第一个用在给用户看的说明里） */
    private val APPS = mapOf("com.tencent.mm" to listOf("微信", "WeChat", "weixin"))
    /** 学到的条目有效 3 天。依据：11-19 误判一次（12306 启动页黑屏）就让它 30 天每个任务都先问；真正不让在后台屏上看的 App，
     *  过期后只多花一次"开屏全黑 → 改主屏重排"（几十秒），而 App 升级、系统更新都可能让它又能在后台屏上做，所以宁短勿长。可由 [ttlMs] 覆盖（App 里读 SharedPreferences 的 learn_ttl_hours）。 */
    const val LEARN_TTL_MS = 3L * 24 * 3600 * 1000
    @Volatile var ttlMs: Long = LEARN_TTL_MS

    private class Learned(val label: String, val at: Long)

    /** 用户可见的原因：学到的（[learned]=true，[at] 是学到的时刻）还是静态名单里的 */
    data class Why(val app: String, val learned: Boolean, val at: Long = 0)
    @Volatile private var learned: Map<String, Learned> = emptyMap()
    @Volatile private var loaded = false
    /** 学到新的就交给它存（App 里接 SharedPreferences）；没接时只在这次进程里有效 */
    @Volatile var persist: ((String) -> Unit)? = null

    /** 「微信支付」「WeChat Pay」是别的 App 收银台上的一种支付方式，不是要用微信这个 App。 */
    private val PAY_METHOD = Regex("(微信|WeChat|weixin)\\s*(支付|付款|pay)", RegexOption.IGNORE_CASE)

    /** 名单里的包名：phone.task.status 的 parallel.main_only_apps 报给 Core，Core 据此把这类任务按独占整台手机排队（T-065） */
    val packages: List<String> get() = (APPS.keys + live().keys).toList()

    /**
     * 这件任务要用名单里的 App 就返回它的名字，否则 null。给了 app_hint 只看 app_hint（goal 里顺带提到的不算：
     * 11-11 美团收银台的任务 goal 里列了「微信支付」，整件被挪到主屏前台做）；没给才看 goal，且不算「微信支付」这类支付方式。
     */
    fun match(goal: String, appHint: String?): String? {
        val text = appHint?.takeIf { it.isNotBlank() } ?: goal.replace(PAY_METHOD, "")
        val all = APPS + live().mapValues { (_, l) -> listOf(l.label) }
        return all.entries.firstOrNull { (pkg, names) -> (names + pkg).any { it.isNotBlank() && text.contains(it, ignoreCase = true) } }?.value?.first()
    }

    /** 这个 App 在后台屏上截图全黑：记进名单（[label] 是给用户看的名字，拿不到用包名）。原来就在名单里的不重复记。 */
    fun learn(pkg: String, label: String?, now: Long = System.currentTimeMillis()) {
        if (pkg.isBlank() || pkg in APPS) return
        learned = live(now) + (pkg to Learned(label?.trim()?.takeIf { it.isNotEmpty() } ?: pkg, now))
        persist?.invoke(dump())
    }

    /** 后台屏上这个 App 截出了正常画面：它不是不让在后台屏上看，把误学的移出名单。名单里没有它不做任何事。 */
    fun unlearn(pkg: String) {
        if (pkg !in learned) return
        learned = learned - pkg
        persist?.invoke(dump())
    }

    /** 用户在设置里重置：学到的全清（静态名单不动） */
    fun clearLearned() {
        learned = emptyMap()
        persist?.invoke(dump())
    }

    /** 学到的 App 的名字（给设置页说「现在记着哪几个」），已过期的不算 */
    fun learnedLabels(now: Long = System.currentTimeMillis()): List<String> = live(now).values.map { it.label }

    /** [match] 返回的名字为什么在名单里（给询问卡写原因）：静态名单的 / 学到的 / 都不是 null */
    fun why(label: String?, now: Long = System.currentTimeMillis()): Why? {
        if (label == null) return null
        live(now).values.firstOrNull { it.label == label }?.let { return Why(label, true, it.at) }
        return if (APPS.values.any { it.first() == label }) Why(label, false) else null
    }

    /** 读回存着的（[persist] 存的那串），只读一次 */
    fun restore(raw: String?, now: Long = System.currentTimeMillis()) {
        if (loaded) return
        loaded = true
        learned = raw.orEmpty().lines().mapNotNull { line ->
            val f = line.split('\t')
            val at = f.getOrNull(2)?.toLongOrNull() ?: return@mapNotNull null
            f[0].takeIf { it.isNotBlank() }?.let { it to Learned(f[1], at) }
        }.toMap()
        learned = live(now)
    }

    fun dump(): String = learned.entries.joinToString("\n") { (pkg, l) -> "$pkg\t${l.label.replace('\t', ' ').replace('\n', ' ')}\t${l.at}" }

    /** 只给测试用：清掉学到的 */
    internal fun reset() { learned = emptyMap(); loaded = false; persist = null; ttlMs = LEARN_TTL_MS }

    private fun live(now: Long = System.currentTimeMillis()): Map<String, Learned> = learned.filterValues { now - it.at < ttlMs }
}

object PhoneEngines {
    const val MIKA = "mika"
    const val S1 = "s1"
    const val MIKA_MIN_SDK = 31
    const val MAX_PLAN_FAILURES = 3
    const val FALLBACK = "fallback"
    /** 结果的 steps_log 回给 Core 时最多带这么多行；引擎内部和换引擎交接用全量（S15-F3） */
    const val REPORT_LOG_LINES = 12

    /** 换引擎时交给接手那一个的「已经做了」：只带做成了的动作（record 记的「… → done」），全程不截断，前面做过的不会丢。 */
    fun handoffLog(log: List<String>): String? =
        log.filter { it.endsWith("→ done") }.joinToString("；").ifBlank { null }

    /** 预留的外挂引擎位：目前没有代码赋值，读它的地方（PhoneTaskCommands）为 null 时退到 vision 引擎。以后接入的引擎必须用 [PhoneTaskRequest.guard] 套自己的 port（GuardedVisionPort 那样），换引擎不得绕过前台核对。 */
    @Volatile var s1: PhoneEngine? = null

    /** 按 engine 参数、系统版本和这个版本有没有 S1 排出要试的引擎顺序。 */
    fun plan(engine: String, sdk: Int, hasS1: Boolean): List<String> = when (engine) {
        MIKA -> listOf(MIKA)
        S1 -> listOf(S1)
        else -> when {
            sdk < MIKA_MIN_SDK -> listOf(S1)
            hasS1 -> listOf(MIKA, S1)
            else -> listOf(MIKA)
        }
    }

    /** 这个版本没有 S1 时，点名或只剩 S1 可用的那一支怎么说。 */
    fun noS1(sdk: Int): String = phoneText(
        if (sdk < MIKA_MIN_SDK) R.string.phone_step_android12 else R.string.phone_step_cannot_view
    )

    suspend fun run(engine: String, sdk: Int, mika: PhoneEngine, s1: PhoneEngine?, req: PhoneTaskRequest, link: PhoneCoreLink, stop: StopSignal): PhoneTaskResult {
        val order = plan(engine, sdk, s1 != null)
        var previous: PhoneTaskResult? = null
        for ((i, name) in order.withIndex()) {
            val e = if (name == MIKA) mika else s1
            val why = e?.unavailable(sdk) ?: if (e == null) noS1(sdk) else null
            if (why != null) {
                if (i + 1 < order.size) { previous = PhoneTaskResult(FALLBACK, name, message = why); continue }
                return finish(previous, PhoneTaskResult("failed", name, message = why))
            }
            val r = e!!.run(if (previous == null) req else req.copy(goal = req.asText(handoffLog(previous.log), previous.said)), link, stop)
            val switch = r.outcome == FALLBACK || (r.outcome == "failed" && name == MIKA && !r.noFallback && !r.stuck)
            if (switch && i + 1 < order.size && stop.requested == null) { previous = r; continue }
            return finish(previous, if (r.outcome == FALLBACK) r.copy(outcome = "failed") else r)
        }
        return finish(previous, PhoneTaskResult("failed", order.last(), message = phoneText(R.string.phone_step_no_control)))
    }

    private fun finish(previous: PhoneTaskResult?, r: PhoneTaskResult): PhoneTaskResult {
        if (previous == null) return r
        return r.copy(
            fallback = previous.engine to (previous.message ?: phoneText(R.string.phone_step_unknown_error)),
            steps = previous.steps + r.steps,
            notices = previous.notices + r.notices,
        )
    }
}
