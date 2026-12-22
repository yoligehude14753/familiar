// 规则确认卡（approval `card.rule`，Core sentinel.propose_rule）：permissions.grant 不再直接写授权，而是把这条规则做成一张卡，
// 用户点了才写。卡上 kind 仍是 send（危险命令那一类是 danger），照普通发送卡 / 危险命令卡画就会说成「发送给…」「执行这条命令」，
// 所以先认 card.rule，改用规则自己的口径：「以后不用问 / 以后都不做」+「以后「what」不用再问你」+ 范围。
// 按钮只用卡上下发的 options（文字也是 Core 那边写好的），点了回传那个 option_id —— 范围和寿命全由 Core 按这张卡解析，端上不再拼。
// 和 web lib/ruleCard.ts + components/RuleApprovalCard.tsx 同一套文案与判断；纯函数给资源 id + 参数（Txt），单测按 res/values 解析。
package dev.yoli.pam.ui

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import dev.yoli.pam.R
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.serialization.json.JsonObject

/** 这张规则本身：effect = allow（以后不用问）/ deny（以后都不做）；scope_kind + scope_value 是范围；what 是 Core 给的那件事 */
data class RuleAsk(val effect: String, val scopeKind: String, val scopeValue: String, val what: String) {
    val deny get() = effect == "deny"
}

/** 卡上真正能建立规则的那几个选项：main 是和 rule.effect 同向的那一档排最前（主按钮），more 是「这一次」那些（小按钮） */
data class RuleButtons(val main: List<ApprovalOpt>, val more: List<ApprovalOpt>)

object RuleCard {
    /** 范围里认得的渠道（认不出的原样写，像 web 一样不退成「消息」） */
    private val CHANNELS = setOf("email", "sms", "message", "call", "notification", "connector")

    /** card.rule → 规则；没有 / 方向认不出（老 Core 的普通卡）→ null。
     *  what 认 rule.what，取不到就用卡上的 subject（Core 两处写的是同一句）。 */
    fun of(c: JsonObject): RuleAsk? {
        val r = c.obj("rule") ?: return null
        val effect = r.str("effect")?.trim().orEmpty()
        if (effect != "allow" && effect != "deny") return null
        val what = r.str("what")?.trim().orEmpty().ifBlank { c.str("subject").orEmpty().trim() }
        return RuleAsk(effect, r.str("scope_kind")?.trim().orEmpty(), r.str("scope_value")?.trim().orEmpty(), what)
    }

    /** 卡的类别 + 一句话：允许的规则说「以后……不用再问你」，拒绝的规则说「以后都不做」；what 是 Core 给的这件事（如「给 bob 发邮件」） */
    fun title(r: RuleAsk): Pair<Txt, Txt> =
        Txt(if (r.deny) R.string.rc_cat_deny else R.string.rc_cat_allow) to when {
            r.deny && r.what.isNotBlank() -> Txt(R.string.rc_head_deny_fmt, listOf(r.what))
            r.deny -> Txt(R.string.rc_head_deny_any)
            r.what.isNotBlank() -> Txt(R.string.rc_head_allow_fmt, listOf(r.what))
            else -> Txt(R.string.rc_head_allow_any)
        }

    /** 这条规则管到哪儿：只对某个人 / 所有某个渠道 / 某个网站 / 某个服务的所有操作 / 这一类危险命令。
     *  取不到就不写这一行（危险命令那类另外把命中的类摆在后面，见 dangerClasses）。
     *  channel：渠道名怎么取（默认按界面语言；单测传自己的取字） */
    fun scope(r: RuleAsk, channel: (String) -> String = ::channelLabel): Txt? {
        val v = r.scopeValue
        return when (r.scopeKind) {
            "recipient" -> if (v.isBlank()) null else Txt(R.string.rc_scope_recipient_fmt, listOf(v))
            "channel" -> if (v.isBlank()) null else Txt(R.string.rc_scope_channel_fmt, listOf(if (v in CHANNELS) channel(v) else v))
            "domain" -> if (v.isBlank()) null else Txt(R.string.rc_scope_domain_fmt, listOf(v))
            "connector_all_actions" -> if (v.isBlank()) null else Txt(R.string.rc_scope_connector_fmt, listOf(v))
            "danger_class" -> Txt(R.string.rc_scope_danger)
            else -> if (v.isBlank()) null else Txt(raw = v)
        }
    }

    /** 命中的那几类（给「这一类的命令：递归强制删除、提权」那一行用）；一类都没有 → null。
     *  sep：「、」（英文 ", "）由调用方按语言给 */
    fun dangerClasses(c: ApprovalCard, sep: String = tr(R.string.dg_sep)): String? {
        val labels = c.dangerClasses.map { it.label }.filter { it.isNotBlank() }
        return if (labels.isEmpty()) null else labels.joinToString(sep)
    }

    /** 卡上那句小字：点了才记下，之后可以撤掉（允许 / 拒绝两种说法不同） */
    fun note(r: RuleAsk): Txt = Txt(if (r.deny) R.string.rc_note_deny else R.string.rc_note_allow)

    /** 卡上真正能建立规则的那几个选项（文字全来自卡上下发的那一个）：和 rule.effect 同向的排在前面、当主按钮，
     *  反向的那一档（范围更宽 / 更窄）也当主按钮摆出来；其余（allow_once / deny / 会话级）进下面一行小按钮。
     *  一个规则选项都没有（Core 没下发文字）时退回显示全部，卡不至于点不了。 */
    fun buttons(a: Approval, r: RuleAsk): RuleButtons {
        val all = a.options
        val want = if (r.deny) "deny_always" else "allow_always"
        val yes = all.filter { it.decision == want }
        val no = all.filter { it.decision != want && (it.decision == "allow_always" || it.decision == "deny_always") }
        val main = yes + no
        return if (main.isEmpty()) RuleButtons(all, emptyList()) else RuleButtons(main, all.filter { it !in main })
    }

    /** 决定后那一行：按「这条规则记没记下」说，不说「已发送 / 没有发送」（规则卡背后没有在等执行的动作） */
    fun decided(a: Approval, r: RuleAsk): Pair<String, Txt>? {
        if (a.status == "pending") return null
        val granted = ApprovalGrants.granted(a)
        if (a.status == "timed_out" && a.stopReason != null) return "clock" to Txt(raw = a.stopReason) // 关掉功能时作废的卡：Core 写好的原因
        if (a.status == "timed_out") return "clock" to Txt(R.string.rc_expired)
        if (a.status == "denied") return "close" to when {
            a.decision == "deny_always" && granted != null -> Txt(R.string.apr_denied_g_fmt, listOf(granted))
            a.decision == "deny_always" && r.what.isNotBlank() -> Txt(R.string.rc_denied_head_fmt, listOf(r.what))
            a.decision == "deny_always" -> Txt(R.string.rc_denied_any)
            else -> Txt(R.string.rc_not_saved)
        }
        if (a.status != "approved") return null
        return "check" to when {
            a.decision == "deny_always" && granted != null -> Txt(R.string.rc_saved_g_fmt, listOf(granted))
            a.decision == "deny_always" && r.what.isNotBlank() -> Txt(R.string.rc_saved_deny_fmt, listOf(r.what))
            a.decision == "deny_always" -> Txt(R.string.rc_saved_deny_any)
            a.decision == "allow_always" && granted != null -> Txt(R.string.rc_saved_g_fmt, listOf(granted))
            a.decision == "allow_always" && r.what.isNotBlank() -> Txt(R.string.rc_saved_allow_fmt, listOf(r.what))
            a.decision == "allow_always" -> Txt(R.string.rc_saved_allow_any)
            else -> Txt(R.string.rc_not_saved_once)
        }
    }
}

/** 规则确认卡：标题 + 来源；危险命令那类把命令原文和命中的类摆出来（记的是「这一类以后不用问」，不是执行这一次）；
 *  其余列出规则和范围；按钮全用卡上下发的 label，点下去回传 option_id。 */
@Composable
fun RuleApprovalCardView(a: Approval, vm: ChatViewModel, name: String) {
    val c = a.card
    val r = c.rule ?: return
    val pending = a.status == "pending"
    val danger = c.kind == "danger"
    var busy by remember(a.id) { mutableStateOf<String?>(null) }
    fun go(o: ApprovalOpt) {
        busy = o.id
        vm.decide(a, o.decision, optionId = o.id) { busy = null } // 失败的提示在 decideNow 里；卡保持待确认
    }
    val (cat, head) = RuleCard.title(r)
    val buttons = RuleCard.buttons(a, r)
    Box(Modifier.padding(top = 12.dp).appear()) {
        MuseCard(elevated = true, padding = PaddingValues(16.dp)) {
            Row(verticalAlignment = Alignment.Top) {
                Icon(if (danger) FamiliarIcons.warn else FamiliarIcons.shield, null, Modifier.size(24.dp), tint = if (danger) Muse.warn else Muse.text)
                Column(Modifier.padding(start = 10.dp).weight(1f)) {
                    Text("${cat.text()} · ${head.text()}", style = MaterialTheme.typography.titleSmall.copy(fontWeight = FontWeight.SemiBold),
                        color = Muse.text, maxLines = 3, overflow = TextOverflow.Ellipsis, modifier = Modifier.semantics { heading() })
                    approvalSourceLine(a)?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = Muse.textTertiary, modifier = Modifier.padding(top = 2.dp)) }
                }
            }
            if (danger) {
                // 记的是「这一类的命令」（门类），不是执行这一次：命令原文 + 命中哪几类
                Box(Modifier.padding(top = 8.dp).fillMaxWidth()) {
                    Text(c.command.ifBlank { r.what }, style = MaterialTheme.typography.bodySmall.copy(fontFamily = FontFamily.Monospace),
                        color = Muse.text, maxLines = 4, overflow = TextOverflow.Ellipsis)
                }
                RuleCard.dangerClasses(c)?.let { classes ->
                    Text(tr(R.string.rc_danger_classes_fmt, tr(R.string.rc_scope_danger), classes),
                        style = MaterialTheme.typography.bodySmall, color = Muse.textSecondary, modifier = Modifier.padding(top = 4.dp))
                }
            } else {
                if (r.what.isNotBlank()) Field(tr(R.string.rc_f_rule)) { Text(r.what, style = MaterialTheme.typography.bodyMedium, color = Muse.text) }
                RuleCard.scope(r)?.let { Field(tr(R.string.rc_f_range)) { Text(it.text(), style = MaterialTheme.typography.bodyMedium, color = Muse.text) } }
            }
            Text(RuleCard.note(r).text(), style = MaterialTheme.typography.bodySmall, color = Muse.textTertiary, modifier = Modifier.padding(top = 8.dp))
            if (pending) {
                if (buttons.main.isNotEmpty()) Row(Modifier.padding(top = 14.dp).fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    buttons.main.forEachIndexed { i, o ->
                        Pill(if (busy == o.id) tr(R.string.apr_working) else o.label, { go(o) }, Modifier.weight(1f),
                            kind = if (i == 0) PillKind.Primary else PillKind.Secondary, enabled = busy == null)
                    }
                }
                if (buttons.more.isNotEmpty()) Row(Modifier.padding(top = 8.dp).fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(16.dp)) {
                    buttons.more.forEach { o ->
                        Text(if (busy == o.id) tr(R.string.apr_working) else o.label,
                            style = MaterialTheme.typography.labelMedium, color = if (o.decision.startsWith("deny")) Muse.textSecondary else Muse.accent,
                            modifier = Modifier.clickable(busy == null) { go(o) }.padding(vertical = 4.dp))
                    }
                }
            } else RuleCard.decided(a, r)?.let { (ic, t) ->
                Row(Modifier.padding(top = 12.dp), verticalAlignment = Alignment.Top) {
                    Icon(when (ic) { "check" -> FamiliarIcons.check; "clock" -> FamiliarIcons.clock; else -> FamiliarIcons.close }, null, Modifier.padding(top = 1.dp).size(16.dp),
                        tint = if (ic == "check") Muse.success else Muse.textSecondary)
                    Text(t.text(), style = MaterialTheme.typography.bodySmall, color = Muse.textSecondary, modifier = Modifier.padding(start = 6.dp))
                }
            }
        }
    }
}
