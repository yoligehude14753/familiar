// 聊天里的手机任务卡（docs/design/phone-card.md）：解析 Core 的卡、同一件事只画最新那次 phone.use、收进卡里的选项卡 / 审批卡不单独画、
// 只有这次调用的那步也显示、收着只列最近几步、排队和结束不放小画面、用时分档、watch 回包换卡、活动行不再出。
package dev.yoli.pam

import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.ui.Approval
import dev.yoli.pam.ui.ApprovalCard
import dev.yoli.pam.ui.ChatMsg
import dev.yoli.pam.ui.PhoneCardInfo
import dev.yoli.pam.ui.PhoneCards
import dev.yoli.pam.ui.PhoneStep
import dev.yoli.pam.ui.Presentation
import dev.yoli.pam.ui.ToolCall
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class PhoneCardLogicTest {
    // 夹具：照 Core phone_card.display 给的字段造一张卡（state 在这里一次推出展示字段；端上的代码不再推）
    private fun card(run: String = "prun_1", state: String = "working", steps: Int = 0, held: Boolean = false, outcome: String? = null): PhoneCardInfo {
        val ended = state == "done" || state == "not_done"
        val kind = if (state == "not_done") (outcome?.takeIf { it in setOf("stopped", "interrupted", "uncertain", "failed") } ?: "failed") else null
        val task = when {
            state == "not_done" -> if (kind == "stopped" || kind == "interrupted") "cancelled" else "failed"
            held && !ended -> "paused"
            else -> mapOf("choose" to "awaiting_user", "approve" to "awaiting_user", "hands_on" to "awaiting_user", "queued" to "queued", "done" to "succeeded")[state] ?: "running"
        }
        return PhoneCardInfo(run, "外卖 · 复购桶装水", "外卖", state, taskState = task, ended = ended, showsScreen = !ended && state != "queued", outcomeKind = kind,
            steps = (1..steps).map { PhoneStep(it, "第 $it 步") })
    }
    private fun tool(id: String, c: PhoneCardInfo?, status: String = "ok") = ToolCall(id, "phone.use", status, phone = c)
    private fun opt(id: String, run: String?) = Presentation(id, "option", jsonOf(
        "options" to JsonArray(listOf("2 桶", "3 桶").map { jsonOf("text" to it) }), "phone" to run?.let { jsonOf("run_id" to it) }))
    private fun apr(id: String, run: String?, status: String = "pending") =
        Approval(id, ApprovalCard("payment", phoneRun = run), status, null, false, "chat", "", "main", null, 0)

    @Test fun decidedStaysOnCard() {
        fun answered(id: String, run: String, sel: String?) = Presentation(id, "option", jsonOf("prompt" to "问 $id", "phone" to jsonOf("run_id" to run)), sel?.let { jsonOf("selectedText" to it) })
        val msgs = listOf(ChatMsg("m1", "assistant", "", presentations = listOf(answered("p1", "prun_1", "乙"), answered("p2", "prun_1", null), answered("p3", "prun_2", "甲"))))
        val list = listOf(apr("a3", "prun_1", "approved").copy(createdAt = 30), apr("a1", "prun_1", "approved").copy(createdAt = 10), apr("a2", "prun_1"),
            apr("a4", "prun_2", "denied"), apr("a5", "prun_1", "timed_out").copy(createdAt = 40))
        val (asked, done) = PhoneCards.decided("prun_1", list, msgs)
        assertEquals(listOf("问 p1" to "乙"), asked)
        assertEquals(listOf("a1", "a3", "a5"), done.map { it.id })
        assertEquals(emptyList<Approval>(), PhoneCards.decided("prun_9", list, msgs).second)
    }

    @Test fun handoverKeepsTheQuestionOnBothCardSurfaces() {
        val question = "Confirm the transfer in your app. Then tap Done."
        val prompt = "这一步要你自己在手机上做：$question。「Bank」那一页已经挪到手机主屏。做完点「好了」，我接着做。"
        val p = Presentation("option1", "option", jsonOf("prompt" to prompt, "phone" to jsonOf("run_id" to "phone1", "kind" to "handover")), jsonOf("selectedText" to "Done"))
        val m = ChatMsg("m", "assistant", prompt, source = "phone", presentations = listOf(p))
        assertEquals(question, PhoneCards.strip(m, emptyMap()).text)
        assertEquals(listOf(question to "Done"), PhoneCards.decided("phone1", emptyList(), listOf(m)).first)
        assertEquals(prompt, PhoneCards.strip(m.copy(source = null), emptyMap()).text)
        assertEquals(listOf(p), PhoneCards.strip(m, emptyMap()).presentations)
    }

    @Test fun parsesCoreCard() {
        val c = PhoneCards.parse(jsonOf(
            "run_id" to "prun_1", "title" to "外卖 · 复购桶装水", "app" to "外卖", "state" to "queued", "started_ms" to 1000, "frame_ts" to 5,
            "steps" to JsonArray(listOf(jsonOf("n" to 1, "text" to "进了订单页"), jsonOf("n" to 2, "text" to ""), jsonOf("n" to 1, "text" to "你说：换成蓝色的", "kind" to "steer"))),
            "position" to 2, "ahead" to jsonOf("session" to "旁聊「周末」", "goal" to "订电影票", "doing" to "第 3 步"),
            "option_card" to "pres_q", "card_options" to JsonArray(listOf("先做这件", "排队等", "不做了").map { JsonPrimitive(it) }),
        ))!!
        assertEquals("queued", c.state)
        assertEquals(listOf(PhoneStep(1, "进了订单页"), PhoneStep(1, "你说：换成蓝色的", steer = true)), c.steps) // 聊天里送进来的那句认得出（kind=steer）
        assertEquals(2, c.position)
        assertEquals("订电影票", c.ahead?.goal)
        assertEquals(listOf("先做这件", "排队等", "不做了"), c.cardOptions)
        assertEquals(5L, c.frameTs)
        assertNull(PhoneCards.parse(jsonOf("title" to "没有 run_id")))
        assertNull(PhoneCards.parse(null))
        assertEquals("running", c.taskState) // 没给就是进行中
        val d = PhoneCards.parse(jsonOf("run_id" to "prun_2", "state" to "not_done", "task_state" to "cancelled", "ended" to true, "elapsed_ms" to 30_000, "shows_screen" to false, "outcome_kind" to "stopped", "steps_total" to 3))!!
        assertEquals(listOf("cancelled", true, 30_000L, false, "stopped", 3), listOf(d.taskState, d.ended, d.elapsedMs, d.showsScreen, d.outcomeKind, d.stepsTotal))
    }

    @Test fun frameNoteAndStepTimesParse() {
        val c = PhoneCards.parse(jsonOf("run_id" to "prun_1", "frame_note" to "后台屏还没有画面",
            "steps" to JsonArray(listOf(jsonOf("n" to 1, "text" to "点了预订", "ts_ms" to 9_000), jsonOf("n" to 2, "text" to "先买二等座", "kind" to "steer")))))!!
        assertEquals("后台屏还没有画面", c.frameNote)
        assertEquals(listOf(PhoneStep(1, "点了预订", 9_000), PhoneStep(2, "先买二等座", 0, steer = true)), c.steps)
        assertEquals("", PhoneCards.parse(jsonOf("run_id" to "prun_1"))!!.frameNote)
    }

    @Test fun frameTagCountsStepsAfterFrameOnCoreClock() {
        fun at(vararg ts: Long) = card().copy(steps = ts.mapIndexed { i, t -> PhoneStep(i + 1, "第 ${i + 1} 步", t) })
        assertEquals(0, PhoneCards.framesBehind(at(1_000, 2_000), 2_000))
        assertEquals(0, PhoneCards.framesBehind(at(1_000, 5_000), 2_000)) // 截图模式落后一步是常态
        assertEquals(3, PhoneCards.framesBehind(at(3_000, 5_000, 9_000), 1_000))
        val steer = card().copy(steps = listOf(PhoneStep(1, "a", 5_000), PhoneStep(2, "说一句", 6_000, steer = true), PhoneStep(3, "b", 7_000)))
        assertEquals(2, PhoneCards.framesBehind(steer, 1_000))
    }

    @Test fun onlyLatestCallDrawsAndAbsorbsItsCards() {
        val msgs = listOf(
            ChatMsg("m1", "assistant", "", tools = listOf(tool("c1", card()))),
            ChatMsg("m2", "assistant", "", tools = listOf(tool("c2", card(state = "choose")), tool("c3", card("prun_2")), ToolCall("w", "web.search", "ok")),
                presentations = listOf(opt("p1", "prun_1"))),
            ChatMsg("m3", "assistant", "好的", presentations = listOf(opt("p2", null))),
        )
        val latest = PhoneCards.latest(msgs)
        assertEquals(mapOf("prun_1" to "c2", "prun_2" to "c3"), latest)
        assertTrue(PhoneCards.toolsOf(msgs[0], latest).isEmpty())
        assertEquals(listOf("c2", "c3"), PhoneCards.toolsOf(msgs[1], latest).map { it.id })
        assertFalse(PhoneCards.shown(msgs[0], latest)) // 被后来那次顶掉、又没有正文：不显示
        assertTrue(PhoneCards.shown(msgs[1], latest))
        assertTrue(PhoneCards.absorbed(msgs[1].presentations[0], latest))
        assertFalse(PhoneCards.absorbed(msgs[2].presentations[0], latest)) // 不是手机任务的选项卡照常画
        assertTrue(PhoneCards.strip(msgs[1], latest).presentations.isEmpty())
        assertEquals("choose", PhoneCards.states(msgs, latest)["prun_1"]?.state)
    }

    @Test fun approvalIsEmbeddedOnlyWhenCardShowsIt() {
        val waiting = mapOf("prun_1" to card(state = "approve"))
        val working = mapOf("prun_1" to card())
        assertTrue(PhoneCards.approvalAbsorbed(apr("a1", "prun_1"), waiting))
        assertFalse(PhoneCards.approvalAbsorbed(apr("a1", "prun_1"), working)) // 卡还没跟上：照常单独画
        assertTrue(PhoneCards.approvalAbsorbed(apr("a1", "prun_1", "approved"), working)) // 批过的不再单独画
        assertFalse(PhoneCards.approvalAbsorbed(apr("a2", null), waiting))
        assertEquals("a1", PhoneCards.approvalFor(card(state = "approve"), listOf(apr("a1", "prun_1")))?.id)
        assertEquals("a2", PhoneCards.approvalFor(card(state = "approve").copy(approvalId = "a2"), listOf(apr("a1", "prun_1"), apr("a2", "prun_1")))?.id)
        assertNull(PhoneCards.approvalFor(card(), listOf(apr("a1", "prun_1"))))
    }

    @Test fun stepsScreenAndElapsed() {
        val (list, hidden) = PhoneCards.shownSteps(card(steps = 7), all = false)
        assertEquals(3, PhoneCards.STEPS_SHOWN)
        assertEquals(2, PhoneCards.STEP_LINES)
        assertEquals(listOf(5, 6, 7), list.map { it.n })
        assertEquals(4, hidden)
        assertEquals(0, PhoneCards.shownSteps(card(steps = 3), all = false).second)
        assertTrue(PhoneCards.nearBottom(256, 256))
        assertTrue(PhoneCards.nearBottom(256 - PhoneCards.STICK_SLACK_PX, 256))
        assertFalse(PhoneCards.nearBottom(256 - PhoneCards.STICK_SLACK_PX - 1, 256))
        assertTrue(PhoneCards.nearBottom(0, 0))
        assertEquals(7, PhoneCards.shownSteps(card(steps = 7), all = true).first.size)
        assertTrue(PhoneCards.showsScreen(card(state = "choose")))
        assertFalse(PhoneCards.showsScreen(card(state = "queued")))
        assertFalse(PhoneCards.showsScreen(card(state = "done")))
        assertFalse(PhoneCards.wantsFrames(card(), visible = false))
        assertTrue(PhoneCards.wantsFrames(card(), visible = true))
        assertEquals(Triple(0, 12L, 0L), PhoneCards.elapsed(12_400))
        assertEquals(Triple(1, 3L, 5L), PhoneCards.elapsed(185_000))
        assertEquals(Triple(2, 1L, 2L), PhoneCards.elapsed(3_720_000))
    }

    @Test fun watchReplyReplacesLatestAndActivityLineYields() {
        val msgs = listOf(
            ChatMsg("m1", "assistant", "", tools = listOf(tool("c1", card()))),
            ChatMsg("m2", "assistant", "", stepping = true, tools = listOf(tool("c2", card(steps = 1), status = "running"))),
        )
        val out = PhoneCards.withCard(msgs, card(state = "approve", steps = 3))
        assertEquals("working", out[0].tools[0].phone?.state)
        assertEquals("approve", out[1].tools[0].phone?.state)
        assertEquals(3, out[1].tools[0].phone?.steps?.size)
        assertNull(PhoneCards.activity(msgs[1])) // 手机卡自己说在做什么
        val plain = ChatMsg("m3", "assistant", "", stepping = true, tools = listOf(ToolCall("c9", "phone.use", "running")))
        assertEquals("c9", PhoneCards.activity(plain)?.id) // 老 Core 不带卡：照旧出活动行
    }

    @Test fun `小画面比例 无帧用本机型 有帧照帧 坏数据夹住`() {
        assertEquals(PhoneCards.DEVICE_ASPECT, PhoneCards.previewAspect(0, 0), 1e-6f)
        assertEquals(0.45f, PhoneCards.DEVICE_ASPECT, 1e-6f)
        assertEquals(0.45f, PhoneCards.previewAspect(1080, 2400), 1e-6f)
        assertEquals(1f, PhoneCards.previewAspect(1200, 1200), 1e-6f)
        assertEquals(2000f / 1080f, PhoneCards.previewAspect(2000, 1080), 1e-6f)
        assertEquals(0.3f, PhoneCards.previewAspect(10, 10000), 1e-6f)
        assertEquals(2f, PhoneCards.previewAspect(10000, 10), 1e-6f)
    }

    @Test fun `解析 frame_w frame_h`() {
        val c = PhoneCards.parse(jsonOf("run_id" to "r", "frame_w" to 540, "frame_h" to 1200))!!
        assertEquals(540, c.frameW); assertEquals(1200, c.frameH)
        assertEquals(0, PhoneCards.parse(jsonOf("run_id" to "r"))!!.frameW)
    }
}
