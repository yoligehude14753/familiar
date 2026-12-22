// 「一次加入停在整屏类终态后，扫码 / 粘贴 / 再试一次还能不能进门」（P1 回归守卫）。
// 连接循环在 Removed / WrongCore / Outdated 三种终态里各自 sleep 在自己的唤醒通道上：
//   Removed → CoreClient.rejoin()、WrongCore → CoreClient.resolveWrongCore()、Outdated → reconnectNow(user = true)。
// 以前 join() 只叫 Removed 那一条、reconnectNow() 又不带 user，停在 WrongCore / Outdated 时新的加入链接与「再试一次」全失效。
package dev.yoli.pam

import dev.yoli.pam.net.ConnState
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class JoinWakeTest {
    private fun src(rel: String): String =
        (File("src/main/$rel").takeIf { it.exists() } ?: File("app/src/main/$rel")).readText()

    private fun app(): String = src("java/dev/yoli/pam/App.kt")
    private fun coreClient(): String = src("java/dev/yoli/pam/net/CoreClient.kt")
    private fun firstOpen(): String = src("java/dev/yoli/pam/ui/FirstOpenScreen.kt")

    /** body[start] 起、括号配平到结束的那一段源码：静态守卫只看一个函数自己的代码，不被同文件里别处的调用蒙过 */
    private fun block(s: String, start: Int): String {
        val open = s.indexOf('{', start)
        require(open >= 0) { "找不到起点后的函数体" }
        var depth = 0
        for (i in open until s.length) {
            when (s[i]) {
                '{' -> depth++
                '}' -> { depth--; if (depth == 0) return s.substring(start, i + 1) }
            }
        }
        return s.substring(start)
    }

    private fun funBody(s: String, signature: String): String {
        val at = s.indexOf(signature)
        require(at >= 0) { "源码里找不到 $signature" }
        return block(s, at)
    }

    // ── 纯逻辑：当前状态该拍哪条唤醒通道 ──

    @Test fun joinWakeFollowsTerminalState() {
        assertEquals(JoinWake.Rejoin, joinWakeOf(ConnState.Removed))
        assertEquals(JoinWake.ResolveWrongCore, joinWakeOf(ConnState.WrongCore("0123456789abcdef", "http://192.168.1.5:18810")))
        // Outdated 睡在 wake + userRetry 上：由 reconnectNow(user = true) 接手，不走另外两条通道
        assertEquals(JoinWake.None, joinWakeOf(ConnState.Outdated("core")))
        assertEquals(JoinWake.None, joinWakeOf(ConnState.Outdated("client")))
        // 其余状态（还在连 / 还没连上 / 加入被终态拒绝）不该被当成整屏类终态乱叫醒
        assertEquals(JoinWake.None, joinWakeOf(ConnState.Connecting(0)))
        assertEquals(JoinWake.None, joinWakeOf(ConnState.JoinRejected("node_taken", "taken")))
        assertEquals(JoinWake.None, joinWakeOf(ConnState.AuthFailed("join_required")))
    }

    @Test fun stopCodesAreExactlyTheThreeWakeableStates() {
        // JOIN_STOP_CODES 里每个码都对应一个能叫醒的终态（Outdated 两种版本、WrongCore、Removed）
        assertTrue(JOIN_STOP_CODES.contains(JOIN_WRONG_CORE))
        assertTrue(JOIN_STOP_CODES.contains(JOIN_REMOVED))
        assertTrue(JOIN_STOP_CODES.contains(JOIN_CORE_TOO_OLD))
        assertTrue(JOIN_STOP_CODES.contains(JOIN_CLIENT_TOO_OLD))
        assertEquals(JOIN_WRONG_CORE, joinStopOf(ConnState.WrongCore("h", null))?.second)
        assertEquals(JOIN_REMOVED, joinStopOf(ConnState.Removed)?.second)
        assertEquals(JOIN_CORE_TOO_OLD, joinStopOf(ConnState.Outdated("core"))?.second)
        assertEquals(JOIN_CLIENT_TOO_OLD, joinStopOf(ConnState.Outdated("client"))?.second)
    }

    // ── 静态守卫：join() 与「再试一次」真的把三种终态都叫醒 ──

    @Test fun joinWakesEveryTerminalStateAndReconnectsAsUser() {
        val body = funBody(app(), "fun join(link: String?, keepJoinWindow: Boolean = false): Boolean {")
        assertTrue("join() 必须先按当前状态叫醒终态等待", "wakeJoinStopped()" in body)
        assertTrue("join() 要带 user = true（Outdated 只认用户亲手点的重试）", "reconnectNow(user = true)" in body)
        assertFalse("不能再出现不带 user 的 reconnectNow()：Outdated 会被它叫不醒", "reconnectNow()" in body)
        assertFalse("不能只叫 Removed 那一条通道", "is dev.yoli.pam.net.ConnState.Removed) client.rejoin()" in body)
    }

    @Test fun wakeJoinStoppedCoversRejoinAndWrongCore() {
        val body = funBody(app(), "private fun wakeJoinStopped()")
        assertTrue("Removed → rejoin", "JoinWake.Rejoin -> client.rejoin()" in body)
        assertTrue("WrongCore → resolveWrongCore", "JoinWake.ResolveWrongCore -> client.resolveWrongCore()" in body)
    }

    @Test fun retryButtonReplaysLinkFirstThenFallsBackToWake() {
        val body = funBody(firstOpen(), "fun retryJoinOrReconnect() {")
        // 有链接：重放同一条（join 自己会叫醒终态）；没链接：按状态叫醒 + reconnectNow(user = true)
        assertTrue("再试一次要先重放同一条链接", "g.retryJoin()" in body)
        assertTrue("没有链接时按状态叫醒终态", "g.wakeJoinStoppedAndReconnect()" in body)
        assertTrue(
            "先重放链接、再退到按状态叫醒",
            body.indexOf("g.retryJoin()") < body.indexOf("g.wakeJoinStoppedAndReconnect()"),
        )
        // 失败状态还是要清掉、连接遮罩还是要回到「正在连接」
        assertTrue("清 joinError", "g.joinError.value = null" in body)
        assertTrue("清 joinErrorCode", "g.joinErrorCode.value = null" in body)
        assertTrue("置 Connecting", "JoinProgress.Connecting" in body)
    }

    @Test fun userRetryIsWhatWakesOutdated() {
        // reconnectNow(user = true) 是 Outdated 的唯一出路口：静态确认这条链路还在
        val body = funBody(coreClient(), "fun reconnectNow(user: Boolean = false) {")
        // P1：只有真停在 Outdated（waitUserRetry 里、waitingUserRetry = true）时才置 userRetry；
        // 无条件置会让标志滞留到本次 connectOnce 结束，首次遇到 Outdated 时 getAndSet 立刻抓到那枚陈旧令牌 → 不经用户就重连
        assertTrue("只有正等用户重试时才置 userRetry", "if (waitingUserRetry) userRetry.set(true) else userRetry.set(false)" in body)
        assertFalse("不许再无条件置 userRetry（标志会滞留、把 Outdated 糊过去）",
            "if (user) { stats.clearDemoted(); userRetry.set(true)" in body)
        assertTrue("reconnectNow 还要叫醒加入被拒那条", "joinRejectWake.trySend(Unit)" in body)
        assertTrue("进入连接循环", "start()" in body)
        // 停在 Outdated 里不能把刚置上的 userRetry 清掉：用户可能就在这一轮进门时点的；但**离开**时必须清残留
        val wait = funBody(coreClient(), "private suspend fun waitUserRetry(side: String) {")
        assertTrue("等用户重试", "while (!userRetry.getAndSet(false)) wake.receive()" in wait)
        val consumeAt = wait.indexOf("while (!userRetry.getAndSet(false))")
        val clearAt = wait.indexOf("userRetry.set(false)")
        assertTrue("离开这个等待要清掉残留标志（否则下一个 Outdated 被糊过去）", clearAt > consumeAt)
        assertTrue("清残留放在 finally 里（循环被取消也要放掉）",
            clearAt > wait.indexOf("finally") && wait.indexOf("finally") > consumeAt)
        // 先立「我在等用户」再改状态：reconnectNow 看到 Outdated 时 waitingUserRetry 一定已经是 true
        assertTrue("先立等待标志，再 setState(Outdated)",
            wait.indexOf("waitingUserRetry = true") < wait.indexOf("setState(ConnState.Outdated(side))"))
        assertTrue("离开时把等待标志放下", "waitingUserRetry = false" in wait)
        // waitWrongCore / waitRejoin 睡的通道名（join 侧按这些名字叫）
        val cc = coreClient()
        assertTrue("WrongCore 等 wrongCoreWake", "wrongCoreWake.receive()" in cc && "fun resolveWrongCore()" in cc)
        assertTrue("Removed 等 rejoinWake", "rejoinWake.receive()" in cc && "fun rejoin()" in cc)
    }

    // ── P1：终态（WrongCore / Removed / Outdated）只在本次加入真进过 Connecting 之后才算结果 ──

    @Test fun stopStateOnlyCountsAfterThisJoinSawConnecting() {
        val app = app()
        // 上一轮停在终态时 client.state 还是那个旧终态：join() 刚写 joinProgress = Connecting 的那一拍要能靠 joinSeq 认出「新一轮」
        assertTrue("三路合并：state × 本次加入进度 × 第几次加入",
            "combine(client.state, joinProgress, joinSeq)" in app)
        assertTrue("每拍先问守卫（换轮 / 换进度它自己归零）",
            "val sawConnecting = guard.observe(seq, jp, st)" in app)
        assertTrue("守卫是纯逻辑类（行为单测见 JoinAttemptGuardTest）", "class JoinAttemptGuard" in app)
        // 终态分支必须带着 sawConnecting 守卫（和 Waiting / AuthFailed 同一条）
        val stopAt = app.indexOf("joinStopOf(st)")
        assertTrue("终态判定要守卫 sawConnecting", "if (sawConnecting) joinStopOf(st)?.let" in app)
        assertTrue("守卫就在终态判定那一行", stopAt > 0)
        assertFalse("不许有无条件接终态的 joinStopOf(st)?.let",
            Regex("""(^|\n)\s*joinStopOf\(st\)\?\.let""").containsMatchIn(app))
        // join() 先换序号再写 Connecting：否则上一轮的终态会抢在写入这一拍把 pendingJoin 判死
        val join = funBody(app, "fun join(link: String?, keepJoinWindow: Boolean = false): Boolean {")
        assertTrue("join() 要递增 joinSeq",
            join.indexOf("joinSeq.value += 1") in 0 until join.indexOf("joinProgress.value = dev.yoli.pam.net.JoinProgress.Connecting"))
        assertTrue("joinSeq 是进程内的一轮计数", "private val joinSeq = MutableStateFlow(0)" in app)
    }
}
