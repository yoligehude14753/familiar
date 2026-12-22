// 设置 › 权限「这件事里不再问」（Core grants.task.list，撤销走 grants.revoke，T-188；同 web lib/taskGrants.ts）：
// 还在做的事里的临时授权（手机 App 卡上点「这件事里同类的都不再问」、批准过一次后同类不再逐条问、只对这个任务），一行一条，可撤销；没有时整段不显示。
package dev.yoli.pam.ui

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.unit.dp
import dev.yoli.pam.R
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject

/** 一句文案 = 字符串资源 + 可选的一个参数（单测比资源 id，读不到资源值） */
internal data class GrantLine(val res: Int, val arg: String? = null)

private fun pick(to: String, withTo: Int, without: Int) = if (to.isNotBlank()) GrantLine(withTo, to) else GrantLine(without)

/** 对谁、什么动作 */
internal fun taskGrantAction(o: JsonObject): GrantLine {
    val to = o.str("target").orEmpty()
    return when (o.str("what")) {
        "phone" -> if (o.str("risk") == "destructive") pick(to, R.string.np_tg_phone_del_fmt, R.string.np_tg_phone_del)
        else pick(to, R.string.np_tg_phone_send_fmt, R.string.np_tg_phone_send)
        "send" -> when (o.str("channel")) {
            "email" -> pick(to, R.string.np_tg_email_fmt, R.string.np_tg_email)
            "sms" -> pick(to, R.string.np_tg_sms_fmt, R.string.np_tg_sms)
            "call" -> pick(to, R.string.np_tg_call_fmt, R.string.np_tg_call)
            "message" -> pick(to, R.string.np_tg_msg_fmt, R.string.np_tg_msg)
            "notification" -> GrantLine(R.string.np_tg_notif)
            else -> pick(to, R.string.np_tg_send_fmt, R.string.np_tg_send)
        }
        "web" -> GrantLine(if (o.bool("upload") == true) R.string.np_tg_upload_fmt else R.string.np_tg_submit_fmt, to)
        "connector" -> GrantLine(R.string.np_tg_connector_fmt, to)
        else -> GrantLine(R.string.np_tg_tool)
    }
}

/** 怎么批的 */
internal fun taskGrantHow(o: JsonObject): Int = when (o.str("how")) {
    "batch" -> R.string.np_tg_how_batch
    "once" -> R.string.np_tg_how_once
    else -> if (o.str("effect") == "deny") R.string.np_tg_how_task_deny else R.string.np_tg_how_task_allow
}

/** 有效到什么时候：这件事做完前（哪件事） */
internal fun taskGrantUntil(o: JsonObject): GrantLine {
    val task = o.obj("task")
    val title = task?.str("title").orEmpty().take(20)
    return when (task?.str("kind")) {
        "phone" -> pick(title, R.string.np_tg_until_phone_fmt, R.string.np_tg_until_phone)
        "browser" -> pick(title, R.string.np_tg_until_browser_fmt, R.string.np_tg_until_browser)
        else -> GrantLine(R.string.np_tg_until_chat)
    }
}

private fun lineText(l: GrantLine) = if (l.arg != null) tr(l.res, l.arg) else tr(l.res)

internal fun taskGrantTitle(o: JsonObject): String {
    val a = lineText(taskGrantAction(o))
    return if (o.str("effect") == "deny") tr(R.string.np_tg_deny_fmt, a) else a
}

internal fun taskGrantDetail(o: JsonObject): String {
    val how = tr(taskGrantHow(o))
    val where = o.str("decided_where").orEmpty()
    return "${if (where.isNotBlank()) tr(R.string.np_tg_where_fmt, how, where) else how} · ${lineText(taskGrantUntil(o))}"
}

/** 撤销失败：把这一条放回原位。只动这一条，不用点之前的整份旧清单覆盖（那会把别的已撤销成功的又变回来）；已经在清单里不重复放 */
internal fun restoreRevoked(cur: List<JsonObject>, at: Int, item: JsonObject): List<JsonObject> {
    val id = item.str("grant_id")
    if (cur.any { it.str("grant_id") == id }) return cur
    return cur.toMutableList().also { it.add(at.coerceIn(0, it.size), item) }
}

@Composable
internal fun TaskGrants() {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    var list by remember { mutableStateOf<List<JsonObject>>(emptyList()) }
    LaunchedEffect(Unit) {
        runCatching { g.client.request("grants.task.list", timeoutMs = 10_000, waitConnectedMs = 5_000).objs("grants") }.onSuccess { list = it }
    }
    val l = list
    if (l.isEmpty()) return // 没有在做的事带着这类授权（或断线）：整段不显示
    Spacer(Modifier.size(24.dp))
    Text(tr(R.string.np_tg), style = MuseType.section, modifier = Modifier.padding(bottom = 4.dp))
    Text(tr(R.string.np_tg_desc), style = MuseType.caption, modifier = Modifier.padding(bottom = 8.dp))
    MuseCard(padding = PaddingValues(0.dp)) {
        l.forEachIndexed { i, o ->
            if (i > 0) HorizontalDivider(color = Muse.divider, thickness = 1.dp)
            Row(Modifier.fillMaxWidth().heightIn(min = 56.dp).padding(start = 16.dp, end = 8.dp, top = 10.dp, bottom = 10.dp),
                verticalAlignment = androidx.compose.ui.Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text(taskGrantTitle(o), style = MuseType.body)
                    Text(taskGrantDetail(o), style = MuseType.caption, modifier = Modifier.padding(top = 2.dp))
                }
                Text(tr(R.string.np_revoke), style = MuseType.caption.copy(color = Muse.accent),
                    modifier = Modifier.clickable(role = Role.Button) {
                        val id = o.str("grant_id") ?: return@clickable   // 没有编号撤不了，也不能把同样缺编号的别条一起划掉
                        val at = list.indexOfFirst { it.str("grant_id") == id }
                        list = list.filterNot { it.str("grant_id") == id }
                        scope.launch {
                            runCatching { g.client.request("grants.revoke", jsonOf("grant_id" to id)) }
                                .onSuccess { snack.show(tr(R.string.np_tg_revoked)) }.onFailure { e ->
                                    if ((e as? dev.yoli.pam.net.RpcException)?.code != "not_found") { list = restoreRevoked(list, at, o); snack.show(userMessage(e)) }
                                }
                        }
                    }.padding(horizontal = 8.dp, vertical = 6.dp))
            }
        }
    }
}
