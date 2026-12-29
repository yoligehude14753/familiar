// 首次打开引导（计划第三节 WP-3 / WP-5，CONTRACT-1plusn §3.2 / §3.3）：**3 步 Spotlight 页面跳转 + 临时预制效果导览**。
//
// 旧实现是 5 屏配置弹窗（naming → connect → model → permissions → try），它盖死了 ModelGate、还要二次确认（计划 D4）。
// 现在彻底换成：进主界面之后，按 3 步把用户带到真实页面上看“长这样”的样子，示例数据只在内存里：
//   1/3 设置 › 数据源（锚点 data-tour="ds-agents"）：4 行 Agent 会话（Claude Code 1,280 / DSH 690 / Antigravity 310 / Codex 240）
//   2/3 目标 › 从别的 AI 工具发现的（锚点 data-tour="goals-handoff"）：3 行 GoalRow（像素肉鸽 / 春节关西 / 美股定投）
//   3/3 主要聊天（锚点 data-tour="chat-aha"）：一问一答与三张只读进展卡
// 交互开关在演示态下禁用；预制数据在 ui/TourPreview.kt（纯内存，绝不写 Core）。
//
// 门禁（与 Web 同一张表）：已连上本机/主机 && 非访客页 && onboarding.state(v2).completed === false。
// **不再要求「有可用模型」**：装完连上就能把这三步走完，模型门排在它后面。旧表里那条 `models.list.usable === true`
// 就是 Web 侧的同一个根因（web/src/lib/onboarding.ts 把 modelsUsable 硬锁进前置）——新装完刚连上、还没配模型的人，
// 永远等不到引导，只能看到模型门。现在模型门没被删掉，只是不再挡在引导前面：引导走完/跳过之后它才出现。
// 收尾：「开始使用」/「跳过」/ 返回键 → onboarding.complete → 立刻卸载预制态，停在干净为空的真实主聊天页；只有正常走完才继续处理别的收尾动作。
//
// 判定表 [Guide.steps] 与 Web 的 stepList 逐条同序（单测 FirstRunGuideTest 拿计划原文逐条比对文案与数字）。
package dev.yoli.pam.ui

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.DisposableEffect
import androidx.compose.ui.focus.focusProperties
import androidx.compose.ui.input.pointer.PointerEventPass
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import kotlinx.serialization.json.JsonObject
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import dev.yoli.pam.Graph
import dev.yoli.pam.R
import dev.yoli.pam.diag.AppLog
import dev.yoli.pam.net.ConnState
import dev.yoli.pam.net.CoreClient
import dev.yoli.pam.net.OnboardingApi
import dev.yoli.pam.net.OnboardingState
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.coroutines.launch
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

/**
 * 判定表（纯逻辑，不依赖 Android）：这 3 步该不该出、第几步、返回键之后什么状态。
 *
 * 与 Web `stepList(state)` 是同一份（CONTRACT-1plusn §3.2 / §3.3）：输入 (answered, completed, 门) 相同的 state → 相同的步序。
 * 门只做减法，绝不会多出第四步（[MAX_STEPS]）。
 */
object Guide {
    /** 第 1 步：设置 › 数据源（各 Agent 集成数据） */
    const val DATA_SOURCES = "data_sources"

    /** 第 2 步：目标（模型识别的项目与主动干活卡） */
    const val GOALS = "goals"

    /** 第 3 步：主要聊天（「帮我整理一下我最近没做完的想法」）——最后一步，**不写 answered** */
    const val CHAT = "chat"

    /** 固定顺序：严格 3 步，顺序不许变（不含 feed / naming / connect / model / permissions / try） */
    val ORDER = listOf(DATA_SOURCES, GOALS, CHAT)

    /** 会写 answered 的两步（chat 不写，回包四键语义不变） */
    val ANSWERED = listOf(DATA_SOURCES, GOALS)

    /** 硬约束：在 core 的选择文体量下最多 3 步，第 4 步算 bug */
    const val MAX_STEPS = 3

    // ── Spotlight 锚点（lead 裁决 §7.2）：与 Web 的 DOM `data-tour` 同一个字符串，
    //     Android 侧用 Modifier.testTag(同名值) 挂上去，两端对账时直接比字符串 ──
    const val ANCHOR_DATA_SOURCES = "ds-agents"
    const val ANCHOR_GOALS = "goals-handoff"
    const val ANCHOR_CHAT = "chat-aha"

    /** 每一步的锚点值（没有锚点就是空串） */
    fun anchor(step: String): String = when (step) {
        DATA_SOURCES -> ANCHOR_DATA_SOURCES
        GOALS -> ANCHOR_GOALS
        CHAT -> ANCHOR_CHAT
        else -> ""
    }

    /** 首读失败之后、同一条连接上还愿意退避重试几次（每次 2 s × n）：撞上连接刚落地 / Core 卡顿时自己回来，不死在第一次 */
    const val SOFT_RETRY = 3
    const val SOFT_BACKOFF_MS = 2_000L

    /**
     * 引导状态：Core 的投影（answered / completed，v2）+ 端上门。
     * 门默认全关（= 不挂导览）：没连上就不出导览。
     *
     * 字段与 Web `GateFacts`（web/src/lib/onboarding.ts）的语义映射 —— 两边判的是同一件事，只是名字不同：
     * - Web `connected`            ↔ [bound]：已连上本机/主机（存着入口地址，或连接已经是 Connected）
     * - Web `hostRoute !== 'guest'` ↔ `![guest]`：反着记一笔访客路由（没有会话又没连上）
     * - Web `completed`            ↔ [completed]：onboarding.state(v2) 的完成位
     * - Web `modelsUsable`         ↔ **这里没有这个字段**：它不是门禁输入（见 [gated] / [ModelGate.cardVisible]）
     */
    data class State(
        val answered: Set<String> = emptySet(),
        val completed: Boolean = false,
        /** 已经连上一台 Core（有会话 / 连接已建立）：没连上就不出导览（= Web 的 connected） */
        val bound: Boolean = false,
        /** 访客页 / 未加入的终端：不出导览（= Web 的 `hostRoute === 'guest'`，CONTRACT-1plusn §3.2） */
        val guest: Boolean = false,
    )

    /**
     * 挂载门禁（与 Web `gateOpen` 同一条）：已连上 Core && 非访客页 && 没完成过。
     *
     * **模型不是门禁输入**（与 Web 同一修，根因同一条）：以前这一条硬锁了「有可用模型」，
     * 于是新装完、刚连上、还没配模型的人永远等不到这三步 —— 引导被模型前置挡死。
     * 现在的分工：引导先走；走完/跳过后若仍然没有可用模型，主聊天的模型门（ChatScreen 的 [ModelGate]）才出现。
     * 那条门一个字没删，它只是不再排在引导前面（[ModelGate.cardVisible] 管「引导进行中不跟它抢屏」）。
     */
    fun gated(s: State): Boolean = s.bound && !s.guest && !s.completed

    /**
     * 这一轮要走的步：门禁没满足 → 空；满足就是完整的 3 步。
     *
     * **v2 不做「中途续播」**（与 Web WP-3 同一口径）：`answered` 只由「进入某一步」写、只给 Core 记账，
     * 不拿来缩短这一轮 —— 中途关掉再打开（completed 还没写）会从第 1 步重来，不会停在半路。
     */
    fun steps(s: State): List<String> = if (gated(s)) ORDER else emptyList()

    /** 只有 answered / completed 两维的入口（其余门当成已满足：单测与 Web 对同一批 state 比对用） */
    fun steps(answered: Collection<String>, completed: Boolean): List<String> =
        steps(State(answered = answered.toSet(), completed = completed, bound = true))

    /** 「n/3」里的 n：同 Web 的 stepNo（list.indexOf + 1），不在列表里返回 0 */
    fun stepNo(list: List<String>, step: String): Int = list.indexOf(step) + 1

    /** 返回键 / 手势退出之后的状态：completed=true，answered 一条不少 */
    data class AfterBack(val answered: List<String>, val completed: Boolean)

    fun afterBack(s: State): AfterBack = AfterBack(ANSWERED.filter { it in s.answered }, true)

    /** 走完一步之后的状态（一屏一写；chat 不写 answered）。端上先改本地投影，写 Core 是另一件事 */
    fun afterAnswer(s: State, step: String): State =
        if (step !in ANSWERED) s else s.copy(answered = s.answered + step)

    /**
     * 设置里主动点「重新看一遍引导」：completed 置回 false、answered 保留（onboarding.reopen 的本地镜像）。
     */
    fun reopen(s: State): State = s.copy(completed = false)

    // ---- 一条 onboarding.updated 在这一轮里算什么 ----

    /** 一条事件的处理：收起 / 只是自己那笔的回声 / 别的设备真的往前答了 */
    enum class Update { CLOSE, ECHO, REALIGN }

    /**
     * **单调**回声判据：Core 没带来本端不知道的步（incoming ⊆ local）就是回声，一轮里本地 answered 只增不减，
     * 自己那几笔的回声（不管迟到几拍）一定落在本地集合里；incoming 里冒出新步才是别的设备真的往前答了。
     */
    fun update(local: Set<String>, incoming: Set<String>, completed: Boolean, replay: Boolean): Update = when {
        // 正在「重新看一遍」时不因为别处早就 completed 而立刻收起
        completed && !replay -> Update.CLOSE
        local.containsAll(incoming) -> Update.ECHO
        else -> Update.REALIGN
    }

    // ---- 首读失败的处置：只有「旧 Core 没有这个方法 / 模块关掉」安静，其余必须打日志且能重试 ----

    /** 首读的结局：OK / UNAVAILABLE（安静收起，与 Web 的 readOutcome 'off' 同义）/ RETRY / GIVE_UP */
    enum class Read { OK, UNAVAILABLE, RETRY, GIVE_UP }

    /** 当「这层不该出现」处理的错误码（旧 Core 没登记方法、模块被关）：与 Web lib/onboarding.ts 的 noOnboarding 同一组 */
    val QUIET_CODES = setOf("unknown_method", "method_not_found", "not_implemented", "not_supported", "module_disabled")

    /**
     * 版本对不上时也算「这一趟没有导览可看」（**静默**：不白屏、不弹错、不留脏态 —— lead 裁决 §7.3）。
     * v1 Core 收到 `version: 2` 可能回 bad_request / unsupported_version 之流；Core 也可能照旧回 `version: 1` 的投影，
     * 那条走 [supportsTour] 判掉（不靠错误码）。
     */
    val VERSION_CODES = setOf("bad_request", "unsupported_version", "version_mismatch", "bad_version")

    /** 这个异常算不算「这层不该出现」。断线 / 超时 / 5xx 一律不算 */
    fun quiet(e: Throwable?): Boolean = e is RpcException && (e.code in QUIET_CODES || e.code in VERSION_CODES)

    /** 回包版本是不是端上认的 v2（Core 还是 v1 时返回 false → 静默不挂导览） */
    fun supportsTour(version: Int?): Boolean = version == OnboardingState.VERSION

    /** 首读失败的重试预算：每个连接周期最多自动重试一次（policy 在重连成功时清零）。 */
    class ReadPolicy(private val limit: Int = RETRY_LIMIT) {
        private var used = 0

        /** 这一次连接里已经自动重试过几次（给日志用） */
        val attempts: Int get() = used

        /** 重连成功：预算清零（下一条连接还能再补一次） */
        fun onConnected() { used = 0 }

        fun onFailure(e: Throwable?): Read = when {
            quiet(e) -> Read.UNAVAILABLE
            used < limit -> { used++; Read.RETRY }
            else -> Read.GIVE_UP
        }

        companion object { const val RETRY_LIMIT = 1 }
    }
}

/**
 * 一轮导览的游标（纯逻辑 + Compose 状态；JVM 单测直接跑，不碰 Android / 网络 / Core）。
 *
 * 列表在挂上来那一刻按 [Guide.steps] 定下来，走完一步走一步；只有「别的设备真的往前答了」才 [realign]，
 * 而且对齐时**尽量停在原来那一步**（不回到 1/3）。回声一律不进来动它 —— 判据在 [Guide.update]。
 */
internal class GuideRound(order: List<String>, start: Int = 0) {
    /** 这一轮要走的步（挂上来那一刻定下来，走完 / 收起后为空） */
    var steps by mutableStateOf(order)
        private set

    /** 现在停在第几步（Activity 重建时由 [start] 恢复；进程被杀仍从 0 开始，见 FirstRunGuide 的边界说明） */
    var idx by mutableIntStateOf(start.coerceIn(0, (order.size - 1).coerceAtLeast(0)))
        private set

    /** 当前这一步；这一轮已经收工就是 null */
    val current: String? get() = steps.getOrNull(idx)

    /** 这一步看完了：往下走一步。已经是最后一步 → true（这一轮结束，调用方去 finish） */
    fun next(): Boolean {
        if (current == null) return false // 已经收工：迟到的推进不算
        if (idx + 1 >= steps.size) return true
        idx++
        return false
    }

    /** 上一步：第 1 步没有上一步 */
    fun back() {
        if (idx > 0) idx--
    }

    /** 收工（走完 / 跳过 / 认到别处已完成）：列表清空，迟到的事件再也不会推进这一轮 */
    fun clear() {
        steps = emptyList()
    }

    /** 别的设备真的往前答了：换一份重读出来的列表，尽量停在原来那一步上 */
    fun realign(fresh: List<String>) {
        val was = current
        steps = fresh
        idx = fresh.indexOf(was).takeIf { it >= 0 } ?: 0
    }
}

/**
 * 从 Core 读一次引导状态（进入导览时读一次，onboarding.updated 到达时再读一次）。
 * Core 不认识 onboarding（旧 Core / 模块没装）→ 抛 RpcException，调用方收起导览：不出，也不在本地记「看过了」（Core 是真相）。
 *
 * 门禁读的都是真实事实：连上没有（savedCoreUrl / Connected）、是不是访客（没有会话又没连上就是访客页）。
 * **不再读 models.list**：模型不是引导的前置（见 [Guide.gated]）——多读一次只会让新装完的人多等一个往返，
 * 而它并不参与判定。模型门自己会读（ChatScreen 的 models.list）。
 */
internal suspend fun guideState(g: Graph): Guide.State {
    val st: OnboardingState = OnboardingApi(g.client).state()
    // 版本容错（lead 裁决 §7.3）：Core 还是 v1 / 回了别的版本 → 当成「这一趟没有导览可看」，
    // 抛一个安静类错误码交给 [StartupGuideProbe] 收起，不白屏、不弹错。
    if (!Guide.supportsTour(st.version)) throw RpcException("unsupported_version")
    val bound = g.savedCoreUrl() != null || g.client.state.value is ConnState.Connected
    return Guide.State(
        answered = st.answered.toSet(), completed = st.completed,
        bound = bound, guest = g.store.session() == null && !bound,
    )
}

/**
 * 「设置里主动点『重新看一遍引导』」：**先走 Core 的真契约 [OnboardingApi.reopen]**，成功之后再本地重播；
 * 旧 Core 没有这个方法时保留本地降级（并 warn 一次）。语义 = Guide.reopen：completed 置回 false、answered 保留。
 * 有副作用：连点 1 s 内合并成一次（同一时刻只发一次，不并发写两遍）。
 */
object GuideReplay {
    private const val PREFS = "guide"
    private const val KEY = "replay"

    /** 1 s 内的连点合并成一次：reopen 写的是 Core 的状态，点两下不该写两遍 */
    const val MERGE_MS = 1_000L

    private val _pending = MutableStateFlow(false)
    val pending: StateFlow<Boolean> = _pending.asStateFlow()

    private fun prefs(ctx: android.content.Context) = ctx.getSharedPreferences(PREFS, android.content.Context.MODE_PRIVATE)

    /** 落盘那一格（生产 = SharedPreferences；单测用内存版）：设置里点完、App 被重启也还算数 */
    interface Store {
        fun set(v: Boolean)
    }

    fun store(ctx: android.content.Context): Store = object : Store {
        override fun set(v: Boolean) {
            runCatching { prefs(ctx).edit().putBoolean(KEY, v).apply() }
        }
    }

    /** 进程起来时读一次落盘的请求（设置里点完、App 被重启也还算数） */
    fun load(ctx: android.content.Context) {
        _pending.value = runCatching { prefs(ctx).getBoolean(KEY, false) }.getOrDefault(false)
    }

    /** 这一趟重看的结局：CORE = 走了真契约；LOCAL = 旧 Core / 这次没连上，端上本地降级；MERGED = 1 s 内的连点被合并 */
    enum class Via { CORE, LOCAL, MERGED }

    /** 连点窗口 + 降级 warn 去重（设置页一份；单测各传自己的一份和自己的时钟）。 */
    class Clicks(val windowMs: Long = MERGE_MS) {
        private var lastAt = Long.MIN_VALUE / 4
        private var warned = false

        fun allow(now: Long): Boolean {
            if (now - lastAt < windowMs) return false
            lastAt = now
            return true
        }

        fun markWarned(): Boolean = if (warned) false else { warned = true; true }
    }

    /** 生产用的那一份（设置页每次点击都走同一个进程级窗口） */
    private val clicks = Clicks()

    /**
     * 纯逻辑（JVM 单测直接调，不碰 Context、不碰真 RPC）：先问 Core 要 reopen，成功或旧 Core 之后再本地重播。
     */
    suspend fun request(
        store: Store,
        reopen: suspend () -> Unit,
        log: (String, Throwable?) -> Unit = { _, _ -> },
        clicks: Clicks = Clicks(),
        now: () -> Long = { System.currentTimeMillis() },
    ): Via {
        if (!clicks.allow(now())) { mark(store); return Via.MERGED }
        val via = try {
            reopen()
            Via.CORE
        } catch (e: Throwable) {
            if (clicks.markWarned()) {
                val why = (e as? RpcException)?.code ?: e.javaClass.simpleName
                log(
                    if (Guide.quiet(e)) "这台 Core 没有 onboarding.reopen（$why）：改用端上本地重播（旧 Core 兼容）"
                    else "onboarding.reopen 没成功（$why）：这次按端上本地重播",
                    e,
                )
            }
            Via.LOCAL
        }
        mark(store)
        return via
    }

    /** 设置页调用：先走 onboarding.reopen（Core 是真相），再本地重播；旧 Core 保留本地降级。连点 1 s 内合并 */
    suspend fun request(ctx: android.content.Context, client: CoreClient, now: () -> Long = { System.currentTimeMillis() }): Via =
        request(store(ctx), { OnboardingApi(client).reopen() }, { m, e -> AppLog.w("guide", m, e) }, clicks, now)

    /** 本地重播那一步：落盘一次标记，覆盖层订阅到就重新打开 */
    private fun mark(store: Store) {
        store.set(true)
        _pending.value = true
    }

    /** 这一趟重看结束了（又走完一遍 / 又跳过了）：别再重放 */
    fun consume(ctx: android.content.Context) {
        runCatching { prefs(ctx).edit().putBoolean(KEY, false).apply() }
        _pending.value = false
    }
}

/**
 * 主脚手架上的导览覆盖层。由 [StartupOverlayHost] 挂在主脚手架里（阶段由它说了算：读好 onboarding.state、
 * 判出「这一趟真有步要走」之后才把这一层挂上来）。
 *
 * 三步都是**整屏的页面快照**（顶栏 + 页面内容），底下是真的主界面框架；
 * 每一步的气泡写进度 `n/3`、那句正文、按钮（跳过 · 上一步 · 下一步 / 开始使用）。
 * 预制数据只在 [TourPreview]（内存），收尾时随本层卸载一起消失 —— 零脏写、不需要清理逻辑。
 *
 * @param initial 挂上来那一刻的引导投影（answered / completed / 门），这一轮的步序按它算
 * @param replay 这一趟是设置里点的「重新看一遍」：别处早就 completed 也不立刻收起
 * @param onGoChat 收尾时回到「主聊天」这一页：**整页导航**由主框架做（切到 Chat tab + 清掉覆盖页），
 *   只切会话不够 —— 从「设置 › 关于」点重看的人，收尾后还停在设置页（P1 复审 #1）
 * @param onClosed 这一层收工了（走完 / 跳过 / 认到别处已完成）：交给状态机推进到下一阶段
 */
@Composable
fun FirstRunGuide(vm: ChatViewModel, initial: Guide.State, replay: Boolean, onGoChat: () -> Unit, onClosed: () -> Unit) {
    val g = LocalGraph.current
    val focus = androidx.compose.ui.platform.LocalFocusManager.current
    val api = remember(g) { OnboardingApi(g.client) }
    var state by remember { mutableStateOf(initial) }
    // 进入导览时把「这一次要走的步」定下来：走完一步改写 Core 的状态，但这一轮列表不再重算，
    // 否则当前步会被立刻筛掉、下一步连带跳过。
    //
    // **跨 Activity 重建（P1，K20 真机实测）**：插拔外接键盘、切输入法、旋屏、分屏都会重建 Activity，
    // 而步号以前只活在 `remember` 里 → 重建后回到 1/3，用户从头再走一遍。这里把「这一轮的步序」与「第几步」
    // 放进 `rememberSaveable`（只存字符串 / Int，Bundle 能装），重建后按它们把 round 原样恢复。
    // 边界（预期）：**进程被杀仍从第 1 步**（rememberSaveable 只活在实例状态里，进程没了就没有实例状态）；
    // 这与 v2「不做中途续播、重来从第 1 步」一致 —— 重建 ≠ 用户重开，所以只在重建这一档恢复。
    var savedOrder by rememberSaveable { mutableStateOf(Guide.steps(initial).joinToString(",")) }
    var savedIdx by rememberSaveable { mutableStateOf(0) }
    val round = remember { GuideRound(tourOrderOf(savedOrder), savedIdx) }
    // 游标或步序一变就写回 saveable：重建时用它们把 round 恢复成同一屏（按钮 / 进度 / 上一步的位置都不变）
    LaunchedEffect(round.idx, round.steps) {
        savedIdx = round.idx
        savedOrder = round.steps.joinToString(",")
    }

    // 另一台设备答完 / 完成：completed 立刻收起；其余重读一次从头对齐。自己那一笔 answered 的回声不算外部变化（单调判据）
    LaunchedEffect(api) {
        api.updates().collect { u ->
            when (Guide.update(state.answered, u.answered.toSet(), u.completed, replay)) {
                Guide.Update.CLOSE -> { round.clear(); onClosed() }
                Guide.Update.ECHO -> Unit
                Guide.Update.REALIGN -> runCatching { guideState(g) }.onSuccess { fresh ->
                    state = fresh
                    round.realign(Guide.steps(fresh))
                }
            }
        }
    }

    val cur = round.current ?: return

    // P1-c：导览期间不许把焦点交给底下的输入框（外接键盘 / 无障碍焦点都算）。Compose 不能给兄弟子树整体禁焦，
    // 所以按拍清一次焦点 —— 导览只活几秒，代价可以忽略；真实页面的语义树由 MainScaffold 在 TourActive 期间整体隐藏。
    LaunchedEffect(Unit) {
        while (true) {
            focus.clearFocus()
            kotlinx.coroutines.delay(400)
        }
    }

    // P1-c：导览挂着期间真实聊天不许写已读（底下的会话用户没看到）。卸下时补一次被挂起的 markSeen。
    DisposableEffect(Unit) {
        TourActive.enter()
        onDispose {
            if (TourActive.exit()) g.scope.launch { vm.markSeen() }
            // 卸载这一层：把焦点还给主界面（导览期间没收过焦点，底部输入框可能被外接键盘聚焦过）
            runCatching { focus.clearFocus() }
        }
    }

    // 进入某一步即写 answered（lead 裁决 §7.4，与 Web / Core 同口径）：data_sources / goals 进入就落，
    // chat 不写；completed 只由 onboarding.complete 写。这一轮的步序在挂上来时已定死，写 answered 不会让它重算。
    LaunchedEffect(cur) {
        if (cur in Guide.ANSWERED && cur !in state.answered) {
            state = Guide.afterAnswer(state, cur)
            runCatching { api.answered(cur) }
        }
    }

    /**
     * 收尾（开始使用 / 跳过 / 返回键）：complete → 卸载预制态 → 停在干净为空的真实主聊天页。
     * 写 Core 用 App 的 scope：这一层马上被换掉，跟着 Composable 一起取消就会把 complete 丢掉。
     */
    fun finish(endsOnChat: Boolean = true) {
        round.clear()
        g.scope.launch { runCatching { api.complete() } }
        if (endsOnChat) runCatching { onGoChat() } // 整页导航回主聊天（切 tab + 清覆盖页）；只切会话会把人留在设置页
        onClosed()
    }

    /**
     * 下一步 / 开始使用：answered 在**进入**这一步时已经写过了（见上面的 LaunchedEffect），这里只往前推。
     * 最后一步（chat）走完 = 收工。
     */
    fun advance(step: String) {
        if (round.current != step) return // 跳过或返回后到达的回执不能再推进
        if (round.next()) finish()
    }

    // 返回键 / 手势退出 = 后面全跳过
    BackHandler { finish() }

    TourFrame(
        step = cur,
        steps = round.steps,
        onBack = if (round.idx > 0) ({ round.back() }) else null,
        onSkip = { finish() },
        onNext = { advance(cur) },
    ) {
        when (cur) {
            Guide.DATA_SOURCES -> DataSourcesTourStep()
            Guide.GOALS -> GoalsTourStep()
            else -> ChatTourStep(vm)
        }
    }
}

/**
 * 步序的落盘写法：`data_sources,goals,chat`。
 * 用字符串而不是 `List<String>` 存进 `rememberSaveable`：Bundle 里只走基础类型，重建后能原样拿回来。
 */
internal fun tourOrderOf(saved: String): List<String> = saved.split(',').filter { it.isNotBlank() }

/**
 * 导览第 2 步状态行「出处」那一句的字符上限（P3）：K20 真机 1080×2340 + 系统大字号实测一行约 20 字，
 * 换行策略是「状态一行 + 出处最多两行、不截断」，所以这一句要 ≤ 两行能放下的量。
 * 计划里的三句最长 39 字（`从 Claude Code 发现 · pixel-rogue · 11月28日`），正好在预算内；
 * 以后谁把文案改长到超过它，单测会红，提醒重新选换行策略（3 行 / 更小字号），别再把三段截掉。
 */
internal const val TOUR_NOTE_MAX_CHARS = 40

/** 一步的壳：顶栏（页面名）→ 页面快照（可滚）→ 底部气泡（进度 + 正文 + 按钮） */
@Composable
private fun TourFrame(
    step: String,
    steps: List<String>,
    onBack: (() -> Unit)?,
    onSkip: () -> Unit,
    onNext: () -> Unit,
    content: @Composable ColumnScope.() -> Unit,
) {
    val (title, headline, body) = when (step) {
        Guide.DATA_SOURCES -> Triple(R.string.guide_ds_title, R.string.guide_heading_ds, R.string.guide_body_ds)
        Guide.GOALS -> Triple(R.string.guide_goals_title, R.string.guide_heading_goals, R.string.guide_body_goals)
        else -> Triple(R.string.guide_chat_title, R.string.guide_heading_chat, R.string.guide_body_chat)
    }
    val last = step == Guide.CHAT
    // P1-c：导览期间真实聊天还在底下 —— 这一层必须吃掉指针事件，并且不许把焦点让给下面的输入框。
    // 拦法：在 **Main pass**（子 → 父）上只 consume「还没被别人处理掉」的手势。
    // 为什么不是 Initial pass：Initial 是父 → 子，父先 consume 会把导览自己的「跳过 / 上一步 / 下一步」
    // 一起吃掉（真机实测：气泡上点不动，导览卡在第 1 步出不来）。Main pass 里按钮先拿到并 consume，
    // 剩下没被处理的（页面快照空白处、底层主框架方向）由这里兜掉；焦点由 focusProperties 挡住。
    val intercept = Modifier.pointerInput(Unit) {
        awaitPointerEventScope {
            while (true) {
                val e = awaitPointerEvent(PointerEventPass.Main)
                if (e.changes.none { it.isConsumed }) e.changes.forEach { it.consume() }
            }
        }
    }.focusProperties { canFocus = false }
    Box(
        Modifier.fillMaxSize().background(Muse.bg).then(intercept)
            .statusBarsPadding().navigationBarsPadding().imePadding(),
    ) {
        Column(Modifier.widthIn(max = MuseType.CONTENT_MAX_DP.dp).fillMaxSize().align(Alignment.TopCenter)) {
            TourTopBar(title)
            Column(Modifier.fillMaxWidth().weight(1f).verticalScroll(rememberScrollState()).padding(horizontal = 20.dp), content = content)
            TourBubble(
                progress = Guide.stepNo(steps, step),
                headline = headline,
                body = body,
                last = last,
                onBack = onBack,
                onSkip = onSkip,
                onNext = onNext,
            )
        }
    }
}

/** 页面顶栏：← 页面名（交互开关在这一层是禁用的） */
@Composable
private fun TourTopBar(title: Int) {
    Row(
        Modifier.fillMaxWidth().heightIn(min = 56.dp).padding(horizontal = 20.dp),
        verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Text("‹", style = MuseType.pageTitle.copy(color = Muse.textSecondary))
        val chat = title == R.string.guide_chat_title
        if (chat) MuseAvatar(size = 36)
        Text(if (chat) assistantName().ifBlank { tr(title) } else tr(title), style = MuseType.pageTitle,
            maxLines = 1, overflow = androidx.compose.ui.text.style.TextOverflow.Ellipsis,
            modifier = Modifier.weight(1f).semantics { heading() })
    }
}

/** 底部气泡：进度 n/3 + 那句正文 + 按钮（跳过 · 上一步 · 下一步 / 开始使用） */
@Composable
private fun TourBubble(progress: Int, headline: Int, body: Int, last: Boolean, onBack: (() -> Unit)?, onSkip: () -> Unit, onNext: () -> Unit) {
    MuseCard(
        modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 12.dp),
        elevated = true,
        padding = PaddingValues(horizontal = 16.dp, vertical = 14.dp),
    ) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(tr(headline), style = MuseType.cardTitle, modifier = Modifier.weight(1f).semantics { heading() })
            Text(tr(R.string.guide_step_fmt, progress), style = MuseType.caption.copy(color = Muse.textTertiary))
        }
        Text(tr(body), style = MuseType.list, color = Muse.textSecondary, modifier = Modifier.padding(top = 6.dp, bottom = 12.dp))
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            if (onBack != null) {
                Text(tr(R.string.guide_back), style = MuseType.list.copy(color = Muse.accent),
                    modifier = Modifier.heightIn(min = 44.dp).clip(RoundedCornerShape(22.dp))
                        .clickable(role = Role.Button, onClickLabel = tr(R.string.guide_back), onClick = onBack)
                        .padding(horizontal = 12.dp, vertical = 12.dp))
            }
            Text(tr(R.string.guide_skip), style = MuseType.list.copy(color = Muse.textSecondary),
                modifier = Modifier.heightIn(min = 44.dp).clip(RoundedCornerShape(22.dp))
                    .clickable(role = Role.Button, onClickLabel = tr(R.string.guide_skip), onClick = onSkip)
                    .padding(horizontal = 12.dp, vertical = 12.dp))
            Spacer(Modifier.weight(1f))
            Pill(tr(if (last) R.string.guide_start else R.string.guide_next), onNext, compact = true, kind = PillKind.Primary)
        }
    }
}

// ── 第 1/3 步：设置 › 数据源（复用真实 SourceRow；有真实源就渲染真实列表，没有才用 4 行预制） ──
// 判定与 Web 同一口径（WP-3 §8.1）：preview = 演示态 && sources 为空。首拍（WP-1 极速扫）晚到没关系：
// 读完 sources.list 数据一到就自动从预制态切到真实列表 —— 同一套行组件，没有闪屏逻辑。
// 演示期间一律 locked = true：读取开关与「删除读到的内容」只画不接动作（与 Web 给 SourceRow 加 locked 同口径）。
@Composable
private fun DataSourcesTourStep() {
    val g = LocalGraph.current
    var rows by remember { mutableStateOf<List<DataSource>>(emptyList()) }
    LaunchedEffect(Unit) {
        runCatching { DataSourcesLogic.parseList(g.client.request("sources.list")) }.onSuccess { rows = it }
    }
    val real = rows.filter { it.platform == "core" && it.label.isNotBlank() }
    // 分组名就是 Spotlight 的锚点（Web: data-tour="ds-agents"；Android: Modifier.testTag 同名值，lead 裁决 §7.9）
    Text(
        tr(R.string.guide_ds_group), style = MuseType.section,
        modifier = Modifier.testTag(Guide.ANCHOR_DATA_SOURCES).padding(bottom = 8.dp),
    )
    MuseCard(padding = PaddingValues(0.dp)) {
        if (real.isEmpty()) {
            TourPreview.SOURCES.forEachIndexed { i, row ->
                if (i > 0) androidx.compose.material3.HorizontalDivider(color = Muse.divider, thickness = 1.dp)
                // 真实行 + 预制数据：更新时间用导览逐字文案覆盖（「更新于 刚刚」）
                SourceRow(row.dataSource(), onRead = {}, onForget = {}, updatedText = row.updatedText(), locked = true)
            }
        } else {
            real.forEachIndexed { i, row ->
                if (i > 0) androidx.compose.material3.HorizontalDivider(color = Muse.divider, thickness = 1.dp)
                SourceRow(row, onRead = {}, onForget = {}, locked = true)
            }
        }
    }
    Spacer(Modifier.height(16.dp))
}

// ── 第 2/3 步：目标（复用真实 GoalRow + GoalStateLine：状态词与图标都是产品自己的「正在做…」「等你定」） ──
@Composable
private fun GoalsTourStep() {
    // 3 行目标列表就是 Spotlight 的锚点（Web: data-tour="goals-handoff"）
    Column(Modifier.testTag(Guide.ANCHOR_GOALS)) {
        TourPreview.GOALS.forEach { row ->
            // locked：不跳详情、不勾完成、不出箭头；meta 是出处那句（从 X 发现 · project · 月日）
            GoalRow(row.goal(), subs = false, drag = null, onOpen = {}, meta = row.handoffLine(), locked = true, wrapState = true) {}
        }
    }
    Spacer(Modifier.height(8.dp))
}

// ── 第 3/3 步：主要聊天（复用真实 MessageItem / 气泡：预制 1 条用户 + 1 条助手，交互全关） ──
@Composable
private fun ChatTourStep(vm: ChatViewModel) {
    Column(Modifier.fillMaxWidth().testTag(Guide.ANCHOR_CHAT)) {
        MessageItem(
            m = TourPreview.userMsg(), prevSame = false, nextSame = false, highlighted = false, vm = vm,
            onOpenArtifact = {}, onOpenSession = {}, interactive = false,
        )
        MessageItem(
            m = TourPreview.assistantMsg(), prevSame = false, nextSame = false, highlighted = false, vm = vm,
            onOpenArtifact = {}, onOpenSession = {}, interactive = false,
        )
        TourPreview.GOALS.forEach { row ->
            Spacer(Modifier.height(10.dp))
            MuseCard(padding = PaddingValues(12.dp)) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                    FileBadge(row.ext)
                    Column(Modifier.weight(1f)) {
                        val title = tr(row.title)
                        Text(if (row.ready) "$title.${row.ext}" else title, style = MuseType.cardTitle)
                        val status = tr(row.progress)
                        Text(
                            if (row.ready) "${tr(R.string.fc_type_site)} · $status" else status,
                            style = MuseType.caption, color = Muse.textSecondary,
                        )
                    }
                }
            }
        }
    }
    Spacer(Modifier.height(12.dp))
    // 底部可见的真实输入框占位：导览不写任何东西，这里只是照原样显示
    MuseCard(padding = PaddingValues(horizontal = 16.dp, vertical = 14.dp)) {
        Text(tr(R.string.guide_chat_placeholder), style = MuseType.body.copy(color = Muse.textTertiary))
    }
    Spacer(Modifier.height(16.dp))
}
