// 联网步骤的界面（冒烟 M6）：活动行后面的搜索词 / 网址（WebTarget），回复下面可展开的步骤清单（WebStepsList）。规则在 WebStepLogic；与 web components/WebSteps.tsx 同
package dev.yoli.pam.ui

import android.content.Intent
import android.net.Uri
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import dev.yoli.pam.R
import dev.yoli.pam.tr

@Composable
internal fun rememberOpen(): (String) -> Unit {
    val ctx = LocalContext.current
    return { u -> runCatching { ctx.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(u)).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) } }
}

/** 活动行上跟在「正在搜索…」「正在打开网页…」后面的搜索词或网址（网址点了用浏览器打开）；不是联网工具不画 */
@Composable
fun WebTarget(tool: ToolCall) {
    val w = WebStepLogic.step(tool) ?: return
    val open = rememberOpen()
    when {
        w.query != null -> Text(tr(R.string.ws_query_fmt, w.query), style = MuseType.caption.copy(color = Muse.textSecondary), maxLines = 1, overflow = TextOverflow.Ellipsis)
        w.url != null -> Text(WebStepLogic.shortUrl(w.url), style = MuseType.caption.copy(color = Muse.link), maxLines = 1, overflow = TextOverflow.Ellipsis,
            modifier = Modifier.clickable(role = Role.Button) { open(w.url) })
    }
}

private const val SOURCES_SHOWN = 5 // 每个搜索词下面先列几个来源，其余收在「还有 N 个」里

/** 一轮回复下面的联网步骤清单：收起时一行汇总，展开列出搜了什么（每次搜到的来源）、打开了哪些来源、哪些没打开 */
@Composable
fun WebStepsList(tools: List<ToolCall>, key: String) {
    val w = WebStepLogic.summarize(tools)
    if (w.empty) return
    var expanded by rememberSaveable(key) { mutableStateOf(false) }
    val open = rememberOpen()
    val parts = listOfNotNull(
        w.searches.size.takeIf { it > 0 }?.let { tr(R.string.ws_searches_fmt, it) },
        w.sourceCount.takeIf { it > 0 }?.let { tr(R.string.ws_sources_fmt, it) },
        w.opened.size.takeIf { it > 0 }?.let { tr(R.string.ws_opened_fmt, it) },
        w.failed.size.takeIf { it > 0 }?.let { tr(R.string.ws_failed_fmt, it) },
    )
    Column(Modifier.padding(start = 6.dp, top = 2.dp, bottom = 4.dp)) {
        Row(Modifier.clickable(role = Role.Button) { expanded = !expanded }.padding(vertical = 4.dp), verticalAlignment = Alignment.CenterVertically) {
            Text(parts.joinToString(tr(R.string.ws_sep)), style = MuseType.caption.copy(color = Muse.textSecondary))
            Icon(FamiliarIcons.expand, null, tint = Muse.textTertiary, modifier = Modifier.padding(start = 4.dp).size(12.dp).rotate(if (expanded) 180f else 0f))
        }
        if (!expanded) return@Column
        w.searches.forEach { q ->
            val src = w.found[q]
            WsLine(open, tr(R.string.ws_search), q, null, if (src?.isEmpty() == true) tr(R.string.ws_no_sources) else null)
            if (!src.isNullOrEmpty()) Found(open, src, key + q)
        }
        w.opened.forEach { s -> WsLine(open, tr(R.string.ws_open), s.title ?: s.url?.let(WebStepLogic::shortUrl) ?: tr(R.string.ws_page), s.url, if (s.url != null && s.title != null) WebStepLogic.host(s.url) else null) }
        w.failed.forEach { s -> WsLine(open, tr(R.string.ws_not_opened), s.url?.let(WebStepLogic::shortUrl) ?: tr(R.string.ws_page), s.url, s.error?.let(::failReason), dim = true) }
    }
}

/** 一个搜索词搜到的来源：标题链接 + 域名，缩进对齐搜索词；多的点「还有 N 个」展开 */
@Composable
private fun Found(open: (String) -> Unit, list: List<WebSource>, key: String) {
    var all by rememberSaveable(key) { mutableStateOf(false) }
    val shown = if (all) list else list.take(SOURCES_SHOWN)
    Column(Modifier.padding(start = 36.dp)) {
        shown.forEach { x -> WsLine(open, null, x.title ?: WebStepLogic.shortUrl(x.url), x.url, if (x.title != null) WebStepLogic.host(x.url) else null) }
        if (list.size > shown.size) Text(tr(R.string.ws_more_fmt, list.size - shown.size), style = MuseType.caption.copy(color = Muse.textTertiary),
            modifier = Modifier.clickable(role = Role.Button) { all = true }.padding(vertical = 2.dp))
    }
}

@Composable
private fun WsLine(open: (String) -> Unit, kind: String?, main: String, url: String?, side: String?, dim: Boolean = false) {
    Row(Modifier.padding(vertical = 2.dp), verticalAlignment = Alignment.CenterVertically) {
        if (kind != null) Text(kind, style = MuseType.caption, modifier = Modifier.padding(end = 8.dp))
        Text(main, style = MuseType.caption.copy(color = if (url != null) Muse.link else if (dim) Muse.textSecondary else Muse.text),
            maxLines = 1, overflow = TextOverflow.Ellipsis,
            modifier = Modifier.weight(1f, fill = false).then(if (url != null) Modifier.clickable(role = Role.Button) { open(url) } else Modifier))
        if (side != null) Text(side, style = MuseType.caption, maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.padding(start = 8.dp).widthIn(max = 140.dp))
    }
}

private fun failReason(e: String) = when (e) { "denied" -> tr(R.string.ws_denied); "error" -> tr(R.string.ws_error); else -> e.removePrefix("抓取失败：") }
