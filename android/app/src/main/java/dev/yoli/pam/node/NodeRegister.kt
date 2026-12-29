// node.register 参数构造（纯函数，单测直接验可选的 hardware 是否随参数上报）。
package dev.yoli.pam.node

import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject

internal fun nodeRegisterParams(
    nodeId: String,
    displayName: String,
    commands: JsonArray,
    permissions: JsonObject,
    hardware: DeviceHardware? = null,
): JsonObject = buildJsonObject {
    put("node_id", JsonPrimitive(nodeId))
    put("display_name", JsonPrimitive(displayName))
    put("platform", JsonPrimitive("android"))
    put("commands", commands)
    put("permissions", permissions)
    hardware?.toJson()?.let { put("hardware", it) }
}
