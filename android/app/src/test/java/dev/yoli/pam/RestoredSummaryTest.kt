// 从备份恢复的完成页（T-091）和失败提示（T-089）：解析 data.import 回的 restored；按结果显示对应提示；新文案两个渠道都有。
package dev.yoli.pam

import dev.yoli.pam.net.RpcException
import dev.yoli.pam.ui.RestoredSummary
import dev.yoli.pam.ui.dataOpError
import dev.yoli.pam.ui.storageSummary
import dev.yoli.pam.ui.Txt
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

    @Test fun rolledBackUsesLocalizedCopy() {
        val fallback = R.string.dc_import_failed
        val e = RpcException("rolled_back", "OSError", shown = "x")
        assertEquals(R.string.dc_rolled_back, dataOpError(e, fallback))
        assertEquals(R.string.dc_unsupported, dataOpError(RpcException("unsupported_archive", shown = "x"), fallback))
        assertEquals(fallback, dataOpError(RpcException("busy", "内部原文", shown = "x"), fallback))
        assertEquals(fallback, dataOpError(IllegalStateException("x"), fallback))
    }

    @Test fun storageUsesAvailableMeasurementsOnly() {
        fun line(raw: String) = storageSummary(Json.parseToJsonElement(raw).jsonObject)
        assertEquals(Txt(R.string.dc_storage_fmt, listOf("0 B", "0 B")), line("""{"used":0,"free":0}"""))
        assertEquals(Txt(R.string.dc_storage_used_fmt, listOf("7 B")), line("""{"parts":[{"bytes":3},{"bytes":4}]}"""))
        assertEquals(Txt(R.string.dc_storage_free_fmt, listOf("8 B")), line("""{"parts":[{"bytes":3},{}],"free":8}"""))
        assertEquals(Txt(R.string.dc_storage_unavailable), line("""{"parts":[]}"""))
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
