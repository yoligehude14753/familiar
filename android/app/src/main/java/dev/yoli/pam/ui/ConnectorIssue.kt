// 服务页上 MCP 服务的问题：Core connectors.list 的 issues[]（{code, reason?, tool?, other?, text}）合成一句人话，挂在服务名字下面。
// 规则与 web lib/connectorIssue.ts 一致：没启动 / 断开的说原因；没加载的工具按原因数个数；服务名重复的说和谁重复。text 只给排查看，不显示。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull

data class ConnectorIssue(val code: String, val reason: String? = null, val tool: String? = null, val other: String? = null)

/** 一句话：字符串资源 + 参数（单测里读不到资源值，比的是资源 id 和参数） */
data class IssueLine(val res: Int, val args: List<Any> = emptyList())

object ConnectorIssues {
    private val REASON = mapOf(
        "sdk_missing" to R.string.cn_issue_sdk_missing,
        "config" to R.string.cn_issue_config,
        "secret_file" to R.string.cn_issue_secret_file,
        "command_not_found" to R.string.cn_issue_command_not_found,
        "timeout" to R.string.cn_issue_timeout,
        "unreachable" to R.string.cn_issue_unreachable,
        "handshake" to R.string.cn_issue_handshake,
    )

    fun parse(arr: JsonArray?): List<ConnectorIssue> = arr.orEmpty().map { el ->
        val o = el as? JsonObject ?: return@map ConnectorIssue("other")
        fun s(k: String) = (o[k] as? JsonPrimitive)?.contentOrNull
        ConnectorIssue(s("code") ?: "other", s("reason"), s("tool"), s("other"))
    }

    fun line(xs: List<ConnectorIssue>): IssueLine? {
        if (xs.isEmpty()) return null
        // 要登录不是「没启动」：服务本身好的，只是手上还没有令牌。单独一句，和「点登录」这个下一步对得上（同 web）。
        if (xs.any { it.code == "start_failed" && it.reason == "needs_login" }) return IssueLine(R.string.cn_issue_needs_login)
        xs.firstOrNull { it.code == "sdk_missing" || it.code == "start_failed" }?.let { d ->
            return IssueLine(REASON[if (d.code == "sdk_missing") "sdk_missing" else d.reason ?: ""] ?: R.string.cn_issue_start_other)
        }
        if (xs.any { it.code == "disconnected" }) return IssueLine(R.string.cn_issue_disconnected)
        xs.firstOrNull { it.code == "dup_server" }?.let { return IssueLine(R.string.cn_issue_dup_server, listOf(it.other ?: "")) }
        if (xs.any { it.code == "no_tools" }) return IssueLine(R.string.cn_issue_no_tools)
        val dup = xs.count { it.code == "dup_tool" }
        val bad = xs.count { it.code == "tool_failed" }
        return when {
            dup > 0 && bad > 0 -> IssueLine(R.string.cn_issue_dup_and_failed, listOf(dup, bad))
            dup > 0 -> IssueLine(R.string.cn_issue_dup_tools, listOf(dup))
            bad > 0 -> IssueLine(R.string.cn_issue_failed_tools, listOf(bad))
            else -> IssueLine(R.string.cn_issue_other)
        }
    }
}
