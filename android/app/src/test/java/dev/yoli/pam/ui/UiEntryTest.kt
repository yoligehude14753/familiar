// ui-entry（T-320 / T-109 / T-111 / T-524 / T-325）的纯逻辑单测：功能开关分组（11-12 改 B 方案）与实验组、管理页隐藏子功能；cn / global 两边 strings_ui_entry.xml 键一致、占位符一致。
// 单测工作目录是 android/app（Gradle 默认），直接读源码里的 XML。
package dev.yoli.pam.ui

import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.JsonArray
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class UiEntryTest {
    private fun mod(id: String, group: String?, default: Boolean, enabled: Boolean = default, requires: List<String> = emptyList()) = id to JsonObject(buildMap {
        put("enabled", JsonPrimitive(enabled)); put("core", JsonPrimitive(false)); put("name", JsonPrimitive(id)); put("summary", JsonPrimitive(""))
        put("default", JsonPrimitive(default)); put("requires", JsonArray(requires.map(::JsonPrimitive)))
        if (group != null) { put("group", JsonPrimitive(group)); put("experimental", JsonPrimitive(group == "experiment")) }
    })

    @Test fun modulesSplitIntoPurposeGroupsAndExperiments() {
        val m = Modules.parse(JsonObject(mapOf(
            mod("skills", "main", true), mod("ingest", "sources", true), mod("proactive", "background", true), mod("diaries", "experiment", false), mod("browser", "assistant", true),
        )))!!
        val (groups, exp) = ModuleGroups.split(m.switchable)
        assertEquals(listOf("main" to listOf("skills"), "assistant" to listOf("browser"), "background" to listOf("proactive"), "sources" to listOf("ingest")), groups.map { (g, r) -> g to r.map { it.id } })
        assertEquals(listOf("diaries"), exp.map { it.id })
        assertEquals(listOf("main", "assistant", "background", "sources", "models", "security", "appearance"), ModuleGroups.ORDER)
    }

    /** r2 S21-F1 / Lean hidden_off_seen_on：Core 下发 hidden 最小条目后，端上判它关着（ShellGrants 据此不给日历 / 通讯录写权限），管理页不列 */
    @Test fun hiddenMinimalEntryIsOffAndNotListed() {
        val hidden = "accounts" to JsonObject(mapOf("enabled" to JsonPrimitive(false), "hidden" to JsonPrimitive(true), "core" to JsonPrimitive(false), "name" to JsonPrimitive("邮件和日历")))
        val m = Modules.parse(JsonObject(mapOf(hidden, mod("feed", "main", true))))!!
        assertEquals(false, m.isOn("accounts"))
        assertEquals(true, m.isOff("accounts"))
        assertTrue(m.switchable.none { it.id == "accounts" })
        val (groups, exp) = ModuleGroups.adminRows(m)
        assertTrue(groups.flatMap { it.second }.none { it.id == "accounts" } && exp.none { it.id == "accounts" })
    }

    @Test fun oldCoreWithoutGroupFallsBack() {
        assertEquals("experiment", ModuleGroups.groupOf(null, null, false))
        assertEquals("appearance", ModuleGroups.groupOf(null, null, true))
        assertEquals("appearance", ModuleGroups.groupOf("weird", null, true))
        assertEquals("experiment", ModuleGroups.groupOf("goals", true, true))
        assertEquals("sources", ModuleGroups.groupOf("data", false, true))
        assertEquals("assistant", ModuleGroups.groupOf("act", false, true))
    }

    /** 高敏手机模块（sensitive）默认关，但留在用途组里：实验入口只在开发者模式出现，进了实验组普通用户就找不到开关 */
    @Test fun sensitiveDefaultOffModulesStayInTheirPurposeGroup() {
        fun sensitive(id: String, group: String?) = id to JsonObject(mod(id, group, false).second + ("sensitive" to JsonPrimitive(true)))
        val m = Modules.parse(JsonObject(mapOf(
            sensitive("phone_sms", "assistant"), sensitive("phone_health", "sources"), sensitive("phone_usage", null), mod("diaries", null, false),
        )))!!
        val (groups, exp) = ModuleGroups.split(m.switchable)
        assertEquals(listOf("assistant" to listOf("phone_sms"), "sources" to listOf("phone_health"), "appearance" to listOf("phone_usage")),
            groups.map { (g, r) -> g to r.map { it.id } })
        assertEquals(listOf("diaries"), exp.map { it.id })
        assertEquals(true, m.table["phone_sms"]?.sensitive)
        assertEquals(false, m.table["diaries"]?.sensitive)
        // Core 万一仍标了实验组，sensitive 也不进实验
        assertEquals("assistant", ModuleGroups.groupOf("assistant", true, false, sensitive = true))
        assertEquals("appearance", ModuleGroups.groupOf("experiment", true, false, sensitive = true))
    }

    @Test fun adminListHidesChildrenAndSearchAndAddsCoreDetailRows() {
        val core = "memory" to JsonObject(mapOf("enabled" to JsonPrimitive(true), "core" to JsonPrimitive(true), "name" to JsonPrimitive("记忆"), "summary" to JsonPrimitive("")))
        val m = Modules.parse(JsonObject(mapOf(core,
            mod("feed", "main", true), mod("feed_stream", "experiment", false), mod("relationships", "main", true), mod("search", "main", true),
            mod("soul", "appearance", true), mod("pupu_avatar", "experiment", false),
        )))!!
        val (groups, exp) = ModuleGroups.adminRows(m)
        assertEquals(listOf("main" to listOf("memory", "feed"), "appearance" to listOf("soul")), groups.map { (g, r) -> g to r.map { it.id } })
        assertTrue(exp.isEmpty())
        assertEquals(listOf("pupu_persona", "pupu_avatar"), ModuleGroups.childrenOf("soul"))
        val off = Modules.parse(JsonObject(mapOf(mod("search", "main", true, enabled = false))))!!
        assertEquals(listOf("search"), ModuleGroups.adminRows(off).first.flatMap { it.second }.map { it.id })
    }

    @Test fun openingAnExperimentAlsoListsOnlyItsOffDeps() {
        val m = Modules.parse(JsonObject(mapOf(
            mod("groups", "experiment", false, requires = listOf("bots", "session_comm")), mod("bots", "experiment", false), mod("session_comm", "experiment", false, enabled = true),
        )))!!
        assertEquals(listOf("bots"), ModuleGroups.offDeps(m, "groups"))
    }

    private fun load(dir: String): Map<String, String> {
        val f = (File(dir).takeIf { it.isDirectory } ?: File("app/$dir")).resolve("strings_ui_entry.xml")
        val re = Regex("""<string name="([^"]+)"[^>]*>(.*?)</string>""", RegexOption.DOT_MATCHES_ALL)
        return re.findAll(f.readText()).associate { it.groupValues[1] to it.groupValues[2] }
    }

    private fun placeholders(s: String) = Regex("""%\d+\$[sd]""").findAll(s).map { it.value }.sorted().toList()

    @Test fun stringsExistInBothChannelsWithSamePlaceholders() {
        val cn = load("src/main/res/values")
        val global = load("src/global/res/values")
        assertTrue(cn.isNotEmpty())
        assertEquals(cn.keys, global.keys)
        for ((k, v) in cn) {
            assertTrue("空文案 $k", v.isNotBlank() && !global[k].isNullOrBlank())
            assertEquals("占位符不一致：$k", placeholders(v), placeholders(global[k]!!))
        }
    }

    @Test fun moduleAskCardFollowsD11() {
        val exp = ModuleSwitchText.ask(ModuleAskInfo("workflows", "工作流", on = true, summary = "拆开做", experimental = true))
        assertEquals(dev.yoli.pam.R.string.ms_open_title_fmt, exp.title.res); assertEquals("拆开做", exp.lead.raw)
        assertTrue(exp.effect.blank); assertEquals(dev.yoli.pam.R.string.mg_ask_note, exp.note.res)
        assertEquals(dev.yoli.pam.R.string.mg_ask_scope_fmt, exp.scope.res)
        val deps = ModuleSwitchText.ask(ModuleAskInfo("groups", "群聊", on = true, experimental = true, also = listOf("多 Bot", "跨会话通信")))
        assertEquals(listOf("多 Bot、跨会话通信"), deps.effect.args); assertEquals(listOf("群聊", "多 Bot、跨会话通信"), deps.scope.args)
        val data = ModuleSwitchText.ask(ModuleAskInfo("ingest", "数据来源", on = false, also = listOf("读取其他 AI 助手的会话")))
        assertEquals(dev.yoli.pam.R.string.ms_also_off_fmt, data.lead.res); assertEquals(dev.yoli.pam.R.string.ms_ingest_scope, data.scope.res)
        val pro = ModuleSwitchText.ask(ModuleAskInfo("proactive", "主动消息", on = false, experimental = true))
        assertEquals(dev.yoli.pam.R.string.ms_proactive_scope, pro.scope.res); assertTrue(pro.note.blank)
        assertEquals(dev.yoli.pam.R.string.ms_keep_data, ModuleSwitchText.ask(ModuleAskInfo("search", "搜索", on = false)).scope.res)
    }

    @Test fun moduleSwitchDecidedAndResultLines() {
        val c = ModuleAskInfo("workflows", "工作流", on = true)
        assertEquals(dev.yoli.pam.R.string.ms_done_on_fmt, ModuleSwitchText.decided(c, "approved").res)
        assertEquals(dev.yoli.pam.R.string.ms_done_off_fmt, ModuleSwitchText.decided(c.copy(on = false), "approved").res)
        assertEquals(dev.yoli.pam.R.string.ms_unchanged, ModuleSwitchText.decided(c, "denied").res)
        assertEquals(dev.yoli.pam.R.string.ms_expired, ModuleSwitchText.decided(c, "timed_out").res)
        assertEquals(dev.yoli.pam.R.string.ms_result_off_fmt, ModuleSwitchText.result("搜索", false, emptyList(), undone = false, failed = false).res)
        assertEquals(dev.yoli.pam.R.string.ms_result_on_also_fmt, ModuleSwitchText.result("群聊", true, listOf("多 Bot"), undone = false, failed = false).res)
        assertEquals(dev.yoli.pam.R.string.ms_undone, ModuleSwitchText.result("群聊", true, emptyList(), undone = true, failed = false).res)
        assertEquals(dev.yoli.pam.R.string.ms_undo_failed, ModuleSwitchText.result("群聊", true, emptyList(), undone = true, failed = true).res)
        val info = ModuleAskInfo.of(JsonObject(mapOf("id" to JsonPrimitive("groups"), "name" to JsonPrimitive("群聊"), "on" to JsonPrimitive(true),
            "also" to JsonArray(listOf(JsonObject(mapOf("id" to JsonPrimitive("bots"), "name" to JsonPrimitive("多 Bot"))))))))
        assertEquals(listOf("多 Bot"), info.also); assertTrue(info.on)
    }

    private fun j(vararg p: Pair<String, Any?>): JsonObject = dev.yoli.pam.proto.jsonOf(*p)


}
