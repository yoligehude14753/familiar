// 聊天状态：主聊天 / 旁聊切换，chat.history 载入与往前分页，delta.* 事件流式拼装（工具耗时、presentation 更新），
// 选项卡 chat.option.select、发送失败重发、引用回复（reply_to）、心情（messages.react / message.reaction）、审批、按 session_id+message_id 定位高亮、
// 单条消息删除（messages.delete / message.deleted）。
package dev.yoli.pam.ui

import dev.yoli.pam.net.RpcException
import dev.yoli.pam.net.Uploads
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.add

import dev.yoli.pam.R
import dev.yoli.pam.tr

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import dev.yoli.pam.Graph
import dev.yoli.pam.net.ConnState
import dev.yoli.pam.proto.AgentStatus
import dev.yoli.pam.proto.Frame
import dev.yoli.pam.proto.StreamV2
import dev.yoli.pam.proto.arr
import dev.yoli.pam.proto.SoulTyping
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject

/** 审批卡规范视图（CONTRACT approvals.list card）：kind = send / payment */
fun approvalCardOf(c: JsonObject) = ApprovalCard(
    kind = c.str("kind") ?: "send", channel = c.str("channel") ?: "message", recipient = c.str("recipient") ?: "",
    recipientDisplay = c.str("recipient_display") ?: "", subject = c.str("subject") ?: "", body = c.str("body") ?: "",
    editedBody = c.str("edited_body"), attachments = c.objs("attachments").mapNotNull { it.str("name") },
    editable = c.bool("editable") == true, merchant = c.str("merchant") ?: "", domain = c.str("domain") ?: "",
    amountMinor = c.long("amount_minor"), currency = c.str("currency") ?: "", amount = c.str("amount")?.toDoubleOrNull(),
    items = c.arr("items").mapNotNull { (it as? kotlinx.serialization.json.JsonPrimitive)?.content }, screenshotUrl = c.str("screenshot_url"), url = c.str("url").orEmpty(),
    headline = c.str("headline") ?: "", category = c.str("category") ?: "",
    intent = c.str("intent") ?: "", fields = c.objs("fields").map { (it.str("label") ?: "") to (it.str("value") ?: "") },
    parties = c.objs("parties").map { (it.str("label") ?: "") to (it.str("value") ?: "") }.filter { it.second.isNotBlank() },
    amountMissing = c.bool("amount_missing") == true, phoneRisk = c.str("phone_risk"),
    lines = c.objs("lines").map(PayLines::parse), linesEditable = c.bool("lines_editable") == true, pageTotalMinor = c.long("page_total_minor"),
    stage = c.str("stage")?.takeIf { it in PayStage.STAGES }, itemsPartial = c.bool("items_partial") == true,
    rows = PayCardView.rowsOf(c), reviewOn = PayCardView.reviewOnOf(c),
    raw = c.takeIf { c.str("kind") == "workflow" || c.str("kind") == "module" },
    phoneRun = c.str("phone_run"),
    command = c.str("command").orEmpty(), cwd = c.str("cwd").orEmpty(), deviceId = c.str("device_id").orEmpty(),
    deviceDisplay = c.str("device_display").orEmpty(), dangerClasses = DangerCard.classesOf(c),
    rule = RuleCard.of(c),
)

/** approvals.list / approval.* 事件 / workflows.run_detail 里的一项（sentinel.view）；自动放行的审计项不出卡 */
fun approvalOf(p: JsonObject): Approval? {
    val c = p.obj("card") ?: return null
    if (p.bool("auto") == true) return null
    val card = approvalCardOf(c)
    val src = p.obj("source")
    return Approval(
        p.str("approval_id") ?: return null, card, p.str("status") ?: "pending", p.str("decision"), p.bool("edited") == true,
        src?.str("kind") ?: "chat", src?.str("title") ?: "", p.str("session_id"), p.str("message_id"), p.long("created_at") ?: 0L,
        options = p.objs("options").mapNotNull { o -> o.str("label")?.trim()?.takeIf { it.isNotEmpty() }?.let { l -> ApprovalOpt(o.str("id") ?: return@let null, o.str("decision") ?: return@let null, l, o.str("scope"), o.str("value")) } },
        granted = p.obj("granted")?.let { Granted(it.str("effect") ?: "allow", it.str("scope") ?: "", it.str("value") ?: "",
            it.arr("labels").mapNotNull { l -> (l as? kotlinx.serialization.json.JsonPrimitive)?.content?.takeIf { s -> s.isNotBlank() } }, it.str("text")) },
        decidedWhere = p.str("decided_where")?.takeIf { it.isNotBlank() },
        outcomeState = p.obj("outcome")?.str("state"), outcomeLabel = p.obj("outcome")?.str("label")?.takeIf { it.isNotBlank() },
        stopReason = p.str("stop_reason")?.takeIf { it.isNotBlank() },
        via = c.obj("via")?.let { (it.str("kind") ?: "subagent") to (it.str("title") ?: "") },
        later = p.bool("later") == true, laterLabel = p.str("later_label")?.takeIf { it.isNotBlank() },
        menu = CardMenuLogic.parse(p["menu"]),
    )
}

data class ApprovalCard(
    val kind: String, val channel: String = "message", val recipient: String = "", val recipientDisplay: String = "", val subject: String = "",
    val body: String = "", val editedBody: String? = null, val attachments: List<String> = emptyList(), val editable: Boolean = false,
    val merchant: String = "", val domain: String = "", val url: String = "", val amountMinor: Long? = null, val currency: String = "", val amount: Double? = null,
    val items: List<String> = emptyList(), val screenshotUrl: String? = null,
    val headline: String = "", val category: String = "", // Core 写好的标题和类别（定时任务确认卡）：有就照用
    val intent: String = "", val fields: List<Pair<String, String>> = emptyList(), // 浏览器提交（channel=web）：要做的事、要提交的每一项；手机付款卡：店铺、数量、收货
    val parties: List<Pair<String, String>> = emptyList(), // 收件人之外也会收到的：抄送、密送、回复的哪条通知（Core sentinel._parties），紧跟收件人列
    val amountMissing: Boolean = false, // 手机付款卡没从屏幕上读到实付金额（bugs-0.3.9.3 A13）：卡上明说，让用户在手机上核对
    val phoneRisk: String? = null, // 手机 App 里的按钮卡（channel=app）：outbound = 发送，destructive = 删除
    // 手机付款卡逐样商品行：lines_editable 时可去掉、改件数，批准带 keep；没有 lines 的付款卡照旧画
    val lines: List<PayLine> = emptyList(), val linesEditable: Boolean = false, val pageTotalMinor: Long? = null,
    // 手机付款卡这一下实际做什么：review 进结算页核对 / order 下单 / pay 付款；null = 网页结账 / 老 Core。itemsPartial：商品只读到这些
    val stage: String? = null, val itemsPartial: Boolean = false,
    // 付款卡要显示的每一行（Core pay_card.py 拼好，两端照排）；null = 老 Core 没给。reviewOn：顶上提示在手机上（phone）还是商户页面（site）核对
    val rows: List<PayRow>? = null, val reviewOn: String? = null,
    val raw: JsonObject? = null, // kind=workflow（工作流审批卡）：原样留给 WorkflowApprovalView 读名字、阶段、预计 agent 数；kind=module：助理替你开关功能的确认卡（ModuleAskCardView）
    val phoneRun: String? = null, // 手机任务等批的那张（phone_use 出卡时带 phone_run）：嵌在那件事的手机卡里画（PhoneCards.approvalAbsorbed）
    // kind=danger（危险命令，T-041）：要跑的完整命令、目录、哪台设备（device_id 空 = 服务器工作区），命中的类
    val command: String = "", val cwd: String = "", val deviceId: String = "", val deviceDisplay: String = "",
    val dangerClasses: List<DangerClass> = emptyList(),
    // card.rule（「以后……不用问 / 都不做」的规则确认卡，Core sentinel.propose_rule）：有它就按规则卡画，不按发送 / 危险命令卡画
    val rule: RuleAsk? = null,
) { val who get() = recipientDisplay.ifBlank { recipient } }

/** 待批卡上的一个选项：id（allow_once / deny / allow_session / allow_always:<scope> …）、decision（交给 approval.decide）、label（模型写的文字）、scope / value（放权范围） */
data class ApprovalOpt(val id: String, val decision: String, val label: String, val scope: String? = null, val value: String? = null)

data class Approval(
    val id: String, val card: ApprovalCard, val status: String, val decision: String?, val edited: Boolean,
    val sourceKind: String, val sourceTitle: String, val sessionId: String?, val messageId: String?, val createdAt: Long,
    /** 待批卡上的选项（Core 的 options[]）：文字只来自模型，没给文字的 Core 不下发；端上只显示这里的 label */
    val options: List<ApprovalOpt> = emptyList(),
    /** allow_always / deny_always 之后实际记下的范围 */
    val granted: Granted? = null,
    /** 已决定的卡上那一句（「在 Mac 上批准」「自动批准，没有问你」）：Core 按 decided_by 拼好，过期、老 Core 没有 */
    val decidedWhere: String? = null,
    /** 批准后的结果或没批就作废（Core 拼好 label，T-184）：state = sent / paid / unsent / unpaid / failed / unknown / voided；老 Core 没有 */
    val outcomeState: String? = null, val outcomeLabel: String? = null,
    /** 关掉功能时作废的卡：Core 写好的原因（「因功能关闭停止」），卡上代替「已过期」 */
    val stopReason: String? = null,
    /** 子任务 / 工作流步骤在等这张卡（card.via，Core sentinel.shown_in）：kind（subagent / workflow）to 标题；卡本身就出在发起它的对话里 */
    val via: Pair<String, String>? = null,
    /** 定时任务到点时你不在、等了一阵没人批的卡：仍是待批，之后批准会接着做；laterLabel 是 Core 拼好的那一句；「不用了」= approval.decide{decision: dismiss} */
    val later: Boolean = false, val laterLabel: String? = null,
    /** Core 声明的「⋯」菜单（approvals.list / approval.* 的 menu）；null = 老 Core，回退到「已结束才能删」 */
    val menu: List<CardMenuItem>? = null,
)
/** allow_always / deny_always 记下的范围；labels：危险命令的类（scope=danger_class）记下的类名；text：「以后…」那一句；都是 Core 拼好的 */
data class Granted(val effect: String, val scope: String, val value: String, val labels: List<String> = emptyList(), val text: String? = null)
/** sessions.list 一项（sessions-rpc）：unread = unread_count；列表顺序以 Core 为准（主聊天、置顶、最近更新） */
data class SessionInfo(val id: String, val title: String, val kind: String, val updatedAt: String?, val unread: Int = 0, val pinned: Boolean = false, val archived: Boolean = false,
    val isPrimary: Boolean = false, val forkedFrom: ForkedFrom? = null)
/** 分叉来源（sidechat S-13）：main = 来源是主聊天 */
data class ForkedFrom(val sessionId: String, val title: String, val main: Boolean)

enum class SessionTail { Done, More, Loading, Retry }

/** 已归档的旁聊页的数据：null = 加载中 */
data class ArchivedState(
    val list: List<SessionInfo>? = null, val failed: Boolean = false,
    val tail: SessionTail = SessionTail.Done, val retentionDays: Int? = null,
)
data class Quote(val messageId: String, val role: String, val text: String, val presentationId: String? = null) // presentationId：回复的是这条消息上的一张卡（F27）

data class ChatState(
    val sessionId: String? = null,     // null = 主聊天（尚未解析出 id）或尚未发送的新旁聊
    val isMain: Boolean = true,
    val title: String = dev.yoli.pam.IdentityCache.DEFAULT_NAME,
    val messages: List<ChatMsg> = emptyList(),
    val turnActive: Boolean = false,
    val turn: TurnInfo? = null, // 这一轮此刻在做什么（turn.status / agent.status.turn），状态行显示它的 text；空闲为 null
    val approvals: List<Approval> = emptyList(),
    val sessions: List<SessionInfo> = emptyList(),
    val sessionsLoaded: Boolean = false, // sessions.list 拉到过一次；抽屉没拉到前不显示「还没有旁聊」（同 web Sidebar）
    val sessionTail: SessionTail = SessionTail.Done,
    val loading: Boolean = false,
    val loaded: Boolean = false, // 这个会话的历史拉到过一次：装完首屏只在拉到且为空时画，不在历史回来前闪一下
    val loadingOlder: Boolean = false,
    val hasMore: Boolean = false,
    val highlightId: String? = null,
    val focusApprovalId: String? = null, // 点审批通知进来：这张审批卡滚到可见并高亮（PU-27）
    val quote: Quote? = null,
    val flashId: String? = null, // 点引用条跳回：闪 2 秒（RU-Q4）
    val error: String? = null,
    val archived: Boolean = false, // 当前旁聊已归档：输入框上方提示，发消息会恢复（sessions-rpc）
    val forkedFrom: ForkedFrom? = null, // 分叉旁聊：复制来的消息后面画分隔行（sidechat S-13）
    // 清空对话（chat.clear）：clearSupported = Core 的 chat.history 带 cleared_at 键（旧 Core 不带，不显示入口）；clearedAt 分界点毫秒；
    // wide = 正在看清空前的消息（搜索 / 通知点进来往回翻），这时按 cleared:true 取历史
    val clearSupported: Boolean = false, val clearedAt: Long? = null, val clearId: String? = null, val wide: Boolean = false,
    val undoUntil: Long = 0L, // 这次清空能撤销到本机时钟的哪一刻（Core 给剩余毫秒 undo_left_ms，收到时加本机现在）
    val loadFailed: Boolean = false, // 历史没加载出来：列表顶部「没加载出来 · 重试」（chat-messages E28），不显示原始报错
    val loadFailCode: String? = null, // 没加载出来时请求的错误码（timeout / disconnected / offline…）：整页提示据它和当前连接状态给原因（ChatLogic.loadFailReason），不上屏
    val prefill: String? = null,       // 新旁聊输入框的预填（目标页「创建目标」/「追踪」+），Composer 取走后清空，不发送
    // A:chat-status：Core 的会话工作状态（agent.status）、后台件数；停止乐观收起 / 失败；本次会话内的「已停止」「步数上限」说明
    val activity: String = "idle",
    val background: Int = 0,
    val stopping: Boolean = false,
    val stopFailed: Boolean = false,
    val compacting: Boolean = false, // delta.compaction_started 到 done 之间：三点换成「正在整理较早的对话…」
    val note: StatusNote? = null,
    // 多 Bot 与群聊（collab §3.7）：kind = chat（主聊天 / 旁聊）| group（群会话，聊天页按群打开）| bot（某个 Bot 的单聊）
    val kind: String = "chat",
    val groupId: String? = null,
    val brief: Brief? = null, // 任务理解（docs/design/intent.md）：输入框上方那条「正在按这个理解做…」；只在这件事还在做时有，回合结束 Core 推 null
    val briefSending: Boolean = false,
    val queue: List<QueuedMsg> = emptyList(), // 排队列表（T-019）：回复进行中发的话，轮到前在输入框上方；不在 messages 里
    val editUnavailable: Boolean = false,
    val editSaving: Boolean = false,
    val editing: QueuedMsg? = null, // 正在编辑的排队消息：它的字和附件在输入框里，本地草稿不暂停 Core 处理
    /** 页面实例代次：每次切换会话/新建草稿递增；两个尚未解析 id 的新旁聊不能只靠 (isMain=false, sid=null) 视为同一页。 */
    val pageEpoch: Long = 0L,
) {
    val isGroup get() = kind == "group"

    /** 状态行与三点用：Core 的状态为准；发出后、首个状态到达前用本地 turnActive 兜底 */
    val busy: String get() = when {
        stopping -> "idle"
        activity != "idle" -> activity
        turnActive -> "working"
        else -> "idle"
    }
}

/** kind = stopped（一轮没写出文字就停下，挂在用户消息 after 下面）| max_steps（挂在最后一条助手消息下面） */
data class StatusNote(val kind: String, val after: String, val reason: String? = null, val detail: String? = null, val paidAsk: PaidAsk? = null)

private val QUIET_ORIGINS = setOf("proactive", "proactive_work", "handoff", "schedule", "subagent", "workflow", "todo")

class ChatViewModel(private val g: Graph) : ViewModel() {
    private val _s = MutableStateFlow(ChatState())
    val state: StateFlow<ChatState> = _s
    private val _inspirations = MutableStateFlow<Map<String, Pair<String, String>>>(emptyMap())
    val inspirations: StateFlow<Map<String, Pair<String, String>>> = _inspirations
    fun chooseInspiration(id: String, name: String) { _inspirations.value = _inspirations.value + (soulKey(_s.value).orEmpty() to (id to name)) }
    fun clearInspiration() { _inspirations.value = _inspirations.value - soulKey(_s.value).orEmpty() }
    private var mainSessionId: String? = null
    private var localSeq = 0
    private val _toast = MutableSharedFlow<String>(extraBufferCapacity = 4)
    /** 心情失败、跳转失败等一次性提示（ChatScreen 用 Snackbar 显示） */
    val toast: SharedFlow<String> = _toast
    // soul.typing：用户敲字时形象切到 listening（B:soul-engine）。新旁聊还没有会话 id 时不发
    private var typingSid: String? = null
    private val soulTyping = SoulTyping({ g.client.typingPingMs }) { on ->
        val sid = typingSid
        viewModelScope.launch { runCatching { g.client.request("soul.typing", jsonOf("typing" to on, "session_id" to sid), timeoutMs = 5_000, waitConnectedMs = 0) } }
    }

    /** 形象本地 listening 的槽键：主聊天 null，旁聊会话 id，新旁聊草稿页 DRAFT_KEY（顶部形象在草稿页读这个槽，和 web 的 DRAFT 一致） */
    private fun soulKey(s: ChatState) = if (s.isMain) null else s.sessionId ?: DRAFT_KEY

    fun typing(text: String) {
        val s = _s.value
        if (text.isBlank()) typingStop() else dev.yoli.pam.ui.soul.SoulStore.localTyping(soulKey(s), true) // 形象本地先切 listening（B:soul-avatar E6）
        if (!s.isMain && s.sessionId == null) return // 草稿页还没有会话 id：只切本地形象，不发给 Core
        typingSid = s.sessionId ?: mainSessionId
        soulTyping.input(text)
    }

    /** 发送、切会话、失焦、清空：本地 listening 和 Core 一起释放（和 web Composer 的 typing.stop() 一致） */
    fun typingStop() {
        val s = _s.value
        dev.yoli.pam.ui.soul.SoulStore.localTyping(soulKey(s), false)
        soulTyping.stop()
    }

    override fun onCleared() { soulTyping.stop() }

    // 超时兜底（TurnMachine）用的时刻：init 里就会启动 watchdog 和收集事件，要在 init 之前声明
    /** 这个会话最近一次信号（事件 / 状态变化 / 重连快照 / 本端发出）的时刻 */
    @Volatile private var signalAt = System.currentTimeMillis()
    private var lastVerifyAt = 0L

    // 心情排队要在 init 之前声明：init 里收集连接状态会立刻执行，已连上时就会读这两个字段
    private class Pending(var want: String?, var before: List<Reaction>, var inflight: Boolean = false)
    private val reactPending = HashMap<String, Pending>()
    private val reactQueued = LinkedHashSet<String>()
    /** 删过的消息 id（本端或别的端，msg-delete）：发送 / 重发时不再引用它们（同 web） */
    private var streamEpoch: String? = null
    private val streamV2 = StreamV2()
    private val streamTerminal = mutableSetOf<String>()

    private val deletedIds: MutableSet<String> = java.util.concurrent.ConcurrentHashMap.newKeySet()

    init {
        g.app.deleteSharedPreferences("chat_feedback") // 旧版本地赞踩（RU-M2）：一次性清掉，可重复执行
        restoreCached()
        viewModelScope.launch {
            var lastGeneration = 0L
            // 每个正式连接只恢复一次：只处理非零、仍属于当前正式连接的 generation（generationFlow 在 readyConnection 之后发布）。
            g.client.generationFlow.collect { gen ->
                if (gen == 0L || gen == lastGeneration) return@collect
                if (g.client.generationFlow.value != gen || g.client.connectionGeneration != gen) return@collect
                lastGeneration = gen
                if (g.client.hasStatus) {
                    // 重连：hello_ok.status 是整体快照，本地「回复中」以它为准（错过的 turn_done 不再让状态挂着）
                    val sid = _s.value.sessionId ?: mainSessionId ?: if (_s.value.isMain) "main" else null
                    val a = sid?.let { g.client.status.value[it] }
                    _s.update { s -> TurnMachine.reconnect(s, a) }
                    signalAt = System.currentTimeMillis()
                }
                if (streamEpoch != g.client.streamEpoch) {
                    streamV2.clear(); streamTerminal.clear()
                    streamEpoch = g.client.streamEpoch
                }
                streamV2.reconnect()
                refreshAll(gen); reactQueued.toList().also { reactQueued.clear() }.forEach(::flushReact)
                // 快捷心情托盘与 features.reactions 按 Core 下发（core.status），拿不到时保持兜底
                viewModelScope.launch { runCatching { g.client.request("core.status", timeoutMs = 8_000) }.getOrNull()?.let(Reactions::applyStatus) }
            }
        }
        viewModelScope.launch { g.client.events.collect(::onEvent) }
        startWatchdog()
        // 工作状态：hello_ok 快照与 agent.status 增量都落在 client.status；只跟当前会话那一项
        viewModelScope.launch {
            g.client.status.collect { all ->
                val sid = _s.value.sessionId ?: mainSessionId ?: if (_s.value.isMain) "main" else null
                val a = sid?.let { all[it] ?: if (_s.value.isMain) all["main"] else null }
                if (!g.client.hasStatus) return@collect
                applyStatus(a?.activity ?: "idle", a?.background ?: 0, TurnInfo.of(a?.turn))
            }
        }
    }

    private fun applyStatus(activity: String, background: Int, turn: TurnInfo? = null) {
        signalAt = System.currentTimeMillis()
        _s.update { TurnMachine.applyStatus(it, activity, background, turn) }
    }

    // ---------- 超时兜底（A:chat-status）：忙着却久没有这个会话的任何信号，就向 Core 核对并收口 ----------
    private fun startWatchdog() {
        viewModelScope.launch {
            // 忙的边沿：从空闲变忙那一刻也算一次信号，从那时起算静默
            launch { _s.map { it.busy != "idle" }.distinctUntilChanged().collect { if (it) signalAt = System.currentTimeMillis() } }
            while (true) {
                kotlinx.coroutines.delay(5_000)
                val now = System.currentTimeMillis()
                if (!TurnMachine.verifyDue(_s.value, g.client.state.value is ConnState.Connected, now, signalAt, lastVerifyAt)) continue
                lastVerifyAt = now
                verifyWithCore()
            }
        }
    }

    /** 拿 sessions.list 里这个会话的 status 核对（旧 Core 也有这个字段，不需要新接口）；Core 说空闲就把本地忙收掉，并让别的页的顶栏（client.status）跟着改。 */
    private suspend fun verifyWithCore() {
        val s0 = _s.value
        val sid = s0.sessionId ?: mainSessionId ?: if (s0.isMain) "main" else return
        val r = runCatching { g.client.request("sessions.list", timeoutMs = 8_000, waitConnectedMs = 0) }.getOrNull() ?: return
        val row = r.objs("sessions").firstOrNull { it.str("session_id") == sid || (s0.isMain && (it.bool("is_primary") == true || it.str("kind") == "main")) } ?: return
        val activity = row.str("status") ?: return
        val bg = row.long("background")?.toInt() ?: 0
        if (!ChatLogic.samePageOrigin(_s.value, s0.isMain, s0.sessionId, s0.pageEpoch)) return // 核对期间换了页，旧页的 idle 不清新页
        g.client.noteStatus(AgentStatus(row.str("session_id") ?: sid, activity, bg))
        val before = _s.value
        _s.update { ChatLogic.applyVerifiedForPage(it, s0.isMain, s0.sessionId, s0.pageEpoch, activity, bg) }
        if (before.busy != "idle" && _s.value.busy == "idle") // 本地收口了：以 Core 的历史为准补齐（答案、卡片）
            loadHistory(originPageEpoch = s0.pageEpoch, originIsMain = s0.isMain, originSessionId = s0.sessionId)
    }

    /** 连上 / 重连后拉三样：会话列表、当前会话历史、待批准卡。三个互不依赖，同时发——以前一个等一个，
     *  慢线路上（一个来回几秒）首屏要等三个来回，聊天页一直是灰骨架（2026-11-16 V3/V7 录屏）。
     *  历史请求不再等 sessions.list 先把主会话 id 填上（落地时按「还在不在这个会话」核对，主聊天 null 和填上 id 视为同一个） */
    fun refreshAll(generation: Long = g.client.connectionGeneration) {
        viewModelScope.launch { reloadLists() }
        viewModelScope.launch { loadHistory(expectedConnectionGeneration = generation) }
        viewModelScope.launch { loadApprovals() }
        viewModelScope.launch { ReplyPrefs.load(g.client) }
    }

    /** 先画上次的主聊天（net/ViewCache.kt）：冷启动时不必等连接握手和历史回来才有内容；回来以后 loadHistory 照常合并刷新。
     *  只在这一页还是空的主聊天、历史还没拉到时才放，已经有内容（或切走了）就不动 */
    private fun restoreCached() {
        viewModelScope.launch(Dispatchers.Default) {
            val cached = g.viewCache.get(dev.yoli.pam.net.ViewCache.CHAT_MAIN)
                ?.let { runCatching { kotlinx.serialization.json.Json.parseToJsonElement(it) as? JsonObject }.getOrNull() } ?: return@launch
            val msgs = ChatLogic.restorable(parseMsgs(cached))
            if (msgs.isEmpty()) return@launch
            _s.update { st -> if (ChatLogic.canRestore(st.isMain, st.loaded, st.messages.isEmpty())) st.copy(messages = msgs, hasMore = msgs.size >= PAGE) else st }
        }
    }

    private fun parseSessions(r: JsonObject) = r.objs("sessions").map {
        SessionInfo(
            it.str("session_id") ?: "", it.str("title") ?: "", it.str("kind") ?: "", it.str("updated_at"),
            unread = it.long("unread_count")?.toInt() ?: 0,
            pinned = it.bool("pinned") == true, archived = it.bool("archived") == true,
            isPrimary = it.bool("is_primary") == true || it.str("kind") == "main",
            forkedFrom = it.obj("forked_from")?.let { f -> ForkedFrom(f.str("session_id") ?: "", f.str("title") ?: "", f.bool("main") == true) },
        )
    }

    private fun parseSession(it: JsonObject) = parseSessions(jsonOf("sessions" to buildJsonArray { add(it) })).first()

    // sessions.list 仅支持 limit。触底时扩大范围，刷新时保留已展开的长度，顺序以 Core 为准。
    private suspend fun loadSessions(archived: Boolean = false, more: Boolean = false) {
        val previous = if (archived) _archived.value.list.orEmpty() else _s.value.sessions
        val tail = if (archived) _archived.value.tail else _s.value.sessionTail
        if (more && tail != SessionTail.More && tail != SessionTail.Retry) return
        if (more || (!archived && !_s.value.sessionsLoaded)) {
            if (archived) _archived.update { it.copy(tail = SessionTail.Loading) }
            else _s.update { it.copy(sessionTail = SessionTail.Loading) }
        }
        val limit = maxOf(SESSION_BATCH, previous.size + if (more) SESSION_BATCH else 0)
        val response = runCatching { g.client.request("sessions.list", jsonOf("archived" to archived, "limit" to limit)) }
            .onFailure { if (it is kotlinx.coroutines.CancellationException) throw it }.getOrNull()
        val list = response?.let(::parseSessions)
        // 刷新和翻页可能同时返回，已加载下一批时丢弃旧范围的结果。
        val current = if (archived) _archived.value.list.orEmpty() else _s.value.sessions
        if (current.size > limit) return
        if (response == null || list == null || (more && response.bool("truncated") == true && list.size <= previous.size)) {
            if (archived) _archived.update { it.copy(failed = it.list == null, tail = SessionTail.Retry) }
            else _s.update { it.copy(sessionTail = SessionTail.Retry) }
            return
        }
        val next = if (response.bool("truncated") == true) SessionTail.More else SessionTail.Done
        if (archived) {
            _archived.value = ArchivedState(list.filter { !it.isPrimary }, tail = next,
                retentionDays = response.long("personal_retention_days")?.toInt()?.takeIf { it > 0 })
        } else {
            list.firstOrNull { it.isPrimary }?.let { mainSessionId = it.id; dev.yoli.pam.ui.soul.SoulStore.setMainId(it.id) }
            _s.update { s ->
                s.copy(sessions = list, sessionsLoaded = true, sessionTail = next, sessionId = if (s.isMain) (mainSessionId ?: s.sessionId) else s.sessionId)
            }
        }
    }

    fun loadMoreSessions() { viewModelScope.launch { loadSessions(more = true) } }
    fun loadMoreArchived() { viewModelScope.launch { loadSessions(archived = true, more = true) } }

    // ---------- 会话管理（sessions-rpc A-03/A-04/A-05） ----------
    private val _archived = MutableStateFlow(ArchivedState())
    val archived: StateFlow<ArchivedState> = _archived
    private var archivedOpen = false
    private val _notice = MutableSharedFlow<Int>(extraBufferCapacity = 4)
    /** 一次性提示（字符串资源 id），MainScaffold 用 Snackbar 显示 */
    val notice: SharedFlow<Int> = _notice
    private var reloadJob: Job? = null

    fun openArchived() { archivedOpen = true; viewModelScope.launch { loadArchived() } }
    fun closeArchived() { archivedOpen = false }

    suspend fun loadArchived() {
        if (_archived.value.failed) _archived.update { ArchivedState() }
        loadSessions(archived = true)
    }

    /** 本端正在删除的会话：落点与提示由 SessionActions.delete 在成功后处理 */
    val deletingHere = mutableSetOf<String>()

    /** 管理操作；成功返回 true，失败返回 false（界面显示通用失败文案，不显示 Core 原始错误） */
    suspend fun manage(method: String, id: String, extra: Map<String, Any?> = emptyMap()): Boolean =
        manageResult(method, id, extra) != null

    /** 同 manage，带回 Core 的回包（session.archive 要看 needs_confirm）；失败为 null */
    suspend fun manageResult(method: String, id: String, extra: Map<String, Any?> = emptyMap()): JsonObject? =
        runCatching { g.client.request(method, jsonOf("session_id" to id, *extra.map { it.key to it.value }.toTypedArray())) }.getOrNull()

    /** 打开会话、停在底部且 App 在前台时调（W-06/A-06 最小版，sidechat S-21 合并后以它为准）。
     *  P1-c：3 步导览挂着时**不许写**——底下的真实会话被遮住，用户什么都没看到；先记一笔，导览收工后补（见 TourActive）。 */
    fun markSeen() {
        val sid = _s.value.sessionId ?: (if (_s.value.isMain) mainSessionId else null) ?: return
        if (TourActive.on.value) { TourActive.pendingSeen = true; return }
        viewModelScope.launch { runCatching { g.client.request("chat.mark_seen", jsonOf("session_id" to sid), timeoutMs = 10_000, waitConnectedMs = 0) } }
    }

    private fun onSessionsUpdated(p: JsonObject) {
        val sid = p.str("session_id")
        if (p.str("change") == "deleted" && sid != null && sid !in deletingHere && !_s.value.isMain && _s.value.sessionId == sid) {
            openMain(); _notice.tryEmit(R.string.sr_deleted_here)
        }
        if (sid != null && !_s.value.isMain && _s.value.kind == "chat" && _s.value.sessionId == sid && p.str("change") != "deleted") viewModelScope.launch { loadMe(sid) }
        // 混合执行同步了云端写的整条消息：不发消息事件，以历史为准重拉
        if (p.str("change") == "synced" && sid != null && _s.value.sessionId == sid) viewModelScope.launch { loadHistory() }
        reloadJob?.cancel()
        reloadJob = viewModelScope.launch { // 300ms 内合并一次
            kotlinx.coroutines.delay(300)
            reloadLists()
        }
    }

    /** 会话列表要重拉时的唯一入口（重连 refreshAll 和 sessions.updated 都走这里）：归档页开着就一起拉，
     *  断线期间丢了的事件不会让归档页停在旧数据上（r2 S28-F2） */
    private suspend fun reloadLists() {
        loadSessions()
        if (archivedOpen) loadArchived()
    }

    private fun parseMsgs(r: JsonObject): List<ChatMsg> =
        r.objs("messages").filter { (it.str("role") ?: "") in setOf("user", "assistant") }.map { m ->
            ChatMsg(
                id = m.str("message_id") ?: "h${localSeq++}",
                role = m.str("role") ?: "assistant",
                text = m.str("text") ?: "",
                tools = m.objs("tools").mapIndexed { i, t ->
                    ToolCall(t.str("tool_call_id") ?: "h${i}_${localSeq++}", t.str("name") ?: "tool", t.str("status") ?: "ok", t.str("summary") ?: "", ChatLogic.argsText(t["args"]),
                        web = WebStepLogic.parse(t.obj("web")), phone = PhoneCards.parse(t.obj("phone")), label = t.str("label"), step = t.long("step")?.toInt())
                },
                presentations = m.objs("presentations").map { ChatLogic.parsePresentation(it, "p${localSeq++}") },
                reasoning = ChatTrace.parseThoughts(m),
                taskId = m.str("task_id"),
                taskTitle = m.str("task_title"),
                label = ChatLogic.parseLabel(m),
                runId = m.str("run_id"),
                createdAt = m.str("created_at"),
                reactions = Reactions.parse(m).orEmpty(),
                quote = Reactions.parseQuote(m),
                forked = m.bool("forked") == true,
                steer = SteerLogic.parse(m.obj("steer")),
                attachments = parseAtts(m),
                status = m.str("status"),
                source = m.str("source"),
                streaming = m.bool("streaming") == true,
                botId = m.str("bot_id") ?: m.obj("meta")?.str("bot_id"),
                modelSource = ModelSourceLogic.parseSource(m.obj("model_source")),
                paidAsk = ModelSourceLogic.parseAsk(m.obj("paid_ask")),
                turnError = ModelSourceLogic.parseTurnError(m.obj("turn_error")),
                sourceFix = SourceFix.parse(m.obj("source_fix")),
                comm = CommState.parse(m),
                cleared = m.bool("cleared") == true,
                kept = m.bool("kept") == true,
            )
        }

    /** 停止时乐观收起、chat.cancel 还没回的消息 id（+ "turn:" 表示这一轮）；期间 message_done / turn_done 到了就移除，失败时不再还原 */
    private val stopMarked = HashSet<String>()
    /** 页面内异步请求代次：新定位 / 新分页 / 新停止 / 新重试后，旧回包不得再落地。 */
    private var locateSeq = 0L
    private var loadOlderSeq = 0L
    private var historyRequestSeq = 0L
    private var stopRequestSeq = 0L
    private var retryRequestSeq = 0L

    /** 一次历史读取的固定归属：发起页、规范化 sessionId（主聊为 null）、正式连接代次、普通历史请求序号与可选 locate 序号。 */
    private data class HistoryOwnership(
        val pageEpoch: Long,
        val isMain: Boolean,
        val sid: String?,
        val connectionGeneration: Long,
        val requestSeq: Long,
        val locateRequest: Long?,
    )
    private fun historyStill(owner: HistoryOwnership, st: ChatState = _s.value): Boolean =
        ChatLogic.historyStillOn(st, owner.isMain, owner.sid, owner.pageEpoch) &&
            owner.connectionGeneration == g.client.connectionGeneration &&
            owner.requestSeq == historyRequestSeq &&
            (owner.locateRequest == null || owner.locateRequest == locateSeq)

    /** 历史里进行中的消息没有正文（正文只走 stream.frame / stream.snapshot）：用本地临时流已接到的通道内容 */
    private fun withLive(current: List<ChatMsg>, msgs: List<ChatMsg>): List<ChatMsg> = msgs.map { keepTrace(current, it) }.map { h ->
        if (!h.streaming) return@map h
        val channels = streamV2.channels(h.id)
        if (channels.isEmpty()) h else h.copy(text = channels["text"]?.text.orEmpty())
    }

    /** 重拉历史时本地实时接到的思考、步骤的 label / step 不丢：快照里没有或更短的用本地的（同 web） */
    private fun keepTrace(current: List<ChatMsg>, h: ChatMsg): ChatMsg {
        val l = current.firstOrNull { it.id == h.id } ?: return h
        val rs = if (l.reasoning.isEmpty()) h.reasoning else l.reasoning.map { lr ->
            val hr = h.reasoning.firstOrNull { it.id == lr.id } ?: return@map lr
            if (hr.text.length >= lr.text.length) hr.copy(startedMs = hr.startedMs ?: lr.startedMs, endedMs = hr.endedMs ?: lr.endedMs) else lr.copy(endedMs = lr.endedMs ?: hr.endedMs)
        } + h.reasoning.filter { hr -> l.reasoning.none { it.id == hr.id } }
        val tools = h.tools.map { t -> l.tools.firstOrNull { it.id == t.id }?.let { lt -> t.copy(label = t.label ?: lt.label, step = t.step ?: lt.step, startedMs = t.startedMs ?: lt.startedMs, endedMs = t.endedMs ?: lt.endedMs) } ?: t }
        return h.copy(reasoning = rs, tools = tools)
    }

    private fun parseAtts(m: JsonObject) = m.objs("attachments").mapNotNull { a ->
        Uploads.Attachment(a.str("file_id") ?: return@mapNotNull null, a.str("name") ?: "", a.str("mime") ?: "", a.str("size")?.toLongOrNull() ?: 0L, a.str("kind") ?: "file", a.str("url") ?: "",
            a.long("width")?.toInt(), a.long("height")?.toInt(), a)
    }

    private fun historyParams(before: String? = null): JsonObject? {
        val s = _s.value
        if (!s.isMain && s.sessionId == null) return null
        val base = mutableListOf<Pair<String, Any?>>("limit" to PAGE)
        if (s.sessionId != null) base += "session_id" to s.sessionId
        if (before != null) base += "before" to before
        if (s.wide) base += "cleared" to true
        return jsonOf(*base.toTypedArray())
    }

    private suspend fun loadHistory(
        dropCmid: String? = null,
        originPageEpoch: Long = _s.value.pageEpoch,
        locateRequest: Long? = null,
        originIsMain: Boolean = _s.value.isMain,
        originSessionId: String? = _s.value.sessionId,
        expectedConnectionGeneration: Long = g.client.connectionGeneration,
    ) {
        val main = originIsMain
        // 主聊天：id 可能还没填（sessions.list 同时在拉）或中途被填上，historyStillOn 把两种都当同一个会话；
        // 同 sid 重建（A→B→A）仍由 pageEpoch 挡住。locate 发起的重拉还必须仍是同一代定位请求。
        val sid = if (main) null else originSessionId
        fun pageStill(st: ChatState): Boolean =
            ChatLogic.historyStillOn(st, main, sid, originPageEpoch) && (locateRequest == null || locateRequest == locateSeq)
        if (!pageStill(_s.value)) return
        val params = historyParams() ?: return
        // 每次真实发起历史读取时固定归属；页面拥有历史恢复，关闭传输层断线补发并绑定本次正式连接代次。
        val requestSeq = ++historyRequestSeq
        val ownership = HistoryOwnership(originPageEpoch, main, sid, expectedConnectionGeneration, requestSeq, locateRequest)
        fun still(st: ChatState): Boolean = historyStill(ownership, st)
        if (dropCmid != null) _s.update { st ->
            if (!still(st)) return@update st
            st.copy(
                messages = st.messages.filterNot { it.role == "user" && (it.local || it.failed) && it.cmid == dropCmid },
                queue = st.queue.filterNot { (it.local || it.error != null) && it.cmid == dropCmid },
            )
        }
        _s.update { if (still(it)) it.copy(loading = true) else it }
        runCatching {
            g.client.request("chat.history", params, retryOnDisconnect = false, expectedGeneration = ownership.connectionGeneration)
        }
            .onSuccess { r ->
                val msgs = parseMsgs(r)
                val responseSession = r.str("session_id") ?: _s.value.sessionId ?: mainSessionId
                if (main && !_s.value.wide && still(_s.value)) g.viewCache.put(dev.yoli.pam.net.ViewCache.CHAT_MAIN, r.toString()) // 下次冷启动先画这一份
                _s.update { st ->
                    if (!still(st)) return@update st
                    val history = withLive(st.messages, msgs)
                    var merged = ChatLogic.mergeHistory(st.messages, history, deleted = deletedIds, closed = streamTerminal)
                    // 「已停止」挂在本地乐观消息上：重拉后换成同位置的 Core 消息 id
                    var note = st.note?.let { n -> if (n.kind == "stopped" && merged.none { it.id == n.after }) merged.lastOrNull { it.role == "user" }?.let { n.copy(after = it.id) } else n }
                    // 上一轮模型调用失败（Core 记在用户消息的 turn_error 上）：刷新 / 重进后说明和「换 / 不换」照样挂出来
                    if (!st.turnActive && merged.none { it.streaming }) {
                        val (m2, n2) = ChatLogic.restoreTurnError(merged)
                        merged = m2
                        if (n2 != null && (note == null || note.after == n2.after)) note = n2
                    }
                    val q = QueueLogic.parse(r, "queue", ::parseAtts)?.let { QueueLogic.merge(st.queue, it) } ?: st.queue
                    // 清空过（chat.clear）：本地留着的更早那段（离线时别的端清的）也去掉，到分界点为止不再往前翻
                    val supported = r.containsKey("cleared_at")
                    val at = r.long("cleared_at")
                    val cut = at != null && !st.wide
                    if (cut) merged = ChatClear.apply(merged, at!!, msgs.filter { it.kept }.mapTo(HashSet()) { it.id })
                    st.copy(messages = merged, loading = false, loaded = true, error = null, loadFailed = false, loadFailCode = null, note = note, turnActive = st.turnActive || merged.any { it.streaming }, queue = q,
                        clearSupported = supported || st.clearSupported, clearedAt = if (supported) at else st.clearedAt, clearId = if (supported) r.str("clear_id") else st.clearId, undoUntil = if (supported) System.currentTimeMillis() + (r.long("undo_left_ms") ?: 0L) else st.undoUntil,
                        hasMore = if (cut) r.bool("has_more") == true
                            else if (st.messages.isEmpty()) ChatLogic.hasOlder(msgs.size, grew = true) else st.hasMore || msgs.size >= PAGE)
                }
                // 合并后仍在流式的才订阅快照：过期页 / 旧连接标着进行中、本地已收口的不再重开（CONTRACT「chat.history 合并」规则 2）
                val open = _s.value.messages.filter { it.streaming }.mapTo(HashSet()) { it.id }
                if (still(_s.value) && responseSession != null) msgs.filter { it.streaming && it.role == "assistant" && it.id in open }.forEach { m ->
                    streamV2.begin(m.id)
                    requestStreamSnapshot(responseSession, m.id)
                }
            }
            .onFailure { e -> _s.update { if (still(it)) it.copy(loading = false, loadFailed = true, loadFailCode = (e as? RpcException)?.code) else it } }
        if (still(_s.value)) loadBrief(ownership)
    }

    /** 任务理解：切进会话、重连后重拉历史时补一次（之后靠 brief.updated）；群聊和新旁聊草稿页没有 */
    private suspend fun loadBrief(ownership: HistoryOwnership) {
        if (!historyStill(ownership)) return
        val s = _s.value
        if (s.isGroup || (!s.isMain && s.sessionId == null)) return
        val sid = s.sessionId
        val r = runCatching {
            g.client.request("brief.get", if (sid != null) jsonOf("session_id" to sid) else jsonOf(), waitConnectedMs = 0,
                retryOnDisconnect = false, expectedGeneration = ownership.connectionGeneration)
        }.getOrNull() ?: return
        if (!historyStill(ownership)) return
        val b = BriefLogic.parse(r.obj("brief"))
        _s.update { if (!historyStill(ownership, it)) it else ChatLogic.applyBriefForPage(it, ownership.isMain, ownership.sid, ownership.pageEpoch, true, b) }
    }

    /** 「改一下」→ brief.revise：同 chat.stream 的 ack，另带 user_text（实际发出的那条），换掉乐观气泡里的占位 */
    fun reviseBrief(patch: JsonObject, goal: String) {
        if (_s.value.briefSending) return
        _s.update { it.copy(briefSending = true) }
        sendRaw(tr(R.string.bf_redo_local_fmt, goal), cmid = ChatLogic.newCmid(), method = "brief.revise", extra = patch, onDone = { ok ->
            _s.update { it.copy(briefSending = false) }
            if (!ok) _toast.tryEmit(tr(R.string.bf_failed))
        })
    }

    /** 往前翻一页；返回是否拉到了新消息。 */
    suspend fun loadOlderNow(): Boolean {
        val st = _s.value
        return loadOlderNow(st.isMain, st.sessionId, st.pageEpoch, null)
    }

    /** locate 用自己的请求代次翻页；普通滚动翻页在入口固定发起页。每次回包都核对页代、请求仍是最新且仍在发起时的连接代次。 */
    private suspend fun loadOlderNow(originIsMain: Boolean, originSessionId: String?, originPageEpoch: Long,
                                     locateRequest: Long?): Boolean {
        val generation = g.client.connectionGeneration
        fun still(st: ChatState): Boolean =
            (if (locateRequest == null) ChatLogic.requestStillOn(st, originIsMain, originSessionId, originPageEpoch, true)
            else ChatLogic.locateRequestStillOn(st, originIsMain, originSessionId, originPageEpoch, locateRequest, locateSeq)) &&
                generation == g.client.connectionGeneration
        val st = _s.value
        if (!still(st) || st.loadingOlder || !st.hasMore) return false
        val before = ChatClear.oldestId(st.messages) ?: return false
        val params = historyParams(before) ?: return false
        val request = ++loadOlderSeq
        _s.update { if (still(it) && request == loadOlderSeq) it.copy(loadingOlder = true) else it }
        val r = runCatching {
            g.client.request("chat.history", params, retryOnDisconnect = false, expectedGeneration = generation)
        }
        val older = r.getOrNull()?.let(::parseMsgs).orEmpty()
        _s.update { s ->
            val cut = s.clearedAt != null && !s.wide && r.getOrNull()?.bool("has_more") == false // 翻到分界点了
            val current = generation == g.client.connectionGeneration && request == loadOlderSeq &&
                (locateRequest == null || locateRequest == locateSeq) && still(s)
            ChatLogic.applyOlderResult(s, originIsMain, originSessionId, originPageEpoch, current, older, r.isSuccess, cut)
        }
        return r.isSuccess && older.isNotEmpty() && request == loadOlderSeq && still(_s.value)
    }

    fun loadOlder() { viewModelScope.launch { loadOlderNow() } }

    /** 审批卡（cards-approval）：当前会话的待批 + 最近已决定（重建状态行）；按 id 合并 */
    /** 返回是否取到了（取不到时调用方不能据此判断“已处理”） */
    private suspend fun loadApprovals(
        locateRequest: Long? = null,
        originIsMain: Boolean = _s.value.isMain,
        originSessionId: String? = _s.value.sessionId,
        originPageEpoch: Long = _s.value.pageEpoch,
    ): Boolean {
        fun still(s: ChatState): Boolean = ChatLogic.requestStillOn(s, originIsMain, originSessionId, originPageEpoch,
            locateRequest == null || locateRequest == locateSeq)
        val st = _s.value
        if (!still(st)) return false
        val sid = if (st.isMain) mainSessionId ?: "main" else st.sessionId ?: return false
        val r = runCatching { g.client.request("approvals.list", jsonOf("session_id" to sid)) }.getOrNull() ?: return false
        if (!still(_s.value)) return false
        // 列表是这个会话的权威：整体对账，本地待批而列表里没有的拿掉（只合并不删会留下断线期间已被别处决定的卡，S10-F2）
        val fresh = r.objs("approvals").mapNotNull(::toApproval).filter { it.id !in goneApprovals }
        _s.update { s ->
            ChatLogic.applyApprovalsForPage(s, originIsMain, originSessionId, originPageEpoch,
                locateRequest == null || locateRequest == locateSeq, fresh) { a -> inSession(a, s.isMain, s.sessionId) }
        }
        return still(_s.value)
    }

    /** 这张卡属于哪个会话的列表（同 approvalsHere，不看清空分界）：主聊天另含来源不是聊天的卡 */
    private fun inSession(a: Approval, isMain: Boolean, sessionId: String?): Boolean {
        val main = mainSessionId ?: "main"
        return if (isMain) a.sessionId == null || a.sessionId == main || a.sourceKind != "chat" else a.sessionId != null && a.sessionId == sessionId
    }

    /** 删掉的审批卡 id：之后迟到的事件 / 列表不再把它画回来 */
    private val goneApprovals: MutableSet<String> = java.util.concurrent.ConcurrentHashMap.newKeySet()

    private fun dropApproval(id: String) {
        goneApprovals += id
        _s.update { st -> if (st.approvals.any { it.id == id }) st.copy(approvals = st.approvals.filterNot { it.id == id }) else st }
    }

    /** 删聊天里一张已结束的审批卡（approvals.delete）；不存在（别的端已删）按删掉处理；待批的 Core 回 pending，给一句原因 */
    private fun putApprovals(all: List<Approval>, expectedEpoch: Long? = null) {
        val list = all.filter { it.id !in goneApprovals }
        if (list.isEmpty()) return
        _s.update { ChatLogic.mergeApprovals(it, list, expectedEpoch) }
    }

    private fun toApproval(p: JsonObject): Approval? = approvalOf(p)

    /** 属于当前会话的卡：同会话；主要聊天另含来源是定时任务 / 点子 / 动态 / 主动提醒的卡 */
    fun approvalsHere(s: ChatState): List<Approval> = s.approvals.filter { a ->
        val main = mainSessionId ?: "main"
        (if (s.isMain) a.sessionId == null || a.sessionId == main || a.sourceKind != "chat" else a.sessionId != null && a.sessionId == s.sessionId)
            && (s.wide || ChatClear.showApproval(a.status, a.createdAt, s.clearedAt))
    }

    // ---- 清空对话（chat.clear，docs/design/chat-clear.md）：只在主聊天给入口，能力是会话通用的 ----
    private fun clearParams(extra: Map<String, Any?> = emptyMap()): JsonObject {
        val sid = _s.value.sessionId ?: (if (_s.value.isMain) mainSessionId else null)
        return jsonOf(*(listOfNotNull(sid?.let { "session_id" to it }) + extra.map { it.key to it.value }).toTypedArray())
    }

    /** 确认框要说的：有没有一轮在回复、排着几条、几件没办完的事会留着；取不到回 null（确认框只说固定的几句） */
    suspend fun clearPreview(): Triple<Boolean, Int, Int>? = runCatching { g.client.request("chat.clear.preview", clearParams(), timeoutMs = 8_000) }.getOrNull()
        ?.let { Triple(it.bool("busy") == true, (it.long("queued") ?: 0L).toInt(), (it.long("open") ?: 0L).toInt()) }

    /** 清空；回 clear_id（撤销用），失败回 null 并按错误码给一句提示 */
    suspend fun clearChat(): String? {
        val r = runCatching { g.client.request("chat.clear", clearParams(), timeoutMs = 30_000) }
        r.onSuccess(::applyCleared).onFailure { e -> _toast.tryEmit(tr(if ((e as? RpcException)?.code == "busy") R.string.clr_busy else R.string.clr_failed)) }
        return r.getOrNull()?.str("clear_id")
    }

    fun undoClear(clearId: String) {
        viewModelScope.launch {
            runCatching { g.client.request("chat.clear.undo", clearParams(mapOf("clear_id" to clearId))) }
                .onSuccess(::applyCleared).onFailure { _toast.tryEmit(tr(R.string.clr_undo_failed)) }
        }
    }

    private fun undoUntil(p: JsonObject) = System.currentTimeMillis() + (p.long("undo_left_ms") ?: 0L)

    /** 清空 / 撤销（本端的返回或任一端的 chat.cleared，重复到达无害）：清空 = 去掉分界点之前的；撤销 = 重拉 */
    private fun applyCleared(p: JsonObject) {
        g.viewCache.remove(dev.yoli.pam.net.ViewCache.CHAT_MAIN) // 清空 / 撤销：旧的那份不能再当首屏画
        if (p.bool("undone") == true) {
            _s.update { it.copy(clearedAt = p.long("cleared_at"), clearId = p.str("clear_id"), undoUntil = undoUntil(p), wide = false, messages = emptyList(), hasMore = true) }
            viewModelScope.launch { loadHistory() }
            return
        }
        val at = p.long("cleared_at") ?: return
        val kept = p.arr("kept").mapNotNullTo(HashSet()) { (it as? kotlinx.serialization.json.JsonPrimitive)?.takeIf { x -> x.isString }?.content }
        _s.update { it.copy(clearedAt = at, clearId = p.str("clear_id"), undoUntil = undoUntil(p), clearSupported = true, wide = false, hasMore = false, note = null, messages = ChatClear.apply(it.messages, at, kept)) }
        if (kept.any { id -> _s.value.messages.none { it.id == id } }) viewModelScope.launch { loadHistory() } // 没办完的那条本地没加载到：重拉一次
    }

    private fun switchTo(isMain: Boolean, id: String?, title: String): Job {
        typingStop()
        if (!_s.value.isMain && _s.value.sessionId == null) Uploads.discard(DRAFT_KEY) // 离开新旁聊草稿页：附件不留（sidechat S-02）
        g.notifier.clearSession(if (isMain) id ?: "main" else id) // 打开了这个会话：撤掉它的消息通知（specs/notifications-delivery.md §8）
        loadOlderSeq++
        stopRequestSeq++
        retryRequestSeq++
        stopMarked.clear()
        _s.update { ChatState(sessionId = id, isMain = isMain, title = title, sessions = it.sessions, sessionsLoaded = it.sessionsLoaded, sessionTail = it.sessionTail, approvals = it.approvals, pageEpoch = it.pageEpoch + 1) }
        // 换会话：工作状态取 client.status 里这个会话的那一项
        (g.client.status.value[id ?: if (isMain) (mainSessionId ?: "main") else ""] ?: if (isMain) g.client.status.value["main"] else null)?.let { st ->
            _s.update { it.copy(activity = st.activity, background = st.background, turnActive = st.busy) }
        }
        return viewModelScope.launch { loadHistory(); loadApprovals() }
    }

    fun openMain(): Job = switchTo(true, mainSessionId, g.assistantName.value)

    /** 群聊（groups）：复用聊天页，按群会话打开；标题是群的显示名，不走 sessions.get */
    fun openGroup(gr: BotGroup): Job {
        val job = switchTo(false, gr.sessionId, gr.displayName)
        _s.update { if (it.sessionId == gr.sessionId) it.copy(kind = "group", groupId = gr.id, archived = gr.archived) else it }
        return job
    }

    /** 某个 Bot 的单聊（bots）：它的主会话，标题是 Bot 名字 */
    fun openBot(b: Bot): Job {
        val sid = b.sessionId ?: return openMain()
        if (b.isMain) return openMain()
        val job = switchTo(false, sid, b.name)
        _s.update { if (it.sessionId == sid) it.copy(kind = "bot") else it }
        return job
    }

    /** 群名改了：标题行跟着变 */
    fun groupRenamed(gr: BotGroup) = _s.update { if (it.isGroup && it.groupId == gr.id) it.copy(title = gr.displayName, archived = gr.archived) else it }

    fun restoreCurrent() { val id = _s.value.sessionId ?: return; viewModelScope.launch { if (!manage("session.unarchive", id)) _notice.tryEmit(R.string.sr_failed) } }

    /** 来源条 / 关联会话点进：先确认会话还在（sessions.get），删了就提示，不跳（session_comm） */
    fun openCommSession(id: String) {
        viewModelScope.launch {
            if (runCatching { g.client.request("sessions.get", jsonOf("session_id" to id), timeoutMs = 8_000) }.isSuccess) openSession(id)
            else _notice.tryEmit(R.string.comm_deleted)
        }
    }
    val coreClient get() = g.client

    /** 手机任务卡此刻的样子（phone.tasks.watch 的回包）：换到这件事最新那次 phone.use 上 */
    private val goneRuns: MutableSet<String> = java.util.concurrent.ConcurrentHashMap.newKeySet()

    /** 手机任务 Core 已结束但端上卡还是进行中：重拉一次历史（同一件事同时只拉一次） */
    fun phoneRunGone(runId: String) {
        if (!goneRuns.add(runId)) return
        viewModelScope.launch { try { loadHistory() } finally { goneRuns.remove(runId) } }
    }

    fun phoneCard(c: PhoneCardInfo) = _s.update { it.copy(messages = PhoneCards.withCard(it.messages, c)) }

    fun openSession(id: String): Job {
        if (id == mainSessionId || id == "main") return openMain()
        val info = _s.value.sessions.firstOrNull { it.id == id } ?: _archived.value.list?.firstOrNull { it.id == id }
        val job = switchTo(false, id, info?.title.orEmpty())
        _s.update { if (it.sessionId == id) it.copy(forkedFrom = info?.forkedFrom, archived = info?.archived == true) else it }
        viewModelScope.launch { loadMe(id) }
        return job
    }

    /** 旁聊页标题行用 sessions.get（列表外的点子执行、通知落点也取得到，sidechat S-18）；不存在就回主聊天并提示（S-10） */
    private suspend fun loadMe(id: String) {
        val epoch = _s.value.pageEpoch
        runCatching { g.client.request("sessions.get", jsonOf("session_id" to id)) }
            .onSuccess { r -> val me = parseSession(r); _s.update { if (ChatLogic.samePageOrigin(it, false, id, epoch)) it.copy(title = me.title.ifBlank { tr(R.string.sr_untitled) }, forkedFrom = me.forkedFrom, archived = me.archived) else it } }
            .onFailure { e -> if ((e as? RpcException)?.code == "not_found" && ChatLogic.samePageOrigin(_s.value, false, id, epoch)) { openMain(); _notice.tryEmit(R.string.sc_gone) } }
    }

    /** 新旁聊：下一条消息带 side:true，由 Core 建会话。 */
    fun newSide() {
        _inspirations.value = _inspirations.value - DRAFT_KEY // 新草稿页不沿用上一个没发出去的「直接用」
        switchTo(false, null, tr(R.string.new_side))
    }

    /** 新旁聊 + 预填：输入框填好文字并聚焦，不发送。 */
    fun newSide(prefill: String) { newSide(); _s.update { it.copy(prefill = prefill) } }

    fun prefillTaken() { _s.update { it.copy(prefill = null) } }

    /** 主聊天 + 预填（定时任务「编辑」，tasks-tracking C3）：切到主聊天，输入框填好并聚焦，不发送。 */
    fun mainDraft(text: String) { openMain(); _s.update { it.copy(prefill = text) } }

    /** 系统分享进来（A13）：落到 key（ShareTarget）指的会话，已开着就不重开；有文字就预填输入框，不发送。 */
    fun shareInto(key: String, text: String?) {
        val cur = _s.value
        if (!ShareTarget.isHere(key, cur.isMain, cur.kind, cur.sessionId)) when (key) {
            ShareTarget.MAIN -> openMain()
            DRAFT_KEY -> newSide()
            else -> openSession(key)
        }
        if (text != null) _s.update { it.copy(prefill = text) }
    }

    /** 新定位（消息或审批）取代所有旧定位，并让本页还在途的普通分页回包失效。 */
    private fun beginLocateRequest(): Long {
        val request = ++locateSeq
        loadOlderSeq++
        _s.update {
            if (it.loadingOlder || it.loading || it.flashId != null) it.copy(loadingOlder = false, loading = false, flashId = null) else it
        }
        return request
    }

    /** 运行记录 / 通知跳转：先等连上（最多 15 秒，PU-34），打开会话，向前翻页直到找到 messageId（或到头），再高亮；
     *  高亮闪 2 秒后由 ChatScreen 清掉（PU-35，和点引用跳回同一个效果，react-ui D-21）。
     *  没连上：回主聊天提示"没能打开那条消息"；连上了还找不到才说"已不在聊天记录里"。 */
    fun locate(sessionId: String?, messageId: String?) {
        val origin = _s.value
        val originMain = origin.isMain
        val originSid = origin.sessionId
        val originEpoch = origin.pageEpoch
        val request = beginLocateRequest()
        fun onOrigin(): Boolean = ChatLogic.locateRequestStillOn(_s.value, originMain, originSid, originEpoch, request, locateSeq)
        viewModelScope.launch {
            if (!onOrigin()) return@launch
            if (messageId != null && !waitOnline()) {
                if (!onOrigin()) return@launch
                openMain()
                val target = _s.value
                val targetEpoch = target.pageEpoch
                if (request != locateSeq || !target.isMain) return@launch
                if (!ChatLogic.historyStillOn(_s.value, true, null, targetEpoch)) return@launch
                val error = tr(R.string.locate_failed)
                _s.update { ChatLogic.finishLocate(it, true, null, targetEpoch, request == locateSeq, error = error) }
                return@launch
            }
            if (!onOrigin()) return@launch
            val cur = _s.value
            val same = if (sessionId == null) cur.isMain
                else if (cur.isMain) isMainEvent(sessionId, mainSessionId)
                else ChatLogic.stillOn(cur.sessionId, cur.isMain, sessionId, false)
            if (!same || cur.messages.isEmpty()) {
                val job = if (sessionId == null) openMain() else openSession(sessionId)
                val target = _s.value
                val targetMain = target.isMain
                val targetSid = if (targetMain) null else target.sessionId
                val targetEpoch = target.pageEpoch
                val landed = if (sessionId == null || isMainEvent(sessionId, mainSessionId)) targetMain
                    else ChatLogic.stillOn(target.sessionId, targetMain, sessionId, false)
                job.join()
                if (request != locateSeq || !landed) return@launch
                if (!ChatLogic.historyStillOn(_s.value, targetMain, targetSid, targetEpoch)) return@launch
            }
            if (messageId == null) return@launch
            val target = _s.value
            val targetMain = target.isMain
            val targetSid = if (targetMain) null else target.sessionId
            val targetEpoch = target.pageEpoch
            fun onTarget(): Boolean = request == locateSeq &&
                ChatLogic.historyStillOn(_s.value, targetMain, targetSid, targetEpoch)
            if (!onTarget()) return@launch
            var guard = 0
            while (_s.value.messages.none { it.id == messageId } && guard++ < 20) {
                if (!onTarget()) return@launch
                if (!loadOlderNow(targetMain, targetSid, targetEpoch, request)) break
            }
            if (!onTarget()) return@launch
            // 清空过的会话翻到分界点还没找到（搜索结果点进清空前的消息）：连清空前的一起往回找
            if (_s.value.messages.none { it.id == messageId } && _s.value.clearedAt != null && !_s.value.wide) {
                _s.update { ChatLogic.resetLocateWide(it, targetMain, targetSid, targetEpoch, request == locateSeq) }
                if (!onTarget() || !_s.value.wide) return@launch
                loadHistory(locateRequest = request, originPageEpoch = targetEpoch, originIsMain = targetMain, originSessionId = targetSid)
                if (!onTarget()) return@launch
                while (_s.value.messages.none { it.id == messageId } && guard++ < 40) {
                    if (!onTarget()) return@launch
                    if (!loadOlderNow(targetMain, targetSid, targetEpoch, request)) break
                }
            }
            if (!onTarget()) return@launch
            val found = _s.value.messages.any { it.id == messageId }
            val error = if (found) null else tr(if (g.client.state.value is ConnState.Connected) R.string.msg_not_found else R.string.locate_failed)
            _s.update { ChatLogic.finishLocate(it, targetMain, targetSid, targetEpoch, request == locateSeq,
                highlightId = if (found) messageId else null, error = error) }
        }
    }

    private suspend fun waitOnline(ms: Long = 15_000): Boolean =
        g.client.state.value is ConnState.Connected ||
            kotlinx.coroutines.withTimeoutOrNull(ms) { g.client.state.first { it is ConnState.Connected } } != null

    /** 点审批通知：打开审批卡所在会话，审批卡滚到可见并高亮；已处理过就停在会话里提示一句（specs/notifications-delivery.md §7）。
     *  卡在哪按 approvalsHere：来源不是聊天（定时任务 / 点子 / 动态 / 主动）的卡在主聊天，不进隐藏的执行会话。
     *  先等连上（同 locate，PU-34）；没连上或审批列表取不到时说“没能打开”，不误报“已经处理过了”。 */
    fun locateApproval(sessionId: String?, approvalId: String) {
        val origin = _s.value
        val originMain = origin.isMain
        val originSid = origin.sessionId
        val originEpoch = origin.pageEpoch
        val request = beginLocateRequest()
        fun onOrigin(): Boolean = ChatLogic.locateRequestStillOn(_s.value, originMain, originSid, originEpoch, request, locateSeq)
        viewModelScope.launch {
            if (!onOrigin()) return@launch
            if (!waitOnline()) {
                if (!onOrigin()) return@launch
                openMain()
                val target = _s.value
                val targetEpoch = target.pageEpoch
                if (request != locateSeq || !target.isMain) return@launch
                if (!ChatLogic.historyStillOn(_s.value, true, null, targetEpoch)) return@launch
                val error = tr(R.string.locate_failed)
                _s.update { ChatLogic.finishLocate(it, true, null, targetEpoch, request == locateSeq, error = error) }
                return@launch
            }
            if (!onOrigin()) return@launch
            // 全部待批里有它：按它自己的来源 / 会话定落点（通知里带的 session_id 可能是旧通知里的）
            val pending = runCatching { g.client.request("approvals.list") }.getOrNull()?.objs("approvals")?.mapNotNull(::toApproval)
            if (!onOrigin()) return@launch
            val a = pending?.firstOrNull { it.id == approvalId }
            val sid = when {
                a == null -> sessionId
                a.sourceKind != "chat" -> "main"
                else -> a.sessionId
            }
            val wantMain = sid == null || isMainEvent(sid, mainSessionId)
            val job = if (wantMain) openMain() else openSession(sid!!)
            val target = _s.value
            val targetMain = target.isMain
            val targetSid = if (targetMain) null else target.sessionId
            val targetEpoch = target.pageEpoch
            val landed = if (wantMain) targetMain else ChatLogic.stillOn(target.sessionId, targetMain, sid, false)
            job.join()
            if (request != locateSeq || !landed) return@launch
            if (!ChatLogic.historyStillOn(_s.value, targetMain, targetSid, targetEpoch)) return@launch
            fun onTarget(): Boolean = request == locateSeq &&
                ChatLogic.historyStillOn(_s.value, targetMain, targetSid, targetEpoch)
            val got = loadApprovals(locateRequest = request, originIsMain = targetMain, originSessionId = targetSid, originPageEpoch = targetEpoch)
            if (!onTarget()) return@launch
            if (a != null) putApprovals(listOf(a), targetEpoch)
            if (!onTarget()) return@launch
            val pendingNow = _s.value.approvals.any { it.id == approvalId && it.status == "pending" }
            val error = when {
                pendingNow -> null
                pending == null && !got -> tr(R.string.locate_failed)
                else -> tr(R.string.approval_already_handled)
            }
            _s.update { ChatLogic.finishLocate(it, targetMain, targetSid, targetEpoch, request == locateSeq,
                focusApprovalId = if (pendingNow) approvalId else null, error = error) }
        }
    }

    fun setQuote(m: ChatMsg?, text: String? = null, presentationId: String? = null) = _s.update { it.copy(quote = m?.let { q -> Quote(q.id, if (q.role == "user") "user" else "assistant", Reactions.preview(text ?: q.body), presentationId) }) }

    /** 引用回复（RU-Q2）：chat.stream 带 reply_to，正文就是用户打的字；本地气泡立刻画引用块。
     *  atts：已上传的附件（chat-composer §3.3），有附件时改发 items[]，可以只发附件。/stop 本地停，/side 本地开旁聊。 */
    fun send(text: String, atts: List<Uploads.Attachment> = emptyList(), mode: String? = null) {
        val t = ChatLogic.normCommand(text.trim())
        if (t.isBlank() && atts.isEmpty()) return
        typingStop()
        if (t == "/stop") { stop(); return }
        // 群聊：不支持斜杠命令、引用和附件（CONTRACT「群聊」），命令不发、留着字
        if (_s.value.isGroup) {
            if (ChatLogic.isCommand(t)) { _toast.tryEmit(tr(R.string.gr_no_cmd)); return }
            _s.update { it.copy(quote = null, highlightId = null) }
            sendRaw(t, cmid = ChatLogic.newCmid())
            return
        }
        ChatLogic.sideAsk(t)?.let { ask ->
            // 新旁聊不带引用（Core 不收 side+reply_to）：引用条清掉并说一句
            if (_s.value.quote != null) { _s.update { it.copy(quote = null) }; _toast.tryEmit(tr(R.string.sc_side_no_quote)) }
            if (ask.isBlank()) newSide() else { newSide(); sendRaw(ask, atts = atts, cmid = ChatLogic.newCmid()) } // 主聊天带的附件跟着进新旁聊
            return
        }
        // 新旁聊草稿页：没有会话，斜杠命令（含 /fork）不发，先提示（sidechat S-02）
        if (!_s.value.isMain && _s.value.sessionId == null && ChatLogic.isCommand(t)) { _toast.tryEmit(tr(R.string.sc_draft_cmd)); return }
        ChatLogic.forkAsk(t)?.let { rest -> fork(rest); return }
        val q = _s.value.quote?.let { MsgQuote(it.messageId, it.role, it.text, deleted = it.messageId in deletedIds, presentationId = it.presentationId) }
        _s.update { it.copy(quote = null, highlightId = null, focusApprovalId = null) }
        sendRaw(t, q, atts, mode = mode, cmid = ChatLogic.newCmid())
    }

    /** /fork（sidechat S-13）：先点“回复”引用那条再 /fork 就从那条分，没引用从最新一条；后面带话就在新旁聊里发出 */
    private fun fork(rest: String) {
        val s = _s.value
        val src = if (s.isMain) mainSessionId ?: "main" else s.sessionId ?: return
        val anchor = s.quote?.messageId?.takeIf { !it.startsWith("local") }
        val originMain = s.isMain
        val originSid = s.sessionId
        val originEpoch = s.pageEpoch
        _s.update { it.copy(quote = null) }
        viewModelScope.launch {
            runCatching { g.client.request("session.fork", jsonOf("session_id" to src, *listOfNotNull(anchor?.let { "message_id" to it }).toTypedArray())) }
                .onSuccess { r ->
                    val ns = ChatLogic.forkBranchOnOrigin(_s.value, originMain, originSid, originEpoch, r.str("session_id")) ?: return@onSuccess
                    val job = openSession(ns)
                    val opened = ChatLogic.openedForkPage(_s.value, ns) ?: return@onSuccess
                    job.join()
                    if (!ChatLogic.forkStillOpened(_s.value, opened)) return@onSuccess
                    _s.update { ChatLogic.applyForkTitle(it, opened, r.str("title").orEmpty()) }
                    if (!ChatLogic.forkStillOpened(_s.value, opened)) return@onSuccess
                    if (rest.isNotBlank()) sendRaw(rest, cmid = ChatLogic.newCmid())
                }
                .onFailure { e ->
                    if (ChatLogic.samePageOrigin(_s.value, originMain, originSid, originEpoch))
                        _toast.tryEmit(tr(when ((e as? RpcException)?.code) { "not_found" -> R.string.sc_fork_gone; "message_gone" -> R.string.msg_not_found; else -> R.string.sc_fork_failed }))
                }
        }
    }

    /** 发送失败按错误码给固定文案（§2.18；措辞按 chat-messages §4），不显示 Core 原文。会话忙不给重发，这一轮说完后换成“没发出去 · 重发”（E27） */
    private fun sendError(e: Throwable, main: Boolean = false): String {
        val ex = e as? RpcException
        if (ChatLogic.firstScreenExpired(ex?.code, ex?.raw)) return tr(R.string.fs_expired)
        return when (ex?.code) {
            "busy" -> tr(R.string.cm_busy)
            "not_found" -> if (main) tr(R.string.cc_failed) else tr(R.string.sc_gone) // 主聊天不说「旁聊」
            "text_too_long" -> ChatLogic.coreSaid("text_too_long", ex.raw) ?: tr(R.string.cc_text_too_long) // 唯一显示 Core 原话的一种：里面有实际字数和上限
            else -> tr(R.string.cc_failed) // 断线 / 超时也是这句，后面的“重发”已经说明了怎么办
        }
    }

    /** 装完首屏点示例（FirstScreen.kt）：示例的 prompt 直接发进主聊天，引用数据的带 first_screen_id */
    fun runStarter(s: FsStarter) {
        if (!_s.value.isMain || _s.value.isGroup) return
        _s.update { it.copy(quote = null, highlightId = null, focusApprovalId = null) }
        sendRaw(s.prompt, firstScreenId = FirstScreenLogic.runId(s), cmid = ChatLogic.newCmid())
    }

    /** 灵感「直接用」（列表卡片和详情页同一个入口）：开一个新旁聊，第一条带上这条灵感直接发出；还缺的材料或授权由 Familiar 在这个旁聊里说明，不在列表上拦 */
    fun startInspiration(id: String, name: String) {
        typingStop()
        newSide()
        _inspirations.value = _inspirations.value + (DRAFT_KEY to (id to name)) // 记在草稿页上：第一条没发出去点「重发」时还带着；发出后 sendRaw 清掉
        sendRaw(tr(R.string.insp_use_message_fmt, name), cmid = ChatLogic.newCmid())
    }

    private fun sendRaw(t: String, quote: MsgQuote? = null, atts: List<Uploads.Attachment> = emptyList(), firstScreenId: String? = null,
                        method: String = "chat.stream", extra: JsonObject? = null, onDone: (Boolean) -> Unit = {}, mode: String? = null,
                        cmid: String) {
        val s = _s.value
        val inspiration = if (!s.isGroup && !ChatLogic.isCommand(t) && ModuleStore.state.value.inspirationOn) _inspirations.value[soulKey(s).orEmpty()] else null
        val localId = "local${localSeq++}"
        // 回复中发的斜杠命令（§2.8）：原来那条回复还在跑，ack / 失败时不能把 turnActive 关掉，交给它自己的 turn_done
        val was = s.turnActive
        // 回复进行中发的普通消息：进排队列表（T-019），不画进聊天、不打断这一轮；以前这里点了没反应（SendGate.Busy 直接吞掉）
        val queued = QueueLogic.queues(was, method, t, s.isGroup, s.isMain || s.sessionId != null, extra != null)
        if (queued) _s.update { it.copy(queue = it.queue + QueuedMsg(localId, t, atts, local = true, cmid = cmid,
            firstScreenId = firstScreenId, annualReportTrigger = FirstScreenLogic.isAnnualTrigger(firstScreenId),
            steer = (mode ?: ReplyPrefs.busySend.value) == SteerLogic.STEER)) }
        // 上一条因正文超长没发出去的气泡（不能重发，文字已放回输入框）：再发时撤掉，不越攒越多
        else _s.update { it.copy(messages = it.messages.filterNot { m -> m.noResend } + ChatMsg(localId, "user", t, createdAt = System.currentTimeMillis().toString(), quote = quote, attachments = atts, cmid = cmid, firstScreenId = firstScreenId), turnActive = true, error = null,
            note = if (was) it.note else null, stopFailed = if (was) it.stopFailed else false, stopping = if (was) it.stopping else false) }
        viewModelScope.launch {
            val content: Pair<String, Any?> = if (atts.isEmpty()) "text" to t
                else "items" to buildJsonArray {
                    if (t.isNotEmpty()) add(jsonOf("type" to "text", "text" to t))
                    atts.forEach { add(jsonOf("type" to "file", "file_id" to it.fileId)) }
                }
            val base = when {
                s.isMain -> if (s.sessionId != null) listOf(content, "session_id" to s.sessionId) else listOf(content)
                s.sessionId == null -> listOf(content, "side" to true)
                else -> listOf(content, "session_id" to s.sessionId)
            }
            val reply = ChatLogic.replyTo(quote, deletedIds)?.takeIf { s.sessionId != null || s.isMain } // 回复一张卡：reply_to 指向卡（cards-widgets §11）；引用的消息已删不带
            val params = jsonOf(*(base + listOfNotNull(reply?.let { "reply_to" to it }, inspiration?.let { "inspiration_ids" to listOf(it.first) },
                firstScreenId?.let { "first_screen_id" to it }, cmid?.let { "client_message_id" to it }, mode?.takeIf { queued }?.let { "mode" to it })).toTypedArray()).let { if (extra == null) it else JsonObject(it + extra) }
            runCatching { g.client.request(method, params) }
                .onSuccess { r ->
                    if (inspiration != null && _inspirations.value[soulKey(s).orEmpty()] == inspiration) _inspirations.value = _inspirations.value - soulKey(s).orEmpty()
                    if (r.bool("duplicate") == true) {
                        reconcileDuplicateAck(cmid, r.str("session_id"), s.isMain, s.sessionId, s.pageEpoch)
                        if (ChatLogic.samePageGeneration(_s.value, s.pageEpoch, s.isMain)) onDone(true)
                        return@onSuccess
                    }
                    val sid = r.str("session_id")
                    val mid = r.str("message_id")
                    val sent = r.str("user_text")
                    _s.update { st ->
                        // 普通成功回执也固定发起时的页面实例：A 旁聊等待回执期间新建 B，迟到 ack 不能把 A 的 sid/消息写进 B。
                        if (!ChatLogic.samePageGeneration(st, s.pageEpoch, s.isMain)) return@update st
                        var n = st
                        if (queued) {
                            n = if (r.bool("queued") == true && mid != null)
                                n.copy(queue = if (n.queue.any { it.id == mid }) n.queue.filterNot { it.id == localId } else n.queue.map { if (it.id == localId) it.copy(id = mid, local = false, steer = r.str("delivery") == SteerLogic.STEER) else it })
                            else // 这一轮恰好刚结束、没排上：Core 已经直接开轮，按普通消息进聊天
                                n.copy(queue = n.queue.filterNot { it.id == localId }, turnActive = true,
                                    messages = if (mid == null || n.messages.any { it.id == mid }) n.messages else n.messages + ChatMsg(mid, "user", t, createdAt = System.currentTimeMillis().toString(), quote = quote, attachments = atts, cmid = cmid, firstScreenId = firstScreenId))
                            if (sid != null && st.isMain && st.sessionId == null) { mainSessionId = sid; dev.yoli.pam.ui.soul.SoulStore.setMainId(sid); n = n.copy(sessionId = sid) }
                            return@update n
                        }
                        if (sid != null && st.sessionId == null) {
                            if (st.isMain) { mainSessionId = sid; dev.yoli.pam.ui.soul.SoulStore.setMainId(sid) }
                            n = n.copy(sessionId = sid)
                        }
                        // 新旁聊 ack 带回首句标题（sidechat S-03）：标题行直接用
                        if (!st.isMain && s.sessionId == null && r.str("title") != null) n = n.copy(title = r.str("title")!!.ifBlank { tr(R.string.sr_untitled) })
                        // 斜杠命令同步返回文本，不走 delta 流
                        if (mid == null && r.str("text") != null)
                            n = n.copy(turnActive = if (was) n.turnActive else false, messages = n.messages + ChatMsg("local${localSeq++}", "assistant", r.str("text")!!))
                        // ack 带这条用户消息的 id（§2.20）：立刻换掉本地 id，刚发的消息就能被引用、点心情
                        else if (mid != null && n.messages.none { it.id == mid })
                            n = n.copy(messages = n.messages.map { if (it.id == localId) it.copy(id = mid, text = sent ?: it.text) else it })
                        n
                    }
                    if (!s.isMain && s.sessionId == null) loadSessions()
                    if (ChatLogic.samePageGeneration(_s.value, s.pageEpoch, s.isMain)) onDone(true)
                }
                .onFailure { e ->
                    // 发送失败（E27）：气泡下方一行说明 + 重发（文案用 chat-composer 的 sendError），不显示原始报错、不再占底部错误条
                    val ex = e as? RpcException
                    val msg = sendError(e, s.isMain)
                    val expired = ChatLogic.firstScreenExpired(ex?.code, ex?.raw)
                    // 重发也没用的（正文超长 / 已失效入口）：不给「重发」；正文超长把文字放回输入框，失效入口只提示。
                    val dead = expired || !ChatLogic.canResend(ex?.code)
                    val restoreText = dead && !expired
                    _s.update { st -> ChatLogic.applySendFailure(st, s.pageEpoch, s.isMain, t, msg, localId, queued, restoreText, dead, was) }
                    if (ChatLogic.samePageGeneration(_s.value, s.pageEpoch, s.isMain)) onDone(false)
                    if (queued) return@onFailure
                }
        }
    }

    /** duplicate 回执只能证明 Core 已处理；重拉历史/队列与 sessions.list 忙闲后一次性对账，不再次发 chat.stream。
     * 对账必须固定在发起发送的那个会话：等待期间切去新旁聊草稿/其他会话时，绝不能把原 sid 或 busy 写进当前页。 */
    private suspend fun reconcileDuplicateAck(cmid: String, sid: String?, originIsMain: Boolean, originSessionId: String?, originPageEpoch: Long) {
        // 主聊 sessionId 可能已被 loadHistory 填成真实 id（通常 "main"）：两侧按 loadHistory 的同一口径把主聊 id 归一为空再比较。
        val askedId = if (originIsMain) null else originSessionId
        fun onOrigin(st: ChatState): Boolean = ChatLogic.samePageOrigin(st, originIsMain, originSessionId, originPageEpoch)
        if (!onOrigin(_s.value)) return
        // duplicate 回执已经带回原会话 id：先只给仍在原页面的草稿补上 sid，loadHistory 才能真的拉回 Core 已完成的回答；
        // 若 pageEpoch 已变（新旁聊 B/切换会话），onOrigin 为 false，绝不把旧 sid 写进新页面。
        if (sid != null && originSessionId == null) {
            _s.update { st ->
                if (!onOrigin(st) || st.sessionId != null) return@update st
                if (originIsMain) { mainSessionId = sid; dev.yoli.pam.ui.soul.SoulStore.setMainId(sid) }
                st.copy(sessionId = sid)
            }
        }
        loadHistory(dropCmid = cmid)
        if (!onOrigin(_s.value)) return
        val requested = sid ?: if (originIsMain) (originSessionId ?: "main") else originSessionId
        val statusResp = runCatching { g.client.request("sessions.list", jsonOf()) }.getOrNull()
        if (!onOrigin(_s.value)) return
        val rows = statusResp?.objs("sessions").orEmpty()
        val row = rows.firstOrNull { requested != null && it.str("session_id") == requested }
            ?: rows.firstOrNull { originIsMain && (it.bool("is_primary") == true || it.str("kind") == "main") }
        val status = row?.str("status") ?: if (_s.value.turnActive) "working" else "idle"
        val background = row?.long("background")?.toInt() ?: 0
        _s.update { st ->
            if (!onOrigin(st)) return@update st
            val reconciled = ChatLogic.reconcileDuplicate(st, cmid, st.messages, st.queue, status, background)
            // 只给仍在原主聊且尚无 id、或原旁聊草稿同一页补 id；绝不填给切换后的新草稿。
            val nextSid = if (originIsMain) (st.sessionId ?: sid) else (st.sessionId ?: sid)
            reconciled.copy(sessionId = nextSid)
        }
    }

    // ---- 排队列表（T-019，docs/design/chat-queue.md）：立即发送 / 编辑 / 删除 / 拖动 / 移到新旁聊 ----
    private fun queueCall(method: String, params: JsonObject, onOk: (JsonObject) -> Unit = {}, onFail: () -> Unit = {}) {
        viewModelScope.launch {
            runCatching { g.client.request(method, params) }.onSuccess(onOk)
                .onFailure { e -> if ((e as? RpcException)?.code != "not_found") { onFail(); _toast.tryEmit(tr(R.string.q_failed)) } }
        }
    }

    /** 立即发送 = 停掉这一轮、马上发这一条：Core 排到最前并停当前这一轮，本端照停止收起这一轮 */
    fun queueSendNow(id: String) {
        if (_s.value.turnActive) _s.update { st -> st.copy(messages = st.messages.map { m -> if (ChatLogic.live(m)) m.copy(streaming = false, stepping = false, status = if (m.streaming && m.role == "assistant" && m.text.isNotBlank()) "interrupted" else m.status).let { ChatLogic.stopTools(it, tr(R.string.cm_tool_stopped)) } else m }) }
        queueCall("chat.queue.send_now", jsonOf("message_id" to id))
    }

    /** 把排着的一条改成插入（chat.queue.steer_now）：并得进当前这一轮就标成插入；会话已闲着 = 马上发出，Core 随后推 chat.queue.updated 拿掉这一行；并不进去照旧排着 */
    fun queueSteerNow(id: String) {
        queueCall("chat.queue.steer_now", jsonOf("message_id" to id), onOk = { r ->
            if (r.str("delivery") == SteerLogic.STEER) _s.update { st -> st.copy(queue = st.queue.map { if (it.id == id) it.copy(steer = true) else it }) }
        })
    }

    /** 删除（不确认）：本地先拿掉，失败放回 */
    fun queueDelete(id: String) {
        val before = _s.value.queue
        val it0 = before.firstOrNull { it.id == id } ?: return
        _s.update { st -> st.copy(queue = st.queue.filterNot { it.id == id }) }
        val coreId = QueueLogic.coreIdToDelete(it0) ?: return
        if (it0.local) { // 没收到 ack 的：Core 可能已排上，静默按编号删一次（not_found = 没排上，正常）
            viewModelScope.launch { runCatching { g.client.request("messages.delete", jsonOf("message_id" to coreId), timeoutMs = 10_000) } }
            return
        }
        queueCall("messages.delete", jsonOf("message_id" to coreId), onFail = { _s.update { it.copy(queue = before) } })
    }

    /** 拖动 / 上移下移后的先后：本地先排好，Core 以 chat.queue.updated 为准 */
    fun queueReorder(ids: List<String>) {
        val sid = if (_s.value.isMain) _s.value.sessionId ?: mainSessionId ?: "main" else _s.value.sessionId ?: return
        _s.update { st -> st.copy(queue = ids.mapNotNull { id -> st.queue.firstOrNull { it.id == id } } + st.queue.filterNot { it.id in ids }) }
        queueCall("chat.queue.reorder", jsonOf("session_id" to sid, "message_ids" to ids.filterNot { it.startsWith("local") }))
    }

    /** 开始编辑只改变本地状态，不暂停原消息。 */
    fun queueEdit(q: QueuedMsg) {
        if (_s.value.editSaving) return
        _s.update { it.copy(editing = q, editUnavailable = false) }
    }

    /** 取消只丢弃本地编辑。 */
    fun queueCancelEdit() {
        if (!_s.value.editSaving) _s.update { it.copy(editing = null, editUnavailable = false) }
    }

    /** 原条已处理或移除：只禁用保存，保留本地草稿。 */
    private fun editingGone() {
        val st = _s.value
        val e = st.editing ?: return
        if (!st.editSaving && !st.editUnavailable && st.queue.none { it.id == e.id }) {
            _s.update { it.copy(editUnavailable = true) }
            _toast.tryEmit(tr(R.string.q_edit_gone))
        }
    }

    /** 改完保存：正文和附件整份换掉，位置不变 */
    fun queueSave(text: String, atts: List<Uploads.Attachment>, onSaved: () -> Unit) {
        val state = _s.value
        val e = state.editing ?: return
        if (state.editUnavailable || state.editSaving) return
        val t = text.trim()
        val editsTrigger = t != e.text || atts.isNotEmpty()
        _s.update { it.copy(editSaving = true) }
        val params = if (atts.isEmpty()) jsonOf("message_id" to e.id, "text" to t)
            else jsonOf("message_id" to e.id, "items" to buildJsonArray {
                if (t.isNotEmpty()) add(jsonOf("type" to "text", "text" to t))
                atts.forEach { add(jsonOf("type" to "file", "file_id" to it.fileId)) }
            })
        viewModelScope.launch {
            try {
                val r = g.client.request("chat.queue.edit", params)
                // Core 回的是实际保存的正文（密码 / 验证码已隐去），以它为准
                val savedText = r.str("text") ?: t
                onSaved()
                _s.update { st -> if (st.editing?.id != e.id) st else st.copy(editing = null, editSaving = false, editUnavailable = false,
                    queue = st.queue.map { if (it.id == e.id) it.copy(text = savedText, attachments = atts,
                        firstScreenId = if (editsTrigger) null else it.firstScreenId,
                        annualReportTrigger = if (editsTrigger) false else it.annualReportTrigger) else it }) }
            } catch (error: Exception) {
                val gone = (error as? RpcException)?.code == "not_found"
                _s.update { st -> if (st.editing?.id != e.id) st else st.copy(editSaving = false, editUnavailable = st.editUnavailable || gone) }
                _toast.tryEmit(tr(if (gone) R.string.q_edit_gone else R.string.q_failed))
                editingGone()
            }
        }
    }

    /** 移到新旁聊：这条作为新旁聊的第一条发出；提示里可以直接过去 */
    fun queueToSide(id: String, onMoved: (String) -> Unit) {
        queueCall("chat.queue.to_side", jsonOf("message_id" to id), onOk = { r ->
            _s.update { st -> st.copy(queue = st.queue.filterNot { it.id == id }) }
            r.str("session_id")?.let { onMoved(it); loadSessionsSoon() }
        })
    }

    private fun loadSessionsSoon() { viewModelScope.launch { loadSessions() } }

    /** 没进排队的那条（本地）：再发一次，沿用同一个编号（上次其实已进库时 Core 认出是同一条） */
    fun queueRetry(id: String) {
        val q = _s.value.queue.firstOrNull { it.id == id } ?: return
        if (!q.retryable) return
        _s.update { st -> st.copy(queue = st.queue.filterNot { it.id == id }) }
        sendRaw(q.text, atts = q.attachments, firstScreenId = q.firstScreenId, cmid = q.cmid ?: ChatLogic.newCmid())
    }

    /** 发送失败的本地消息：重发（outbox 补发；助手消息没有「重试」，RU-M1） */
    fun resend(m: ChatMsg) {
        if (m.role != "user" || !m.local || m.noResend) return
        _s.update { st -> st.copy(messages = st.messages.filterNot { it.id == m.id }) }
        sendRaw(m.text, m.quote, m.attachments, firstScreenId = m.firstScreenId, cmid = m.cmid ?: ChatLogic.newCmid()) // 沿用同一个编号：上次其实已进库时 Core 认出是同一条
    }

    // ---- 心情（RU-E3）：乐观更新 → messages.react {message_id, emoji|null}；以返回的 reactions 为准；失败回滚 + 提示；离线排队等重连 ----

    /** emoji 是最终值（null 撤销；「点同一个撤销」由调用方用 Reactions.next 算好） */
    fun react(m: ChatMsg, emoji: String?) {
        if (!m.stable) return
        val cur = reactPending[m.id]
        val before = cur?.before ?: _s.value.messages.firstOrNull { it.id == m.id }?.reactions.orEmpty()
        val p = cur ?: Pending(emoji, before).also { reactPending[m.id] = it }
        p.want = emoji
        updateIfExists(m.id) { it.copy(reactions = Reactions.withUser(it.reactions, emoji, emoji?.let { e -> Reactions.tones[e] }), reactLive = if (emoji != null) System.currentTimeMillis() else it.reactLive) }
        if (!p.inflight) flushReact(m.id)
    }

    private fun flushReact(mid: String) {
        val p = reactPending[mid] ?: return
        val want = p.want
        p.inflight = true
        viewModelScope.launch {
            runCatching { g.client.request("messages.react", jsonOf("message_id" to mid, "emoji" to want), timeoutMs = 10_000, waitConnectedMs = 0) }
                .onSuccess { r ->
                    val list = Reactions.parse(r)
                    if (p.want != want) { p.inflight = false; if (list != null) p.before = list; flushReact(mid); return@onSuccess }
                    reactPending.remove(mid)
                    if (list != null) updateIfExists(mid) { it.copy(reactions = list) }
                }
                .onFailure {
                    if (g.client.state.value !is ConnState.Connected) { p.inflight = false; reactQueued += mid; return@onFailure } // 离线：重连后补发
                    reactPending.remove(mid)
                    updateIfExists(mid) { it.copy(reactions = p.before) }
                    _toast.tryEmit(tr(R.string.reaction_failed))
                }
        }
    }

    private fun onReaction(p: JsonObject) {
        val mid = p.str("message_id") ?: return
        val by = p.str("by") ?: return
        val mine = reactPending.containsKey(mid)
        if (mine && by == "user") return // 本地还有没回的点击：以本地为准
        val list = Reactions.parse(p)
        updateIfExists(mid) { m ->
            val incoming = list ?: (m.reactions.filter { it.by != by } + listOfNotNull(p.str("emoji")?.let { Reaction(by, it) }))
            val next = if (mine) m.reactions.filter { it.by == "user" } + incoming.filter { it.by != "user" } else incoming
            m.copy(reactions = next, reactLive = System.currentTimeMillis())
        }
    }

    // ---- 单条消息删除（msg-delete）：确认后 messages.delete {message_id}；成功或 not_found 都本地移除；streaming / not_deletable / 其它给一句提示 ----
    /** 删除前问 Core 还在做什么（session.delete_preview / messages.delete_preview）；问不到就当没有 */
    suspend fun deletePreview(method: String, key: String, id: String): List<String> =
        runCatching { g.client.request(method, jsonOf(key to id), timeoutMs = 5_000, waitConnectedMs = 0).arr("doing").mapNotNull { (it as? kotlinx.serialization.json.JsonPrimitive)?.content } }
            .getOrDefault(emptyList())

    fun deleteMessage(m: ChatMsg) {
        if (!ChatLogic.canDelete(m)) return
        viewModelScope.launch {
            runCatching { g.client.request("messages.delete", jsonOf("message_id" to m.id), timeoutMs = 10_000) }
                .onSuccess { removeLocal(m.id) }
                .onFailure { e ->
                    val code = (e as? RpcException)?.code
                    if (code == "not_found") removeLocal(m.id)
                    _toast.tryEmit(tr(if (e is RpcException) ChatLogic.deleteError(code) else R.string.cc_net))
                }
        }
    }

    /** 删消息里的卡（同一条删除链路）：messages.delete 带 presentation_id；Core 回 message_deleted（气泡删空了）就整条移除 */
    fun deleteCards(host: ChatMsg, pids: List<String>) {
        viewModelScope.launch {
            for (pid in pids) {
                val r = runCatching { g.client.request("messages.delete", jsonOf("message_id" to host.id, "presentation_id" to pid), timeoutMs = 10_000) }
                val e = r.exceptionOrNull()
                if (e != null) {
                    val code = (e as? RpcException)?.code
                    if (code == "not_found") { removeCardLocal(pid); continue }
                    _toast.tryEmit(tr(if (e is RpcException) ChatLogic.deleteError(code) else R.string.cc_net)); return@launch
                }
                if (r.getOrNull()?.bool("message_deleted") == true) { removeLocal(host.id); return@launch }
                removeCardLocal(pid)
            }
        }
    }

    /** 菜单里的删除，Core 回 not_found（它已经没有这张）：本地也拿掉。其余一律等 Core 事件（message.deleted / presentation.deleted / approval.deleted），这里不先收起 */
    fun dropAfterGone(i: CardMenuItem) {
        when (i.method) {
            "approvals.delete" -> i.params.str("approval_id")?.let(::dropApproval)
            "messages.delete" -> i.params.str("presentation_id")?.let(::removeCardLocal) ?: i.params.str("message_id")?.let(::removeLocal)
        }
    }

    private fun removeCardLocal(pid: String) { _s.update { st -> st.copy(messages = ChatLogic.removeCard(st.messages, pid)) } }

    private fun removeLocal(mid: String) {
        streamV2.terminal(mid); streamTerminal += mid
        deletedIds += mid // 删过的消息：之后发送 / 重发不再引用它（失败气泡里的 quote 可能还没标 deleted）
        reactPending.remove(mid); reactQueued.remove(mid)
        _s.update { st ->
            st.copy(
                messages = ChatLogic.removeMessage(st.messages, mid),
                quote = st.quote?.takeIf { it.messageId != mid }, // 正在回复的那条被删：撤掉输入框上方的引用
                highlightId = st.highlightId?.takeIf { it != mid }, flashId = st.flashId?.takeIf { it != mid },
            )
        }
    }

    /** 点引用条跳回原消息（RU-Q4）：必要时往前翻页，滚过去闪 2 秒；找不到提示 */
    fun jumpTo(messageId: String) {
        val origin = _s.value
        val originMain = origin.isMain
        val originSid = origin.sessionId
        val originEpoch = origin.pageEpoch
        val request = beginLocateRequest()
        fun onOrigin(): Boolean = ChatLogic.locateRequestStillOn(_s.value, originMain, originSid, originEpoch, request, locateSeq)
        viewModelScope.launch {
            if (!onOrigin()) return@launch
            var guard = 0
            while (_s.value.messages.none { it.id == messageId } && guard++ < 20) {
                if (!onOrigin()) return@launch
                if (!loadOlderNow(originMain, originSid, originEpoch, request)) break
                if (!onOrigin()) return@launch
            }
            if (!onOrigin()) return@launch
            if (_s.value.messages.none { it.id == messageId }) {
                if (onOrigin()) _toast.tryEmit(tr(R.string.msg_not_found))
                return@launch
            }
            _s.update { ChatLogic.applyQuoteFlash(it, originMain, originSid, originEpoch, request, locateSeq, messageId, clear = false) }
            if (!onOrigin()) return@launch
            kotlinx.coroutines.delay(2000)
            _s.update { ChatLogic.applyQuoteFlash(it, originMain, originSid, originEpoch, request, locateSeq, messageId, clear = true) }
        }
    }

    /** 点卡上的一项。onDone：这一下有了结果（成功 / 失败）——手机任务卡用它把按钮上「正在送」的转圈收掉 */
    fun selectOption(p: Presentation, index: Int, onDone: (Boolean) -> Unit = {}) {
        if (p.selectedText != null) return
        val text = p.options.getOrNull(index) ?: return
        // 手机任务卡上的按钮也过主模型（M49）：卡在主模型把动作送进任务之后才变成已选（Core 推 delta.presentation），点的这一下不自己画成已选，失败了仍可点
        val phoneCard = p.data.obj("phone")?.str("run_id") != null
        // 普通选项卡回复中本来就置灰（cards-widgets §4.3，按钮自己 disabled）；手机任务卡的按钮不随这一轮忙不忙关掉：
        // 手机任务常常在后台跑，聊天正在写回复时它问的一句话照样得能答（BUG-47 里点了没反应就是这个 return 吞的）。
        // 忙时这一下由 Core 定去向（并进当前这一轮 / 排队，ack 带 message_id 与 queued），不在这里静默丢掉。
        if (!phoneCard && _s.value.turnActive) return
        val sid = _s.value.sessionId ?: mainSessionId
        val localId = "local${localSeq++}"
        val was = _s.value.turnActive
        // 普通选项卡：本地先画成待确认并插一条用户气泡；手机卡这一下不一定新起一条用户消息（并进当前这一轮时没有新气泡），先不画，按 ack 对账
        _s.update { st -> if (phoneCard) st.copy(turnActive = true)
            else st.copy(messages = ChatLogic.selectOption(st.messages, p.id, index, text) + ChatMsg(localId, "user", text), turnActive = true) }
        viewModelScope.launch {
            runCatching { g.client.request("chat.option.select", ChatLogic.optionParams(sid, p, index)) }
                .onSuccess { r ->
                    if (!phoneCard) r.obj("state")?.let { st -> _s.update { it.copy(messages = ChatLogic.applyPresentation(it.messages, null, p.copy(state = st), true)) } }
                    _s.update { st -> settleLocal(st, localId, r, text) }
                    onDone(true)
                }
                .onFailure { e ->
                    _s.update { st -> st.copy(turnActive = was, error = cardError(e),
                        messages = (if (phoneCard) st.messages else revertCard(st.messages, p.id, e)).filterNot { it.id == localId }) }
                    onDone(false)
                }
        }
    }

    /** 乐观气泡与 Core 的回执对账（BUG-47，CONTRACT「chat.option.select」）：回执稳定带 message_id，忙时另带 queued。
     *  - queued：这句话排在 Core 的排队列表里、不在聊天里 → 本地气泡换成排队那一行（轮到时 Core 发 dequeued 再挪进聊天）；
     *  - 落了库：换成 Core 的 message_id（之后 delta.message_start 认得出是同一条，不再多一条一模一样的气泡；正文以 Core 回的为准，打码后可能和本地那份不同）；
     *  - 没落成一条消息（并进当前这一轮）：本地那条撤掉，不留假气泡。 */
    private fun settleLocal(st: ChatState, localId: String, r: JsonObject, text: String): ChatState {
        val mid = r.str("message_id")
        val body = r.str("text") ?: st.messages.firstOrNull { it.id == localId }?.text ?: text
        if (r.bool("queued") == true && mid != null) return st.copy(
            messages = st.messages.filterNot { it.id == localId },
            queue = if (st.queue.any { it.id == mid }) st.queue else st.queue + QueuedMsg(mid, body),
        )
        if (mid == null) return st.copy(messages = st.messages.filterNot { it.id == localId })
        if (st.messages.any { it.id == mid }) return st.copy(messages = st.messages.filterNot { it.id == localId })
        return st.copy(messages = st.messages.map { if (it.id == localId) it.copy(id = mid, text = body) else it })
    }

    /** 卡上打的字当回答（Core 的 data.free_input，chat.option.select 的 {presentation_id, text} 形态，CONTRACT「chat.option.select」）：
     *  乐观插一条用户气泡 → 发请求。卡上的「已答」只认 Core（delta.presentation，或 ack 里带回的 state）：本地不写 selectedText，
     *  自由输入本来就没有可点的项，本地写会让「已答」先于服务端出现、失败了还得猜怎么退。
     *  失败：already_selected 时 Core 已推了服务端 state，不回滚成可选；其余回滚本地气泡、按错误码出文案。
     *  返回 false 让卡上的输入框把这句字放回去（同 web），不用重打。 */
    suspend fun selectOptionText(p: Presentation, text: String): Boolean {
        val t = text.trim()
        if (t.isEmpty() || p.selectedText != null || _s.value.turnActive) return false
        val sid = _s.value.sessionId ?: mainSessionId
        val localId = "local${localSeq++}"
        _s.update { st -> st.copy(messages = st.messages + ChatMsg(localId, "user", t), turnActive = true) }
        return runCatching { g.client.request("chat.option.select", ChatLogic.optionTextParams(sid, p, t)) }
            .onSuccess { r ->
                r.obj("state")?.let { st -> _s.update { it.copy(messages = ChatLogic.applyPresentation(it.messages, null, p.copy(state = st), true)) } }
                _s.update { st -> settleLocal(st, localId, r, t) } // 同 selectOption：按 message_id / queued 对账，不靠正文碰巧一样
            }
            .onFailure { e ->
                _s.update { st -> st.copy(turnActive = false, error = cardError(e), messages = revertCard(st.messages, p.id, e).filterNot { it.id == localId }) }
            }
            .isSuccess
    }

    /** 清单卡点一项（cards-widgets §5.3）：乐观打勾 → chat.list.select；失败回滚，按错误码出文案 */
    fun selectList(p: Presentation, index: Int, text: String) {
        if (p.selectedIndex != null || _s.value.turnActive) return
        val sid = _s.value.sessionId ?: mainSessionId
        val localId = "local${localSeq++}"
        _s.update { st -> st.copy(messages = ChatLogic.selectOption(st.messages, p.id, index, text) + ChatMsg(localId, "user", text), turnActive = true) }
        viewModelScope.launch {
            runCatching { g.client.request("chat.list.select", jsonOf("session_id" to sid, "presentation_id" to p.id, "index" to index + 1)) }
                .onSuccess { r ->
                    r.obj("state")?.let { st -> _s.update { it.copy(messages = ChatLogic.applyPresentation(it.messages, null, p.copy(state = st), true)) } }
                    _s.update { st -> settleLocal(st, localId, r, text) } // 同 selectOption：ack 带 message_id / queued
                }
                .onFailure { e -> _s.update { st -> st.copy(turnActive = false, error = cardError(e), messages = revertCard(st.messages, p.id, e).filterNot { it.id == localId }) } }
        }
    }

    /** 简报卡打开（cards-widgets §7.4）：只记一笔，失败不打扰 */
    fun letterOpened(pid: String) {
        viewModelScope.launch { runCatching { g.client.request("presentations.opened", jsonOf("presentation_id" to pid)) } }
    }

    fun fileOpened(pid: String, artifactId: String, ok: Boolean) {
        val params = jsonOf("presentation_id" to pid, "artifact_id" to artifactId, "ok" to ok)
        viewModelScope.launch { runCatching { g.client.request("presentations.opened", params) } }
    }

    /** 选项 / 清单操作失败：already_selected 时别处已经选过，Core 先推了 delta.presentation（服务端 state），不回滚成可选（CONTRACT） */
    private fun revertCard(msgs: List<ChatMsg>, presId: String, e: Throwable): List<ChatMsg> =
        if ((e as? dev.yoli.pam.net.RpcException)?.code == "already_selected") msgs else ChatLogic.revertOption(msgs, presId)

    /** 选项 / 清单操作失败的用户文案（§4.4）：按 Core 错误码；already_selected 不提示（卡片随 delta.presentation 刷新） */
    private fun cardError(e: Throwable): String? = when ((e as? dev.yoli.pam.net.RpcException)?.code) {
        "already_selected" -> null
        "busy" -> tr(R.string.card_err_busy)
        "not_found" -> tr(R.string.card_err_gone)
        else -> tr(R.string.card_err_retry)
    }

    /** 停止（A:chat-status S07）：状态行、三点、活动行立刻收起；chat.cancel 失败时恢复「努力工作中」并给一行「没停下来，再试一次」，不弹原始报错。
     *  一轮还没写出任何文字就停下：用户消息下写「已停止」（只在本次会话内）。 */
    fun stop() {
        val origin = _s.value
        val originMain = origin.isMain
        val originSid = origin.sessionId
        val originEpoch = origin.pageEpoch
        // 停止键按了就一定要有结果：会话 id 还没解析出来时主聊天按 Core 的别名 main 发；新旁聊连 id 都没有，直接提示没停下（0.3.9.1 冒烟 A6）
        val sid = ChatLogic.stopTarget(origin.sessionId, mainSessionId, origin.isMain)
            ?: return _s.update { if (ChatLogic.samePageOrigin(it, originMain, originSid, originEpoch)) it.copy(stopFailed = true) else it }
        val request = ++stopRequestSeq
        val before = origin.messages
        val lastUser = before.lastOrNull { it.role == "user" }
        val silent = lastUser != null && before.dropWhile { it !== lastUser }.drop(1).none { it.role == "assistant" && it.text.isNotBlank() }
        // 乐观收起的那几条记下原样：失败时还原流式光标、状态和仍在跑的工具，不让「已停止」挂在还在长的气泡下面
        val marked = before.filter(ChatLogic::live).associateBy { it.id }
        stopMarked.clear()
        stopMarked += marked.keys; stopMarked += "turn:"
        _s.update { st ->
            if (!ChatLogic.samePageOrigin(st, originMain, originSid, originEpoch)) return@update st
            TurnMachine.stopped(st).copy(
                note = if (silent) StatusNote("stopped", lastUser!!.id) else null,
                messages = st.messages.map { m -> if (ChatLogic.live(m)) m.copy(streaming = false, stepping = false, status = if (m.streaming && m.role == "assistant" && m.text.isNotBlank()) "interrupted" else m.status).let { ChatLogic.stopTools(it, tr(R.string.cm_tool_stopped)) } else m })
        }
        viewModelScope.launch {
            fun stillCurrent(): Boolean = request == stopRequestSeq &&
                ChatLogic.samePageOrigin(_s.value, originMain, originSid, originEpoch)
            val params = jsonOf("session_id" to sid)
            // 刚回到前台时连接可能正在重连、或旧连接已半开（发出去石沉大海）：等连上再发；没回音就探一下连接，换上新连接后再发一次
            var r = runCatching { g.client.request("chat.cancel", params, timeoutMs = 6_000, waitConnectedMs = 5_000) }
            if (r.isFailure && stillCurrent() && "turn:" in stopMarked && ChatLogic.stopRetryable((r.exceptionOrNull() as? dev.yoli.pam.net.RpcException)?.code)) {
                g.client.probeNow()
                kotlinx.coroutines.delay(3_000)
                if (!stillCurrent()) return@launch
                if ("turn:" in stopMarked) r = runCatching { g.client.request("chat.cancel", params, timeoutMs = 6_000, waitConnectedMs = 8_000) }
            }
            if (!stillCurrent()) return@launch
            // 停完还在做的件数照回包 background 显示（这一轮一起停掉的手机 / 浏览器任务 Core 已经不计，端上不自己数）
            r.onSuccess { o ->
                if (!stillCurrent()) return@onSuccess
                stopMarked -= marked.keys; stopMarked -= "turn:"
                _s.update { st -> ChatLogic.applyStopSuccess(st, originMain, originSid, originEpoch, request == stopRequestSeq, o.long("background")?.toInt() ?: 0) }
            }
                .onFailure {
                    if (!stillCurrent()) return@onFailure
                    val ended = "turn:" !in stopMarked // 等回音期间这一轮自己结束了：不再亮回状态
                    val live = marked.keys.filter { it in stopMarked }.toSet()
                    stopMarked -= marked.keys; stopMarked -= "turn:"
                    _s.update { st -> ChatLogic.applyStopFailure(st, originMain, originSid, originEpoch, request == stopRequestSeq, marked, live, ended) }
                }
        }
    }

    /** 「这条没回复完 · 重试」：重发这条之前最近的那条用户消息 */
    fun retryAfter(m: ChatMsg) {
        val msgs = _s.value.messages
        val i = msgs.indexOfFirst { it.id == m.id }.let { if (it < 0) msgs.lastIndex else it }
        val u = msgs.subList(0, i + 1).lastOrNull { it.role == "user" } ?: return
        _s.update { it.copy(note = null, messages = it.messages.map { x -> if (x.id == m.id && x.status == "failed") x.copy(status = null) else x }) }
        retryUser(u)
    }

    /** 为聊天里已有的这句话重新开一轮（chat.retry），不再多一条一模一样的；只有真正旧 Core（unknown_method）或本地未入库才退回重发，已交付只提示刷新 */
    private fun retryUser(u: ChatMsg) {
        val s = _s.value
        if (u.id.startsWith("local") || s.isGroup) { sendRaw(u.text, u.quote, u.attachments, firstScreenId = u.firstScreenId, cmid = u.cmid ?: ChatLogic.newCmid()); return }
        val originMain = s.isMain
        val originSid = s.sessionId
        val originEpoch = s.pageEpoch
        val request = ++retryRequestSeq
        fun stillCurrent(): Boolean = request == retryRequestSeq &&
            ChatLogic.samePageOrigin(_s.value, originMain, originSid, originEpoch)
        _s.update { it.copy(turnActive = true, error = null, stopFailed = false, stopping = false) }
        viewModelScope.launch {
            runCatching { g.client.request("chat.retry", jsonOf("session_id" to (s.sessionId ?: "main"), "message_id" to u.id)) }
                .onFailure { e ->
                    if (!stillCurrent()) return@onFailure
                    val code = (e as? RpcException)?.code
                    _s.update { st -> ChatLogic.applyRetryFailure(st, originMain, originSid, originEpoch, request == retryRequestSeq) }
                    if (!stillCurrent()) return@onFailure
                    if (ChatLogic.retryResends(code)) sendRaw(u.text, u.quote, u.attachments, firstScreenId = u.firstScreenId, cmid = ChatLogic.newCmid())
                    else if (code == "delivered") {
                        loadHistory(originPageEpoch = originEpoch, originIsMain = originMain, originSessionId = originSid)
                        if (stillCurrent()) _toast.tryEmit(tr(R.string.fs_annual_delivered))
                    } else if (stillCurrent()) _toast.tryEmit(tr(R.string.q_failed)) // 不把异常原文（英文 / 内部词）弹给用户
                }
        }
    }

    /** 「换成 X」/「不换」（CONTRACT 付费来源闸门）：记住选择；换了就重试这一轮。成功返回 true */
    suspend fun answerPaid(policy: String, retry: (() -> Unit)? = null): Boolean {
        val ok = runCatching { g.client.request("models.paid_fallback.set", jsonOf("policy" to policy)) }.isSuccess
        if (ok && policy == "allow") retry?.invoke()
        return ok
    }

    fun retryLast() {
        val u = _s.value.messages.lastOrNull { it.role == "user" } ?: return
        _s.update { it.copy(note = null) }
        retryUser(u)
    }

    fun retryLoad() { _s.update { it.copy(loadFailed = false, loadFailCode = null) }; viewModelScope.launch { loadHistory() } }
    fun clearHighlight() = _s.update { it.copy(highlightId = null) }
    fun clearApprovalFocus(id: String) = _s.update { if (it.focusApprovalId == id) it.copy(focusApprovalId = null) else it }

    /** 步数上限后的「继续」 */
    fun continueTurn() = sendRaw(tr(R.string.continue_word), cmid = ChatLogic.newCmid())

    /** 审批：decision 见 CONTRACT（allow_once / allow_session / allow_always / deny / deny_session / deny_always）。
     *  optionId：点的是卡上哪一项（option_id）——规则确认卡必须带上，范围和寿命全由 Core 按那张卡解析，端上不自己拼。
     *  成功后用返回的 approval 更新状态行；已决定 / 已过期（not_pending）时重拉，不报错。 */
    fun decide(a: Approval, decision: String, body: String? = null, scope: String? = null, keep: JsonArray? = null,
               optionId: String? = null, onDone: (Boolean) -> Unit = {}) {
        val origin = _s.value
        viewModelScope.launch {
            onDone(decideNow(a, decision, body, scope = scope, keep = keep, optionId = optionId,
                originIsMain = origin.isMain, originSessionId = origin.sessionId, originPageEpoch = origin.pageEpoch))
        }
    }

    /** 卡上改写过、还没决定的正文（approval_id -> 正文）；「全部允许」按它发（cards-approval CA-14） */
    val drafts = mutableMapOf<String, String>()

    fun decideAll(list: List<Approval>, decision: String, onDone: () -> Unit = {}) {
        // 和 web 一致：每张都处理，失败的不打断后面的，最后只提示一次
        val origin = _s.value
        val originMain = origin.isMain
        val originSid = origin.sessionId
        val originEpoch = origin.pageEpoch
        viewModelScope.launch {
            var failed = 0
            for (a in list) {
                if (!ChatLogic.samePageOrigin(_s.value, originMain, originSid, originEpoch)) break
                if (!decideNow(a, decision, if (decision.startsWith("allow")) drafts[a.id] else null, quiet = true,
                        originIsMain = originMain, originSessionId = originSid, originPageEpoch = originEpoch)) failed++
            }
            if (failed > 0) {
                val message = if (failed == list.size) tr(R.string.apr_failed) else tr(R.string.apr_failed_some_fmt, failed)
                _s.update { ChatLogic.applyErrorForPage(it, originMain, originSid, originEpoch, true, message) }
            }
            onDone()
        }
    }

    /** 卡片上的一句提示（和出错提示走同一处） */
    fun toast(msg: String) = _s.update { it.copy(error = msg) }

    private suspend fun decideNow(a: Approval, decision: String, body: String?, quiet: Boolean = false, scope: String? = null, keep: JsonArray? = null,
                                  optionId: String? = null, originIsMain: Boolean = _s.value.isMain,
                                  originSessionId: String? = _s.value.sessionId, originPageEpoch: Long = _s.value.pageEpoch): Boolean {
        fun onOrigin(st: ChatState = _s.value): Boolean =
            ChatLogic.samePageOrigin(st, originIsMain, originSessionId, originPageEpoch)
        val pairs = mutableListOf<Pair<String, Any?>>("approval_id" to a.id, "decision" to decision)
        if (body != null) pairs += "body" to body
        if (scope != null) pairs += "scope" to scope // 工作流「始终允许这个工作流」：scope=workflow
        if (keep != null) pairs += "keep" to keep
        if (optionId != null) pairs += "option_id" to optionId // 卡上实际点的那一项：规则确认卡靠它，端上不再拼 scope / lifetime
        val r = runCatching { g.client.request("approval.decide", jsonOf(*pairs.toTypedArray())) }
        r.onSuccess { o ->
            if (onOrigin()) drafts.remove(a.id)
            o.obj("approval")?.let(::toApproval)?.let { approval ->
                _s.update { ChatLogic.applyApprovalDecisionForPage(it, originIsMain, originSessionId, originPageEpoch, true, approval) }
            }
        }
        var settled = false
        r.exceptionOrNull()?.let { e ->
            if (!onOrigin()) return@let
            val code = (e as? dev.yoli.pam.net.RpcException)?.code
            if (code == "not_pending") loadApprovals(originIsMain = originIsMain, originSessionId = originSessionId, originPageEpoch = originPageEpoch)
            else {
                // 本地超时 / 掉线：Core 可能已经批了（approval.decide 不能盲重发），先对账；对不上才报失败
                settled = ApprovalRecon.resolve(e) {
                    if (!onOrigin()) null
                    else {
                        val loaded = loadApprovals(originIsMain = originIsMain, originSessionId = originSessionId, originPageEpoch = originPageEpoch)
                        if (!loaded) null
                        else {
                            val current = _s.value
                            if (onOrigin(current)) current.approvals.firstOrNull { it.id == a.id }?.status else null
                        }
                    }
                }
                if (!settled && !quiet) {
                    val error = tr(R.string.apr_failed)
                    _s.update { ChatLogic.applyErrorForPage(it, originIsMain, originSessionId, originPageEpoch, true, error) }
                }
            }
        }
        // not_pending = 已经被别处决定 / 过期，不算失败
        return r.isSuccess || settled || (r.exceptionOrNull() as? dev.yoli.pam.net.RpcException)?.code == "not_pending"
    }

    private fun mine(sid: String?, ev: Frame.Event): Boolean {
        val s = _s.value
        if (sid == null) return false
        // 主聊天只认主会话。冷启动时 sessions.list 还没回、mainSessionId 为空，hello 带 last_seq 补推的断线期间事件里别的会话排在前面，
        // 以前任何会话都认、还把 sessionId 换成它，主聊天页就成了那个会话（0.3.9.1 冒烟 A8）
        if (s.isMain) return isMainEvent(sid, mainSessionId)
        if (s.sessionId != null) return sid == s.sessionId
        // 新旁聊草稿页：只认“这条用户消息开始”的那个会话（正文和本地待发的一致）；
        // 别的会话（主聊天投递、另一条旁聊还在回）的 delta / agent.status 不认，免得把草稿页换成别的会话（sidechat S-02）
        if (!s.turnActive || ev.event != "delta.message_start" || ev.payload.str("role") != "user") return false
        val mid = ev.payload.str("message_id") ?: return false
        return ChatLogic.claimIndex(s.messages, mid, ev.payload.str("text").orEmpty()) >= 0
    }

    private fun requestStreamSnapshot(session: String, message: String) {
        val origin = _s.value
        val originMain = origin.isMain
        val originSid = origin.sessionId
        val originEpoch = origin.pageEpoch
        val request = java.util.UUID.randomUUID().toString()
        if (!streamV2.request(message, request)) return
        viewModelScope.launch {
            fun onOrigin(): Boolean = ChatLogic.requestStillOn(_s.value, originMain, originSid, originEpoch, true)
            try {
                val snapshot = g.client.request("chat.stream.snapshot", jsonOf("session_id" to session, "message_id" to message, "request_id" to request))
                if (!onOrigin()) { streamV2.requestFailed(message, request); return@launch }
                if (!streamV2.acceptsSnapshot(message, request)) return@launch
                consumeStream(snapshot)
            } catch (e: kotlinx.coroutines.CancellationException) { throw e }
            catch (e: RpcException) {
                if (!onOrigin()) { streamV2.requestFailed(message, request); return@launch }
                if (!streamV2.acceptsSnapshot(message, request)) return@launch
                streamV2.requestFailed(message, request)
                if (e.code in STREAM_GONE) { streamV2.terminal(message); streamTerminal += message; loadHistory() }
                else _s.update { ChatLogic.applyStreamErrorForPage(it, originMain, originSid, originEpoch, true, e.message) }
            }
        }
    }

    private fun consumeStream(p: JsonObject) {
        val mid = p.str("message_id") ?: return
        val sid = p.str("session_id") ?: return
        if (mid in deletedIds || mid in streamTerminal || p.str("epoch") != g.client.streamEpoch) return
        val id = StreamV2.Identity(p.str("epoch") ?: return, sid, p.str("turn_id") ?: return,
            mid, p.str("generation") ?: return)
        val result = if (p.str("type") == "stream.snapshot") {
            val request = p.str("request_id") ?: return
            if (!streamV2.acceptsSnapshot(mid, request)) return
            if (p.str("state") != "streaming") {
                streamV2.terminal(mid); streamTerminal += mid
                if (p.str("state") == "deleted") removeLocal(mid)
                else viewModelScope.launch { loadHistory() }
                return
            }
            val channels = p.obj("channels")?.mapValues { (_, value) ->
                val channel = value as? JsonObject ?: return
                StreamV2.Channel(channel.str("text") ?: return, channel.long("end") ?: return)
            } ?: return
            streamV2.snapshot(id, request, channels)
        } else {
            val request = p.str("request_id") ?: return
            if (!streamV2.acceptsSnapshot(mid, request)) return
            streamV2.append(id, p.str("channel") ?: return, p.long("start") ?: return, p.long("end") ?: return, p.str("text") ?: return)
        }
        when (result) {
            StreamV2.Result.SNAPSHOT -> requestStreamSnapshot(sid, mid)
            StreamV2.Result.IGNORE -> Unit
            StreamV2.Result.APPLIED -> updateIfExists(mid) { m ->
                val channels = streamV2.channels(mid)
                val thoughts = channels.filterKeys { it.startsWith("reasoning:") }.map { (key, channel) ->
                    val rid = key.removePrefix("reasoning:")
                    (m.reasoning.firstOrNull { it.id == rid } ?: Thought(rid, "")).copy(text = channel.text)
                }
                m.copy(text = channels["text"]?.text.orEmpty(), reasoning = thoughts, streaming = true)
            }
        }
    }

    private fun onEvent(ev: Frame.Event) {
        val p = ev.payload
        val sid = p.str("session_id")
        val ts = ev.tsMs ?: System.currentTimeMillis()
        when (ev.event) {
            "approval.requested", "approval.decided", "approval.later" -> {
                toApproval(p)?.let { putApprovals(listOf(it)) }  // 自动放行的审计事件不出卡
                return
            }
            "approval.deleted" -> { p.str("approval_id")?.let(::dropApproval); return } // 别的端删了一张已结束的审批卡：整张拿掉
            "sessions.updated" -> onSessionsUpdated(p)
            "message.reaction" -> { onReaction(p); return } // 可能落在不是当前打开的会话：找得到就改
            "message.deleted" -> { // 别的端删的也一样：在当前列表里就移除；排着的也拿掉
                p.str("message_id")?.let { mid -> streamV2.terminal(mid); streamTerminal += mid; removeLocal(mid); _s.update { st -> if (st.queue.any { it.id == mid }) st.copy(queue = st.queue.filterNot { it.id == mid }) else st }; editingGone() }
                return
            }
            "presentation.deleted" -> { p.str("presentation_id")?.let(::removeCardLocal); return } // 删了消息里的一张卡：只拿掉这张
        }
        if (!mine(sid, ev)) {
            if (ev.event == "bot_message" && sid != null && isMainEvent(sid, mainSessionId)) viewModelScope.launch { loadHistory() }
            return
        }
        signalAt = System.currentTimeMillis()
        if (_s.value.sessionId == null && sid != null) _s.update { it.copy(sessionId = sid) }
        when (ev.event) {
            "stream.frame", "stream.snapshot" -> { consumeStream(p); return }
            "brief.updated" -> { if (!_s.value.isGroup) _s.update { it.copy(brief = BriefLogic.parse(p.obj("brief"))) }; return }
            "chat.cleared" -> { applyCleared(p); return } // 任一端清的、或撤销：在线的端马上变成清空后的样子
            "chat.steer.updated" -> { // 排着的话并不并进这一轮 / 转给的任务收没收到：状态以 Core 为准，消息下的小字和托盘那一行跟着变
                val mid = p.str("message_id") ?: return
                val steer = SteerLogic.parse(p.obj("steer")) ?: return
                _s.update { st -> st.copy(
                    messages = st.messages.map { if (it.id == mid) it.copy(steer = steer) else it },
                    queue = st.queue.map { if (it.id == mid) it.copy(steer = steer.kind != null && steer.state == "queued") else it }) }
                return
            }
            "chat.queue.updated" -> { // 排队列表整份覆盖（T-019）
                val items = QueueLogic.parse(p, "items", ::parseAtts) ?: return
                _s.update { st -> val q = QueueLogic.merge(st.queue, items); val ids = q.mapTo(HashSet()) { it.id }; st.copy(queue = q, messages = st.messages.filterNot { it.id in ids }) }
                editingGone()
                return
            }
            "delta.compaction_started" -> _s.update { it.copy(compacting = true) }
            "delta.compaction_done" -> _s.update { it.copy(compacting = false) }
            "delta.message_start" -> {
                if (p.str("role") != "user") _s.update { it.copy(compacting = false) }
                val mid = p.str("message_id") ?: return
                if (p.str("role") == "user") {
                    val text = p.str("text")
                    // 排着的（T-019）：只进排队列表，不画进聊天；轮到了（dequeued）从排队列表挪到聊天末尾
                    if (p.bool("queued") == true) {
                        // 本端还没收到 ack 的那条按 client_message_id 认领（ack 丢了也去掉「没进去」）；没带编号的才按文字
                        _s.update { st ->
                            if (st.queue.any { it.id == mid }) return@update st
                            val i = st.queue.indexOfFirst { it.local && (it.cmid?.let { c -> c == mid } ?: (it.text == text)) }
                            if (i >= 0) st.copy(queue = st.queue.toMutableList().also { it[i] = it[i].copy(id = mid, local = false, error = null) })
                            else st.copy(queue = st.queue + QueuedMsg(mid, text.orEmpty(), parseAtts(p), steer = p.obj("steer") != null))
                        }
                        return
                    }
                    if (p.bool("dequeued") == true) {
                        _s.update { st ->
                            val was = st.messages.firstOrNull { it.id == mid } ?: st.queue.firstOrNull { it.id == mid }?.let {
                                ChatMsg(mid, "user", it.text, attachments = it.attachments, cmid = it.cmid, firstScreenId = it.firstScreenId)
                            }
                            val m = (was ?: ChatMsg(mid, "user", text.orEmpty())).copy(text = text ?: was?.text.orEmpty(), createdAt = ts.toString(), attachments = parseAtts(p).ifEmpty { was?.attachments.orEmpty() }, steer = SteerLogic.parse(p.obj("steer")) ?: was?.steer)
                            st.copy(queue = st.queue.filterNot { it.id == mid }, messages = st.messages.filterNot { it.id == mid } + m, turnActive = true, note = null)
                        }
                        editingGone()
                        return
                    }
                    // 用 Core 的 id 替换本地乐观消息；ack 已换过就不动；别的设备发的补一条，带附件和引用（chat-composer CC-39）
                    _s.update { st ->
                        if (st.messages.any { it.id == mid }) return@update st.copy(turnActive = true)
                        // ack 失败（断线 / 超时）后 Core 推来这条：认领并去掉「没发出去」，不留两条
                        val i = ChatLogic.claimIndex(st.messages, mid, text)
                        if (i >= 0) st.copy(messages = st.messages.toMutableList().also { it[i] = it[i].copy(id = mid, failed = false, sendError = null) }, turnActive = true)
                        else if (text != null) st.copy(messages = st.messages + ChatMsg(mid, "user", text, createdAt = ts.toString(), attachments = parseAtts(p), quote = Reactions.parseQuote(p), comm = CommState.parse(p)), turnActive = true)
                        else st.copy(turnActive = true)
                    }
                    return
                }
                if (sid != null) {
                    streamV2.begin(mid)
                    requestStreamSnapshot(sid, mid)
                }
                val bot = p.obj("meta")?.str("bot_id") ?: p.str("bot_id")
                val fix = SourceFix.parse(p.obj("meta")?.obj("source_fix"))
                upsert(mid) { it.copy(streaming = true, createdAt = it.createdAt ?: ts.toString(), botId = it.botId ?: bot, sourceFix = it.sourceFix.ifEmpty { fix }) }
                _s.update { st -> st.copy(messages = ChatLogic.stepStarted(st.messages, mid)) }
                // 后台回合（投递 / handoff）结束时补发的整条消息：只加消息，不点亮本地 turnActive（这类回合 Core 不发 working，S02-4）
                if (!(g.client.hasStatus && p.str("origin") in QUIET_ORIGINS)) _s.update { it.copy(turnActive = true) }
            }
            "delta.reasoning_done" -> {
                val mid = p.str("message_id") ?: return
                val rid = p.str("reasoning_id") ?: return
                updateIfExists(mid) { it.copy(reasoning = ChatTrace.endThought(it.reasoning, rid, p.long("step")?.toInt(), p.long("started_at"), p.long("ended_at") ?: ts, p.long("duration_ms"))) }
            }
            "turn.status" -> { _s.update { it.copy(turn = TurnInfo.of(p)) }; return }
            "delta.tool_started" -> {
                val mid = p.str("message_id") ?: return
                val tc = ToolCall(p.str("tool_call_id") ?: "t${localSeq++}", p.str("name") ?: "tool", "running", args = ChatLogic.argsText(p["args"]), startedMs = ts, web = WebStepLogic.parse(p.obj("web")), doing = ChatLogic.doing(p),
                    label = p.str("label"), step = p.long("step")?.toInt())
                upsert(mid) { ChatLogic.toolStarted(it, tc) }
            }
            "delta.tool_progress" -> { // phone.use 每走一步换一句活动行（第 3 步 · 美团 · 点了「订单」）
                val mid = p.str("message_id") ?: return
                val id = p.str("tool_call_id") ?: return
                val doing = ChatLogic.doing(p)
                // 手机任务卡：这次调用已经回了（要你选、要你批）任务也还在走，卡照样跟着变
                val card = PhoneCards.parse(p.obj("phone"))
                if (doing == null && card == null) return
                updateIfExists(mid) { m -> m.copy(tools = m.tools.map {
                    if (it.id != id) it else it.copy(doing = if (doing != null && it.status == "running") doing else it.doing, phone = card?.let { c -> PhoneCards.merge(it.phone, c) } ?: it.phone)
                }) }
            }
            "delta.tool_completed" -> {
                val mid = p.str("message_id") ?: return
                val id = p.str("tool_call_id")
                upsert(mid) { m ->
                    val st = p.str("status") ?: "ok"
                    val web = WebStepLogic.parse(p.obj("web"))
                    val exist = m.tools.any { it.id == id }
                    val card = PhoneCards.parse(p.obj("phone"))
                    val tools = if (exist) m.tools.map { if (it.id == id) it.copy(status = st, summary = p.str("summary") ?: "", endedMs = ts, web = web ?: it.web, phone = card?.let { c -> PhoneCards.merge(it.phone, c) } ?: it.phone, label = p.str("label") ?: it.label, step = it.step ?: p.long("step")?.toInt()) else it }
                    else m.tools + ToolCall(id ?: "t${localSeq++}", p.str("name") ?: "tool", st, p.str("summary") ?: "", web = web, phone = card, label = p.str("label"), step = p.long("step")?.toInt())
                    m.copy(tools = tools)
                }
            }
            "delta.presentation" -> {
                val pr = ChatLogic.parsePresentation(p, "p${localSeq++}")
                val host = p.str("host_message_id") ?: p.str("message_id")
                _s.update { st -> st.copy(messages = ChatLogic.applyPresentation(st.messages, host, pr, p.bool("update") == true)) }
            }
            "delta.message_done" -> {
                val mid = p.str("message_id") ?: return
                streamV2.terminal(mid); streamTerminal += mid
                viewModelScope.launch { loadHistory() }
                stopMarked.remove(mid)
                val full = p.str("text") // Core 回复结束后改过正文（签名 emoji 兜底）：用全文替换已流出的文本
                val q = Reactions.parseQuote(p) // 这条回复引用了较早的消息（RU-Q5）
                // status=tool_calls：这一步接着跑工具（Core 先发 message_done 再发 tool_started），活动行留着，回合结束时再收
                val src = ModelSourceLogic.parseSource(p.obj("model_source"), p.str("model")) // 这条实际由哪个来源答的
                updateIfExists(mid) { ChatLogic.messageDone(it, p.str("status")).let { m -> if (full != null) m.copy(text = full) else m }.let { m -> if (q != null) m.copy(quote = q) else m }
                    .let { m -> if (src != null) m.copy(modelSource = src) else m } }
            }
            "delta.message_patch" -> { // 终态之后的元数据改动：只改字段，不重开、不再收口
                val mid = p.str("message_id") ?: return
                val text = p.str("text")
                val status = p.str("status")
                val quote = Reactions.parseQuote(p)
                val source = ModelSourceLogic.parseSource(p.obj("model_source"), p.str("model"))
                updateIfExists(mid) { m ->
                    m.copy(text = text ?: m.text, stepping = if (status != null) status == "tool_calls" else m.stepping,
                        quote = quote ?: m.quote, modelSource = source ?: m.modelSource)
                }
            }
            "delta.turn_done" -> {
                // 后台回合（投递 / handoff）的收尾不动用户这一轮的状态
                val quiet = g.client.hasStatus && p.str("origin") in QUIET_ORIGINS
                // 停止还没回音这一轮就自己说完了（没被停下）：撤掉乐观标上的「已停止」
                if (!quiet && stopMarked.isNotEmpty()) {
                    if (p.str("status") != "cancelled") _s.update { st -> st.copy(messages = st.messages.map { if (it.id in stopMarked && it.status == "interrupted") it.copy(status = null) else it }) }
                    stopMarked.clear()
                }
                // 出错 / 被停 / 步数上限的提示统一由 ChatLogic.turnEndNote 定（CONTRACT「回合结束 → 端上提示」，同 web）；要在 turnDone 收起流式标记之前算
                // 模型调用失败时 Core 带 error_message（按类型的说明），原始错误 error 只进「详情」
                _s.update { st ->
                    val reason = p.str("error_message")?.takeIf { it.isNotBlank() }
                    val ask = if (reason != null) ModelSourceLogic.parseAsk(p.obj("paid_ask")) else null // 主力不可用、被拦在付费来源前：问「换 / 不换」
                    val (msgs, note) = ChatLogic.turnEndNote(st.messages, p.str("status"), p.str("how"), quiet, st.note,
                        failReason = reason, failDetail = if (reason != null) p.str("error") else null, paidAsk = ask)
                    st.copy(messages = msgs, note = note)
                }
                if (p.str("status") == "cancelled" && !quiet) { val why = tr(R.string.cm_tool_stopped); _s.update { st -> st.copy(messages = st.messages.map { if (ChatLogic.live(it)) ChatLogic.stopTools(it, why) else it }) } }
                _s.update { st -> TurnMachine.turnDone(st, quiet) }
                // 会话忙没发出去的那条：这一轮说完了，改成可以重发（E27）
                if (!quiet) { val busy = tr(R.string.cm_busy); _s.update { st -> st.copy(messages = st.messages.map { if (it.sendError == busy) it.copy(sendError = tr(R.string.cc_failed)) else it }) } }
                // 通知里回复等非本页发起的轮次：以 Core 历史为准补齐用户消息
                viewModelScope.launch { loadHistory() }
            }
            "bot_message" -> viewModelScope.launch { loadHistory() }
        }
    }

    private fun upsert(mid: String, f: (ChatMsg) -> ChatMsg) {
        _s.update { st ->
            val i = st.messages.indexOfFirst { it.id == mid }
            if (i >= 0) st.copy(messages = st.messages.toMutableList().also { it[i] = f(it[i]) })
            else st.copy(messages = st.messages + f(ChatMsg(mid, "assistant", "", streaming = true)))
        }
    }

    private fun updateIfExists(mid: String, f: (ChatMsg) -> ChatMsg) {
        _s.update { st -> st.copy(messages = st.messages.map { if (it.id == mid) f(it) else it }) }
    }

    fun clearError() = _s.update { it.copy(error = null) }

    companion object {
        private const val SESSION_BATCH = 30
        const val PAGE = 30; const val DRAFT_KEY = "new-side" /* 新旁聊草稿页的输入框 / 附件键 */
        /** Core 主会话的固定 id（agent.MAIN）；sessions.list 回来前就靠它认主聊天 */
        const val MAIN_ALIAS = "main"
        /** chat.stream.snapshot 回这些码：流已不存在或不属于本连接，以持久历史为准 */
        val STREAM_GONE = setOf("not_found", "forbidden", "unauthorized", "stream_client_required")
        fun isMainEvent(sid: String, mainSessionId: String?): Boolean = sid == MAIN_ALIAS || sid == mainSessionId
    }
}
