// 点顶栏头像或名字打开的助手面板。
// 顶栏和面板由 MainScaffold 切换，按同一会话显示状态。
// 头像、名字和当前状态位于同一展区，记忆与性格设置和最近的定时任务直接打开原页面。
package dev.yoli.pam.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.Text
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import dev.yoli.pam.R
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.serialization.json.JsonObject

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun AgentPanelSheet(
    activity: String, background: Int, onDismiss: () -> Unit,
    soulSession: String? = null,
    onOpenMemory: () -> Unit, onOpenFile: (MemFile) -> Unit, onOpenTask: (String) -> Unit, onAllTasks: () -> Unit,
) {
    val g = LocalGraph.current
    val tasks = rememberLoader { g.client.request("tasks.list").objs("tasks") }
    val name = assistantName()
    val identity = rememberLoader { g.client.request("identity.get") }
    ReloadOn(tasks, "tasks.updated")
    ReloadOn(identity, "identity.updated")
    val status = when {
        activity == "needs_approval" -> tr(R.string.waiting_for_you)
        background == 1 -> tr(R.string.background_one)
        background > 1 -> tr(R.string.background_n_fmt, background)
        activity == "working" -> tr(R.string.working_hard)
        else -> tr(R.string.ap_idle)
    }
    val tagline = identity.data?.str("tagline")?.trim()?.takeUnless {
        it.isEmpty() || it == name || it == status || it == "你的个人助理" ||
            it == "替你把事办了的私人 AI。" || it == "the personal AI that gets things done for you."
    }
    // 接下来：启用中的 agent 任务，最多 3 条（tasks.list 已按下次运行排好；留意清单不放这里）
    val next = AgentPanelLogic.upNext(tasks.data ?: emptyList())
    fun go(f: () -> Unit) { onDismiss(); f() }
    val den = dev.yoli.pam.ui.den.denOn()
    val cue = if (activity == "needs_approval") "waiting" else null
    val config = LocalConfiguration.current
    val compact = config.screenHeightDp < 480 && config.screenWidthDp >= 480
    val portrait: @Composable () -> Unit = {
        val size = when { compact -> 108; config.screenHeightDp <= 720 -> 124; else -> 168 }
        val glow = Color(0xA3FFE1A9)
        Box(Modifier.fillMaxWidth(), contentAlignment = Alignment.TopCenter) {
            Box(Modifier.padding(top = 12.dp).size((size + 56).dp).background(Brush.radialGradient(listOf(glow, glow.copy(alpha = 0f)))))
            Column(Modifier.fillMaxWidth().padding(top = 44.dp), horizontalAlignment = Alignment.CenterHorizontally) {
                if (den) dev.yoli.pam.ui.den.DenAvatar(size, cue, soulSession)
                else MuseAvatar(size, live = true, sessionId = soulSession, cue = cue)
                Text(name, style = MuseType.groupTitle, textAlign = TextAlign.Center,
                    modifier = Modifier.padding(horizontal = 12.dp).semantics { heading() })
                Text(status, style = MuseType.caption, color = Muse.textSecondary, textAlign = TextAlign.Center,
                    modifier = Modifier.padding(top = 4.dp).semantics { liveRegion = LiveRegionMode.Polite })
                if (tagline != null) Text(tagline, style = MuseType.section, textAlign = TextAlign.Center,
                    modifier = Modifier.padding(top = 6.dp, start = 16.dp, end = 16.dp))
                if (den) dev.yoli.pam.ui.den.MiliDen()
            }
        }
    }
    val close: @Composable () -> Unit = {
        Box(Modifier.size(48.dp).clip(CircleShape).clickable(role = Role.Button, onClick = onDismiss),
            contentAlignment = Alignment.Center) {
            Icon(FamiliarIcons.close, tr(R.string.close), Modifier.size(20.dp), tint = Muse.textSecondary)
        }
    }
    ModalBottomSheet(
        onDismissRequest = onDismiss, sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true),
        containerColor = Muse.bg, dragHandle = null,
    ) {
        val actions: @Composable () -> Unit = {
            MiliWardrobe()
            Head(tr(R.string.ap_memory_persona), compact)
            Card(listOf(
                { Line(tr(R.string.ap_memory), FamiliarIcons.memory) { go(onOpenMemory) } },
                { Line(tr(R.string.mem_soul), FamiliarIcons.chat) { go { onOpenFile(MemFile.Soul) } } },
                { Line(tr(R.string.mem_identity), FamiliarIcons.assistant) { go { onOpenFile(MemFile.Identity) } } },
                { Line(tr(R.string.mem_about), FamiliarIcons.user) { go { onOpenFile(MemFile.User) } } },
            ))
            if (next.isNotEmpty()) {
                Head(tr(R.string.ap_next), compact)
                Card(next.map { task -> @Composable {
                    val time = if (task.str("state") == "running") TaskLogic.subtitle(task)
                        else TaskLogic.whenLabel(task.str("next_run_at")).ifBlank { TaskLogic.subtitle(task) }
                    Line(TaskLogic.name(task), FamiliarIcons.clock, time) { go { task.str("job_id")?.let(onOpenTask) } }
                } } + listOf(@Composable { Line(tr(R.string.ap_all_tasks), FamiliarIcons.calendar) { go(onAllTasks) } }))
            }
            Spacer(Modifier.size(24.dp))
        }
        val content = Modifier.fillMaxWidth().navigationBarsPadding().padding(horizontal = 20.dp)
        if (compact) {
            // 短横屏把头像放在操作列表旁，滚动任务时仍可直接关闭。
            Row(content) {
                Column(Modifier.weight(0.43f).verticalScroll(rememberScrollState()).padding(end = 16.dp, bottom = 12.dp)) { portrait() }
                Column(Modifier.weight(0.57f).verticalScroll(rememberScrollState())) { actions() }
                close()
            }
        } else {
            Column(content.verticalScroll(rememberScrollState())) {
                Box(Modifier.fillMaxWidth()) {
                    portrait()
                    Box(Modifier.align(Alignment.TopEnd).padding(top = 6.dp)) { close() }
                }
                actions()
            }
        }
    }
}

internal object AgentPanelLogic {
    /** 「接下来」：启用中的 agent 任务，最多 3 条；Core 给的任务没有 job_id 就没法打开，不列（点了会崩） */
    fun upNext(tasks: List<JsonObject>): List<JsonObject> =
        tasks.filter { it.bool("is_heartbeat") != true && it.bool("enabled") != false && it.str("state") != "paused" && it.str("state") != "done" && !it.str("job_id").isNullOrBlank() }.take(3)
}

@Composable
private fun Head(text: String, compact: Boolean = false) = Text(text, style = MuseType.section, modifier = Modifier.padding(top = if (compact) 12.dp else 24.dp, bottom = 8.dp).semantics { heading() })

@Composable
private fun Card(rows: List<@Composable () -> Unit>) = MuseCard(padding = PaddingValues(0.dp)) {
    rows.forEachIndexed { i, r -> if (i > 0) HorizontalDivider(color = Muse.divider, modifier = Modifier.padding(start = 48.dp)); r() }
}

@Composable
private fun Line(title: String, icon: ImageVector, sub: String? = null, onClick: () -> Unit) {
    Row(Modifier.fillMaxWidth().heightIn(min = 52.dp).clickable(role = Role.Button, onClick = onClick).padding(horizontal = 16.dp, vertical = 8.dp), verticalAlignment = Alignment.CenterVertically) {
        Icon(icon, null, Modifier.padding(end = 12.dp).size(20.dp), tint = Muse.textSecondary)
        Column(Modifier.weight(1f)) {
            Text(title, style = MuseType.list, maxLines = 2, overflow = TextOverflow.Ellipsis)
            if (!sub.isNullOrBlank()) Text(sub, style = MuseType.caption, maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
        Icon(FamiliarIcons.chev, null, Modifier.size(16.dp), tint = Muse.textTertiary)
    }
}
