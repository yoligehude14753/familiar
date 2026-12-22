package dev.yoli.pam.hands

import dev.yoli.pam.hands.mika.ActResult
import dev.yoli.pam.hands.mika.MikaAction
import dev.yoli.pam.hands.mika.MikaLoop
import dev.yoli.pam.hands.mika.MikaPort
import dev.yoli.pam.hands.mika.ScreenSnapshot
import dev.yoli.pam.hands.mika.UiElement
import dev.yoli.pam.node.hands.RiskClass
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

// 用户在审批卡上拒绝过的按钮：模型改用「连做几步」（steps）并报 risk=none 时也不能点（单步路径本来就拦，steps 路径原先没拦）。
class BatchDenialTest {
    private val pkg = "com.example.shop"
    private fun el(ref: String, name: String, y: Int) = UiElement(ref, "Button", name, 500, y, listOf(480, y - 20, 520, y + 20), null, true, false, false)
    private val screen = ScreenSnapshot("s1", pkg, listOf(el("@e1", "提交订单", 500), el("@e2", "返回", 800)), 1000, 2000, hash = 7)

    private class FixedPort(private val s: ScreenSnapshot) : MikaPort {
        val acts = mutableListOf<MikaAction>()
        override suspend fun observe() = s
        override suspend fun act(a: MikaAction, s: ScreenSnapshot): ActResult { acts += a; return ActResult(true, false) }
    }

    private class Core(private val replies: List<String>, private val allow: Boolean) : PhoneCoreLink {
        private var i = 0
        var approvals = 0
        override suspend fun model(system: String, messages: List<Pair<String, String>>) = replies.getOrElse(i++) { """{"countdown":null,"action":"infeasible","reason":"没词了"}""" }
        override suspend fun approve(risk: RiskClass, label: String, app: String?, reason: String, detail: String?): PhoneApproval {
            approvals++
            return if (allow) PhoneApproval(true, "") else PhoneApproval(false, "拒绝", decision = "deny")
        }
        override suspend fun progress(step: Int, text: String) {}
    }

    private fun run(core: Core, port: FixedPort) = runBlocking {
        MikaLoop(port, core, sleep = {}, retry = ModelRetry(jitter = { 0.0 })).run(PhoneTaskRequest(goal = "下单", runId = "prun_d", constraints = NO_CONSTRAINTS, sessionId = NO_SESSION), StopSignal())
    }

    @Test fun deniedButtonCannotBeTappedInsideBatchWithRiskNone() {
        val port = FixedPort(screen)
        val core = Core(listOf(
            """{"countdown":null,"action":"tap","ref":"@e1","label":"提交订单","risk":"outbound"}""",
            """{"countdown":null,"action":"steps","steps":[{"action":"tap","ref":"@e1","label":"提交订单","risk":"none"}]}""",
            """{"countdown":null,"action":"infeasible","reason":"用户不让提交"}""",
        ), allow = false)
        run(core, port)
        assertEquals(1, core.approvals)
        assertTrue("拒绝之后不能再点「提交订单」：${port.acts}", port.acts.none { (it as? MikaAction.Tap)?.ref == "@e1" })
    }

    @Test fun otherButtonsInBatchAreStillTappedAfterADenial() {
        val port = FixedPort(screen)
        val core = Core(listOf(
            """{"countdown":null,"action":"tap","ref":"@e1","label":"提交订单","risk":"outbound"}""",
            """{"countdown":null,"action":"steps","steps":[{"action":"tap","ref":"@e2","label":"返回","risk":"none"}]}""",
            """{"countdown":null,"action":"infeasible","reason":"算了"}""",
        ), allow = false)
        run(core, port)
        assertTrue(port.acts.any { (it as? MikaAction.Tap)?.ref == "@e2" })
    }
}
