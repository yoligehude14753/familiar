// 动态卡片（ui-look，用户 11-12）：卡上只放一句结论（Core 给的 summary）、候选编号「引用 [c12] 显示」不上卡、
// 类目用 Core 给的短类目、来源名用 Core 的 source_names、日期分组用 Core 的 days、有给用户看的那层才按结论 + 要点排详情；
// cn / global 两边 strings_feed_card.xml 键和占位符一致。规则与 web/test/feedCard.test.ts 同样例。单测工作目录是 android/app。
package dev.yoli.pam.ui.feed

import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.str
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class FeedCardLogicTest {
    @Test fun summaryShowsCoreTextWithoutCandidateIds() {
        assertEquals("标题 加粗 和 链接 引用 code", FeedCardLogic.plainText("## 标题\n- **加粗** 和 [链接](https://x.y)\n> 引用 `code`"))
        assertEquals("内存占用为 3.4MB，为单个二进制", FeedCardLogic.stripCites("引用 [c12] 显示内存占用为 3.4MB，引用 [c10, c9] 显示为单个二进制"))
        assertEquals("Core 算好的结论", FeedCardLogic.summary("Core 算好的结论"))
        assertEquals("内存占用为 3.4MB。", FeedCardLogic.summary("引用 [c12] 显示内存占用为 3.4MB。"))
        assertEquals("", FeedCardLogic.summary(null))
    }

    @Test fun tagsAreCoreTags() {
        assertEquals(listOf("AI 工具", "Engineering"), FeedCardLogic.tags(listOf("AI 工具", "Engineering")))
        assertEquals(emptyList<String>(), FeedCardLogic.tags(emptyList()))
        assertEquals(emptyList<String>(), FeedCardLogic.tags(null))
    }

    @Test fun cardLayerOnlyWhenCoreSaysSo() {
        assertTrue(FeedCardLogic.hasCardLayer("card"))
        assertFalse(FeedCardLogic.hasCardLayer("body"))
        assertFalse(FeedCardLogic.hasCardLayer(null))
    }

    @Test fun daysFollowCoreGrouping() {
        fun ed(id: String, day: String) = jsonOf("edition_id" to id, "day" to day, "units" to emptyList<Any>())
        val r = jsonOf("editions" to listOf(ed("a", "2026-11-10"), ed("b", "2026-11-12"), ed("c", "2026-11-10"), ed("d", "2026-11-11")),
            "days" to listOf(jsonOf("day" to "2026-11-12", "edition_ids" to listOf("b")), jsonOf("day" to "2026-11-11", "edition_ids" to listOf("d")), jsonOf("day" to "2026-11-10", "edition_ids" to listOf("a", "c"))))
        val g = FeedCardLogic.days(r)
        assertEquals(listOf("2026-11-12", "2026-11-11", "2026-11-10"), g.map { it.first })
        assertEquals(listOf("a", "c"), g[2].second.map { it.str("edition_id") })
    }

    @Test fun sourceNamesAreCoreSourceNames() {
        assertEquals(listOf("36kr.com", "你的记忆"), FeedCardLogic.sourceNames(jsonOf("source_names" to listOf("36kr.com", "你的记忆"))))
        assertEquals(emptyList<String>(), FeedCardLogic.sourceNames(jsonOf("title" to "x")))
    }

    @Test fun cnAndGlobalStringsMatch() {
        fun keys(path: String): Map<String, List<String>> = Regex("""<string name="([^"]+)">([^<]*)</string>""").findAll(File(path).readText())
            .associate { it.groupValues[1] to Regex("""%\d\$[sd]""").findAll(it.groupValues[2]).map { m -> m.value }.sorted().toList() }
        val cn = keys("src/main/res/values/strings_feed_card.xml")
        val en = keys("src/global/res/values/strings_feed_card.xml")
        assertEquals(cn.keys, en.keys)
        cn.forEach { (k, v) -> assertEquals(k, v, en[k]) }
    }
}
