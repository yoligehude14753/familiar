// 画像这批界面（第一分钟、数据源、记忆页的推断 / 变化 / 按句）的文案：cn（main/res）和 global（global/res）两边这几个文件的名字集合一致、占位符一致、非空。
// 单测工作目录是 android/app（Gradle 默认），直接读源码里的 XML（同 StringsParity0392Test）。
package dev.yoli.pam

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class StringsParityPortraitTest {
    private val files = listOf("strings_data_sources.xml", "strings_memory_page.xml", "strings_naming.xml")

    private fun load(dir: String, name: String): Map<String, String> {
        val f = File(dir, name).takeIf { it.isFile } ?: File("app/$dir", name)
        val re = Regex("""<string name="([^"]+)"[^>]*>(.*?)</string>""", RegexOption.DOT_MATCHES_ALL)
        return re.findAll(f.readText()).associate { it.groupValues[1] to it.groupValues[2] }
    }

    private fun placeholders(s: String) = Regex("""%\d+\$[sd]""").findAll(s).map { it.value }.sorted().toList()

    @Test fun sameNamesAndPlaceholdersInBothChannels() {
        for (name in files) {
            val cn = load("src/main/res/values", name)
            val global = load("src/global/res/values", name)
            assertTrue("没读到 $name", cn.isNotEmpty())
            assertEquals("两个渠道的名字不一致：$name", cn.keys.sorted(), global.keys.sorted())
            for ((k, a) in cn) {
                val b = global.getValue(k)
                assertTrue("空文案：$name / $k", a.isNotBlank() && b.isNotBlank())
                assertEquals("占位符不一致：$name / $k", placeholders(a), placeholders(b))
            }
        }
    }
}
