// 危险命令卡（T-041，approval card.kind=danger，Core danger.py；原型 R2 危险确认 730:17 / B01–B15）。和 web lib/dangerCard.ts + DangerApprovalCard.tsx 同一套：
// 「危险命令 · 执行前需要你确认」、来源、设备 · 目录、完整命令（等宽，长了折叠可展开）、每类一行原因；「不执行」「执行」，下面「这一类以后不用问」（命中几类时「这几类以后不用问」）。
// 卡不进「全部允许」（ApprovalBatchRow 只收发送卡），系统通知上不能批（Core 的 approval.requested.notify.open_only）。纯函数给资源 id + 参数（Txt），单测按 res/values 解析。
package dev.yoli.pam.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import dev.yoli.pam.R
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.serialization.json.JsonObject

/** 命中的一类：key 是 Core shell_warn 的类名（rm_rf / sudo …），label / reason 是 Core 按语言拼好的 */
data class DangerClass(val key: String, val label: String, val reason: String)

/** 决定后的状态行：icon = check / clock / close；sub 是第二行小字 */
data class DangerStatus(val icon: String, val text: Txt, val sub: Txt? = null)

object DangerCard {
    /** 长命令默认显示的行数（B03）；超过就折叠、可展开 */
    const val FOLD_LINES = 6
    private const val FOLD_CHARS = 480

    fun classesOf(c: JsonObject): List<DangerClass> = c.objs("classes").mapNotNull { o ->
        o.str("key")?.takeIf { it.isNotBlank() }?.let { DangerClass(it, o.str("label").orEmpty().ifBlank { it }, o.str("reason").orEmpty()) }
    }

    fun isLong(cmd: String) = cmd.split('\n').size > FOLD_LINES || cmd.length > FOLD_CHARS


    /** 「设备：工作室的电脑 · 在 ~/Downloads 中」；没给目录只写设备 */
    fun where(a: Approval): Txt? {
        val dev = a.card.deviceDisplay
        val cwd = a.card.cwd
        return when {
            dev.isNotBlank() && cwd.isNotBlank() -> Txt(R.string.dg_where_fmt, listOf(dev, cwd))
            dev.isNotBlank() -> Txt(R.string.dg_where_dev_fmt, listOf(dev))
            cwd.isNotBlank() -> Txt(R.string.dg_where_cwd_fmt, listOf(cwd))
            else -> null
        }
    }

    fun reason(k: DangerClass) = if (k.reason.isNotBlank()) Txt(R.string.dg_reason_fmt, listOf(k.label, k.reason)) else Txt(raw = k.label)

    /** 记下的类：「以后递归强制删除、提权不用问」；sep 是「、」（英文 ", "），由调用方按语言给 */
    fun granted(a: Approval, sep: String): Txt? {
        val g = a.granted ?: return null
        if (g.scope != "danger_class" || g.effect != "allow") return null
        val labels = g.labels.ifEmpty { a.card.dangerClasses.map { it.label } }
        return if (labels.isEmpty()) null else Txt(R.string.dg_granted_fmt, listOf(labels.joinToString(sep)))
    }

    /** 决定后只写真实结果：批了还没回来「已批准 · 正在执行」；跑完「已执行 · 在手机上批准」；报错 / 离线照 Core 的 outcome.label；待批 null。
     *  记了类的那段先用 text 取成字再填进去（单测传自己的取字） */
    fun status(a: Approval, name: String, sep: String, text: (Txt) -> String = { it.text() }): DangerStatus? {
        val label = a.outcomeLabel
        when (a.status) {
            "pending" -> return null
            "denied" -> return DangerStatus("close", Txt(R.string.dg_denied))
            "timed_out" -> return if (a.outcomeState == "voided" && label != null) DangerStatus("close", Txt(raw = label))
                else DangerStatus("clock", Txt(R.string.dg_expired_fmt, listOf(name)))
        }
        val g = granted(a, sep)
        val sub = g?.let { Txt(R.string.dg_granted_sub) }
        fun withG(fmt: Int, plain: Int, alt: String?): Txt = (g?.let(text) ?: alt)?.let { Txt(fmt, listOf(it)) } ?: Txt(plain)
        return when (a.outcomeState) {
            "ran" -> DangerStatus("check", withG(R.string.dg_ran_fmt, R.string.dg_ran, a.decidedWhere), sub)
            "ran_failed", "offline", "failed" -> DangerStatus("close", label?.let { Txt(raw = it) } ?: Txt(R.string.dg_ran), sub)
            "unknown" -> DangerStatus("clock", label?.let { Txt(raw = it) } ?: Txt(R.string.dg_running), sub)
            else -> DangerStatus("clock", withG(R.string.dg_running_fmt, R.string.dg_running, null), sub)
        }
    }

    /** 待批时卡所在的设备掉线了：「执行」点不了（B12）。device_id 空 = 服务器工作区，不查；设备列表里没有这台也不拦（交给 Core 判） */
    fun deviceOffline(a: Approval, devices: List<JsonObject>?): Boolean {
        val id = a.card.deviceId.ifBlank { return false }
        val d = devices?.firstOrNull { it.str("node_id") == id } ?: return false
        return (d["online"] as? kotlinx.serialization.json.JsonPrimitive)?.content == "false"
    }
}

@Composable
fun DangerApprovalCardView(a: Approval, vm: ChatViewModel, name: String) {
    val c = a.card
    val pending = a.status == "pending"
    var busy by remember(a.id) { mutableStateOf<String?>(null) }
    var open by rememberSaveable(a.id) { mutableStateOf(false) }
    val long = DangerCard.isLong(c.command)
    val sep = tr(R.string.dg_sep)
    fun go(d: String, scope: String? = null) {
        busy = d
        // option_id：卡上实际点的那一项（Core 按它取决定 / 范围），同 web DangerApprovalCard
        vm.decide(a, d, scope = scope, optionId = optionIdOf(a, d, scope)) { busy = null } // 失败的提示在 decideNow 里；卡保持待确认
    }
    Box(Modifier.padding(top = 12.dp).appear()) {
        MuseCard(elevated = true, padding = PaddingValues(16.dp)) {
            Row(verticalAlignment = Alignment.Top) {
                Icon(FamiliarIcons.warn, null, Modifier.size(24.dp), tint = Muse.warn)
                Column(Modifier.padding(start = 10.dp).weight(1f)) {
                    Text(tr(R.string.dg_title), style = MaterialTheme.typography.titleSmall.copy(fontWeight = FontWeight.SemiBold), color = Muse.text,
                        modifier = Modifier.semantics { heading() })
                    approvalSourceLine(a)?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = Muse.textTertiary, modifier = Modifier.padding(top = 2.dp)) }
                }
            }
            DangerCard.where(a)?.let { Text(it.text(), style = MaterialTheme.typography.bodyMedium, color = Muse.textSecondary, modifier = Modifier.padding(top = 10.dp)) }
            val full = tr(R.string.dg_full_cmd)
            Box(Modifier.padding(top = 8.dp).fillMaxWidth().clip(RoundedCornerShape(10.dp)).background(Muse.fill)
                .horizontalScroll(rememberScrollState()).padding(horizontal = 12.dp, vertical = 10.dp).semantics { contentDescription = full }) {
                Text(c.command, style = MaterialTheme.typography.bodySmall.copy(fontFamily = FontFamily.Monospace), color = Muse.text,
                    maxLines = if (long && !open) DangerCard.FOLD_LINES else Int.MAX_VALUE)
            }
            if (long) Text(tr(if (open) R.string.dg_collapse else R.string.dg_expand), style = MaterialTheme.typography.labelMedium, color = Muse.accent,
                modifier = Modifier.padding(top = 4.dp).clickable { open = !open }.padding(vertical = 4.dp))
            Column(Modifier.padding(top = 8.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                c.dangerClasses.forEach { k -> Text("• " + DangerCard.reason(k).text(), style = MaterialTheme.typography.bodyMedium, color = Muse.text) }
            }
            if (pending) {
                val devices = if (c.deviceId.isNotBlank()) {
                    val g = LocalGraph.current
                    val l = rememberLoader { g.client.request("devices.list").objs("devices") }
                    ReloadOn(l, "devices.updated")
                    l.data
                } else null
                val offline = DangerCard.deviceOffline(a, devices)
                if (offline) Text(tr(R.string.dg_offline), style = MaterialTheme.typography.bodySmall, color = Muse.warn,
                    modifier = Modifier.padding(top = 10.dp).semantics { liveRegion = LiveRegionMode.Polite })
                Row(Modifier.padding(top = 14.dp).fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    a.opt("deny")?.let { o -> Pill(if (busy == "deny") tr(R.string.apr_working) else o.label, { go("deny") }, Modifier.weight(1f), enabled = busy == null) }
                    a.opt("allow_once")?.let { o -> Pill(if (busy == "allow_once") tr(R.string.apr_working) else o.label, { go("allow_once") }, Modifier.weight(1f),
                        kind = PillKind.Primary, enabled = busy == null && !offline) }
                }
                a.grantOpts().firstOrNull()?.let { o ->
                    Pill(if (busy == "allow_always") tr(R.string.apr_working) else o.label, { go("allow_always", o.scope) },
                        Modifier.padding(top = 8.dp).fillMaxWidth(), enabled = busy == null && !offline)
                }
            } else DangerCard.status(a, name, sep)?.let { st ->
                Row(Modifier.padding(top = 12.dp).semantics { liveRegion = LiveRegionMode.Polite }, verticalAlignment = Alignment.Top) {
                    Icon(when (st.icon) { "check" -> FamiliarIcons.check; "clock" -> FamiliarIcons.clock; else -> FamiliarIcons.close }, null, Modifier.padding(top = 1.dp).size(16.dp),
                        tint = if (st.icon == "check") Muse.success else Muse.textSecondary)
                    Column(Modifier.padding(start = 6.dp)) {
                        Text(st.text.text(), style = MaterialTheme.typography.bodySmall, color = Muse.textSecondary)
                        st.sub?.let { Text(it.text(), style = MaterialTheme.typography.bodySmall, color = Muse.textTertiary) }
                    }
                }
            }
        }
    }
}
