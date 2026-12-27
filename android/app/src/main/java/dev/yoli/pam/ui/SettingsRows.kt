// 设置根页的行定义（Core 的 settings.rows）：有哪些行、分在哪一组、挂在哪个功能模块、是不是能移出主栏的功能。
// 行名和图标是界面固定文字和图形，留在 SettingsScreen 按 key 取；这里不认识的 key 端上不显示，Core 没给的行端上也不凭空加。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import kotlinx.serialization.json.JsonObject

data class SettingsRowDef(val key: String, val module: String?, val ownPage: Boolean)
data class SettingsSectionDef(val id: String, val rows: List<SettingsRowDef>)

object SettingsRows {
    /** 内置默认清单：settings.rows 从没拿到过（中继慢 / 超时 / 旧 Core）时设置根页也有完整的行，尤其「设备」（退出登录 / 换地址）永远进得去。
     *  必须和 core/src/pam/modules/settings_rows.toml 一致（SettingsRowsFallbackTest 锁住：行 key、分组、顺序、module、own_page 逐项相同，
     *  改一边不改另一边测试变红）。契约 1 的 5 组：main / models / preferences / security / about（旧版 8 组 assistant / background / sources
     *  / appearance 已并进这 5 组；own-machine 不写进根行，「用我自己的机器」从「设备」顶部「运行主机（Agent Computer）」卡片进）。 */
    val DEFAULT: List<SettingsSectionDef> = listOf(
        // 主功能：记忆是它自己的一整页（kind own_page，但不占主栏位置），技能、服务是设置自己的入口，
        // 产物 / 动态 / 目标 / 工作流是「能移出主栏」（own_page = true，功能已在主栏里时这一行不显示）
        SettingsSectionDef("main", listOf(row("memory"), row("skills", "skills"), row("artifacts", null, true), row("connectors", "connectors"), row("feed", "feed", true), row("goals", "goals", true), row("workflows", "workflows", true))),
        // 模型与设备：设备行永远在（退出登录 / 换地址的入口），兜底分区也是这一组
        SettingsSectionDef("models", listOf(row("model"), row("devices"), row("bots", "bots"), row("default-assistant", "default_assistant"))),
        // 提醒与偏好：外观与称呼（称呼并进 appearance）、主动、通知
        SettingsSectionDef("preferences", listOf(row("appearance"), row("proactive", "proactive"), row("notifications"))),
        // 数据与权限：数据源、权限（无限制模式在这一页里）、应用锁、备份与重置
        SettingsSectionDef("security", listOf(row("data-sources", "ingest"), row("permissions"), row("app-lock", "app_lock"), row("data-controls", "data_controls"))),
        SettingsSectionDef("about", listOf(row("report-issue", "data_controls"), row("about"))),
    )
    private fun row(key: String, module: String? = null, ownPage: Boolean = false) = SettingsRowDef(key, module, ownPage)

    const val DEVICES = "devices"
    /** 兜底分区（契约 1：「设备」行补回来时落在「模型与设备」组）：端上 effectiveRows 与 Web settingsRows.ts 逐字一致 */
    const val MODELS = "models"

    /** 5 组设置的显示名（契约 1：与 Web settingsRows.ts sectionTitle() 逐字一致；组名只在端上映射，Core 不下发）。
     *  契约 1 定死的字，不跟着 strings.xml 里相近但不相同的模块组名走（mg_models 是「模型与算力」、mg_security 是「安全与隐私」）。 */
    private val SECTION_TITLES = mapOf(
        "main" to R.string.set_section_main,
        "models" to R.string.set_section_models,
        "preferences" to R.string.set_section_preferences,
        "security" to R.string.set_section_security,
        "about" to R.string.set_section_about,
    )
    /** 设置根页分组的标题；端上不认识的分区（新 Core 加的）回 null，由界面按旧办法（模块组名）兜 */
    fun sectionTitle(id: String): Int? = SECTION_TITLES[id]

    /** 根页真正用的清单：拿到就用拿到的，没拿到用内置；「设备」行（退出登录 / 换地址入口）无论如何都在（Core 清单缺了就补回「模型与设备」组最前）。 */
    fun effective(remote: List<SettingsSectionDef>?): List<SettingsSectionDef> {
        val base = remote?.takeIf { it.any { s -> s.rows.isNotEmpty() } } ?: DEFAULT.map { section ->
            // Core 已合并称呼与回复偏好，Android 的离线入口仍分别打开两页。
            if (section.id == "preferences") section.copy(rows = listOf(row("naming")) + section.rows) else section
        }
        if (base.any { s -> s.rows.any { it.key == DEVICES } }) return base
        val devices = SettingsRowDef(DEVICES, null, false)
        return if (base.any { it.id == MODELS }) base.map { if (it.id == MODELS) it.copy(rows = listOf(devices) + it.rows) else it }
        else listOf(SettingsSectionDef(MODELS, listOf(devices))) + base
    }

    /** 缓存用：和 settings.rows 回答同形的 JSON，decode 走 parse */
    fun toJson(l: List<SettingsSectionDef>): kotlinx.serialization.json.JsonElement = kotlinx.serialization.json.buildJsonObject {
        put("sections", kotlinx.serialization.json.JsonArray(l.map { s -> kotlinx.serialization.json.buildJsonObject {
            put("id", kotlinx.serialization.json.JsonPrimitive(s.id))
            put("rows", kotlinx.serialization.json.JsonArray(s.rows.map { r -> kotlinx.serialization.json.buildJsonObject {
                put("key", kotlinx.serialization.json.JsonPrimitive(r.key))
                r.module?.let { put("module", kotlinx.serialization.json.JsonPrimitive(it)) }
                if (r.ownPage) put("own_page", kotlinx.serialization.json.JsonPrimitive(true))
            } }))
        } }))
    }
    val cache = dev.yoli.pam.ui.LoaderCache<List<SettingsSectionDef>>(dev.yoli.pam.net.ViewCache.SETTINGS_ROWS, ::toJson) { e -> (e as? JsonObject)?.let(::parse)?.takeIf { it.isNotEmpty() } }

    /** 内置清单里能移出主栏的功能行：第一屏（settings.rows 还没到）就要按它判断点哪一行该切 tab（B06-001） */
    val DEFAULT_OWN_PAGE: Set<String> = DEFAULT.flatMap { it.rows }.filter { it.ownPage }.map { it.key }.toSet()

    /** 最近一次拿到的「能移出主栏的功能」行 key（Core 标 own_page 的）；MainScaffold 用它判断点哪一行该切 tab。
     *  B06-001：初值就是内置清单的那几行——以前是 emptySet，首屏（中继慢 / 首启 / 冷启动）点「动态」「目标」「产物」只会进设置子页，
     *  要等一次 settings.rows 网络往返才切 tab；Core 回过清单就换成 Core 的，回的是空清单（一个 own_page 都没有）时不覆写，
     *  否则连接抖动一下这些入口又会退回「进子页」。 */
    @Volatile var ownPage: Set<String> = DEFAULT_OWN_PAGE
        private set

    /** settings.rows 的回答 → 分组（顺序即显示顺序）；顺手记下 own_page 的行 */
    fun parse(r: JsonObject): List<SettingsSectionDef> {
        val secs = r.objs("sections").mapNotNull { s ->
            val id = s.str("id")?.takeIf { it.isNotBlank() } ?: return@mapNotNull null
            SettingsSectionDef(id, s.objs("rows").mapNotNull { x ->
                x.str("key")?.takeIf { it.isNotBlank() }?.let { SettingsRowDef(it, x.str("module")?.takeIf(String::isNotBlank), x.bool("own_page") == true) }
            })
        }
        secs.flatMap { it.rows }.filter { it.ownPage }.map { it.key }.toSet().takeIf { it.isNotEmpty() }?.let { ownPage = it }
        return secs
    }
}
