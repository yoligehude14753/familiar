// 多 Bot 与群聊的纯逻辑（ui/BotsLogic.kt）：群显示名、@ 解析与补全、收件人候选与重名直接选已有、建群参数、失败码、模块开关探测、解析。
package dev.yoli.pam

import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.ui.Bot
import dev.yoli.pam.ui.BotsLogic
import dev.yoli.pam.ui.GroupMember
import dev.yoli.pam.ui.Recipient
import dev.yoli.pam.ui.RecipientOption
import kotlinx.serialization.json.JsonArray
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class BotsLogicTest {
    private val bots = listOf(
        Bot("bot_main", "mili", isMain = true, sessionId = "main"),
        Bot("b1", "研究员", sessionId = "s1"),
        Bot("b2", "写手", sessionId = "s2"),
        Bot("b3", "旧的", archived = true),
    )
    private val members = listOf(GroupMember("b1", "研究员"), GroupMember("b2", "写手"), GroupMember("b4", "写手长"))

    @Test fun onlyMainBotWithoutACustomAvatarUsesMili() {
        val main = BotsLogic.parseBot(jsonOf("bot_id" to "bot_main"))
        assertTrue(main.isMain)
        assertEquals("mili", main.name)
        assertTrue(BotsLogic.useMiliAvatar(main.isMain, main.avatar))
        val custom = BotsLogic.parseBot(jsonOf("bot_id" to "b1", "name" to "mili"))
        assertFalse(BotsLogic.useMiliAvatar(custom.isMain, custom.avatar))
        val group = BotsLogic.parseGroup(jsonOf("members" to JsonArray(listOf(
            jsonOf("bot_id" to "bot_main", "name" to "阿栗", "avatar" to "🍂"),
        ))))
        val member = group.members.single()
        assertTrue(member.isMain)
        assertEquals("阿栗", member.name)
        assertFalse(BotsLogic.useMiliAvatar(member.isMain, member.avatar))
        assertFalse(BotsLogic.useMiliAvatar(true, "/v1/files/123"))
    }

    @Test fun displayNameJoinsMembers() {
        assertEquals("A、B 和 C", BotsLogic.displayName("", listOf("A", "B", "C")))
        assertEquals("A and B", BotsLogic.displayName(" ", listOf("A", "B"), "en"))
        assertEquals("A, B and C", BotsLogic.displayName("", listOf("A", "B", "C"), "en"))
        assertEquals("A", BotsLogic.displayName("", listOf("A")))
        assertEquals("小组", BotsLogic.displayName(" 小组 ", listOf("A", "B")))
    }

    @Test fun mentionQueryNeedsWordStart() {
        assertEquals(0 to "", BotsLogic.mentionQuery("@"))
        assertEquals(3 to "研", BotsLogic.mentionQuery("你好 @研"))
        assertNull(BotsLogic.mentionQuery("a@b"))
        assertNull(BotsLogic.mentionQuery("@研究员 你好"))
        assertNull(BotsLogic.mentionQuery("没有"))
    }

    @Test fun mentionMatchesAndApply() {
        assertEquals(listOf("写手", "写手长"), BotsLogic.mentionMatches(members, "写").map { it.name })
        assertEquals("嗨 @写手 ", BotsLogic.applyMention("嗨 @写", 2, 4, "写手"))
    }

    @Test fun mentionedLongestFirstAndBoundary() {
        assertEquals(listOf("b4"), BotsLogic.mentioned("@写手长 你来", members))
        assertEquals(listOf("b2", "b1").toSet(), BotsLogic.mentioned("@写手 和 @研究员", members).toSet())
        assertTrue(BotsLogic.mentioned("邮件 a@写手", members).isEmpty())
        assertTrue(BotsLogic.mentioned("没有提及", members).isEmpty())
    }

    @Test fun recipientOptionsOfferCreateOnlyForNewName() {
        val o = BotsLogic.recipientOptions(bots, emptyList(), "研")
        assertEquals(listOf("研究员"), o.filterIsInstance<RecipientOption.Existing>().map { it.bot.name })
        assertTrue(o.last() is RecipientOption.Create)
        // 重名（不分大小写）不给新建；已归档的不出现
        assertTrue(BotsLogic.recipientOptions(bots, emptyList(), "研究员").none { it is RecipientOption.Create })
        // 已归档的照 Grok 的 Hidden Bots 也列出来（标已归档、选中后先恢复），重名时不给新建
        val arch = BotsLogic.recipientOptions(bots, emptyList(), "旧")
        assertEquals(listOf("b3"), arch.filterIsInstance<RecipientOption.Existing>().map { it.bot.id })
        assertTrue(BotsLogic.recipientOptions(bots, emptyList(), "旧的").none { it is RecipientOption.Create })
        val picked = BotsLogic.pick(bots, emptyList(), "旧的")
        assertEquals(listOf(Recipient("旧的", "b3")), picked)
        assertEquals(listOf("b3"), BotsLogic.archivedPicked(bots, picked).map { it.id })
        assertEquals(BotsLogic.CreateError.Archived, BotsLogic.createError("bot_archived"))
        // 已选过的不再列
        assertTrue(BotsLogic.recipientOptions(bots, listOf(Recipient("研究员", "b1")), "研").none { it is RecipientOption.Existing })
    }

    @Test fun pickReusesExistingByName() {
        val p = BotsLogic.pick(bots, emptyList(), " 写手 ")
        assertEquals(listOf(Recipient("写手", "b2")), p)
        assertEquals(p, BotsLogic.pick(bots, p, "写手")) // 不重复加
        val n = BotsLogic.pick(bots, p, "新人")
        assertEquals(Recipient("新人"), n.last())
        assertEquals(p, BotsLogic.pick(bots, p, "  "))
        val (ids, news) = BotsLogic.createParams("", n)
        assertEquals(listOf("b2"), ids); assertEquals(listOf("新人"), news)
    }

    @Test fun createErrorKinds() {
        assertEquals(BotsLogic.CreateError.Failed, BotsLogic.createError("group_create_failed"))
        assertEquals(BotsLogic.CreateError.Rollback, BotsLogic.createError("group_rollback_failed"))
        assertEquals(BotsLogic.CreateError.Unsure, BotsLogic.createError("timeout"))
        assertEquals(BotsLogic.CreateError.Unsure, BotsLogic.createError("disconnected"))
    }

    @Test fun parseGroupFallsBackToMemberNames() {
        val g = BotsLogic.parseGroup(jsonOf("group_id" to "g1", "session_id" to "gs", "name" to "",
            "members" to JsonArray(listOf(jsonOf("bot_id" to "b1", "name" to "A"), jsonOf("bot_id" to "b2", "name" to "B"))),
            "typing" to listOf("b1"), "unread_count" to 2))
        assertEquals("A 和 B", g.displayName); assertEquals(listOf("b1"), g.typing); assertEquals(2, g.unread)
        val b = BotsLogic.parseBot(jsonOf("bot_id" to "b1", "name" to "A", "tools" to listOf("pam", "browser"), "is_main" to false, "model" to ""))
        assertEquals(listOf("pam", "browser"), b.tools); assertNull(b.model)
    }

    @Test fun avatarAndTools() {
        assertEquals("🤖", BotsLogic.avatarText("🤖", "x"))
        assertEquals("研", BotsLogic.avatarText("", "研究员"))
        assertEquals("A", BotsLogic.avatarText("https://x/y.png", "alice"))
        assertEquals(listOf("pam", "browser"), BotsLogic.parseTools("pam, browser，pam"))
    }

    @Test fun mentionCursorStaysAtInsertPoint() {
        val t = BotsLogic.applyMention("嗨 @写 后面还有", 2, 4, "写手")
        assertEquals("嗨 @写手  后面还有", t)
        assertEquals("嗨 @写手 ", t.substring(0, BotsLogic.mentionCursor(2, "写手")))
    }

    @Test fun backspaceOnEmptyRecipientInputRemovesLastChip() {
        val z = BotsLogic.CHIP_SENTINEL
        assertEquals("" to listOf("A"), BotsLogic.recipientInput("", listOf("A", "B"))) // 占位被删：删最后一个
        assertEquals("" to emptyList<String>(), BotsLogic.recipientInput("", emptyList<String>()))
        assertEquals("研" to listOf("A", "B"), BotsLogic.recipientInput(z + "研", listOf("A", "B")))
        assertEquals("" to listOf("A", "B"), BotsLogic.recipientInput(z, listOf("A", "B"))) // 删到只剩占位：不删 chip
        assertEquals("x" to listOf("A"), BotsLogic.recipientInput("x", listOf("A"))) // 光标跑到占位前输入：只去掉占位
    }

    @Test fun toolTogglesAndBotSub() {
        assertEquals(listOf("pam"), dev.yoli.pam.ui.BotsLogic.toggleTool(emptyList(), "pam"))
        assertEquals(listOf("browser"), dev.yoli.pam.ui.BotsLogic.toggleTool(listOf("pam", "browser"), "pam"))
        assertEquals(emptyList<String>(), dev.yoli.pam.ui.BotsLogic.toggleTool(listOf("pam"), ""))
        assertEquals("调研 · 查资料", dev.yoli.pam.ui.BotsLogic.botSub("调研", " 查资料 "))
        assertEquals("查资料", dev.yoli.pam.ui.BotsLogic.botSub("", "查资料"))
        assertNull(dev.yoli.pam.ui.BotsLogic.botSub("", ""))
        assertTrue(dev.yoli.pam.ui.BotsLogic.isImageAvatar("/v1/files/f_1") && !dev.yoli.pam.ui.BotsLogic.isImageAvatar("🦊"))
    }
}
