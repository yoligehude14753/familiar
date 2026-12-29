package dev.yoli.pam.hands

import dev.yoli.pam.hands.mika.ActResult
import dev.yoli.pam.hands.mika.MikaAction
import dev.yoli.pam.hands.mika.ScreenSnapshot
import dev.yoli.pam.hands.mika.UiElement
import dev.yoli.pam.hands.observe.ObserveRules
import dev.yoli.pam.hands.vision.Shot
import dev.yoli.pam.hands.vision.VisionAsk
import dev.yoli.pam.hands.vision.VisionBrain
import dev.yoli.pam.hands.vision.VisionLoop
import dev.yoli.pam.hands.vision.VisionPort
import dev.yoli.pam.hands.vision.VisionReply
import dev.yoli.pam.node.AlarmVia
import dev.yoli.pam.node.DraftDelivery
import dev.yoli.pam.node.hands.RiskClass
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

private const val PDD = "com.xunmeng.pinduoduo"

private fun grid(v: Int) = IntArray(18 * 32) { v }
private fun shot(v: Int) = Shot("ZmFrZQ==", 720, 1600, 1080, 2400, grid(v))
private fun snap(pkg: String? = PDD) = ScreenSnapshot("s", pkg, listOf(UiElement("@e1", "TextView", "待收货", 500, 500, listOf(480, 480, 520, 520), null, false, false, false)), 1080, 2400)
private val req = PhoneTaskRequest(goal = "打开拼多多看待收货，只读", runId = "prun_p2", appHint = "拼多多", constraints = NO_CONSTRAINTS, sessionId = NO_SESSION)

private class P2Port(private val shots: List<Shot>, private val pkg: String? = PDD, private val calls: MutableList<Boolean> = mutableListOf()) : VisionPort {
    val acts = mutableListOf<MikaAction>()
    val moves = mutableListOf<String>()
    var captures = 0
    override suspend fun capture(): Shot = shots[minOf(captures++, shots.size - 1)]
    override suspend fun observe() = snap(pkg)
    override suspend fun act(a: MikaAction, s: ScreenSnapshot): ActResult { acts += a; return ActResult(true, false) }
    override suspend fun handToUser(): Boolean { moves += "front"; return true }
    override suspend fun takeBack() { moves += "back" }
    override fun appLabel(pkg: String) = "拼多多"
    override suspend fun holdForCall(stop: StopSignal): String? = if (calls.removeFirstOrNull() == true) CallGuard.RESUMED else null
}

private class Brain(vararg replies: String) : VisionBrain {
    private val queue = ArrayDeque(replies.toList())
    val asks = mutableListOf<VisionAsk>()
    override suspend fun step(req: PhoneTaskRequest, ask: VisionAsk): VisionReply {
        asks += ask
        return VisionReply(queue.removeFirstOrNull() ?: """{"countdown":null,"action":"infeasible","reason":"没词了"}""")
    }
}

private class Asks(private vararg val answers: PhoneAsk) {
    val seen = mutableListOf<Triple<AskKind, String, List<String>>>()
    val fn: suspend (AskKind, String, List<String>, Boolean) -> PhoneAsk = { kind, q, opts, _ ->
        seen += Triple(kind, q, opts)
        answers.getOrNull(seen.size - 1) ?: PhoneAsk.Close
    }
}

private val allow: suspend (RiskClass, String, String?, String, String?, String) -> PhoneApproval = { _, _, _, _, _, _ -> PhoneApproval(true, "") }

class PhoneP2Test {
    @get:org.junit.Rule val strings = PhoneTextRule()

    /** T-168：截图模式要问用户时出选项、停在原页等，答了在这一页接着做（以前直接结束，下一轮从打开 App 重来）。 */
    @Test fun screenshotModeAsksWithOptionsAndContinuesOnThePage() = runBlocking {
        val port = P2Port(listOf(shot(110), shot(200)))
        val brain = Brain(
            """{"countdown":null,"action":"ask_user","question":"要看哪一单？","options":["抽纸那单","洗衣液那单"]}""",
            """{"countdown":null,"action":"tap","x":500,"y":400,"label":"抽纸"}""",
            """{"countdown":null,"action":"done","answer":"抽纸那单：已签收"}""",
        )
        val asks = Asks(PhoneAsk.Reply("抽纸那单"))
        val r = VisionLoop(port, brain, allow, pause = {}, ask = asks.fn).run(req, StopSignal())
        assertEquals("done", r.outcome)
        assertEquals("抽纸那单：已签收", r.answer)
        assertEquals(AskKind.ASK, asks.seen[0].first)
        assertEquals(listOf("抽纸那单", "洗衣液那单"), asks.seen[0].third)
        assertEquals(AskKind.DONE, asks.seen[1].first) // 做完了也停在这一页等下一句
        assertTrue(brain.asks[1].feedback!!.contains("抽纸那单"))
        assertEquals(listOf("抽纸那单"), r.said)
        assertEquals(1, port.acts.size)
    }

    /** T-168：交给用户亲手做时把这一页挪到用户眼前，做好了挪回来接着做。 */
    @Test fun screenshotModeHandsOverAndTakesBack() = runBlocking {
        val port = P2Port(listOf(shot(110)))
        val brain = Brain("""{"countdown":null,"action":"hand_to_user","reason":"要登录，请你自己输验证码"}""", """{"countdown":null,"action":"done","answer":"已登录，待收货 2 单"}""")
        val asks = Asks(PhoneAsk.Reply("", handedBack = true))
        val r = VisionLoop(port, brain, allow, pause = {}, ask = asks.fn).run(req, StopSignal())
        assertEquals("done", r.outcome)
        assertEquals(AskKind.HANDOVER, asks.seen[0].first)
        assertEquals(listOf("front", "back"), port.moves)
        assertTrue(brain.asks[1].feedback!!.contains("做好了"))
    }

    /** 旧 Core 不认 phone.task.ask：照旧以 needs_user 结束。 */
    @Test fun oldCoreStillEndsWithNeedsUser() = runBlocking {
        val r = VisionLoop(P2Port(listOf(shot(110))), Brain("""{"countdown":null,"action":"ask_user","question":"要哪一单？"}"""), allow, pause = {}).run(req, StopSignal())
        assertEquals("needs_user", r.outcome)
        assertEquals("要哪一单？", r.question)
    }

    /** T-350：密码管理器 / 验证器 / 银行 App 里不点不输，交给用户；收银台页面（付款）不因此被拦 */
    @Test fun passwordAppsAreHandedToTheUser() {
        val hand = PhoneGuard.Verdict.Handoff(ObserveRules.CREDENTIAL_NOTE)
        for (pkg in listOf("com.x8bit.bitwarden", "com.google.android.apps.authenticator2", "com.icbc", "com.example.mybank")) {
            assertEquals(pkg, hand, PhoneGuard.check(MikaAction.Tap("@e1", null, null, "待收货"), snap(pkg)))
            assertEquals(pkg, hand, PhoneGuard.check(MikaAction.Type("@e1", "123456", enter = false), snap(pkg)))
        }
        assertEquals("请在手机上完成这一步，再点「好了」。", ObserveRules.CREDENTIAL_NOTE)
        assertEquals(PhoneGuard.Verdict.Ok, PhoneGuard.check(MikaAction.Back, snap("com.icbc"))) // 退出来不拦
        assertFalse(ObserveRules.credentialApp(PDD))
        assertFalse(ObserveRules.credentialApp("com.eg.android.AlipayGphone"))
    }

    /** T-169：来电界面一下都不点；在通话就挂着等，通话结束提醒模型先看屏再接着做。 */
    @Test fun callScreenIsUntouchableAndTaskWaitsForTheCall() = runBlocking {
        val incall = ScreenSnapshot("s", "com.android.incallui", listOf(UiElement("@e1", "Button", "接听", 500, 800, listOf(450, 750, 550, 850), null, true, false, false)), 1080, 2400)
        assertEquals(PhoneGuard.Verdict.Handoff(CallGuard.UNTOUCHABLE), PhoneGuard.check(MikaAction.Tap("@e1", null, null, "接听"), incall))
        assertEquals(PhoneGuard.Verdict.Handoff(CallGuard.UNTOUCHABLE), PhoneGuard.check(MikaAction.Swipe(500, 800, 500, 200), incall))
        assertEquals(PhoneGuard.Verdict.Ok, PhoneGuard.check(MikaAction.Wait(1000), incall))
        assertTrue(CallGuard.inCall(android.media.AudioManager.MODE_RINGTONE))
        assertTrue(CallGuard.inCall(android.media.AudioManager.MODE_IN_CALL))
        assertFalse(CallGuard.inCall(android.media.AudioManager.MODE_NORMAL))

        var polls = 0
        val notes = mutableListOf<String>()
        val said = CallGuard.hold(StopSignal(), busy = { polls++ < 3 }, onWait = { notes += it }, sleep = {})
        assertEquals(CallGuard.RESUMED, said)
        assertEquals(listOf(CallGuard.WAIT_NOTE), notes)
        assertNull(CallGuard.hold(StopSignal(), busy = { false }))
        val stop = StopSignal().apply { request("用户停了") }
        assertNull(CallGuard.hold(stop, busy = { true }, sleep = {}))

        // 循环里：这一步开头在通话，等完把那句带给模型
        val port = P2Port(listOf(shot(110)), calls = mutableListOf(true))
        val brain = Brain("""{"countdown":null,"action":"done","answer":"待收货 2 单"}""")
        VisionLoop(port, brain, allow, pause = {}).run(req, StopSignal())
        assertTrue(brain.asks[0].feedback!!.contains("通话结束"))
    }

    /** 通用停滞计时排除等用户 / 审批的时间。 */
    @Test fun stallClockExcludesUserWaiting() = runBlocking {
        var clock = 0L
        val c = StallClock({ clock }, limitMs = 1_000)
        runBlocking { c.excluding { clock += 5_000 } } // 等用户 / 审批
        assertFalse(c.stalled)
        clock += 1_000
        assertTrue(c.stalled)
        c.moved()
        assertFalse(c.stalled)
    }

    /** T-170：卡住收尾的不换截图引擎从头再做。 */
    @Test fun stuckResultDoesNotFallBackToScreenshotMode() = runBlocking {
        var s1Ran = false
        val mika = object : PhoneEngine {
            override val name = PhoneEngines.MIKA
            override fun unavailable(sdk: Int): String? = null
            override suspend fun run(req: PhoneTaskRequest, link: PhoneCoreLink, stop: StopSignal) =
                PhoneTaskResult("failed", PhoneEngines.MIKA, message = StallClock.stuckLine("拼多多 · 订单列表", 7), stuck = true)
        }
        val s1 = object : PhoneEngine {
            override val name = PhoneEngines.S1
            override fun unavailable(sdk: Int): String? = null
            override suspend fun run(req: PhoneTaskRequest, link: PhoneCoreLink, stop: StopSignal): PhoneTaskResult { s1Ran = true; return PhoneTaskResult("done", PhoneEngines.S1) }
        }
        val link = object : PhoneCoreLink {
            override suspend fun model(system: String, messages: List<Pair<String, String>>) = ""
            override suspend fun approve(risk: RiskClass, label: String, app: String?, reason: String, detail: String?) = PhoneApproval(true, "")
            override suspend fun progress(step: Int, text: String) {}
        }
        val r = PhoneEngines.run("auto", 34, mika, s1, req, link, StopSignal())
        assertFalse(s1Ran)
        assertTrue(r.stuck)
        assertEquals("「拼多多 · 订单列表」已停在第 7 步，5 分钟没有进展。", r.message)
    }

    /** T-170：同一屏同一个动作原样重试两次还不行就停，卡上报「正在重试」。 */
    @Test fun sameSpotRetriedTwiceThenStops() = runBlocking {
        val progress = mutableListOf<String>()
        val port = P2Port(listOf(shot(110)))
        val brain = Brain(*Array(8) { """{"countdown":null,"action":"tap","x":300,"y":300,"label":"刷新"}""" })
        val r = VisionLoop(port, brain, allow, progress = { _, t -> progress += t }, pause = {}).run(req, StopSignal())
        assertEquals(1 + StallClock.RETRIES, port.acts.size)
        assertEquals("failed", r.outcome)
        assertTrue(r.message!!, r.message!!.contains("重试了 2 次仍不行"))
        assertTrue(progress.any { it.contains("正在重试（第 1/2 次）") } && progress.any { it.contains("正在重试（第 2/2 次）") })
    }

    /** T-173：草稿通知发不出去不说「已发通知」；只发了「点这里设闹钟」的不算设上。 */
    @Test fun undeliveredDraftAndTapToSetAlarmAreReportedHonestly() {
        assertTrue(DraftDelivery.note(opened = false, wanted = true, notified = true).startsWith("已发通知"))
        val blocked = DraftDelivery.note(opened = false, wanted = true, notified = false)
        assertFalse(blocked.contains("已发通知"))
        assertTrue(blocked.contains("没送到"))
        assertTrue(DraftDelivery.note(opened = false, wanted = false, notified = false).contains("没送到"))
        assertTrue(DraftDelivery.note(opened = true, wanted = false, notified = false).contains("已在手机上打开"))

        assertFalse(AlarmVia.set("notification"))
        assertTrue(AlarmVia.set("opened_clock_app"))
        assertNull(AlarmVia.note(0))
        assertTrue(AlarmVia.note(1)!!.contains("还没设上"))
    }
}
