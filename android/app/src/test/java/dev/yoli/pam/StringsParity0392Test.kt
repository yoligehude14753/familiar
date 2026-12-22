// 0.3.9.2 通知 / 回填这批新加、改名的文案：cn（main/res）和 global（global/res）两边都有，占位符一致，非空。
// 单测工作目录是 android/app（Gradle 默认），直接读源码里的 XML。
package dev.yoli.pam

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class StringsParity0392Test {
    private val keys = listOf(
        "ch_conn", "ch_msg", "ch_proactive", "ch_reminder",
        "reminder_title", "fgs_running", "nps_miui_notif_lock", "pg_why_miui_notif_lock", "ch_approval_desc", "ch_reminder_desc", "ch_msg_desc", "ch_proactive_desc", "ch_task_results_desc",
        "ch_node_desc", "ch_conn_desc", "jump_latest_new",
        "ds_photos", "ds_photos_desc", "nps_miui_notif_sms", "pg_why_miui_extras",
    )

    private fun load(dir: String): Map<String, String> {
        val root = File(dir).takeIf { it.isDirectory } ?: File("app/$dir")
        val re = Regex("""<string name="([^"]+)"[^>]*>(.*?)</string>""", RegexOption.DOT_MATCHES_ALL)
        return root.listFiles { f -> f.name.startsWith("strings") && f.name.endsWith(".xml") }.orEmpty()
            .flatMap { f -> re.findAll(f.readText()).map { it.groupValues[1] to it.groupValues[2] }.toList() }.toMap()
    }

    private fun placeholders(s: String) = Regex("""%\d+\$[sd]""").findAll(s).map { it.value }.sorted().toList()

    @Test fun newKeysExistInBothChannelsWithSamePlaceholders() {
        val cn = load("src/main/res/values")
        val global = load("src/global/res/values")
        assertTrue("没读到 main/res 的 strings", cn.isNotEmpty())
        for (k in keys) {
            val a = cn[k]; val b = global[k]
            assertTrue("cn 缺 $k", !a.isNullOrBlank())
            assertTrue("global 缺 $k", !b.isNullOrBlank())
            assertEquals("占位符不一致：$k", placeholders(a!!), placeholders(b!!))
        }
    }
}
