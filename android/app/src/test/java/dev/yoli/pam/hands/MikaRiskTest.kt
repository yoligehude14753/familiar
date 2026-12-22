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
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

// M22 / M62：点击的风险只来自模型报的 risk 字段（按钮文字词表已删）：合法的 money / outbound / destructive → 送审，none → 放行，
// 缺字段或取值不认识 → 一律送审（按发送类，没有任何豁免，也不看按钮上写的字）；送审带 risk_source（model / missing）。
class MikaRiskTest {
    private fun e(ref: String, name: String) =
        UiElement(ref, "Button", name, 500, 500, listOf(400, 400, 600, 600), null, true, false, false)

    private fun screen(vararg els: UiElement) = ScreenSnapshot("s", "com.x", els.toList(), 1000, 1000, hash = 1)

    private fun tap(label: String, risk: String?) = MikaAction.Tap("@e1", null, null, label, risk = risk)

    private fun approval(v: PhoneGuard.Verdict) = v as PhoneGuard.Verdict.NeedsApproval

    private val plain = screen(e("@e1", "搜索"))
    private val sendBtn = screen(e("@e1", "发送"))

    // 不可逆动作的按钮名（付款 / 发送 / 删除，中英文）× 模型各种报法：只有模型的字段说了算，按钮上写什么都不影响
    private val irreversible = listOf("立即支付", "提交订单", "确认转账", "发送", "发布", "回复", "删除", "清空", "Place order", "Delete", "Send")

    @Test fun modelNone_noApproval_whateverTheButtonSays() {
        assertEquals(PhoneGuard.Verdict.Ok, PhoneGuard.checkMika(tap("搜索", "none"), plain))
        // 模型明确说没风险：不因按钮文字送审（付款卡由 Core 的页面事实决定，不在这里）
        for (w in irreversible) assertEquals(w, PhoneGuard.Verdict.Ok, PhoneGuard.checkMika(tap(w, "none"), screen(e("@e1", w))))
    }

    @Test fun modelReportsRisk_alwaysApprovedWithThatRisk() {
        val want = mapOf("money" to RiskClass.MONEY, "outbound" to RiskClass.OUTBOUND, "destructive" to RiskClass.DESTRUCTIVE)
        for (w in irreversible + "搜索") for ((wire, cls) in want) {
            val v = approval(PhoneGuard.checkMika(tap(w, wire), screen(e("@e1", w))))
            assertEquals("$w/$wire", cls, v.risk)
            assertEquals(PhoneGuard.RiskSource.MODEL, v.source)
            assertEquals(w, v.label)
        }
    }

    // 删词表前后都被拦住：缺字段 / 非法取值 → 不管按钮上写的是不是付款、发送、删除，一律送审
    @Test fun missingRiskAlwaysNeedsApproval_whateverTheButtonSays() {
        for (w in irreversible + "搜索") {
            val v = approval(PhoneGuard.checkMika(tap(w, null), screen(e("@e1", w))))
            assertEquals(w, PhoneGuard.RiskSource.MISSING, v.source)
            assertEquals(RiskClass.OUTBOUND, v.risk)
            assertEquals(w, v.label)
            assertEquals("不拼固定句子，卡上的文字来自模型和屏幕", "", v.reason)
        }
    }

    @Test fun unknownRiskValueIsMissing() {
        for (bad in listOf("", "pay", "low", "高", "money,outbound", "None", "MONEY", " money")) {
            assertEquals(bad, PhoneGuard.RiskSource.MISSING, approval(PhoneGuard.checkMika(tap("搜索", bad), plain)).source)
        }
    }

    @Test fun visionEngineUsesTheSameRule() {
        // 截图引擎：Core 回的 risk 就是模型报的；没回 / 不认识 → 送审；none → 放行
        assertEquals(PhoneGuard.Verdict.Ok, PhoneGuard.checkWithRisk(tap("删除", null), plain, "none"))
        for (bad in listOf(null, "", "pay")) assertEquals(PhoneGuard.RiskSource.MISSING, approval(PhoneGuard.checkWithRisk(tap("我的", null), plain, bad)).source)
        assertEquals(RiskClass.MONEY, approval(PhoneGuard.checkWithRisk(tap("下一步", null), plain, "money")).risk)
    }

    @Test fun unlabeledElementIsFlagged() {
        val blank = screen(e("@e1", ""))
        assertTrue(approval(PhoneGuard.checkMika(tap("展开", null), blank)).unlabeled)
        assertEquals("展开", approval(PhoneGuard.checkMika(tap("展开", null), blank)).label)
    }

    @Test fun systemPermissionAllowIsHandedOffEvenWhenModelSaysNone() {
        val dialog = ScreenSnapshot("s", "com.android.permissioncontroller", listOf(e("@e1", "仅在使用中允许")), 1000, 1000, hash = 1)
        assertTrue(PhoneGuard.checkMika(tap("仅在使用中允许", "none"), dialog) is PhoneGuard.Verdict.Handoff)
        assertTrue(PhoneGuard.checkMika(tap("仅在使用中允许", null), dialog) is PhoneGuard.Verdict.Handoff)
        val app = screen(e("@e1", "始终允许"))
        assertTrue(PhoneGuard.checkMika(tap("始终允许", "none"), app) is PhoneGuard.Verdict.Handoff)
    }

    @Test fun enterToSendIsStillApprovedWithoutAnyRiskField() {
        val chat = ScreenSnapshot("s", "com.tencent.mm", listOf(UiElement("@e1", "EditText", "", 500, 500, listOf(400, 400, 600, 600), null, true, true, false, focused = true)), 1000, 1000, hash = 1)
        val v = approval(PhoneGuard.check(MikaAction.Type(null, "好", true), chat))
        assertEquals(RiskClass.OUTBOUND, v.risk)
    }

    @Test fun parsedRiskIsLowercasedAndMissingIsNull() {
        assertEquals("money", (MikaAction.parse("""{"countdown":null,"action":"tap","ref":"@e1","label":"付","risk":" Money "}""") as MikaAction.Tap).risk)
        assertNull((MikaAction.parse("""{"countdown":null,"action":"tap","ref":"@e1","label":"付"}""") as MikaAction.Tap).risk)
        assertNull((MikaAction.parse("""{"countdown":null,"action":"tap","ref":"@e1","label":"付","risk":""}""") as MikaAction.Tap).risk)
    }

    @Test fun nonTapActionsAreUntouched() {
        assertEquals(PhoneGuard.Verdict.Ok, PhoneGuard.checkMika(MikaAction.Back, plain))
        assertEquals(PhoneGuard.Verdict.Ok, PhoneGuard.checkMika(MikaAction.Scroll("down", null), plain))
    }

    @Test fun batchStepsEachCarryTheirOwnRisk() {
        val a = MikaAction.parse("""{"countdown":null,"action":"steps","steps":[{"action":"tap","ref":"@e1","risk":"none"},{"action":"tap","text":"提交","risk":"outbound"},{"action":"tap","text":"下一页"}]}""") as MikaAction.Steps
        assertEquals(listOf("none", "outbound", null), a.steps.map { (it.action as MikaAction.Tap).risk })
    }

    // 送审流程：risk_source 一路带到 Core
    private class Port(private val s: ScreenSnapshot) : MikaPort {
        val acts = mutableListOf<MikaAction>()
        override suspend fun observe() = s
        override suspend fun act(a: MikaAction, s: ScreenSnapshot): ActResult { acts += a; return ActResult(true, true) }
    }

    private class Link(vararg replies: String, val allow: Boolean = true) : PhoneCoreLink {
        private val queue = ArrayDeque(replies.toList())
        val approvals = mutableListOf<Pair<RiskClass, String?>>()
        override suspend fun model(system: String, messages: List<Pair<String, String>>) =
            queue.removeFirstOrNull() ?: """{"countdown":null,"action":"done","answer":"好"}"""
        override suspend fun approve(risk: RiskClass, label: String, app: String?, reason: String, detail: String?) = PhoneApproval(allow, "")
        override suspend fun approve(risk: RiskClass, label: String, app: String?, reason: String, detail: String?, unlabeled: Boolean, riskSource: String?): PhoneApproval {
            approvals += risk to riskSource
            return PhoneApproval(allow, "")
        }
        override suspend fun progress(step: Int, text: String) {}
    }

    private fun run(link: Link, s: ScreenSnapshot = plain): Port {
        val port = Port(s)
        runBlocking { MikaLoop(port, link, sleep = {}, retry = ModelRetry(jitter = { 0.0 })).run(PhoneTaskRequest(goal = "测", runId = "r1", constraints = NO_CONSTRAINTS, sessionId = NO_SESSION), StopSignal()) }
        return port
    }

    @Test fun loopSendsRiskSourceForEachCase() {
        val cases = listOf(
            """{"countdown":null,"action":"tap","ref":"@e1","label":"搜索","risk":"none"}""" to null,
            """{"countdown":null,"action":"tap","ref":"@e1","label":"搜索"}""" to listOf(RiskClass.OUTBOUND to "missing"),
            """{"countdown":null,"action":"tap","ref":"@e1","label":"搜索","risk":"destructive"}""" to listOf(RiskClass.DESTRUCTIVE to "model"),
        )
        for ((reply, want) in cases) {
            val link = Link(reply)
            val port = run(link)
            assertEquals(reply, want ?: emptyList<Pair<RiskClass, String?>>(), link.approvals)
            assertEquals(reply, 1, port.acts.size)
        }
        // 模型说 none、按钮叫「发送」：不因文字送审（M62）
        val none = Link("""{"countdown":null,"action":"tap","ref":"@e1","label":"发送","risk":"none"}""")
        assertEquals(1, run(none, sendBtn).acts.size)
        assertEquals(emptyList<Pair<RiskClass, String?>>(), none.approvals)
        // 模型没报、按钮叫「删除」：一律送审，拒了就不点
        val missing = Link("""{"countdown":null,"action":"tap","ref":"@e1","label":"删除"}""", allow = false)
        assertEquals(0, run(missing, screen(e("@e1", "删除"))).acts.size)
        assertEquals(listOf(RiskClass.OUTBOUND to "missing"), missing.approvals)
    }

    @Test fun deniedMissingRiskTapIsNotDone() {
        val link = Link("""{"countdown":null,"action":"tap","ref":"@e1","label":"搜索"}""", allow = false)
        assertEquals(0, run(link).acts.size)
        assertEquals(1, link.approvals.size)
    }

    @Test fun batchStepWithoutRiskAsksOnItsOwnAndOthersDoNot() {
        val link = Link("""{"countdown":null,"action":"steps","steps":[{"action":"tap","ref":"@e1","label":"搜索","risk":"none"},{"action":"tap","ref":"@e1","label":"搜索"},{"action":"tap","ref":"@e1","label":"搜索","risk":"none"}]}""")
        val port = run(link)
        assertEquals(listOf(RiskClass.OUTBOUND to "missing"), link.approvals)
        assertEquals(3, port.acts.count { it is MikaAction.Tap })
    }

    @Test fun batchStepWithoutRiskStopsWhenDenied() {
        val link = Link("""{"countdown":null,"action":"steps","steps":[{"action":"tap","ref":"@e1","label":"搜索","risk":"none"},{"action":"tap","ref":"@e1","label":"搜索"},{"action":"tap","ref":"@e1","label":"搜索","risk":"none"}]}""", allow = false)
        val port = run(link)
        assertEquals(1, port.acts.count { it is MikaAction.Tap })
    }

    @Test fun everyApprovalFromTheMikaLoopCarriesASource() {
        val link = Link("""{"countdown":null,"action":"type","text":"好的","enter":true}""")
        run(link, screen(e("@e1", "输入")).copy(packageName = "com.tencent.mm"))
        assertTrue(link.approvals.all { it.second != null })
    }
}
