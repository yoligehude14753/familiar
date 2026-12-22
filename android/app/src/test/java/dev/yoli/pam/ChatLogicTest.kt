// 聊天纯逻辑：单条删除、选项选中/撤回/参数、presentation 更新、历史合并与分页、引用、重试、未读、斜杠命令、底部判定、耗时。
package dev.yoli.pam

import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.str
import dev.yoli.pam.ui.Approval
import dev.yoli.pam.ui.ApprovalCard
import dev.yoli.pam.ui.ChatLogic
import dev.yoli.pam.ui.ChatMsg
import dev.yoli.pam.ui.MsgLabel
import dev.yoli.pam.ui.MsgQuote
import dev.yoli.pam.ui.Reactions
import dev.yoli.pam.ui.Presentation
import dev.yoli.pam.ui.ToolCall
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ChatLogicTest {
    private fun opt(id: String, withIds: Boolean = true) = Presentation(
        id, "option",
        jsonOf("options" to JsonArray(listOf("好", "不好").mapIndexed { i, t ->
            if (withIds) jsonOf("text" to t, "option_id" to "$id:${i + 1}") else jsonOf("text" to t)
        })),
    )

    @Test fun selectOptionMarksPendingOnceAndRevert() {
        val msgs = listOf(ChatMsg("a1", "assistant", "选一个", presentations = listOf(opt("p1"))))
        val sel = ChatLogic.selectOption(msgs, "p1", 1, "不好")
        val p = sel[0].presentations[0]
        assertEquals("不好", p.selectedText)
        assertEquals(2, p.selectedIndex)
        assertEquals("true", p.state?.str("pending"))
        // 已选过再选不变
        assertEquals("不好", ChatLogic.selectOption(sel, "p1", 0, "好")[0].presentations[0].selectedText)
        assertNull(ChatLogic.revertOption(sel, "p1")[0].presentations[0].state)
    }

    @Test fun optionParamsPreferOptionId() {
        assertEquals("p1:2", ChatLogic.optionParams("main", opt("p1"), 1).str("option_id"))
        val noId = ChatLogic.optionParams("main", opt("p2", withIds = false), 0)
        assertEquals("p2", noId.str("presentation_id"))
        assertEquals("1", noId.str("index"))
    }

    @Test fun presentationUpdateReplacesStateAndNewCardAttachesToHost() {
        val msgs = listOf(ChatMsg("a1", "assistant", "x", presentations = listOf(opt("p1"))))
        val upd = ChatLogic.applyPresentation(msgs, null, Presentation("p1", "option", jsonOf(), jsonOf("selectedText" to "好", "selectedIndex" to 1)), true)
        assertEquals("好", upd[0].presentations[0].selectedText)
        assertEquals(2, upd[0].presentations[0].options.size) // data 为空时保留旧 data
        val added = ChatLogic.applyPresentation(msgs, "a1", opt("p9"), false)
        assertEquals(2, added[0].presentations.size)
        // update 但卡不存在：忽略
        assertEquals(msgs, ChatLogic.applyPresentation(msgs, "a1", opt("zz"), true))
    }

    @Test fun mergeLatestKeepsOlderPagesAndToolDurations() {
        val older = ChatMsg("m0", "user", "旧")
        val local = ChatMsg("m2", "assistant", "答", tools = listOf(ToolCall("t1", "web_search", "ok", startedMs = 100, endedMs = 600)))
        val merged = ChatLogic.mergeHistory(listOf(older, ChatMsg("m1", "user", "问"), local),
            listOf(ChatMsg("m1", "user", "问"), ChatMsg("m2", "assistant", "答", tools = listOf(ToolCall("t1", "web_search", "ok")))))
        assertEquals(listOf("m0", "m1", "m2"), merged.map { it.id })
        assertEquals(500L, merged[2].tools[0].durationMs)
    }

    @Test fun prependOlderDedupesAndOldestSkipsLocal() {
        val cur = listOf(ChatMsg("local1", "user", "x"), ChatMsg("m5", "assistant", "y"))
        assertEquals("m5", ChatLogic.oldestId(cur))
        val next = ChatLogic.prependOlder(cur, listOf(ChatMsg("m3", "user", "a"), ChatMsg("m5", "assistant", "dup")))
        assertEquals(listOf("m3", "local1", "m5"), next.map { it.id })
    }

    @Test fun unread() {
        val msgs = listOf(ChatMsg("u1", "user", "问1"), ChatMsg("a1", "assistant", "答1"), ChatMsg("a2", "assistant", "答2"), ChatMsg("u2", "user", "问2"))
        assertEquals(1, ChatLogic.unreadCount(msgs, "a1"))
        assertEquals(0, ChatLogic.unreadCount(msgs, null))
    }

    @Test fun slashMenuFiltersByPrefix() {
        assertEquals(ChatLogic.SLASH.size, ChatLogic.slashMatches("/").size)
        assertEquals(listOf("/status", "/subagents", "/stop", "/side"), ChatLogic.slashMatches("/s").map { it.first })
        assertEquals(listOf("/status", "/compact", "/clear", "/usage", "/subagents", "/stop", "/latest", "/activity", "/side", "/fork"), ChatLogic.SLASH.map { it.first })
        assertTrue(ChatLogic.isCommand("/history") && ChatLogic.isCommand("/usage on") && !ChatLogic.isCommand("/nope") && !ChatLogic.isCommand("hi"))
        assertEquals("天气怎样", ChatLogic.sideAsk("/side 天气怎样"))
        assertEquals("", ChatLogic.sideAsk("/side"))
        assertEquals(null, ChatLogic.sideAsk("/sidebar"))
        assertTrue(ChatLogic.slashMatches("/status now").isEmpty())
        assertTrue(ChatLogic.slashMatches("hi").isEmpty())
    }

    @Test fun nearBottomAndDuration() {
        assertTrue(ChatLogic.nearBottom(9, 10, 50))
        assertFalse(ChatLogic.nearBottom(9, 10, 400))
        assertFalse(ChatLogic.nearBottom(7, 10, 0))
        assertTrue(ChatLogic.nearBottom(-1, 0, 0))
        assertEquals("850 ms", ChatLogic.fmtDuration(850))
        assertEquals("2.5 s", ChatLogic.fmtDuration(2500))
    }

    /** 往上滚过以后不被拽回底部：只有自己刚发的消息才拉回，Core 确认换成正式 id、补拉历史都不拉 */
    @Test fun onlyOwnFreshMessagePullsToBottom() {
        assertTrue(ChatLogic.justSent("local3"))
        assertFalse(ChatLogic.justSent("m_9f2a"))
        assertFalse(ChatLogic.justSent(null))
    }

    // chat-messages E06 E22：分组按作者、时间间隔 10 分钟 / 跨天、推送与定时任务断开
    @Test fun layoutGroupsAndTimeBreaks() {
        val z = java.time.ZoneId.of("Asia/Shanghai")
        fun at(h: Int, m: Int, d: Int = 30) = java.time.ZonedDateTime.of(2026, 10, d, h, m, 0, 0, z).toInstant().toEpochMilli().toString()
        val msgs = listOf(
            ChatMsg("u1", "user", "a", createdAt = at(9, 0)),
            ChatMsg("u2", "user", "b", createdAt = at(9, 1)),
            ChatMsg("a1", "assistant", "c", createdAt = at(9, 2)),
            ChatMsg("a2", "assistant", "d", createdAt = at(9, 30)), // 间隔 28 分钟
            ChatMsg("a3", "assistant", "e", createdAt = at(9, 31), source = "proactive"),
            ChatMsg("a4", "assistant", "f", createdAt = at(0, 1, 31)), // 跨天
        )
        val l = ChatLogic.layout(msgs, z)
        assertEquals(listOf(true, false, false, true, false, true), l.map { it.timeBreak })
        assertEquals(listOf(false, true, false, false, false, false), l.map { it.joinPrev })
        assertEquals(listOf(true, false, false, false, false, false), l.map { it.joinNext })
    }

    // Familiar 自己发起的消息：history 里带 label（哪一类 · 哪一件 · 状态 · 来路 · 点了去哪），顶上画标签；和前后普通回复不合成一组（标签要在这条自己头上）。
    // 没有 label、或 label 里没有类别名的不画（旧 Core、普通回复），不出空标签
    @Test fun labelledMessagesCarryTheirLabelAndStandAlone() {
        val g = ChatLogic.parseLabel(jsonOf("label" to jsonOf("kind" to "goal", "cat" to "目标", "title" to "盯快递到签收", "status" to "等你定", "tone" to "warn",
            "from" to "来自：跟上你在做的事 · Claude Code · 11-12 01:53", "open" to jsonOf("type" to "goal", "id" to "goal_1"), "text" to "目标 · 盯快递到签收 · 等你定")))!!
        assertEquals(MsgLabel("goal", "目标", "盯快递到签收", "等你定", "warn", "来自：跟上你在做的事 · Claude Code · 11-12 01:53", "goal", "goal_1", null, "目标 · 盯快递到签收 · 等你定"), g)
        val t = ChatLogic.parseLabel(jsonOf("label" to jsonOf("kind" to "task", "cat" to "定时任务", "title" to "", "open" to jsonOf("type" to "task", "id" to "job_1", "run_id" to "run_1"))))!!
        assertEquals(MsgLabel("task", "定时任务", openType = "task", openId = "job_1", openRun = "run_1"), t)
        assertEquals(MsgLabel("goal", "目标", status = "已删除"), ChatLogic.parseLabel(jsonOf("label" to jsonOf("kind" to "goal", "cat" to "目标", "status" to "已删除", "tone" to ""))))
        // 「这类事以后不用管」：Core 给了 mute 的带上选项文字和点没点过；没给的没有
        val mu = ChatLogic.parseLabel(jsonOf("label" to jsonOf("kind" to "goal", "cat" to "目标", "mute" to jsonOf("label" to "这类事以后不用管", "done" to true))))!!
        assertEquals("这类事以后不用管" to true, mu.mute to mu.muted)
        assertEquals(null to false, g.mute to g.muted)
        // 整条链（从大到小）：归出来的大事带 nodeId，任务挂着的目标带 goalId；没名字的一层不要。链上点一层去目标页哪一组 = 到它为止的 nodeId 连起来
        val c = ChatLogic.parseLabel(kotlinx.serialization.json.Json.parseToJsonElement("""{"label":{"kind":"task","cat":"定时任务","title":"每天看导出",
            "chain":[{"node_id":"a","name":"记账应用"},{"node_id":"b","name":"导出功能"},{"node_id":"x","name":" "},{"goal_id":"g9","name":"修乱码"}]}}""").jsonObject)!!
        assertEquals(listOf(dev.yoli.pam.ui.LabelUp("记账应用", "a"), dev.yoli.pam.ui.LabelUp("导出功能", "b"), dev.yoli.pam.ui.LabelUp("修乱码", goalId = "g9")), c.chain)
        assertEquals(listOf("a", "a/b", "a/b"), c.chain.indices.map { ChatLogic.groupKey(c.chain, it) })
        assertEquals(emptyList<dev.yoli.pam.ui.LabelUp>(), g.chain)
        assertNull(ChatLogic.parseLabel(jsonOf("text" to "普通回复")))
        assertNull(ChatLogic.parseLabel(jsonOf("label" to jsonOf("kind" to "goal", "title" to "没有类别名"))))
        val z = java.time.ZoneId.of("Asia/Shanghai")
        fun at(m: Int) = java.time.ZonedDateTime.of(2026, 10, 30, 9, m, 0, 0, z).toInstant().toEpochMilli().toString()
        val l = ChatLogic.layout(listOf(
            ChatMsg("a1", "assistant", "普通回复", createdAt = at(0)),
            ChatMsg("a2", "assistant", "快递到了", createdAt = at(1), label = g),
            ChatMsg("a3", "assistant", "又一条普通回复", createdAt = at(2)),
        ), z)
        assertEquals(listOf(false, false, false), l.map { it.joinPrev })
    }

    @Test fun timeLabelFormats() {
        val z = java.time.ZoneId.of("Asia/Shanghai")
        fun at(y: Int, mo: Int, d: Int, h: Int, m: Int) = java.time.ZonedDateTime.of(y, mo, d, h, m, 0, 0, z).toInstant().toEpochMilli()
        val now = at(2026, 10, 30, 15, 0)
        assertEquals("14:05", ChatLogic.timeLabel(at(2026, 10, 30, 14, 5).toString(), false, now, z))
        assertEquals("2:05 PM", ChatLogic.timeLabel(at(2026, 10, 30, 14, 5).toString(), true, now, z))
        assertEquals("昨天 09:03", ChatLogic.timeLabel(at(2026, 10, 29, 9, 3).toString(), false, now, z))
        assertEquals("Yesterday 9:03 AM", ChatLogic.timeLabel(at(2026, 10, 29, 9, 3).toString(), true, now, z))
        assertEquals("3月2日 08:00", ChatLogic.timeLabel(at(2026, 3, 2, 8, 0).toString(), false, now, z))
        assertEquals("Mar 2, 8:00 AM", ChatLogic.timeLabel(at(2026, 3, 2, 8, 0).toString(), true, now, z))
        assertEquals("2025年12月31日 23:59", ChatLogic.timeLabel(at(2025, 12, 31, 23, 59).toString(), false, now, z))
    }

    // chat-messages E11 E13 E16 E17：列表续行、分隔线、表格对齐、HTML 标签去掉
    @Test fun markdownChatBlocks() {
        val b = dev.yoli.pam.ui.Md.blocks("1. 第一\n   续写\n2. 第二\n\n---\n\n| a | b |\n|:-:|--:|\n| 1 | 2 |\n\n<div style=\"x\">你好</div>")
        assertEquals(dev.yoli.pam.ui.MdBlock.Item("1.", "第一\n续写", 0), b[0])
        assertEquals(dev.yoli.pam.ui.MdBlock.Rule, b[2])
        assertEquals(listOf("center", "right"), (b[3] as dev.yoli.pam.ui.MdBlock.Table).align)
        assertEquals(dev.yoli.pam.ui.MdBlock.Para("你好"), b.last())
        assertEquals("注意（必填）字段", dev.yoli.pam.ui.Md.inline("注意**（必填）**字段", androidx.compose.ui.graphics.Color.Black, androidx.compose.ui.graphics.Color.White).text)
        assertEquals("看 example.com/a", dev.yoli.pam.ui.Md.inline("看 https://example.com/a", androidx.compose.ui.graphics.Color.Black, androidx.compose.ui.graphics.Color.White).text)
        // 行内代码里的尖括号不当标签删；聊天（keepHtml）与 web 一样原样显示
        assertEquals(dev.yoli.pam.ui.MdBlock.Para("用 `List<String>` 存"), dev.yoli.pam.ui.Md.blocks("用 `List<String>` 存<b>").single())
        assertEquals(dev.yoli.pam.ui.MdBlock.Para("a<b>c 和 <div>"), dev.yoli.pam.ui.Md.blocks("a<b>c 和 <div>", keepHtml = true).single())
        // 嵌套层级按上一级文字起始列算：2 空格、4 空格嵌套都是第 2 级，与 web marked 同
        val four = dev.yoli.pam.ui.Md.blocks("- 一\n    - 二\n        - 三\n- 四").map { (it as dev.yoli.pam.ui.MdBlock.Item).indent }
        assertEquals(listOf(0, 1, 2, 0), four)
        val two = dev.yoli.pam.ui.Md.blocks("1. 一\n   - 二\n- 三\n  - 四").map { (it as dev.yoli.pam.ui.MdBlock.Item).indent }
        assertEquals(listOf(0, 1, 0, 1), two)
    }

    // media-chat-content MC-02 MC-03：公式原样、与 web marked 不一致的语法
    @Test fun markdownMatchesWeb() {
        val k = androidx.compose.ui.graphics.Color.Black
        fun inl(s: String) = dev.yoli.pam.ui.Md.inline(s, k, k).text
        fun blk(s: String) = dev.yoli.pam.ui.Md.blocks(s, keepHtml = true)
        // 公式
        assertEquals("a_1*b_2*c", inl("\$a_1*b_2*c\$"))
        assertEquals("价格 \$5 到 \$10", inl("价格 \$5 到 \$10"))
        assertEquals("行内 y_1 和 x", inl("行内 \\( y_1 \\) 和 \$x\$"))
        assertEquals(listOf(dev.yoli.pam.ui.MdBlock.Code("\\sum_{i=1}^n x_i", "LaTeX")), blk("\$\$\\sum_{i=1}^n x_i\$\$"))
        assertEquals(dev.yoli.pam.ui.MdBlock.Code("a*b*c", "LaTeX"), blk("段落\n\$\$\na*b*c\n\$\$\n后面")[1])
        assertEquals(listOf(dev.yoli.pam.ui.MdBlock.Code("x^2", "LaTeX")), blk("\\[ x^2 \\]"))
        assertEquals(listOf(dev.yoli.pam.ui.MdBlock.Para("\$\$ 没闭合")), blk("\$\$ 没闭合"))
        // 不带首尾竖线的表格
        val t = blk("a | b\n--- | ---\n1 | 2").single() as dev.yoli.pam.ui.MdBlock.Table
        assertEquals(listOf(listOf("a", "b"), listOf("1", "2")), t.rows)
        assertEquals(listOf(dev.yoli.pam.ui.MdBlock.Para("a | b")), blk("a | b"))
        // 反斜杠转义；表格里 \| 不分列
        assertEquals("*不是斜体* #1", inl("\\*不是斜体\\* \\#1"))
        assertEquals(listOf(listOf("x"), listOf("a\\|b")), (blk("| x |\n|---|\n| a\\|b |").single() as dev.yoli.pam.ui.MdBlock.Table).rows)
        assertEquals("a|b", inl("a\\|b"))
        // 嵌套引用：去一层后递归
        val q = blk("> 外\n>> 内\n> - 项").single() as dev.yoli.pam.ui.MdBlock.Quote
        assertEquals("外\n> 内\n- 项", q.text)
        val inner = blk(q.text)
        assertTrue(inner[1] is dev.yoli.pam.ui.MdBlock.Quote && inner[2] is dev.yoli.pam.ui.MdBlock.Item)
        // 列表里的代码块
        val li = blk("- 看代码\n  ```py\n  x = 1\n  ```\n- 下一条")
        assertEquals(dev.yoli.pam.ui.MdBlock.Item("•", "看代码", 0), li[0])
        assertEquals(dev.yoli.pam.ui.MdBlock.Code("x = 1", "py", 1), li[1])
        assertEquals(dev.yoli.pam.ui.MdBlock.Item("•", "下一条", 0), li[2])
        // <网址>、***、__、_
        assertEquals("看 example.com 吧", inl("看 <https://example.com> 吧"))
        assertEquals("粗斜体 粗 斜 snake_case_name", inl("***粗斜体*** __粗__ _斜_ snake_case_name"))
        val bi = dev.yoli.pam.ui.Md.inline("***粗斜体***", k, k).spanStyles.single().item
        assertEquals(androidx.compose.ui.text.font.FontStyle.Italic, bi.fontStyle)
        assertEquals(androidx.compose.ui.text.font.FontWeight.SemiBold, bi.fontWeight)
    }

    @Test fun deleteRemovesMessageAndMarksQuotes() {
        val msgs = listOf(
            ChatMsg("m1", "assistant", "原话"),
            ChatMsg("m2", "user", "回你", quote = MsgQuote("m1", "assistant", "原话")),
            ChatMsg("m3", "assistant", "别的"),
        )
        val out = ChatLogic.removeMessage(msgs, "m1")
        assertEquals(listOf("m2", "m3"), out.map { it.id })
        assertTrue(out[0].quote!!.deleted)
        assertEquals("", out[0].quote!!.text)
        assertEquals(null, out[0].quote!!.role) // 眉标不显示（与 web、刷新后一致）
        assertEquals(msgs[2], out[1])
        // 不存在的 id 不变
        assertEquals(msgs, ChatLogic.removeMessage(msgs, "nope"))
    }

    @Test fun canDeleteHidesStreamingCardsAndLocal() {
        assertTrue(ChatLogic.canDelete(ChatMsg("m1", "user", "hi")))
        assertTrue(ChatLogic.canDelete(ChatMsg("m2", "assistant", "hi")))
        assertFalse(ChatLogic.canDelete(ChatMsg("m3", "assistant", "hi", streaming = true)))
        assertFalse(ChatLogic.canDelete(ChatMsg("m4", "assistant", "批准？", presentations = listOf(opt("p1")))))
        assertTrue(ChatLogic.canDelete(ChatMsg("m4p", "assistant", "你提过的事", presentations = listOf(opt("p1")), source = "proactive")))
        assertFalse(ChatLogic.canDelete(ChatMsg("m4q", "assistant", "你提过的事", presentations = listOf(opt("p1")), source = "proactive", streaming = true)))
        assertFalse(ChatLogic.canDelete(ChatMsg("local1", "user", "hi")))
        assertFalse(ChatLogic.canDelete(ChatMsg("h3", "assistant", "hi")))
        assertFalse(ChatLogic.canDelete(ChatMsg("m5", "assistant", ""))) // 只有卡片没有正文
        assertFalse(ChatLogic.canDelete(ChatMsg("m6", "user", "hi", failed = true)))
        val att = dev.yoli.pam.net.Uploads.Attachment("upl_1", "a.png", "image/png", 1, "image", "/v1/files/upl_1")
        assertTrue(ChatLogic.canDelete(ChatMsg("m7", "user", "", attachments = listOf(att)))) // 只发了附件也能删
    }

    @Test fun canDeleteCardAndRemoveCard() {
        val file = Presentation("wgt_a", "file", jsonOf())
        val host = ChatMsg("m1", "assistant", "做好了", presentations = listOf(file, opt("wgt_o")))
        assertTrue(ChatLogic.canDeleteCard(host, "file", "wgt_a"))
        assertTrue(ChatLogic.canDeleteCard(host, "letter", "wgt_b"))
        assertFalse(ChatLogic.canDeleteCard(host, "option", "wgt_o")) // 选项卡是这条消息的问题本身
        assertFalse(ChatLogic.canDeleteCard(host, "file", null))
        assertFalse(ChatLogic.canDeleteCard(host.copy(streaming = true), "file", "wgt_a"))
        assertFalse(ChatLogic.canDeleteCard(ChatMsg("m2", "user", "hi"), "file", "wgt_a"))
        val other = ChatMsg("m3", "assistant", "别的")
        val out = ChatLogic.removeCard(listOf(host, other), "wgt_a")
        assertEquals(listOf("wgt_o"), out[0].presentations.map { it.id })
        assertEquals(other, out[1])
    }

    @Test fun letterTablePadsAndRejectsBadShapes() {
        val row = { xs: List<Any> -> JsonArray(xs.map { kotlinx.serialization.json.JsonPrimitive(it.toString()) }) }
        val d = jsonOf("table" to jsonOf("columns" to row(listOf("方案", "显存")), "rows" to JsonArray(listOf(row(listOf("单卡")), row(listOf("双卡", 160, "x"))))))
        assertEquals(listOf("方案", "显存") to listOf(listOf("单卡", ""), listOf("双卡", "160")), ChatLogic.letterTable(d))
        assertNull(ChatLogic.letterTable(jsonOf()))
        assertNull(ChatLogic.letterTable(jsonOf("table" to jsonOf("columns" to row(listOf("a")), "rows" to JsonArray(emptyList())))))
    }

    @Test fun deleteErrorCodes() {
        assertEquals(R.string.msg_not_found, ChatLogic.deleteError("not_found"))
        assertEquals(R.string.msg_delete_streaming, ChatLogic.deleteError("streaming"))
        assertEquals(R.string.msg_delete_not_allowed, ChatLogic.deleteError("not_deletable"))
        assertEquals(R.string.msg_delete_failed, ChatLogic.deleteError("internal"))
        assertEquals(R.string.msg_delete_in_progress, ChatLogic.deleteError("in_progress"))
    }

    @Test fun approvalDeleteRules() {
        // 「能不能删」的规则在 Core 的 menu 里；这里只剩旧 Core 回退（CardMenuLogic.fallbackApproval，见 CardMenuLogicTest）
        assertEquals(R.string.apr_delete_pending, ChatLogic.approvalDeleteError("pending"))
        assertEquals(R.string.msg_delete_failed, ChatLogic.approvalDeleteError("internal"))
    }

    @Test fun missingReplyToBecomesDeletedQuote() {
        val q = Reactions.parseQuote(jsonOf("reply_to" to jsonOf("message_id" to "m1", "role" to "user", "excerpt" to "", "missing" to true)))
        assertTrue(q!!.deleted)
        assertEquals("m1", q.messageId)
    }

    @Test fun failedLocalKeptUntilCoreHasItsCmid() {
        val gone = ChatMsg("local1", "user", "断线时发的", failed = true, cmid = "cm_a")
        val arrived = ChatMsg("local2", "user", "其实到了", failed = true, cmid = "cm_b")
        val merged = ChatLogic.mergeHistory(listOf(gone, arrived), listOf(ChatMsg("cm_b", "user", "其实到了")))
        assertEquals(listOf("cm_b", "local1"), merged.map { it.id }) // 没到的留着可重发；到了的（只是 ack 丢了）不再留第二条
    }

    @Test fun claimsLocalBubbleByCmidNotText() {
        val msgs = listOf(ChatMsg("local1", "user", "好", cmid = "cm_1"), ChatMsg("local2", "user", "好", cmid = "cm_2"))
        assertEquals(0, ChatLogic.claimIndex(msgs, "cm_1", "好")) // 同一句话连发两遍，各认各的
        assertEquals(-1, ChatLogic.claimIndex(msgs, "u_other", "好")) // 别的设备发的同一句话不会认成本端的
        assertEquals(0, ChatLogic.claimIndex(listOf(ChatMsg("local9", "user", "改一下")), "u1", "改一下")) // 没带 cmid 的（brief.revise）才按文字
        assertTrue(ChatLogic.newCmid().matches(Regex("[A-Za-z0-9_.:-]{8,128}")))
    }

    @Test fun lateHistoryOfThePreviousChatDoesNotLandOnTheNewSideDraft() {
        // 主聊天 id 还没拿到（sessionId = null）时打开的新旁聊草稿页也是 sessionId = null：要连 isMain 一起比
        assertFalse(ChatLogic.stillOn(sessionId = null, isMain = false, askedId = null, askedMain = true))
        assertFalse(ChatLogic.stillOn(sessionId = null, isMain = false, askedId = "ses_old", askedMain = false))
        assertTrue(ChatLogic.stillOn(sessionId = "ses_a", isMain = false, askedId = "ses_a", askedMain = false))
        assertTrue(ChatLogic.stillOn(sessionId = null, isMain = true, askedId = null, askedMain = true))
        // 草稿页没有历史可拉，「没加载出来」永远不出；主聊天和真旁聊照旧
        assertFalse(ChatLogic.showLoadFailed(isMain = false, sessionId = null, loadFailed = true, empty = true))
        assertTrue(ChatLogic.showLoadFailed(isMain = false, sessionId = "ses_a", loadFailed = true, empty = true))
        assertTrue(ChatLogic.showLoadFailed(isMain = true, sessionId = null, loadFailed = true, empty = true))
        assertFalse(ChatLogic.showLoadFailed(isMain = false, sessionId = "ses_a", loadFailed = true, empty = false))
    }

    /** 聊天页整页「没加载出来」的原因：按错误码 + 当前连接状态说清，不出现内部词 */
    @Test fun loadFailReasonFollowsConnection() {
        val up = dev.yoli.pam.net.ConnState.Connected("c1")
        val reconnecting = dev.yoli.pam.net.ConnState.Waiting(1, 1_000, "closed")
        val connecting = dev.yoli.pam.net.ConnState.Connecting(0)
        // 连着但请求超时：线上服务没响应；连着、别的错误：通用一句
        assertEquals(ChatLogic.LoadFailReason.ServiceSlow, ChatLogic.loadFailReason("timeout", up, unreachable = false))
        assertEquals(ChatLogic.LoadFailReason.Generic, ChatLogic.loadFailReason("internal", up, unreachable = false))
        assertEquals(ChatLogic.LoadFailReason.Generic, ChatLogic.loadFailReason(null, up, unreachable = false))
        // 没连着：还在重连 = 正在换线路；试过的线路全不通 = 当前网络连不上
        assertEquals(ChatLogic.LoadFailReason.Switching, ChatLogic.loadFailReason("disconnected", reconnecting, unreachable = false))
        assertEquals(ChatLogic.LoadFailReason.Switching, ChatLogic.loadFailReason("offline", connecting, unreachable = false))
        assertEquals(ChatLogic.LoadFailReason.NoNetwork, ChatLogic.loadFailReason("offline", reconnecting, unreachable = true))
        // 登录失效 / 被移除：连接横幅已经在说，这里不抢
        assertEquals(ChatLogic.LoadFailReason.Generic, ChatLogic.loadFailReason("disconnected", dev.yoli.pam.net.ConnState.AuthFailed("x"), unreachable = false))
    }
}
