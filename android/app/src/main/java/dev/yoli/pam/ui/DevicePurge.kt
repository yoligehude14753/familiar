// 设备页「删除这台设备传来的数据」的纯函数（devices.purge_data 预览）：哪几类显示、顺序、确认时带的条数。同 web lib/devices.ts purgeRows / purgeExpect。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.str
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject

object DevicePurge {
    data class Cat(val key: String, val label: Int?, val count: Long, val samples: List<String>)

    val DELETE = listOf(
        "observations" to R.string.purge_observations, "raw_files" to R.string.purge_raw_files, "agent_ingest_files" to R.string.purge_sessions,
        "memory_items" to R.string.purge_memory_items, "history_projects" to R.string.purge_projects, "history_candidates" to R.string.purge_candidates,
        "goals" to R.string.purge_goals,
    )
    val KEEP = listOf(
        "memory_items_mixed" to R.string.purge_keep_mixed, "memory_items_merged" to R.string.purge_keep_merged,
        "memory_claims_listed" to R.string.purge_keep_claims, "goals_kept" to R.string.purge_keep_goals,
    )

    /** 预览里某一侧（delete / keep）条数不为 0 的类，按固定顺序；不认识的类（Core 新加的）排后面，label 为 null 时界面用原名 */
    fun rows(pv: JsonObject?, side: String): List<Cat> {
        val cats = pv?.obj(side) ?: return emptyList()
        val known = if (side == "delete") DELETE else KEEP
        val keys = known.map { it.first }.filter { it in cats } + cats.keys.filter { k -> known.none { it.first == k } }
        return keys.mapNotNull { k ->
            val c = cats.obj(k) ?: return@mapNotNull null
            val n = c.long("count") ?: 0L
            if (n <= 0) null else Cat(k, known.firstOrNull { it.first == k }?.second, n,
                (c["samples"] as? kotlinx.serialization.json.JsonArray)?.mapNotNull { (it as? JsonPrimitive)?.content } ?: emptyList())
        }
    }

    /** 确认时带上预览的每类条数（含 0）：预览之后数据变了 Core 回 changed 不删 */
    fun expect(pv: JsonObject): JsonObject = buildJsonObject {
        pv.obj("delete")?.forEach { (k, v) -> put(k, JsonPrimitive((v as? JsonObject)?.long("count") ?: 0L)) }
    }

    fun total(pv: JsonObject?): Long = pv?.long("total") ?: 0L
    fun node(pv: JsonObject?): String? = pv?.str("node_id")
}
