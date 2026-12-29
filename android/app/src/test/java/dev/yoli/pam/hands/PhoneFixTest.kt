package dev.yoli.pam.hands

import dev.yoli.pam.hands.mika.ActResult
import dev.yoli.pam.hands.mika.MikaAction
import dev.yoli.pam.hands.mika.ScreenSnapshot
import dev.yoli.pam.hands.mika.UiElement
import dev.yoli.pam.hands.vision.Shot
import dev.yoli.pam.hands.vision.VisionAsk
import dev.yoli.pam.hands.vision.VisionBrain
import dev.yoli.pam.hands.vision.VisionLoop
import dev.yoli.pam.hands.vision.VisionPort
import dev.yoli.pam.hands.vision.VisionReply
import dev.yoli.pam.hands.vision.VisionSafety
import dev.yoli.pam.node.PermGuide
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

private const val FIX_QQ = "com.tencent.mobileqq"

private fun fixGrid(v: Int) = IntArray(18 * 32) { v }
private fun fixShot(v: Int) = Shot("ZmFrZQ==", 720, 1600, 1080, 2400, fixGrid(v))

private fun fixText(n: Int) = (1..n).map { UiElement("e$it", "text", "车次 G$it 12:0$it 有票", 100, 100 * it, listOf(0, 0, 10, 10), null, false, false, false) }

private class FixPort(private val shots: List<Shot>, private val pkg: String?, override val background: Boolean, private val tree: List<UiElement> = emptyList()) : VisionPort {
    val acts = mutableListOf<MikaAction>()
    var captures = 0
    override suspend fun capture(): Shot = shots[minOf(captures++, shots.size - 1)]
    override suspend fun observe() = ScreenSnapshot("s", pkg, tree, 1080, 2400)
    override suspend fun act(a: MikaAction, s: ScreenSnapshot): ActResult { acts += a; return ActResult(true, true) }
    override fun appLabel(pkg: String): String? = if (pkg == FIX_QQ) "QQ" else null
}

private class FixBrain(vararg replies: String) : VisionBrain {
    private val queue = ArrayDeque(replies.toList())
    val feedbacks = mutableListOf<String?>()
    override suspend fun step(req: PhoneTaskRequest, ask: VisionAsk): VisionReply {
        feedbacks += ask.feedback
        return VisionReply(queue.removeFirstOrNull() ?: """{"countdown":null,"action":"infeasible","reason":"没词了"}""")
    }
}

private fun fixReq(bounce: Int = 0) = PhoneTaskRequest(goal = "打开 QQ 看最新一条消息", runId = "prun_f", appHint = "QQ", bounceMax = bounce, constraints = NO_CONSTRAINTS, sessionId = NO_SESSION)
private fun fixLoop(port: VisionPort, brain: VisionBrain, onFramed: (String) -> Unit = {}) = VisionLoop(port, brain, { _, _, _, _, _, _ -> PhoneApproval(true, "") }, pause = {}, onFramed = onFramed)
private const val FIX_12306 = "com.MobileTicket"

class PhoneFixTest {
    @get:org.junit.Rule val strings = PhoneTextRule()

    @After fun clean() = ForegroundApps.reset()

    /** 11-12 K20：系统设置里开着、服务没连上，报的是「已开」。现在只有服务连上才报 granted。 */
    @Test fun accessibilityIsReportedByTheConnectedService() {
        assertEquals("granted", PermGuide.a11yWire(enabled = true, connected = true))
        assertEquals("denied", PermGuide.a11yWire(enabled = true, connected = false))
        assertEquals("denied", PermGuide.a11yWire(enabled = false, connected = false))
        assertEquals("granted", PermGuide.a11yWire(enabled = false, connected = true))
    }

    /** 11-12 「停在确认页」+「去订单页看一眼」：预订 → 返回 → 预订……来回 170 秒。第二圈起把圈数告诉操作器（HARD-RULES T-06），转满 max+1 圈才停下说清冲突。 */
    @Test fun bouncingBetweenPagesTellsTheOperatorThenStopsAfterMaxRounds() {
        val b = PageBounce(2)
        val tap = MikaAction.Tap(null, 620, 930, "预订")
        val notes = ArrayList<String?>()
        val out = (1..6).map { i -> b.add(if (i % 2 == 1) tap else MikaAction.Back).also { notes += b.note } }
        assertTrue(out.take(5).all { it == null })
        assertTrue(notes.take(3).all { it == null }) // 第一圈、第二圈走到一半：还不算来回
        assertTrue(notes[3]!!.contains("来回了 2 圈") && notes[3]!!.contains("预订") && notes[3]!!.contains("返回"))
        val msg = out.last()!!
        assertTrue(msg.contains("3 轮") && msg.contains("指定下一步") && msg.contains("预订"))
        assertNull(notes.last()) // 停下时那句给用户，不再另给操作器
        b.reset()
        assertNull(b.note)
    }

    /** 圈数是实数出来的，不是按上限报的：上限放宽到 5，第 4 圈说 4 圈；中间换了别的动作就不再报。 */
    @Test fun bounceNoteCountsRealRoundsAndClearsWhenTheCycleBreaks() {
        val b = PageBounce(5)
        val tap = MikaAction.Tap(null, 620, 930, "预订")
        repeat(8) { assertNull(b.add(if (it % 2 == 0) tap else MikaAction.Back)) }
        assertTrue(b.note!!.contains("来回了 4 圈"))
        assertNull(b.add(MikaAction.Scroll("down", null)))
        assertNull(b.note)
        assertNull(b.add(MikaAction.Wait(500))) // 等待不算一步，也不带旧的提醒
        assertNull(b.note)
    }

    /** 11-16 take06：确认订单页「选择收货地址」弹窗，点 × → 点「去选择」→ 点 ×……圈里一个返回都没有，以前一直不报。三圈起告诉操作器，max 圈后停下。 */
    @Test fun tapOnlyCycleIsCaughtFromThirdRoundAndStopsAfterMax() {
        val b = PageBounce(5)
        val close = MikaAction.Tap(null, 941, 507, "×")
        val pick = MikaAction.Tap(null, 870, 123, "去选择")
        val notes = ArrayList<String?>()
        val out = (1..10).map { i -> b.add(if (i % 2 == 1) close else pick).also { notes += b.note } }
        assertTrue(out.all { it == null })
        assertTrue(notes.take(5).all { it == null }) // 两圈半以内不报
        assertTrue(notes[5]!!.contains("来回了 3 圈") && notes[5]!!.contains("去选择"))
        assertTrue(notes[9]!!.contains("来回了 5 圈"))
        assertTrue(b.add(close) == null && b.add(pick)!!.contains("6 轮")) // 超过 max 才停
        // 只点同一个按钮两次、不同的行逐个点进去看，都不算
        val rows = PageBounce(2)
        assertTrue((1..8).all { rows.add(MikaAction.Tap(null, 500, 100 + it * 100, "条目 $it")) == null && rows.note == null })
    }

    @Test fun waitsDoNotBreakTheCycleAndForwardWalksAreFine() {
        val b = PageBounce(2)
        val tap = MikaAction.Tap(null, 620, 930, "预订")
        var hit: String? = null
        repeat(3) { listOf(tap, MikaAction.Wait(800), MikaAction.Back).forEach { a -> b.add(a)?.let { hit = it } } }
        assertNotNull(hit)

        val walk = PageBounce(2) // 一行一行点进去看再返回：每次点的是不同的行，不算转圈
        val rows = (1..6).flatMap { listOf(MikaAction.Tap(null, 500, 300 + it * 200, "订单 $it"), MikaAction.Back) }
        assertTrue(rows.all { walk.add(it) == null })
        val off = PageBounce(0)
        assertTrue((1..10).all { off.add(if (it % 2 == 0) MikaAction.Back else MikaAction.Tap(null, 1, 1, "x")) == null })
    }

    @Test fun visionLoopHandsBackOnBounce() = runBlocking {
        val tap = """{"countdown":null,"action":"tap","x":620,"y":930,"label":"预订"}"""
        val back = """{"countdown":null,"action":"back"}"""
        val port = FixPort(List(20) { fixShot(if (it % 2 == 0) 100 else 200) }, "com.MobileTicket", background = false)
        val brain = FixBrain(tap, back, tap, back, tap, back, tap, back)
        val res = fixLoop(port, brain).run(fixReq(bounce = 2), StopSignal())
        assertEquals("infeasible", res.outcome)
        assertTrue(res.message!!.contains("指定下一步"))
        assertEquals(5, port.acts.size) // 第 6 个动作没做
        // 停下之前操作器先被告知：第二圈转完后的那一步输入里写着来回了几圈（HARD-RULES T-06）
        assertTrue(brain.feedbacks.take(4).none { it.orEmpty().contains("来回了") })
        assertTrue(brain.feedbacks[4]!!.contains("来回了 2 圈"))
    }

    /** QQ 在后台屏上截图全黑：不交给用户、不反复截，照实收尾并报 background_blocked。 */
    @Test fun blackFrameOnBackgroundScreenIsBlockedNotSecure() = runBlocking {
        val port = FixPort(listOf(fixShot(0)), FIX_QQ, background = true)
        val res = fixLoop(port, FixBrain()).run(fixReq(), StopSignal())
        assertEquals("infeasible", res.outcome)
        assertEquals(FIX_QQ to "QQ", res.backgroundBlocked)
        assertTrue(res.message!!.contains("QQ") && res.message!!.contains("主屏"))
        assertEquals(2 + VisionLoop.BLOCK_RECHECK_MS.size, port.captures) // 800ms 重截一次，再复测 BLOCK_RECHECK_MS 各一次
        assertTrue(res.noFallback)
    }

    @Test fun blackFrameOnMainScreenIsStillSecure() = runBlocking {
        val res = fixLoop(FixPort(listOf(fixShot(0)), FIX_QQ, background = false), FixBrain()).run(fixReq(), StopSignal())
        assertEquals("needs_user", res.outcome)
        assertEquals(VisionSafety.SECURE, res.question)
        assertNull(res.backgroundBlocked)
    }

    @Test fun appThatShowedFramesThenGoesBlackIsASecurePage() = runBlocking {
        val port = FixPort(listOf(fixShot(100), fixShot(0)), FIX_QQ, background = true)
        val res = fixLoop(port, FixBrain("""{"countdown":null,"action":"tap","x":500,"y":500,"label":"消息"}""")).run(fixReq(), StopSignal())
        assertNull(res.backgroundBlocked)
        assertEquals("needs_user", res.outcome)
    }

    /** 学到的名单：进 match / packages，存了能读回，过期作废；微信照旧在。 */
    @Test fun mainOnlyAppsAreLearnedPersistedAndExpire() {
        assertNull(ForegroundApps.match("打开 QQ 看最新一条消息", "QQ"))
        var saved: String? = null
        val t = System.currentTimeMillis()
        ForegroundApps.persist = { saved = it }
        ForegroundApps.learn(FIX_QQ, "QQ", now = t)
        assertEquals("QQ", ForegroundApps.match("看最新一条消息", "QQ"))
        assertEquals("QQ", ForegroundApps.match("看最新一条消息", FIX_QQ))
        assertEquals("微信", ForegroundApps.match("看聊天记录", "微信"))
        assertEquals(listOf("com.tencent.mm", FIX_QQ), ForegroundApps.packages)
        assertTrue(saved!!.startsWith(FIX_QQ))

        ForegroundApps.reset()
        ForegroundApps.restore(saved, now = t + 1_000)
        assertEquals(listOf("com.tencent.mm", FIX_QQ), ForegroundApps.packages)
        ForegroundApps.reset()
        ForegroundApps.restore(saved, now = t + ForegroundApps.LEARN_TTL_MS)
        assertNull(ForegroundApps.match("看最新一条消息", "QQ"))
        ForegroundApps.learn("com.tencent.mm", "微信")
        assertEquals(listOf("com.tencent.mm"), ForegroundApps.packages)
    }

    /** 11-19 12306：启动页第一帧黑、800ms 后还黑，但几秒内就有画面。复测里出了画面就照常做，不入名单（去掉复测这条变红）。 */
    @Test fun splashBlackFrameThatRecoversIsNotLearned() = runBlocking {
        val port = FixPort(listOf(fixShot(0), fixShot(0), fixShot(0), fixShot(100)), FIX_12306, background = true)
        val res = fixLoop(port, FixBrain("""{"countdown":null,"action":"done","answer":"ok"}""")).run(fixReq(), StopSignal())
        assertNull(res.backgroundBlocked)
        assertEquals("done", res.outcome)
    }

    /** 帧全黑但节点树读得到字：这一页防截屏，不是整个 App 不让在后台屏上看；交给用户，不入名单（去掉节点树判断这条变红）。 */
    @Test fun blackFrameWithReadableTreeIsNotLearned() = runBlocking {
        val port = FixPort(listOf(fixShot(0)), FIX_12306, background = true, tree = fixText(5))
        val res = fixLoop(port, FixBrain()).run(fixReq(), StopSignal())
        assertNull(res.backgroundBlocked)
        assertEquals("needs_user", res.outcome)
    }

    /** 真全黑：复测次数用满、节点树也空，才算（入名单的路径没被放空）。 */
    @Test fun trulyBlackAfterAllRechecksIsStillBlocked() = runBlocking {
        val port = FixPort(listOf(fixShot(0)), FIX_12306, background = true)
        val res = fixLoop(port, FixBrain()).run(fixReq(), StopSignal())
        assertEquals(FIX_12306 to FIX_12306, res.backgroundBlocked)
        assertEquals(2 + VisionLoop.BLOCK_RECHECK_MS.size, port.captures)
    }

    /** 名单里的 App 在后台屏上截出了正常画面：移出名单（去掉 onFramed 接线这条变红）；主屏上截到的不算。 */
    @Test fun frameOnBackgroundScreenRemovesAppFromLearned() = runBlocking {
        var saved: String? = null
        ForegroundApps.persist = { saved = it }
        ForegroundApps.learn(FIX_12306, "12306")
        fixLoop(FixPort(listOf(fixShot(100)), FIX_12306, background = false), FixBrain("""{"countdown":null,"action":"done","answer":"ok"}"""), ForegroundApps::unlearn).run(fixReq(), StopSignal())
        assertEquals("12306", ForegroundApps.match("查车票", "12306"))
        fixLoop(FixPort(listOf(fixShot(100)), FIX_12306, background = true), FixBrain("""{"countdown":null,"action":"done","answer":"ok"}"""), ForegroundApps::unlearn).run(fixReq(), StopSignal())
        assertNull(ForegroundApps.match("查车票", "12306"))
        assertEquals("", saved)
    }

    /** 有效期 3 天（以前 30 天）；可配；到期作废。 */
    @Test fun learnedEntryExpiresAfterThreeDaysAndTtlIsConfigurable() {
        val day = 24L * 3600 * 1000
        assertEquals(3 * day, ForegroundApps.LEARN_TTL_MS)
        val t = System.currentTimeMillis()
        ForegroundApps.learn(FIX_12306, "12306", now = t)
        val raw = ForegroundApps.dump()
        ForegroundApps.reset(); ForegroundApps.restore(raw, now = t + 2 * day)
        assertEquals(listOf("com.tencent.mm", FIX_12306), ForegroundApps.packages)
        ForegroundApps.reset(); ForegroundApps.restore(raw, now = t + 4 * day)
        assertEquals(listOf("com.tencent.mm"), ForegroundApps.packages)
        ForegroundApps.reset(); ForegroundApps.ttlMs = 12 * 3600_000L; ForegroundApps.restore(raw, now = t + day)
        assertEquals(listOf("com.tencent.mm"), ForegroundApps.packages)
    }

    /** 询问卡写明哪个 App、为什么；学到的那种说明怎么重置（去掉带 App 的文案变红）。 */
    @Test fun askCardNamesTheAppAndTheReason() {
        ForegroundApps.learn(FIX_12306, "12306")
        val learned = ScreenPolicy.askText(ScreenReason.MAIN_ONLY_APP, ForegroundApps.why("12306"))
        assertTrue(learned.contains("12306") && learned.contains("黑") && learned.contains("设置") && learned.contains("重置"))
        val wechat = ScreenPolicy.askText(ScreenReason.MAIN_ONLY_APP, ForegroundApps.why("微信"))
        assertTrue(wechat.contains("微信") && wechat.contains("防截屏") && !wechat.contains("重置"))
        assertEquals(ScreenPolicy.askText(ScreenReason.NO_HELPER), ScreenPolicy.askText(ScreenReason.NO_HELPER, ForegroundApps.why("12306")))
        assertNull(ForegroundApps.why("没这个"))
    }

    /** 设置里的重置：学到的全清、存储也清；静态的微信不动。 */
    @Test fun clearLearnedResetsListAndStorage() {
        var saved: String? = null
        ForegroundApps.persist = { saved = it }
        ForegroundApps.learn(FIX_12306, "12306"); ForegroundApps.learn(FIX_QQ, "QQ")
        assertEquals(listOf("12306", "QQ"), ForegroundApps.learnedLabels())
        ForegroundApps.clearLearned()
        assertEquals(emptyList<String>(), ForegroundApps.learnedLabels())
        assertEquals("", saved)
        assertEquals("微信", ForegroundApps.match("看聊天记录", "微信"))
    }
}
