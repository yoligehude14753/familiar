package dev.yoli.pam.ui

import dev.yoli.pam.R
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** 服务页 MCP 服务的问题合成一句话（ConnectorIssue.kt，规则同 web lib/connectorIssue.ts） */
class ConnectorIssueTest {
    private fun line(json: String) = ConnectorIssues.line(ConnectorIssues.parse(Json.parseToJsonElement(json) as JsonArray))

    @Test fun noIssuesNoLine() {
        assertNull(ConnectorIssues.line(ConnectorIssues.parse(null)))
        assertNull(line("[]"))
    }

    @Test fun notStartedSaysWhy() {
        assertEquals(IssueLine(R.string.cn_issue_sdk_missing), line("""[{"code":"sdk_missing","text":"No module named 'mcp'"}]"""))
        assertEquals(IssueLine(R.string.cn_issue_command_not_found), line("""[{"code":"start_failed","reason":"command_not_found","text":"x"}]"""))
        assertEquals(IssueLine(R.string.cn_issue_start_other), line("""[{"code":"start_failed","reason":"weird"}]"""))
        assertEquals(IssueLine(R.string.cn_issue_disconnected), line("""[{"code":"disconnected","reason":"handshake"}]"""))
    }

    @Test fun toolsCountedByCause() {
        assertEquals(IssueLine(R.string.cn_issue_dup_tools, listOf(2)), line("""[{"code":"dup_tool","tool":"a"},{"code":"dup_tool","tool":"b"}]"""))
        assertEquals(IssueLine(R.string.cn_issue_dup_and_failed, listOf(1, 1)), line("""[{"code":"dup_tool"},{"code":"tool_failed"}]"""))
        assertEquals(IssueLine(R.string.cn_issue_failed_tools, listOf(1)), line("""[{"code":"tool_failed"}]"""))
    }

    @Test fun serverNameAndNoTools() {
        assertEquals(IssueLine(R.string.cn_issue_dup_server, listOf("my-server")), line("""[{"code":"dup_server","other":"my-server"}]"""))
        assertEquals(IssueLine(R.string.cn_issue_no_tools), line("""[{"code":"no_tools"}]"""))
    }

    @Test fun startFailureWinsAndOldStringsDontCrash() {
        assertEquals(IssueLine(R.string.cn_issue_sdk_missing), line("""[{"code":"dup_tool"},{"code":"sdk_missing"}]"""))
        assertEquals(IssueLine(R.string.cn_issue_other), line("""["something odd"]"""))
    }
}
