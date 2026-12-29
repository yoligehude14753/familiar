package dev.yoli.pam.hands

import dev.yoli.pam.hands.mika.ActResult
import dev.yoli.pam.hands.mika.MikaAction
import dev.yoli.pam.hands.mika.MikaLoop
import dev.yoli.pam.hands.mika.MikaPort
import dev.yoli.pam.hands.mika.ScreenSnapshot
import dev.yoli.pam.hands.mika.UiElement
import dev.yoli.pam.hands.vision.Shot
import dev.yoli.pam.hands.vision.VisionBrain
import dev.yoli.pam.hands.vision.VisionLoop
import dev.yoli.pam.hands.vision.VisionPort
import dev.yoli.pam.hands.vision.VisionReply
import dev.yoli.pam.hands.vision.VisionAsk
import dev.yoli.pam.node.hands.RiskClass
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * 前台核对的回归（11-19 真机：mika 失败换 S1，S1 把用户正在用的「小宇宙」当操作对象，点了「订阅」）。
 * 一台假手机：前台是谁由 [FgPhone.fg] 定，点 / 输入 / 滑 / 回车 / 返回 / 回桌面记在 [FgPhone.touched]；open_app 默认拉不回来（用户的 App 一直在前台）。
 * 各引擎路径（节点树引擎、截图引擎、mika→S1 换引擎、拉回后）前台不是目标时 touched 必须是空。
 */
private const val FG_CTRIP = "ctrip.android.view"
private const val FG_USER_APP = "app.podcast.cosmos"

private class FgPhone(var fg: String?, val pullWorks: Boolean = false) {
    val touched = mutableListOf<MikaAction>()
    val opened = mutableListOf<String>()
    fun act(a: MikaAction): ActResult {
        if (a is MikaAction.OpenApp) {
            opened += a.app
            if (pullWorks) fg = a.app
            return ActResult(true, true)
        }
        touched += a
        return ActResult(true, true)
    }
    fun snap() = ScreenSnapshot("s", fg, listOf(UiElement("@e1", "Button", "订阅", 500, 500, listOf(480, 480, 520, 520), null, true, false, false)), 1080, 2400)
}

private class FgMikaScreen(val phone: FgPhone) : MikaPort {
    override suspend fun observe() = phone.snap()
    override suspend fun act(a: MikaAction, s: ScreenSnapshot) = phone.act(a)
    override suspend fun foreground() = phone.fg
}

private class FgVisionScreen(val phone: FgPhone) : VisionPort {
    override suspend fun capture() = Shot("ZmFrZQ==", 720, 1600, 1080, 2400, IntArray(18 * 32) { 100 })
    override suspend fun observe() = phone.snap()
    override suspend fun act(a: MikaAction, s: ScreenSnapshot) = phone.act(a)
    override suspend fun foreground() = phone.fg
}

private class FgLink(vararg replies: String) : PhoneCoreLink {
    private val q = ArrayDeque(replies.toList())
    val notes = mutableListOf<String>()
    override suspend fun model(system: String, messages: List<Pair<String, String>>) = q.removeFirstOrNull() ?: """{"countdown":null,"action":"done","answer":"x"}"""
    override suspend fun approve(risk: RiskClass, label: String, app: String?, reason: String, detail: String?) = PhoneApproval(true, "")
    override suspend fun progress(step: Int, text: String) { notes += text }
    override suspend fun ask(kind: AskKind, question: String, options: List<String>, foreground: Boolean): PhoneAsk = PhoneAsk.Close
}

private class FgBrain(vararg replies: String) : VisionBrain {
    private val q = ArrayDeque(replies.toList())
    override suspend fun step(req: PhoneTaskRequest, ask: VisionAsk) = VisionReply(q.removeFirstOrNull() ?: """{"countdown":null,"action":"infeasible","reason":"没词了"}""")
}

private val FG_TAP = """{"countdown":null,"action":"tap","ref":"@e1","label":"订阅"}"""
private val FG_TAP_XY = """{"countdown":null,"action":"tap","x":500,"y":500,"label":"订阅"}"""
private val FG_TYPE = """{"countdown":null,"action":"type","ref":"@e1","text":"hello","enter":true}"""

private fun fgGuard(vararg targets: String, hint: String? = "携程", cfg: ForegroundGuard.Config = ForegroundGuard.Config()) =
    ForegroundGuard.forTask(hint, null, targets.toList(), cfg)

private fun fgReq(g: ForegroundGuard?) = PhoneTaskRequest(goal = "查携程火车票", runId = "prun_fg", appHint = "携程", guard = g, constraints = NO_CONSTRAINTS, sessionId = NO_SESSION)

/** mika 那一支：套上前台核对（生产在 MikaEngine.run 里同样套）；[guarded]=false 是修之前的接法，用来证明测试抓得到这个缺陷 */
private class FgMikaE(val phone: FgPhone, val link: FgLink, val guarded: Boolean = true, val fail: Boolean = false) : PhoneEngine {
    override val name = PhoneEngines.MIKA
    override fun unavailable(sdk: Int): String? = null
    override suspend fun run(req: PhoneTaskRequest, link: PhoneCoreLink, stop: StopSignal): PhoneTaskResult {
        if (fail) return PhoneTaskResult("failed", name, message = "mika 解析失败")
        val inner = FgMikaScreen(phone)
        val port = if (guarded) req.guard?.let { GuardedMikaPort(inner, it) } ?: inner else inner
        return MikaLoop(port, this.link, canLook = false).run(req, stop)
    }
}

private class FgVisionE(val phone: FgPhone, val brain: FgBrain, val guarded: Boolean = true) : PhoneEngine {
    override val name = PhoneEngines.S1
    override fun unavailable(sdk: Int): String? = null
    override suspend fun run(req: PhoneTaskRequest, link: PhoneCoreLink, stop: StopSignal): PhoneTaskResult {
        val inner = FgVisionScreen(phone)
        val port = if (guarded) req.guard?.let { GuardedVisionPort(inner, it) } ?: inner else inner
        return VisionLoop(port, brain, { _, _, _, _, _, _ -> PhoneApproval(true, "") }, pause = {}).run(req, stop)
    }
}

class ForegroundGuardTest {
    @get:org.junit.Rule val strings = PhoneTextRule()

    // ---- 纯判定 ----
    @Test fun checkRules() {
        val g = fgGuard(FG_CTRIP)
        assertEquals(ForegroundGuard.Verdict.Ok, g.check(MikaAction.Tap("@e1", null, null, "x"), FG_CTRIP))
        assertTrue(g.check(MikaAction.Tap("@e1", null, null, "x"), FG_USER_APP) is ForegroundGuard.Verdict.Pull)
        assertEquals(ForegroundGuard.Verdict.Ok, g.check(MikaAction.Tap("@e1", null, null, "x"), "com.android.permissioncontroller"))
        // 读不到前台 = 不是目标
        assertTrue(g.check(MikaAction.Back, null) is ForegroundGuard.Verdict.Pull)
        // 不碰屏的动作不查
        assertEquals(ForegroundGuard.Verdict.Ok, g.check(MikaAction.OpenApp("携程"), FG_USER_APP))
        assertEquals(ForegroundGuard.Verdict.Ok, g.check(MikaAction.Wait(100), FG_USER_APP))
    }

    @Test fun systemAllowIsConfigurableAndPullsAreCapped() {
        val g = fgGuard(FG_CTRIP, cfg = ForegroundGuard.Config(systemAllow = setOf("my.sys.ui"), maxPulls = 1))
        assertEquals(ForegroundGuard.Verdict.Ok, g.check(MikaAction.Home, "my.sys.ui"))
        assertTrue(g.check(MikaAction.Home, "com.android.permissioncontroller") is ForegroundGuard.Verdict.Pull)
        g.pulled()
        assertTrue(g.check(MikaAction.Home, FG_USER_APP) is ForegroundGuard.Verdict.Stop)
    }

    @Test fun familiarItselfIsNeverATarget() {
        val g = ForegroundGuard.forTask("Familiar", "dev.yoli.pam", emptyList(), ForegroundGuard.Config(never = setOf("dev.yoli.pam")))
        assertTrue(g.check(MikaAction.Back, "dev.yoli.pam") !is ForegroundGuard.Verdict.Ok)
    }

    @Test fun followModeOnlyTrustsWhatTheTaskOpened() {
        val g = ForegroundGuard.forTask(null, null, emptyList())
        assertTrue(g.check(MikaAction.Back, FG_USER_APP) is ForegroundGuard.Verdict.Stop) // 没打开过任何 App：不碰屏
        g.opened(FG_CTRIP)
        assertEquals(ForegroundGuard.Verdict.Ok, g.check(MikaAction.Back, FG_CTRIP))
        assertTrue(g.check(MikaAction.Back, FG_USER_APP) is ForegroundGuard.Verdict.Pull)
    }

    @Test fun configParseFallsBackOnNonsense() {
        val c = ForegroundGuard.Config.parse(null)
        assertEquals(ForegroundGuard.DEFAULT_MAX_PULLS, c.maxPulls)
        assertEquals(ForegroundGuard.DEFAULT_SYSTEM_ALLOW, c.systemAllow)
    }

    // ---- 各引擎路径：前台是用户的 App，一个碰屏动作都不许有 ----
    @Test fun mikaPathDoesNotTouchForeignApp() = runBlocking {
        for (reply in listOf(FG_TAP, FG_TAP_XY, FG_TYPE, """{"countdown":null,"action":"back"}""", """{"countdown":null,"action":"home"}""", """{"countdown":null,"action":"enter"}""", """{"countdown":null,"action":"scroll","direction":"down"}""")) {
            val phone = FgPhone(FG_USER_APP)
            val res = FgMikaE(phone, FgLink(reply)).run(fgReq(fgGuard(FG_CTRIP)), FgLink(), StopSignal())
            assertTrue("$reply 不该碰屏：${phone.touched}", phone.touched.isEmpty())
            assertNotNull(res.outcome)
        }
    }

    @Test fun visionPathDoesNotTouchForeignApp() = runBlocking {
        for (reply in listOf(FG_TAP_XY, FG_TYPE, """{"countdown":null,"action":"back"}""", """{"countdown":null,"action":"swipe","x1":1,"y1":2,"x2":3,"y2":4}""")) {
            val phone = FgPhone(FG_USER_APP)
            FgVisionE(phone, FgBrain(reply)).run(fgReq(fgGuard(FG_CTRIP)), FgLink(), StopSignal())
            assertTrue("$reply 不该碰屏：${phone.touched}", phone.touched.isEmpty())
        }
    }

    /** 真机那次的原样：mika failed → 换 S1，S1 想点「订阅」。同一个 guard 随 req 过去，不绕过。 */
    @Test fun engineSwitchDoesNotBypassTheGuard() = runBlocking {
        val phone = FgPhone(FG_USER_APP)
        val g = fgGuard(FG_CTRIP)
        val res = PhoneEngines.run("auto", 34, FgMikaE(phone, FgLink(), fail = true), FgVisionE(phone, FgBrain(FG_TAP_XY, FG_TAP_XY)), fgReq(g), FgLink(), StopSignal())
        assertTrue("换引擎后点了别的 App：${phone.touched}", phone.touched.isEmpty())
        assertEquals(PhoneEngines.S1, res.engine)
    }

    /** 对照：修之前的接法（port 不套核对）同一个场景确实点了——证明上面的断言抓得到这个缺陷。 */
    @Test fun baselineWithoutGuardReproducesTheBug() = runBlocking {
        val phone = FgPhone(FG_USER_APP)
        PhoneEngines.run("auto", 34, FgMikaE(phone, FgLink(), fail = true), FgVisionE(phone, FgBrain(FG_TAP_XY), guarded = false), fgReq(fgGuard(FG_CTRIP)), FgLink(), StopSignal())
        assertEquals(1, phone.touched.count { it is MikaAction.Tap })
    }

    @Test fun targetInForegroundIsOperatedNormally() = runBlocking {
        val phone = FgPhone(FG_CTRIP)
        FgMikaE(phone, FgLink(FG_TAP)).run(fgReq(fgGuard(FG_CTRIP)), FgLink(), StopSignal())
        assertEquals(1, phone.touched.size)
        val p2 = FgPhone(FG_CTRIP)
        FgVisionE(p2, FgBrain(FG_TAP_XY)).run(fgReq(fgGuard(FG_CTRIP)), FgLink(), StopSignal())
        assertEquals(1, p2.touched.size)
    }

    @Test fun permissionDialogIsAllowedThroughTheWhitelist() = runBlocking {
        // 白名单只放行“前台核对”；那个框上点不点由 PhoneGuard 决定（循环里一律交给用户），所以这里直接看 port 层
        val phone = FgPhone("com.android.permissioncontroller")
        val port = GuardedVisionPort(FgVisionScreen(phone), fgGuard(FG_CTRIP))
        port.act(MikaAction.Tap(null, 500, 500, "允许"), phone.snap())
        assertEquals(1, phone.touched.size)
        assertTrue(phone.opened.isEmpty())
    }

    @Test fun pullBackOnceThenTheOriginalActionIsStillNotDone() = runBlocking {
        val phone = FgPhone(FG_USER_APP, pullWorks = true)
        val port = GuardedMikaPort(FgMikaScreen(phone), fgGuard(FG_CTRIP))
        val r = port.act(MikaAction.Tap("@e1", null, null, "订阅"), phone.snap())
        assertEquals(listOf(FG_CTRIP), phone.opened)
        assertTrue(phone.touched.isEmpty())
        assertTrue(r.ok && r.message!!.contains("没有做"))
        assertNull2(r.handoff)
        // 拉回之后前台是目标：下一个动作正常做
        port.act(MikaAction.Tap("@e1", null, null, "订阅"), phone.snap())
        assertEquals(1, phone.touched.size)
    }

    @Test fun pullFailsThenHandsBackAndPullsAreCapped() = runBlocking {
        val phone = FgPhone(FG_USER_APP, pullWorks = false)
        val port = GuardedMikaPort(FgMikaScreen(phone), fgGuard(FG_CTRIP))
        val r = port.act(MikaAction.Tap("@e1", null, null, "订阅"), phone.snap())
        assertEquals("请切回任务所需的应用，再点「好了」。", r.handoff)
        assertTrue(phone.touched.isEmpty())
        assertEquals(1, phone.opened.size)
    }

    @Test fun visionStepsStopsWhenTheUserAppAppearsMidTask() = runBlocking {
        // 前台先是目标：第一下点了；用户随后切走：后面的动作都不做
        val phone = FgPhone(FG_CTRIP)
        val inner = FgVisionScreen(phone)
        val port = GuardedVisionPort(inner, fgGuard(FG_CTRIP))
        port.act(MikaAction.Tap(null, 500, 500, "查询"), phone.snap())
        phone.fg = FG_USER_APP
        port.act(MikaAction.Tap(null, 500, 500, "订阅"), phone.snap())
        assertEquals(1, phone.touched.size)
    }

    @Test fun openAppThatDidNotReachForegroundIsNotRememberedAsTarget() = runBlocking {
        val phone = FgPhone(FG_USER_APP)
        val g = ForegroundGuard.forTask(null, null, emptyList())
        val port = GuardedMikaPort(FgMikaScreen(phone), g)
        port.act(MikaAction.OpenApp("携程"), phone.snap()) // 前台仍是用户的 App
        port.act(MikaAction.Tap("@e1", null, null, "订阅"), phone.snap())
        assertTrue(phone.touched.isEmpty())
        assertFalse(g.targets.contains(FG_USER_APP))
    }

    private fun assertNull2(o: Any?) = assertTrue(o == null)
}
