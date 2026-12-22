package dev.yoli.pam.net

import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

/**
 * 目标列表分页取（goals.list）：首屏取第一页（view=lite、limit=50）先画，其余页在后台按 next_cursor 接着取到取完。
 * 目标页按项目分组、有父子关系、能拖动排序，只有前 50 个时分组和父子是不完整的，所以取完后才和以前一样完整。对应 web lib/goalPages.ts。
 */
object GoalPages {
    const val PAGE = 50

    /** 列表请求的参数：筛选条件（status / source）+ 轻量视图 + 每页条数 + 下一页的游标 */
    fun params(filter: Map<String, String> = emptyMap(), cursor: String? = null): JsonObject = buildJsonObject {
        filter.forEach { (k, v) -> put(k, v) }
        put("view", "lite")
        put("limit", PAGE)
        if (cursor != null) put("cursor", cursor)
    }

    /**
     * 取第一页，onFirst 收到整个响应（groups 取这一页的）；再按 next_cursor 一页页取完，每取到一页 onPage 收到「到目前为止的全部目标」。
     * 返回全部目标。request 就是 Core 的 request（测试里换成假的）。
     */
    suspend fun loadAll(
        request: suspend (String, JsonObject) -> JsonObject,
        filter: Map<String, String> = emptyMap(),
        onFirst: (JsonObject) -> Unit = {},
        onPage: (List<JsonObject>) -> Unit = {},
    ): List<JsonObject> {
        val first = request("goals.list", params(filter))
        onFirst(first)
        var all = first.objs("goals")
        var cursor = first.str("next_cursor")
        while (cursor != null) {
            val r = request("goals.list", params(filter, cursor))
            all = all + r.objs("goals")
            onPage(all)
            cursor = r.str("next_cursor")
        }
        return all
    }
}
