// 统一连接健康状态机纯逻辑回归：可控单调时钟，不依赖 Android / OkHttp。
package dev.yoli.pam.net

import dev.yoli.pam.net.Liveness.CloseCause
import dev.yoli.pam.net.Liveness.FrameKind
import dev.yoli.pam.net.Liveness.ProbeReason
import dev.yoli.pam.net.Liveness.State
import dev.yoli.pam.net.Liveness.TickPlan
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class LivenessStateTest {
    private var t = 1_000L
    private val cfg = Liveness.Config(
        firstFloorMs = 3_000, urgentFloorMs = 5_000, idleFloorMs = 10_000, capMs = 15_000,
        pingIntervalMs = 25_000, stallMs = 2_000, firstReplyMs = 6_000, tickMs = 250,
    )
    private fun machine(initialRtt: Long? = null, gen: Long = 7L) =
        ConnectionLiveness(gen, initialRtt, initialLastRxAtMs = t, config = cfg, clock = { t })

    private fun start(m: ConnectionLiveness, reasons: Set<ProbeReason>, queued: Long = 0, uploading: Boolean = false, long: Boolean = false): Liveness.ProbeStart =
        m.startProbe(t, reasons, queued, uploading, long) { true }

    @Test fun helloRttSeedsFirstUrgentAndIdleBudgets() {
        val rtts = listOf(100L to 3_000L, 1_500L to 6_000L, 3_390L to 13_560L, 7_479L to 15_000L)
        for ((hello, expectedFirst) in rtts) {
            val m = machine(initialRtt = hello)
            val first = start(m, setOf(ProbeReason.FirstRequest)) as Liveness.ProbeStart.Started
            assertEquals("hello=$hello FirstRequest", expectedFirst, first.probe.waitMs)
            assertEquals(expectedFirst, first.probe.baseWaitMs)
        }
        val fast = machine(initialRtt = 20)
        assertEquals(5_000L, (start(fast, setOf(ProbeReason.Foreground)) as Liveness.ProbeStart.Started).probe.waitMs)
        val idle = machine(initialRtt = 20)
        assertEquals(10_000L, (start(idle, setOf(ProbeReason.Idle)) as Liveness.ProbeStart.Started).probe.waitMs)
        val slowIdle = machine(initialRtt = 4_000)
        assertEquals(15_000L, (start(slowIdle, setOf(ProbeReason.Idle)) as Liveness.ProbeStart.Started).probe.waitMs)
    }

    @Test fun singleProbeMergesReasonsWidensButNeverResetsOrShortensDeadline() {
        val m = machine(initialRtt = 100)
        val p1 = (start(m, setOf(ProbeReason.FirstRequest)) as Liveness.ProbeStart.Started).probe
        assertEquals(7L, p1.generation)
        assertEquals(3_000L, p1.waitMs); assertEquals(t + 3_000, p1.deadlineMs)
        t += 500
        m.requestProbe(ProbeReason.RpcTimeout)
        val p2 = m.probeSnapshot!!
        assertEquals(p1.probeId, p2.probeId)
        assertEquals(p1.sentAtMs, p2.sentAtMs) // 不重新起表
        assertEquals(5_000L, p2.waitMs)
        assertEquals(p1.sentAtMs + 5_000, p2.deadlineMs)
        assertTrue(p2.reasons.containsAll(setOf(ProbeReason.FirstRequest, ProbeReason.RpcTimeout)))
        repeat(5) { m.requestProbe(ProbeReason.Foreground) }
        val p3 = m.probeSnapshot!!
        assertEquals(p2.deadlineMs, p3.deadlineMs)
        val again = m.startProbe(t, setOf(ProbeReason.RpcTimeout), 0, false, false) { true }
        assertTrue(again is Liveness.ProbeStart.Already)

        // Idle 10 s 探测已建立后合并更短原因：期限不得被缩短
        val idle = machine(initialRtt = 100)
        val ip = (start(idle, setOf(ProbeReason.Idle)) as Liveness.ProbeStart.Started).probe
        idle.requestProbe(ProbeReason.FirstRequest)
        assertEquals(10_000L, ip.waitMs)
        assertEquals(ip.deadlineMs, idle.probeSnapshot!!.deadlineMs)
        assertEquals(ip.sentAtMs, idle.probeSnapshot!!.sentAtMs)
    }

    @Test fun sameMillisecondActivityUsesRxSeqAndPreventsDeadlineClose() {
        val m = machine(initialRtt = 100)
        val p = (start(m, setOf(ProbeReason.FirstRequest)) as Liveness.ProbeStart.Started).probe
        t = p.sentAtMs // 同毫秒入站
        val out = m.noteActivity(t)
        assertNotNull(out)
        assertEquals(1L, m.rxSeq)
        assertEquals(State.Fresh, m.state)
        assertNull(m.probeSnapshot)
        t = p.deadlineMs
        assertEquals(TickPlan.None, m.evaluate(t, activeTurns = false, longInvoke = false))
        assertFalse(m.isClosingOrClosed)
    }

    @Test fun exactDeadlineAndInboundHaveDeterministicSingleOrder() {
        val closeFirst = machine(initialRtt = 100)
        val p = (start(closeFirst, setOf(ProbeReason.FirstRequest)) as Liveness.ProbeStart.Started).probe
        t = p.deadlineMs
        val plan = closeFirst.evaluate(t, false, false)
        assertTrue(plan is TickPlan.Close)
        val d = (plan as TickPlan.Close).decision
        assertEquals(State.Closing, closeFirst.state)
        assertEquals(State.Probing, d.stateAtClose)
        assertTrue(d.cause is CloseCause.ProbeTimeout)
        assertNull("Closing 之后到达的同刻活动不能再改判", closeFirst.noteActivity(t))
        val other = closeFirst.beginClose(CloseCause.Local("late"))
        assertFalse("首个关闭原因不可覆盖", other.first)
        assertEquals("probe_timeout", closeFirst.closeCause!!.source)
        closeFirst.markClosed()
        assertEquals(State.Closed, closeFirst.state)

        val inboundFirst = machine(initialRtt = 100)
        val p2 = (start(inboundFirst, setOf(ProbeReason.FirstRequest)) as Liveness.ProbeStart.Started).probe
        t = p2.deadlineMs
        assertNotNull(inboundFirst.noteActivity(t))
        assertEquals(TickPlan.None, inboundFirst.evaluate(t, false, false))
        assertFalse(inboundFirst.isClosingOrClosed)
    }

    @Test fun matchedPongIsOnlyCausalRttSamplePlainAndLatePongsDoNotPollute() {
        val m = machine(initialRtt = 1_000)
        t = 2_000
        val p1 = (start(m, setOf(ProbeReason.FirstRequest)) as Liveness.ProbeStart.Started).probe
        m.noteActivity(2_100) // 先来旧事件：解除静默
        assertEquals(State.Fresh, m.state)
        t = 2_100
        val e1 = m.noteFrame(FrameKind.Pong, probeId = p1.probeId, nowMs = 2_100)
        assertEquals(100L, e1.pongRttMs) // 真实 pong 的往返，而不是旧事件的 100 ms 偏差
        assertEquals((1_000L * 7 + 100) / 8, m.rttAvgMs)

        // 先旧事件、再真 pong，仍可按 probe_id 认领真实 RTT（resolvedProbe 不被纯活动覆盖）
        t = 3_000
        val p2 = (start(m, setOf(ProbeReason.FirstRequest)) as Liveness.ProbeStart.Started).probe
        m.noteActivity(3_100)
        m.noteActivity(3_150)
        val e2 = m.noteFrame(FrameKind.Pong, probeId = p2.probeId, nowMs = 3_250)
        assertEquals(250L, e2.pongRttMs)

        // 老 Core 只有普通 pong：可解除静默，但绝不更新 RTT
        val avgBefore = m.rttAvgMs
        t = 4_000
        start(m, setOf(ProbeReason.Foreground))
        m.noteActivity(4_050)
        val plain = m.noteFrame(FrameKind.Pong, probeId = null, nowMs = 4_060)
        assertNull(plain.pongRttMs)
        assertEquals(avgBefore, m.rttAvgMs)

        // 上个探测的迟到 pong 晚于下一次探测：不能归入新探测 RTT
        t = 5_000
        val p4 = (start(m, setOf(ProbeReason.FirstRequest)) as Liveness.ProbeStart.Started).probe
        val lateOld = m.noteFrame(FrameKind.Pong, probeId = p4.probeId - 1, nowMs = 5_100)
        assertNull(lateOld.pongRttMs)
        assertEquals(avgBefore, m.rttAvgMs)
        // p4 被上面 unmatched 入站作为活动解除，不能再用未匹配回包伪造 RTT
        assertNull(m.noteFrame(FrameKind.Pong, probeId = 999_999, nowMs = 5_200).pongRttMs)
    }

    @Test fun responseProofAndBusinessResultAreSeparateFromRtt() {
        val m = machine(initialRtt = 100)
        val p = (start(m, setOf(ProbeReason.TurnStalled)) as Liveness.ProbeStart.Started).probe
        val avg = m.rttAvgMs
        val offConn = m.noteFrame(FrameKind.Response, knownResponse = false, nowMs = t + 10)
        assertFalse(offConn.matchedResponse); assertFalse(m.firstResponseSeen)
        val matched = m.noteFrame(FrameKind.Response, knownResponse = true, nowMs = t + 10)
        assertTrue(matched.matchedResponse); assertTrue(matched.firstResponseNow)
        assertTrue(m.firstResponseSeen); assertEquals(State.Healthy, m.state)
        assertNull(matched.pongRttMs)
        assertEquals(avg, m.rttAvgMs) // 业务响应只证业务往返，不写精确心跳 RTT
        assertNull(m.probeSnapshot)
        // 已超时请求的迟到 res（id 属于本连接）仍可完成 firstResponse 证明
        val m2 = machine(initialRtt = 100)
        val late = m2.noteFrame(FrameKind.Response, knownResponse = true, nowMs = t + 50)
        assertTrue(late.firstResponseNow); assertEquals(State.Healthy, m2.state)
        assertFalse(m2.noteFrame(FrameKind.Response, knownResponse = true, nowMs = t + 60).firstResponseNow)
    }

    @Test fun firstRequestStallIdleAndBusyFloors() {
        val m = machine(initialRtt = 100)
        m.noteRequestSent(t)
        assertEquals(TickPlan.None, m.evaluate(t + 5_999, false, false))
        val due = m.evaluate(t + 6_000, false, false)
        assertTrue(due is TickPlan.SendProbe)
        assertEquals(setOf(ProbeReason.FirstRequest), (due as TickPlan.SendProbe).reasons)

        val stalled = machine(initialRtt = 100)
        val plan = stalled.evaluate(t + 2_000, activeTurns = true, longInvoke = false)
        assertEquals(setOf(ProbeReason.TurnStalled), (plan as TickPlan.SendProbe).reasons)
        assertEquals(TickPlan.None, stalled.evaluate(t + 2_000, activeTurns = true, longInvoke = true))

        val idle = machine(initialRtt = 100)
        val idlePlan = idle.evaluate(t + 25_000, false, false)
        assertEquals(setOf(ProbeReason.Idle), (idlePlan as TickPlan.SendProbe).reasons)

        val busy = machine(initialRtt = 100)
        val bp = start(busy, setOf(ProbeReason.Foreground), queued = 64 * 1024) as Liveness.ProbeStart.Started
        assertEquals(Liveness.BUSY_PONG_MS, bp.probe.waitMs)
        val up = machine(initialRtt = 100)
        val upP = start(up, setOf(ProbeReason.Foreground), uploading = true) as Liveness.ProbeStart.Started
        assertEquals(Liveness.BUSY_PONG_MS, upP.probe.waitMs)
        val long = machine(initialRtt = 100)
        val lp = start(long, setOf(ProbeReason.Foreground), long = true) as Liveness.ProbeStart.Started
        assertEquals(Liveness.LONG_INVOKE_PONG_MS, lp.probe.waitMs)
    }

    @Test fun suspendedGapIsExcludedFromDeadlineAndRtt() {
        val m = machine(initialRtt = 100)
        val p = (start(m, setOf(ProbeReason.FirstRequest)) as Liveness.ProbeStart.Started).probe
        t = p.sentAtMs + 250
        m.evaluate(t, false, false)
        // 下一拍晚了约 61 s（进程冻结）：挂起时间不累计静默，也不计入 pong RTT
        t += 61_000
        assertEquals(TickPlan.None, m.evaluate(t, false, false))
        val shifted = m.probeSnapshot!!
        assertEquals(p.probeId, shifted.probeId)
        assertTrue(shifted.deadlineMs > t)
        val e = m.noteFrame(FrameKind.Pong, probeId = p.probeId, nowMs = t)
        assertEquals(500L, e.pongRttMs) // 冻结前已运行 250 ms + 恢复后的一个名义节拍 250 ms；不含冻结的 60.75 s
    }

    @Test fun pingSendFailureBecomesFirstCloseCause() {
        val m = machine(initialRtt = 100)
        val r = m.startProbe(t, setOf(ProbeReason.Foreground), 0, false, false) { false }
        assertTrue(r is Liveness.ProbeStart.Failed)
        val d = (r as Liveness.ProbeStart.Failed).decision
        assertTrue(d.cause is CloseCause.PingSendFailed)
        assertEquals(State.Closing, m.state)
        assertFalse(m.beginClose(CloseCause.Local("later")).first)
        assertEquals("ping_send_failed", m.closeCause!!.source)
    }
}
