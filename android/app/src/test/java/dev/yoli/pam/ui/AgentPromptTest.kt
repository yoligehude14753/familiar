// 「复制给 AI 助手，让它帮我装好」那段话（ui/AgentPrompt.kt）：两类用户、两种语言；
// 复制出去的是一句话 + 文档链接 + 精简步骤正文，和 site/agent-prompt/*.md 一字不差（生成的 Kotlin 字符串里 $ 转义没出错）
package dev.yoli.pam.ui

import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class AgentPromptTest {
    /** 只同步 android/ 的远端构建（tools/daheng_android.sh）没有 site/，那里跳过逐字比对；CI 是整仓检出，照比 */
    private fun src(name: String): List<String>? =
        listOf("../../site/agent-prompt", "../site/agent-prompt", "site/agent-prompt").map { File(it, name) }.firstOrNull { it.exists() }
            ?.readText()?.split("\n---\n")?.map { it.trim('\n') }

    @Test fun docUrls() {
        assertEquals("https://familiar.yoliyoli.uk/download/ai-server.md", AgentPrompt.docUrl(AgentPrompt.Kind.SERVER, false))
        assertEquals("https://familiar.yoliyoli.uk/download/ai-join.en.md", AgentPrompt.docUrl(AgentPrompt.Kind.JOIN, true))
    }

    @Test fun matchesSource() {
        for (kind in AgentPrompt.Kind.values()) for (english in listOf(false, true)) {
            val url = AgentPrompt.docUrl(kind, english)
            val text = AgentPrompt.text(kind, english)
            assertTrue(text.contains("\n\n") && text.contains("$url ") && text.length in 2500..9000)
            val s = src("${kind.doc}.${if (english) "en" else "zh"}.md") ?: continue
            assertEquals(s[0] + "\n\n" + s[2].replace("{url}", url), text)
        }
        assertTrue(AgentPrompt.text(AgentPrompt.Kind.SERVER, false).contains("bash -c \"\$(curl -fsSL https://familiar.yoliyoli.uk/install)\""))
        assertTrue(AgentPrompt.text(AgentPrompt.Kind.SERVER, false).contains("sudo env \"PATH=\$PATH\""))
    }

    @Test fun joinPromptCarriesCode() {
        assertTrue(AgentPrompt.text(AgentPrompt.Kind.JOIN, false, " FAMILIAR-7KQ2-M9XD-4HTP-R3WB ").startsWith("请帮我在这台电脑上装好 Familiar，并用我手里的这个连上：FAMILIAR-7KQ2-M9XD-4HTP-R3WB\n"))
        assertEquals(AgentPrompt.text(AgentPrompt.Kind.JOIN, false), AgentPrompt.text(AgentPrompt.Kind.JOIN, false, "  "))
        assertTrue(AgentPrompt.text(AgentPrompt.Kind.JOIN, true, "familiar://join#abc").startsWith("Please install Familiar on this computer and connect it with this: familiar://join#abc\n"))
    }
}
