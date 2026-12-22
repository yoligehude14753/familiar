// 目标详情「自动推进」节（design §6.16；同 web components/PlanSection.tsx）：读 proactive.plan.get。
// 旧主动结果卡 ProactiveWork.kt 已随 M61 删除；目标详情「Familiar 主动做的」改读 proactive.discover.list，在 ProactiveDiscovery.kt 的 GoalDiscovery。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.tr

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str

/** 目标详情「自动推进」每一步的状态字（纯逻辑，单测覆盖） */
object PlanLogic {
    fun stepNoteRes(status: String?): Int = when (status) {
        "done" -> R.string.pw_step_done; "running" -> R.string.pw_step_running; "failed" -> R.string.pw_step_failed
        "skipped" -> R.string.pw_step_skipped; "stopped" -> R.string.pw_step_stopped; else -> R.string.pw_step_pending
    }
}

/** 目标详情「自动推进」节（design §6.16）：这个目标是助理自己拆出来接着做的时候才出；一行进度 + 每步状态，有产物的点开；有讨论线程出「看过程」。
 *  读 proactive.plan.get；proactive.plan.updated 到了重拉。没有计划（或 proactive 模块关着）时连标题一起不出现。 */
@Composable
fun PlanSection(goalId: String, onOpenChat: (String) -> Unit, header: @Composable () -> Unit) {
    if (!LocalModules.current.isOn("proactive")) return
    val g = LocalGraph.current
    val openArtifact = LocalOpenArtifact.current
    val plan = rememberLoader(goalId) { g.client.request("proactive.plan.get", jsonOf("goal_id" to goalId)).obj("plan") }
    LaunchedEffect(Unit) { g.client.events.collect { if (it.event == "proactive.plan.updated") plan.reload() } }
    val p = plan.data ?: return
    header()
    val head = listOfNotNull(
        tr(R.string.pw_plan_steps_fmt, (p.long("done") ?: 0).toInt(), (p.long("total") ?: 0).toInt()),
        when (p.str("status")) { "stopped" -> tr(R.string.pw_step_stopped); "running" -> p.str("next_title")?.takeIf { it.isNotBlank() }?.let { tr(R.string.pw_plan_next_fmt, it) }; else -> null },
    ).joinToString(" · ")
    Text(head, style = MuseType.body, modifier = Modifier.padding(bottom = 4.dp))
    p.objs("steps").forEachIndexed { i, s ->
        val art = s.str("artifact_id")
        val status = s.str("status")
        Row(
            Modifier.fillMaxWidth().clip(RoundedCornerShape(10.dp)).clickable(enabled = art != null, onClickLabel = tr(R.string.pw_open)) { art?.let(openArtifact) }.padding(vertical = 10.dp),
            horizontalArrangement = Arrangement.spacedBy(12.dp), verticalAlignment = Alignment.CenterVertically,
        ) {
            val done = status == "done"
            Box(Modifier.size(22.dp).clip(RoundedCornerShape(11.dp)).background(if (done) Muse.accent else Muse.fill), contentAlignment = Alignment.Center) {
                if (done) Icon(FamiliarIcons.check, null, tint = Muse.onAccent, modifier = Modifier.size(14.dp))
                else Text("${i + 1}", style = MuseType.caption, color = Muse.textSecondary)
            }
            Text(s.str("title") ?: "", style = MuseType.body, modifier = Modifier.weight(1f), maxLines = 2, overflow = TextOverflow.Ellipsis)
            Text(tr(PlanLogic.stepNoteRes(status)), style = MuseType.caption)
        }
    }
    p.str("session_id")?.let { sid ->
        Text(tr(R.string.pw_see_process), style = MuseType.body, color = Muse.accent,
            modifier = Modifier.padding(top = 4.dp).clip(RoundedCornerShape(6.dp)).clickable(role = Role.Button) { onOpenChat(sid) }.padding(4.dp))
    }
}
