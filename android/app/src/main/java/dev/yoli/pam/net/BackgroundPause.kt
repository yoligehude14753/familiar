// 后台总暂停（CONTRACT background.pause / background.status / background.updated）在手机这边的镜像：连上时拉一次 background.status，
// 之后跟 background.updated。只给手机自己起的后台活看（App 巡视推迟），不靠它拦 Core 派来的事——那些 Core 自己会扣住。
package dev.yoli.pam.net

import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull

object BackgroundPause {
    @Volatile var paused = false
        private set

    /** background.updated 的 payload 或 background.status 的结果：带 paused 才改，旧 Core 没有就不动 */
    fun apply(p: JsonObject?) {
        (p?.get("paused") as? JsonPrimitive)?.booleanOrNull?.let { paused = it }
    }
}
