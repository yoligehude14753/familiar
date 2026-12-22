// 思考和过程展示（design-trace.md）：与 web/test/trace.test.ts 同一组规则——思考按 id 接、想完记时长；按 step 排（同一步思考在前）、
// 旧 Core 不带 step 保持到达顺序；实时与刷新后归到同一条回复；进行中只留最后 4 步；回合结束没收到 reasoning_done 的也算想完。
package dev.yoli.pam

import dev.yoli.pam.ui.ChatLogic
import dev.yoli.pam.ui.ChatMsg
import dev.yoli.pam.ui.ChatTrace
import dev.yoli.pam.ui.ModelPrefs
import dev.yoli.pam.ui.Thought
import dev.yoli.pam.ui.ToolCall
import dev.yoli.pam.ui.TraceItem
import dev.yoli.pam.ui.TurnInfo
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ChatTraceTest {
    private fun tool(id: String, step: Int? = null, status: String = "ok", s: Long? = null, e: Long? = null) =
        ToolCall(id, "pam.read", status, label = "读了 $id", step = step, startedMs = s, endedMs = e)
    private fun ids(xs: List<TraceItem>) = xs.map { when (it) { is TraceItem.Think -> "r:" + it.r.id; is TraceItem.Step -> "t:" + it.t.id } }

    @Test fun thoughtEnds() {
        var rs = listOf(Thought("r1", "先看一下", 1, 1000))
        rs = ChatTrace.endThought(rs, "r1", 1, null, 4000, 3000)
        assertEquals(3L, ChatTrace.thinkSeconds(rs.single()))
    }

    @Test fun ordersByStepThinkFirst() {
        val m = ChatMsg("a", "assistant", "", tools = listOf(tool("b", 2), tool("a", 1)),
            reasoning = listOf(Thought("r2", "再想", 2, endedMs = 1), Thought("r1", "想", 1, endedMs = 1)))
        assertEquals(listOf("r:r1", "t:a", "r:r2", "t:b"), ids(ChatTrace.itemsOf(m)))
    }

    @Test fun oldCoreKeepsArrivalOrder() {
        val m = ChatMsg("a", "assistant", "", tools = listOf(ToolCall("x", "pam.read", "ok"), ToolCall("y", "pam.exec", "ok")), reasoning = listOf(Thought("r", "嗯", endedMs = 1)))
        assertEquals(listOf("r:r", "t:x", "t:y"), ids(ChatTrace.itemsOf(m)))
    }

    @Test fun silentToolsHidden() {
        val m = ChatMsg("a", "assistant", "好", tools = listOf(ToolCall("n", "pam.nothing_to_do", "ok"), ToolCall("v", "avatar.wave", "ok")))
        assertTrue(ChatTrace.itemsOf(m).isEmpty())
    }

    @Test fun liveAndHistoryAttachToSameReply() {
        val u = ChatMsg("u", "user", "帮我看看")
        val step = ChatMsg("s1", "assistant", "", tools = listOf(tool("a", 1)), reasoning = listOf(Thought("r1", "想", 1, endedMs = 1)))
        val reply = ChatMsg("s2", "assistant", "看完了", tools = listOf(tool("b", 2)))
        val live = ChatTrace.byShown(listOf(u, step, reply), ChatLogic::shown)
        assertEquals(listOf("r:r1", "t:a", "t:b"), ids(live["s2"]!!))
        val hist = ChatTrace.byShown(listOf(u, reply.copy(tools = step.tools + reply.tools, reasoning = step.reasoning)), ChatLogic::shown)
        assertEquals(ids(live["s2"]!!), ids(hist["s2"]!!))
    }

    @Test fun liveThinkingKeepsEmptyStepShown() {
        val m = ChatMsg("a", "assistant", "", streaming = true, reasoning = listOf(Thought("r", "嗯")))
        assertTrue(ChatLogic.shown(m))
        val done = ChatLogic.settle(m)
        assertFalse(ChatLogic.shown(done))
        assertTrue(done.reasoning.single().endedMs != null)
    }

    @Test fun tailKeepsLastFourSteps() {
        val items = (1..6).flatMap { listOf(TraceItem.Think(Thought("r$it", "x", it)), TraceItem.Step(tool("t$it", it))) }
        val (hidden, shown) = ChatTrace.tail(items, false)
        assertEquals(2, hidden)
        assertEquals(listOf("r:r3", "t:t3", "r:r4", "t:t4", "r:r5", "t:t5", "r:r6", "t:t6"), ids(shown))
        assertEquals(0, ChatTrace.tail(items, true).first)
    }

    @Test fun summarySpanAndEnd() {
        val items = listOf(TraceItem.Think(Thought("r", "x", 1, 1000, 3000, 2000)), TraceItem.Step(tool("a", 2, s = 3000, e = 186_000)))
        val x = ChatTrace.summary(items, "interrupted")
        assertEquals(1, x.steps)
        assertEquals(185_000L, x.spanMs)
        assertEquals("interrupted", x.end)
        assertEquals(Triple(0L, 3L, 5L), ChatTrace.spanParts(185_000))
        assertNull(ChatTrace.summary(items, null).end)
    }

    @Test fun traceShowsActionsInsteadOfToolOutput() {
        val t = ToolCall("call_x", "cron.use", "error", args = "action: view\njob_id: job_x",
            summary = """{"tasks":[{"prompt":"raw"}]}""", label = "定时任务没安排上：view · 没有这个定时任务（cron.list 查 job_id）")
        assertEquals(R.string.tr_schedule_view, ChatTrace.actionRes(t))
        assertEquals(R.string.tr_schedule_missing, ChatTrace.outcomeRes(t))
        assertEquals(R.string.login_declined, ChatTrace.outcomeRes(t.copy(status = "denied")))
        assertEquals(R.string.stopped, ChatTrace.outcomeRes(t.copy(status = "cancelled")))
        assertEquals(R.string.mem_search, ChatTrace.actionRes(tool("a").copy(name = "pam.memory_search")))
        assertNull(ChatTrace.publicTarget(t.summary))
        assertNull(ChatTrace.publicTarget("staged sip_1d3ac883de8d"))
        assertNull(ChatTrace.publicTarget("cron.list 查 job_id"))
        assertEquals("当地天气", ChatTrace.publicTarget("当地天气"))
    }

    @Test fun liveStatusDoesNotShowToolArguments() {
        val turn = TurnInfo("tool", "正在跑命令：echo raw")
        assertEquals(R.string.act_generic, ChatTrace.statusRes(turn, null))
        assertEquals(R.string.act_cron_list, ChatTrace.statusRes(turn, tool("a").copy(name = "cron.view")))
        assertEquals(R.string.tr_wait_you, ChatTrace.statusRes(turn.copy(phase = "approval"), null))
        assertNull(TurnInfo.of(Json.parseToJsonElement("""{"phase":"idle","text":""}""").jsonObject))
        assertEquals(R.string.tr_thinking, ChatTrace.statusRes(null, null))
    }

    @Test fun parsesHistoryReasoning() {
        val m = Json.parseToJsonElement("""{"reasoning":[{"reasoning_id":"r1","text":"想","started_at":1,"ended_at":2001,"duration_ms":2000,"step":1},{"text":"缺 id"}]}""").jsonObject
        val rs = ChatTrace.parseThoughts(m)
        assertEquals(1, rs.size)
        assertEquals(2L, ChatTrace.thinkSeconds(rs.single()))
    }

    @Test fun modelPrefSwitches() {
        fun j(s: String) = Json.parseToJsonElement(s).jsonObject
        val on = ModelPrefs.thinking(j("""{"thinking":{"on":true,"available":true}}"""))!!
        assertTrue(on.checked && on.enabled)
        val none = ModelPrefs.thinking(j("""{"thinking":{"on":false,"available":false}}"""))!!
        assertFalse(none.checked || none.enabled)
        val always = ModelPrefs.thinking(j("""{"thinking":{"on":true,"available":false,"always":true}}"""))!!
        assertTrue(always.checked && !always.enabled)
        assertNull(ModelPrefs.thinking(j("{}")))
        val unknown = ModelPrefs.vision(j("""{"vision":{"on":null,"auto":null,"manual":null}}"""))!!
        assertTrue(unknown.checked && !unknown.manual)
        val off = ModelPrefs.vision(j("""{"vision":{"on":false,"auto":true,"manual":false}}"""))!!
        assertFalse(off.checked)
        assertTrue(off.manual)
    }
}
