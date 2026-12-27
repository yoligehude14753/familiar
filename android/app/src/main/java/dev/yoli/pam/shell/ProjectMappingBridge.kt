// Worker 项目目录映射桥（合约 node.projects.*）。Android 不是 W5 的 Worker 节点：
// Windows / Linux / macOS 负责项目目录映射，手机壳诚实回 unsupported，页面不会假装已映射。
package dev.yoli.pam.shell

import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

interface ProjectMappingOps {
    fun get(): JsonObject
    fun add(path: String?): JsonObject
    fun remove(projectId: String): JsonObject
}

object AndroidProjectMappingOps : ProjectMappingOps {
    override fun get(): JsonObject = buildJsonObject {
        put("ok", true)
        put("projects", kotlinx.serialization.json.buildJsonArray {})
    }

    override fun add(path: String?): JsonObject =
        ShellContract.error("unsupported", "Android is not a project worker node")

    override fun remove(projectId: String): JsonObject =
        ShellContract.error("unsupported", "Android is not a project worker node")
}

class ProjectMappingBridge(private val ops: ProjectMappingOps = AndroidProjectMappingOps) {
    fun handleMessage(msg: JsonObject, reply: (JsonObject) -> Unit) {
        when (msg.jStr("type")) {
            "node.projects.get" -> reply(ops.get())
            "node.projects.add" -> reply(ops.add(msg.jStr("path")))
            "node.projects.remove" -> reply(ops.remove(msg.jStr("project_id") ?: ""))
            else -> reply(ShellContract.error("unsupported", "unknown project message"))
        }
    }
}
