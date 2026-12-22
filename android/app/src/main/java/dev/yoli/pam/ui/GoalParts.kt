// 目标列表行 / 详情页的「看得懂」小件（推导规则在 GoalViewLogic.kt，web 同名件在 components/GoalParts.tsx）：
// 列表行的状态一行（GoalStateLine）、详情顶部的状态标签（GoalStateChip）、一句话摘要（GoalBlurb，2 行 + 展开）、
// 「差一步」短步骤卡（StepCardList，细节折叠）、长描述折叠（GoalFullText「查看全文」）、底部按钮条（LastStepBar，字是模型写的）。
package dev.yoli.pam.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.selection.toggleable
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import dev.yoli.pam.R
import dev.yoli.pam.tr
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject

internal fun goalIcon(name: String): ImageVector = when (name) {
    "check" -> FamiliarIcons.check; "file" -> FamiliarIcons.file; "hand" -> FamiliarIcons.hand; "refresh" -> FamiliarIcons.refresh
    "close" -> FamiliarIcons.close; "warn" -> FamiliarIcons.warn; else -> FamiliarIcons.info
}

private val GoalTone.color: Color @Composable get() = when (this) {
    GoalTone.Ok -> Muse.success; GoalTone.Warn -> Muse.warn; GoalTone.Bad -> Muse.destructive; GoalTone.Accent -> Muse.accent; GoalTone.None -> Muse.textSecondary
}
private val GoalTone.fill: Color @Composable get() = when (this) {
    GoalTone.Ok -> Muse.successFill; GoalTone.Warn -> Muse.warnFill; GoalTone.Bad -> Muse.destructiveFill; GoalTone.Accent -> Muse.accentSoft; GoalTone.None -> Muse.fill
}
private fun stateIcon(s: GoalState): ImageVector = when (s) {
    GoalState.Waiting -> FamiliarIcons.hand; GoalState.Doing -> FamiliarIcons.refresh; GoalState.Done -> FamiliarIcons.check; GoalState.Closed -> FamiliarIcons.close
}

/** 保持 20dp 勾选框，给独立于整行跳转的操作留出 44dp 触控区。enabled=false：演示态只画不接动作（3 步导览）。 */
@Composable
internal fun GoalCheck(checked: Boolean, label: String, enabled: Boolean = true, onToggle: () -> Unit) {
    val shape = RoundedCornerShape(5.dp)
    Box(Modifier.size(44.dp).clip(CircleShape).toggleable(value = checked, enabled = enabled, role = Role.Checkbox, onValueChange = { onToggle() })
        .semantics { contentDescription = label }, contentAlignment = Alignment.Center) {
        Box(Modifier.size(20.dp).then(if (checked) Modifier.background(Muse.text, shape) else Modifier.border(1.5.dp, Muse.textTertiary, shape)),
            contentAlignment = Alignment.Center) {
            if (checked) Icon(FamiliarIcons.check, null, tint = Muse.bg, modifier = Modifier.size(14.dp))
        }
    }
}

/** 列表行的状态一行：图标 + 状态（等你定 / 进行中 / 已完成；开着持续推进的写它的状态），后面可跟一句灰色摘要；整行一行，放不下就省略。
 *
 *  [wrap]：**只给 3 步导览的演示行**用（P3，K20 真机 1080×2340 + 系统大字号）：状态与摘要各占一行、允许换行到 2 行且不截断，
 *  保证「从 {tool} 发现 · {project} · {月日}」三段都看得见。真实目标页不传它，行高规范保持一行省略不变。 */
@Composable
fun GoalStateLine(goal: JsonObject, note: String, modifier: Modifier = Modifier, wrap: Boolean = false) {
    val s = GoalViewLogic.goalState(goal)
    val l = LoopLogic.of(goal)?.takeIf { s == GoalState.Doing && LoopLogic.badge(it) }
    val color = if (l != null) LoopText.lineColor(l) else GoalViewLogic.stateTone(goal).let { if (it == GoalTone.Accent) Muse.textSecondary else it.color }
    val text = if (l != null) LoopText.line(l) ?: tr(R.string.lp_name) else tr(s.labelRes)
    if (wrap) {
        Column(modifier) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                Icon(if (l != null) FamiliarIcons.refresh else stateIcon(s), null, tint = color, modifier = Modifier.size(14.dp))
                Text(text, style = MuseType.caption, color = color, maxLines = 1)
            }
            if (note.isNotBlank()) Text(
                "· $note", style = MuseType.caption, color = Muse.textSecondary,
                softWrap = true, maxLines = 2, overflow = TextOverflow.Clip, // 不省略：三段都得看得见
                modifier = Modifier.padding(start = 18.dp, top = 1.dp),
            )
        }
        return
    }
    Row(modifier, verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
        Icon(if (l != null) FamiliarIcons.refresh else stateIcon(s), null, tint = color, modifier = Modifier.size(14.dp))
        Text(text, style = MuseType.caption, color = color, maxLines = 2, overflow = TextOverflow.Ellipsis)
        if (note.isNotBlank()) Text("· $note", style = MuseType.caption, color = Muse.textSecondary, maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f))
    }
}

/** 详情顶部的状态标签（图标 + 字，按状态配色） */
@Composable
fun GoalStateChip(goal: JsonObject, modifier: Modifier = Modifier) {
    val s = GoalViewLogic.goalState(goal)
    val tone = GoalViewLogic.stateTone(goal)
    Row(
        modifier.clip(RoundedCornerShape(50)).background(tone.fill).heightIn(min = 24.dp).padding(horizontal = 10.dp),
        verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(5.dp),
    ) {
        Icon(stateIcon(s), null, tint = tone.color, modifier = Modifier.size(14.dp))
        Text(tr(s.labelRes), style = MuseType.caption.copy(fontWeight = FontWeight.SemiBold), color = tone.color, maxLines = 1)
    }
}

@Composable
private fun TextLink(text: String, expanded: Boolean, onClick: () -> Unit) {
    Text(
        text, style = MuseType.body, color = Muse.link,
        modifier = Modifier.heightIn(min = 44.dp).clip(RoundedCornerShape(8.dp)).clickable(onClickLabel = text, role = Role.Button, onClick = onClick)
            .semantics { stateDescription = tr(if (expanded) R.string.expanded else R.string.collapsed) }.padding(vertical = 7.dp),
    )
}

/** 一句话摘要：最多 2 行，放不下或还有更多进展时带「展开」 */
@Composable
fun GoalBlurb(goal: JsonObject, modifier: Modifier = Modifier) {
    val b = GoalViewLogic.blurb(goal)
    if (b.text.isBlank()) return
    var open by rememberSaveable(b.text) { mutableStateOf(false) }
    var over by remember(b.text) { mutableStateOf(false) }
    Column(modifier) {
        Text(
            b.text, style = MuseType.body, color = Muse.textSecondary,
            maxLines = if (open) Int.MAX_VALUE else 2, overflow = TextOverflow.Ellipsis,
            onTextLayout = { if (!open) over = it.hasVisualOverflow },
        )
        if (open && b.more.isNotBlank()) Text(b.more, style = MuseType.body, modifier = Modifier.padding(top = 6.dp))
        if (over || b.more.isNotBlank() || open) TextLink(tr(if (open) R.string.gv_collapse else R.string.gv_expand), open) { open = !open }
    }
}

/** 「差一步」：每张卡 图标 + 一行短标题 + 状态，点开看细节 */
@Composable
fun StepCardList(cards: List<StepCard>, modifier: Modifier = Modifier) {
    if (cards.isEmpty()) return
    var openKey by rememberSaveable { mutableStateOf<String?>(null) }
    Column(modifier, verticalArrangement = Arrangement.spacedBy(8.dp)) {
        cards.forEach { c ->
            val open = openKey == c.key
            Column(Modifier.fillMaxWidth().clip(RoundedCornerShape(16.dp)).background(Muse.surface).border(1.dp, Muse.divider, RoundedCornerShape(16.dp))) {
                Row(
                    Modifier.fillMaxWidth().heightIn(min = 56.dp)
                        .clickable(onClickLabel = c.title, role = Role.Button) { openKey = if (open) null else c.key }
                        .semantics(mergeDescendants = true) { stateDescription = tr(if (open) R.string.expanded else R.string.collapsed) }
                        .padding(horizontal = 12.dp, vertical = 10.dp),
                    verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp),
                ) {
                    Box(Modifier.size(36.dp).clip(CircleShape).background(c.tone.fill), contentAlignment = Alignment.Center) {
                        Icon(goalIcon(c.icon), null, tint = c.tone.color, modifier = Modifier.size(18.dp))
                    }
                    Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(1.dp)) {
                        Text(c.title, style = MuseType.list, maxLines = if (open) Int.MAX_VALUE else 2, overflow = TextOverflow.Ellipsis)
                        val st = when (val s = GoalViewLogic.cardStatus(c)) { is GoalViewLogic.CardStatus.Res -> tr(s.id); is GoalViewLogic.CardStatus.Text -> s.s }
                        Text(st, style = MuseType.caption, color = c.tone.color, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    }
                    Icon(FamiliarIcons.expand, null, tint = Muse.textTertiary, modifier = Modifier.size(20.dp).rotate(if (open) 180f else 0f))
                }
                if (open && c.detail != c.title) Text(c.detail, style = MuseType.body, color = Muse.textSecondary, modifier = Modifier.padding(start = 60.dp, end = 12.dp, bottom = 12.dp))
            }
        }
    }
}

/** 原文太长的描述（和被缩短的完整标题）折叠成「查看全文」 */
@Composable
fun GoalFullText(title: String?, text: String, modifier: Modifier = Modifier) {
    var open by rememberSaveable(text) { mutableStateOf(false) }
    Column(modifier) {
        Row(
            Modifier.heightIn(min = 44.dp).clip(RoundedCornerShape(8.dp)).clickable(onClickLabel = tr(R.string.gv_full), role = Role.Button) { open = !open }
                .semantics { stateDescription = tr(if (open) R.string.expanded else R.string.collapsed) },
            verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(2.dp),
        ) {
            Text(tr(if (open) R.string.gv_collapse else R.string.gv_full), style = MuseType.section, color = Muse.link)
            Icon(FamiliarIcons.expand, null, tint = Muse.link, modifier = Modifier.size(16.dp).rotate(if (open) 180f else 0f))
        }
        if (open) {
            if (!title.isNullOrBlank()) Text(title, style = MuseType.cardTitle, modifier = Modifier.padding(top = 4.dp))
            if (text.isNotBlank()) Text(text.trim(), style = MuseType.body, color = Muse.textSecondary, modifier = Modifier.padding(top = 4.dp))
        }
    }
}

/**
 * 详情页底部的按钮条（T-079）：主按钮 + 次要按钮，字都是模型交出最后一步时写的（没写就没有这个按钮）。点了就是确认（goals.last_step，和主聊天那张卡同一条路）；
 * 「不要」先藏按钮，提示条可撤销，提示条走完才提交（同主动卡）。onDecide(action) 成功返回 true。不在等你定、也不是可重试的目标不画。
 */
@Composable
fun LastStepBar(goalId: String, ls: LastStep, onDecide: suspend (String) -> Boolean, modifier: Modifier = Modifier) {
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    var busy by remember(goalId) { mutableStateOf(false) }
    var undoing by remember(goalId) { mutableStateOf(false) }
    fun send(action: String) { if (busy) return; busy = true; scope.launch { try { onDecide(action) } finally { busy = false; undoing = false } } }
    val waiting = ls.waiting && !undoing
    if (!(waiting || ls.retry) || ls.button.isBlank()) { Box(modifier.navigationBarsPadding()); return } // 主按钮的字是模型写的：没写就整条不出（次要按钮不单独出） // 「不要」等撤销期间按钮收起，系统导航栏的空位还留着
    Box(modifier.fillMaxWidth().background(Muse.bg).navigationBarsPadding(), contentAlignment = Alignment.Center) {
        Row(
            Modifier.widthIn(max = MuseType.CONTENT_MAX_DP.dp).fillMaxWidth().padding(horizontal = 20.dp, vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Pill(ls.button, { send("do") }, Modifier.weight(1f), kind = PillKind.Primary, enabled = !busy, large = true)
            if (waiting && ls.no.isNotBlank()) TextButton({
                undoing = true
                snack.show(tr(R.string.ls_no_snack), action = tr(R.string.undo), onTimeout = { send("no") }, onAction = { undoing = false })
            }, enabled = !busy) { Text(ls.no, color = Muse.text, style = MuseType.body) }
        }
    }
}
