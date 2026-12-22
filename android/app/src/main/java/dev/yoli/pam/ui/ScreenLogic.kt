// 点子 / 目标 / 产物页的纯逻辑（单元测试覆盖）：目标树根节点、运行状态与耗时、产物搜索过滤、点子分数归一化。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.tr

import dev.yoli.pam.proto.arr
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.str
import dev.yoli.pam.proto.text
import kotlinx.serialization.json.JsonObject

object ScreenLogic {
    fun feedPromptChanges(current: List<JsonObject>, drafts: Map<String, String>): List<Pair<String, String>> =
        if (current.isEmpty()) listOfNotNull(drafts["default"]?.trim()?.takeIf { it.isNotEmpty() }?.let { "default" to it })
        else current.mapNotNull { p ->
            val name = p.str("name") ?: return@mapNotNull null
            val text = drafts[name]?.trim() ?: return@mapNotNull null
            if (text.isEmpty() || text == p.str("prompt")) null else name to text
        }

    /** 目标树的根：不是任何其他目标 children 的那些（goals.list 可能把子目标也平铺返回）。 */
    fun goalRoots(goals: List<JsonObject>): List<JsonObject> {
        val childIds = goals.flatMap { g -> g.arr("children").map { it.text() } }.toSet()
        return goals.filter { it.str("goal_id") !in childIds }
    }

    /** 运行是否结束（统一词的终态：succeeded/failed/cancelled，无事可做是 succeeded + reason_code）。 */
    fun runFinished(status: String?) = status in setOf("succeeded", "failed", "cancelled")

    fun runStatusLabel(s: String?) = when (s) {
        "running" -> tr(R.string.running); "succeeded" -> tr(R.string.succeeded); "failed" -> tr(R.string.failed); "cancelled" -> tr(R.string.cancelled); else -> s ?: ""
    }

    /** 触发方式的文案资源；不认识返回 null。 */
    fun triggerRes(t: String?): Int? = when (t) {
        "scheduled" -> R.string.trig_scheduled; "retry" -> R.string.retry; "manual" -> R.string.trig_manual; else -> null
    }

    fun triggerLabel(t: String?) = triggerRes(t)?.let { tr(it) } ?: t ?: ""

    /** 运行耗时（毫秒）；任一端缺失返回 null。 */
    fun runDurationMs(run: JsonObject): Long? {
        val a = run.long("started_at") ?: return null
        val b = run.long("finished_at") ?: return null
        return (b - a).takeIf { it >= 0 }
    }

    /** 产物 8 类（Core artifacts.list 的 type）；不认识的归 file */
    val ARTIFACT_TYPES = listOf("doc", "slides", "sheet", "web", "code", "image", "pdf", "audio", "video", "archive", "file")  // audio / video / archive：media-file-packages MF-02
    fun artifactType(a: JsonObject): String = a.str("type")?.takeIf { it in ARTIFACT_TYPES } ?: "file"

    /** 产物页过滤（artifacts-list C1/C2）：type 为 null 时不筛类型；空格分词、全部命中、忽略大小写；
     *  搜标题、类型标签（label 给出当前渠道的标签）、文件名、内容开头，不搜 kind 原值。 */
    fun filterArtifacts(list: List<JsonObject>, query: String, type: String? = null, label: (String) -> String = { it }): List<JsonObject> {
        val terms = query.trim().lowercase().split(Regex("\\s+")).filter { it.isNotEmpty() }
        return list.filter { a ->
            val k = artifactType(a)
            if (type != null && k != type) return@filter false
            if (terms.isEmpty()) return@filter true
            val hay = listOfNotNull(a.str("title"), label(k), if (k == "pdf") "pdf" else null, a.str("name"), a.str("preview")).joinToString(" ").lowercase()
            terms.all { it in hay }
        }
    }

    /** 渠道包的语言（R.string.lang_code：cn 包 zh，global 包 en）对应的 Locale；日期跟包走，不跟手机系统语言 */
    fun channelLocale(lang: String): java.util.Locale = if (lang == "en") java.util.Locale.US else java.util.Locale.SIMPLIFIED_CHINESE

    /** 产物时间（artifacts-list B5）：今天 HH:mm、昨天 HH:mm、今年 M月d日、更早 yyyy年M月d日（按传入 locale 的骨架格式，调用方传渠道包语言） */
    fun artifactTime(ms: Long, now: Long = System.currentTimeMillis(), yesterday: (String) -> String = { it }, locale: java.util.Locale = java.util.Locale.getDefault()): String {
        if (ms <= 0) return ""
        val zone = java.time.ZoneId.systemDefault()
        val d = java.time.Instant.ofEpochMilli(ms).atZone(zone)
        val today = java.time.Instant.ofEpochMilli(now).atZone(zone).toLocalDate()
        val hm = d.format(java.time.format.DateTimeFormatter.ofPattern("HH:mm", locale))
        val day = d.toLocalDate()
        fun skel(p: String) = d.format(java.time.format.DateTimeFormatter.ofPattern(android.text.format.DateFormat.getBestDateTimePattern(locale, p), locale))
        return when {
            day == today -> hm
            day == today.minusDays(1) -> yesterday(hm)
            day.year == today.year -> runCatching { skel("MMMd") }.getOrDefault("${day.monthValue}/${day.dayOfMonth}")
            else -> runCatching { skel("yMMMd") }.getOrDefault("${day.year}/${day.monthValue}/${day.dayOfMonth}")
        }
    }

}
