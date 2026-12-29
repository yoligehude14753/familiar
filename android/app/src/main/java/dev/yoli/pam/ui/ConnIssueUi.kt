// 连不上时把卡在哪说清楚（net/ConnIssue.kt）：试过的线路和各自的原因、「换一个入口」、「重新登录」、「导出日志」（不经 Core，交给系统分享）；Core 明确拒绝时不按「连不上」显示，说明原因并回到登录。
// 用在：启动连接遮罩（ConnectCover）、连接横幅的「详情」（ConnBanner）、确认码页（LoginApproval）。文案 res/values/strings_conn_issue.xml。
package dev.yoli.pam.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import dev.yoli.pam.R
import dev.yoli.pam.net.AuthApi
import dev.yoli.pam.net.ConnIssue
import dev.yoli.pam.net.ConnState
import dev.yoli.pam.net.RouteDiag
import dev.yoli.pam.net.RoutePolicy
import dev.yoli.pam.net.RouteTry
import dev.yoli.pam.tr

/** 原因码（RouteDiag）→ 文案资源；状态码仅保留在诊断记录中。纯映射，单测 net/ConnIssueTest.kt */
fun routeReasonRes(code: String): Int = when {
    code == RouteDiag.TIMEOUT -> R.string.ci_r_timeout
    code == RouteDiag.REFUSED -> R.string.ci_r_refused
    code == RouteDiag.DNS -> R.string.ci_r_dns
    code == RouteDiag.TLS -> R.string.ci_r_tls
    code == RouteDiag.STANDBY -> R.string.ci_r_standby
    code.startsWith("http_") -> R.string.ci_r_http
    else -> R.string.ci_r_unreachable
}

fun routeKindRes(kind: String?): Int = when (kind) {
    "lan" -> R.string.ci_kind_lan
    "tailscale" -> R.string.ci_kind_tailscale
    "relay" -> R.string.ci_kind_relay
    "local" -> R.string.ci_kind_local
    else -> R.string.ci_kind_public
}

/** 只展示主机地址，连接路径和身份信息不属于地址标签。 */
internal fun routeAddress(url: String): String {
    val uri = runCatching { java.net.URI(AuthApi.normalize(url)) }.getOrNull()
    val host = uri?.host ?: return "Familiar"
    if (AuthApi.urlKind(url) == "local") return "Familiar"
    return if (uri.port > 0) "$host:${uri.port}" else host
}

fun routeLine(t: RouteTry): String =
    tr(R.string.ci_route_fmt, routeAddress(t.url), tr(routeKindRes(t.kind)), tr(routeReasonRes(t.reason)))

/** 生产派生 / 测试共用的列表视图：实际尝试与策略跳过严格分开，跳过项不算试过。 */
fun connIssueTried(issue: ConnIssue?): List<RouteTry> =
    (issue as? ConnIssue.Unreachable)?.tried.orEmpty()

fun connIssueSkipped(issue: ConnIssue?): List<String> =
    (issue as? ConnIssue.Unreachable)?.lanOnlySkipped.orEmpty()

/** 策略跳过的路线单独一行，不混进「试过这些线路」。 */
fun skippedRouteLine(url: String): String =
    tr(R.string.ci_route_fmt, routeAddress(url), tr(routeKindRes(RoutePolicy.kindOf(url))), tr(R.string.pw_step_skipped))

/** Core 明确拒绝（要重新登录）而不是网络不通：连接循环停在 AuthFailed，或已经记下了被拒原因 */
fun connRejected(conn: ConnState, issue: ConnIssue?): Boolean = conn is ConnState.AuthFailed || issue is ConnIssue.Rejected

fun rejectedReason(issue: ConnIssue?): String =
    tr(if ((issue as? ConnIssue.Rejected)?.cause == ConnIssue.Rejected.Cause.CORE_CHANGED) R.string.ci_rejected_core else R.string.ci_rejected_token)

/** 试过的线路，一行一条：地址（类型）：原因 */
@Composable
fun ConnIssueTried(tried: List<RouteTry>, modifier: Modifier = Modifier, skipped: List<String> = emptyList()) {
    if (tried.isEmpty() && skipped.isEmpty()) return
    Column(modifier.fillMaxWidth().padding(top = 12.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
        if (tried.isNotEmpty()) {
            Text(tr(R.string.ci_tried_title), style = MuseType.caption.copy(color = Muse.textSecondary))
            for (t in tried) Text(routeLine(t), style = MuseType.caption.copy(color = Muse.textTertiary))
        }
        for (url in skipped.map(AuthApi::normalize).distinct()) {
            Text(skippedRouteLine(url), style = MuseType.caption.copy(color = Muse.textTertiary))
        }
    }
}

/** 「换一个入口」「重新登录」（有登录会话才有后者：没会话时本来就在登录流程里）「导出日志」。onActed：点完之后（遮罩借它回到「连接中」） */
@OptIn(ExperimentalLayoutApi::class)
@Composable
fun ConnIssueActions(modifier: Modifier = Modifier, onActed: () -> Unit = {}) {
    val g = LocalGraph.current
    val ctx = LocalContext.current
    var entry by remember { mutableStateOf(false) }
    var relogin by remember { mutableStateOf(false) }
    FlowRow(modifier.padding(top = 12.dp), horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Pill(tr(R.string.ci_change_entry), { entry = true }, kind = PillKind.Ghost)
        if (g.store.session() != null) Pill(tr(R.string.ci_relogin), { relogin = true }, kind = PillKind.Ghost)
        Pill(tr(R.string.log_export), { dev.yoli.pam.diag.shareLogs(ctx, tr(R.string.log_export)) }, kind = PillKind.Ghost)
    }
    if (entry) ChangeEntryDialog({ entry = false }) { onActed() }
    if (relogin) ReloginDialog({ relogin = false }) { onActed() }
}

@Composable
fun ReloginDialog(onClose: () -> Unit, onDone: () -> Unit = {}) {
    val g = LocalGraph.current
    AlertDialog(
        onDismissRequest = onClose,
        title = { Text(tr(R.string.ci_relogin_confirm_title), style = MuseType.cardTitle) },
        text = { Text(tr(R.string.ci_relogin_confirm_body), style = MuseType.body, color = Muse.textSecondary) },
        confirmButton = { TextButton(onClick = { onClose(); g.relogin(); onDone() }) { Text(tr(R.string.ci_relogin)) } },
        dismissButton = { TextButton(onClick = onClose) { Text(tr(R.string.cancel)) } },
    )
}

/** 填一个新入口：存成自选入口后立刻重连。会话还在：先试会话自己的地址，不通就走这条；是另一台 Core 时令牌被拒，自动转重新登录 */
@Composable
fun ChangeEntryDialog(onClose: () -> Unit, onDone: () -> Unit = {}) {
    val g = LocalGraph.current
    var text by remember { mutableStateOf(g.store.customEntry()?.url ?: "") }
    var bad by remember { mutableStateOf(false) }
    AlertDialog(
        onDismissRequest = onClose,
        title = { Text(tr(R.string.ci_change_entry), style = MuseType.cardTitle) },
        text = {
            Column {
                Text(tr(R.string.ci_entry_body), style = MuseType.body, color = Muse.textSecondary)
                OutlinedTextField(
                    value = text, onValueChange = { text = it; bad = false }, singleLine = true, isError = bad,
                    label = { Text(tr(R.string.fo_entry_label)) }, placeholder = { Text(tr(R.string.fo_entry_placeholder)) },
                    supportingText = if (bad) ({ Text(tr(R.string.fo_entry_invalid)) }) else null,
                    modifier = Modifier.fillMaxWidth().padding(top = 12.dp),
                )
            }
        },
        confirmButton = {
            TextButton(onClick = {
                val e = parseEntryInput(text)
                if (e == null) { bad = true; return@TextButton }
                g.store.saveCustomEntry(AuthApi.normalize(e.url), e.hostId, e.corePub)
                AuthApi.stats.clear()
                g.client.reconnectNow()
                onClose(); onDone()
            }) { Text(tr(R.string.fo_entry_connect)) }
        },
        dismissButton = { TextButton(onClick = onClose) { Text(tr(R.string.cancel)) } },
    )
}

/** 横幅「详情」：线路列表 + 两个入口 */
@Composable
fun ConnIssueDialog(tried: List<RouteTry>, skipped: List<String> = emptyList(), onClose: () -> Unit) {
    AlertDialog(
        onDismissRequest = onClose,
        title = { Text(tr(R.string.cb_unreachable), style = MuseType.cardTitle) },
        text = { Column { ConnIssueTried(tried, skipped = skipped); ConnIssueActions(onActed = onClose) } },
        confirmButton = { TextButton(onClick = onClose) { Text(tr(R.string.close)) } },
    )
}

/** 「查看网络路径」：现在连着哪条线路、没连上时试过哪些线路和原因，能换个地址 / 重新登录 / 导出日志（聊天页没加载出来时从这里看原因） */
@Composable
fun NetworkPathDialog(onClose: () -> Unit) {
    val g = LocalGraph.current
    val conn by g.client.state.collectAsStateWithLifecycle()
    val issue by g.connIssue.collectAsStateWithLifecycle()
    val tried = connIssueTried(issue)
    val skipped = connIssueSkipped(issue)
    val cur = g.client.connectedBase
    AlertDialog(
        onDismissRequest = onClose,
        title = { Text(tr(R.string.np_title), style = MuseType.cardTitle) },
        text = {
            Column {
                Text(
                    if (cur != null && conn is ConnState.Connected) tr(R.string.np_current_fmt, routeAddress(cur), tr(routeKindRes(AuthApi.urlKind(cur))))
                    else tr(R.string.np_not_connected),
                    style = MuseType.body, color = Muse.textSecondary,
                )
                ConnIssueTried(tried, skipped = skipped)
                ConnIssueActions(onActed = onClose)
            }
        },
        confirmButton = { TextButton(onClick = onClose) { Text(tr(R.string.close)) } },
    )
}
