// 动态里「做好的结果」那条（unit.card，docs/design/cards.md）：打开全文开哪个产物、回到对话跳哪。纯逻辑，单测直接调。
package dev.yoli.pam.ui

import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.str
import kotlinx.serialization.json.JsonObject

data class FeedOutputCard(val kind: String, val artifactId: String, val sessionId: String?, val messageId: String?, val main: Boolean) {
    /** 回到对话的 (会话, 消息)：主聊天会话传 null（MainScaffold.locate 的约定）；没有会话就不给 */
    fun back(): Pair<String?, String?>? = sessionId?.let { (if (main) null else it) to messageId }
}

fun feedOutputCard(u: JsonObject): FeedOutputCard? {
    val c = u["card"] as? JsonObject ?: return null
    val aid = c.str("artifact_id")?.takeIf { it.isNotBlank() } ?: return null
    return FeedOutputCard(c.str("kind") ?: "file", aid, c.str("session_id")?.takeIf { it.isNotBlank() }, c.str("message_id")?.takeIf { it.isNotBlank() }, c.bool("main") == true)
}
