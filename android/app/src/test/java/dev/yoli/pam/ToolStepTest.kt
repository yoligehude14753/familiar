// 多步任务的工具步：Core 先发 message_done(status=tool_calls) 再发 tool_started，空正文的工具步要留着活动行，回合结束 / 下一步 / 停止后收起，历史恢复不出假的「进行中」。
package dev.yoli.pam

import dev.yoli.pam.ui.ChatLogic
import dev.yoli.pam.ui.ChatMsg
import dev.yoli.pam.ui.PhoneCardInfo
import dev.yoli.pam.ui.Presentation
import dev.yoli.pam.ui.ToolCall
import dev.yoli.pam.proto.jsonOf
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ToolStepTest {
    private fun started(id: String) = ChatMsg(id, "assistant", "", streaming = true)
    private fun run(name: String, id: String = "t-$name") = ToolCall(id, name, "running", startedMs = 100)

    @Test fun emptyStepShowsRunningToolAfterToolCallsDone() {
        val done = ChatLogic.messageDone(started("a1"), "tool_calls")
        assertFalse(done.streaming)
        assertTrue(done.stepping)
        assertFalse(ChatLogic.shown(done)) // 工具还没开始：空正文不占位，由三点顶着
        val m = ChatLogic.toolStarted(done, run("browser.search"))
        assertTrue(ChatLogic.shown(m))
        assertEquals("browser.search", ChatLogic.runningTool(m)?.name)
        // 同一步接着打开网页：活动行换成最后一个在跑的
        val m2 = ChatLogic.toolStarted(m.copy(tools = m.tools.map { it.copy(status = "ok", endedMs = 200) }), run("browser.open"))
        assertEquals("browser.open", ChatLogic.runningTool(m2)?.name)
    }

    @Test fun toolStartedAloneRestoresActivity() {
        // 先到的 message_done 没带 status（旧 Core）：tool_started 自己把这一步点亮
        val done = ChatLogic.messageDone(started("a1"), null)
        assertFalse(done.stepping)
        val m = ChatLogic.toolStarted(done, run("browser.search"))
        assertEquals("browser.search", ChatLogic.runningTool(m)?.name)
    }

    @Test fun textStepKeepsNoCursorButShowsActivity() {
        val m = ChatLogic.toolStarted(ChatLogic.messageDone(ChatMsg("a1", "assistant", "我去搜一下", streaming = true), "tool_calls"), run("browser.search"))
        assertFalse(m.streaming) // 正文写完：不再出流式光标
        assertEquals("browser.search", ChatLogic.runningTool(m)?.name)
    }

    @Test fun completeDoneEndsStep() {
        val m = ChatLogic.toolStarted(started("a1"), run("browser.search"))
        val done = ChatLogic.messageDone(m, "complete")
        assertFalse(ChatLogic.live(done))
        assertNull(ChatLogic.runningTool(done))
        assertFalse(ChatLogic.shown(done))
    }

    @Test fun nextStepCollapsesPreviousToolStep() {
        val step = ChatLogic.toolStarted(ChatLogic.messageDone(started("a1"), "tool_calls"), run("browser.search"))
        val msgs = ChatLogic.stepStarted(listOf(ChatMsg("u1", "user", "查一下"), step, started("a2")), "a2")
        val prev = msgs[1]
        assertFalse(prev.stepping)
        assertEquals("ok", prev.tools[0].status) // 漏了 tool_completed 也不留着转
        assertFalse(ChatLogic.shown(prev))
        assertTrue(msgs[2].streaming) // 新开的这一步不动
        assertEquals(msgs[0], ChatMsg("u1", "user", "查一下"))
    }

    @Test fun settleClearsEverything() {
        val step = ChatLogic.toolStarted(ChatLogic.messageDone(started("a1"), "tool_calls"), run("browser.open"))
        val s = ChatLogic.settle(step)
        assertFalse(ChatLogic.live(s))
        assertNull(ChatLogic.runningTool(s))
        assertFalse(ChatLogic.shown(s))
        val plain = ChatMsg("a0", "assistant", "好")
        assertTrue(ChatLogic.settle(plain) === plain)
    }

    @Test fun historyNeverLooksInProgress() {
        // chat.history 里的消息不带 stepping；即使某个工具记成 running 也不出活动行
        val h = ChatMsg("a1", "assistant", "", tools = listOf(ToolCall("t1", "browser.search", "running")))
        assertNull(ChatLogic.runningTool(h))
        assertFalse(ChatLogic.shown(h))
        // 已收起的本地消息与历史合并：不会被历史点亮
        val merged = ChatLogic.mergeHistory(listOf(ChatLogic.settle(h.copy(stepping = true))), listOf(h))
        assertFalse(ChatLogic.live(merged[0]))
    }

    @Test fun mergeKeepsLiveStepDuringTurn() {
        // 回合中重拉历史：空正文的工具步不在历史里（Core 只把工具挂到后面的消息上）→ 本地留着
        val step = ChatLogic.toolStarted(ChatLogic.messageDone(started("a1"), "tool_calls"), run("browser.search"))
        val u = ChatMsg("u1", "user", "查一下")
        val m1 = ChatLogic.mergeHistory(listOf(u, step), listOf(u))
        assertEquals("browser.search", ChatLogic.runningTool(m1.last())?.name)
        // 带正文的工具步在历史里（没结果的工具记成 ok）：以本地还在跑的为准
        val textStep = ChatLogic.toolStarted(ChatLogic.messageDone(ChatMsg("a2", "assistant", "我去搜", streaming = true), "tool_calls"), run("browser.search", "t1"))
        val m2 = ChatLogic.mergeHistory(listOf(u, textStep), listOf(u, ChatMsg("a2", "assistant", "我去搜", tools = listOf(ToolCall("t1", "browser.search", "ok")))))
        assertEquals("browser.search", ChatLogic.runningTool(m2.last())?.name)
    }

    @Test fun quietToolsAndBrowserCardStillHidden() {
        val step = ChatLogic.messageDone(started("a1"), "tool_calls")
        assertNull(ChatLogic.runningTool(ChatLogic.toolStarted(step, run("pam.nothing_to_do"))))
        assertNull(ChatLogic.runningTool(ChatLogic.toolStarted(step, run("avatar.set_state"))))
        val withCard = ChatLogic.toolStarted(step.copy(presentations = listOf(Presentation("p1", "browser_task", jsonOf()))), run("browser.browse"))
        assertNull(ChatLogic.runningTool(withCard))
    }

    @Test fun stoppedToolIsCancelledNotOk() {
        // K9：工具没跑完就停，记成 cancelled、带「没拿到结果」，跑完了的不动（同 Core chat.history 与 web）
        val m = ChatLogic.toolStarted(ChatLogic.messageDone(started("a1"), "tool_calls"), run("exec.run"))
            .let { it.copy(tools = listOf(ToolCall("t0", "file.read", "ok", "读到了")) + it.tools) }
        val s = ChatLogic.stopTools(m, "已停止，没拿到结果")
        assertEquals(listOf("ok", "cancelled"), s.tools.map { it.status })
        assertEquals("已停止，没拿到结果", s.tools[1].summary)
        assertEquals("读到了", s.tools[0].summary)
        assertNull(ChatLogic.runningTool(ChatLogic.settle(s)))
    }

    @Test fun stopLeavesThePhoneTaskWithItsOwnCard() {
        // R3-01：停止键只停这一轮回复，已经派到手机上的任务照做（卡上有自己的停止），不记成「没拿到结果」
        val phone = ToolCall("t1", "phone.use", "running", phone = PhoneCardInfo("prun_1", "淘宝 · 看物流"))
        val m = ChatLogic.messageDone(started("a1"), "tool_calls").copy(tools = listOf(phone, run("browser.search")))
        val s = ChatLogic.stopTools(m, "已停止，没拿到结果")
        assertEquals(listOf("running", "cancelled"), s.tools.map { it.status })
        assertEquals("", s.tools[0].summary)
        val only = m.copy(tools = listOf(phone))
        assertEquals(only, ChatLogic.stopTools(only, "已停止，没拿到结果"))
    }
}
