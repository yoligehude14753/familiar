// 设置行从共享契约解析；验证 5 组、模块归属、tab 与覆盖页的路由（契约 1，D7）。
package dev.yoli.pam

import dev.yoli.pam.ui.Overlay
import dev.yoli.pam.ui.parent
import dev.yoli.pam.ui.settingsOverlay
import dev.yoli.pam.ui.SettingsRows
import java.io.File
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class SettingsRowsTest {
    private val root: File = generateSequence(File("").absoluteFile) { it.parentFile }.first { File(it, "proto/fixtures/structured_lists/settings_rows.json").exists() }
    // 同一份 Core 的 settings.rows 回答（proto/fixtures/structured_lists/settings_rows.json，Core 测试保证它和登记文件一致）：
    // 只用来验「Core 的回答解析得出来」，契约形状一律拿内置清单比（见 contract）
    private val fixture = SettingsRows.parse(Json.parseToJsonElement(File(root, "proto/fixtures/structured_lists/settings_rows.json").readText()).jsonObject)
    private val fixtureKeys = fixture.flatMap { it.rows }.map { it.key }

    /** 契约 1 的那份清单：内置 DEFAULT 逐项等于 core/src/pam/modules/settings_rows.toml（SettingsRowsFallbackTest 锁住），
     *  所以这里按 Android 离线清单跑分组 / 行 / 路由断言——生成物 settings_rows.json 由 WP-7 收口时统一重生成，端上验收不该被它卡住。 */
    private val secs = SettingsRows.parse(SettingsRows.toJson(SettingsRows.effective(null)).jsonObject)
    private val rowKeys = secs.flatMap { it.rows }.map { it.key }

    @Test fun droppedPlaceholdersNotInRows() {
        assertTrue("没解析到设置行", "model" in fixtureKeys && "about" in fixtureKeys)
        assertFalse("cloud-host" in fixtureKeys)
        assertFalse("voice-avatar" in fixtureKeys)
    }

    @Test fun rootHasTheFiveContractSections() {
        // 契约 1：main / models / preferences / security / about（旧 assistant / background / sources / appearance 已并进这 5 组）
        assertEquals(listOf("main", "models", "preferences", "security", "about"), secs.map { it.id })
        assertEquals("行重复", rowKeys.size, rowKeys.toSet().size)
        assertTrue("proactive" in rowKeys && "appearance" in rowKeys && "default-assistant" in rowKeys && "permissions" in rowKeys)
    }

    @Test fun sectionTitlesAreTheFiveContractNames() {
        // 契约 1：组名只在端上映射（与 Web settingsRows.ts sectionTitle() 逐字一致），Core 不下发
        assertEquals(
            listOf(R.string.set_section_main, R.string.set_section_models, R.string.set_section_preferences, R.string.set_section_security, R.string.set_section_about),
            listOf("main", "models", "preferences", "security", "about").map { SettingsRows.sectionTitle(it) },
        )
        assertNull("旧组名不该还有标题", SettingsRows.sectionTitle("assistant"))
    }

    @Test fun rowsFollowContractOneByOne() {
        // 契约 1 的完整行清单（顺序即显示顺序）
        assertEquals(listOf("memory", "skills", "artifacts", "connectors", "feed", "goals", "workflows"), secs.first { it.id == "main" }.rows.map { it.key })
        assertEquals(listOf("model", "devices", "bots", "default-assistant"), secs.first { it.id == "models" }.rows.map { it.key })
        assertEquals(listOf("naming", "appearance", "proactive", "notifications"), secs.first { it.id == "preferences" }.rows.map { it.key })
        assertEquals(listOf("data-sources", "permissions", "app-lock", "data-controls"), secs.first { it.id == "security" }.rows.map { it.key })
        assertEquals(listOf("report-issue", "about"), secs.first { it.id == "about" }.rows.map { it.key })
    }

    @Test fun deletedRowsAreGone() {
        // D7：主栏与功能（admin）、日记（diaries）、密码（vault）三行删掉；「用我自己的机器」不再占根行（收进设备页运行主机卡片）
        for (k in listOf("admin", "diaries", "vault", "own-machine")) assertFalse(k, k in rowKeys)
        assertNull(dev.yoli.pam.ui.settingsTab("admin"))
        assertNull(dev.yoli.pam.ui.settingsTab("diaries"))
    }

    @Test fun rowModulesComeFromCore() {
        assertTrue("没解析到设置行", rowKeys.isNotEmpty())
        val rows = secs.flatMap { it.rows }
        assertEquals("ingest", rows.first { it.key == "data-sources" }.module)
        assertEquals("app_lock", rows.first { it.key == "app-lock" }.module)
        assertEquals("data_controls", rows.first { it.key == "report-issue" }.module)
        assertEquals("bots", rows.first { it.key == "bots" }.module)
    }

    @Test fun featureDetailRoutes() {
        val feature = settingsOverlay("feature:trash")
        assertEquals(Overlay.SettingsPage("feature:trash"), feature)
        // 功能详情从「管理」整页（已删）退回，仍按层级回设置；admin 这个 key 进 SettingsPage 后自己回设置根页（DROPPED_KEYS）
        assertEquals(Overlay.SettingsPage("admin"), feature.parent())
        assertEquals(Overlay.SettingsPage("admin"), settingsOverlay("experiments").parent())
        assertEquals(Overlay.Settings, settingsOverlay("about").parent())
    }

    @Test fun offBarFeaturesHaveRowsAndNavigateToTheirDestination() {
        val main = secs.first { it.id == "main" }.rows.map { it.key }
        for (k in listOf("memory", "skills", "feed", "goals", "artifacts", "workflows")) assertTrue(k, k in main)
        // 能移出主栏的（Core 标 own_page = true）：产物、动态、目标、工作流；记忆是它自己的一整页、不占主栏位置，技能 / 服务是设置自己的入口
        assertEquals(setOf("artifacts", "feed", "goals", "workflows"), dev.yoli.pam.ui.BAR_ROWS)
        // 点了直达：动态、目标、产物切 tab，工作流开覆盖页；记忆是覆盖页（opensPage）不切 tab
        assertEquals(dev.yoli.pam.ui.Tab.Feed, dev.yoli.pam.ui.settingsTab("feed"))
        assertEquals(dev.yoli.pam.ui.Tab.Goals, dev.yoli.pam.ui.settingsTab("goals"))
        assertEquals(dev.yoli.pam.ui.Tab.Artifacts, dev.yoli.pam.ui.settingsTab("artifacts"))
        assertEquals(null, dev.yoli.pam.ui.settingsTab("workflows"))
        assertEquals(null, dev.yoli.pam.ui.settingsTab("memory"))
        assertEquals(Overlay.Workflows(from = Overlay.Settings), settingsOverlay("workflows"))
        assertEquals(Overlay.Settings, settingsOverlay("workflows").parent())
    }
}
