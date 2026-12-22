// 任务理解条（docs/design/intent.md §4.3，同 web components/BriefBar.tsx）：输入框上方一条状态「正在按这个理解做」+ 目的，不挡输入、不等确认。
// 只在这件事还在做时有（Core 的 brief.get / brief.updated 在回合结束后给 null），所以没有收起按钮；状态那行和消息流里的活动行同一个样式（ToolActivity）。
// 点开看交付物 / 怎么算做完 / 约束 / 默认值（标「默认」）；「改一下」改目的、默认值或补一句 → brief.revise。
package dev.yoli.pam.ui

import androidx.compose.animation.animateContentSize
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import dev.yoli.pam.R
import dev.yoli.pam.tr
import kotlinx.serialization.json.JsonObject

@Composable
fun BriefBar(brief: Brief, sending: Boolean, onRevise: (JsonObject, String) -> Unit) {
    var open by remember(brief) { mutableStateOf(false) }
    var edit by remember(brief) { mutableStateOf<BriefEdit?>(null) }
    val shape = RoundedCornerShape(16.dp)
    Column(
        Modifier.fillMaxWidth().padding(start = 14.dp, end = 14.dp, top = 4.dp).clip(shape).background(Muse.surface).border(1.dp, Muse.divider, shape)
            .animateContentSize(motion(160)).semantics { liveRegion = LiveRegionMode.Polite },
    ) {
        Row(Modifier.fillMaxWidth().padding(end = 10.dp), verticalAlignment = if (open) Alignment.Top else Alignment.CenterVertically) {
            Row(
                Modifier.weight(1f).clickable(onClickLabel = tr(if (open) R.string.bf_hide else R.string.bf_show)) { open = !open; if (!open) edit = null }
                    .padding(start = 14.dp, top = 8.dp, bottom = 8.dp, end = 8.dp),
                verticalAlignment = if (open) Alignment.Top else Alignment.CenterVertically,
            ) {
                Column(Modifier.weight(1f)) {
                    ToolActivity(tr(if (brief.byUser) R.string.bf_working_yours else R.string.bf_working), Modifier)
                    Text(brief.goal, style = MuseType.body.copy(color = Muse.text), maxLines = if (open) 6 else 1, overflow = TextOverflow.Ellipsis)
                }
                Spacer(Modifier.width(8.dp))
                Icon(FamiliarIcons.expand, null, tint = Muse.textTertiary, modifier = Modifier.padding(top = if (open) 2.dp else 0.dp).size(16.dp).rotate(if (open) 180f else 0f))
            }
            if (edit == null) Box(
                Modifier.padding(top = if (open) 8.dp else 0.dp).clip(RoundedCornerShape(999.dp)).background(Muse.fill)
                    .clickable { open = true; edit = BriefLogic.editOf(brief) }.padding(horizontal = 12.dp, vertical = 6.dp),
            ) { Text(tr(R.string.bf_adjust), style = MuseType.caption.copy(color = Muse.text)) }
        }
        val e = edit
        if (open && e == null) Column(
            Modifier.fillMaxWidth().heightIn(max = 280.dp).verticalScroll(rememberScrollState()).padding(start = 14.dp, end = 14.dp, bottom = 12.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Section(tr(R.string.bf_deliverables), brief.deliverables)
            Section(tr(R.string.bf_acceptance), brief.acceptance)
            Section(tr(R.string.bf_constraints), brief.constraints)
            if (brief.assumptions.isNotEmpty()) Column {
                Label(tr(R.string.bf_assumptions))
                brief.assumptions.forEach { a ->
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Text("•  ${a.item}：${a.default}", style = MuseType.caption.copy(color = Muse.textSecondary), modifier = Modifier.weight(1f, fill = false))
                        Spacer(Modifier.width(6.dp))
                        Text(tr(R.string.bf_default), style = MuseType.caption.copy(color = Muse.accent),
                            modifier = Modifier.clip(RoundedCornerShape(6.dp)).background(Muse.accentSoft).padding(horizontal = 6.dp, vertical = 1.dp))
                    }
                }
            }
            brief.question?.let { q -> Column { Label(tr(R.string.bf_question)); Text(q, style = MuseType.caption.copy(color = Muse.textSecondary)) } }
        }
        if (e != null) Column(Modifier.fillMaxWidth().padding(start = 14.dp, end = 12.dp, bottom = 12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Field(tr(R.string.bf_goal), e.goal, null) { edit = e.copy(goal = it) }
            brief.assumptions.forEachIndexed { i, a ->
                Field(a.item, e.defaults.getOrElse(i) { "" }, a.default) { v -> edit = e.copy(defaults = e.defaults.toMutableList().also { it[i] = v }) }
            }
            Field(tr(R.string.bf_note), e.note, tr(R.string.bf_note_hint), lines = 3) { edit = e.copy(note = it) }
            Text(tr(R.string.bf_redo_hint), style = MuseType.caption.copy(color = Muse.textTertiary))
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp, Alignment.End)) {
                Pill(tr(R.string.bf_cancel), primary = false, enabled = !sending) { edit = null }
                val patch = BriefLogic.revisePatch(brief, e)
                Pill(tr(if (sending) R.string.bf_sending else R.string.bf_redo), primary = true, enabled = patch != null && !sending) {
                    patch?.let { onRevise(it, e.goal.trim().ifEmpty { brief.goal }) }
                }
            }
        }
    }
}

@Composable
private fun Label(t: String) = Text(t, style = MuseType.caption.copy(color = Muse.textTertiary))

@Composable
private fun Section(title: String, items: List<String>) {
    if (items.isEmpty()) return
    Column {
        Label(title)
        items.forEach { Text("•  $it", style = MuseType.caption.copy(color = Muse.textSecondary)) }
    }
}

@Composable
private fun Field(label: String, value: String, hint: String?, lines: Int = 1, onChange: (String) -> Unit) {
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Label(label)
        Box(Modifier.fillMaxWidth().clip(RoundedCornerShape(10.dp)).background(Muse.fill).padding(horizontal = 12.dp, vertical = 8.dp)) {
            if (value.isEmpty() && hint != null) Text(hint, style = MuseType.body.copy(color = Muse.textTertiary))
            BasicTextField(value, onChange, textStyle = MuseType.body.copy(color = Muse.text), cursorBrush = SolidColor(Muse.accent),
                singleLine = lines == 1, minLines = lines, modifier = Modifier.fillMaxWidth().semantics { contentDescription = label })
        }
    }
}

@Composable
private fun Pill(t: String, primary: Boolean, enabled: Boolean, onClick: () -> Unit) {
    Box(
        Modifier.clip(RoundedCornerShape(999.dp)).background(if (primary) Muse.accent.copy(alpha = if (enabled) 1f else 0.4f) else Muse.fill)
            .clickable(enabled = enabled, onClick = onClick).padding(horizontal = 14.dp, vertical = 7.dp),
    ) { Text(t, style = MuseType.caption.copy(color = if (primary) Muse.onAccent else Muse.text)) }
}
