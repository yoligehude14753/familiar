// 从备份恢复的完成页（T-091）和失败提示（T-089）：解析 data.import 回的 restored；rolled_back 用 Core 的原话；新文案两个渠道都有。
package dev.yoli.pam

import dev.yoli.pam.net.RpcException
import dev.yoli.pam.ui.RestoredSummary
import dev.yoli.pam.ui.dataOpErrorText
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class RestoredSummaryTest {
    @Test fun parsesAutoAndPaused() {
        val r = Json.parseToJsonElement(
            """{"auto":[{"kind":"task","id":"t1","title":"每天早上看天气","next_run_at":1}],"paused":[{"kind":"goal","id":"g1","title":"跟进报销"},{"kind":"task","id":"t2","title":""}],"approvals_voided":2}"""
        ).jsonObject
        val s = RestoredSummary.from(r)
        assertEquals(listOf("每天早上看天气"), s.auto)
        assertEquals(listOf("跟进报销"), s.paused)
        assertEquals(2, s.approvalsVoided)
        assertEquals(RestoredSummary(emptyList(), emptyList(), 0), RestoredSummary.from(null))
    }

    @Test fun rolledBackShowsCoreText() {
        val text = "刚才的恢复没有做完（OSError），数据已经回到恢复之前的样子。"
        assertEquals(text, dataOpErrorText(RpcException("rolled_back", text, shown = "x"), "失败", "不支持"))
        assertEquals("不支持", dataOpErrorText(RpcException("unsupported_archive", shown = "x"), "失败", "不支持"))
        assertEquals("失败", dataOpErrorText(RpcException("busy", "内部原文", shown = "x"), "失败", "不支持"))
        assertEquals("失败", dataOpErrorText(IllegalStateException("x"), "失败", "不支持"))
    }

    @Test fun newStringsInBothChannels() {
        val re = Regex("""<string name="(dc_restored_[a-z_]+)"[^>]*>(.*?)</string>""")
        fun load(dir: String) = (File(dir).takeIf { it.exists() } ?: File("app/$dir")).readText().let { t -> re.findAll(t).associate { it.groupValues[1] to it.groupValues[2] } }
        val cn = load("src/main/res/values/strings_data.xml")
        val global = load("src/global/res/values/strings_data.xml")
        assertTrue(cn.isNotEmpty())
        assertEquals(cn.keys, global.keys)
        assertTrue(cn.values.all { it.isNotBlank() } && global.values.all { it.isNotBlank() })
    }
}
