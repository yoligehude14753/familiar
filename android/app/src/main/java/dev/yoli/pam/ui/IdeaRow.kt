// 点子行（聊天点子卡用，specs/ideas-cards.md）：表情 + 加粗主张（≤2 行）+ 灰字依据（≤2 行）+ “来源 · 日期”或构建状态。
// 点子列表页已并进目标页「主动发现」的「建议」栏（FAMILIAR-主动性设计 §7），点子详情在 IdeaDetailScreen.kt。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.tr

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp

private val SOURCES = mapOf(
    "chat" to R.string.idea_source_chat, "goal" to R.string.idea_source_goal,
    "feed" to R.string.idea_source_feed, "web" to R.string.idea_source_web,
)

/** R5/R6：构建中、失败时换成状态说明；否则“来源 · 日期”，都没有返回 null */
fun ideaMeta(buildStatus: String?, source: String?, date: String?): String? = when (buildStatus) {
    "in_progress" -> tr(R.string.idea_building)
    "failed" -> tr(R.string.idea_build_failed)
    else -> listOfNotNull(SOURCES[source]?.let { tr(it) }, date?.takeIf { it.isNotBlank() }).joinToString(" · ").ifEmpty { null }
}

/** 点子行：40 的表情盒 + 文本列，居左 */
@Composable
fun IdeaRow(icon: String?, title: String, summary: String?, meta: String?, modifier: Modifier = Modifier) {
    Row(modifier.fillMaxWidth().semantics(mergeDescendants = true) {}, verticalAlignment = Alignment.Top) {
        Box(Modifier.size(40.dp), contentAlignment = Alignment.Center) {
            // 盒子 40dp 固定，emoji 也按 dp 换算（不随系统字体放大），大字号下不会超出盒子被裁
            if (icon.isNullOrBlank()) Icon(FamiliarIcons.idea, null, tint = Muse.textSecondary, modifier = Modifier.size(24.dp))
            else Text(icon, fontSize = with(LocalDensity.current) { 24.dp.toSp() }, modifier = Modifier.semantics { contentDescription = "" })
        }
        Column(Modifier.weight(1f).padding(start = 12.dp)) {
            Text(title, style = MuseType.cardTitle, maxLines = 2, overflow = TextOverflow.Ellipsis)
            summary?.takeIf { it.isNotBlank() && it.trim() != title.trim() }?.let {
                Text(it, style = MuseType.bodyCompact, color = Muse.textSecondary, maxLines = 2, overflow = TextOverflow.Ellipsis, modifier = Modifier.padding(top = 2.dp))
            }
            meta?.let { Text(it, style = MuseType.caption, modifier = Modifier.padding(top = 4.dp)) }
        }
    }
}
