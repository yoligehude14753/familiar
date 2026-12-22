// 聊天「在忙 / 空闲」状态机（顶栏「努力工作中」、对话区「正在思考…」、停止钮）：正常结束、停止、做完待续、返回前台、切后台后重连、超时兜底各一条，
// 外加 0.3.9.75 手机冒烟第 2 轮 N-2 的根因回放（点手机任务卡按钮没有回合、没人收乐观亮起的「回复中」）。
// 跑：ops/release/tools/daheng_android.sh（单测 :app:testCnDebugUnitTest）
package dev.yoli.pam.ui

import dev.yoli.pam.proto.AgentStatus
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class TurnMachineTest {
    private fun base() = ChatState(sessionId = "main", isMain = true)
    /** 用户发了一句：本端乐观亮起 */
    private fun sent(s: ChatState = base()) = s.copy(turnActive = true)
    private fun working(s: ChatState) = TurnMachine.applyStatus(s, "working", 0, TurnInfo("thinking", "正在思考"))
    private fun idle(s: ChatState, bg: Int = 0) = TurnMachine.applyStatus(s, "idle", bg)

    // ---------- 正常结束 ----------
    @Test fun normalEndTurnDoneThenIdle() {
        var s = working(sent())
        assertEquals("working", s.busy)
        s = TurnMachine.turnDone(s, quiet = false)
        assertEquals("working", s.busy) // Core 的 activity 还没变：以 Core 为准，等 idle
        s = idle(s)
        assertEquals("idle", s.busy)
        assertFalse(s.turnActive)
        assertEquals(null, s.turn)
    }

    @Test fun normalEndIdleAloneAlsoClears() {
        var s = working(sent())
        s = idle(s) // turn_done 丢了，只有 idle 到：Core 确认过之前在忙，收起本地 turnActive
        assertEquals("idle", s.busy)
        assertFalse(s.turnActive)
    }

    @Test fun idleBeforeFirstWorkingDoesNotCancelFreshSend() {
        // 发出后、首个 working 到达前，上一轮迟到的 idle 不能把这一句的「回复中」误收
        val s = idle(sent())
        assertTrue(s.turnActive)
        assertEquals("working", s.busy)
    }

    @Test fun quietTurnDoneDoesNotTouchUsersTurn() {
        val s = TurnMachine.turnDone(working(sent()), quiet = true)
        assertTrue(s.turnActive)
        assertEquals("working", s.busy)
    }

    // ---------- 停止 ----------
    @Test fun stopCollapsesImmediatelyAndStaysIdle() {
        var s = working(sent())
        s = TurnMachine.stopped(s)
        assertEquals("idle", s.busy) // 停止键按下就收起
        assertTrue(s.stopping)
        s = TurnMachine.turnDone(s, quiet = false)
        s = idle(s)
        assertEquals("idle", s.busy)
        assertFalse(s.stopping)
        // 停止期间迟到的 working 不把状态亮回来
        val late = TurnMachine.applyStatus(TurnMachine.stopped(working(sent())), "working", 0)
        assertEquals("idle", late.busy)
    }

    // ---------- 做完待续 ----------
    @Test fun parkedPhoneTaskIsNotBusy() {
        // 手机任务进「做完待续」：Core 重发 idle + background 0；老 Core 还报 background 1 也不算「努力工作中」（后台件数不进 busy）
        val s = idle(working(sent()), bg = 1)
        assertEquals("idle", s.busy)
        assertEquals(1, s.background)
        assertEquals("idle", idle(s, bg = 0).busy)
    }

    // ---------- 返回前台 ----------
    @Test fun returningToForegroundAfterTaskFinishedShowsIdleViaSnapshot() {
        // 手机任务在后台跑、Familiar 被挤到后台；任务做完回到前台时连接快照里这个会话已是 idle
        val s = TurnMachine.reconnect(working(sent()), AgentStatus("main", "idle", 0))
        assertEquals("idle", s.busy)
        assertFalse(s.turnActive)
        assertEquals(null, s.turn)
    }

    // ---------- 切后台后重连 ----------
    @Test fun reconnectKeepsBusyWhenCoreStillWorking() {
        val s = TurnMachine.reconnect(sent(), AgentStatus("main", "working", 0))
        assertEquals("working", s.busy)
        assertTrue(s.turnActive)
    }

    @Test fun reconnectMissingSessionMeansIdle() {
        // 快照里没有这个会话（只列非 idle）：断线期间结束了
        val s = TurnMachine.reconnect(working(sent()), null)
        assertEquals("idle", s.busy)
    }

    @Test fun reconnectWhileApprovalPendingShowsApproval() {
        val s = TurnMachine.reconnect(sent(), AgentStatus("main", "needs_approval", 0))
        assertEquals("needs_approval", s.busy)
    }

    // ---------- 点卡一律起一轮主模型回复（M49）：不再有「没起回合」要靠回包 phone 键收口的情形 ----------
    @Test fun optionClickTurnIsClosedByTurnDoneLikeTyping() {
        var s = sent()
        s = idle(s)
        assertTrue("点卡乐观亮起的「回复中」和打字一样，由这一轮的 turn_done 收", s.turnActive && s.busy == "working")
        assertEquals("idle", TurnMachine.turnDone(s, quiet = false).busy)
    }

    // ---------- 超时兜底 ----------
    private val t0 = 1_000_000L

    @Test fun watchdogNotDueWhenIdleOrOffline() {
        assertFalse(TurnMachine.verifyDue(base(), true, t0 + 60_000, t0, 0))
        assertFalse(TurnMachine.verifyDue(sent(), false, t0 + 60_000, t0, 0))
    }

    @Test fun watchdogWaitsForQuietPeriodAndThrottles() {
        val s = sent()
        assertFalse(TurnMachine.verifyDue(s, true, t0 + TurnMachine.QUIET_MS - 1, t0, 0))
        assertTrue(TurnMachine.verifyDue(s, true, t0 + TurnMachine.QUIET_MS, t0, 0))
        // 刚核对过：再等一个 RECHECK 间隔
        assertFalse(TurnMachine.verifyDue(s, true, t0 + 40_000, t0, t0 + 25_000))
        assertTrue(TurnMachine.verifyDue(s, true, t0 + 60_000, t0, t0 + 10_000))
    }

    @Test fun watchdogSkipsApprovalWaits() {
        val s = TurnMachine.applyStatus(sent(), "needs_approval", 0)
        assertFalse(TurnMachine.verifyDue(s, true, t0 + 600_000, t0, 0))
    }

    @Test fun watchdogClosesStuckBusyWhenCoreSaysIdle() {
        // 答案出来后顶栏仍忙 4 分钟：核对 → Core 说 idle → 收口，停止钮、顶栏、对话区同时恢复
        val stuck = idle(sent())
        assertEquals("working", stuck.busy)
        assertTrue(TurnMachine.verifyDue(stuck, true, t0 + 240_000, t0, 0))
        val s = TurnMachine.verified(stuck, "idle", 0)
        assertEquals("idle", s.busy)
        assertFalse(s.turnActive)
    }

    @Test fun watchdogKeepsBusyWhenCoreStillWorkingAndFillsMissedWorking() {
        val missed = sent() // 本端没收到 working 帧
        val s = TurnMachine.verified(missed, "working", 2)
        assertEquals("working", s.busy)
        assertEquals("working", s.activity)
        assertEquals(2, s.background)
        assertTrue(s.turnActive)
    }

    @Test fun watchdogIgnoresFailedOrMissingCheck() {
        val s = sent()
        assertEquals(s, TurnMachine.verified(s, null))
    }

    @Test fun watchdogClearsStaleWorkingFromMissedIdleFrame() {
        // 本端的 activity 停在 working（idle 帧丢在切后台期间），Core 实际早已空闲
        val s = TurnMachine.verified(working(sent()), "idle", 0)
        assertEquals("idle", s.busy)
        assertEquals("idle", s.activity)
    }
}
