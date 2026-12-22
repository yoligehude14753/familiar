// 聊天的纯逻辑（不依赖 Android，单元测试直接覆盖）：消息模型、选项卡选中归并、presentation 更新、
// 历史分页合并、未读计数、工具耗时、单条消息删除。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.tr

import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import dev.yoli.pam.proto.text
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull

data class ToolCall(
    val id: String, val name: String, val status: String, val summary: String = "",
    val args: String? = null, val startedMs: Long? = null, val endedMs: Long? = null,
    val web: WebInfo? = null, // 联网步骤（CONTRACT「联网步骤」）：搜了什么 / 打开哪个网址
    val doing: String? = null, // 命令类工具在哪台设备上跑什么、第几次（delta.tool_started.doing，Core 已按语言写好）；旧 Core 不带
    val phone: PhoneCardInfo? = null, // phone.use 那件手机任务此刻的卡（delta.tool_progress / tool_completed / chat.history 的 phone，PhoneCardLogic）
    val label: String? = null, // Core 写好的一句人话（进行中「正在读 xx」/ 完成后「读了 xx」，CONTRACT「思考过程与步骤」）；旧 Core 不带
    val step: Int? = null, // 这一轮里第几步（和思考块对齐排序）
) {
    /** 只有本端看到 started 与 completed 两个事件时才有耗时；历史消息没有时间戳。 */
    val durationMs: Long? get() = if (startedMs != null && endedMs != null && endedMs >= startedMs) endedMs - startedMs else null
}

data class Presentation(val id: String, val kind: String, val data: JsonObject, val state: JsonObject? = null,
                        val menu: List<CardMenuItem>? = null) { // menu：Core 声明的「⋯」菜单（CardMenuLogic）；null = 老 Core / 流式刚出的卡，回退旧规则
    val selectedText: String? get() = state?.str("selectedText")
    val selectedIndex: Int? get() = state?.str("selectedIndex")?.toIntOrNull()
    /** 保留原序号供选中回传。无文案的对象不应把内部 JSON 当成按钮文字。 */
    val options: List<String> get() = (data["options"] as? JsonArray).orEmpty().map {
        when (it) {
            is JsonObject -> it.str("text").orEmpty()
            is JsonPrimitive -> if (it.isString) it.content else ""
            else -> ""
        }
    }
}

/** 消息来自哪个目标（chat.history 的 goal）：title 是目标现在的名字，目标删了为 null、gone=true */
/** 标签里这件事上面的一层（label.chain，从大到小）：归出来的大事带 nodeId（点了去目标页那一组），任务挂着的目标带 goalId */
data class LabelUp(val name: String, val nodeId: String? = null, val goalId: String? = null)

/** Familiar 自己发起的消息顶上的标签（chat.history 的 label，Core msg_label.py）：哪一类 · 整条链 › 哪一件 · 状态 · 来路 · 点了去哪。文字由 Core 按语言拼好，端上只管画和点 */
data class MsgLabel(
    val kind: String, val cat: String, val title: String? = null, val status: String? = null, val tone: String = "", val from: String? = null,
    val openType: String? = null, val openId: String? = null, val openRun: String? = null, val text: String = "",
    val chain: List<LabelUp> = emptyList(),
    val mute: String? = null, val muted: Boolean = false, // 「这类事以后不用管」那个选项的文字（Core 给，不是卡的主动消息才有）；muted = 他点过、现在还生效
)

data class ChatMsg(
    val id: String,
    val role: String,
    val text: String,
    val streaming: Boolean = false,
    // 这一步正文已写完（message_done status=tool_calls）、工具还在跑：活动行看它，不出流式光标；回合结束 / 停止 / 下一步开始时清掉。历史里恒为 false
    val stepping: Boolean = false,
    val tools: List<ToolCall> = emptyList(),
    val presentations: List<Presentation> = emptyList(),
    val taskId: String? = null,
    val taskTitle: String? = null, // 定时任务结果消息：任务现在的名字（任务删了为 null）
    val label: MsgLabel? = null, // Familiar 自己发起的消息（目标推进的话、主动卡、定时任务 / 跟进 / 提醒的结果）顶上的标签；没有就不画
    val runId: String? = null,
    val createdAt: String? = null,
    val failed: Boolean = false,
    val forked: Boolean = false, // session.fork 从来源会话复制来的（sidechat S-13）
    // 心情与引用（B:react-ui / B:react-core）：reactions 每方最多一个；quote 只来自 reply_to 对象或本地发出时带的引用
    val reactions: List<Reaction> = emptyList(),
    val quote: MsgQuote? = null,
    val reactLive: Long = 0L, // 实时到达的心情时间戳，只用于播落地动画
    val attachments: List<dev.yoli.pam.net.Uploads.Attachment> = emptyList(), // 用户附件（chat-composer §2.19）
    // chat-messages：被停下 / 出错留下的半截（interrupted / failed，chat.history.status）；主动推送 / 定时任务结果（source，只用于断开分组）；
    // 发送失败的错误码（busy / failed，不存原始报错）
    val status: String? = null,
    val source: String? = null,
    val sendError: String? = null,
    val noResend: Boolean = false, // 发送失败且重发也没用（正文超长）：气泡下只显示 sendError，不接「重发」
    val reasoning: List<Thought> = emptyList(), // 这一步模型的思考（delta.reasoning / chat.history reasoning[]，ChatTraceLogic）
    val failReason: String? = null, // 回复出错时 Core 给的说明（delta.turn_done.error_message：连不上服务商 / key 不对 …），只在本次会话里有
    val failDetail: String? = null, // 原始错误，收在「详情」
    val modelSource: ModelSource? = null, // 实际答这条的模型来源（delta.message_done / chat.history 的 model_source）
    val paidAsk: PaidAsk? = null, // 主力不可用、被拦在付费来源前：失败说明（或后台提示消息）旁给「换 / 不换」
    val turnError: TurnError? = null, // 用户消息上：这一轮模型调用失败的说明和「换 / 不换」（chat.history 的 turn_error，刷新后照样挂出来）
    val sourceFix: List<String> = emptyList(), // 输入来源断了、Core 修不好的那条提示（meta.source_fix）：修复入口 notification_access / app_permissions
    val botId: String? = null, // 群聊里这条是哪个 Bot 发的（groups：chat.history 的 bot_id / delta.message_start 的 meta.bot_id）
    val comm: CommMeta? = null, // 别的会话送来的消息（session_comm：origin=comm / comm_idle 带的 meta.comm）
    // 本端发出时生成的 client_message_id（CONTRACT chat.stream）：ack 丢了重发同一个，Core 去重；推送 / 重拉按它认领本地气泡，不按文字
    val cmid: String? = null,
    // 首屏专用触发身份（尤其年报一元入口）：失败气泡 / 重发原样带回，不能静默降成普通消息
    val firstScreenId: String? = null,
    val steer: SteerInfo? = null, // 这句话并进了正在跑的这一轮（kind=turn）或转给了在途手机 / 浏览器任务：气泡下按状态写小字（SteerLogic.note）
    // 清空对话（chat.clear）：清空前的消息；kept = 清空前还没办完的事，清空后照样排在最上面
    val cleared: Boolean = false,
    val kept: Boolean = false,
) {
    val local get() = id.startsWith("local")
    /** 能点心情 / 回复：要有 Core 给的稳定 id（本地乐观、斜杠命令结果、合成 id 都不行） */
    val stable get() = !local && !Regex("h\\d+").matches(id) && !id.contains(':')
    val userReaction get() = reactions.firstOrNull { it.by == "user" }?.emoji
    val assistantReaction get() = reactions.firstOrNull { it.by == "assistant" }?.emoji
    /** 每方表情的落地动画色组：Core 给的 reactions[].tone */
    val userTone get() = reactions.firstOrNull { it.by == "user" }?.tone
    val assistantTone get() = reactions.firstOrNull { it.by == "assistant" }?.tone
    /** 引用：结构化的优先；用户旧消息正文「> …\n\n」拆出来画引用条（不可点） */
    val shownQuote: MsgQuote? get() = quote ?: if (role == "user") Reactions.legacy(text)?.let { MsgQuote(null, null, it.first) } else null
    /** 要画的正文：带主动出口卡（proactive_card）的助手消息不画（CONTRACT：正文只给推送和不支持卡的端，卡上已有同样的话），复制 / 删除 / 引用跟着为空 */
    val body: String get() = when {
        role == "user" && quote == null -> Reactions.legacy(text)?.second ?: text
        ChatLogic.cardOnly(this) -> ""
        else -> text
    }
}

object ChatLogic {
    /** 审批卡按 Core 的列表对账（S10-F2）：列表里的按 id 覆盖本地；本地还显示待批、属于这次列表范围（inScope）、列表里却没有的，
     *  说明断线期间在别处决定或删掉了，拿掉，不再留一张能点的卡。只在 approvals.list 请求成功时调用（失败不能当成空列表） */
    fun reconcileApprovals(local: List<Approval>, fresh: List<Approval>, inScope: (Approval) -> Boolean): List<Approval> {
        val ids = fresh.mapTo(HashSet()) { it.id }
        val m = LinkedHashMap<String, Approval>()
        local.filterNot { it.status == "pending" && it.id !in ids && inScope(it) }.forEach { m[it.id] = it }
        fresh.forEach { m[it.id] = it }
        return m.values.sortedBy { it.createdAt }
    }

    /** 拉历史回来时还停在发请求的那个会话上。主聊天 id 还没拿到时 sessionId 也是 null，要连 isMain 一起比，
     *  不然换到新旁聊草稿页之后，前一个会话迟到的结果（成功或失败）会落到草稿页上 */
    fun stillOn(sessionId: String?, isMain: Boolean, askedId: String?, askedMain: Boolean): Boolean = sessionId == askedId && isMain == askedMain
    /** 回执只对账发起发送时的同一页面实例：pageEpoch 区分两次新旁聊草稿，页面存活期间补回真实 sid/主聊填 id 都不改变页身份。 */
    fun samePageGeneration(current: ChatState, originPageEpoch: Long, originIsMain: Boolean): Boolean =
        current.pageEpoch == originPageEpoch && current.isMain == originIsMain

    /** 生产发送失败回调的唯一状态变换：所有写入先按发起页面代次隔离，旧页失败不能清忙闲/插队列/恢复超长正文。 */
    fun applySendFailure(st: ChatState, originPageEpoch: Long, originIsMain: Boolean, text: String, msg: String,
                         localId: String, queued: Boolean, restoreText: Boolean, dead: Boolean, wasTurnActive: Boolean): ChatState {
        if (!samePageGeneration(st, originPageEpoch, originIsMain)) return st
        if (queued) return st.copy(prefill = if (restoreText) text else st.prefill,
            queue = if (restoreText) st.queue.filterNot { it.id == localId }
                else st.queue.map { if (it.id == localId) QueueLogic.failedItem(it, msg, retryable = !dead) else it })
        return st.copy(turnActive = if (wasTurnActive) st.turnActive else false,
            prefill = if (restoreText) text else st.prefill,
            messages = st.messages.map { if (it.id == localId) failedMessage(it, msg, noResend = dead) else it })
    }

    /** 历史回包只允许写回发起请求的页面实例（A→B→A 后旧 A 回包即使 SID 相同也不是同一页）。 */
    fun historyStillOn(current: ChatState, main: Boolean, sid: String?, originPageEpoch: Long): Boolean =
        current.pageEpoch == originPageEpoch && current.isMain == main &&
            stillOn(if (main) null else current.sessionId, current.isMain, sid, main)

    fun samePageOrigin(current: ChatState, originIsMain: Boolean, originSessionId: String?, originPageEpoch: Long): Boolean {
        if (!samePageGeneration(current, originPageEpoch, originIsMain)) return false
        if (originIsMain || originSessionId == null) return true
        return current.sessionId == originSessionId
    }

    /** 异步回包落地前同时核对发起页（pageEpoch + 页面身份）和该页内的请求代次。 */
    fun requestStillOn(current: ChatState, originIsMain: Boolean, originSessionId: String?, originPageEpoch: Long,
                       requestCurrent: Boolean): Boolean =
        requestCurrent && samePageOrigin(current, originIsMain, originSessionId, originPageEpoch)

    /** 多轮 locate / 审批定位 / 引用跳转共享最新请求序号；只有最新请求且仍在发起页，才可继续落地或提示。 */
    fun locateRequestStillOn(current: ChatState, originIsMain: Boolean, originSessionId: String?, originPageEpoch: Long,
                             request: Long, latest: Long): Boolean =
        requestStillOn(current, originIsMain, originSessionId, originPageEpoch, request == latest)

    /** /fork 结果只在发起 fork 的原页继续打开；页面已切走时返回 null，Core 已建好的分支只留在 Core。 */
    fun forkBranchOnOrigin(current: ChatState, originIsMain: Boolean, originSessionId: String?, originPageEpoch: Long,
                           branchSid: String?): String? =
        branchSid?.takeIf { it.isNotBlank() && samePageOrigin(current, originIsMain, originSessionId, originPageEpoch) }

    data class ForkPage(val sessionId: String, val pageEpoch: Long)

    /** openSession 同步切页后记下实际打开的分支页身份；不是该旁聊页时不建立接续凭据。 */
    fun openedForkPage(current: ChatState, branchSid: String, openedPageEpoch: Long = current.pageEpoch): ForkPage? =
        if (historyStillOn(current, false, branchSid, openedPageEpoch)) ForkPage(branchSid, openedPageEpoch) else null

    /** openSession.join() 返回后仍停在刚打开的那一代分支页，才能更新标题 / 发送 /fork 后的话。 */
    fun forkStillOpened(current: ChatState, page: ForkPage): Boolean =
        historyStillOn(current, false, page.sessionId, page.pageEpoch)

    fun applyForkTitle(current: ChatState, page: ForkPage, title: String): ChatState =
        if (!forkStillOpened(current, page)) current else current.copy(title = title.ifBlank { current.title })

    /** 全局审批事件合并；定位请求带 expectedEpoch 时只允许落到指定页代。 */
    fun mergeApprovals(current: ChatState, all: List<Approval>, expectedEpoch: Long? = null): ChatState {
        if (expectedEpoch != null && current.pageEpoch != expectedEpoch) return current
        if (all.isEmpty()) return current
        val merged = LinkedHashMap(current.approvals.associateBy { it.id })
        all.forEach { merged[it.id] = it }
        return current.copy(approvals = merged.values.sortedBy { it.createdAt })
    }

    /** 审批决定成功回包的卡只合并到发起页；旧页迟到不改当前页状态。 */
    fun applyApprovalDecisionForPage(current: ChatState, originIsMain: Boolean, originSessionId: String?, originPageEpoch: Long,
                                     requestCurrent: Boolean, approval: Approval): ChatState =
        if (!requestStillOn(current, originIsMain, originSessionId, originPageEpoch, requestCurrent)) current
        else mergeApprovals(current, listOf(approval), originPageEpoch)

    /** 审批失败等页面提示只允许写回发起页；旧页迟到不覆盖当前页 error。 */
    fun applyErrorForPage(current: ChatState, originIsMain: Boolean, originSessionId: String?, originPageEpoch: Long,
                          requestCurrent: Boolean, error: String?): ChatState =
        if (!requestStillOn(current, originIsMain, originSessionId, originPageEpoch, requestCurrent)) current
        else current.copy(error = error)

    /** approvals.list 回包：主聊 sessionId 从 null 补成真实 id 仍是同一页，只按发起页与请求代次落地。 */
    fun applyApprovalsForPage(current: ChatState, originIsMain: Boolean, originSessionId: String?, originPageEpoch: Long,
                              requestCurrent: Boolean, fresh: List<Approval>, inScope: (Approval) -> Boolean): ChatState {
        if (!requestStillOn(current, originIsMain, originSessionId, originPageEpoch, requestCurrent)) return current
        return current.copy(approvals = reconcileApprovals(current.approvals, fresh, inScope))
    }

    /** brief.get 回包同样按发起页判断，避免主聊补 id 被 strict SID 当旧回包丢掉。 */
    fun applyBriefForPage(current: ChatState, originIsMain: Boolean, originSessionId: String?, originPageEpoch: Long,
                          requestCurrent: Boolean, brief: Brief?): ChatState =
        if (!requestStillOn(current, originIsMain, originSessionId, originPageEpoch, requestCurrent)) current
        else current.copy(brief = brief)

    /** locate 翻清空前历史前的页面重置；旧定位或已切页时保持当前页原样。 */
    fun resetLocateWide(current: ChatState, originIsMain: Boolean, originSessionId: String?, originPageEpoch: Long,
                        requestCurrent: Boolean): ChatState {
        if (!requestStillOn(current, originIsMain, originSessionId, originPageEpoch, requestCurrent)) return current
        return current.copy(wide = true, messages = emptyList(), hasMore = true)
    }

    /** 引用跳转的闪烁 / 延时清除只作用于发起页的同一条消息，且仍须是最新定位请求。 */
    fun applyQuoteFlash(current: ChatState, originIsMain: Boolean, originSessionId: String?, originPageEpoch: Long,
                        request: Long, latest: Long, messageId: String, clear: Boolean): ChatState {
        if (!locateRequestStillOn(current, originIsMain, originSessionId, originPageEpoch, request, latest)) return current
        if (!clear) return current.copy(flashId = messageId)
        return if (current.flashId == messageId) current.copy(flashId = null) else current
    }

    /** locate / locateApproval 的终态写入：旧请求不得改当前页的 highlight、审批焦点或 error。 */
    fun finishLocate(current: ChatState, originIsMain: Boolean, originSessionId: String?, originPageEpoch: Long,
                     requestCurrent: Boolean, highlightId: String? = null, focusApprovalId: String? = null,
                     error: String? = null): ChatState {
        if (!requestStillOn(current, originIsMain, originSessionId, originPageEpoch, requestCurrent)) return current
        var next = current
        if (highlightId != null) next = next.copy(highlightId = highlightId)
        if (focusApprovalId != null) next = next.copy(focusApprovalId = focusApprovalId)
        if (error != null) next = next.copy(error = error)
        return next
    }

    /** 分页 chat.history 回包：只落到发起页；主聊 null→main 归一仍收口 loadingOlder。 */
    fun applyOlderResult(current: ChatState, originIsMain: Boolean, originSessionId: String?, originPageEpoch: Long,
                         requestCurrent: Boolean, older: List<ChatMsg>, ok: Boolean, cut: Boolean): ChatState {
        if (!requestStillOn(current, originIsMain, originSessionId, originPageEpoch, requestCurrent)) return current
        if (!ok) return current.copy(loadingOlder = false)
        val next = ChatClear.keptFirst(prependOlder(current.messages, older))
        return current.copy(messages = next, loadingOlder = false,
            hasMore = !cut && hasOlder(older.size, next.size > current.messages.size))
    }

    /** 流快照的普通错误只落到发起页，旧页错误不覆盖新页。 */
    fun applyStreamErrorForPage(current: ChatState, originIsMain: Boolean, originSessionId: String?, originPageEpoch: Long,
                                requestCurrent: Boolean, error: String?): ChatState =
        applyErrorForPage(current, originIsMain, originSessionId, originPageEpoch, requestCurrent, error)

    /** chat.retry 失败只收起发起页的乐观 turnActive，不在新页触发重发 / 提示。 */
    fun applyRetryFailure(current: ChatState, originIsMain: Boolean, originSessionId: String?, originPageEpoch: Long,
                          requestCurrent: Boolean): ChatState =
        if (!requestStillOn(current, originIsMain, originSessionId, originPageEpoch, requestCurrent)) current
        else current.copy(turnActive = false)

    /** sessions.list 核对只收口发起页；旧页的 idle 不清新页的忙闲与流式状态。 */
    fun applyVerifiedForPage(current: ChatState, originIsMain: Boolean, originSessionId: String?, originPageEpoch: Long,
                             coreActivity: String?, background: Int): ChatState =
        if (!samePageOrigin(current, originIsMain, originSessionId, originPageEpoch)) current
        else TurnMachine.verified(current, coreActivity, background)

    /** chat.cancel 成功只收发起页的停止态，不让旧页回包清掉新页的忙碌。 */
    fun applyStopSuccess(current: ChatState, originIsMain: Boolean, originSessionId: String?, originPageEpoch: Long,
                         requestCurrent: Boolean, background: Int): ChatState =
        if (!requestStillOn(current, originIsMain, originSessionId, originPageEpoch, requestCurrent)) current
        else current.copy(stopping = false, activity = "idle", background = background)

    /** chat.cancel 失败只还原发起页乐观收起的消息与忙碌态；旧页 / 旧请求不碰当前页。 */
    fun applyStopFailure(current: ChatState, originIsMain: Boolean, originSessionId: String?, originPageEpoch: Long,
                         requestCurrent: Boolean, marked: Map<String, ChatMsg>, live: Set<String>,
                         ended: Boolean): ChatState {
        if (!requestStillOn(current, originIsMain, originSessionId, originPageEpoch, requestCurrent)) return current
        if (ended) return current.copy(stopping = false, note = null)
        return current.copy(stopping = false, turnActive = true, stopFailed = true, note = null, messages = current.messages.map { m ->
            val o = marked[m.id] ?: return@map m
            if (m.id !in live) m.copy(status = o.status)
            else m.copy(streaming = o.streaming, stepping = o.stepping, status = o.status,
                tools = m.tools.map { t -> if (t.endedMs == null && o.tools.any { it.id == t.id && it.status == "running" }) t.copy(status = "running") else t })
        })
    }

    /** 冷启动先画上次的主聊天（ViewCache）：只放用户 / 助手消息，且一律当成已结束（上次存下来时可能正流到一半，重拉前不让它转圈） */
    fun restorable(msgs: List<ChatMsg>): List<ChatMsg> = msgs.filter { it.role == "user" || it.role == "assistant" }.map { if (it.streaming) it.copy(streaming = false) else it }

    /** 能不能把缓存放上去：还是空的主聊天、历史没拉到过（已经有内容、切去旁聊 / 草稿页、历史已回来，都不放）。
     *  主聊天的 sessionId 此时填没填（sessions.list 回没回）都一样，不看它 */
    fun canRestore(isMain: Boolean, loaded: Boolean, empty: Boolean): Boolean = isMain && !loaded && empty

    /** 整页「没加载出来」：新旁聊草稿页（还没有会话）没有历史可拉，永远不显示 */
    fun showLoadFailed(isMain: Boolean, sessionId: String?, loadFailed: Boolean, empty: Boolean): Boolean =
        loadFailed && empty && (isMain || sessionId != null)

    /** 整页「没加载出来」的原因（用户话，不出现内部词）：正在换线路重连 / 当前网络连不上 / 线上服务没响应 / 其他（通用一句）。
     *  code = 拉历史失败的错误码；conn = 此刻的连接状态；unreachable = 试过的线路全不通（App.connIssue 是 Unreachable） */
    enum class LoadFailReason { Switching, NoNetwork, ServiceSlow, Generic }

    fun loadFailReason(code: String?, conn: dev.yoli.pam.net.ConnState, unreachable: Boolean): LoadFailReason = when (conn) {
        is dev.yoli.pam.net.ConnState.Connected -> if (code == "timeout") LoadFailReason.ServiceSlow else LoadFailReason.Generic
        is dev.yoli.pam.net.ConnState.Connecting, is dev.yoli.pam.net.ConnState.Waiting, is dev.yoli.pam.net.ConnState.Idle ->
            if (unreachable) LoadFailReason.NoNetwork else LoadFailReason.Switching
        else -> LoadFailReason.Generic // 被移除 / 登录失效 / 版本不匹配：连接横幅已经在说原因
    }

    /** chat.history 重拉后把最后一轮的失败说明和「换 / 不换」挂回去（同 web turnErrorRestore，G-D26-21）：最后一条用户消息带 turn_error，
     *  它后面没有正文 → 给会话一条 failed 提示；后面是出错留下的半截 → 说明挂在那条上；后面已有正常回复（重试过）就不管 */
    fun restoreTurnError(msgs: List<ChatMsg>): Pair<List<ChatMsg>, StatusNote?> {
        val u = msgs.indexOfLast { it.role == "user" }
        val te = msgs.getOrNull(u)?.turnError ?: return msgs to null
        val tail = msgs.withIndex().lastOrNull { (i, m) -> i > u && m.role == "assistant" && m.text.isNotBlank() }
            ?: return msgs to StatusNote("failed", msgs[u].id, te.reason, te.detail, te.ask)
        if (tail.value.status != "failed") return msgs to null
        return msgs.mapIndexed { i, m ->
            if (i == tail.index) m.copy(failReason = m.failReason ?: te.reason, failDetail = m.failDetail ?: te.detail, paidAsk = m.paidAsk ?: te.ask) else m
        } to null
    }

    /** 这条还在这一轮里进行：正文在写，或正文写完、这一步的工具还在跑 */
    fun live(m: ChatMsg): Boolean = m.streaming || m.stepping

    /** duplicate 回执：Core 已经处理过这条，客户端只做权威状态对账，绝不重发。 */
    fun isDuplicateAck(ack: JsonObject): Boolean = ack.bool("duplicate") == true

    /** duplicate 后用权威 history/queue/status 恢复状态；清掉同 cmid 的本地失败/乐观壳，不让旧 queued 快照复活。 */
    fun reconcileDuplicate(
        state: ChatState, cmid: String, history: List<ChatMsg>, coreQueue: List<QueuedMsg>, status: String?, background: Int = 0,
    ): ChatState {
        val staleIds = HashSet<String>()
        state.messages.filter { it.role == "user" && (it.local || it.failed) && (it.cmid == cmid || it.id.startsWith("local")) }.forEach { staleIds.add(it.id) }
        val cleaned = state.messages.filterNot { it.id in staleIds }
        val authoritative = history.map { if (live(it)) it.copy(streaming = false, stepping = false) else it }
        val ids = authoritative.mapTo(HashSet()) { it.id }
        val cIds = authoritative.mapNotNullTo(HashSet()) { it.cmid?.takeIf { _ -> it.role == "user" } }
        val pending = cleaned.filter { it.id !in ids && it.cmid != cmid && (it.cmid == null || it.cmid !in cIds) }
        val needsApproval = status == "needs_approval"
        val working = needsApproval || status in setOf("working", "busy", "running", "background", "tool", "streaming")
        return state.copy(
            messages = authoritative + pending,
            queue = coreQueue.filter { !it.local && it.error == null },
            turnActive = working,
            activity = if (needsApproval) "needs_approval" else if (working) "working" else "idle",
            turn = if (working) state.turn else null,
            background = if (working) background else 0,
            stopping = false,
        )
    }

    /** 分组、标签和卡面按同一份内容判断。保留原始 presentations，后续增量仍可按 id 更新。 */
    fun hasCardContent(p: Presentation): Boolean = when (p.kind) {
        "proactive_card" -> DiscoveryLogic.cardItems(p.data).isNotEmpty()
        "option" -> showsFreeInput(p) || p.options.any { it.isNotBlank() }
        "generic_list" -> !p.data.str("title").isNullOrBlank() || p.data.objs("items").isNotEmpty()
        else -> true
    }

    /** 先排除空项再去重，避免占位项抢走同 id 的有效卡。 */
    fun contentCards(ps: List<Presentation>): List<Presentation> = dedupeCards(ps.filter(::hasCardContent))

    /** 有效的主动卡替代推送正文。模块关闭不改变消息内容及复制、删除规则。 */
    fun cardOnly(m: ChatMsg): Boolean = m.role != "user" && m.presentations.any { it.kind == "proactive_card" && hasCardContent(it) }

    /** 「这类事以后不用管」放在哪张卡的长按菜单里：Familiar 自己发起的消息（Core 在 label.mute 给文字）没有正文气泡时，落在第一张非选项卡上（同 web Chat.tsx 的栏）；有正文气泡的由气泡的菜单给 */
    fun muteOnCard(host: ChatMsg, p: Presentation): String? =
        host.label?.mute?.takeIf { host.role != "user" && !host.streaming && host.body.isBlank() && host.presentations.firstOrNull { x -> x.kind != "option" && hasCardContent(x) }?.id == p.id }

    /** 正在跑、要显示活动行的工具（A:chat-status S05）：nothing_to_do 不显示；浏览器执行卡已经出现时不重复（卡片有自己的副标题）。 */
    fun runningTool(m: ChatMsg): ToolCall? {
        if (!live(m)) return null
        val t = m.tools.lastOrNull { it.status == "running" } ?: return null
        if (t.name.endsWith("nothing_to_do") || t.name.endsWith("chat.react") || t.name.startsWith("avatar.")) return null // 一闪而过、不值得说的工具不出活动行；avatar.* 同 Core QUIET_TOOLS
        if (t.name.endsWith("browse") && m.presentations.any { it.kind == "browser_task" }) return null
        return t
    }

    /** 聊天列表里显示不显示：空正文的工具步只在工具跑着时出（只剩活动行） */
    fun shown(m: ChatMsg): Boolean = m.text.isNotBlank() || m.attachments.isNotEmpty() || (live(m) && (m.tools.any { it.status == "running" } || m.reasoning.any { it.endedMs == null })) || m.presentations.any(::hasCardContent) || m.failed

    /** delta.message_done：正文收尾；status=tool_calls 表示这一步接着跑工具，活动行要留着 */
    fun messageDone(m: ChatMsg, status: String?): ChatMsg = m.copy(streaming = false, stepping = status == "tool_calls")

    /** delta.tool_started：同 id 的替换；这一步在跑工具 */
    fun toolStarted(m: ChatMsg, tc: ToolCall): ChatMsg = m.copy(tools = m.tools.filterNot { it.id == tc.id } + tc, stepping = true)

    /** 被停下（本端点停止 / turn_done=cancelled）：还在跑的工具没跑完，记成 cancelled，不当成成功（K9，同 Core chat.history 与 web） */
    fun stopTools(m: ChatMsg, summary: String): ChatMsg = if (m.tools.none { stoppable(it) }) m
        else m.copy(tools = m.tools.map { if (stoppable(it)) it.copy(status = "cancelled", summary = it.summary.ifEmpty { summary }) else it })

    /** 停止键只停这一轮回复：已经派到手机上的任务（带手机任务卡）照做，卡自己显示进展和停止，不记成「没拿到结果」（R3-01，同 web） */
    private fun stoppable(t: ToolCall): Boolean = t.status == "running" && !(t.name == "phone.use" && t.phone != null)

    /** 助手下一步开始（delta.message_start）：Core 一步的工具全跑完才开下一步，前面还挂着的工具步收起（漏了 tool_completed 也不留着转） */
    fun stepStarted(msgs: List<ChatMsg>, mid: String): List<ChatMsg> = msgs.map { m ->
        if (m.id == mid || !m.stepping) m else m.copy(stepping = false, tools = m.tools.map { if (it.status == "running") it.copy(status = "ok") else it })
    }

    /** 回合结束 / Core 确认空闲：不再流式、不再跑工具 */
    fun settle(m: ChatMsg): ChatMsg = if (live(m) || m.reasoning.any { it.endedMs == null }) m.copy(streaming = false, stepping = false, reasoning = ChatTrace.closeAll(m.reasoning, System.currentTimeMillis())) else m

    enum class ComposerKey { Mic, Send, Stop }

    /** 输入框右边的圆键，从左到右（T-390，同 web）：麦克风（框里有字、回复进行中都在）、发送（常在，空输入灰掉；回复中 = 进排队）、停止（回复中）。
     *  mic = 这个输入栏放麦克风、voice_input 开着且本机有识别引擎（ui/Dictation.kt）；不可用时不出麦克风、不留空位。 */
    fun composerKeys(mic: Boolean, turnActive: Boolean): List<ComposerKey> = buildList {
        if (mic) add(ComposerKey.Mic)
        add(ComposerKey.Send)
        if (turnActive) add(ComposerKey.Stop)
    }

    /** 本地立即标记选中（index 从 0 起），其余选项随之禁用。已选过的卡不再变。 */
    fun selectOption(msgs: List<ChatMsg>, presId: String, index: Int, text: String): List<ChatMsg> = msgs.map { m ->
        if (m.presentations.none { it.id == presId }) m
        else m.copy(presentations = m.presentations.map { p ->
            if (p.id != presId || p.selectedText != null) p
            else p.copy(state = jsonOf("selectedText" to text, "selectedIndex" to (index + 1).toString(), "pending" to true))
        })
    }

    /** 选中失败时撤回本地的待确认选中。 */
    fun revertOption(msgs: List<ChatMsg>, presId: String): List<ChatMsg> = msgs.map { m ->
        m.copy(presentations = m.presentations.map { p -> if (p.id == presId && p.state?.str("pending") == "true") p.copy(state = null) else p })
    }

    /** 自由输入（Core 的 data.free_input，docs/design/options.md §3.1）：模型一个选项都没给时 Core 补「继续 / 取消」并开自由输入——
     *  这张卡上没有可点的答案，他得能直接说话。只认布尔 true（字符串 "true" 不算，同 web 的 optionFreeInput）；手机任务卡（data.phone 是对象）
     *  的按钮是把动作送进那个任务，自由回答照常走聊天框；老 Core 没这个字段就不画。 */
    fun showsFreeInput(p: Presentation): Boolean {
        // 只看 JSON 布尔：JsonPrimitive.boolean 会把字符串 "true" 也读成 true，这跟 web 的 === true 不是一回事
        val f = p.data["free_input"] as? JsonPrimitive ?: return false
        return !f.isString && f.booleanOrNull == true && p.data.obj("phone") == null
    }

    /** chat.option.select 的第三形态：在这张卡上打的字（Core 按 via:"typed" 当他说的话发进会话，卡记成已答）。 */
    fun optionTextParams(sessionId: String?, p: Presentation, text: String): JsonObject =
        jsonOf("session_id" to sessionId, "presentation_id" to p.id, "text" to text)

    /** chat.option.select 的参数：卡片带 option_id 就用它，否则 presentation_id + index（从 1 起）。 */
    fun optionParams(sessionId: String?, p: Presentation, index: Int): JsonObject {
        val o = (p.data["options"] as? JsonArray)?.getOrNull(index) as? JsonObject
        val oid = o?.str("option_id")
        return if (oid != null) jsonOf("session_id" to sessionId, "option_id" to oid)
        else jsonOf("session_id" to sessionId, "presentation_id" to p.id, "index" to index + 1)
    }

    /** delta.presentation：update=true 按 presentation_id 替换 state（data 有就一起换）；否则新增到 host 消息。 */
    fun applyPresentation(msgs: List<ChatMsg>, hostId: String?, p: Presentation, update: Boolean): List<ChatMsg> {
        val owner = msgs.indexOfFirst { m -> m.presentations.any { it.id == p.id } }
        if (owner >= 0) return msgs.toMutableList().also { list ->
            val m = list[owner]
            list[owner] = m.copy(presentations = m.presentations.map { old ->
                if (old.id != p.id) old
                else old.copy(state = p.state ?: old.state, data = if (update && p.data.isEmpty()) old.data else p.data, menu = p.menu ?: old.menu)
            })
        }
        if (update || hostId == null) return msgs
        val i = msgs.indexOfFirst { it.id == hostId }
        return if (i >= 0) msgs.toMutableList().also { it[i] = it[i].copy(presentations = it[i].presentations + p) }
        else msgs + ChatMsg(hostId, "assistant", "", streaming = true, presentations = listOf(p))
    }

    /**
     * 拉回最新一页历史（不带 before）后与本地合并的唯一入口（CONTRACT「chat.history 合并」，用例 proto/vectors/chat-history-merge.json，web lib/chat.ts mergeHistory 同规则）。
     * 页是请求发出那一刻的快照，可能比本地旧；只看每条消息自己的单调事实，不比较哪个请求更新：
     * 1. 身份用 cmid：本端发出的用户消息在页里找到同 id（= cmid）就用页里的，找不到就留着（不论 ack 回没回）；
     * 2. 终态不倒退：本地已收口（不在流式，或 closed 里记着流已结束）的，页里还标着 streaming 的不采用；
     * 3. 删过的不复活：deleted 里的 id 一律去掉；
     * 4. 更早的已翻页消息保留：页首之前本地已经翻出来的留着。
     * 另外照旧：还在流式 / 跑工具、页里没有的本地消息留着；本地拼出的工具卡（带耗时）、引用、失败说明不丢。
     */
    fun mergeHistory(current: List<ChatMsg>, page: List<ChatMsg>, deleted: Set<String> = emptySet(), closed: Set<String> = emptySet()): List<ChatMsg> {
        val latest = page.filter { it.id !in deleted }
        val ids = latest.mapTo(HashSet()) { it.id }
        val local = current.filter { it.id !in deleted }
        // 本端发出、页里还没有的用户消息（带 cmid；历史里来的消息不带）：被删会进 deleted，所以留着不会留错
        fun pending(m: ChatMsg) = m.id !in ids && (live(m) || (m.role == "user" && (m.cmid?.let { it !in ids } ?: (m.local && m.failed))))
        if (latest.isEmpty()) return local.filter(::pending)
        val firstIdx = local.indexOfFirst { it.id == latest.first().id }
        val older = if (firstIdx > 0) local.subList(0, firstIdx).filter { it.id !in ids && it.cmid !in ids } else emptyList()
        val byId = local.associateBy { it.id }
        val byCmid = local.filter { it.cmid != null && it.id != it.cmid }.associateBy { it.cmid!! }
        val merged = latest.map { h ->
            val l = byId[h.id] ?: return@map byCmid[h.id]?.let { o -> h.copy(quote = h.quote ?: o.quote) } ?: h
            if (h.streaming && (!l.streaming || l.id in closed)) return@map l.copy(streaming = false) // 规则 2：过期页里的进行中不覆盖本地已收口的
            h.copy(
                // 这一步还在跑工具：历史里没结果的工具记成 ok，以本地的为准
                stepping = l.stepping,
                tools = if (l.stepping || l.tools.any { it.durationMs != null } || h.tools.isEmpty()) settlePhone(l.tools, h.tools).ifEmpty { h.tools } else h.tools,
                presentations = h.presentations.ifEmpty { l.presentations },
                quote = h.quote ?: l.quote, // 本地发出时带的引用：Core 没回 reply_to 对象时保留
                // 失败说明和「换 / 不换」只在本次会话里有（turn_done 带的），回合结束重拉历史时留着
                failReason = h.failReason ?: l.failReason.takeIf { h.status == "failed" },
                failDetail = h.failDetail ?: l.failDetail.takeIf { h.status == "failed" },
                paidAsk = h.paidAsk ?: l.paidAsk.takeIf { h.status == "failed" },
                modelSource = h.modelSource ?: l.modelSource,
            )
        }
        val olderIds = older.mapTo(HashSet()) { it.id }
        val claimed = local.filter { it.id in ids || it.cmid in ids }.mapTo(HashSet()) { it.id }
        return older + merged + local.filter { it.id !in olderIds && it.id !in claimed && pending(it) }
    }

    /**
     * delta.turn_done 到了之后挂什么提示的唯一入口（CONTRACT「回合结束 → 端上提示」，用例 proto/vectors/chat-turn-end-note.json，web lib/chat.ts turnEndNote 同规则）。
     * 要在把流式标记收起之前调（看这一轮正在写的是哪条）。后台回合（quiet）不动；
     * error：最后一条用户消息之后有正文的回复标 failed，没有就在用户消息下挂「失败」说明；
     * cancelled：正在写的那条有正文就标 interrupted，没正文且不是因为发了新消息停的（how ≠ follow_up / interrupt）就挂「已停止」；
     * max_steps：挂在最后一条有正文的回复下。
     */
    fun turnEndNote(messages: List<ChatMsg>, status: String?, how: String?, quiet: Boolean, note: StatusNote?,
                    failReason: String? = null, failDetail: String? = null, paidAsk: PaidAsk? = null): Pair<List<ChatMsg>, StatusNote?> {
        if (status == "max_steps") return messages to (messages.lastOrNull { it.role == "assistant" && it.text.isNotBlank() }?.let { StatusNote("max_steps", it.id) } ?: note)
        if (quiet) return messages to note
        val end = when (status) { "error" -> "failed"; "cancelled" -> "interrupted"; else -> return messages to note }
        val lastU = messages.indexOfLast { it.role == "user" }
        val tail = messages.withIndex().lastOrNull { (i, m) -> i > lastU && m.role == "assistant" && m.text.isNotBlank() }
        if (tail != null && (tail.value.streaming || end == "failed")) return messages.mapIndexed { i, m ->
            if (i != tail.index) m else if (end == "failed") m.copy(status = end, failReason = failReason, failDetail = failDetail, paidAsk = paidAsk) else m.copy(status = end)
        } to note
        if (tail != null || lastU < 0) return messages to note
        val after = messages[lastU].id
        if (end == "failed") return messages to StatusNote("failed", after, failReason, failDetail, paidAsk)
        // 一个字都没写出来就被停（别的端点了停止、Core 重启收尾）：同本端停止写「已停止」；因为发了新消息 / 立即发送停下的不是用户点的停止，不写
        return messages to (if (note == null && how != "follow_up" && how != "interrupt") StatusNote("stopped", after) else note)
    }

    /** 本地工具步（带耗时，以本地为准）里的手机任务卡：历史（Core 的结算）说这件事已结束、本地还停在进行中时，换成历史里已结束的那份。
     *  只往「已结束」这一个方向改：历史可能比刚推来的事件旧，不能拿它把本地更新的进度倒回去 */
    fun settlePhone(local: List<ToolCall>, history: List<ToolCall>): List<ToolCall> = local.map { lt ->
        val lp = lt.phone ?: return@map lt
        val hp = history.firstOrNull { it.id == lt.id }?.phone ?: return@map lt
        if (hp.ended && !lp.ended) lt.copy(phone = hp) else lt
    }

    /** chat.retry 失败后：只有真正旧 Core（unknown_method）才退回重发；delivered / not_supported 等明确结论不重发、不调模型 */
    fun retryResends(code: String?): Boolean = code == "unknown_method"

    /** 首屏专用入口被拒：新 Core 用专属码；旧 Core 的 bad_request 原文只在兼容旧端时识别 */
    fun firstScreenExpired(code: String?, raw: String? = null): Boolean =
        code == "expired" || (code == "bad_request" && raw?.let { it.contains("首屏推荐已失效") || it.contains("starter has expired", ignoreCase = true) } == true)

    /** 一条用户消息的 client_message_id（[A-Za-z0-9_.:-]{8,128}），Core 直接拿它当 message_id */
    fun newCmid(): String = "cm_" + java.util.UUID.randomUUID().toString()

    /** 没有聊天页的发送入口（快速对话浮层）重发同一句：沿用上次失败时记下的 (文字, 编号)，回执丢了而 Core 已收下的话不会多一条；换了内容就用新编号 */
    fun cmidFor(prev: Pair<String, String>?, text: String, fresh: () -> String = { newCmid() }): String =
        prev?.takeIf { it.first == text }?.second ?: fresh()

    /** 发送失败后要不要记着这个编号等重发：正文超长（Core 明确拒绝、不会收下）不记，其余（超时、离线、断线、Core 报错）都记 */
    fun keepCmid(code: String?): Boolean = code != "text_too_long"

    /** delta.message_start(user) 认领哪条本地乐观气泡：带 cmid 的按编号（同一句话连发两遍也不认错），没带的（brief.revise）才按文字 */
    fun claimIndex(messages: List<ChatMsg>, mid: String, text: String?): Int =
        messages.indexOfLast { it.local && it.role == "user" && (it.cmid?.let { c -> c == mid } ?: (text == null || it.text == text)) }

    /** 发送失败后给不给「重发」：正文超长（text_too_long）和已过期的首屏入口重发也不会成功 */
    fun canResend(code: String?): Boolean = code != "text_too_long" && code != "expired"

    /** 失败气泡保留原 cmid / firstScreenId；失效入口只提示，不再给重发入口 */
    fun failedMessage(m: ChatMsg, message: String, noResend: Boolean): ChatMsg =
        m.copy(failed = true, sendError = message, noResend = noResend)

    /** text_too_long 时 Core 的 message 就是给用户看的话（带实际字数和上限，CONTRACT chat.stream），原样显示；其余错误码返回 null，走按码的固定文案 */
    fun coreSaid(code: String?, raw: String?): String? = raw?.takeIf { code == "text_too_long" && it.isNotBlank() }

    /** 能不能出「删除」（msg-delete；与 web lib/reactions canDeleteMsg 同一份规则）：稳定 id、不在流式、没发送失败，且有正文或（用户的）附件；
     *  挂了选项卡的不出（回合里的问题），主动推送（source=proactive）的选项卡不在等回合，照样出。入口在正文气泡和用户附件上，卡片 / 图片上不放（免得以为只删一张卡）。 */
    fun canDelete(m: ChatMsg): Boolean = m.stable && !m.streaming && !m.failed &&
        (m.body.isNotBlank() || (m.role == "user" && m.attachments.isNotEmpty())) && (m.source == "proactive" || m.presentations.none { it.kind == "option" })

    /** 简报卡的表格（docs/design/output-format.md，与 web letterTable 同一份）：{columns, rows}，短行补空、多出的格子不画；形状不对或没有行返回 null */
    fun letterTable(d: JsonObject): Pair<List<String>, List<List<String>>>? {
        val t = d["table"] as? JsonObject ?: return null
        val cols = (t["columns"] as? JsonArray)?.map { (it as? JsonPrimitive)?.content ?: "" }.orEmpty()
        val rows = (t["rows"] as? JsonArray).orEmpty().mapNotNull { r -> (r as? JsonArray)?.let { a -> cols.indices.map { i -> (a.getOrNull(i) as? JsonPrimitive)?.content ?: "" } } }
        return if (cols.isEmpty() || rows.isEmpty()) null else cols to rows
    }

    /** 不能单删的卡（同 Core tools.toml widgets.undeletable_cards 默认值、web UNDELETABLE_CARDS）：选项卡是这条消息的问题本身 */
    val UNDELETABLE_CARDS = setOf("option")
    /** 卡片 / 图片上的「删除」（只删这一张，messages.delete 带 presentation_id；与 web canDeleteCard 同一份）：Familiar 的消息、稳定 id、不在流式 */
    fun canDeleteCard(host: ChatMsg, kind: String, pid: String?): Boolean =
        host.role == "assistant" && host.stable && !host.streaming && !host.failed && !pid.isNullOrBlank() && kind !in UNDELETABLE_CARDS
    /** 删掉一张卡：哪条消息上有这张就从哪条拿掉（直播时卡可能还挂在本地另一个 id 上） */
    fun removeCard(list: List<ChatMsg>, pid: String): List<ChatMsg> =
        list.map { m -> if (m.presentations.none { it.id == pid }) m else m.copy(presentations = m.presentations.filter { it.id != pid }) }

    /** 只发了附件、没有文字时引用条写什么：文件名用「、」连起来（与 Core reactions.att_names、web attachmentsPreview 同），都没有名字才写「图片」 */
    fun attachmentsPreview(list: List<dev.yoli.pam.net.Uploads.Attachment>): String =
        Reactions.preview(list.map { it.name }.filter { it.isNotBlank() }.joinToString("、")).ifBlank { tr(R.string.image_generic) }

    /** 删掉一条（messages.delete 成功或收到 message.deleted）：气泡直接移除；引用它的引用块改成「消息已删除」 */
    fun removeMessage(msgs: List<ChatMsg>, messageId: String): List<ChatMsg> = msgs.mapNotNull { m ->
        when {
            m.id == messageId -> null
            m.quote?.messageId == messageId && !m.quote.deleted -> m.copy(quote = m.quote.copy(role = null, text = "", deleted = true, unavailable = false)) // role 清掉：与刷新后 Core 的 reply_to（role=null）和 web 一致，眉标不显示
            else -> m
        }
    }

    /** messages.delete 失败的一句提示：not_found（已经不在了，本地也移除）/ streaming / not_deletable / 其它 */
    fun deleteError(code: String?): Int = ErrorText.pick(code, R.string.msg_delete_failed, ErrorText.DELETE)

    /** approvals.delete 失败的一句提示：待批的说明原因（先批准或拒绝），其余同 deleteError */
    fun approvalDeleteError(code: String?): Int = if (code == "pending") R.string.apr_delete_pending else deleteError(code)

    /** 往前翻页：把更早的一页接到前面，去重。 */
    fun prependOlder(current: List<ChatMsg>, older: List<ChatMsg>): List<ChatMsg> {
        val ids = current.mapTo(HashSet()) { it.id }
        return older.filter { it.id !in ids } + current
    }

    /** 用作 before 的游标：最早一条 Core 侧消息。 */
    fun oldestId(msgs: List<ChatMsg>): String? = msgs.firstOrNull { !it.local }?.id

    /** 未读：最后一次在底部时看到的消息之后新到的助手消息数。 */
    fun unreadCount(msgs: List<ChatMsg>, seenUpToId: String?): Int {
        if (seenUpToId == null) return 0
        val i = msgs.indexOfFirst { it.id == seenUpToId }
        if (i < 0) return 0
        return msgs.subList(i + 1, msgs.size).count { it.role == "assistant" && (it.text.isNotBlank() || it.presentations.any(::hasCardContent)) }
    }

    /** chat.history 的 label；没有类别名的（旧 Core、普通回复）返回 null，不画空标签 */
    fun parseLabel(m: JsonObject): MsgLabel? = m.obj("label")?.let { l ->
        val cat = l.str("cat")?.takeIf { it.isNotBlank() } ?: return@let null
        val o = l.obj("open")
        MsgLabel(l.str("kind") ?: "", cat, l.str("title")?.takeIf { it.isNotBlank() }, l.str("status")?.takeIf { it.isNotBlank() }, l.str("tone") ?: "",
            l.str("from")?.takeIf { it.isNotBlank() }, o?.str("type"), o?.str("id"), o?.str("run_id"), l.str("text") ?: "",
            l.objs("chain").mapNotNull { n -> n.str("name")?.takeIf { it.isNotBlank() }?.let { LabelUp(it, n.str("node_id")?.takeIf(String::isNotEmpty), n.str("goal_id")?.takeIf(String::isNotEmpty)) } },
            l.obj("mute")?.str("label")?.takeIf { it.isNotBlank() }, l.obj("mute")?.bool("done") == true)
    }

    /** 链上第 i 层在目标页是哪一组：从最上面到它的 nodeId 连起来（同 GoalGroupLogic.Section.key 的写法）；链里挂着的目标不算 */
    fun groupKey(chain: List<LabelUp>, i: Int): String = chain.take(i + 1).mapNotNull { it.nodeId }.joinToString("/")

    /** 分组（chat-messages E06 E22）：每条可见消息上方要不要时间分隔、是否和上一条同组。
     *  同作者连续的消息成一组；时间分隔（第一条、间隔超过 10 分钟、跨天）、主动推送 / 定时任务消息断开。 */
    data class Layout(val timeBreak: Boolean, val joinPrev: Boolean, val joinNext: Boolean)
    fun layout(msgs: List<ChatMsg>, zone: java.time.ZoneId = java.time.ZoneId.systemDefault()): List<Layout> {
        val ms = msgs.map { Reactions.epochMs(it.createdAt) }
        fun br(i: Int): Boolean {
            if (i == 0) return true
            val a = ms[i - 1] ?: return false
            val b = ms[i] ?: return false
            return b - a > 10 * 60_000 || java.time.Instant.ofEpochMilli(a).atZone(zone).toLocalDate() != java.time.Instant.ofEpochMilli(b).atZone(zone).toLocalDate()
        }
        val brk = msgs.indices.map(::br)
        fun solo(m: ChatMsg) = m.source != null || m.taskId != null || m.label != null || m.comm != null // 跨会话消息不和用户自己的消息合组（session_comm）
        // 同一次定时任务运行的几条成一组（tasks-tracking D6），不和前后普通消息合并
        fun sameRun(a: ChatMsg, b: ChatMsg) = a.taskId != null && a.taskId == b.taskId && a.runId == b.runId
        // 群聊：不同 Bot 的消息不合成一组（各自一行作者）
        fun joins(i: Int) = i > 0 && !brk[i] && msgs[i - 1].role == msgs[i].role && msgs[i - 1].botId == msgs[i].botId &&
            ((!solo(msgs[i]) && !solo(msgs[i - 1])) || sameRun(msgs[i - 1], msgs[i]))
        return msgs.indices.map { i -> Layout(brk[i], joins(i), i + 1 < msgs.size && joins(i + 1)) }
    }

    /** 时间分隔写法（E22）：今天「14:05」/「2:05 PM」；昨天「昨天 14:05」；今年「10月29日 14:05」/「Oct 29, 2:05 PM」；往年带年份。中文 24 小时，英文 12 小时 */
    fun timeLabel(v: String?, en: Boolean, now: Long = System.currentTimeMillis(), zone: java.time.ZoneId = java.time.ZoneId.systemDefault()): String {
        val ms = Reactions.epochMs(v) ?: return ""
        val t = java.time.Instant.ofEpochMilli(ms).atZone(zone)
        val today = java.time.Instant.ofEpochMilli(now).atZone(zone).toLocalDate()
        val d = t.toLocalDate()
        val hm = if (en) t.format(java.time.format.DateTimeFormatter.ofPattern("h:mm a", java.util.Locale.US)) else "%02d:%02d".format(t.hour, t.minute)
        val mon = listOf("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")[d.monthValue - 1]
        return when {
            d == today -> hm
            d == today.minusDays(1) -> if (en) "Yesterday $hm" else "昨天 $hm"
            d.year == today.year -> if (en) "$mon ${d.dayOfMonth}, $hm" else "${d.monthValue}月${d.dayOfMonth}日 $hm"
            else -> if (en) "$mon ${d.dayOfMonth}, ${d.year}, $hm" else "${d.year}年${d.monthValue}月${d.dayOfMonth}日 $hm"
        }
    }

    /** 斜杠命令：照 Muse 顺序，和 web 同表（core/src/pam/turn/agent.py SLASH 同步返回文本）；/stop 本地停，/side 本地开旁聊 */
    val SLASH get() = listOf(
        "/status" to tr(R.string.slash_status),
        "/compact" to tr(R.string.slash_compact),
        "/clear" to tr(R.string.slash_clear),
        "/usage" to tr(R.string.slash_usage),
        "/subagents" to tr(R.string.slash_subagents),
        "/stop" to tr(R.string.slash_stop),
        "/latest" to tr(R.string.slash_latest),
        "/activity" to tr(R.string.slash_activity),
        "/side" to tr(R.string.slash_side),
        "/fork" to tr(R.string.slash_fork),
    )
    private val ALIASES = setOf("/history") // /latest 的别名：可输入，菜单不单列

    /** 输入以 / 开头且还没打空格时，按前缀过滤命令；否则不弹菜单。 */
    fun slashMatches(input: String): List<Pair<String, String>> {
        if (!input.startsWith("/") || input.contains(' ') || input.contains('\n')) return emptyList()
        return SLASH.filter { it.first.startsWith(input.lowercase()) }
    }

    /** 框里是不是已知命令（回复进行中也能发） */
    fun isCommand(input: String): Boolean {
        val c = input.trim().substringBefore(' ').substringBefore('\n').lowercase()
        return c in ALIASES || SLASH.any { it.first == c }
    }

    /** 已知命令的命令名统一成小写（和 Core 一样不论大小写），参数原样；不是已知命令原样返回 */
    fun normCommand(input: String): String {
        if (!isCommand(input)) return input
        val head = input.substringBefore(' ').substringBefore('\n')
        return head.lowercase() + input.substring(head.length)
    }

    /** /fork <话>：返回后面的话（没写返回空串）；不是 /fork 返回 null（sidechat S-13） */
    fun forkAsk(input: String): String? {
        val t = input.trim()
        if (t != "/fork" && !t.startsWith("/fork ") && !t.startsWith("/fork\n")) return null
        return t.removePrefix("/fork").trim()
    }

    /** 发送时的 reply_to：回复一张卡指向卡，否则指向消息；引用的消息已删（quote.deleted 或在 deleted 里）不带（Core 旁聊回 bad_request、主聊天静默丢） */
    fun replyTo(quote: MsgQuote?, deleted: Set<String> = emptySet()): String? {
        if (quote == null || quote.deleted || quote.messageId != null && quote.messageId in deleted) return null
        return quote.presentationId ?: quote.messageId
    }

    /** /side <问题>：返回问题（没写问题返回空串）；不是 /side 返回 null */
    fun sideAsk(input: String): String? {
        val t = input.trim()
        if (t != "/side" && !t.startsWith("/side ") && !t.startsWith("/side\n")) return null
        return t.removePrefix("/side").trim()
    }

    /** 发送时要不要取走附件：普通消息取；命令里只有「/side 问题」取（附件跟着进新旁聊，同 web），命令名不论大小写（同 send 里的 normCommand） */
    fun sendsAttachments(input: String): Boolean = !isCommand(input) || !sideAsk(normCommand(input.trim())).isNullOrEmpty()

    /** 最后一条用户消息变了时要不要拉回底部：只有自己刚发的（本地 id「local…」）才拉，每条一次；
     *  Core 确认后换成正式 id、重连补拉历史都不算，用户往上滚过就不被拽回（ui-trace 第 3 块，同 web BottomFollow.sent） */
    fun justSent(lastUserId: String?): Boolean = lastUserId?.startsWith("local") == true

    /** 列表是否在底部附近：最后一项可见且离底不超过 threshold 像素。 */
    fun nearBottom(lastVisibleIndex: Int, totalItems: Int, lastItemBottomOverflowPx: Int, threshold: Int = 120): Boolean =
        totalItems == 0 || (lastVisibleIndex >= totalItems - 1 && lastItemBottomOverflowPx <= threshold)

    /** 耗时显示：<1 s 显示毫秒，否则一位小数秒。 */
    fun fmtDuration(ms: Long): String = if (ms < 1000) "${ms} ms" else "%.1f s".format(ms / 1000.0)

    /** chat.history 只回可见消息（工具步、隐藏输入在 Core 的行数窗口里滤掉），一页不满不代表到顶：
     *  拉到了东西、列表也确实长了就还可能有更早的，拉空才算到顶（0.3.9.1 冒烟 A8：一页不满就判到顶，往上翻不动） */
    fun hasOlder(got: Int, grew: Boolean): Boolean = got > 0 && grew

    /** chat.cancel 发给哪个会话：当前会话 → 主聊天已知 id → 主聊天别名 main；新旁聊还没有 id 时 null */
    fun stopTarget(sessionId: String?, mainSessionId: String?, isMain: Boolean): String? =
        sessionId ?: mainSessionId ?: if (isMain) "main" else null

    /** chat.cancel 失败后值得换条连接再发一次的：没连上 / 没回音（半开连接）；Core 明确拒绝的不重发 */
    fun stopRetryable(code: String?): Boolean = code == "offline" || code == "timeout" || code == "disconnected"

    /** 同一条消息里重复的卡：presentation_id 相同、或同类卡指向同一个 artifact_id（工具结果和最终回复各引用一次）只留第一张（0.3.9.1 冒烟 A2） */
    fun dedupeCards(ps: List<Presentation>): List<Presentation> {
        val seen = HashSet<String>()
        return ps.filter { p ->
            val art = p.data.str("artifact_id")?.takeIf { it.isNotBlank() }
            seen.add("id:" + p.id) and (art == null || seen.add("art:${p.kind}:$art"))
        }
    }

    fun parsePresentation(o: JsonObject, fallbackId: String) = Presentation(
        o.str("presentation_id") ?: o.str("id") ?: fallbackId,
        o.str("kind") ?: "generic",
        o.obj("data") ?: JsonObject(emptyMap()),
        o.obj("state"),
        CardMenuLogic.parse(o["menu"]),
    )

    /** delta.tool_started.doing（如「在 Mac 上运行：swiftc …（第 3 次）」）；旧 Core 不带、或是空串 → null，活动行照旧 */
    fun doing(p: JsonObject): String? = p.str("doing")?.trim()?.ifEmpty { null }

    fun argsText(a: kotlinx.serialization.json.JsonElement?): String? = when (a) {
        null, is kotlinx.serialization.json.JsonNull -> null
        is JsonObject -> if (a.isEmpty()) null else a.entries.joinToString("\n") { (k, v) -> "$k: ${(v as? JsonPrimitive)?.content ?: v}" }
        else -> a.text()
    }
}
