// 「复制给 AI 助手，让它帮我装好」：给电脑上能执行命令的 AI 助手（Claude Code、Codex、Cursor……）的一段话：
// 一句话 + 公开安装文档的链接（download/ai-server*.md：自己有服务器；ai-join*.md：用朋友的算力链接或别人给的接入链接）+ 一份能独立走完的精简步骤。只进剪贴板，不上传。
// 用在「添加我的服务器」表单（OwnMachineSsh.kt SshForm，首次打开和设置共用）。文案在 site/agent-prompt/*.md，gen.py 生成 AgentPromptText.kt（web / site / Mac 同一份）。
package dev.yoli.pam.ui

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import androidx.compose.foundation.layout.Column
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import dev.yoli.pam.Endpoints
import dev.yoli.pam.R
import dev.yoli.pam.tr

object AgentPrompt {
    enum class Kind(val doc: String) { SERVER("server"), JOIN("join") }

    val DOC_BASE: String get() = Endpoints.siteUrl("/download")

    fun docUrl(kind: Kind, english: Boolean) = "$DOC_BASE/ai-${kind.doc}${if (english) ".en" else ""}.md"

    /** have：算力链接、加入链接或入口地址（只用于 JOIN） */
    fun text(kind: Kind, english: Boolean, have: String? = null): String {
        val e = AgentPromptText.all.getValue("${kind.doc}.${if (english) "en" else "zh"}")
        val h = have?.trim().orEmpty()
        return Endpoints.rebaseText((if (h.isEmpty()) e.head else e.headWith.replace("{x}", h)) + "\n\n" + e.body)
    }
}

@Composable
fun AgentInstallBlock(kind: AgentPrompt.Kind, modifier: Modifier = Modifier) {
    val ctx = LocalContext.current
    val english = tr(R.string.agent_prompt_lang) == "en"
    var copied by remember { mutableStateOf(false) }
    Column(modifier) {
        OutlinedButton(onClick = {
            (ctx.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager)
                .setPrimaryClip(ClipData.newPlainText("familiar-install", AgentPrompt.text(kind, english)))
            copied = true
        }) { Text(tr(if (copied) R.string.agent_copied else R.string.agent_copy_btn), color = Muse.text) }
    }
}
