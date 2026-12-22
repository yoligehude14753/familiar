// 单条连接的统一存活状态机（CoreClient 的唯一探测定时器调用它，其他路径只提交原因）。
// 设计要点：
// - 每条正式连接（Connection）各拥有一个实例；旧连接的回调无法改到新连接。
// - Fresh（hello 成功、尚无业务响应）/ Healthy（已有本连接匹配响应）/ Probing / Closing / Closed。
// - 入站活动、可关联往返（hello_ok / 匹配 probe_id 的 pong / 匹配请求的 res）和业务超时分开记：
//   任何有效入站只负责解除静默；只有匹配 probe_id 的 pong 才更新 RTT；单个 RPC 超时不直接判连接死亡。
// - 同一时刻最多一个在途探测；后续原因只合并进当前探测并允许按更高下限延长（不缩短、不重新起表）。
// - 判死与入站进展共用同一把锁：检查 rxSeq、达到预算、进入 Closing 与登记首个关闭原因在同一个原子边界内完成。
// 纯 Kotlin，可注入单调时钟；单测 net/LivenessStateTest.kt。
package dev.yoli.pam.net

object Liveness {
    /** ping 前面还有没发完的数据（大结果帧、隧道上传）时的宽限。 */
    const val BUSY_PONG_MS = 30_000L
    /** 长命令（phone.task）在跑时的宽限：Core 这期间本来就很少发帧，手机多在后台。 */
    const val LONG_INVOKE_PONG_MS = 10_000L
    /** 计时的一拍比该来的晚了这么多，就算进程被挂起过（冻结、调试器暂停）。 */
    const val SUSPEND_GAP_MS = 1_500L

    fun pongWaitMs(base: Long, queuedBytes: Long, uploading: Boolean, longInvoke: Boolean): Long = when {
        queuedBytes > 0 || uploading -> maxOf(base, BUSY_PONG_MS)
        longInvoke -> maxOf(base, LONG_INVOKE_PONG_MS)
        else -> base
    }

    fun suspended(gapMs: Long, tickMs: Long): Boolean = gapMs - tickMs >= SUSPEND_GAP_MS

    /** 回复进行中、多久没收到帧就补 ping；长命令在跑时按平常心跳间隔走，不每 2 s 探一次。 */
    fun stalled(activeTurns: Boolean, sinceRxMs: Long, stallMs: Long, longInvoke: Boolean): Boolean =
        activeTurns && !longInvoke && sinceRxMs >= stallMs

    /** 回音时延滑窗：S0 = hello，Sn+1 = (7Sn + Rn)/8；Rn 只来自匹配 probe_id 的真实往返。 */
    class Rtt {
        var avgMs = 0L
            private set

        fun add(sampleMs: Long) {
            val s = sampleMs.coerceAtLeast(0)
            avgMs = if (avgMs == 0L) s else (avgMs * 7 + s) / 8
        }

        fun waitMs(floorMs: Long, capMs: Long): Long = maxOf(floorMs, avgMs * 4).coerceAtMost(maxOf(floorMs, capMs))
    }

    enum class State { Fresh, Healthy, Probing, Closing, Closed }
    enum class ProbeReason { Idle, FirstRequest, TurnStalled, RpcTimeout, Foreground, Wake, NetworkCheck }
    enum class FrameKind { Response, Pong, Other }

    data class Config(
        /** 首批请求独立触发时的基础下限（旧 FIRST_PROBE_MS）。 */
        val firstFloorMs: Long = 3_000,
        /** 紧急探测（回复卡住、超时、前台、唤醒、网络验证）的下限（旧 pongTimeoutMs）。 */
        val urgentFloorMs: Long = 5_000,
        /** 空闲心跳下限（旧 idlePongTimeoutMs）。 */
        val idleFloorMs: Long = 10_000,
        /** 普通探测封顶（旧 15 s）；floor > cap 时由 Rtt.waitMs 保留 floor。 */
        val capMs: Long = 15_000,
        val busyMs: Long = BUSY_PONG_MS,
        val longInvokeMs: Long = LONG_INVOKE_PONG_MS,
        val pingIntervalMs: Long = 25_000,
        val stallMs: Long = 2_000,
        /** 新连接首批请求发出后持续无活动多久提交 FirstRequest 原因。 */
        val firstReplyMs: Long = 6_000,
        val tickMs: Long = 250,
        val suspendGapMs: Long = SUSPEND_GAP_MS,
    )

    /** 连接结束原因：首个确定的原因由状态机保存，后续清理不会覆盖。 */
    sealed interface CloseCause {
        val source: String
        val detail: String
        val code: Int? get() = null

        data class Local(val reason: String, val sourceKey: String = "local") : CloseCause {
            override val source: String get() = sourceKey
            override val detail: String get() = reason
        }
        data class ProbeTimeout(
            val probeId: Long,
            val reasons: Set<ProbeReason>,
            val waitMs: Long,
            val quietMs: Long,
            val rxSeqAtSend: Long,
            val firstResponseSeen: Boolean,
            val queuedBytes: Long,
            val uploading: Boolean,
            val longInvoke: Boolean,
        ) : CloseCause {
            override val source: String get() = "probe_timeout"
            override val detail: String get() =
                "${waitMs / 1000.0} s 内没有任何有效入站活动（探测 #$probeId，原因 ${reasons.joinToString(",")}，静默 ${quietMs} ms，发出时前面排着 ${queuedBytes / 1024} KB，上传中=$uploading，长命令=$longInvoke）"
        }
        data class PingSendFailed(val probeId: Long) : CloseCause {
            override val source: String get() = "ping_send_failed"
            override val detail: String get() = "ping #$probeId 发不出去"
        }
        data class RemoteClosed(val closeCode: Int, val reason: String) : CloseCause {
            override val source: String get() = "peer_close"
            override val code: Int get() = closeCode
            override val detail: String get() = "收到对端关闭帧 code=$closeCode${if (reason.isBlank()) "" else " reason=$reason"}"
        }
        data class NetworkFailure(val error: String, val httpCode: Int? = null) : CloseCause {
            override val source: String get() = "network"
            override val detail: String get() = "网络出错${httpCode?.let { "（HTTP $it）" } ?: ""}：$error"
        }
        data class ProtocolError(val error: String) : CloseCause {
            override val source: String get() = "protocol"
            override val detail: String get() = "协议错误：$error"
        }
    }

    data class ProbeSnapshot(
        val generation: Long,
        val probeId: Long,
        val reasons: Set<ProbeReason>,
        val sentAtMs: Long,
        val rxSeqAtSend: Long,
        val deadlineMs: Long,
        val waitMs: Long,
        val baseWaitMs: Long,
        val queuedBytes: Long,
        val uploading: Boolean,
        val longInvoke: Boolean,
    )

    data class CloseDecision(
        val generation: Long,
        val cause: CloseCause,
        val probe: ProbeSnapshot?,
        val stateAtClose: State,
        val firstResponseSeen: Boolean,
        val firstResponseAtMs: Long?,
        val lastRxAtMs: Long,
        val rxSeq: Long,
        val rttAvgMs: Long,
        val atMs: Long,
    )

    data class CloseAttempt(val first: Boolean, val decision: CloseDecision)

    enum class ProbeResultReason { Activity, MatchedPong, MatchedResponse, Timeout, PingSendFailed }

    data class ProbeOutcome(val probe: ProbeSnapshot, val reason: ProbeResultReason)

    data class FrameEffect(
        val matchedResponse: Boolean = false,
        val firstResponseNow: Boolean = false,
        val pongRttMs: Long? = null,
        val resolvedProbe: ProbeSnapshot? = null,
    )

    sealed interface TickPlan {
        data object None : TickPlan
        data class SendProbe(val reasons: Set<ProbeReason>) : TickPlan
        data class Close(val decision: CloseDecision) : TickPlan
    }

    sealed interface ProbeStart {
        data class Started(val probe: ProbeSnapshot) : ProbeStart
        data class Already(val probe: ProbeSnapshot) : ProbeStart
        data class Failed(val decision: CloseDecision) : ProbeStart
    }

    internal fun floorFor(reasons: Set<ProbeReason>, cfg: Config): Long = reasons.maxOfOrNull {
        when (it) {
            ProbeReason.Idle -> cfg.idleFloorMs
            ProbeReason.FirstRequest -> cfg.firstFloorMs
            else -> cfg.urgentFloorMs
        }
    } ?: cfg.urgentFloorMs
}

/**
 * 单条连接的存活状态机。所有公开方法都在同一把锁里更新状态、rxSeq、probe 和关闭原因。
 * 时钟由外部注入；CoreClient 的 pinger 是唯一会调用 [evaluate]/[startProbe]/[beginClose] 的执行者，
 * request / 网络回调 / 前台恢复只调用 [requestProbe] 或 [noteActivity]/[noteFrame]。
 */
class ConnectionLiveness(
    val generation: Long,
    initialRttMs: Long? = null,
    initialLastRxAtMs: Long,
    val config: Liveness.Config = Liveness.Config(),
    private val clock: () -> Long = { System.nanoTime() / 1_000_000 },
) {
    private class MutableProbe(
        val generation: Long,
        val probeId: Long,
        val reasons: LinkedHashSet<Liveness.ProbeReason>,
        var sentAtMs: Long,
        val rxSeqAtSend: Long,
        var deadlineMs: Long,
        var waitMs: Long,
        var baseWaitMs: Long,
        val queuedBytes: Long,
        val uploading: Boolean,
        val longInvoke: Boolean,
    ) {
        fun snapshot() = Liveness.ProbeSnapshot(
            generation, probeId, reasons.toSet(), sentAtMs, rxSeqAtSend, deadlineMs,
            waitMs, baseWaitMs, queuedBytes, uploading, longInvoke,
        )
    }

    private val lock = Any()
    private val rtt = Liveness.Rtt().also { r -> initialRttMs?.let(r::add) }
    private var _state = Liveness.State.Fresh
    private var _rxSeq = 0L
    private var _lastRxAtMs = initialLastRxAtMs
    private var _firstResponseSeen = false
    private var _firstResponseAtMs: Long? = null
    private var _firstRequestAtMs: Long? = null
    private var firstRequestRxSeq = 0L
    private var lastProbeAtMs: Long? = null
    private var idleAnchorMs = initialLastRxAtMs
    private var lastTickAtMs: Long? = null
    private var probeSeq = 0L
    private var probe: MutableProbe? = null
    /** 已被有效入站解除静默、但仍可能在同探测内收到匹配 pong 的最近探测；新探测开始时丢弃。 */
    private var resolvedProbe: MutableProbe? = null
    private var rttClaimedProbeId: Long? = null
    private val pendingReasons = LinkedHashSet<Liveness.ProbeReason>()
    private var closeDecision: Liveness.CloseDecision? = null
    private var lastOutcome: Liveness.ProbeOutcome? = null

    val state: Liveness.State get() = synchronized(lock) { _state }
    val rxSeq: Long get() = synchronized(lock) { _rxSeq }
    val lastRxAtMs: Long get() = synchronized(lock) { _lastRxAtMs }
    val firstResponseSeen: Boolean get() = synchronized(lock) { _firstResponseSeen }
    val firstResponseAtMs: Long? get() = synchronized(lock) { _firstResponseAtMs }
    val firstRequestAtMs: Long? get() = synchronized(lock) { _firstRequestAtMs }
    val rttAvgMs: Long get() = synchronized(lock) { rtt.avgMs }
    val probeSnapshot: Liveness.ProbeSnapshot? get() = synchronized(lock) { probe?.snapshot() }
    val closeCause: Liveness.CloseCause? get() = synchronized(lock) { closeDecision?.cause }
    val decision: Liveness.CloseDecision? get() = synchronized(lock) { closeDecision }
    val lastProbeOutcome: Liveness.ProbeOutcome? get() = synchronized(lock) { lastOutcome }
    val isClosingOrClosed: Boolean get() = synchronized(lock) { _state == Liveness.State.Closing || _state == Liveness.State.Closed }

    private fun mergeLocked(p: MutableProbe, incoming: Collection<Liveness.ProbeReason>) {
        if (incoming.isEmpty()) return
        val merged = LinkedHashSet(p.reasons)
        merged.addAll(incoming)
        if (merged.size == p.reasons.size) return
        val floor = Liveness.floorFor(merged, config)
        val base = rtt.waitMs(floor, config.capMs)
        val wait = when {
            p.queuedBytes > 0 || p.uploading -> maxOf(base, config.busyMs)
            p.longInvoke -> maxOf(base, config.longInvokeMs)
            else -> base
        }
        val widened = maxOf(p.deadlineMs, p.sentAtMs + wait)
        p.reasons.clear()
        p.reasons.addAll(merged)
        p.baseWaitMs = base
        p.waitMs = wait
        p.deadlineMs = widened
    }

    /** 请求探测：只登记原因并合并到当前探测；不会发送、也不会重新起表。 */
    fun requestProbe(reasons: Set<Liveness.ProbeReason>) {
        if (reasons.isEmpty()) return
        synchronized(lock) {
            if (_state == Liveness.State.Closing || _state == Liveness.State.Closed) return
            val active = probe
            if (active != null) mergeLocked(active, reasons)
            else pendingReasons.addAll(reasons)
        }
    }

    fun requestProbe(reason: Liveness.ProbeReason) = requestProbe(setOf(reason))

    /** 业务请求发出成功时调用；只记本连接的首个业务请求时间，用于 FirstRequest 原因，不会直接探。 */
    fun noteRequestSent(nowMs: Long = clock()) {
        synchronized(lock) {
            if (_state == Liveness.State.Closing || _state == Liveness.State.Closed) return
            if (firstRequestAtMs == null) {
                _firstRequestAtMs = nowMs
                firstRequestRxSeq = _rxSeq
            }
        }
    }

    /** 有效 Noise 块 / 明文有效消息到达：更新活动、rxSeq；若已有探测，只解除静默（不推导 RTT）。 */
    fun noteActivity(nowMs: Long = clock()): Liveness.ProbeOutcome? {
        synchronized(lock) {
            if (_state == Liveness.State.Closing || _state == Liveness.State.Closed) return null
            _rxSeq += 1
            _lastRxAtMs = maxOf(_lastRxAtMs, nowMs)
            val active = probe ?: return null
            probe = null
            resolvedProbe = active
            rttClaimedProbeId = null
            _state = if (_firstResponseSeen) Liveness.State.Healthy else Liveness.State.Fresh
            val out = Liveness.ProbeOutcome(active.snapshot(), Liveness.ProbeResultReason.Activity)
            lastOutcome = out
            return out
        }
    }

    /**
     * 应用帧层的因果证明：
     * - Response + knownResponse：本连接曾发出的请求 id（含已超时请求）的迟到 res，置 firstResponseSeen；
     * - Pong + probeId：仅与当前或刚被活动解除的探测 id 匹配时更新 RTT；普通/迟到/不匹配 pong 只作为活动（若尚未记账）。
     * 不在这里递增 rxSeq：Noise 已按解密块记账；明文 WS 在消息入口记账。
     */
    fun noteFrame(
        kind: Liveness.FrameKind,
        probeId: Long? = null,
        knownResponse: Boolean = false,
        nowMs: Long = clock(),
    ): Liveness.FrameEffect {
        synchronized(lock) {
            if (_state == Liveness.State.Closing || _state == Liveness.State.Closed) return Liveness.FrameEffect()
            var matchedResponse = false
            var firstNow = false
            var pongRtt: Long? = null
            var resolved: Liveness.ProbeSnapshot? = null
            when (kind) {
                Liveness.FrameKind.Response -> if (knownResponse) {
                    matchedResponse = true
                    if (!_firstResponseSeen) {
                        _firstResponseSeen = true
                        _firstResponseAtMs = nowMs
                        firstNow = true
                        if (_state == Liveness.State.Fresh) _state = Liveness.State.Healthy
                    }
                    val active = probe
                    if (active != null) {
                        probe = null
                        resolvedProbe = active
                        _state = Liveness.State.Healthy
                        resolved = active.snapshot()
                        lastOutcome = Liveness.ProbeOutcome(resolved, Liveness.ProbeResultReason.MatchedResponse)
                    }
                }
                Liveness.FrameKind.Pong -> {
                    val active = probe
                    val resolvedMatch = resolvedProbe
                    val target = when {
                        probeId != null && active != null && active.probeId == probeId -> active
                        probeId != null && resolvedMatch != null && resolvedMatch.probeId == probeId -> resolvedMatch
                        else -> null
                    }
                    if (target != null && rttClaimedProbeId != target.probeId) {
                        val sample = (nowMs - target.sentAtMs).coerceAtLeast(0)
                        rtt.add(sample)
                        rttClaimedProbeId = target.probeId
                        pongRtt = sample
                        if (active === target) {
                            probe = null
                            resolvedProbe = target
                            _lastRxAtMs = maxOf(_lastRxAtMs, nowMs)
                            _state = if (_firstResponseSeen) Liveness.State.Healthy else Liveness.State.Fresh
                            resolved = target.snapshot()
                            lastOutcome = Liveness.ProbeOutcome(resolved, Liveness.ProbeResultReason.MatchedPong)
                        }
                    } else if (active != null) {
                        // 老 Core 只回普通 pong / 不匹配 id / 迟到回包仍是有效入站活动：解除静默，但不伪造 RTT。
                        probe = null
                        resolvedProbe = active
                        _lastRxAtMs = maxOf(_lastRxAtMs, nowMs)
                        _state = if (_firstResponseSeen) Liveness.State.Healthy else Liveness.State.Fresh
                        resolved = active.snapshot()
                        lastOutcome = Liveness.ProbeOutcome(resolved, Liveness.ProbeResultReason.Activity)
                    }
                }
                Liveness.FrameKind.Other -> Unit
            }
            return Liveness.FrameEffect(matchedResponse, firstNow, pongRtt, resolved)
        }
    }

    /** 每个调度拍由 pinger 调一次：处理挂起、到期原因、合并与超时判死。 */
    fun evaluate(nowMs: Long, activeTurns: Boolean, longInvoke: Boolean): Liveness.TickPlan {
        synchronized(lock) {
            if (_state == Liveness.State.Closing || _state == Liveness.State.Closed) return Liveness.TickPlan.None
            val prevTick = lastTickAtMs
            lastTickAtMs = nowMs
            if (prevTick != null) {
                val elapsed = nowMs - prevTick
                if (elapsed.coerceAtLeast(0) - config.tickMs >= config.suspendGapMs) {
                    val gap = (elapsed - config.tickMs).coerceAtLeast(0)
                    probe?.let { it.sentAtMs += gap; it.deadlineMs += gap }
                    resolvedProbe?.let { it.sentAtMs += gap }
                    _lastRxAtMs += gap
                    _firstRequestAtMs = _firstRequestAtMs?.plus(gap)
                    idleAnchorMs += gap
                    pendingReasons.add(Liveness.ProbeReason.Wake)
                }
            }
            val due = LinkedHashSet<Liveness.ProbeReason>()
            val fr = _firstRequestAtMs
            if (_state == Liveness.State.Fresh && !_firstResponseSeen && fr != null &&
                nowMs - maxOf(fr, _lastRxAtMs) >= config.firstReplyMs) {
                due.add(Liveness.ProbeReason.FirstRequest)
            }
            if (Liveness.stalled(activeTurns, nowMs - _lastRxAtMs, config.stallMs, longInvoke)) {
                due.add(Liveness.ProbeReason.TurnStalled)
            }
            if (nowMs - idleAnchorMs >= config.pingIntervalMs) due.add(Liveness.ProbeReason.Idle)

            val active = probe
            if (active != null) {
                mergeLocked(active, due + pendingReasons)
                pendingReasons.clear()
                if (nowMs >= active.deadlineMs && _rxSeq == active.rxSeqAtSend) {
                    val snap = active.snapshot()
                    val decision = closeLocked(
                        Liveness.CloseCause.ProbeTimeout(
                            probeId = snap.probeId,
                            reasons = snap.reasons,
                            waitMs = snap.waitMs,
                            quietMs = nowMs - _lastRxAtMs,
                            rxSeqAtSend = snap.rxSeqAtSend,
                            firstResponseSeen = _firstResponseSeen,
                            queuedBytes = snap.queuedBytes,
                            uploading = snap.uploading,
                            longInvoke = snap.longInvoke,
                        ), nowMs, snap,
                    )
                    lastOutcome = Liveness.ProbeOutcome(snap, Liveness.ProbeResultReason.Timeout)
                    return Liveness.TickPlan.Close(decision)
                }
                return Liveness.TickPlan.None
            }
            val all = LinkedHashSet<Liveness.ProbeReason>()
            all.addAll(due)
            all.addAll(pendingReasons)
            if (all.isNotEmpty()) return Liveness.TickPlan.SendProbe(all)
            return Liveness.TickPlan.None
        }
    }

    /**
     * 原子地创建唯一在途探测并在锁内调用 [send]（实际只是把 ping 入 OkHttp 的 FIFO 队列，很快）。
     * 入站回调也在同一把锁上排队，因此「发 ping 前收到的活动」或「发 ping 后收到的活动」有唯一先后。
     */
    fun startProbe(
        nowMs: Long,
        reasons: Set<Liveness.ProbeReason>,
        queuedBytes: Long,
        uploading: Boolean,
        longInvoke: Boolean,
        send: (Long) -> Boolean,
    ): Liveness.ProbeStart {
        synchronized(lock) {
            if (_state == Liveness.State.Closing || _state == Liveness.State.Closed) {
                return Liveness.ProbeStart.Failed(closeDecision ?: closeLocked(Liveness.CloseCause.Local("closed"), nowMs, null))
            }
            val active = probe
            if (active != null) {
                mergeLocked(active, reasons + pendingReasons)
                pendingReasons.clear()
                return Liveness.ProbeStart.Already(active.snapshot())
            }
            val all = LinkedHashSet<Liveness.ProbeReason>()
            all.addAll(reasons)
            all.addAll(pendingReasons)
            pendingReasons.clear()
            if (all.isEmpty()) all.add(Liveness.ProbeReason.Foreground)
            probeSeq += 1
            val floor = Liveness.floorFor(all, config)
            val base = rtt.waitMs(floor, config.capMs)
            val wait = when {
                queuedBytes > 0 || uploading -> maxOf(base, config.busyMs)
                longInvoke -> maxOf(base, config.longInvokeMs)
                else -> base
            }
            val p = MutableProbe(generation, probeSeq, all, nowMs, _rxSeq, nowMs + wait, wait, base, queuedBytes, uploading, longInvoke)
            probe = p
            resolvedProbe = null
            rttClaimedProbeId = null
            _state = Liveness.State.Probing
            lastProbeAtMs = nowMs
            idleAnchorMs = nowMs
            val ok = try { send(p.probeId) } catch (_: Throwable) { false }
            if (!ok) {
                val snap = p.snapshot()
                probe = null
                val decision = closeLocked(Liveness.CloseCause.PingSendFailed(p.probeId), nowMs, snap)
                lastOutcome = Liveness.ProbeOutcome(snap, Liveness.ProbeResultReason.PingSendFailed)
                return Liveness.ProbeStart.Failed(decision)
            }
            return Liveness.ProbeStart.Started(p.snapshot())
        }
    }

    /** 由 non-pinger 路径关闭连接（切网、换入口、停用、对端关闭、网络出错）。首个原因被保留。 */
    fun beginClose(cause: Liveness.CloseCause, nowMs: Long = clock()): Liveness.CloseAttempt {
        synchronized(lock) {
            closeDecision?.let { return Liveness.CloseAttempt(false, it) }
            val decision = closeLocked(cause, nowMs, probe?.snapshot())
            return Liveness.CloseAttempt(true, decision)
        }
    }

    private fun closeLocked(cause: Liveness.CloseCause, nowMs: Long, probeSnap: Liveness.ProbeSnapshot?): Liveness.CloseDecision {
        closeDecision?.let { return it }
        val old = _state
        _state = Liveness.State.Closing
        val decision = Liveness.CloseDecision(
            generation = generation,
            cause = cause,
            probe = probeSnap,
            stateAtClose = old,
            firstResponseSeen = _firstResponseSeen,
            firstResponseAtMs = _firstResponseAtMs,
            lastRxAtMs = _lastRxAtMs,
            rxSeq = _rxSeq,
            rttAvgMs = rtt.avgMs,
            atMs = nowMs,
        )
        closeDecision = decision
        probe = null
        pendingReasons.clear()
        return decision
    }

    fun markClosed() {
        synchronized(lock) {
            if (_state == Liveness.State.Closing || _state == Liveness.State.Closed) _state = Liveness.State.Closed
        }
    }

    fun quietFor(nowMs: Long): Long = synchronized(lock) { nowMs - _lastRxAtMs }
}
