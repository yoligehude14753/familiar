// P1：一次加入停在整屏类终态（WrongCore / Removed / Outdated）之后，用户点重试 / 贴新链接，界面不能在第一拍就把刚写进去的
// pendingJoin 判死（那样会立刻打回 Unreachable + 旧错误卡，新的链接永远进不到真正的连接）。
// JoinAttemptGuard 是那一拍的纯逻辑（App.kt 的 combine 每拍问它一次，见 JoinWakeTest 的静态守卫）：
// 换了一轮加入或进度变了就重记；只有本次加入真进过 Connecting，终态才算这次加入的结果。
package dev.yoli.pam

import dev.yoli.pam.net.ConnState
import dev.yoli.pam.net.JoinProgress
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class JoinAttemptGuardTest {
    @Test fun staleTerminalOfLastRoundIsNotThisJoinsResult() {
        val g = JoinAttemptGuard()
        // 上一轮停在 Removed；用户点重试 → join() 先 joinSeq +1、再写 joinProgress = Connecting，client.state 还是那个旧 Removed
        assertFalse("旧终态不算这次加入停住了", g.observe(1, JoinProgress.Connecting, ConnState.Removed))
        assertFalse("Outdated 同理", g.observe(1, JoinProgress.Connecting, ConnState.Outdated("core")))
        assertFalse("WrongCore 同理", g.observe(1, JoinProgress.Connecting, ConnState.WrongCore("h", "http://192.168.1.5:18810")))
    }

    @Test fun terminalCountsOnceThisJoinHasSeenConnecting() {
        val g = JoinAttemptGuard()
        assertFalse(g.observe(1, JoinProgress.Connecting, ConnState.Removed))
        assertTrue("真进了连接中", g.observe(1, JoinProgress.Connecting, ConnState.Connecting(0)))
        assertTrue("本次加入真停在终态：该说清原因 + 给脱困动作", g.observe(1, JoinProgress.Connecting, ConnState.Removed))
    }

    @Test fun newRoundStartsFromScratch() {
        val g = JoinAttemptGuard()
        assertTrue(g.observe(1, JoinProgress.Connecting, ConnState.Connecting(0)))
        // 再点一次加入（重放同一条链接）：joinSeq +1，而 state 那一刻还挂着上一轮的终态
        assertFalse("新一轮从头记「见过连接中」", g.observe(2, JoinProgress.Connecting, ConnState.Removed))
        assertTrue("新一轮自己进过连接中才算", g.observe(2, JoinProgress.Connecting, ConnState.Connecting(0)))
    }

    @Test fun progressChangeAloneAlsoResets() {
        val g = JoinAttemptGuard()
        assertTrue(g.observe(1, JoinProgress.Connecting, ConnState.Connecting(0)))
        // 「再试一次」在没有链接时由界面自己把进度从 Unreachable 拨回 Connecting（joinSeq 不变）：也要算新的一拍
        assertFalse(g.observe(1, JoinProgress.Unreachable, ConnState.Removed))
        assertFalse("进度一变就把上一轮的「见过连接中」丢掉", g.observe(1, JoinProgress.Connecting, ConnState.Removed))
    }

    @Test fun waitingInsideTheWindowKeepsWorking() {
        val g = JoinAttemptGuard()
        assertTrue(g.observe(1, JoinProgress.Connecting, ConnState.Connecting(0)))
        // 窗口内没连上 → Waiting：进度会由界面改成 Retrying，那一拍 guard 归零；App 那侧靠 `jp == Retrying` 认它（静态守卫在 JoinWakeTest）
        assertFalse(g.observe(1, JoinProgress.Retrying, ConnState.Waiting(1, 2_000L, "timeout")))
        assertTrue("下一次尝试又进了连接中", g.observe(1, JoinProgress.Retrying, ConnState.Connecting(1)))
    }
}
