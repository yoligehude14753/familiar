// 聊天里的审批卡（specs/cards-approval.md）：只有两类，对外发送（send）和付款（payment）；只渲染 Core 给的 card，不读原始参数。
// 卡插在发起它的那条助手消息后面（ChatScreen）；待批：拒绝 / 批准 + 更多选项（只对这个任务…）；决定后原位收成一行状态；超时显示已过期。
package dev.yoli.pam.ui

import android.graphics.BitmapFactory
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Checkbox
import androidx.compose.material3.CheckboxDefaults
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.res.dimensionResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
import dev.yoli.pam.Graph
import dev.yoli.pam.R
import dev.yoli.pam.net.AuthApi
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonObject
import okhttp3.Request
import java.text.NumberFormat
import java.util.Currency

/** 付款卡的说法按这一下实际做的事（card.stage）；没有 stage（网页结账 / 老 Core）沿用原来的说法 */
object PayStage {
    val STAGES = setOf("review", "order", "pay")
    data class Res(val cat: Int, val head: Int, val headAny: Int, val expired: Int, val denied: Int, val allowed: Int)
    fun of(stage: String?): Res = when (stage) {
        "review" -> Res(R.string.apr_t_review, R.string.apr_h_review_fmt, R.string.apr_h_review_any_fmt, R.string.apr_expired_review, R.string.apr_denied_review, R.string.apr_allowed_review)
        "order" -> Res(R.string.apr_t_order, R.string.apr_h_checkout_fmt, R.string.apr_h_checkout_any_fmt, R.string.apr_expired_pay, R.string.apr_denied_pay, R.string.apr_allowed_order)
        "pay" -> Res(R.string.apr_t_pay, R.string.apr_h_pay_fmt, R.string.apr_h_pay_any_fmt, R.string.apr_expired_paid, R.string.apr_denied_paid, R.string.apr_allowed_pay)
        else -> Res(R.string.apr_t_checkout, R.string.apr_h_checkout_fmt, R.string.apr_h_checkout_any_fmt, R.string.apr_expired_pay, R.string.apr_denied_pay, R.string.apr_allowed_pay)
    }
}

/** 卡片标题：(类别, 一句话)。取不到收件人 / 商户 / 站点时换成不带对象的句子，不出现残缺句。通知标题也用它。
 *  规则确认卡（card.rule）先说规则自己的口径（「以后不用问」/「以后都不做」），不套「给谁发…」 */
fun titleOf(c: ApprovalCard, name: String): Pair<String, String> {
    c.rule?.let { r -> val (cat, head) = RuleCard.title(r); return cat.text() to head.text() }
    if (c.kind == "payment") {
        val m = c.domain.ifBlank { c.merchant } // 照 Muse ios-02：标题里写域名，商户名在商户行
        val s = PayStage.of(c.stage)
        return tr(s.cat) to if (m.isNotBlank()) tr(s.head, name, m) else tr(s.headAny, name)
    }
    if (c.headline.isNotBlank()) return c.category.ifBlank { tr(R.string.apr_t_connector) } to c.headline
    val who = c.who
    fun h(with: Int, without: Int) = if (who.isNotBlank()) tr(with, name, who) else tr(without, name)
    return when (c.channel) {
        "email" -> tr(R.string.apr_t_email) to h(R.string.apr_h_email_fmt, R.string.apr_h_email_any_fmt)
        "sms" -> tr(R.string.apr_t_sms) to h(R.string.apr_h_sms_fmt, R.string.apr_h_sms_any_fmt)
        "call" -> tr(R.string.apr_t_call) to h(R.string.apr_h_call_fmt, R.string.apr_h_call_any_fmt)
        // 网页提交 / 上传也属于「对外发送」（只有发送、付款两类）；类别统一，一句话里说清是提交还是上传
        "web" -> tr(R.string.apr_t_send) to if (c.attachments.isNotEmpty()) h(R.string.apr_h_upload_fmt, R.string.apr_h_upload_any_fmt)
                 else h(R.string.apr_h_submit_fmt, R.string.apr_h_submit_any_fmt)
        "notification" -> tr(R.string.apr_t_notification) to h(R.string.apr_h_notification_fmt, R.string.apr_h_notification_any_fmt)
        "connector" -> tr(R.string.apr_t_connector) to h(R.string.apr_h_connector_fmt, R.string.apr_h_connector_any_fmt)
        // 手机操作器在某个 App 里要点会对外生效的按钮（Core phone.task.tap）：写清哪个 App、哪个按钮，不套「发消息」
        "device" -> tr(R.string.apr_t_device) to tr(R.string.apr_h_device_fmt, name, who)
        // 读过外来内容的这一轮里，命令要访问内网 / 本机地址（Core lan_guard）
        "local_net" -> tr(R.string.apr_t_local_net) to h(R.string.apr_h_local_net_fmt, R.string.apr_h_local_net_any_fmt)
        "app" -> tr(R.string.apr_t_app) to (if (who.isNotBlank()) tr(R.string.apr_h_app_fmt, name, who, c.intent) else tr(R.string.apr_h_app_any_fmt, name, c.intent))
        else -> tr(R.string.apr_t_message) to h(R.string.apr_h_message_fmt, R.string.apr_h_message_any_fmt)
    }
}

/** 这次点的决定对应卡上哪一项（option_id）：范围有就给同范围的那一项，没有就按决定取第一项；卡上没有这一项 → null（不带）。
 *  和 web lib/approvalOptions optionIdOf 同一规则：规则确认卡必须靠它，其余卡带上让 Core 按卡解析范围 / 寿命 */
fun optionIdOf(a: Approval, decision: String, scope: String?): String? =
    (if (scope != null) a.options.firstOrNull { it.decision == decision && it.scope == scope } else a.options.firstOrNull { it.decision == decision })?.id

/** 待批卡上的选项都来自 Core 的 options（文字只来自模型）：没有文字的不显示、端上不补默认文字 */
fun Approval.opt(id: String): ApprovalOpt? = options.firstOrNull { it.id == id }
/** 批量行「全部 X」的字：只用各卡自己（模型写的）同一个选项的 label，且每张卡的字一致才有；不一致 / 缺一张就没有这个批量按钮，端上不写死「全部允许 / 全部拒绝」。和 web approvalOptions.batchLabel 同一规则 */
fun batchLabel(items: List<Approval>, id: String): String? {
    val ls = items.map { it.opt(id)?.label?.trim().orEmpty() }
    return ls.firstOrNull()?.takeIf { it.isNotEmpty() && ls.all { l -> l == it } }
}
/** 一次点击放权的选项（decision=allow_always） */
fun Approval.grantOpts(): List<ApprovalOpt> = options.filter { it.decision == "allow_always" }
/** 放进「更多选项」的：这一类来源 / 这个范围的允许和拒绝 */
fun Approval.moreOpts(): List<ApprovalOpt> = options.filter { it.decision !in setOf("allow_once", "deny", "allow_always", "dismiss") }

object ApprovalGrants {
    /** 决定后状态行「· 以后…」那一段：Core 在 granted.text 里按界面语言拼好，端上直接显示；没有就 null */
    fun granted(a: Approval): String? = a.granted?.text?.takeIf { it.isNotBlank() }
}

/** 手机 App 里的发送 / 删除（channel=app）的放权说法：scope = batch（这件事里同类的）/ app（value 是 App 名）/ kind（value 是 risk）；
 *  risk = outbound（发送）/ destructive（删除），认不出时 null（不给按钮、状态行用旧说法） */
object PhoneGrants {
    fun allow(scope: String, value: String, risk: String?): Pair<Int, String?>? = when (scope) {
        "app" -> if (value.isBlank()) null else when (risk) {
            "outbound" -> R.string.apr_g_phone_app_send_fmt to value; "destructive" -> R.string.apr_g_phone_app_delete_fmt to value; else -> null
        }
        "kind" -> when (value) { "outbound" -> R.string.apr_g_phone_kind_send to null; "destructive" -> R.string.apr_g_phone_kind_delete to null; else -> null }
        else -> null
    }

    fun deny(scope: String, value: String, risk: String?): Pair<Int, String?>? = when (scope) {
        "app" -> if (value.isBlank()) null else when (risk) {
            "outbound" -> R.string.apr_gd_phone_app_send_fmt to value; "destructive" -> R.string.apr_gd_phone_app_delete_fmt to value; else -> null
        }
        "kind" -> when (value) { "outbound" -> R.string.apr_gd_phone_kind_send to null; "destructive" -> R.string.apr_gd_phone_kind_delete to null; else -> null }
        else -> null
    }

    /** 设置 › 权限「记住的选择」一条（grants.list）：带 phone 时按 App / 手机上说，不露 scope_value；没有 phone 或认不出 risk 时 null */
    fun saved(o: JsonObject): Pair<Int, String?>? {
        val p = o.obj("phone") ?: return null
        val risk = p.str("risk")
        val app = p.str("app")?.takeIf { it.isNotBlank() }
        val (scope, value) = if (app != null) "app" to app else "kind" to risk.orEmpty()
        return if (o.str("effect") == "allow") allow(scope, value, risk) else deny(scope, value, risk)
    }
}

fun grantText(label: Int, arg: String?) = if (arg != null) tr(label, arg) else tr(label)

internal fun channelLabel(ch: String) = when (ch) {
    "email" -> tr(R.string.apr_ch_email); "sms" -> tr(R.string.apr_ch_sms); "call" -> tr(R.string.apr_ch_call)
    "notification" -> tr(R.string.apr_ch_notification); "connector" -> tr(R.string.apr_ch_connector)
    else -> tr(R.string.apr_ch_message)
}

internal fun approvalSourceLine(a: Approval): String? = a.via?.let { (kind, title) -> viaLine(kind, title) } ?: when (a.sourceKind) {
    "schedule" -> if (a.sourceTitle.isNotBlank()) tr(R.string.apr_from_schedule_fmt, a.sourceTitle) else tr(R.string.apr_from_schedule)
    "idea" -> if (a.sourceTitle.isNotBlank()) tr(R.string.apr_from_idea_fmt, a.sourceTitle) else tr(R.string.apr_from_idea)
    "feed" -> tr(R.string.apr_from_feed)
    "proactive" -> tr(R.string.apr_from_proactive)
    else -> null
}

/** 子任务 / 工作流步骤在等的卡：卡上写明是哪件后台的事在等 */
fun viaLine(kind: String, title: String): String = when {
    kind == "workflow" && title.isNotBlank() -> tr(R.string.apr_via_workflow_fmt, title)
    kind == "workflow" -> tr(R.string.apr_via_workflow)
    title.isNotBlank() -> tr(R.string.apr_via_subagent_fmt, title)
    else -> tr(R.string.apr_via_subagent)
}

/** 金额：minor 按币种的小数位换算（JPY / KRW 是 0 位）；没给币种时只显示数字、最多两位小数，不套系统默认币种（和 web 一致） */
fun money(minor: Long?, cur: String, amount: Double?): String {
    if (minor == null && amount == null) return ""
    val c = cur.takeIf { it.isNotBlank() }?.let { runCatching { Currency.getInstance(it.uppercase()) }.getOrNull() }
    if (c == null) {
        val v = minor?.let { it / 100.0 } ?: amount!!
        return NumberFormat.getNumberInstance().apply { maximumFractionDigits = 2 }.format(v)
    }
    val digits = c.defaultFractionDigits.coerceAtLeast(0)
    val v = minor?.let { it / Math.pow(10.0, digits.toDouble()) } ?: amount!!
    return NumberFormat.getCurrencyInstance().apply { currency = c; minimumFractionDigits = digits; maximumFractionDigits = digits }.format(v)
}

/** 决定后的状态行（CA-15/CA-16）：(是否成功, 文案)；pending 返回 null。Core 给了 decided_where（在哪儿、谁定的）就接在后面，过期的不接 */
/** 批过 / 拒过 / 过期的审批卡收成一行（嵌在手机任务卡里那种）：标题 + 结果，点开是整张卡原样（要发的原文、要付的金额和对象、结果），是「我批准过什么」的凭据 */
@Composable
fun DecidedApprovalRow(a: Approval, vm: ChatViewModel, name: String) {
    val (cat, head) = titleOf(a.card, name)
    DoneRow("$cat · $head", statusLine(a, name)?.second, emptyList(), body = { ApprovalCardView(a, vm, name) })
}

fun statusLine(a: Approval, name: String): Pair<String, String>? {
    // 规则确认卡只有「记下哪条规则」这一种结果（没有要执行的东西），说法在 RuleCard 里，不套「没有发送」
    val rule = a.card.rule
    val st = (if (rule != null) RuleCard.decided(a, rule)?.let { (ic, t) -> ic to t.text() } else decidedLine(a, name)) ?: return null
    return ApprovalOutcome.apply(a, if (a.decidedWhere != null && a.status != "timed_out") st.first to "${st.second} · ${a.decidedWhere}" else st)
}

/** 批准后的结果 / 没批就作废（Core 拼好的 outcome.label，T-184）：作废的整句换掉「已过期」，批准的接在后面；和 web lib/approvalOutcome.ts 同一套 */
object ApprovalOutcome {
    fun apply(a: Approval, st: Pair<String, String>): Pair<String, String> {
        val label = a.outcomeLabel ?: return st
        return when {
            a.outcomeState == "voided" -> if (a.status == "timed_out") "close" to label else st
            a.status != "approved" -> st
            else -> (if (a.outcomeState == "unknown") "clock" else if (a.outcomeState in setOf("sent", "paid")) st.first else "close") to "${st.second} · $label"
        }
    }
}

private fun decidedLine(a: Approval, name: String): Pair<String, String>? {
    val pay = a.card.kind == "payment"
    val who = a.card.who
    // 网页卡（channel=web）：提交 / 上传，不说“发送”（tools-subagent-prompts §6.3）
    val web = a.card.channel == "web"
    val upload = web && a.card.attachments.isNotEmpty()
    val inApp = a.card.channel == "app"
    val device = a.card.channel == "device"
    val localNet = a.card.channel == "local_net"
    val granted = ApprovalGrants.granted(a)
    return when (a.status) {
        "timed_out" -> "clock" to when {
            a.stopReason != null -> a.stopReason  // 关掉功能时作废的卡：Core 写好「因功能关闭停止」
            pay -> tr(PayStage.of(a.card.stage).expired)
            inApp -> tr(R.string.apr_expired_app)
            device -> tr(R.string.apr_expired_device)
            localNet -> tr(R.string.apr_expired_local_net)
            upload -> tr(R.string.apr_expired_upload_fmt, name)
            web -> tr(R.string.apr_expired_submit_fmt, name)
            else -> tr(R.string.apr_expired_send_fmt, name)
        }
        "denied" -> "close" to when {
            pay -> tr(PayStage.of(a.card.stage).denied)
            a.decision == "deny_always" && granted != null -> tr(R.string.apr_denied_g_fmt, granted)
            a.decision == "deny_always" && who.isNotBlank() && !inApp -> if (web) tr(R.string.apr_denied_always_site) else tr(R.string.apr_denied_always_fmt, who)
            a.decision == "deny_session" && a.sourceKind == "schedule" -> tr(R.string.apr_denied_schedule)
            device -> tr(R.string.apr_denied_device)
            localNet -> tr(R.string.apr_denied_local_net)
            upload -> tr(R.string.apr_denied_upload)
            web -> tr(R.string.apr_denied_submit)
            inApp -> tr(R.string.apr_denied_app)
            else -> tr(R.string.apr_denied_send)
        }
        "approved" -> "check" to if (pay) tr(PayStage.of(a.card.stage).allowed) else {
            val t = when {
                a.decision == "allow_always" && granted != null -> tr(R.string.apr_allowed_g_fmt, granted)
                a.decision == "allow_always" && who.isNotBlank() && !inApp -> if (web) tr(R.string.apr_allowed_always_site) else tr(R.string.apr_allowed_always_fmt, who)
                a.decision == "allow_session" -> when (a.sourceKind) {
                    "schedule" -> tr(R.string.apr_allowed_schedule); "idea" -> tr(R.string.apr_allowed_idea)
                    "feed" -> tr(R.string.apr_allowed_feed); else -> tr(R.string.apr_allowed_task)
                }
                else -> tr(R.string.apr_allowed)
            }
            if (a.edited) t + tr(R.string.apr_as_edited) else t
        }
        else -> null
    }
}

/** 字段行：标签列宽按语言定（apr_label_w：中文 56dp，英文 88dp，Attachments / Merchant 不折行）；tag = 标签下一行的 accent 小字（已改写） */
@Composable
internal fun Field(label: String, tag: String? = null, content: @Composable () -> Unit) {
    Row(Modifier.fillMaxWidth().padding(top = 6.dp), verticalAlignment = Alignment.Top) {
        Column(Modifier.width(dimensionResource(R.dimen.apr_label_w)).padding(top = 2.dp, end = 8.dp)) {
            Text(label, style = MaterialTheme.typography.bodySmall, color = Muse.textTertiary)
            tag?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = Muse.accent) }
        }
        Box(Modifier.weight(1f)) { content() }
    }
}

@Composable
private fun ReviewOrder(url: String, overlay: Boolean, modifier: Modifier = Modifier) {
    val ctx = androidx.compose.ui.platform.LocalContext.current
    val open = {
        val u = android.net.Uri.parse(url)
        if (u.scheme == "http" || u.scheme == "https")
            runCatching { ctx.startActivity(android.content.Intent(android.content.Intent.ACTION_VIEW, u).addFlags(android.content.Intent.FLAG_ACTIVITY_NEW_TASK)) }
        Unit
    }
    val base = if (overlay) modifier.clip(RoundedCornerShape(50)).background(Muse.elevated).clickable(onClick = open).padding(horizontal = 12.dp, vertical = 6.dp)
               else modifier.padding(top = 8.dp).clip(RoundedCornerShape(50)).clickable(onClick = open).padding(vertical = 4.dp)
    Row(base, verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
        Text(tr(R.string.apr_review_order), style = MaterialTheme.typography.labelMedium.copy(fontWeight = FontWeight.SemiBold), color = if (overlay) Muse.text else Muse.accent)
        Icon(FamiliarIcons.ext, null, Modifier.size(14.dp), tint = if (overlay) Muse.text else Muse.accent)
    }
}

@Composable
private fun Shot(path: String, review: String = "") {
    val g = LocalGraph.current
    var img by remember(path) { mutableStateOf<ImageBitmap?>(null) }
    var big by remember { mutableStateOf(false) }
    LaunchedEffect(path) {
        img = withContext(Dispatchers.IO) {
            runCatching {
                val s = g.store.session() ?: return@runCatching null
                val t = dev.yoli.pam.net.AuthedUrl.of(path, s.coreUrl)
                g.http.newCall(Request.Builder().url(t.url).also { b -> if (t.bearer) b.header("Authorization", "Bearer ${s.accessToken}") }.build()).execute().use { r ->
                    if (!r.isSuccessful) null else r.body?.bytes()?.let { BitmapFactory.decodeByteArray(it, 0, it.size)?.asImageBitmap() }
                }
            }.getOrNull()
        }
    }
    val b = img ?: run { if (review.isNotBlank()) ReviewOrder(review, overlay = false); return }
    // 整页缩略图，不裁切（和 web 一致）；点开看大图
    Box(Modifier.padding(top = 10.dp).fillMaxWidth()) {
        Image(b, tr(R.string.apr_shot), Modifier.fillMaxWidth().clip(Squircle16).background(Muse.fill)
            .clickable(onClickLabel = tr(R.string.apr_shot_open)) { big = true }, contentScale = ContentScale.FillWidth)
        if (review.isNotBlank()) ReviewOrder(review, overlay = true, modifier = Modifier.align(Alignment.BottomEnd).padding(10.dp))
    }
    if (big) Dialog({ big = false }) {
        Image(b, tr(R.string.apr_shot), Modifier.fillMaxWidth().clip(Squircle16).clickable { big = false }, contentScale = ContentScale.FillWidth)
    }
}

@Composable
private fun BodyText(text: String) {
    var open by rememberSaveable(text) { mutableStateOf(false) }
    var over by remember(text) { mutableStateOf(false) }
    Column {
        Text(text, style = MaterialTheme.typography.bodyMedium, color = Muse.text, maxLines = if (open) Int.MAX_VALUE else 4, overflow = TextOverflow.Ellipsis,
            onTextLayout = { if (!open) over = it.hasVisualOverflow })
        if (over || open) Text(if (open) tr(R.string.apr_less) else tr(R.string.apr_more_text), style = MaterialTheme.typography.labelMedium, color = Muse.accent,
            modifier = Modifier.padding(top = 2.dp).clickable { open = !open })
    }
}

/** 付款卡的一样商品：edit 时左边勾选（留下 / 去掉）、名字下面件数加减；只读时去掉的行划掉。没有小计的行控件禁用 */
@Composable
private fun PayLineRow(l: PayLine, p: LinePick, edit: Boolean, enabled: Boolean, cur: String, onToggle: () -> Unit, onQty: (Int) -> Unit) {
    val off = !p.keep
    val keepLabel = tr(R.string.apr_line_keep_fmt, l.name)
    Row(Modifier.fillMaxWidth().padding(top = 8.dp), verticalAlignment = Alignment.Top) {
        if (edit) Checkbox(p.keep, { onToggle() }, enabled = enabled && PayLines.canToggle(l),
            modifier = Modifier.semantics { contentDescription = keepLabel },
            colors = CheckboxDefaults.colors(checkedColor = Muse.accent))
        Column(Modifier.weight(1f).padding(top = if (edit) 12.dp else 0.dp)) {
            Text(l.name, style = MaterialTheme.typography.bodyMedium.copy(textDecoration = if (off) TextDecoration.LineThrough else null),
                color = if (off) Muse.textTertiary else Muse.text, maxLines = 2, overflow = TextOverflow.Ellipsis)
            l.spec?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = Muse.textTertiary, maxLines = 2, overflow = TextOverflow.Ellipsis) }
            l.note?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = Muse.warn) }
            val q = p.qty
            if (edit && p.keep && q != null && PayLines.canChangeQty(l)) Row(Modifier.padding(top = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                QtyStep(FamiliarIcons.minus, tr(R.string.apr_line_less_fmt, l.name), enabled && q > PayLines.MIN_QTY) { onQty(q - 1) }
                Text("$q", style = MaterialTheme.typography.bodyMedium, color = Muse.text, textAlign = TextAlign.Center, modifier = Modifier.widthIn(min = 32.dp))
                QtyStep(FamiliarIcons.plus, tr(R.string.apr_line_more_fmt, l.name), enabled && q < PayLines.MAX_QTY) { onQty(q + 1) }
            }
        }
        Column(Modifier.padding(start = 8.dp, top = if (edit) 12.dp else 0.dp), horizontalAlignment = Alignment.End) {
            val sub = money(PayLines.subtotal(l, p), cur, null)
            if (sub.isNotBlank()) Text(sub, style = MaterialTheme.typography.bodyMedium.copy(textDecoration = if (off) TextDecoration.LineThrough else null),
                color = if (off) Muse.textTertiary else Muse.text)
            if (!(edit && p.keep && PayLines.canChangeQty(l))) p.qty?.let { Text(tr(R.string.apr_line_qty_fmt, it), style = MaterialTheme.typography.bodySmall, color = Muse.textTertiary) }
        }
    }
}

@Composable
private fun QtyStep(icon: androidx.compose.ui.graphics.vector.ImageVector, label: String, enabled: Boolean, onClick: () -> Unit) {
    Box(Modifier.size(28.dp).clip(CircleShape).background(Muse.fill).clickable(enabled, onClickLabel = label, onClick = onClick).alpha(if (enabled) 1f else 0.4f),
        contentAlignment = Alignment.Center) {
        Icon(icon, label, Modifier.size(14.dp), tint = Muse.text)
    }
}

/** 一张卡用哪种画法：工作流运行前确认 / 其余发送和付款。聊天里和工作流详情页同一套 */
enum class ApprovalLayout { Workflow, Standard }

fun approvalLayout(a: Approval): ApprovalLayout = when {
    a.card.kind == "workflow" -> ApprovalLayout.Workflow
    else -> ApprovalLayout.Standard
}

/** deletable：聊天里的卡，套统一的卡外壳（CardFrame：右上角恒可见的 ⋯，长按同样打开），菜单项取 Core 声明的 menu（待批的没有删除项）；工作流详情页等别处不套 */
@Composable
fun ApprovalAnyCard(a: Approval, vm: ChatViewModel, name: String, deletable: Boolean = false) {
    val card: @Composable () -> Unit = {
        when (approvalLayout(a)) {
            ApprovalLayout.Workflow -> WorkflowApprovalView(a, vm)
            ApprovalLayout.Standard -> ApprovalCardView(a, vm, name)
        }
    }
    if (deletable) ApprovalFrame(a, vm, card) else card()
}

/** 审批卡（付款 / 定时任务确认 / 危险命令 / 工作流 / 功能开关…都是它）的统一外壳：菜单项 = Core 的 menu；老 Core 没有 menu 时回退「已结束的才能删」（CardMenuLogic.fallbackApproval）。
 *  只换「⋯」从哪来，按钮（允许 / 拒绝 / 付款）不动；删除后卡怎么没的由 approval.deleted 事件定 */
@Composable
fun ApprovalFrame(a: Approval, vm: ChatViewModel, content: @Composable () -> Unit) {
    val ft = cardMenuFallbackText()
    val items = CardMenuLogic.resolve(a.menu) { CardMenuLogic.fallbackApproval(a.id, a.status, ft) }
    CardFrame(items, onGone = vm::dropAfterGone, content = content)
}

@Composable
fun ApprovalCardView(a: Approval, vm: ChatViewModel, name: String) {
    // 规则确认卡先认：danger 类规则的卡也带 kind=danger，但卡上没有要跑的命令，不能画成危险命令卡
    if (a.card.rule != null) { RuleApprovalCardView(a, vm, name); return }
    if (a.card.kind == "danger") { DangerApprovalCardView(a, vm, name); return }
    val c = a.card
    val pay = c.kind == "payment"
    val pending = a.status == "pending"
    val orig = c.body
    var body by rememberSaveable(a.id) { mutableStateOf(vm.drafts[a.id] ?: c.editedBody ?: orig) }
    var editing by rememberSaveable(a.id) { mutableStateOf(false) }
    var busy by remember(a.id) { mutableStateOf<String?>(null) }
    var menu by remember { mutableStateOf(false) }
    val changed = body != orig
    LaunchedEffect(body) { if (changed && body.isNotBlank()) vm.drafts[a.id] = body else vm.drafts.remove(a.id) }
    val editLines = pay && pending && c.linesEditable && c.lines.isNotEmpty()
    var picks by remember(a.id, c.lines) { mutableStateOf(PayLines.defaults(c.lines)) }
    fun go(d: String, scope: String? = null) {
        if (d.startsWith("allow") && changed && body.isBlank()) { vm.toast(tr(R.string.apr_body_empty)); return }
        busy = if (scope != null) "$d:$scope" else d
        val keep = if (editLines && d == "allow_once") PayLines.keep(c.lines, picks) else null
        vm.decide(a, d, body.takeIf { changed && d.startsWith("allow") }, scope = scope, keep = keep,
            optionId = optionIdOf(a, d, scope)) { busy = null }
    }
    val (cat, head) = titleOf(c, name)
    Box(Modifier.padding(top = 12.dp).appear()) {
        MuseCard(elevated = true, padding = PaddingValues(16.dp)) {
            Row(verticalAlignment = Alignment.Top) {
                Icon(if (pay) FamiliarIcons.cart else FamiliarIcons.plane, null, Modifier.size(24.dp), tint = Muse.text)
                Column(Modifier.padding(start = 10.dp).weight(1f)) {
                    Text("$cat · $head", style = MaterialTheme.typography.titleSmall.copy(fontWeight = FontWeight.SemiBold), color = Muse.text,
                        modifier = Modifier.semantics { heading() })
                    approvalSourceLine(a)?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = Muse.textTertiary, modifier = Modifier.padding(top = 2.dp)) }
                }
            }
            if (pay) {
                val pv = PayCardView.of(a, name)
                pv.notice?.let { Text(it.text(), style = MaterialTheme.typography.bodySmall, color = Muse.textTertiary, modifier = Modifier.padding(top = 8.dp)) }
                // 照 Muse ios-02：截图右下角叠「核对订单 ↗」回商户页；没有截图时单独一行
                c.screenshotUrl?.let { Shot(it, c.url) } ?: run { if (c.url.isNotBlank()) ReviewOrder(c.url, overlay = false) }
                // 逐行照 Core 的 card.rows 排（商品 / 金额 / 地址 / 时效…，PayCardView），和 web 同一套；有逐样商品行时商品那一行画成可改的列表
                val linesChanged = editLines && PayLines.changed(c.lines, picks)
                pv.rows.forEach { r ->
                    val tone = if (r.warn) Muse.warn else Muse.text
                    Field(r.label.text()) {
                        Column {
                            when {
                                r.key == "items" && c.lines.isNotEmpty() -> c.lines.forEachIndexed { i, l ->
                                    PayLineRow(l, if (editLines) picks[i] else LinePick(l.keep, l.qty), editLines, busy == null, c.currency,
                                        onToggle = {
                                            val next = PayLines.toggle(c.lines, picks, i)
                                            if (next === picks && PayLines.canToggle(l)) vm.toast(tr(R.string.apr_line_keep_one)) else picks = next
                                        },
                                        onQty = { picks = PayLines.setQty(c.lines, picks, i, it) })
                                }
                                r.key == "amount" -> {
                                    val live = if (linesChanged) money(PayLines.total(c.lines, picks, c.amountMinor, c.pageTotalMinor), c.currency, c.amount) else ""
                                    Text(live.ifBlank { r.value }, style = MaterialTheme.typography.bodyMedium.copy(fontWeight = FontWeight.SemiBold), color = tone,
                                        modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
                                }
                                else -> Text(r.value, style = MaterialTheme.typography.bodyMedium, color = tone, maxLines = 3, overflow = TextOverflow.Ellipsis)
                            }
                            val note = if (r.key == "items" && c.itemsPartial) tr(R.string.apr_items_partial) else r.note
                            note?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = Muse.textTertiary, modifier = Modifier.padding(top = 2.dp)) }
                            if (r.key == "amount" && linesChanged) Text(tr(R.string.apr_line_changed_note), style = MaterialTheme.typography.bodySmall, color = Muse.textTertiary, modifier = Modifier.padding(top = 2.dp))
                        }
                    }
                }
            } else {
                if (c.who.isNotBlank() && c.headline.isBlank()) Field(tr(when (c.channel) { "web" -> R.string.apr_f_site; "connector" -> R.string.apr_ch_connector; "app" -> R.string.apr_f_app; "device" -> R.string.apr_f_device; "local_net" -> R.string.apr_f_address; else -> R.string.apr_f_to })) {
                    Text(if (c.channel != "app" && c.channel != "device" && c.channel != "local_net" && c.recipient.isNotBlank() && c.recipient != c.who) "${c.who} <${c.recipient}>" else c.who, style = MaterialTheme.typography.bodyMedium)
                }
                c.parties.forEach { (k, v) -> Field(k) { Text(v, style = MaterialTheme.typography.bodyMedium) } }
                if (c.channel == "app" && body.isNotBlank()) Field(tr(R.string.apr_f_app_content)) { BodyText(body) }
                if (c.channel == "local_net" && body.isNotBlank()) Field(tr(R.string.apr_f_command)) { BodyText(body) }
                if (c.channel != "web" && c.channel != "connector" && c.channel != "app" && c.channel != "device" && c.channel != "local_net") Field(tr(R.string.apr_f_via)) { Text(channelLabel(c.channel), style = MaterialTheme.typography.bodyMedium) }
                if (c.channel == "email" && c.subject.isNotBlank()) Field(tr(R.string.apr_f_subject)) { Text(c.subject, style = MaterialTheme.typography.bodyMedium) }
                // 浏览器提交：要做的事和每一项分行显示，有了就不再显示拼好的 body
                if (c.intent.isNotBlank()) Field(tr(R.string.apr_f_action)) { Text(c.intent, style = MaterialTheme.typography.bodyMedium) }
                c.fields.forEach { (k, v) -> Field(k) { BodyText(v) } }
                if (c.fields.isEmpty() && c.intent.isBlank() && (body.isNotBlank() || orig.isNotBlank())) Field(tr(R.string.apr_f_body), tag = if (changed && pending) tr(R.string.edited) else null) {
                    if (editing) OutlinedTextField(body, { body = it }, enabled = busy == null, textStyle = MaterialTheme.typography.bodyMedium,
                        modifier = Modifier.fillMaxWidth().heightIn(min = 96.dp))
                    else BodyText(body)
                }
                if (c.attachments.isNotEmpty()) Field(tr(R.string.apr_f_attachments)) { Text(c.attachments.joinToString(tr(R.string.apr_sep)), style = MaterialTheme.typography.bodyMedium) }
                if (pending && c.editable && orig.isNotBlank()) Row(Modifier.padding(top = 6.dp), horizontalArrangement = Arrangement.spacedBy(16.dp)) {
                    Text(if (editing) tr(R.string.apr_done) else tr(R.string.apr_edit), style = MaterialTheme.typography.labelMedium, color = Muse.accent,
                        modifier = Modifier.clickable(busy == null) { editing = !editing })
                    if (changed) Text(tr(R.string.apr_revert), style = MaterialTheme.typography.labelMedium, color = Muse.textSecondary,
                        modifier = Modifier.clickable(busy == null) { body = orig; editing = false })
                }
            }
            if (pending) {
                if (a.later) Text(a.laterLabel ?: tr(R.string.apr_later_note), Modifier.padding(top = 10.dp), style = MaterialTheme.typography.labelMedium, color = Muse.textSecondary)
                Row(Modifier.padding(top = 14.dp).fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    a.opt("deny")?.let { o -> Pill(if (busy == "deny") tr(R.string.apr_working) else o.label, { go("deny") }, Modifier.weight(1f), enabled = busy == null) }
                    a.opt("allow_once")?.let { o -> Pill(if (busy == "allow_once") tr(R.string.apr_working) else o.label, { go("allow_once") }, Modifier.weight(1f), kind = PillKind.Primary, enabled = busy == null) }
                }
                // 放权按钮直接摆在卡上，一次点击（design.md §6.5）：以后发给这个人 / 以后这个渠道 / 这个网站 / 这个服务都直接做
                val grants = if (pay) emptyList() else a.grantOpts()
                grants.forEach { gc ->
                    Pill(if (busy == "allow_always:${gc.scope}") tr(R.string.apr_working) else gc.label,
                        { go("allow_always", gc.scope) }, Modifier.padding(top = 8.dp).fillMaxWidth(), enabled = busy == null)
                }
                if (a.later) a.opt("dismiss")?.let { o -> Text(if (busy == "dismiss") tr(R.string.apr_working) else o.label, Modifier.padding(top = 8.dp).clickable(busy == null) { go("dismiss") },
                    style = MaterialTheme.typography.labelMedium, color = Muse.textSecondary) }
                val opts = if (pay) emptyList() else a.moreOpts()
                if (opts.isNotEmpty()) Box(Modifier.padding(top = 8.dp)) {
                    // 与 web 一致：箭头 + 文字（web Menu icon="chev"）
                    Row(Modifier.clip(RoundedCornerShape(50)).clickable(busy == null) { menu = true }.padding(vertical = 6.dp),
                        verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                        Icon(FamiliarIcons.chev, null, Modifier.size(14.dp), tint = Muse.accent)
                        Text(tr(R.string.apr_more), style = MaterialTheme.typography.labelMedium, color = Muse.accent)
                    }
                    DropdownMenu(menu, { menu = false }, containerColor = Muse.elevated, shape = RoundedCornerShape(16.dp)) {
                        opts.forEachIndexed { i, o ->
                            val d = o.decision
                            if (i > 0 && d.startsWith("deny") && !opts[i - 1].decision.startsWith("deny")) HorizontalDivider(color = Muse.divider)
                            DropdownMenuItem(text = {
                                Text(o.label, color = if (d.startsWith("deny")) Muse.destructive else Muse.text, style = MaterialTheme.typography.bodyMedium)
                            }, onClick = { menu = false; go(d, o.scope) })
                        }
                    }
                }
            } else statusLine(a, name)?.let { (ic, t) ->
                Row(Modifier.padding(top = 12.dp).semantics { liveRegion = LiveRegionMode.Polite }, verticalAlignment = Alignment.CenterVertically) {
                    Icon(when (ic) { "check" -> FamiliarIcons.check; "clock" -> FamiliarIcons.clock; else -> FamiliarIcons.close }, null, Modifier.size(16.dp),
                        tint = if (ic == "check") Muse.success else Muse.textSecondary)
                    Text(t, style = MaterialTheme.typography.bodySmall, color = Muse.textSecondary, modifier = Modifier.padding(start = 6.dp))
                }
            }
        }
    }
}

/** 「全部允许 / 全部拒绝」收哪些卡：待批的发送卡；付款卡、规则确认卡不参与（规则卡没有在等执行的动作，批量点等于什么都不记） */
fun batchableSends(list: List<Approval>): List<Approval> = list.filter { it.status == "pending" && it.card.kind == "send" && it.card.rule == null }

/** 同一会话 ≥2 张待批的发送卡：批量行（CA-14）；付款卡不参与 */
@Composable
fun ApprovalBatchRow(items: List<Approval>, vm: ChatViewModel) {
    var busy by remember { mutableStateOf(false) }
    fun run(d: String) { busy = true; vm.decideAll(items, d) { busy = false } } // 全部允许：改写过的按 vm.drafts 发
    Row(Modifier.padding(top = 12.dp).fillMaxWidth(), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(16.dp)) {
        Text(tr(R.string.apr_pending_fmt, items.size), style = MaterialTheme.typography.bodySmall, color = Muse.textTertiary, modifier = Modifier.weight(1f))
        batchLabel(items, "deny")?.let { Text(it, style = MaterialTheme.typography.labelMedium, color = Muse.textSecondary, modifier = Modifier.clickable(!busy) { run("deny") }.padding(6.dp)) }
        batchLabel(items, "allow_once")?.let { Text(it, style = MaterialTheme.typography.labelMedium, color = Muse.accent, modifier = Modifier.clickable(!busy) { run("allow_once") }.padding(6.dp)) }
    }
}

/** 消息与审批卡交错成一个列表（纯逻辑，便于单测） */
object ApprovalRows {
    /** 和 web lib/approvalAnchor 同一规则：对得上消息的插在那条后面；对不上的（没正文的工具步、定时任务等没有 messageId 的卡）按时间挂到它之前最近一条消息后。
     *  比所有消息都早的：待批的放末尾（要用户处理）；已决定的翻到顶了放最前，没到顶先不画（0.3.9.1 冒烟 A8：旧卡堆在末尾、盖住最新消息） */
    fun build(visible: List<ChatMsg>, all: List<ChatMsg>, cards: List<Approval>, hasMore: Boolean): List<Any> {
        val vis = visible.map { it.id }.toSet()
        val at = HashMap<String, String>()
        var lastVis: String? = null
        for (m in all) { if (m.id in vis) lastVis = m.id else lastVis?.let { at[m.id] = it } }
        val by = HashMap<String, MutableList<Approval>>()
        val head = mutableListOf<Approval>()
        val tail = mutableListOf<Approval>()
        fun byTime(raw: Long): String? {
            val ts = if (raw in 1 until 1_000_000_000_000L) raw * 1000 else raw // 秒级时间戳也认
            if (ts <= 0) return null
            var h: String? = null
            for (m in visible) { if ((Reactions.epochMs(m.createdAt) ?: 0L) <= ts) h = m.id else break }
            return h
        }
        for (a in cards) {
            val host = a.messageId?.let { if (it in vis) it else at[it] } ?: byTime(a.createdAt)
            when {
                host != null -> by.getOrPut(host) { mutableListOf() }.add(a)
                a.status == "pending" || a.createdAt <= 0 -> tail.add(a)
                !hasMore -> head.add(a)
            }
        }
        return buildList { addAll(head); visible.forEach { m -> add(m); by[m.id]?.let { addAll(it) } }; addAll(tail) }
    }
}

/** 审批决定的「结果不明」对账：approval.decide 不能盲重发，本地超时 / 掉线时 Core 可能已经批了（付款、发送）。
 *  只有这种失败才对账；Core 明确回的错误（remote）就是没成。reload 返回重拉后这张卡的状态，拉不到给 null */
object ApprovalRecon {
    fun outcomeUnknown(e: Throwable?): Boolean = e != null && !(e is dev.yoli.pam.net.RpcException && e.remote)

    /** true = 其实已经决定了（别报「没成功」） */
    suspend fun resolve(e: Throwable?, reload: suspend () -> String?): Boolean {
        if (!outcomeUnknown(e)) return false
        val st = reload() ?: return false
        return st != "pending"
    }
}
