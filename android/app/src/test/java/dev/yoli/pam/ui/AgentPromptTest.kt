// 检查四种原生安装提示、桌面版实际按钮名以及加入链接的传递。
package dev.yoli.pam.ui

import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class AgentPromptTest {
    private val macSource = generateSequence(File("").absoluteFile) { it.parentFile }
        .map { File(it, "macos/Sources/PamMac/AgentPromptText.swift") }.firstOrNull { it.isFile }?.readText()

    @Test fun docUrls() {
        assertEquals("https://familiar.yoliyoli.uk/download/ai-server.md", AgentPrompt.docUrl(AgentPrompt.Kind.SERVER, false))
        assertEquals("https://familiar.yoliyoli.uk/download/ai-join.en.md", AgentPrompt.docUrl(AgentPrompt.Kind.JOIN, true))
    }

    @Test fun nativePromptsUseCurrentButtonsAndNoLocalDiagnostics() {
        for (kind in AgentPrompt.Kind.values()) for (english in listOf(false, true)) {
            val lang = if (english) "en" else "zh"
            val key = "${kind.doc}.$lang"
            val text = AgentPrompt.text(kind, english)
            val url = AgentPrompt.docUrl(kind, english)
            assertTrue(text.contains("$url "))
            assertTrue(text.contains(if (english) "Connect to my existing Agent Computer" else "连接我已有的 Agent Computer"))
            assertTrue(text.contains(if (english) "Make this computer my Agent Computer" else "将这台电脑设为我的 Agent Computer"))
            assertTrue(text.contains(if (english) "Scan to join" else "扫码加入"))
            if (english) assertTrue(text.none { it in '一'..'鿿' })
            val forbidden = listOf("Host", ".pam", "PAM_CLAIM", "USERPROFILE", "127.0.0.1", "Core 已就绪")
            assertTrue(key, forbidden.none { it in text })
            if (kind == AgentPrompt.Kind.SERVER) {
                assertTrue(text.contains("bash -c \"\$(curl -fsSL https://familiar.yoliyoli.uk/install)\""))
                assertTrue(text.contains("--no-systemd"))
            }
            // 单独构建 Android 时没有 Mac 源文件，整仓检查完整三段文本逐字一致。
            macSource?.let { source ->
                val entry = AgentPromptText.all.getValue(key)
                val swiftText = listOf(entry.head, entry.headWith, entry.body)
                    .joinToString(",\n") { "#\"\"\"\n$it\n\"\"\"#" }
                assertTrue(key, source.contains("\"$key\": (\n$swiftText),"))
                assertEquals(entry.head + "\n\n" + entry.body, text)
            }
        }
    }

    @Test fun joinPromptCarriesCode() {
        assertTrue(AgentPrompt.text(AgentPrompt.Kind.JOIN, false, " FAMILIAR-7KQ2-M9XD-4HTP-R3WB ").startsWith("请帮我在这台电脑上装好 Familiar，并用我手里的这个连上：FAMILIAR-7KQ2-M9XD-4HTP-R3WB\n"))
        assertEquals(AgentPrompt.text(AgentPrompt.Kind.JOIN, false), AgentPrompt.text(AgentPrompt.Kind.JOIN, false, "  "))
        assertTrue(AgentPrompt.text(AgentPrompt.Kind.JOIN, true, "familiar://join#abc").startsWith("Please install Familiar on this computer and connect it with this: familiar://join#abc\n"))
    }
}
