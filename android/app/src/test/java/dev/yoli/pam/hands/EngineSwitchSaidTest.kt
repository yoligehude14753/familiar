package dev.yoli.pam.hands

import dev.yoli.pam.hands.mika.ActResult
import dev.yoli.pam.hands.mika.MikaAction
import dev.yoli.pam.hands.mika.MikaLoop
import dev.yoli.pam.hands.mika.MikaPort
import dev.yoli.pam.hands.mika.MikaPrompt
import dev.yoli.pam.hands.mika.ScreenSnapshot
import dev.yoli.pam.hands.mika.UiElement
import dev.yoli.pam.node.hands.RiskClass
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * 真机 0.3.9.30：节点树引擎做完待续时收到用户的话（淘宝 prun_ecb16d7708ff「选了这一单，点进去看详情」、12306 prun_519819bd289e「什么都别点，只读屏」），
 * 接着交给截图模式，截图模式只拿到最初的「停在首页」：淘宝一路退回首页报做完，12306 点了「返回」。按这两次的顺序做假引擎回放。
 */
private fun el(name: String) = UiElement("@e1", "TextView", name, 500, 500, listOf(480, 480, 520, 520), null, false, false, false)

private class Screen(private val s: ScreenSnapshot) : MikaPort {
    override suspend fun observe() = s
    override suspend fun act(a: MikaAction, s: ScreenSnapshot) = ActResult(true, true)
}

/** 模型按 [replies] 依次回；做完待续那一问（DONE）回 [said]。 */
private class Script(private val said: String, vararg replies: String) : PhoneCoreLink {
    private val q = ArrayDeque(replies.toList())
    val asked = mutableListOf<AskKind>()
    override suspend fun model(system: String, messages: List<Pair<String, String>>) = q.removeFirstOrNull() ?: """{"countdown":null,"action":"look","reason":"商品卡片读不到"}"""
    override suspend fun approve(risk: RiskClass, label: String, app: String?, reason: String, detail: String?) = PhoneApproval(true, "")
    override suspend fun progress(step: Int, text: String) {}
    override suspend fun ask(kind: AskKind, question: String, options: List<String>, foreground: Boolean): PhoneAsk {
        asked += kind
        return if (kind == AskKind.DONE && asked.count { it == AskKind.DONE } == 1) PhoneAsk.Reply(said) else PhoneAsk.Close
    }
}

private class Vision : PhoneEngine {
    override val name = PhoneEngines.S1
    val goals = mutableListOf<String>()
    override fun unavailable(sdk: Int): String? = null
    override suspend fun run(req: PhoneTaskRequest, link: PhoneCoreLink, stop: StopSignal): PhoneTaskResult {
        goals += req.goal
        return PhoneTaskResult("infeasible", name, message = "详情页没打开，停在订单列表")
    }
}

private class Mika(private val port: MikaPort) : PhoneEngine {
    override val name = PhoneEngines.MIKA
    override fun unavailable(sdk: Int): String? = null
    override suspend fun run(req: PhoneTaskRequest, link: PhoneCoreLink, stop: StopSignal) = MikaLoop(port, link, canLook = true).run(req, stop)
}

class EngineSwitchSaidTest {
    private fun replay(goal: String, constraints: List<String>, app: String, page: ScreenSnapshot, said: String): Pair<PhoneTaskResult, String> = runBlocking {
        val req = PhoneTaskRequest(goal = goal, runId = "prun_x", appHint = app, constraints = constraints, sessionId = NO_SESSION)
        val link = Script(said, """{"countdown":null,"action":"open_app","app":"$app"}""", """{"countdown":null,"action":"wait","ms":1500}""", """{"countdown":null,"action":"done","answer":"已停在首页"}""")
        val vision = Vision()
        val r = PhoneEngines.run("auto", 34, Mika(Screen(page)), vision, req, link, StopSignal())
        assertEquals(listOf(AskKind.DONE), link.asked.take(1))
        r to vision.goals.single()
    }

    @Test fun taobaoReplyAfterDoneReachesScreenshotMode() {
        val said = "选了这一单，点进去看详情"
        val orders = ScreenSnapshot("s", "com.taobao.taobao", listOf(el("全部订单"), el("待收货"), el("OUTDOOR PRODUCTS旗舰店")), 1080, 2400)
        val (r, goal) = replay("打开淘宝 App，停在首页，什么都不点、不搜索、不翻页，到了首页就停下等下一步指示。",
            listOf("只打开并停在首页", "不点击任何商品、按钮、链接"), "淘宝", orders, said)
        assertTrue(goal, goal.contains("- $said（最新）"))
        assertTrue(goal.contains("以最新的这句为准"))
        assertTrue(goal.indexOf(said) > goal.indexOf("停在首页"))  // 放在目标后面
        assertTrue(goal.contains("必须遵守：只打开并停在首页"))
        assertEquals(PhoneEngines.S1, r.engine)
        assertEquals("infeasible", r.outcome)
    }

    @Test fun railwayReplyAfterDoneReachesScreenshotMode() {
        val said = "什么都别点、不翻页，只原样读出当前屏幕"
        val login = ScreenSnapshot("s", "com.MobileTicket", listOf(el("刷脸登录"), el("账号登录"), el("返回")), 1080, 2400)
        val (_, goal) = replay("打开铁路12306 App,停在首页,不点任何东西、不查询、不改任何内容,到了首页就停下并报告「已到首页」",
            listOf("只打开App停在首页", "不点击任何按钮"), "铁路12306", login, said)
        assertTrue(goal, goal.contains("- $said（最新）"))
    }

    @Test fun onlyTheLastSaidIsMarkedLatestAndHandBackIsNotSaid() {
        val req = PhoneTaskRequest(goal = "看订单", runId = "r", constraints = NO_CONSTRAINTS, sessionId = NO_SESSION)
        val t = req.asText("打开 App → done", listOf("看待收货", "改看全部"))
        assertTrue(t.contains("- 看待收货\n- 改看全部（最新）"))
        assertTrue(t.indexOf("改看全部") < t.indexOf("之前已经做了"))
        assertEquals("看订单", req.asText())
    }

    @Test fun bothPromptsPutConstraintsBeforeTheGoal() {
        val s = MikaPrompt.system(PhoneTaskRequest(goal = "停在首页", runId = "r", constraints = listOf("什么都不点"), sessionId = NO_SESSION))
        assertTrue(s.contains("按约束：停下"))
        assertTrue(s.contains("以最新的那句为准"))
    }
}
