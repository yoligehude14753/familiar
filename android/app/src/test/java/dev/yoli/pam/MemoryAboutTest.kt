// 记忆页「关于你」：memory.list 的 about 字段解析（Core mem/about_you.py），及 cn / global 两份文案 key 一致。
package dev.yoli.pam

import dev.yoli.pam.ui.MemAbout
import dev.yoli.pam.ui.parseAbout
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class MemoryAboutTest {
    private fun obj(s: String) = Json.parseToJsonElement(s).jsonObject
    private fun file(rel: String) = listOf("", "app/", "android/app/").map { File(it + rel) }.first { it.exists() }.readText()

    @Test fun parsesAiTextTimeAndAuto() {
        assertEquals(MemAbout("你在北京做后端开发。", 1790000000000L, true), parseAbout(obj("""{"text":"你在北京做后端开发。","updated_at":1790000000000,"auto":true,"sentences":[]}""")))
    }

    @Test fun clearedMeansAutoOffAndEmpty() {
        assertEquals(MemAbout("", null, false), parseAbout(obj("""{"text":"","updated_at":null,"auto":false,"sentences":[]}""")))
    }

    @Test fun oldCoreWithoutAboutFallsBackToEmptyAutoOn() {
        assertEquals(MemAbout("", null, true), parseAbout(null))
    }

    @Test fun aboutStringsExistInBothChannels() {
        val key = Regex("""name="(mem_about_[a-z_]+)"""")
        val cn = key.findAll(file("src/main/res/values/strings_memory.xml")).map { it.groupValues[1] }.toSet()
        val global = key.findAll(file("src/global/res/values/strings_memory.xml")).map { it.groupValues[1] }.toSet()
        assertTrue(cn.size >= 10)
        assertEquals(cn, global)
    }
}
