// 全部文案：cn（main/res）里每一条要翻译的 string / plurals / string-array，在 global（global/res）里都有、非空、占位符一致；global 里也没有 cn 已经删掉的。
// global 渠道缺一条，Android 就回退显示中文，所以按全量查，不按批次列名字。
// 单测工作目录是 android/app（Gradle 默认），直接读源码里的 XML（同 StringsParity0392Test）。
package dev.yoli.pam

import org.junit.Assert.assertEquals
import org.junit.Test
import java.io.File

class StringsParityAllTest {
    private data class Item(val kind: String, val body: String)

    /** 英文按语序重排了参数的日期格式：两边占位符本来就不同 */
    private val reordered = setOf("date_md", "date_ymd")

    private fun load(dir: String): Map<String, Item> {
        val root = File(dir).takeIf { it.isDirectory } ?: File("app/$dir")
        val re = Regex("""<(string|plurals|string-array)\s+name="([^"]+)"([^>]*)>(.*?)</\1>""", RegexOption.DOT_MATCHES_ALL)
        return root.listFiles { f -> f.name.startsWith("strings") && f.name.endsWith(".xml") }.orEmpty()
            .flatMap { f -> re.findAll(f.readText()).filter { "translatable=\"false\"" !in it.groupValues[3] }
                .map { it.groupValues[2] to Item(it.groupValues[1], it.groupValues[4]) }.toList() }
            .toMap()
    }

    private fun placeholders(s: String) = Regex("""%(\d+\$)?[sdf]""").findAll(s).map { it.value }.sorted().toList()

    private val cn = load("src/main/res/values")
    private val global = load("src/global/res/values")

    @Test fun everyCnStringHasEnglish() {
        assertEquals("global 缺英文（英文版会显示中文）", emptyList<String>(), (cn.keys - global.keys).sorted())
    }

    @Test fun noEnglishLeftWithoutCn() {
        assertEquals("global 有、cn 已经没有", emptyList<String>(), (global.keys - cn.keys).sorted())
    }

    @Test fun englishIsNotBlankAndPlaceholdersMatch() {
        val blank = global.filter { (_, v) -> v.kind == "string" && v.body.isBlank() }.keys.sorted()
        assertEquals("英文是空的", emptyList<String>(), blank)
        val mismatch = cn.filter { (k, v) -> v.kind == "string" && k !in reordered && global[k]?.let { placeholders(it.body) != placeholders(v.body) } == true }.keys.sorted()
        assertEquals("占位符不一致", emptyList<String>(), mismatch)
    }
}
