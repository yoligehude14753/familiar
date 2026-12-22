// 通知渠道分级与迁移（N1/N2）、结果类通知的版式（N4）：都是 Notifier.companion 里的纯逻辑。
package dev.yoli.pam.service

import android.app.Notification
import android.app.NotificationManager
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class NotifierLayoutTest {
    private fun imp(id: String) = Notifier.CHANNELS.first { it.id == id }.importance

    @Test fun channelImportanceByWhatItInterrupts() {
        assertEquals(NotificationManager.IMPORTANCE_HIGH, imp(Notifier.CH_APPROVAL))
        assertEquals(NotificationManager.IMPORTANCE_HIGH, imp(Notifier.CH_REMINDER))
        assertEquals(NotificationManager.IMPORTANCE_DEFAULT, imp(Notifier.CH_MSG))
        assertTrue(imp(Notifier.CH_PROACTIVE) <= NotificationManager.IMPORTANCE_DEFAULT)
        assertEquals(NotificationManager.IMPORTANCE_MIN, imp(Notifier.CH_CONN))
    }

    @Test fun lockScreenShowsRemindersInFullOthersPrivateConnectionHidden() {
        // bugs-0.3.9.1 N6：到点提醒锁屏上直接显示内容；其他只露「Familiar 有新消息」；常驻连接通知锁屏不显示
        val vis = Notifier.CHANNELS.associate { it.id to it.lockscreen }
        assertEquals(Notification.VISIBILITY_PUBLIC, vis[Notifier.CH_REMINDER])
        assertEquals(Notification.VISIBILITY_SECRET, vis[Notifier.CH_CONN])
        assertEquals(Notification.VISIBILITY_PRIVATE, vis[Notifier.CH_MSG])
        assertEquals(Notification.VISIBILITY_PRIVATE, vis[Notifier.CH_APPROVAL])
    }

    @Test fun reminderKindWinsOverSource() {
        // N8：「提醒我…」的一次性任务 source=task 也走到点提醒渠道，不再显示成「定时任务结果」
        assertEquals(Notifier.Kind.Reminder, Notifier.Kind.of("task", "reminder"))
        assertEquals(Notifier.CH_REMINDER, Notifier.Kind.of("task", "reminder").channel)
        assertEquals(Notifier.Kind.Task, Notifier.Kind.of("task"))
        assertEquals(Notifier.Kind.Other, Notifier.Kind.of("reply"))
        assertEquals(Notifier.Kind.Proactive, Notifier.Kind.of("proactive", null))
        assertEquals(Notifier.Kind.values().size, Notifier.Kind.values().map { it.id }.toSet().size)
    }

    @Test fun everyChannelHasDescriptionAndUniqueId() {
        assertEquals(Notifier.CHANNELS.size, Notifier.CHANNELS.map { it.id }.toSet().size)
        assertTrue(Notifier.CHANNELS.all { it.desc != 0 && it.name != 0 })
    }

    @Test fun legacyChannelsMoveToNewIds() {
        val ids = Notifier.CHANNELS.map { it.id }.toSet()
        for ((old, new) in Notifier.LEGACY) {
            assertFalse("旧 id $old 不能再建", old in ids)
            assertTrue("$old → $new 要在新表里", new in ids)
        }
        assertEquals(setOf("conn", "conn_v2", "messages", "messages_v2", "proactive", "proactive_v2", "task_results", "task_results_v2",
            "approvals", "reminders", "node"), Notifier.LEGACY.keys)
    }

    @Test fun everyChannelIsNewAndBadgeFreeIdsNeverReused() {
        // 旧渠道建时开着桌面角标，改不掉，所以每个渠道都换了新 id；新 id 不能和任何旧 id 或退役 id 重名
        val ids = Notifier.CHANNELS.map { it.id }.toSet()
        assertTrue(ids.none { it in Notifier.LEGACY.keys || it in Notifier.RETIRED })
        // 「新版本准备好了」是退役旧升级渠道之后新开的，没有可以继承打扰程度的前身
        assertEquals(ids, Notifier.LEGACY.values.toSet() + Notifier.CH_UPDATE)
        assertTrue("feed" in Notifier.RETIRED && "app_update" in Notifier.RETIRED && "app_update_v2" in Notifier.RETIRED)
    }

    @Test fun blockedLegacyStaysBlocked() {
        assertEquals(NotificationManager.IMPORTANCE_NONE, Notifier.migratedImportance(NotificationManager.IMPORTANCE_NONE, NotificationManager.IMPORTANCE_DEFAULT))
        assertEquals(NotificationManager.IMPORTANCE_DEFAULT, Notifier.migratedImportance(NotificationManager.IMPORTANCE_HIGH, NotificationManager.IMPORTANCE_DEFAULT))
        assertEquals(NotificationManager.IMPORTANCE_MIN, Notifier.migratedImportance(null, NotificationManager.IMPORTANCE_MIN))
    }

    private fun familiar(text: String, title: String? = null, ts: Long = 1) = Notifier.Line(text, ts, Notifier.Who.Familiar, title = title)

    @Test fun singleResultUsesItsOwnTitleAndBigText() {
        val l = Notifier.resultLayout(listOf(familiar("三家报价都整理好了。", "装修报价对比")), "装修", "Familiar")
        assertEquals("装修报价对比", l.title)
        assertEquals("三家报价都整理好了。", l.text)
        assertNull(l.lines)
    }

    @Test fun singleResultWithoutTitleFallsBackToThreadThenAssistant() {
        assertEquals("装修", Notifier.resultLayout(listOf(familiar("好了。")), "装修", "Familiar").title)
        assertEquals("Familiar", Notifier.resultLayout(listOf(familiar("好了。")), null, "Familiar").title)
    }

    @Test fun severalResultsListEachOnItsOwnLine() {
        val lines = listOf(familiar("找到 3 家。", "报价", 1), familiar("草稿写好了。", "邮件草稿", 2), familiar("提醒已设。", null, 3))
        val l = Notifier.resultLayout(lines, "装修", "Familiar")
        assertEquals("装修", l.title)
        assertEquals("提醒已设。", l.text) // 折叠态：最新一条
        assertEquals(listOf("报价：找到 3 家。", "邮件草稿：草稿写好了。", "提醒已设。"), l.lines)
    }

    @Test fun myReplyIsPrefixed() {
        val lines = listOf(familiar("要我发出去吗？", "邮件草稿", 1), Notifier.Line("发吧", 2, Notifier.Who.Me))
        val l = Notifier.resultLayout(lines, null, "Familiar", me = "你")
        assertEquals("邮件草稿：要我发出去吗？", l.text) // 折叠态仍是 Familiar 最新一条
        assertEquals(listOf("邮件草稿：要我发出去吗？", "你：发吧"), l.lines)
    }
}
