// soul 形象参数（B:soul-avatar）：打包默认值 assets/soul_avatar.json（由 core `uv run python -m pam.chat.avatar` 生成，和 policies/avatar.toml 一致），
// 连上 Core 后 design.policy.get {domain:"avatar"} 的值深合并覆盖；收到 design.updated 重拉。纯 Kotlin 取值，单元测试可直接构造。
// 用法：val p = SoulPolicy(json)；p.d("tap.haptic_min_gap_ms", 150.0)；p.strs("action.loops")
package dev.yoli.pam.ui.soul

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.doubleOrNull

class SoulPolicy(val root: JsonObject) {
    fun at(path: String): JsonElement? {
        var cur: JsonElement? = root
        for (k in path.split('.')) cur = (cur as? JsonObject)?.get(k) ?: return null
        return cur
    }
    fun d(path: String, dflt: Double): Double = (at(path) as? JsonPrimitive)?.takeIf { !it.isString }?.doubleOrNull ?: dflt
    fun f(path: String, dflt: Float): Float = d(path, dflt.toDouble()).toFloat()
    fun s(path: String, dflt: String): String = (at(path) as? JsonPrimitive)?.takeIf { it.isString }?.contentOrNull ?: dflt
    fun b(path: String, dflt: Boolean): Boolean = (at(path) as? JsonPrimitive)?.booleanOrNull ?: dflt
    fun strs(path: String): List<String> = (at(path) as? JsonArray)?.mapNotNull { (it as? JsonPrimitive)?.contentOrNull } ?: emptyList()
    fun nums(path: String, dflt: List<Double>): List<Double> =
        (at(path) as? JsonArray)?.mapNotNull { (it as? JsonPrimitive)?.doubleOrNull }?.takeIf { it.size == dflt.size } ?: dflt
    fun obj(path: String): JsonObject = at(path) as? JsonObject ?: JsonObject(emptyMap())
    fun has(path: String) = at(path) != null

    fun merged(over: JsonObject): SoulPolicy = SoulPolicy(merge(root, over))

    companion object {
        fun parse(text: String): SoulPolicy = SoulPolicy(Json.parseToJsonElement(text) as? JsonObject ?: JsonObject(emptyMap()))
        fun merge(a: JsonObject, b: JsonObject): JsonObject {
            val out = a.toMutableMap()
            for ((k, v) in b) {
                val old = out[k]
                out[k] = if (v is JsonObject && old is JsonObject) merge(old, v) else v
            }
            return JsonObject(out)
        }
    }
}
