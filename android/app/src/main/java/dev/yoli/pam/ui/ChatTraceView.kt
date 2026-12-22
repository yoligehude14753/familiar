// 聊天过程与 Web 共用同一套阅读顺序。单个入口展开动作及来源。
// 参数、原始执行结果、思考正文保留在消息数据里，不进入界面或读屏文本。
package dev.yoli.pam.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import dev.yoli.pam.R
import dev.yoli.pam.tr

@Composable
fun TraceStatusLine(text: String, modifier: Modifier = Modifier.padding(start = 6.dp, top = 4.dp, bottom = 2.dp)) {
    Row(modifier.semantics { liveRegion = LiveRegionMode.Polite }, verticalAlignment = Alignment.CenterVertically) {
        CircularProgressIndicator(Modifier.size(12.dp), strokeWidth = 1.5.dp, color = Muse.textSecondary)
        Text(text, style = MuseType.caption, color = Muse.textSecondary, modifier = Modifier.padding(start = 8.dp))
    }
}

fun spanText(ms: Long): String {
    val (h, m, s) = ChatTrace.spanParts(ms)
    return when {
        h > 0 -> tr(R.string.tr_span_h, h, m)
        m > 0 -> tr(R.string.tr_span_m, m, "%02d".format(s))
        else -> tr(R.string.tr_span_s, s)
    }
}

private fun collapsedLine(summary: TraceSummary): String = listOfNotNull(
    tr(R.string.tr_process),
    tr(R.string.tr_steps_fmt, summary.steps),
    summary.spanMs?.let(::spanText),
    when (summary.end) { "interrupted" -> tr(R.string.stopped); "failed" -> tr(R.string.tr_unfinished); else -> null },
).joinToString(" · ")

@Composable
fun TraceProcess(items: List<TraceItem>, live: Boolean, status: String?, end: String?, key: String) {
    val current = status?.takeIf { live }
    val summary = ChatTrace.summary(items, end)
    if (summary.steps == 0) {
        if (current != null) TraceStatusLine(current)
        else if (!live && summary.spanMs != null) {
            Text(tr(R.string.tr_thought_fmt, maxOf(1L, Math.round(summary.spanMs / 1000.0))),
                style = MuseType.caption, color = Muse.textSecondary, modifier = Modifier.padding(start = 6.dp, bottom = 6.dp))
        }
        return
    }
    var open by rememberSaveable(key) { mutableStateOf(false) }
    Column(Modifier.fillMaxWidth(BUBBLE_MAX)) {
        Row(Modifier.clip(RoundedCornerShape(10.dp))
            .clickable(role = Role.Button, onClickLabel = tr(if (open) R.string.tr_collapse else R.string.tr_expand)) { open = !open }
            .heightIn(min = 44.dp).padding(horizontal = 6.dp),
            horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
            val label = Modifier.weight(1f, fill = false)
            if (current != null) TraceStatusLine(current, label)
            else Text(collapsedLine(summary), style = MuseType.caption, color = Muse.textSecondary, modifier = label)
            Icon(if (open) FamiliarIcons.expand else FamiliarIcons.chev, null, Modifier.size(16.dp), tint = Muse.textSecondary)
        }
        if (open) {
            val steps = items.filterIsInstance<TraceItem.Step>()
            Column(Modifier.padding(start = 4.dp, bottom = 10.dp)) {
                steps.forEachIndexed { i, step -> TraceStep(step.t, i != steps.lastIndex) }
            }
        }
    }
}

/** 只展开已知动作及可以实际打开的公开来源。 */
@Composable
private fun TraceStep(tool: ToolCall, hasNext: Boolean) {
    val state = ChatTrace.stepState(tool)
    val web = WebStepLogic.step(tool)
    val urls = if (web?.url != null) listOf(WebSource(web.url, web.title)) else web?.sources.orEmpty()
    val action = tr(ChatTrace.actionRes(tool))
    val target = ChatTrace.publicTarget(web?.query)
    val outcome = ChatTrace.outcomeRes(tool)?.let { tr(it) }
    val line = Muse.divider
    Row(Modifier.fillMaxWidth().drawBehind {
        if (hasNext) drawLine(line, Offset(10.dp.toPx(), 24.dp.toPx()), Offset(10.dp.toPx(), size.height + 3.dp.toPx()), 1.dp.toPx())
    }.padding(vertical = 4.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        Box(Modifier.size(20.dp).background(Muse.surface, CircleShape), contentAlignment = Alignment.Center) {
            when (state) {
                "running" -> CircularProgressIndicator(Modifier.size(12.dp), strokeWidth = 1.5.dp, color = Muse.textSecondary)
                "ok" -> Icon(FamiliarIcons.check, null, tint = Muse.textSecondary, modifier = Modifier.size(15.dp))
                else -> Icon(FamiliarIcons.warn, null, tint = Muse.destructive, modifier = Modifier.size(15.dp))
            }
        }
        Column(Modifier.weight(1f)) {
            Text(listOfNotNull(action, target, outcome).joinToString(" · "), style = MuseType.caption,
                color = if (state == "running") Muse.text else Muse.textSecondary)
            if (urls.isNotEmpty()) {
                val open = rememberOpen()
                urls.forEach { source ->
                    Row(Modifier.clip(RoundedCornerShape(8.dp)).clickable(role = Role.Button) { open(source.url) }
                        .heightIn(min = 44.dp), verticalAlignment = Alignment.CenterVertically) {
                        Text(ChatTrace.publicTarget(source.title) ?: WebStepLogic.host(source.url).ifBlank { tr(R.string.ws_page) },
                            style = MuseType.caption, color = Muse.link, maxLines = 2, overflow = TextOverflow.Ellipsis,
                            modifier = Modifier.weight(1f, fill = false))
                        Icon(FamiliarIcons.ext, null, Modifier.padding(start = 4.dp).size(14.dp), tint = Muse.link)
                    }
                }
            }
        }
    }
}
