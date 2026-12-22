// 设置 › 设备 的登录安全，同 web components/LoginSecurity.tsx：
// - 「退出登录」：auth.logout 作废这台手机的令牌（设备仍留在名册），本机丢会话后重新走登录
// - 「退出所有其他设备」：auth.logout_others，除这台外所有令牌作废，名册不动；先过一次系统验证（verify.device）
// - 「登录记录」：auth.events.list 的最近事件（谁 / 什么设备 / 什么路径 / 何时）
// 恢复码、旧的暂停横幅（auth.recovery.* / auth.guard.release）与 6 位确认已整体删除：Core 不再提供这些 RPC，界面对应整块删除。
// 纯逻辑在 LoginSecurityLogic，单测见 test/.../LoginSecurityTest.kt
package dev.yoli.pam.ui

import android.app.Activity
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.unit.dp
import dev.yoli.pam.R
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject

object LoginSecurityLogic {
    /** 一条登录事件的一句话用哪个字符串；null = 不认识的事件（新 Core 加的），不显示。hasVia：有「加入链接，局域网」这类括号内容 */
    fun eventRes(kind: String, method: String?, hasVia: Boolean): Int? = when (kind) {
        "device_joined" -> if (hasVia) R.string.ls_ev_joined_via_fmt else R.string.ls_ev_joined_fmt
        "logout" -> R.string.ls_ev_logout_fmt
        "logout_others" -> R.string.ls_ev_logout_others_fmt
        "device_removed" -> R.string.ls_ev_removed_fmt
        else -> null
    }

    fun methodRes(m: String?): Int? = when (m) {
        "pairing" -> R.string.ls_m_pairing; "local" -> R.string.ls_m_local; "open" -> R.string.ls_m_open; else -> null
    }

    fun routeRes(r: String?): Int? = when (r) {
        "local" -> R.string.ls_r_local; "lan" -> R.string.ls_r_lan; "tailscale" -> R.string.ls_r_tailscale; "public" -> R.string.ls_r_public; "relay" -> R.string.ls_r_relay; else -> null
    }

    /** auth.logout_others 失败 */
    fun verifyError(code: String?): Int = R.string.ls_failed
}

private fun who(e: JsonObject): String {
    val name = e.str("name")?.trim().orEmpty()
    if (name.isNotEmpty()) return "“$name”"
    return tr(when (e.str("platform")) { "android" -> R.string.ls_p_android; "ios" -> R.string.ls_p_ios; "macos" -> R.string.ls_p_mac; "windows" -> R.string.ls_p_windows; "web" -> R.string.ls_p_web; else -> R.string.ls_p_device })
}

/** 「加入链接，局域网，由 Mac 允许」；没有为空串 */
private fun via(e: JsonObject): String = listOfNotNull(
    LoginSecurityLogic.methodRes(e.str("method"))?.let { tr(it) },
    LoginSecurityLogic.routeRes(e.str("route"))?.let { tr(it) },
    e.str("by_name")?.trim()?.takeIf { it.isNotEmpty() }?.let { tr(R.string.ls_by_fmt, it) },
).distinct().joinToString(tr(R.string.ls_sep)) // 方式和路径同一个词（本机，本机）只留一个

private fun eventLine(e: JsonObject): String? {
    val v = via(e)
    val res = LoginSecurityLogic.eventRes(e.str("kind").orEmpty(), e.str("method"), v.isNotEmpty()) ?: return null
    return tr(res, who(e), v)
}

@Composable
private fun SecRow(label: String, value: String? = null, warn: Boolean = false, onClick: () -> Unit) {
    Row(Modifier.fillMaxWidth().heightIn(min = 56.dp).clickable(role = Role.Button, onClick = onClick).padding(horizontal = 16.dp, vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
        Text(label, style = MuseType.body, modifier = Modifier.weight(1f))
        if (value != null) Text(value, style = MuseType.body, color = if (warn) Muse.destructive else Muse.textSecondary)
        Icon(FamiliarIcons.chev, null, Modifier.padding(start = 4.dp).size(20.dp), tint = Muse.textTertiary)
    }
}

/** 「本设备」下面：退出登录、退出所有其他设备（没有其他设备时不显示）、登录记录 */
@Composable
fun LoginSecurityRows(othersCount: Int) {
    val g = LocalGraph.current
    val ev = rememberLoader { g.client.request("auth.events.list", jsonOf("limit" to 30)) }
    ReloadOn(ev, "security.notice", "devices.updated")
    var out by remember { mutableStateOf(false) }
    var others by remember { mutableStateOf(false) }
    MuseCard(padding = PaddingValues(0.dp)) {
        SecRow(tr(R.string.ls_logout)) { out = true }
        if (othersCount > 0) { HorizontalDivider(color = Muse.divider, thickness = 1.dp); SecRow(tr(R.string.ls_logout_others)) { others = true } }
    }
    Spacer(Modifier.size(16.dp))
    ev.data?.let { LoginEventsBlock(it) }
    if (out) LogoutDialog { out = false }
    if (others) LogoutOthersDialog { others = false }
}

@Composable
private fun LoginEventsBlock(d: JsonObject) {
    val lines = d.objs("events").mapNotNull { e -> eventLine(e)?.let { it to e.long("at") } }
    var all by remember { mutableStateOf(false) }
    Text(tr(R.string.ls_history), style = MuseType.section, modifier = Modifier.padding(bottom = 8.dp))
    MuseCard(padding = PaddingValues(0.dp)) {
        val shown = if (all) lines else lines.take(5)
        if (shown.isEmpty()) Text(tr(R.string.ls_none), style = MuseType.body, color = Muse.textTertiary, modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 18.dp))
        shown.forEachIndexed { i, (text, at) ->
            if (i > 0) HorizontalDivider(color = Muse.divider, thickness = 1.dp)
            Column(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 10.dp), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                Text(text, style = MuseType.body)
                if (at != null) Text(fmtTime(at.toString()), style = MuseType.caption, color = Muse.textTertiary)
            }
        }
    }
    if (lines.size > 5) TextButton({ all = !all }) { Text(if (all) tr(R.string.ls_fold) else tr(R.string.ls_more_fmt, lines.size - 5), color = Muse.accent) }
    Spacer(Modifier.size(16.dp))
}

@Composable
private fun LogoutDialog(onDismiss: () -> Unit) {
    val g = LocalGraph.current
    val scope = rememberCoroutineScope()
    var busy by remember { mutableStateOf(false) }
    var err by remember { mutableStateOf<Int?>(null) }
    AlertDialog(
        onDismissRequest = { if (!busy) onDismiss() },
        title = { Text(tr(R.string.ls_logout), style = MuseType.cardTitle) },
        text = err?.let { e -> { Text(tr(e), style = MuseType.caption, color = Muse.destructive) } },
        confirmButton = {
            TextButton({
                busy = true; err = null
                scope.launch {
                    runCatching { g.client.request("auth.logout", jsonOf()) }
                        .onSuccess { onDismiss(); g.signedOut() }
                        .onFailure { err = R.string.ls_logout_failed }
                    busy = false
                }
            }, enabled = !busy) { Text(tr(R.string.ls_logout), color = Muse.accent) }
        },
        dismissButton = { TextButton(onDismiss, enabled = !busy) { Text(tr(R.string.cancel), color = Muse.text) } },
        containerColor = Muse.surface,
    )
}

/** 退出其他设备前先在这台手机上过一次系统验证（原生 verify.device，Core 认）；失败就不发请求 */
@Composable
private fun LogoutOthersDialog(onDismiss: () -> Unit) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val act = LocalContext.current as? Activity
    val scope = rememberCoroutineScope()
    var busy by remember { mutableStateOf(false) }
    var err by remember { mutableStateOf<Int?>(null) }
    AlertDialog(
        onDismissRequest = { if (!busy) onDismiss() },
        title = { Text(tr(R.string.ls_logout_others), style = MuseType.cardTitle) },
        text = { Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(tr(R.string.ls_logout_others_ask), style = MuseType.body)
            err?.let { Text(tr(it), style = MuseType.caption, color = Muse.destructive) }
        } },
        confirmButton = {
            TextButton({
                busy = true; err = null
                scope.launch {
                    if (!DataOps.verify(act)) { busy = false; return@launch }
                    runCatching { g.client.request("auth.logout_others", jsonOf()) }
                        .onSuccess { snack.show(tr(R.string.ls_logout_others_done)); onDismiss() }
                        .onFailure { e -> err = LoginSecurityLogic.verifyError((e as? RpcException)?.code) }
                    busy = false
                }
            }, enabled = !busy) { Text(tr(R.string.ls_logout_others_btn), color = Muse.accent) }
        },
        dismissButton = { TextButton(onDismiss, enabled = !busy) { Text(tr(R.string.cancel), color = Muse.text) } },
        containerColor = Muse.surface,
    )
}
