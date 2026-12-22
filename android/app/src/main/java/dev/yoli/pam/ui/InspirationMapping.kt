package dev.yoli.pam.ui

import dev.yoli.pam.net.inspirationAction
import dev.yoli.pam.net.inspirationAdded
import dev.yoli.pam.net.inspirationEnabled
import dev.yoli.pam.proto.arr
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import dev.yoli.pam.R
import dev.yoli.pam.tr
import kotlinx.serialization.json.JsonObject

/** 灵感库卡片 / 详情要用的字段（Core inspiration.list / get 的 entry；intro、description、media.icon 由 Core 给）。 */
data class InspirationCard(
    val id: String,
    val name: String,
    /** 卡片一句话（Core 已回落 summary） */
    val intro: String,
    /** 详情正文（Core 已回落 summary） */
    val description: String,
    /** market_category 原值（中文），筛选用；显示文字另按语言翻 */
    val category: String,
    val tags: List<String>,
    val iconUrl: String?,
    val posterUrl: String?,
    val gifUrl: String?,
    /** media_label = 示意：历史示意录屏，展示时标「示意」 */
    val illustrative: Boolean,
    /** 有公开演示录屏：显示「看演示」 */
    val canShow: Boolean,
    /** Core 说这条能运行（设置里的「运行演示」开关开着且包带示例材料）：再经就绪检查才显示「运行演示」 */
    val canRun: Boolean,
    val added: Boolean,
    val enabled: Boolean,
    /** 需要准备什么：一条一行 */
    val prerequisites: List<String>,
    /** 加过、后来从目录下架：标「已下架」，照常能用、能停用、能移除（DEC-29） */
    val delisted: Boolean = false,
    /** 装好后本地技能文件改过：标「已修改」，不随目录升级（T-145） */
    val modified: Boolean = false,
) {
    /** 卡片和详情上的状态标；没有就 null */
    val mark: String? get() = if (delisted) tr(R.string.insp_delisted) else if (modified) tr(R.string.insp_modified) else null
}

/** 只接受 Core 改写过的本灵感资产路径或包内相对路径；绝对 URL、上跳、别的灵感的路径一律不加载。 */
internal fun inspirationAssetUrl(id: String, asset: String): String? {
    if (asset.startsWith("/v1/inspiration/assets/$id/") && !asset.contains("..")) return asset
    if (asset.startsWith("/") || asset.contains("..") || asset.contains("://")) return null
    return "/v1/inspiration/assets/$id/$asset"
}

/** entry → 卡片；base 是 Core 的 http 根（无尾斜杠），null 时不出媒体 URL。prerequisites 优先用 get 结果顶层那份。 */
internal fun JsonObject.toInspirationCard(base: String?, prerequisites: List<JsonObject> = objs("prerequisites")): InspirationCard {
    val id = str("id").orEmpty()
    val summary = str("summary").orEmpty()
    val media = obj("media")
    fun asset(key: String) = media?.str(key)?.takeIf { it.isNotBlank() }?.let { inspirationAssetUrl(id, it) }?.let { path -> base?.let { it + path } }
    val gif = asset("gif")
    return InspirationCard(
        id = id, name = str("name")?.takeIf { it.isNotBlank() && it != id } ?: tr(R.string.insp_title),
        intro = str("intro")?.takeIf { it.isNotBlank() } ?: summary,
        description = str("description")?.takeIf { it.isNotBlank() } ?: summary,
        category = str("market_category").orEmpty(),
        tags = arr("tags").map { it.toString().trim('"') },
        iconUrl = asset("icon"), posterUrl = asset("poster"), gifUrl = gif,
        illustrative = str("media_label") == "示意",
        canShow = inspirationAction("show_demo") && gif != null,
        canRun = inspirationAction("run_demo"),
        added = inspirationAdded(), enabled = inspirationEnabled(),
        prerequisites = prerequisites.mapNotNull { p -> p.str("description")?.takeIf { it.isNotBlank() } },
        delisted = bool("delisted") == true, modified = obj("adoption")?.bool("modified") == true,
    )
}

internal fun JsonObject.toInspirationDetail(id: String): InspirationDetailData {
    val entry = obj("entry") ?: JsonObject(emptyMap())
    val fixture = obj("fixture")
    val media = obj("media")
    val sources = buildList {
        entry.objs("source").forEach { source ->
            add(listOfNotNull(source.str("url"), source.str("license")?.let { tr(R.string.insp_license_fmt, it) }).joinToString(" · "))
        }
        fixture?.objs("files")?.forEach { file ->
            add(listOfNotNull(file.str("path"), file.str("source"), file.str("license")?.let { tr(R.string.insp_license_fmt, it) }).joinToString(" · "))
        }
        media?.let {
            it.str("recorded_at")?.takeIf(String::isNotBlank)?.let { date -> add(tr(R.string.insp_recorded_fmt, date)) }
        }
    }.filter { it.isNotBlank() }
    val limits = fixture?.arr("restrictions")?.map { it.toString().trim('"') }.orEmpty()
    return InspirationDetailData(
        id = id, name = entry.str("name")?.takeIf { it.isNotBlank() && it != id } ?: tr(R.string.insp_title), summary = entry.str("summary").orEmpty(),
        category = entry.str("market_category").orEmpty(),
        inputs = fixture?.objs("files")?.mapNotNull { it.str("path") }.orEmpty() + listOfNotNull(fixture?.str("prompt")),
        outputs = fixture?.arr("expected")?.map { it.toString().trim('"') }.orEmpty(),
        prerequisites = objs("prerequisites").mapNotNull { p ->
            val description = p.str("description")?.takeIf(String::isNotBlank) ?: return@mapNotNull null
            tr(if (p.bool("required") == true) R.string.insp_required_fmt else R.string.insp_optional_fmt, description)
        },
        sources = sources, limitations = limits,
        added = entry.inspirationAdded(), enabled = entry.inspirationEnabled(), mediaUrl = null,
        canRun = entry.inspirationAction("run_demo"),
    )
}
