package dev.yoli.pam

import dev.yoli.pam.ui.SettingsRowDef
import dev.yoli.pam.ui.SettingsRows
import dev.yoli.pam.ui.SettingsSectionDef
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

/** 设置根页不能完全靠一次网络请求：内置清单必须和 Core 的 settings_rows.toml 一致，「设备」永远在，
 *  而且第一屏（settings.rows 还没到）就要知道哪几行能切 tab（B06-001） */
class SettingsRowsFallbackTest {
    private fun toml(): String {
        var d: File? = File("").absoluteFile
        while (d != null && !File(d, "core/src/pam/modules/settings_rows.toml").exists()) d = d.parentFile
        return File(requireNotNull(d) { "找不到仓库根" }, "core/src/pam/modules/settings_rows.toml").readText()
    }

    private fun parseToml(t: String): List<SettingsSectionDef> {
        val out = mutableListOf<SettingsSectionDef>()
        var id: String? = null
        for (raw in t.lines()) {
            val line = raw.trim()
            if (line.startsWith("#")) continue
            if (line == "[[section]]") { id = null; continue }
            if (line == "[[subpage]]") { id = null; continue }
            Regex("""^id = "([^"]+)"""").find(line)?.let { id = it.groupValues[1]; out += SettingsSectionDef(it.groupValues[1], emptyList()); return@let }
            if (id != null && line.startsWith("{ key")) {
                val key = Regex("""key = "([^"]+)"""").find(line)!!.groupValues[1]
                val mod = Regex("""module = "([^"]+)"""").find(line)?.groupValues?.get(1)
                val own = Regex("""own_page = true""").containsMatchIn(line)
                out[out.lastIndex] = out.last().let { it.copy(rows = it.rows + SettingsRowDef(key, mod, own)) }
            }
        }
        return out
    }

    @Test fun builtInMatchesCoreToml() {
        assertEquals(parseToml(toml()), SettingsRows.DEFAULT)
    }

    @Test fun neverReceivedFallsBackToBuiltInWithDevices() {
        for (remote in listOf(null, emptyList(), listOf(SettingsSectionDef("main", emptyList())))) {
            val keys = SettingsRows.effective(remote).flatMap { it.rows }.map { it.key }
            assertTrue("devices" in keys && "about" in keys && "model" in keys)
        }
    }

    @Test fun devicesAlwaysPresentEvenIfCoreOmitsIt() {
        // 兜底分区是 models（契约 1）：Core 的清单里没有「设备」时补进「模型与设备」组最前，不是另起「助理」组
        val remote = listOf(SettingsSectionDef("main", listOf(SettingsRowDef("memory", null, true))))
        val eff = SettingsRows.effective(remote)
        val models = eff.first { it.id == "models" }
        assertEquals(SettingsRows.DEVICES, models.rows.first().key)
        assertTrue(eff.flatMap { it.rows }.any { it.key == "memory" })
    }

    @Test fun firstScreenKnowsWhichRowsSwitchTabAndEmptyReplyDoesNotWipe() {
        // B06-001：内置清单里 own_page 的那几行就地当初值，第一屏点「动态」「目标」「产物」就能切 tab，不必等一次网络往返
        assertEquals(setOf("artifacts", "feed", "goals", "workflows"), SettingsRows.DEFAULT_OWN_PAGE)
        SettingsRows.parse(buildJsonObject {
            put("sections", buildJsonArray { add(buildJsonObject {
                put("id", "main")
                put("rows", buildJsonArray { add(buildJsonObject { put("key", "feed"); put("own_page", true) }) })
            }) })
        })
        assertEquals(setOf("feed"), SettingsRows.ownPage)
        // Core 回了一份没有任何 own_page 的清单：不覆写成空（否则连接抖一下这些入口又退回「进子页」）
        SettingsRows.parse(buildJsonObject {
            put("sections", buildJsonArray { add(buildJsonObject {
                put("id", "main")
                put("rows", buildJsonArray { add(buildJsonObject { put("key", "about") }) })
            }) })
        })
        assertEquals(setOf("feed"), SettingsRows.ownPage)
    }

    @Test fun cacheRoundTrips() {
        val back = SettingsRows.cache.decode(SettingsRows.cache.encode(SettingsRows.DEFAULT))
        assertEquals(SettingsRows.DEFAULT, back)
    }
}
