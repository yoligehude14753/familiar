// 设置 > 设备 里的「手机上的任务」（docs/design/phone-tasks.md §4）：在做的、等你的、让路的、排队的手机任务各一行，带停止。
// 数据 phone.tasks.list，页面开着时每 3 秒拉一次；停止走 phone.tasks.stop（用户本人点的，哪个对话发起的都能停）。没有任务或 Core 不认这个方法时整组不显示。
package dev.yoli.pam.ui

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import dev.yoli.pam.R
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.intOrNull

/** 一件手机任务这一行的状态字（phone.tasks.list 的 status / position）。 */
internal fun phoneTaskStatus(t: JsonObject): String = when (t.str("status")) {
    "waiting_user" -> tr(R.string.phone_task_waiting_user)
    "waiting_approval" -> tr(R.string.phone_task_waiting_approval)
    "done_waiting" -> tr(R.string.phone_task_done_waiting)
    "paused" -> tr(R.string.phone_task_paused)
    "queued" -> tr(R.string.phone_task_queued, (t["position"] as? JsonPrimitive)?.intOrNull ?: 1)
    "stopping" -> tr(R.string.phone_task_stopping)
    else -> tr(R.string.phone_task_running)
}

@Composable
fun PhoneTasksGroup() {
    val g = LocalGraph.current
    val scope = rememberCoroutineScope()
    var tasks by remember { mutableStateOf<List<JsonObject>>(emptyList()) }
    var error by remember { mutableStateOf<Pair<String, String>?>(null) }
    var tick by remember { mutableStateOf(0) }
    LaunchedEffect(tick) {
        while (true) {
            val r = runCatching { g.client.request("phone.tasks.list") }
            if (r.exceptionOrNull() is dev.yoli.pam.net.RpcException && (r.exceptionOrNull() as dev.yoli.pam.net.RpcException).code == "unknown_method") {
                tasks = emptyList()
                return@LaunchedEffect
            }
            r.getOrNull()?.let { tasks = it.objs("tasks") }
            delay(3_000)
        }
    }
    if (tasks.isEmpty()) return
    Text(tr(R.string.phone_tasks_title), style = MuseType.section, modifier = Modifier.padding(top = 16.dp, bottom = 8.dp))
    MuseCard(padding = PaddingValues(0.dp)) {
        tasks.forEachIndexed { i, t ->
            if (i > 0) HorizontalDivider(color = Muse.divider, thickness = 1.dp)
            val id = t.str("run_id").orEmpty()
            Row(Modifier.fillMaxWidth().heightIn(min = 64.dp).padding(start = 16.dp, end = 8.dp, top = 10.dp, bottom = 10.dp),
                verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text(t.str("goal").orEmpty(), style = MuseType.body, maxLines = 2, overflow = TextOverflow.Ellipsis)
                    val meta = listOfNotNull(t.str("session"), t.str("app")?.takeIf { it.isNotBlank() }, phoneTaskStatus(t)).joinToString(" · ")
                    Text(error?.takeIf { it.first == id }?.let { tr(R.string.phone_tasks_stop_failed, it.second) } ?: meta,
                        style = MuseType.caption.copy(color = if (error?.first == id) Muse.destructive else Muse.textTertiary), maxLines = 1, overflow = TextOverflow.Ellipsis)
                }
                if (t.str("status") != "stopping") TextButton({
                    scope.launch {
                        runCatching { g.client.request("phone.tasks.stop", jsonOf("run_id" to id)) }
                            .onSuccess { error = null }.onFailure { error = id to (it.message ?: "") }
                        tick++
                    }
                }) { Text(tr(R.string.phone_tasks_stop), color = Muse.destructive) }
            }
        }
    }
}
