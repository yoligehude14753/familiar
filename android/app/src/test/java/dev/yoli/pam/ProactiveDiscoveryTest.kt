// 主动性展示（FAMILIAR-主动性设计 §3、§6、§7）：主动发现两个来源合成三栏（分栏、过滤、去重、点子映射、排序）、按钮发给谁、主按钮之后去哪、主聊天 proactive_card、模型页「状态」提示判定、记忆出处文案、新文案两渠道都有。
package dev.yoli.pam

import dev.yoli.pam.net.RpcException
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.str
import dev.yoli.pam.ui.AlertFix
import dev.yoli.pam.ui.ChatLogic
import dev.yoli.pam.ui.ChatMsg
import dev.yoli.pam.ui.Presentation
import dev.yoli.pam.ui.DiscoveryLogic
import dev.yoli.pam.ui.DiscoveryLabels
import dev.yoli.pam.ui.DiscoveryNext
import dev.yoli.pam.ui.DiscoveryRow
import dev.yoli.pam.ui.RowFrom
import dev.yoli.pam.ui.SUPPORTED_PRESENTATIONS
import dev.yoli.pam.ui.ModelAlert
import dev.yoli.pam.ui.MsgLabel
import dev.yoli.pam.ui.ModelAlertLogic
import dev.yoli.pam.ui.memSourceRes
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class ProactiveDiscoveryTest {
    private val NOW = 1_800_000_000_000L
    private val DAY = 86_400_000L
    private val L = DiscoveryLabels { s -> mapOf("chat" to "来自：聊天", "web" to "来自：网页")[s].orEmpty() }

    private fun card(id: String, exit: String, action: String, vararg kv: Pair<String, Any?>) = jsonOf(
        "item_id" to id, "exit" to exit, "seen" to "S$id", "did" to "D$id", "button" to jsonOf("label" to "L$id", "action" to action),
        "dismiss" to jsonOf("label" to "不要"), "why" to "来自：微信", "status" to "new", "created_at" to NOW - 1000, *kv,
    )
    private fun idea(id: String, vararg kv: Pair<String, Any?>) =
        jsonOf("idea_id" to id, "title" to "T$id", "summary" to "S$id", "build_status" to "not_started", "labels" to jsonOf("source" to "chat"), *kv)

    @Test fun cardButtonResendsOnceWhenTheLineDropsButNeverForOtherRows() { // 11-16 take06：请求到了 Core、回包丢在死路上，不能只看到「没成功，稍后再试」
        fun row(from: RowFrom) = DiscoveryRow("k", from, "i", "one_step", "s", "d", "去付款", "confirm", "不用了", "")
        for (code in listOf("disconnected", "timeout")) {
            assertTrue(DiscoveryLogic.resendAfterDrop(row(RowFrom.CARD).copy(claimRevision = 1), true, code)) // 执行按钮带 request_id：重发取回原回执
            assertTrue(DiscoveryLogic.resendAfterDrop(row(RowFrom.CARD), false, code))
            assertTrue(DiscoveryLogic.resendAfterDrop(row(RowFrom.CARD).copy(action = "open"), true, code))
            assertEquals(R.string.pd_no_receipt, DiscoveryLogic.errorRes(code))
        }
        assertFalse(DiscoveryLogic.resendAfterDrop(row(RowFrom.CARD), false, "not_found"))
        assertFalse(DiscoveryLogic.resendAfterDrop(row(RowFrom.IDEA), true, "disconnected"))
    }

    @Test fun oldQuietKindsFromCoreAreIgnored() { // 「连着没理先静着的类」删了：旧 Core 还带这个字段也照常解析
        val s = dev.yoli.pam.ui.ProSettings.of(jsonOf("enabled" to true, "quiet_kinds" to listOf(
            jsonOf("key" to "event:message", "label" to "消息", "n" to 3, "weak_only" to true, "until" to "2026-11-19T10:00+08:00"))))
        assertTrue(s.enabled && s.offCats.isEmpty())
    }

    @Test fun singleCardOwnsItsTitleSourceAndLiveProgress() {
        val label = MsgLabel("proactive", "主动发现", title = "年度报告", status = "已处理", from = "来自：微信", openType = "discovery")
        val running = card("a1", "one_step", "confirm", "topic" to "年度报告", "status" to "acted",
            "progress" to jsonOf("state" to "running", "label" to "在做"))
        val one = Presentation("p", "proactive_card", jsonOf("items" to listOf(running)))
        assertEquals(label.copy(title = null, status = null, from = null), DiscoveryLogic.messageLabel(label, listOf(one)))
        assertEquals("在做", DiscoveryLogic.progressLabel(running))
        val row = DiscoveryLogic.cardRow(running)!!
        assertEquals(listOf("来自：微信"), DiscoveryLogic.cardSources(row, label.copy(from = "微信")))
        assertEquals(emptyList<String>(), DiscoveryLogic.cardSources(row.copy(why = ""), label.copy(from = "来自：年度报告")))
        val goal = label.copy(kind = "goal", title = "汇总工作", openType = "goal", openId = "g")
        val last = card("b1", "one_step", "confirm", "topic" to "整理附件", "kind" to DiscoveryLogic.LAST_STEP)
        assertEquals(goal.copy(status = null, from = null), DiscoveryLogic.messageLabel(goal, listOf(one.copy(data = jsonOf("items" to listOf(last))))))
        assertEquals(goal, DiscoveryLogic.messageLabel(goal, listOf(one)))
        assertEquals(label, DiscoveryLogic.messageLabel(label, listOf(one.copy(data = jsonOf("items" to listOf(last, running))))))
        assertEquals(label, DiscoveryLogic.messageLabel(label, listOf(one.copy(data = jsonOf("items" to listOf(jsonOf("item_id" to "bad")))))))
        assertEquals(label, DiscoveryLogic.messageLabel(label, emptyList()))
    }

    @Test fun muteThisThing() { // 「这类事以后不用管」：文字 Core 给；点过且还生效的，收起那一行和点开后都写这个选项；设置里恢复了就只是当时点了不要
        val mute = jsonOf("label" to "这类事以后不用管")
        val said = { s: String -> "你回了：$s" }; val picked = { s: String -> "你点了「$s」" }
        assertEquals("这类事以后不用管", DiscoveryLogic.muteLabel(card("1", "one_step", "confirm", "mute" to mute)))
        assertNull(DiscoveryLogic.muteLabel(card("2", "notice", "undo", "mute" to null)))
        val on = card("3", "one_step", "confirm", "status" to "declined", "mute" to mute, "muted" to true)
        assertEquals("不再提醒这类了", DiscoveryLogic.mutedNote(on, "不再提醒这类了") { "不再提醒「$it」这类了" })
        val kind = card("3b", "one_step", "confirm", "status" to "declined", "muted" to true, "muted_kind" to "打车优惠")
        assertEquals("不再提醒「打车优惠」这类了", DiscoveryLogic.mutedNote(kind, "不再提醒这类了") { "不再提醒「$it」这类了" }) // Core 事件带 muted/muted_kind，没有 item.mute 也写得出
        assertNull(DiscoveryLogic.mutedNote(card("3c", "one_step", "confirm", "status" to "declined", "muted" to false), "x") { it })
        assertEquals("你点了「这类事以后不用管」", DiscoveryLogic.choice(on, said, picked))
        val off = card("4", "one_step", "confirm", "status" to "declined", "mute" to mute, "muted" to false, "dismiss" to null)
        assertNull(DiscoveryLogic.mutedNote(off, "x") { it })
        assertNull(DiscoveryLogic.choice(off, said, picked)) // 卡上没有「不要」按钮（文字只来自模型，没写就没有）：不编一句
        assertNull(DiscoveryLogic.mutedNote(card("5", "one_step", "confirm", "mute" to mute), "x") { it })
        // 「主动发现」里的那一行也带这个选项；Core 没给（目标进展这类通知、旧 Core）就没有
        assertEquals("这类事以后不用管", DiscoveryLogic.fromCard(card("6", "one_step", "confirm", "mute" to mute))?.mute)
        assertNull(DiscoveryLogic.fromCard(card("7", "one_step", "confirm"))?.mute)
    }

    @Test fun cardsSplitByExitAndSkipNoticeAndHandled() {
        val c = DiscoveryLogic.merge(listOf(
            card("p1", "done", "open", "artifact_id" to "a9"), card("p2", "one_step", "confirm", "dismiss" to null), card("p3", "suggest", "go"),
            card("p4", "notice", "undo"), card("p5", "done", "open", "status" to "acted"), card("p6", "one_step", "confirm", "status" to "declined"),
            jsonOf("item_id" to "p7", "exit" to "done", "status" to "new"), // 没有按钮
        ), emptyList(), emptySet(), L)
        assertEquals(listOf("p1"), c.done.map { it.id })
        assertEquals(listOf("p2"), c.oneStep.map { it.id })
        assertEquals(listOf("p3"), c.suggest.map { it.id })
        val d = c.done[0]
        assertEquals("card:p1", d.key); assertEquals(RowFrom.CARD, d.from)
        assertEquals("Sp1", d.seen); assertEquals("Dp1", d.did); assertEquals("Lp1", d.buttonLabel); assertEquals("open", d.action)
        assertEquals("a9", d.artifactId); assertEquals("来自：微信", d.why)
        assertEquals("", c.oneStep[0].dismiss) // dismiss:null：没有次要按钮，不用端上的字补
        assertTrue(DiscoveryLogic.merge(emptyList(), emptyList(), emptySet(), L).isEmpty)
    }

    @Test fun goalRowsKeepOnlyUnhandledNonLastStep() { // 目标详情「Familiar 主动做的」读 discover.list 带 goal_id：没处理的、不是最后一步、没在撤销期藏起的
        val cards = listOf(card("g1", "done", "open"), card("g2", "done", "open", "kind" to "last_step"), card("g3", "done", "open", "status" to "acted"), card("g4", "suggest", "go"))
        assertEquals(listOf("g1", "g4"), DiscoveryLogic.goalRows(cards, emptySet()).map { it.id })
        assertEquals(listOf("g4"), DiscoveryLogic.goalRows(cards, setOf("card:g1")).map { it.id })
        assertEquals(jsonOf("goal_id" to "G1"), DiscoveryLogic.goalParams("G1"))
    }

    @Test fun sortNewestFirstAndIdeasLastInSuggest() {
        val c = DiscoveryLogic.merge(
            listOf(card("old", "done", "open", "created_at" to NOW - 3 * DAY), card("s1", "suggest", "go", "created_at" to NOW - 5 * DAY)),
            listOf(idea("i1")), emptySet(), L,
        )
        assertEquals(listOf("old"), c.done.map { it.id })
        assertEquals(listOf("s1", "i1"), c.suggest.map { it.id })
    }

    @Test fun ideasMapping() {
        val c = DiscoveryLogic.merge(emptyList(),
            listOf(idea("1"), idea("2", "build_status" to "in_progress", "labels" to jsonOf("source" to "web")), idea("3", "build_status" to "complete")),
            emptySet(), L)
        assertEquals(listOf("1", "2"), c.suggest.map { it.id })
        val a = c.suggest[0]
        assertEquals(RowFrom.IDEA, a.from); assertEquals("S1", a.seen); assertEquals("T1", a.did); assertEquals("来自：聊天", a.why)
        assertEquals("", a.buttonLabel); assertEquals("go", a.action) // 点子没有模型写的字：不编
        assertEquals("", c.suggest[1].buttonLabel); assertEquals("view", c.suggest[1].action); assertEquals("来自：网页", c.suggest[1].why)
        assertEquals(DiscoveryNext.IdeaDetail("2"), DiscoveryLogic.next(c.suggest[1], null))
    }

    @Test fun hiddenKeysFiltered() {
        val cards = listOf(card("p1", "done", "open")); val ideas = listOf(idea("1"))
        val all = DiscoveryLogic.merge(cards, ideas, emptySet(), L)
        assertEquals(setOf("card:p1", "idea:1"), DiscoveryLogic.keys(all))
        assertTrue(DiscoveryLogic.merge(cards, ideas, setOf("card:p1", "idea:1"), L).isEmpty)
    }

    private val SNAP = "action_snapshot" to jsonOf("action" to "confirm", "instruction" to "do it", "button_label" to "Lp")

    @Test fun buttonCalls() {
        val c = DiscoveryLogic.merge(listOf(card("p1", "one_step", "confirm", "card_revision" to 1, SNAP)), listOf(idea("9")), emptySet(), L)
        val card = c.oneStep[0]; val i = c.suggest[0]
        val confirm = DiscoveryLogic.call(card, true, "phone").second
        assertEquals("1", confirm.str("card_revision")); assertTrue(confirm.str("request_id")!!.length in 1..128)
        assertEquals("proactive.card.act" to jsonOf("item_id" to "p1", "action" to "no"), DiscoveryLogic.call(card, false, "phone"))
        assertEquals("ideas.execute" to jsonOf("idea_id" to "9"), DiscoveryLogic.call(i, true, "phone"))
        assertEquals("ideas.feedback" to jsonOf("idea_id" to "9", "kind" to "dismiss"), DiscoveryLogic.call(i, false, "phone"))
    }

    @Test fun claimKeysFollowTheDeviceRevisionAndFailedAttempt() {
        val item = card("p", "one_step", "confirm", "card_revision" to 1, SNAP)
        val row = DiscoveryLogic.fromCard(item)!!
        assertFalse(row.review)
        fun params(r: DiscoveryRow, node: String = "phone") = DiscoveryLogic.call(r, true, node).second
        val first = params(row)
        assertEquals("1", first.str("card_revision"))
        assertTrue(first.str("request_id")!!.length in 1..128)
        assertFalse(first.containsKey("retry_of"))
        assertEquals(first, params(DiscoveryLogic.cardRow(item)!!))
        assertNotEquals(first.str("request_id"), params(row, "other-phone").str("request_id"))
        assertNotEquals(first.str("request_id"), params(row.copy(claimRevision = 2)).str("request_id"))
        assertFalse(DiscoveryLogic.call(row, false, "phone").second.containsKey("request_id"))
        assertFalse(params(row.copy(action = "open")).containsKey("card_revision"))
        // 失败但没有可引用的尝试：不给重试，也绝不发不带版本的确认
        val noAttempt = card("p", "one_step", "confirm", "card_revision" to 1, SNAP, "status" to "acted", "progress" to jsonOf("state" to "failed"))
        assertFalse(DiscoveryLogic.canRetry(noAttempt))
        assertEquals("needs_review", assertThrows(RpcException::class.java) { params(DiscoveryLogic.cardRow(noAttempt)!!) }.code)
        val failure = kotlinx.serialization.json.JsonObject(noAttempt + jsonOf("active_attempt_id" to "a1"))
        val retry = params(DiscoveryLogic.cardRow(failure)!!)
        assertEquals("a1", retry.str("retry_of"))
        assertNotEquals(first.str("request_id"), retry.str("request_id"))
        assertEquals(retry, params(DiscoveryLogic.cardRow(failure)!!))
        assertEquals(DiscoveryNext.Note(R.string.pd_card_changed),
            DiscoveryLogic.next(row, jsonOf("accepted" to false, "session_id" to "other-session")))
    }

    @Test fun historicalCardNeedsReviewBeforeConfirm() {
        val old = card("h", "one_step", "confirm", "card_revision" to 0)
        val row = DiscoveryLogic.fromCard(old)!!
        assertTrue(row.review); assertNull(row.claimRevision)
        assertEquals("needs_review", assertThrows(RpcException::class.java) { DiscoveryLogic.call(row, true, "phone") }.code)
        assertEquals("proactive.card.act" to jsonOf("item_id" to "h", "action" to "no"), DiscoveryLogic.call(row, false, "phone")) // 非执行动作照旧
        assertEquals("proactive.card.review" to jsonOf("item_id" to "h"), DiscoveryLogic.reviewCall("h"))
        assertFalse(DiscoveryLogic.fromCard(card("o", "done", "open", "card_revision" to 0))!!.review) // 打开类不需要 review
    }

    @Test fun openFirstWhenCardCarriesArtifact() {
        fun row(action: String, art: String?) = DiscoveryRow("card:x", RowFrom.CARD, "x", "done", "", "", "", action, "", "", artifactId = art)
        assertEquals(DiscoveryNext.Artifact("art_doc"), DiscoveryLogic.openFirst(row("open", "art_doc"))) // 文档：不等 Core 回话
        assertEquals(DiscoveryNext.Artifact("art_mp4"), DiscoveryLogic.openFirst(row("open", "art_mp4"))) // 视频成片同一个入口
        assertNull(DiscoveryLogic.openFirst(row("open", null))) // 卡上没有产物：等 Core 回的 file
        assertNull(DiscoveryLogic.openFirst(row("open", " ")))
        assertNull(DiscoveryLogic.openFirst(row("confirm", "art_doc"))) // 主按钮不是「打开」
    }

    @Test fun primaryNext() {
        fun row(action: String, art: String? = null) = DiscoveryRow("card:x", RowFrom.CARD, "x", "done", "", "", "", action, "", "", artifactId = art)
        assertEquals(DiscoveryNext.Artifact("a9"), DiscoveryLogic.next(row("open", "a1"), jsonOf("file" to jsonOf("artifact_id" to "a9"))))
        assertEquals(DiscoveryNext.Artifact("a1"), DiscoveryLogic.next(row("open", "a1"), jsonOf()))
        assertEquals(DiscoveryNext.Chat("main"), DiscoveryLogic.next(row("confirm"), jsonOf("session_id" to "main")))
        assertEquals(DiscoveryNext.Chat("s2"), DiscoveryLogic.next(row("go"), jsonOf("session_id" to "s2")))
        assertEquals(DiscoveryNext.Stay, DiscoveryLogic.next(row("go"), jsonOf()))
        assertEquals(DiscoveryNext.Settings("model"), DiscoveryLogic.next(row("fix"), jsonOf("open" to "settings.models")))
        assertEquals(DiscoveryNext.Settings("permissions"), DiscoveryLogic.next(row("fix"), jsonOf("open" to "settings.permissions")))
        assertEquals(DiscoveryNext.Settings("connectors"), DiscoveryLogic.next(row("fix"), jsonOf("open" to "settings.data_sources")))
        assertEquals(DiscoveryNext.Note(R.string.pd_undone), DiscoveryLogic.next(row("undo"), jsonOf()))
        assertEquals(DiscoveryNext.Note(R.string.pd_wrong), DiscoveryLogic.next(row("wrong"), jsonOf()))
        assertEquals(DiscoveryNext.Note(R.string.pd_retry), DiscoveryLogic.next(row("retry"), jsonOf())) // 「重试」：同 web 说一声，办完照常出卡
        assertEquals(DiscoveryNext.Stay, DiscoveryLogic.next(row("ack"), jsonOf())) // 「知道了」：只是收下，不跳走也不提示
        assertEquals(R.string.pd_gone, DiscoveryLogic.errorRes("not_found"))
        assertEquals(R.string.pd_busy, DiscoveryLogic.errorRes("busy"))
        assertEquals(R.string.pd_idea_unavailable, DiscoveryLogic.errorRes("idea_unavailable"))
        assertEquals(R.string.pw_failed, DiscoveryLogic.errorRes(null))
    }

    @Test fun discoveryFilterTitles() {
        assertEquals(listOf(R.string.pd_sec_done, R.string.pd_sec_one_step, R.string.pd_sec_suggest), DiscoveryLogic.EXITS.map { DiscoveryLogic.titleRes(it) })
    }

    // ---- 主聊天 proactive_card ----
    @Test fun proactiveCardItems() {
        assertTrue("proactive_card" in SUPPORTED_PRESENTATIONS)
        val d = jsonOf("day" to "2026-11-11", "items" to listOf(card("p1", "done", "open"), card("n1", "notice", "undo"), jsonOf("item_id" to "x")))
        val items = DiscoveryLogic.cardItems(d)
        assertEquals(listOf("p1", "n1"), items.map { it.str("item_id") })
        // notice 在卡里照样画（当做完的），按钮原样
        val n = DiscoveryLogic.cardRow(items[1])!!
        assertEquals("undo", n.action); assertEquals("done", n.exit); assertEquals("card:n1", n.key)
        // 处理过的收起，打开类处理过还能再打开
        assertFalse(DiscoveryLogic.collapsed(card("a", "done", "open"), false))
        assertTrue(DiscoveryLogic.collapsed(card("a", "done", "open"), true))
        assertFalse(DiscoveryLogic.collapsed(card("a", "done", "open", "status" to "acted"), false))
        assertTrue(DiscoveryLogic.collapsed(card("b", "one_step", "confirm", "status" to "acted"), false))
        assertTrue(DiscoveryLogic.collapsed(card("b", "one_step", "confirm", "status" to "expired"), false))
        assertEquals(R.string.pc_note_acted, DiscoveryLogic.statusNoteRes("acted", false))
        assertEquals(R.string.pd_removed, DiscoveryLogic.statusNoteRes("declined", false))
        assertEquals(R.string.pd_undone, DiscoveryLogic.statusNoteRes("undone", false))
        assertEquals(R.string.pc_note_expired, DiscoveryLogic.statusNoteRes("expired", false))
        assertEquals(R.string.pd_removed, DiscoveryLogic.statusNoteRes("new", true))
        assertNull(DiscoveryLogic.statusNoteRes("new", false))
        // 确认之后：收起那一行写这件事做到哪了；没办成的不收起，按钮还在
        val running = card("c", "one_step", "confirm", "status" to "acted", "progress" to jsonOf("state" to "running", "label" to "在做"))
        assertEquals("在做", DiscoveryLogic.progressLabel(running)); assertTrue(DiscoveryLogic.collapsed(running, false)); assertFalse(DiscoveryLogic.canRetry(running))
        val failed = card("c", "one_step", "confirm", "status" to "acted", "card_revision" to 1, SNAP, "active_attempt_id" to "a1",
            "progress" to jsonOf("state" to "failed", "label" to "没办成：你没批准"))
        assertFalse(DiscoveryLogic.collapsed(failed, false)); assertTrue(DiscoveryLogic.canRetry(failed))
        assertNull(DiscoveryLogic.progressLabel(card("a", "done", "open", "status" to "acted")))
        // 在旁聊里办的：收成一行写在做 / 已经办好了，能跳到那条旁聊；放回没处理的不给跳
        val side = card("d", "one_step", "confirm", "status" to "acted", "side_session_id" to "ses_side",
            "progress" to jsonOf("state" to "running", "label" to "在做：在旁聊里办"))
        assertTrue(DiscoveryLogic.collapsed(side, false)); assertEquals("ses_side", DiscoveryLogic.sideChat(side))
        assertNull(DiscoveryLogic.sideChat(card("d", "one_step", "confirm", "side_session_id" to "ses_side")))
        assertNull(DiscoveryLogic.sideChat(running))
        val up = DiscoveryLogic.replace(items, jsonOf("item_id" to "p1", "status" to "acted"))
        assertEquals("acted", up[0].str("status")); assertEquals("Dp1", up[0].str("did")); assertEquals("new", up[1].str("status"))
    }

    @Test fun proactiveCardHidesBody() {
        val card = Presentation("p1", "proactive_card", jsonOf("items" to listOf(card("a", "done", "open"), card("b", "done", "open"))))
        val m = ChatMsg("m1", "assistant", "今天替你办了 2 件事", presentations = listOf(card))
        assertTrue(ChatLogic.cardOnly(m)); assertEquals("", m.body)
        assertFalse(ChatLogic.canDelete(m)) // 正文为空：气泡上的复制 / 删除都不出
        assertTrue(ChatLogic.shown(m)) // 卡照样画
        val plain = m.copy(presentations = listOf(Presentation("p2", "proactive_work", jsonOf()))) // 已删的旧卡种：不认识就当普通文本，正文照出
        assertFalse(ChatLogic.cardOnly(plain)); assertEquals("今天替你办了 2 件事", plain.body)
        assertFalse(ChatLogic.cardOnly(m.copy(role = "user")))
    }

    @Test fun emptyCardsLeaveTheBodyAndDoNotCountAsMessagePieces() {
        val empty = Presentation("p0", "proactive_card", jsonOf("items" to emptyList<Any>()))
        val invalid = Presentation("p1", "proactive_card", jsonOf("items" to listOf(jsonOf("item_id" to "x"))))
        val options = Presentation("o", "option", jsonOf("options" to listOf(" ", jsonOf("option_id" to "missing"))))
        val list = Presentation("l", "generic_list", jsonOf())
        val blanks = listOf(empty, invalid, options, list)
        val m = ChatMsg("m", "assistant", "保留正文", presentations = blanks)
        assertFalse(ChatLogic.cardOnly(m))
        assertEquals(m.text, m.body)
        assertTrue(ChatLogic.shown(m))
        assertFalse(ChatLogic.shown(m.copy(text = "")))
        assertEquals(emptyList<Presentation>(), ChatLogic.contentCards(blanks))
        val free = options.copy(data = jsonOf("free_input" to true))
        val valid = options.copy(id = "o2", data = jsonOf("options" to listOf(jsonOf(), "好")))
        assertEquals(listOf("", "好"), valid.options)
        assertEquals(listOf(free, valid), ChatLogic.contentCards(blanks + free + valid))
        assertTrue(ChatLogic.shown(m.copy(text = "", presentations = listOf(free))))
        assertFalse(ChatLogic.hasCardContent(free.copy(data = jsonOf("free_input" to true, "phone" to jsonOf()))))
        assertTrue(ChatLogic.hasCardContent(list.copy(data = jsonOf("title" to "清单"))))
    }

    @Test fun onlyValidCardsContributeToLabelsAndActions() {
        val label = MsgLabel("proactive", "主动发现", title = "年度报告", status = "已处理", mute = "不再提醒")
        val empty = Presentation("p0", "proactive_card", jsonOf())
        val one = Presentation("p1", "proactive_card", jsonOf("items" to listOf(card("a", "one_step", "confirm"))))
        val m = ChatMsg("m", "assistant", "年度报告", presentations = listOf(empty, one), label = label)
        val cards = ChatLogic.contentCards(m.presentations)
        assertEquals(listOf(one), cards)
        assertEquals("", m.body)
        assertEquals(label.copy(title = null, status = null), DiscoveryLogic.messageLabel(label, cards))
        assertEquals(label.mute, ChatLogic.muteOnCard(m, one))
        assertNull(ChatLogic.muteOnCard(m, empty))
        assertEquals(listOf(one), ChatLogic.contentCards(listOf(empty.copy(id = one.id), one)))
    }

    /** 「这类事以后不用管」只在长按菜单里：只画卡的主动消息由第一张非选项卡的长按菜单给，有正文气泡的由气泡给（同 web 的栏） */
    @Test fun muteLivesOnTheFirstNonOptionCardWhenThereIsNoBody() {
        val card = Presentation("p1", "proactive_card", jsonOf("items" to listOf(card("a", "one_step", "confirm"))))
        val other = Presentation("p2", "generic_list", jsonOf("title" to "其他"))
        val opt = Presentation("o1", "option", jsonOf("options" to listOf("好")))
        val lab = MsgLabel("proactive", "proactive", title = "订桶装水", mute = "这类事以后不用管")
        val m = ChatMsg("m1", "assistant", "正文", presentations = listOf(opt, card, other), label = lab)
        assertEquals("这类事以后不用管", ChatLogic.muteOnCard(m, card))
        assertNull(ChatLogic.muteOnCard(m, other)) // 只给第一张
        assertNull(ChatLogic.muteOnCard(m, opt)) // 选项卡上不放
        val withBody = m.copy(presentations = listOf(other, opt)) // 有正文的消息：气泡给，卡上不重复
        assertNull(ChatLogic.muteOnCard(withBody, other))
        assertNull(ChatLogic.muteOnCard(m.copy(label = lab.copy(mute = null)), card)) // Core 没给这个选项（程序通知、他自己交办的任务）就没有
        assertNull(ChatLogic.muteOnCard(m.copy(role = "user"), card))
    }

    // ---- 模型页「状态」提示 ----
    private fun src(id: String, kind: String = "user", vararg kv: Pair<String, Any?>) = jsonOf("id" to id, "kind" to kind, "name" to id, *kv)

    @Test fun modelAlertQuietWhenFine() {
        assertNull(ModelAlertLogic.alert(listOf(src("platform", "platform", "in_use" to true), src("u1"))))
        // 排第一的冷却但没换到别处（in_use 还是它 / 没有 in_use）：不出声
        assertNull(ModelAlertLogic.alert(listOf(src("u1", "user", "cooling" to true, "in_use" to true), src("platform", "platform"))))
        assertNull(ModelAlertLogic.alert(listOf(src("u1", "user", "cooling" to true), src("platform", "platform"))))
    }

    @Test fun modelAlertNoSource() {
        assertEquals(ModelAlert.NoSource, ModelAlertLogic.alert(listOf(src("platform", "platform", "enabled" to false), src("u1", "user", "enabled" to false))))
        assertEquals(ModelAlert.NoSource, ModelAlertLogic.alert(emptyList()))
    }

    @Test fun modelAlertUnreadableBeatsFallback() {
        val a = ModelAlertLogic.alert(listOf(src("u1", "user", "cooling" to true), src("s1", "share", "unreadable" to true), src("platform", "platform", "in_use" to true)))
        assertTrue(a is ModelAlert.Unreadable)
        assertEquals("s1", (a as ModelAlert.Unreadable).src.str("id"))
        // 停用的来源读不出来不打扰
        assertNull(ModelAlertLogic.alert(listOf(src("platform", "platform", "in_use" to true), src("u1", "user", "enabled" to false, "unreadable" to true))))
    }

    @Test fun modelAlertFallbackAndFix() {
        val a = ModelAlertLogic.alert(listOf(src("u1", "user", "cooling" to true), src("platform", "platform", "in_use" to true)))
        assertTrue(a is ModelAlert.Fallback)
        assertEquals(AlertFix.RETEST, ModelAlertLogic.fix((a as ModelAlert.Fallback).first))
        // 共享来源有状态（不一定在冷却）、实际在用别的
        val s = ModelAlertLogic.alert(listOf(src("s1", "share", "state" to "daily_limit"), src("platform", "platform", "in_use" to true)))
        assertTrue(s is ModelAlert.Fallback)
        assertEquals(AlertFix.QUOTA, ModelAlertLogic.fix((s as ModelAlert.Fallback).first))
        assertEquals(AlertFix.NONE, ModelAlertLogic.fix(src("s2", "share", "state" to "owner_offline")))
        assertEquals(AlertFix.NONE, ModelAlertLogic.fix(src("platform", "platform", "cooling" to true)))
        // 停用的排在前面不算「排在最前的启用来源」
        assertNull(ModelAlertLogic.alert(listOf(src("u0", "user", "enabled" to false, "cooling" to true), src("platform", "platform", "in_use" to true))))
    }

    // ---- 记忆出处 ----
    @Test fun memorySourceLabels() {
        assertEquals(R.string.mp_src_user, memSourceRes("user"))
        assertEquals(R.string.mp_src_tool, memSourceRes("tool"))
        assertEquals(R.string.mp_src_external, memSourceRes("external"))
        assertEquals(R.string.mp_src_self, memSourceRes("self"))
        assertEquals(R.string.mp_src_model, memSourceRes("model"))
        assertNull(memSourceRes(""))
        assertNull(memSourceRes(null))
    }

    // ---- 新文案两渠道都有、占位符一致 ----
    private val keys = listOf(
        "pw_by_familiar", "gd_by_familiar", "pd_sec_done", "pd_sec_one_step", "pd_sec_suggest", "pd_dismiss", "pd_removed", "pd_gone",
        "pd_card_changed", "pd_empty", "pd_removed_fmt", "pd_remove_failed", "pd_busy", "pd_idea_unavailable",
        "pd_undone", "pd_wrong", "pd_retry", "pc_heading_fmt", "pc_note_acted", "pc_note_expired", "pd_src_chat", "pd_src_goal", "pd_src_feed", "pd_src_web",
        "mp_src_user", "mp_src_tool", "mp_src_external", "mp_src_self", "mp_src_model",
        "mdl_alert_title", "mdl_alert_none", "mdl_alert_key_fmt", "mdl_alert_key_go", "mdl_alert_code_fmt", "mdl_alert_code_go",
        "mdl_alert_fallback_fmt", "mdl_alert_state_fmt", "mdl_alert_retest", "mdl_alert_quota",
    )

    private fun load(dir: String): Map<String, String> {
        val root = File(dir).takeIf { it.isDirectory } ?: File("app/$dir")
        val re = Regex("""<string name="([^"]+)"[^>]*>(.*?)</string>""", RegexOption.DOT_MATCHES_ALL)
        return root.listFiles { f -> f.name.startsWith("strings") && f.name.endsWith(".xml") }.orEmpty()
            .flatMap { f -> re.findAll(f.readText()).map { it.groupValues[1] to it.groupValues[2] }.toList() }.toMap()
    }

    private fun placeholders(s: String) = Regex("""%\d+\$[sd]""").findAll(s).map { it.value }.sorted().toList()

    @Test fun newStringsInBothChannels() {
        val cn = load("src/main/res/values")
        val global = load("src/global/res/values")
        assertTrue("没读到 main/res 的 strings", cn.isNotEmpty())
        for (k in keys) {
            val a = cn[k]; val b = global[k]
            assertTrue("cn 缺 $k", !a.isNullOrBlank())
            assertTrue("global 缺 $k", !b.isNullOrBlank())
            assertEquals("占位符不一致：$k", placeholders(a!!), placeholders(b!!))
        }
        assertEquals("我推测的，还没证实", cn["mp_src_model"])
        assertEquals("I inferred this, not confirmed", global["mp_src_model"])
        assertEquals("确认修改" to "暂不", cn["pd_apply_changes"] to cn["pd_not_now"])
        assertEquals("Apply changes" to "Not now", global["pd_apply_changes"] to global["pd_not_now"])
    }

    @Test fun handledItemChoiceLine() {
        val said = { x: String -> "你回了：$x" }
        val picked = { x: String -> "你点了「$x」" }
        assertEquals("你点了「L1」", DiscoveryLogic.choice(card("1", "one_step", "confirm", "status" to "acted"), said, picked))
        assertEquals("你点了「L2」", DiscoveryLogic.choice(card("2", "notice", "undo", "status" to "undone"), said, picked))
        assertEquals("你点了「这周不买」", DiscoveryLogic.choice(card("3", "one_step", "confirm", "status" to "declined", "dismiss" to jsonOf("label" to "这周不买")), said, picked))
        assertNull(DiscoveryLogic.choice(card("4", "one_step", "confirm", "status" to "declined", "dismiss" to null), said, picked)) // 没有这个按钮就不编一句
        assertEquals("你回了：下吧", DiscoveryLogic.choice(card("5", "one_step", "confirm", "status" to "acted", "said" to " 下吧 "), said, picked))
        assertNull(DiscoveryLogic.choice(card("6", "one_step", "confirm", "status" to "expired", "said" to "已办成"), said, picked))
        assertNull(DiscoveryLogic.choice(card("7", "one_step", "confirm"), said, picked))
    }

    @Test fun stagedCardHidesInternalTitleButKeepsTheActionAndTime() {
        val staged = card("1", "one_step", "confirm", "kind" to "staged_effect", "topic" to "staged sip_1d3ac883de8d",
            "seen" to "改定时任务「（这个任务）」", "did" to "什么时候：每 168 小时\n为什么先问：这一轮没有你的话作依据，先不建：提一个放在这儿，你点了我才做",
            "why" to "你点了我才做；先不给也行")
        val row = DiscoveryLogic.cardRow(staged)!!
        assertEquals("改定时任务" to listOf("每 168 小时"), DiscoveryLogic.itemLines(row))
        assertNull(DiscoveryLogic.sourceLine(row))
        assertEquals("1", row.id)
        assertEquals("confirm", row.action)
        assertEquals("", DiscoveryLogic.shownTopic("loop glp_0123456789ab"))
        assertEquals("", DiscoveryLogic.shownTopic("AGENTS.md agp_01234567…"))
        assertEquals("", DiscoveryLogic.source("Nothing happens until you tap; it's fine to say no"))
        assertEquals("核对 job_0123456789ab", DiscoveryLogic.shownTopic("核对 job_0123456789ab"))
    }

    @Test fun onlyPendingStagedScheduleChangesRelabelLegacyButtons() {
        val snapshot = jsonOf("action" to "confirm", "button_label" to "按这个建", "instruction" to "每周一次")
        fun old(vararg fields: Pair<String, Any?>) = card("p", "one_step", "confirm",
            "kind" to "staged_effect", "seen" to "改定时任务「周报」", "card_revision" to 1, "action_snapshot" to snapshot,
            "button" to jsonOf("action" to "confirm", "label" to "按这个建"), "dismiss" to jsonOf("label" to "先不建"), *fields)
        val text = mapOf(R.string.pd_apply_changes to "确认修改", R.string.pd_not_now to "暂不")
        fun row(vararg fields: Pair<String, Any?>) = DiscoveryLogic.cardRow(old(*fields), text::getValue)!!
        fun buttons(vararg fields: Pair<String, Any?>) = row(*fields).let { it.buttonLabel to it.dismiss }
        val changed = "确认修改" to "暂不"
        val original = "按这个建" to "先不建"
        assertEquals(changed, buttons())
        assertEquals(changed, buttons("kind" to null, "topic" to "muted: staged sip_1d3ac883de8d", "seen" to "调整定时任务"))
        assertEquals(original, buttons("kind" to null))
        assertEquals(original, buttons("seen" to "创建定时任务"))
        assertEquals(original, buttons("button" to jsonOf("action" to "go", "label" to "按这个建")))
        assertEquals("保存安排" to "先不建", buttons("button" to jsonOf("action" to "confirm", "label" to "保存安排")))
        assertEquals("确认修改" to "本周不改", buttons("dismiss" to jsonOf("label" to "本周不改")))
        assertEquals("确认修改" to "", buttons("dismiss" to null))
        for ((status, picked) in listOf("acted" to "按这个建", "declined" to "先不建")) {
            assertEquals(original, buttons("status" to status))
            assertEquals(picked, DiscoveryLogic.choice(old("status" to status), { it }, { it }))
        }
        val item = old()
        val display = DiscoveryLogic.cardRow(item, text::getValue)!!
        assertEquals(snapshot, item["action_snapshot"])
        for (primary in listOf(true, false)) {
            assertEquals(DiscoveryLogic.call(row("kind" to null), primary, "phone"), DiscoveryLogic.call(display, primary, "phone"))
        }
    }

    @Test fun internalKeysStayOutOfMutedLabelsAndSources() {
        val key = "muted:staged sip_1d3ac883de8d"
        assertEquals("", DiscoveryLogic.shownTopic(key))
        assertEquals("", DiscoveryLogic.source("来自：$key"))
        assertEquals("", DiscoveryLogic.shownTopic("contentless:com.example.chat"))
        assertEquals("", DiscoveryLogic.source("From: muted:contentless:com.example.chat"))
        assertEquals("From: Calendar · Today", DiscoveryLogic.source("From: Calendar · $key · Today"))
        assertEquals("来自：日历", DiscoveryLogic.source("来自：日历 · muted:loop glp_0123456789ab"))
        assertEquals("来自：订单 1234", DiscoveryLogic.source("来自：muted:订单 1234"))
        val muted = card("a", "one_step", "confirm", "status" to "declined", "muted" to true, "muted_kind" to key)
        assertEquals("已静音", DiscoveryLogic.mutedNote(muted, "已静音") { it })
    }

    @Test fun cardKeepsDistinctFactsAndLastStep() {
        val a = DiscoveryLogic.cardRow(card("1", "done", "open", "topic" to "季度表初稿"))!!
        assertEquals("季度表初稿" to listOf("S1", "D1"), DiscoveryLogic.itemLines(a))
        assertEquals("来自：微信", DiscoveryLogic.sourceLine(a))
        assertNull(DiscoveryLogic.sourceLine(a.copy(why = "来自：季度表初稿")))
        assertEquals("S2" to listOf("D2"), DiscoveryLogic.itemLines(DiscoveryLogic.cardRow(card("2", "one_step", "confirm"))!!))
        val ls = card("3", "one_step", "confirm", "kind" to "last_step", "topic" to "补导出", "seen" to "从 Claude Code 里发现", "did" to "做了什么：x\n最后一步是什么：y", "why" to "")
        assertEquals("补导出" to listOf("从 Claude Code 里发现", "做了什么：x\n最后一步是什么：y"), DiscoveryLogic.itemLines(DiscoveryLogic.cardRow(ls)!!))
        val cols = DiscoveryLogic.merge(listOf(ls, card("4", "one_step", "confirm")), emptyList(), emptySet(), L)
        assertEquals(listOf("card:4", "card:3").sorted(), cols.oneStep.map { it.key }.sorted())
    }
}
