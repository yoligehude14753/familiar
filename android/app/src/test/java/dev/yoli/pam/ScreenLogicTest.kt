// 页面纯逻辑：目标树根、运行耗时与状态、产物搜索、点子轴分、曝光判定（可见比例 + 停留时长 + 去重）、Markdown 分块。
package dev.yoli.pam

import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.str
import dev.yoli.pam.ui.Md
import dev.yoli.pam.ui.MdBlock
import dev.yoli.pam.ui.ScreenLogic
import dev.yoli.pam.ui.SeenTracker
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ScreenLogicTest {
    @Test fun feedPromptChangesOnlySubmitsEditedNonBlank() {
        assertEquals(emptyList<Pair<String, String>>(), ScreenLogic.feedPromptChanges(emptyList(), mapOf("default" to "  ")))
        assertEquals(listOf("default" to "AI agents"), ScreenLogic.feedPromptChanges(emptyList(), mapOf("default" to " AI agents ")))
        val current = listOf(jsonOf("name" to "default", "prompt" to "old"), jsonOf("name" to "work", "prompt" to "w"))
        assertEquals(listOf("default" to "new"), ScreenLogic.feedPromptChanges(current, mapOf("default" to "new", "work" to "w")))
        assertEquals(emptyList<Pair<String, String>>(), ScreenLogic.feedPromptChanges(current, mapOf("work" to "")))
        assertEquals(emptyList<Pair<String, String>>(), ScreenLogic.feedPromptChanges(current, emptyMap()))
    }

    @Test fun goalRootsExcludeChildren() {
        val gs = listOf(
            jsonOf("goal_id" to "g1", "children" to listOf("g2")),
            jsonOf("goal_id" to "g2", "children" to listOf<String>()),
            jsonOf("goal_id" to "g3"),
        )
        assertEquals(listOf("g1", "g3"), ScreenLogic.goalRoots(gs).map { it.str("goal_id") })
    }

    @Test fun runDurationAndStatus() {
        assertEquals(4200L, ScreenLogic.runDurationMs(jsonOf("started_at" to 1000, "finished_at" to 5200)))
        assertNull(ScreenLogic.runDurationMs(jsonOf("started_at" to 1000, "finished_at" to null)))
        assertTrue(ScreenLogic.runFinished("failed"))
        assertTrue(!ScreenLogic.runFinished("running"))
        assertEquals(dev.yoli.pam.R.string.trig_manual, ScreenLogic.triggerRes("manual"))
        assertEquals("cron", ScreenLogic.triggerLabel("cron"))
    }

    @Test fun artifactFilterMatchesAllTerms() {
        val list = listOf(
            jsonOf("title" to "Claude Duet 核验笔记", "kind" to "markdown", "type" to "doc", "preview" to "两家来源"),
            jsonOf("title" to "周报", "kind" to "html", "type" to "slides", "name" to "weekly.html", "preview" to "本周进展"),
        )
        val label = { k: String -> if (k == "slides") "幻灯片" else "文档" }
        assertEquals(2, ScreenLogic.filterArtifacts(list, "  ").size)
        assertEquals("周报", ScreenLogic.filterArtifacts(list, "幻灯片", label = label).single().str("title"))
        assertTrue(ScreenLogic.filterArtifacts(list, "markdown", label = label).isEmpty())  // 不搜 kind 原值
        assertEquals("周报", ScreenLogic.filterArtifacts(list, "weekly").single().str("title"))
        assertEquals(1, ScreenLogic.filterArtifacts(list, "duet 来源").size)
        assertTrue(ScreenLogic.filterArtifacts(list, "duet 进展").isEmpty())
        assertEquals("Claude Duet 核验笔记", ScreenLogic.filterArtifacts(list, "", type = "doc").single().str("title"))
        assertEquals("file", ScreenLogic.artifactType(jsonOf("type" to "zip")))
    }

    @Test fun channelLocaleFollowsPackage() {
        assertEquals(java.util.Locale.US, ScreenLogic.channelLocale("en"))
        assertEquals(java.util.Locale.SIMPLIFIED_CHINESE, ScreenLogic.channelLocale("zh"))
    }

    @Test fun artifactTimeTodayYesterday() {
        val now = java.time.LocalDateTime.of(2026, 10, 30, 15, 0).atZone(java.time.ZoneId.systemDefault()).toInstant().toEpochMilli()
        val h = 3600_000L
        assertEquals("13:10", ScreenLogic.artifactTime(now - h - 50 * 60_000L, now))
        assertEquals("昨天 13:00", ScreenLogic.artifactTime(now - 26 * h, now, yesterday = { "昨天 $it" }))
        assertEquals("", ScreenLogic.artifactTime(0, now))
    }


    @Test fun seenNeedsFractionAndDwellAndReportsOnce() {
        assertEquals(0.5f, SeenTracker.fraction(-50, 100, 0, 1000), 0.001f)
        assertEquals(0f, SeenTracker.fraction(1200, 100, 0, 1000), 0.001f)
        val t = SeenTracker(0.6f, 800)
        t.update(mapOf("a" to 1f, "b" to 0.3f), 0)
        t.update(mapOf("a" to 1f, "b" to 0.3f), 500)
        assertTrue(t.drain().first.isEmpty())             // 停留不够
        t.update(mapOf("a" to 1f, "b" to 1f), 900)
        val (ids, dwell) = t.drain()
        assertEquals(listOf("a"), ids)                    // b 刚到 60%，计时从 900 开始
        assertEquals(900L, dwell)
        t.update(mapOf("a" to 1f, "b" to 1f), 2000)
        assertEquals(listOf("b"), t.drain().first)        // a 不重复上报
        // 离开视口会重置计时；Core 已标 seen 的跳过
        val t2 = SeenTracker(0.6f, 800)
        t2.update(mapOf("c" to 1f), 0); t2.update(mapOf("c" to 0f), 500); t2.update(mapOf("c" to 1f), 600); t2.update(mapOf("c" to 1f), 1000)
        assertTrue(t2.drain().first.isEmpty())
        t2.update(mapOf("d" to 1f), 0, already = setOf("d")); t2.update(mapOf("d" to 1f), 5000, already = setOf("d"))
        assertTrue(t2.drain().first.isEmpty())
    }

    @Test fun markdownBlocks() {
        val b = Md.blocks("# 标题\n\n- 一\n- 二\n\n> 引用\n\n```\ncode\n```\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n正文 **粗** [[wgt_x]]")
        assertEquals(MdBlock.Heading(1, "标题"), b[0])
        assertEquals(2, b.count { it is MdBlock.Item })
        assertTrue(b.any { it is MdBlock.Quote })
        assertEquals(MdBlock.Code("code"), b.first { it is MdBlock.Code })
        assertEquals(listOf(listOf("a", "b"), listOf("1", "2")), (b.first { it is MdBlock.Table } as MdBlock.Table).rows)
        assertEquals(MdBlock.Para("正文 **粗**"), b.last())
        assertEquals("正文 粗", Md.plain("正文 **粗** [[wgt_x]]"))
    }
}
