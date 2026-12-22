package dev.yoli.pam.net

import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import kotlinx.serialization.json.JsonObject

// 演示运行（inspiration.demo.prepare / run / get）：设置 › 管理 › 灵感库里的「运行演示」开关打开后，entry.actions.run_demo 为 true 才调；验收（demo.verify）不在端上，只走制作灵感包的工具
class InspirationApi(private val client: CoreClient) {
    suspend fun list(addedOnly: Boolean = false): List<JsonObject> =
        client.request("inspiration.list", jsonOf("added_only" to addedOnly)).objs("entries")

    suspend fun get(id: String): JsonObject = client.request("inspiration.get", jsonOf("catalog_id" to id))
    suspend fun add(id: String): JsonObject = client.request("inspiration.add", jsonOf("catalog_id" to id))
    /** 「移除」：去掉添加记录；kept_files=true 表示改过的技能文件留在了技能里 */
    suspend fun remove(id: String): JsonObject = client.request("inspiration.remove", jsonOf("catalog_id" to id))
    suspend fun enabled(id: String, enabled: Boolean): JsonObject =
        client.request("inspiration.set_enabled", jsonOf("catalog_id" to id, "enabled" to enabled))

    suspend fun readiness(id: String, mode: String = "demo", materials: JsonObject = JsonObject(emptyMap())): JsonObject =
        client.request("inspiration.readiness", jsonOf("catalog_id" to id, "mode" to mode, "materials" to materials))

    suspend fun prepare(id: String): JsonObject = client.request("inspiration.demo.prepare", jsonOf("catalog_id" to id))
    suspend fun run(id: String, requestId: String): JsonObject =
        client.request("inspiration.demo.run", jsonOf("catalog_id" to id, "request_id" to requestId)).obj("run")
            ?: error("Missing inspiration run")

    suspend fun runGet(runId: String): JsonObject =
        client.request("inspiration.demo.get", jsonOf("run_id" to runId)).obj("run") ?: error("Missing inspiration run")

    suspend fun cancel(sessionId: String) { client.request("chat.cancel", jsonOf("session_id" to sessionId)) }

    suspend fun executeIdea(ideaId: String, materials: Map<String, String>): JsonObject =
        client.request("ideas.execute", jsonOf("idea_id" to ideaId, "materials" to kotlinx.serialization.json.buildJsonObject {
            materials.forEach { (id, fileId) -> put(id, kotlinx.serialization.json.JsonPrimitive(fileId)) }
        }), timeoutMs = 60_000)
}

fun JsonObject.inspirationAdded() = obj("adoption") != null
fun JsonObject.inspirationEnabled() = obj("adoption")?.bool("enabled") == true
fun JsonObject.inspirationAction(name: String) = obj("actions")?.bool(name) == true
fun JsonObject.inspirationActive() = str("status") in setOf("queued", "running", "needs_user")
