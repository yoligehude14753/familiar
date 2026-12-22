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

/** 送过审的那一步批准后重读一屏、按原元素重新定位（r2 S15-F1，Lean ApprovalStaleFrame.approval_then_stale 的反例数据）。 */
class MikaApprovalStaleTest {
    private fun button(ref: String, name: String, x: Int, y: Int) =
        UiElement(ref, "Button", name, x, y, listOf(x - 20, y - 20, x + 20, y + 20), null, true, false, false)

    private fun screen(hash: Long, vararg els: UiElement) = ScreenSnapshot("s$hash", CHAT, els.toList(), 1000, 2000, hash = hash)

    /** 审批期间把屏换成 [afterApproval]；记下每次动作和它落在哪一屏上。 */
    private class ChangingPort(private val before: ScreenSnapshot, private val reply: ActResult = ActResult(true, true)) : MikaPort {
        var current = before
        val acts = mutableListOf<Pair<MikaAction, ScreenSnapshot>>()
        override suspend fun observe() = current
        override suspend fun act(a: MikaAction, s: ScreenSnapshot): ActResult {
            acts += a to s
            return reply
        }
    }

    private class ApprovingLink(private val onApprove: () -> Unit, vararg replies: String) : PhoneCoreLink {
        private val queue = ArrayDeque(replies.toList())
        val prompts = mutableListOf<String>()
        var approvals = 0
        override suspend fun model(system: String, messages: List<Pair<String, String>>): String {
            prompts += messages.last().second
            return queue.removeFirstOrNull() ?: """{"countdown":null,"action":"infeasible","reason":"没词了"}"""
        }
        override suspend fun approve(risk: RiskClass, label: String, app: String?, reason: String, detail: String?): PhoneApproval {
            approvals++
            onApprove()
            return PhoneApproval(true, "")
        }
        override suspend fun progress(step: Int, text: String) {}
    }

    private val tapSend = """{"countdown":null,"action":"tap","ref":"@e7","label":"发送","risk":"outbound"}"""
    private val done = """{"countdown":null,"action":"done","answer":"好了"}"""
    private fun req() = PhoneTaskRequest(goal = "发一条消息", runId = "prun_stale", appHint = "微信", constraints = emptyList(), sessionId = NO_SESSION)

    @Test fun approvalThenPageUnchanged_actsOnOriginal() = runBlocking {
        val a = screen(1, button("@e7", "发送", 100, 200))
        val port = ChangingPort(a)
        val link = ApprovingLink({}, tapSend, done)
        val r = MikaLoop(port, link).run(req(), StopSignal())
        assertEquals("done", r.outcome)
        assertEquals(1, port.acts.size)
        assertEquals("@e7", (port.acts[0].first as MikaAction.Tap).ref)
        assertEquals(1L, port.acts[0].second.hash)
    }

    @Test fun approvalThenPageChanged_reResolvesToSameElement() = runBlocking {
        val a = screen(1, button("@e7", "发送", 100, 200))
        val b = screen(2, button("@e3", "表情", 100, 200), button("@e9", "发送", 100, 600))
        val port = ChangingPort(a)
        val link = ApprovingLink({ port.current = b }, tapSend, done)
        MikaLoop(port, link).run(req(), StopSignal())
        assertEquals(1, link.approvals)
        assertEquals(1, port.acts.size)
        val (tapped, on) = port.acts[0]
        assertEquals("@e9", (tapped as MikaAction.Tap).ref) // 屏 B 上的同一个「发送」，不是屏 A 的 @e7 坐标
        assertEquals(2L, on.hash)
    }

    @Test fun approvalThenTargetGone_doesNotAct() = runBlocking {
        val a = screen(1, button("@e7", "发送", 100, 200))
        val b = screen(2, button("@e3", "表情", 100, 200))
        val port = ChangingPort(a)
        val link = ApprovingLink({ port.current = b }, tapSend, done)
        MikaLoop(port, link).run(req(), StopSignal())
        assertTrue(port.acts.isEmpty())
        assertTrue(link.prompts[1].contains("审批期间页面变了，没有点"))
    }

    @Test fun approvalThenSamePlaceBecamePayButton_doesNotAct() = runBlocking {
        val a = screen(1, button("@e7", "发送", 100, 200))
        val b = screen(2, button("@e7", "立即支付 ¥99", 100, 200)) // 同一 ref、同一位置，换成了付款按钮
        val port = ChangingPort(a)
        val link = ApprovingLink({ port.current = b }, tapSend, done)
        MikaLoop(port, link).run(req(), StopSignal())
        assertTrue(port.acts.isEmpty())
    }

    @Test fun approvalThenAppSwitched_doesNotAct() = runBlocking {
        val a = screen(1, button("@e7", "发送", 100, 200))
        val other = ScreenSnapshot("s3", "com.other", listOf(button("@e7", "发送", 100, 200)), 1000, 2000, hash = 3)
        val port = ChangingPort(a)
        val link = ApprovingLink({ port.current = other }, tapSend, done)
        MikaLoop(port, link).run(req(), StopSignal())
        assertTrue(port.acts.isEmpty())
    }

    /** 手势已发出、没确认（r2 S15-F2）：反馈是 unconfirmed、提醒不要原样重复，不是「没执行成功，换个做法」 */
    @Test fun unconfirmedAct_feedbackSaysMaybeDone() = runBlocking {
        val a = screen(1, button("@e7", "发送", 100, 200))
        val port = ChangingPort(a, ActResult(true, false, "手势已发出、结果没确认", unconfirmed = true))
        val link = ApprovingLink({}, tapSend, done)
        MikaLoop(port, link).run(req(), StopSignal())
        assertEquals(1, port.acts.size)
        assertTrue(link.prompts[1].contains("unconfirmed"))
        assertTrue(link.prompts[1].contains("不要原样重复"))
        assertTrue(!link.prompts[1].contains("动作没执行成功"))
    }

    private companion object { const val CHAT = "com.tencent.mm" }
}
