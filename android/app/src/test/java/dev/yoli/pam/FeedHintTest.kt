// 动态卡黄色提醒框（FeedScreen.kt feedHint）：verify_hint 只是「无 / 没有 / 暂无 / N/A / none / -」这类占位词时不显示（0.3.8 B1），真提醒原样保留。
package dev.yoli.pam

import dev.yoli.pam.ui.feedHint
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class FeedHintTest {
    @Test fun placeholdersAreHidden() {
        for (v in listOf(null, "", "  ", "无", "无。", "（无）", "「无」", "没有", "暂无", "暂无。", "并无", "无需核验", "N/A", "n/a", "NA", "none", "None.", "(none)",
            "null", "Nothing", "-", "—", "--", "/", " 无 \n")) assertNull("should hide: [$v]", feedHint(v))
    }

    @Test fun realHintsAreKept() {
        for (v in listOf("需核实 MFlow 的具体技术细节与论文出处", "无法确认发布日期", "没有官方公告，价格待核实", "None of the benchmarks were reproduced", "- 数字来自二手转述"))
            assertEquals(v, feedHint("  $v "))
    }
}
