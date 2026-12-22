// 统一卡片外壳的「⋯」菜单（CardMenuLogic，docs/design/unified-card-shell.md）：解析 Core 的 menu、call 白名单、旧 Core 回退、待批审批卡没有删除项。纯函数，不碰界面。
package dev.yoli.pam.ui

import dev.yoli.pam.net.RpcException
import dev.yoli.pam.proto.jsonOf
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class CardMenuLogicTest {
    private fun menu(s: String) = CardMenuLogic.parse(Json.parseToJsonElement(s))
    private fun obj(s: String) = Json.parseToJsonElement(s) as JsonObject
    private val ft = CardMenuLogic.FallbackText("删除", "不再提醒", "删除这张卡片？", "只从聊天里删掉这张卡。", "删除这条消息？", "删除后无法恢复。")

    private val coreMenu = """[
      {"id":"mute","label":"不再提醒","done":true,"call":{"method":"proactive.mute","params":{"message_id":"m_1"}}},
      {"id":"delete","label":"删除","danger":true,"confirm":{"title":"删除这张卡片？","body":"只从聊天里删掉这张卡。"},
       "call":{"method":"messages.delete","params":{"message_id":"m_1","presentation_id":"wgt_1"}}}]"""

    // ---- 菜单项解析 ----
    @Test fun parsesEveryFieldCoreDeclares() {
        val items = menu(coreMenu)!!
        assertEquals(listOf("mute", "delete"), items.map { it.id })
        val mute = items[0]; val del = items[1]
        assertEquals("不再提醒", mute.label); assertTrue(mute.done); assertFalse(mute.danger); assertFalse(mute.hasConfirm)
        assertEquals("proactive.mute", mute.method); assertEquals("m_1", mute.params["message_id"].toString().trim('"'))
        assertTrue(del.danger); assertTrue(del.hasConfirm)
        assertEquals("删除这张卡片？", del.confirmTitle); assertEquals("只从聊天里删掉这张卡。", del.confirmBody)
        assertEquals("messages.delete", del.method)
        assertFalse(del.deletesWholeMessage) // 带 presentation_id = 只删这张卡
    }

    @Test fun deletingAWholeMessageIsRecognised() {
        val i = menu("""[{"id":"delete","label":"删除","call":{"method":"messages.delete","params":{"message_id":"m_9"}}}]""")!![0]
        assertTrue(i.deletesWholeMessage)
    }

    @Test fun missingOrMalformedMenuMeansOldCore() {
        assertNull(CardMenuLogic.parse(null))
        assertNull(menu("\"nope\""))
        assertNull(menu("{}"))
    }

    @Test fun emptyArrayIsADeclarationNotAbsence() {
        assertEquals(emptyList<CardMenuItem>(), menu("[]"))
    }

    @Test fun reservedAndUnknownIdsAreNotDrawn() {
        val items = menu("""[
          {"id":"copy","label":"复制","call":{"method":"messages.delete","params":{}}},
          {"id":"details","label":"详情","call":{"method":"messages.delete","params":{}}},
          {"id":"rename","label":"改名","call":{"method":"messages.delete","params":{}}},
          {"id":"delete","label":"删除","call":{"method":"messages.delete","params":{"message_id":"m"}}}]""")!!
        assertEquals(listOf("delete"), items.map { it.id }) // copy / details 预留，端上还没有实现，不画
    }

    @Test fun itemsWithoutLabelOrCallAreDropped() {
        val items = menu("""[
          {"id":"delete","label":"  ","call":{"method":"messages.delete","params":{}}},
          {"id":"delete","label":"删除"},
          {"id":"delete","call":{"method":"messages.delete","params":{}}},
          "garbage", 7]""")!!
        assertTrue(items.isEmpty())
    }

    // ---- call 白名单 ----
    @Test fun callMethodsOutsideTheAllowListAreDropped() {
        val bad = listOf("sessions.delete", "settings.update", "approvals.decide", "exec.run", "proactive.card.dismiss_all", "")
        for (m in bad) {
            val items = menu("""[{"id":"delete","label":"删除","call":{"method":"$m","params":{}}}]""")!!
            assertTrue("$m 不该通过白名单", items.isEmpty())
        }
    }

    @Test fun allowListIsExactlyTheExistingMethods() {
        assertEquals(setOf("approvals.delete", "proactive.card.act", "proactive.mute", "messages.delete"), CardMenuLogic.CALLS)
        for (m in CardMenuLogic.CALLS) {
            val items = menu("""[{"id":"mute","label":"x","call":{"method":"$m","params":{}}}]""")!!
            assertEquals(m, items.single().method)
        }
    }

    @Test fun constructedItemsAreCheckedAgainBeforeSending() {
        assertFalse(CardMenuLogic.allowed(CardMenuItem("delete", "x", "sessions.delete", jsonOf())))
        assertFalse(CardMenuLogic.allowed(CardMenuItem("copy", "x", "messages.delete", jsonOf())))
        assertTrue(CardMenuLogic.allowed(CardMenuItem("delete", "x", "messages.delete", jsonOf())))
        // resolve 对 fallback 给出的项也过一遍
        val r = CardMenuLogic.resolve(null) { listOf(CardMenuItem("delete", "x", "sessions.delete", jsonOf())) }
        assertTrue(r.isEmpty())
    }

    // ---- 旧 Core 回退 ----
    @Test fun declaredMenuWinsAndFallbackIsNotConsulted() {
        var consulted = false
        val items = CardMenuLogic.resolve(menu(coreMenu)) { consulted = true; emptyList() }
        assertFalse("有 menu 时不看回退规则", consulted); assertEquals(2, items.size)
        // 空数组也是声明：以 Core 为准，不回退（例如待批审批卡 Core 就是不给删除）
        consulted = false
        assertTrue(CardMenuLogic.resolve(menu("[]")) { consulted = true; listOf(CardMenuItem("delete", "x", "messages.delete", jsonOf())) }.isEmpty())
        assertFalse(consulted)
    }

    @Test fun oldCoreFallsBackToTheExistingRules() {
        var consulted = false
        val items = CardMenuLogic.resolve(null) { consulted = true; CardMenuLogic.fallbackCard("m_1", "wgt_1", true, "不再提醒", false, ft) }
        assertTrue(consulted)
        assertEquals(listOf("mute", "delete"), items.map { it.id })
        assertEquals("proactive.mute", items[0].method); assertEquals("messages.delete", items[1].method)
        assertEquals("wgt_1", items[1].params["presentation_id"].toString().trim('"'))
        assertTrue(items[1].hasConfirm)
    }

    @Test fun oldCoreCardFallbackFollowsCanDeleteAndMuteLabel() {
        assertTrue(CardMenuLogic.fallbackCard("m", "p", false, null, false, ft).isEmpty()) // 选项卡：不能删、没有 mute
        assertEquals(listOf("delete"), CardMenuLogic.fallbackCard("m", "p", true, null, false, ft).map { it.id })
        assertTrue(CardMenuLogic.fallbackCard("m", "p", false, "不再提醒", true, ft).single().done)
    }

    @Test fun oldCoreListItemMuteBecomesAMenuItem() {
        val i = CardMenuLogic.fallbackItem("pci_1", "不再提醒").single()
        assertEquals("mute", i.id); assertEquals("proactive.card.act", i.method)
        assertEquals("mute", i.params["action"].toString().trim('"')); assertEquals("pci_1", i.params["item_id"].toString().trim('"'))
        assertTrue(CardMenuLogic.fallbackItem("pci_1", null).isEmpty())
    }

    // ---- 待批的审批卡没有删除项 ----
    @Test fun pendingApprovalHasNoDeleteItem() {
        assertTrue(CardMenuLogic.fallbackApproval("apr_1", "pending", ft).isEmpty())
        for (st in listOf("approved", "denied", "timed_out", "expired")) {
            val i = CardMenuLogic.fallbackApproval("apr_1", st, ft).single()
            assertEquals("approvals.delete", i.method); assertEquals("apr_1", i.params["approval_id"].toString().trim('"'))
        }
    }

    @Test fun approvalMenuComesFromCore() {
        val pending = approvalOf(obj("""{"approval_id":"a1","status":"pending","card":{"kind":"payment"},"menu":[]}"""))!!
        assertEquals(emptyList<CardMenuItem>(), pending.menu) // Core 声明了没有项：待批卡没有「删除」
        assertTrue(CardMenuLogic.resolve(pending.menu) { CardMenuLogic.fallbackApproval(pending.id, "approved", ft) }.isEmpty())
        val done = approvalOf(obj("""{"approval_id":"a2","status":"approved","card":{"kind":"payment"},
          "menu":[{"id":"delete","label":"删除","danger":true,"confirm":{"title":"t","body":"b"},"call":{"method":"approvals.delete","params":{"approval_id":"a2"}}}]}"""))!!
        assertEquals("approvals.delete", done.menu!!.single().method)
        val old = approvalOf(obj("""{"approval_id":"a3","status":"pending","card":{"kind":"payment"}}"""))!!
        assertNull(old.menu) // 老 Core 没有 menu 字段
    }

    // ---- 其它卡的 menu 解析 ----
    @Test fun presentationKeepsMenuAcrossUpdatesWithoutOne() {
        val p = ChatLogic.parsePresentation(obj("""{"presentation_id":"w1","kind":"proactive_card","data":{},"menu":$coreMenu}"""), "x")
        assertEquals(2, p.menu!!.size)
        val upd = Presentation("w1", "proactive_card", jsonOf("items" to kotlinx.serialization.json.JsonArray(emptyList())), jsonOf("a" to "b"))
        val host = ChatMsg("m1", "assistant", "", presentations = listOf(p))
        val out = ChatLogic.applyPresentation(listOf(host), "m1", upd, update = true)
        assertEquals("update 不带 menu 时留着原来的", 2, out[0].presentations[0].menu!!.size)
        assertNull(ChatLogic.parsePresentation(obj("""{"presentation_id":"w2","kind":"option","data":{}}"""), "x").menu)
    }

    @Test fun phoneCardAndDiscoveryRowCarryTheMenu() {
        val phone = PhoneCards.parse(obj("""{"run_id":"r1","state":"done","menu":[{"id":"delete","label":"删除","call":{"method":"messages.delete","params":{"message_id":"m"}}}]}"""))!!
        assertTrue(phone.menu!!.single().deletesWholeMessage)
        val later = PhoneCards.parse(obj("""{"run_id":"r1","state":"done"}"""))!!
        assertEquals(1, PhoneCards.merge(phone, later).menu!!.size) // 之后的刷新没带 menu 不丢
        val row = DiscoveryLogic.fromCard(obj("""{"item_id":"pci_1","exit":"suggest","status":"new","button":{"label":"去办","action":"go"},
          "menu":[{"id":"mute","label":"不再提醒","call":{"method":"proactive.card.act","params":{"item_id":"pci_1","action":"mute"}}}]}"""))!!
        assertEquals("mute", row.menu!!.single().id)
        assertNull(DiscoveryLogic.fromCard(obj("""{"item_id":"pci_2","exit":"suggest","status":"new","button":{"label":"去办","action":"go"}}"""))!!.menu)
    }

    // ---- 失败处理 ----
    @Test fun notFoundOnDeleteMeansGoneLocallyToo() {
        val del = CardMenuItem("delete", "删除", "messages.delete", jsonOf())
        assertTrue(CardMenuLogic.goneOnNotFound(del, "not_found"))
        assertFalse(CardMenuLogic.goneOnNotFound(del, "streaming"))
        assertFalse(CardMenuLogic.goneOnNotFound(CardMenuItem("mute", "x", "proactive.mute", jsonOf()), "not_found"))
    }

    @Test fun menuSendDoesNotResendOtherErrors() {
        var calls = 0
        try { kotlinx.coroutines.runBlocking { CardMenuLogic.send { calls++; throw RpcException("busy", remote = true) } } } catch (_: RpcException) {}
        assertEquals(1, calls); assertNotNull(CardMenuLogic.errorRes("messages.delete", "busy"))
    }
}
