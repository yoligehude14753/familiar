// 聊天里的手机任务卡（docs/design/phone-card.md，proto/CONTRACT.md「手机任务卡」；与 web lib/phoneCard.ts 同规则）的纯逻辑：
// 解析 Core phone_card.view、同一件事（run_id）只画最新那次 phone.use、哪些选项卡 / 审批卡已经收进卡里（不再单独画）、收着时列哪几步。
// 卡面在 PhoneCard.kt。
package dev.yoli.pam.ui

import dev.yoli.pam.hands.handoverQuestion
import dev.yoli.pam.hands.MainShare
import dev.yoli.pam.tr
import dev.yoli.pam.proto.arr
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import dev.yoli.pam.proto.text
import kotlinx.serialization.json.JsonObject

/** tsMs：Core 记下这一步的时间（和 frame_ts 同一个钟）；steer：聊天里送进任务的一句话，不是手机走的一步 */
data class PhoneStep(val n: Int, val text: String, val tsMs: Long = 0, val steer: Boolean = false)
data class PhoneAhead(val session: String, val goal: String, val doing: String)

/** Core phone_card.view：卡此刻的样子。state：working / choose / approve / hands_on / queued / stopping / done / not_done */
data class PhoneCardInfo(
    val runId: String, val title: String, val app: String? = null, val state: String = "working",
    /** Core 算好的展示字段（M30）：统一状态词 / 是否结束 / 用时 / 要不要画小画面 / 没做成的结局 / 手机走过的步数；端上只照它们选文案，不自己从 state / outcome / held 推 */
    val taskState: String = "running", val ended: Boolean = false, val elapsedMs: Long = 0, val showsScreen: Boolean = true, val outcomeKind: String? = null, val stepsTotal: Int = 0,
    val steps: List<PhoneStep> = emptyList(), val frameTs: Long = 0, val frameW: Int = 0, val frameH: Int = 0, val frameNote: String = "",
    val question: String = "", val options: List<String> = emptyList(), val optionCard: String? = null, val cardOptions: List<String> = emptyList(),
    val reason: String = "", val foreground: Boolean = false, val locked: Boolean = false, val approvalId: String? = null, val label: String = "",
    val position: Int = 0, val ahead: PhoneAhead? = null, val line: String = "",
    val menu: List<CardMenuItem>? = null, // Core 声明的「⋯」菜单（phone 里的 menu）；null = 老 Core
) {
    /** 等用户的几种：副标题用提醒色 */
    val needsYou get() = state == "choose" || state == "approve" || state == "hands_on"
}

object PhoneCards {
    /** 进行中最多先列几步（更早的点「前面还有 N 步」展开）；收着时每步最多 STEP_LINES 行，三步和小画面差不多高。
     *  展开后步骤栏限高 EXPANDED_STEPS_MAX_DP、在卡里滚，卡不再跟着变长。web 同名同值 lib/phoneCard */
    const val STEPS_SHOWN = 3
    const val STEP_LINES = 2
    const val EXPANDED_STEPS_MAX_DP = 144
    /** 问题、要你做什么、结果这几段说明：先最多几行，放不下才出「展开」 */
    const val BLURB_LINES = 3
    /** 看着卡时多久续一次（Core phone_card.WATCH_S = 20 秒） */
    const val WATCH_EVERY_MS = 8_000L

    fun parse(o: JsonObject?): PhoneCardInfo? {
        val id = o?.str("run_id")?.takeIf { it.isNotBlank() } ?: return null
        val a = o.obj("ahead")
        return PhoneCardInfo(
            runId = id, title = o.str("title").orEmpty(), app = o.str("app"), state = o.str("state") ?: "working",
            taskState = o.str("task_state") ?: "running", ended = o.bool("ended") == true, elapsedMs = o.long("elapsed_ms") ?: 0, showsScreen = o.bool("shows_screen") != false,
            outcomeKind = o.str("outcome_kind"), stepsTotal = (o.long("steps_total") ?: 0).toInt(),
            steps = o.objs("steps").mapNotNull { s -> s.str("text")?.takeIf { it.isNotBlank() }?.let { PhoneStep((s.long("n") ?: 0).toInt(), it, s.long("ts_ms") ?: 0, s.str("kind") == "steer") } },
            frameTs = o.long("frame_ts") ?: 0, frameW = (o.long("frame_w") ?: 0).toInt(), frameH = (o.long("frame_h") ?: 0).toInt(), frameNote = o.str("frame_note").orEmpty(),
            question = o.str("question").orEmpty(), options = o.arr("options").map { it.text() }.filter { it.isNotBlank() },
            optionCard = o.str("option_card"), cardOptions = o.arr("card_options").map { it.text() }.filter { it.isNotBlank() },
            reason = o.str("reason").orEmpty(), foreground = o.bool("foreground") == true, locked = o.bool("locked") == true,
            approvalId = o.str("approval_id"), label = o.str("label").orEmpty(), position = (o.long("position") ?: 0).toInt(),
            ahead = a?.str("goal")?.takeIf { it.isNotBlank() }?.let { PhoneAhead(a.str("session").orEmpty(), it, a.str("doing").orEmpty()) },
            line = o.str("line").orEmpty(), menu = CardMenuLogic.parse(o["menu"]),
        )
    }

    fun isPhone(t: ToolCall) = t.name == "phone.use" && t.phone != null

    /** 每件手机任务只画最新那次 phone.use 的卡：run_id → 那次调用的 tool_call_id */
    fun latest(msgs: List<ChatMsg>): Map<String, String> {
        val out = LinkedHashMap<String, String>()
        for (m in msgs) for (t in m.tools) if (isPhone(t)) out[t.phone!!.runId] = t.id
        return out
    }

    /** 这条消息里要画手机卡的那几次调用 */
    fun toolsOf(m: ChatMsg, latest: Map<String, String>): List<ToolCall> = m.tools.filter { isPhone(it) && latest[it.phone!!.runId] == it.id }

    /** 这件事此刻的卡（只看最新那次调用）：run_id → 卡 */
    fun states(msgs: List<ChatMsg>, latest: Map<String, String>): Map<String, PhoneCardInfo> =
        msgs.flatMap { toolsOf(it, latest) }.associate { it.phone!!.runId to it.phone }

    /** 手机任务出的选项卡（排队三按钮 / 问你 / 交给你）：卡上已经有同样的按钮，单独那张不画 */
    fun absorbed(p: Presentation, latest: Map<String, String>): Boolean =
        p.kind == "option" && p.data.obj("phone")?.str("run_id")?.let { it in latest } == true

    /** 去掉收进手机卡里的选项卡 */
    fun strip(m: ChatMsg, latest: Map<String, String>): ChatMsg {
        val text = if (m.source == "phone" && m.presentations.any { it.data.obj("phone")?.str("kind") == "handover" })
            handoverQuestion(m.text) else m.text
        if (text == m.text && m.presentations.none { absorbed(it, latest) }) return m
        return m.copy(text = text, presentations = m.presentations.filterNot { absorbed(it, latest) })
    }

    /** 聊天列表里显示不显示：只有这次 phone.use、没有正文的那步也要显示（画卡） */
    fun shown(m: ChatMsg, latest: Map<String, String>): Boolean = ChatLogic.shown(strip(m, latest)) || toolsOf(m, latest).isNotEmpty()

    /** 手机任务的审批卡嵌在手机卡里：卡正停在「等你批」时、以及已经批过的，不再单独画（卡还没跟上时照常单独画，免得看不到） */
    fun approvalAbsorbed(a: Approval, states: Map<String, PhoneCardInfo>): Boolean {
        val c = states[a.card.phoneRun ?: return false] ?: return false
        return a.status != "pending" || c.state == "approve"
    }

    /** 这件事里他已经定过的：答过的问题（手机任务出的选项卡：问题 to 选了哪个）和批过 / 拒过 / 过期的审批卡（按时间）。
     *  这些卡不单独画、嵌在手机卡里，所以卡进行中和结束后都要留着，点开能看回原文 */
    fun decided(runId: String, approvals: List<Approval>, msgs: List<ChatMsg>): Pair<List<Pair<String, String>>, List<Approval>> {
        val asked = msgs.flatMap { it.presentations }.filter { it.kind == "option" && it.data.obj("phone")?.str("run_id") == runId && !it.selectedText.isNullOrBlank() }
            .map { p ->
                val raw = p.data.str("prompt").orEmpty()
                val prompt = if (p.data.obj("phone")?.str("kind") == "handover") handoverQuestion(raw) else raw
                val picked = p.selectedText!!
                val label = MainShare.optionLabels(p.options).getOrNull(p.options.indexOf(picked))
                prompt to (label?.let { tr(it) } ?: picked)
            }
        return asked to approvals.filter { it.card.phoneRun == runId && it.status != "pending" }.sortedBy { it.createdAt }
    }

    /** 这张手机卡里该嵌哪张审批卡：Core 给了 approval_id 用它，没给按 phone_run 找待批的 */
    fun approvalFor(c: PhoneCardInfo, list: List<Approval>): Approval? {
        if (c.state != "approve") return null
        return c.approvalId?.let { id -> list.firstOrNull { it.id == id } } ?: list.firstOrNull { it.card.phoneRun == c.runId && it.status == "pending" }
    }

    /** 收着时最近 STEPS_SHOWN 步（旧的在上）和藏起来的步数；展开时全部 */
    fun shownSteps(c: PhoneCardInfo, all: Boolean): Pair<List<PhoneStep>, Int> =
        if (all || c.steps.size <= STEPS_SHOWN) c.steps to 0 else c.steps.takeLast(STEPS_SHOWN) to (c.steps.size - STEPS_SHOWN)

    /** 步骤框离底不到这么多 px 算「停在最新一步」：来了新步骤才跟着滚到底，他往上翻过就不拽回去。web 同名 lib/phoneCard STICK_SLACK_PX */
    const val STICK_SLACK_PX = 24
    fun nearBottom(value: Int, maxValue: Int) = maxValue - value <= STICK_SLACK_PX

    /** ScrollState 量出内容高度之前 maxValue 是 Int.MAX_VALUE：那是「还不知道」，不能拿来判断贴没贴底 */
    fun scrollMeasured(maxValue: Int) = maxValue != Int.MAX_VALUE

    /** 小画面和步骤那一块：进行中、等你都放；排队的还没开始、结束后收成一行，都不放 */
    fun showsScreen(c: PhoneCardInfo) = c.showsScreen

    /** 无帧时小画面的比例：本机型 2312DRA50C 的 1080×2400（宽/高）；与 web lib/phoneCard.ts DEVICE_ASPECT 同 */
    const val DEVICE_ASPECT = 1080f / 2400f

    /** 小画面宽高比（宽/高）：有帧照帧自己的尺寸（竖/横都照实），无帧或坏数据用 DEVICE_ASPECT，夹在 [0.3, 2]。卡上画面宽固定、高 = 宽 / 比例，不跟旁边步骤的高度走 */
    fun previewAspect(w: Int, h: Int): Float = if (w <= 0 || h <= 0) DEVICE_ASPECT else (w.toFloat() / h).coerceIn(0.3f, 2f)

    /** 要不要取画面：卡在屏上、App 在前台、任务在手机上走着 */
    fun wantsFrames(c: PhoneCardInfo, visible: Boolean) = visible && showsScreen(c)

    /** 一步报上来和那一步的画面之间差这么一点不算落后 */
    const val FRAME_SLACK_MS = 1_500L
    /** 截图模式的画面是做这一步之前看的那张，下一张要等下一步看屏幕时才有，所以落后一步是常态 */
    const val FRAME_BEHIND_OK = 1

    /** 这一帧之后手机又走了几步；不超过 FRAME_BEHIND_OK 算 0（角上写「实时」），否则写「N 步前」。只按 Core 的时间比，不受本机时钟影响 */
    fun framesBehind(c: PhoneCardInfo, frameTs: Long): Int =
        c.steps.count { !it.steer && it.tsMs > frameTs + FRAME_SLACK_MS }.takeIf { it > FRAME_BEHIND_OK } ?: 0

    /** 手上这帧比 Core 报的最新帧旧这么久还没换上，就不能写「实时」（取图失败 / 断线时 frame_ts 在涨、画面不动） */
    const val FRAME_STALE_MS = 10_000L

    fun frameStale(c: PhoneCardInfo, frameTs: Long): Boolean = frameTs > 0 && c.frameTs - frameTs > FRAME_STALE_MS

    /** 取画面失败后隔多久再取：2 / 4 / 8 秒，三次后放弃（等下一帧的 frame_ts）。以前失败一次就不再取，这一帧之后再没新帧时小画面停在旧图上 */
    fun frameRetryDelayMs(failures: Int): Long? = if (failures in 0..2) 2_000L shl failures else null

    /** 用时拆成 (档, 甲, 乙)：0 = 秒（甲秒），1 = 分秒，2 = 时分 */
    fun elapsed(ms: Long): Triple<Int, Long, Long> {
        val s = (ms / 1000).coerceAtLeast(0)
        if (s < 60) return Triple(0, s, 0)
        val m = s / 60
        return if (m < 60) Triple(1, m, s % 60) else Triple(2, m / 60, m % 60)
    }

    /** 新旧两份卡合并：结束是终态，慢回包（watch 的 RPC 回包比结束事件晚到）不能把已结束的卡翻回「进行中」 */
    fun merge(old: PhoneCardInfo?, new: PhoneCardInfo): PhoneCardInfo = if (old != null && old.ended && !new.ended) old else if (new.menu == null && old?.menu != null) new.copy(menu = old.menu) else new

    /** phone.tasks.watch 回包：换到这件事最新那次 phone.use 上 */
    fun withCard(msgs: List<ChatMsg>, c: PhoneCardInfo): List<ChatMsg> {
        val i = msgs.indexOfLast { m -> m.tools.any { it.phone?.runId == c.runId } }
        if (i < 0) return msgs
        val m = msgs[i]
        val j = m.tools.indexOfLast { it.phone?.runId == c.runId }
        return msgs.toMutableList().also { it[i] = m.copy(tools = m.tools.mapIndexed { k, t -> if (k == j) t.copy(phone = merge(t.phone, c)) else t }) }
    }

    /** phone.tasks.watch 回 not_found = Core 说这件事已经结束（合同：已结束回 not_found）。结束事件只推在线端，端上漏了就只能靠这个知道，要去重拉卡 */
    fun runGone(e: Throwable?): Boolean = e is dev.yoli.pam.net.RpcException && e.remote && e.code == "not_found"

    /** 活动行：手机卡自己说在做什么，phone.use 带着卡时不再出「正在处理」那行 */
    fun activity(m: ChatMsg): ToolCall? = ChatLogic.runningTool(m)?.takeUnless { isPhone(it) }
}

/** 步骤框跟不跟着最新一步。Unknown = 还没量出高度，按跟随算；只有他自己滚（拖动、甩动、无障碍滚动）停在离底较远处才 Detached */
enum class FollowMode { Unknown, Following, Detached }

/** userScrolling：他的滚动正在进行（含拖完后的惯性）。这期间不自动滚，免得和手势抢。
 *  lastValue：上次看到的滚动位置，用来分清「他滚动了」和「只是内容长高了」 */
data class FollowBottomState(val mode: FollowMode = FollowMode.Unknown, val userScrolling: Boolean = false, val lastValue: Int = 0) {
    val follows get() = mode != FollowMode.Detached
}

sealed interface FollowEvent {
    /** 滚动位置或内容高度变了（新步骤进来 = maxValue 变大）；maxValue 可能还是未测量的 Int.MAX_VALUE */
    data class Position(val value: Int, val maxValue: Int) : FollowEvent
    data object UserScrollStart : FollowEvent
    data class UserScrollEnd(val value: Int, val maxValue: Int) : FollowEvent
}

/** 「跟随底部」状态机，与 web 的 useStickToNewest 对应同一套规则；界面接线在 PhoneCard.kt ScrollingSteps */
object FollowBottom {
    fun reduce(state: FollowBottomState, event: FollowEvent): FollowBottomState = when (event) {
        is FollowEvent.Position -> positionChanged(state, event.value, event.maxValue)
        FollowEvent.UserScrollStart -> state.copy(userScrolling = true)
        // 手势里每次位置变化已经定过跟不跟；这里只收尾。手势中内容长高（value 没动）不算他离开底部，跟随的话收尾后补滚到底
        is FollowEvent.UserScrollEnd -> if (!state.userScrolling) state else positionChanged(state, event.value, event.maxValue).copy(userScrolling = false)
    }

    private fun positionChanged(state: FollowBottomState, value: Int, maxValue: Int): FollowBottomState {
        if (!PhoneCards.scrollMeasured(maxValue)) return state.copy(lastValue = value)
        val moved = value != state.lastValue
        val mode = when {
            state.userScrolling && moved -> modeAt(value, maxValue)
            state.mode == FollowMode.Unknown -> FollowMode.Following
            // 不是他滚的（内容变短、自动滚到底）：到了底就重新跟随；离底（内容长高）不会让跟随变成脱离
            state.mode == FollowMode.Detached && PhoneCards.nearBottom(value, maxValue) -> FollowMode.Following
            else -> state.mode
        }
        return state.copy(mode = mode, lastValue = value)
    }

    /** 界面每次观察到 (value, maxValue, 他在不在滚) 时调：把「滚动开始 / 结束」的边沿和位置变化折成事件依次喂进去 */
    fun observe(state: FollowBottomState, value: Int, maxValue: Int, userScrolling: Boolean): FollowBottomState {
        var next = state
        if (userScrolling && !next.userScrolling) next = reduce(next, FollowEvent.UserScrollStart)
        next = reduce(next, FollowEvent.Position(value, maxValue))
        if (!userScrolling && next.userScrolling) next = reduce(next, FollowEvent.UserScrollEnd(value, maxValue))
        return next
    }

    /** 现在该不该自动滚到底：跟随中、高度已知、他没在滚、还没到底 */
    fun wantsAutoScroll(state: FollowBottomState, value: Int, maxValue: Int): Boolean =
        state.follows && !state.userScrolling && PhoneCards.scrollMeasured(maxValue) && value < maxValue

    private fun modeAt(value: Int, maxValue: Int) = if (PhoneCards.nearBottom(value, maxValue)) FollowMode.Following else FollowMode.Detached
}
