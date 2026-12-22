// 聊天正文里的端内链接（同 web 的路由写法）：Core 代码拼好的消息里带，例如恢复归档时「你归档期间有 N 个结果回来了」每条的「查看」（T-154）。
// #/chat?s=<会话>[&m=<消息>] 打开会话（有 m 就滚到那条并高亮），#/workflow_run?r=<运行> 打开工作流运行，#/artifacts?a=<产物> 打开产物；认不出的不给点。
package dev.yoli.pam.ui

import androidx.compose.runtime.staticCompositionLocalOf

sealed interface AppLink {
    data class Chat(val sessionId: String, val messageId: String?) : AppLink
    data class WorkflowRun(val runId: String) : AppLink
    data class Artifact(val artifactId: String) : AppLink

    companion object {
        /** 坏的百分号写法（%zz、结尾单个 %）URLDecoder 会抛异常，消息正文里的链接来自 Core / 模型，不能因此崩 */
        private fun decode(v: String): String? = runCatching { java.net.URLDecoder.decode(v, "UTF-8") }.getOrNull()

        fun parse(href: String): AppLink? {
            if (!href.startsWith("#/")) return null
            val page = href.substring(2).substringBefore('?')
            val q = href.substringAfter('?', "").split('&').mapNotNull { kv ->
                val k = kv.substringBefore('=', ""); val v = kv.substringAfter('=', "")
                if (k.isEmpty() || v.isEmpty()) null else decode(v)?.let { k to it }
            }.toMap()
            return when (page) {
                "chat" -> q["s"]?.let { Chat(it, q["m"]) }
                "workflow_run" -> q["r"]?.let { WorkflowRun(it) }
                "artifacts" -> q["a"]?.let { Artifact(it) }
                else -> null
            }
        }
    }
}

/** 点了端内链接（MainScaffold 提供）；没提供时这类链接只显示文字 */
val LocalAppLink = staticCompositionLocalOf<((AppLink) -> Unit)?> { null }
