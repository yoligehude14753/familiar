// 聊天「在忙 / 空闲」状态机（顶栏「努力工作中」、对话区「正在思考…」、停止钮都读 ChatState.busy）：纯函数，单元测试直接覆盖。
// 忙的来源有两个：Core 发的 agent.status（activity）和本端乐观的 turnActive（发出去 / 点了卡片就先亮，等 Core 的 turn_done 或 idle 收）。
// 0.3.9.75 手机冒烟第 2 轮 N-2：点手机任务卡上的「现在可以」由 Core 直接送回手机任务、没起主模型回合，没人来收本端乐观亮起的 turnActive，
// 答案出来了顶栏仍「努力工作中」。三层收口：① Core 补发 turn_done；② 端上按回包（phone 键）立刻收；③ 超时兜底——忙着却久没有这个会话的任何信号，
// 就拿 sessions.list 的 status 向 Core 核对，Core 说空闲就收（旧 Core、丢包、切后台期间错过的都靠它）。
package dev.yoli.pam.ui

internal object TurnMachine {
    /** 忙着但这个会话已经这么久没有任何事件 / 状态变化：向 Core 核对一次 */
    const val QUIET_MS = 20_000L
    /** 核对后 Core 说还在忙：隔这么久再核对 */
    const val RECHECK_MS = 30_000L

    /** agent.status 增量 / hello_ok 快照落到本会话：Core 为准；idle 到来时只在 Core 确认过（之前是忙的、或正在停止）才收起本地 turnActive，
     *  避免发出后首个 working 到达前被上一条 idle 误收。 */
    fun applyStatus(s: ChatState, activity: String, background: Int, turn: TurnInfo? = null): ChatState {
        var st = s
        if (activity != "idle" && turn != null && turn != st.turn) st = st.copy(turn = turn)
        if (activity == "idle" && st.turn != null) st = st.copy(turn = null)
        if (s.activity == activity && s.background == background && !(activity == "idle" && s.turnActive)) return st
        val confirmIdle = activity == "idle" && (s.activity != "idle" || s.stopping)
        return st.copy(
            activity = activity, background = background,
            turnActive = if (confirmIdle) false else st.turnActive,
            stopping = if (activity == "idle") false else st.stopping,
            stopFailed = if (activity != "idle") false else st.stopFailed,
            messages = if (confirmIdle) st.messages.map(ChatLogic::settle) else st.messages,
        )
    }

    /** 重连后的 hello_ok.status 是整体快照：本地「回复中」以它为准（断线期间错过的 turn_done / idle 不再让状态挂着）。 */
    fun reconnect(s: ChatState, a: dev.yoli.pam.proto.AgentStatus?): ChatState = s.copy(
        activity = a?.activity ?: "idle", background = a?.background ?: 0, turnActive = a?.busy == true, stopping = false,
        turn = if (a?.busy == true) s.turn else null,
        messages = if (a?.busy == true) s.messages else s.messages.map(ChatLogic::settle),
    )

    /** delta.turn_done：用户这一轮结束（安静回合——投递 / 交回 / 定时——的收尾不动用户这一轮的状态）。 */
    fun turnDone(s: ChatState, quiet: Boolean): ChatState =
        s.copy(turnActive = if (quiet) s.turnActive else false, turn = if (quiet) s.turn else null, compacting = false, messages = s.messages.map(ChatLogic::settle))

    /** 停止键：状态行、三点、活动行立刻收起（chat.cancel 失败时由调用方恢复）。 */
    fun stopped(s: ChatState): ChatState = s.copy(turnActive = false, stopping = true, stopFailed = false)

    /** 本端以为在忙、却久没有这个会话的信号（事件、状态变化、本端刚发出的话），该向 Core 核对了吗。
     *  不核对的：本来就空闲、没连上、停在审批上等人（Core 本来就等）、刚核对过。 */
    fun verifyDue(s: ChatState, connected: Boolean, nowMs: Long, signalAtMs: Long, lastVerifyMs: Long): Boolean {
        if (s.busy == "idle" || !connected || s.activity == "needs_approval" || s.sessionId == null) return false
        return nowMs - signalAtMs >= QUIET_MS && nowMs - lastVerifyMs >= RECHECK_MS
    }

    /** 核对结果（sessions.list 里这个会话的 status / background）：Core 说空闲就收起本地忙；说在忙就照 Core 的（错过了 working 也补上），不动 turnActive。
     *  null = 没核对到（没列出来 / 请求失败）：不动。 */
    fun verified(s: ChatState, coreActivity: String?, background: Int = s.background): ChatState = when {
        coreActivity == null -> s
        coreActivity == "idle" -> s.copy(activity = "idle", background = background, turnActive = false, stopping = false, turn = null, messages = s.messages.map(ChatLogic::settle))
        else -> s.copy(activity = coreActivity, background = background, stopFailed = false)
    }
}
