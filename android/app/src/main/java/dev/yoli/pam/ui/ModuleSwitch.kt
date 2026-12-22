// 助理替你开关功能（T-325）：聊天里的确认卡（审批 card.kind = module，D11 版式：标题 / 它做什么 / 会带来什么 / 本次只改什么 / 一个主按钮 +「先不」）
// 和改完后的结果卡（presentation module_switch：一行结果 +「撤销」，modules.undo）。文案和 web lib/moduleSwitch.ts 同一套。
package dev.yoli.pam.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import dev.yoli.pam.R
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject

/** 卡上的一句：资源 + 参数；raw 是 Core 给的原话（模块简介） */
data class MsLine(val res: Int? = null, val args: List<String> = emptyList(), val raw: String? = null) {
    @Composable fun text(): String = raw ?: res?.let { tr(it, *args.toTypedArray()) } ?: ""
    val blank get() = res == null && raw.isNullOrBlank()
}

data class ModuleAskInfo(val id: String, val name: String, val on: Boolean, val summary: String = "", val experimental: Boolean = false,
                         val also: List<String> = emptyList()) {
    companion object {
        fun of(c: JsonObject) = ModuleAskInfo(c.str("id") ?: "", c.str("name") ?: "", c.bool("on") == true, c.str("summary") ?: "",
            c.bool("experimental") == true, c.objs("also").mapNotNull { it.str("name")?.takeIf { n -> n.isNotBlank() } })
    }
}

object ModuleSwitchText {
    data class Ask(val title: MsLine, val lead: MsLine, val effect: MsLine, val note: MsLine, val scope: MsLine)

    fun join(xs: List<String>) = xs.joinToString("、")

    fun ask(c: ModuleAskInfo): Ask {
        val also = join(c.also)
        val none = MsLine()
        if (c.on) return Ask(
            MsLine(R.string.ms_open_title_fmt, listOf(c.name)), MsLine(raw = c.summary),
            if (also.isNotEmpty()) MsLine(R.string.ms_also_on_fmt, listOf(also)) else none,
            if (c.experimental) MsLine(R.string.mg_ask_note) else none,
            if (also.isNotEmpty()) MsLine(R.string.mg_ask_scope_deps_fmt, listOf(c.name, also)) else MsLine(R.string.mg_ask_scope_fmt, listOf(c.name)))
        val title = MsLine(R.string.ms_close_title_fmt, listOf(c.name))
        return when (c.id) {
            "ingest" -> Ask(title, if (also.isNotEmpty()) MsLine(R.string.ms_also_off_fmt, listOf(also)) else MsLine(raw = c.summary),
                MsLine(R.string.ms_ingest_effect), none, MsLine(R.string.ms_ingest_scope))
            "proactive" -> Ask(title, MsLine(R.string.ms_proactive_lead), MsLine(R.string.ms_proactive_effect), none, MsLine(R.string.ms_proactive_scope))
            else -> Ask(title, MsLine(raw = c.summary), if (also.isNotEmpty()) MsLine(R.string.ms_also_off_fmt, listOf(also)) else none, none,
                MsLine(R.string.ms_keep_data))
        }
    }

    /** 确认卡决定后收成的一行 */
    fun decided(c: ModuleAskInfo, status: String): MsLine = when (status) {
        "approved" -> MsLine(if (c.on) R.string.ms_done_on_fmt else R.string.ms_done_off_fmt, listOf(c.name))
        "timed_out" -> MsLine(R.string.ms_expired)
        else -> MsLine(R.string.ms_unchanged)
    }

    /** 结果卡：改完 / 撤销后 / 撤销失败 */
    fun result(name: String, on: Boolean, also: List<String>, undone: Boolean, failed: Boolean): MsLine {
        val a = join(also)
        return when {
            failed -> MsLine(R.string.ms_undo_failed)
            undone -> MsLine(R.string.ms_undone)
            on && a.isNotEmpty() -> MsLine(R.string.ms_result_on_also_fmt, listOf(name, a))
            on -> MsLine(R.string.ms_done_on_fmt, listOf(name))
            a.isNotEmpty() -> MsLine(R.string.ms_result_off_also_fmt, listOf(name, a))
            else -> MsLine(R.string.ms_result_off_fmt, listOf(name))
        }
    }
}

@Composable
fun ModuleAskCardView(a: Approval, vm: ChatViewModel) {
    val c = ModuleAskInfo.of(a.card.raw ?: return)
    val v = ModuleSwitchText.ask(c)
    val pending = a.status == "pending"
    var busy by remember(a.id) { mutableStateOf<String?>(null) }
    var failed by remember(a.id) { mutableStateOf(false) }
    fun go(d: String) { busy = d; failed = false; vm.decide(a, d) { ok -> busy = null; failed = !ok } }
    Box(Modifier.padding(top = 12.dp).appear()) {
        MuseCard(elevated = true, padding = PaddingValues(16.dp)) {
            Text(v.title.text(), style = MuseType.cardTitle, modifier = Modifier.semantics { heading() })
            Column(Modifier.padding(top = 8.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                listOf(v.lead, v.effect, v.note).filterNot { it.blank }.forEach { Text(it.text(), style = MuseType.body) }
                Text(v.scope.text(), style = MuseType.caption, color = Muse.textSecondary)
            }
            if (pending) {
                Column(Modifier.padding(top = 12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    a.opt("allow_once")?.let { o -> Pill(o.label, { go("allow_once") }, Modifier.fillMaxWidth(), kind = PillKind.Primary, enabled = busy == null) }
                    a.opt("deny")?.let { o -> Pill(o.label, { go("deny") }, Modifier.fillMaxWidth(), kind = PillKind.Ghost, enabled = busy == null) }
                    if (failed) Text(tr(R.string.ms_submit_failed), style = MuseType.caption, color = Muse.warn)
                }
            } else {
                Row(Modifier.padding(top = 10.dp), verticalAlignment = Alignment.CenterVertically) {
                    Icon(if (a.status == "approved") FamiliarIcons.check else FamiliarIcons.close, null, Modifier.size(16.dp), tint = Muse.textSecondary)
                    Text(ModuleSwitchText.decided(c, a.status).text(), style = MuseType.caption, color = Muse.textSecondary, modifier = Modifier.padding(start = 6.dp))
                }
            }
        }
    }
}

@Composable
fun ModuleSwitchCard(p: Presentation) {
    val g = LocalGraph.current
    val scope = rememberCoroutineScope()
    val d = p.data
    var undone by remember(p.id) { mutableStateOf(false) }
    var busy by remember(p.id) { mutableStateOf(false) }
    var failed by remember(p.id) { mutableStateOf(false) }
    val done = undone || p.state?.bool("undone") == true
    val line = ModuleSwitchText.result(d.str("name") ?: "", d.bool("on") == true, d.objs("also").mapNotNull { it.str("name") }, done, failed)
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        Text(line.text(), style = MuseType.body, modifier = Modifier.weight(1f))
        if (!done) Pill(tr(R.string.ms_undo), {
            busy = true; failed = false
            scope.launch {
                runCatching { g.client.request("modules.undo", dev.yoli.pam.proto.jsonOf("presentation_id" to p.id)) }
                    .onSuccess { undone = true }  // 表随 modules.updated 更新，回包不整表替换（r2 S21-F3）
                    .onFailure { failed = true }
                busy = false
            }
        }, kind = PillKind.Ghost, enabled = !busy, compact = true)
    }
}
