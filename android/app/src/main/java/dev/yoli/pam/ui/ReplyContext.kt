// 引用回复的界面（B:react-ui RU-Q1 RU-Q3 RU-Q4）
// ReplyContext：消息上方眉标「你回复了 Familiar」和引用条，点了跳回原消息
// QuotePreview：输入框上方「正在回复 Familiar」预览卡，✕ 忽略引用
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.tr

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.layout.layout
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

@Composable
fun ReplyContext(from: String, quote: MsgQuote, onJump: (String) -> Unit) {
    val name = assistantName()
    val user = from == "user"
    // 仅用户气泡盖住引用底边。助手正文透明，引用底色应止于正文之前。
    val overlap = if (user) 16.dp else 0.dp
    val brow = Reactions.eyebrow(from, quote.role, name)
    val id = quote.messageId
    val big = 16.dp
    val small = 6.dp
    val shape = if (user) RoundedCornerShape(big, big, small, big) else RoundedCornerShape(big, big, big, small)
    val jump = tr(R.string.jump_to_reply)
    val gone = quote.deleted
    val text = if (gone) tr(if (quote.unavailable) R.string.quote_unavailable else R.string.msg_deleted) else quote.text
    BoxWithConstraints(Modifier.fillMaxWidth()) {
    val maxW = minOf(maxWidth * 0.85f, 520.dp) // 与 web .reply-ctx min(520px, 85%) 同；引用条按内容宽
    Column(Modifier.fillMaxWidth(), horizontalAlignment = if (user) Alignment.End else Alignment.Start) {
        if (brow != null) Row(Modifier.padding(horizontal = 16.dp, vertical = 2.dp), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
            Icon(FamiliarIcons.reply, null, Modifier.size(12.dp), tint = Muse.textSecondary)
            Text(brow, style = MuseType.caption.copy(color = Muse.textSecondary))
        }
        Box(
            Modifier.widthIn(max = maxW)
                .layout { m, c -> val p = m.measure(c); layout(p.width, (p.height - overlap.roundToPx()).coerceAtLeast(0)) { p.place(0, 0) } }
                .clip(shape).background(Muse.fill)
                .then(if (id != null && !gone) Modifier.clickable(onClickLabel = jump, role = Role.Button) { onJump(id) }.semantics { contentDescription = tr(R.string.jump_to_reply_x, text) } else Modifier)
                .padding(start = 16.dp, end = 16.dp, top = 8.dp, bottom = 8.dp + overlap),
        ) {
            Text(text, style = MuseType.body.copy(color = if (gone) Muse.textTertiary else Muse.textSecondary, fontStyle = if (gone) androidx.compose.ui.text.font.FontStyle.Italic else null), maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
    }
    }
}

@Composable
fun QuotePreview(q: Quote, onDismiss: () -> Unit, compact: Boolean, inlinePreview: Boolean = false) {
    val name = assistantName()
    val dismiss = tr(R.string.dismiss_quote)
    val gap = if (inlinePreview) 0.dp else if (compact) 4.dp else 12.dp
    Column(Modifier.fillMaxWidth().padding(bottom = gap).clip(RoundedCornerShape(16.dp))
        .background(Muse.fill).padding(start = if (inlinePreview) 8.dp else 12.dp, end = if (inlinePreview) 0.dp else 8.dp, bottom = if (compact) 0.dp else 8.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(if (inlinePreview) 4.dp else 8.dp)) {
            // 短屏预览区限高 48dp，摘要和回复对象共用一行，留出 44dp 关闭按钮。
            if (inlinePreview) Icon(FamiliarIcons.reply, Reactions.replyingTo(q.role, name), Modifier.size(16.dp), tint = Muse.textSecondary)
            else Text(Reactions.replyingTo(q.role, name), style = MuseType.caption.copy(color = Muse.textSecondary),
                modifier = if (compact) Modifier.widthIn(max = 136.dp) else Modifier.weight(1f),
                maxLines = if (compact) 1 else Int.MAX_VALUE, overflow = TextOverflow.Ellipsis)
            if (compact) Text(q.text, style = if (inlinePreview) MuseType.caption else MuseType.body,
                modifier = Modifier.weight(1f), maxLines = 1, overflow = TextOverflow.Ellipsis)
            Box(
                Modifier.size(44.dp).clip(CircleShape).clickable(onClickLabel = dismiss, onClick = onDismiss).semantics { contentDescription = dismiss },
                contentAlignment = Alignment.Center,
            ) { Icon(FamiliarIcons.close, null, Modifier.size(20.dp), tint = Muse.textSecondary) }
        }
        if (!compact) {
            // 手机 1 行、宽屏（≥768dp，与 web 媒体查询同一个界）2 行（RU-Q1）
            val wide = androidx.compose.ui.platform.LocalConfiguration.current.screenWidthDp >= 768
            Text(q.text, style = MuseType.body, maxLines = if (wide) 2 else 1, overflow = TextOverflow.Ellipsis)
        }
    }
}
