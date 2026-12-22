// 另一台设备要恢复 / 重置这台 Familiar 时，在这台确认（data.confirm.*，Core data_confirm.py）：只弹 App 内对话框，不发系统通知。
// 原有「6 位确认码 / 用静态凭据登录 / 新设备申请弹窗 / 联网方式」已整体删除（统一登录：只认一次性加入链接，没有静态凭据、没有确认码）。
// 联网方式（NetworkModeGroup）搬到设置 › 设备（ui/DevicesScreen.kt）。
package dev.yoli.pam.ui

import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import dev.yoli.pam.R
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.coroutines.launch

/** 另一台设备（网页 / 手机）要恢复 / 重置数据：这台弹窗「允许 / 拒绝」；关掉只是本次先不看 */
@Composable
fun DataConfirmPrompt() {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    val l = rememberLoader { g.client.request("data.confirm.list").objs("requests") }
    ReloadOn(l, "data.confirm.requested", "data.confirm.decided")
    val hidden = remember { mutableStateListOf<String>() }
    val r = l.data?.firstOrNull { it.str("confirm_id") !in hidden } ?: return
    val id = r.str("confirm_id") ?: return
    var busy by remember(id) { mutableStateOf(false) }
    fun decide(allow: Boolean) {
        busy = true
        scope.launch {
            try {
                val e = runCatching { g.client.request("data.confirm.decide", jsonOf("confirm_id" to id, "allow" to allow)) }.exceptionOrNull()
                snack.show(tr(confirmMsg(e, allow)))
                l.reload()
            } finally { busy = false }
        }
    }
    val who = r.str("from")?.trim()?.takeIf { it.isNotEmpty() } ?: tr(R.string.dc_confirm_someone)
    val what = tr(if (r.str("op") == "reset") R.string.dc_confirm_what_reset else R.string.dc_confirm_what_restore)
    AlertDialog(
        onDismissRequest = { hidden += id },
        title = { Text(tr(R.string.dc_confirm_title), style = MuseType.cardTitle) },
        text = { Text(tr(R.string.dc_confirm_body_fmt, who, what), style = MuseType.body, color = Muse.textSecondary) },
        confirmButton = { TextButton(enabled = !busy, onClick = { decide(true) }) { Text(tr(R.string.login_allow), color = Muse.destructive) } },
        dismissButton = { TextButton(enabled = !busy, onClick = { decide(false) }) { Text(tr(R.string.login_decline)) } },
    )
}

/** 允许 / 拒绝之后给用户的那一句：Core 明确回的错才说「已处理或已过期」；本地超时 / 掉线说没成功、可以再点 */
private fun confirmMsg(e: Throwable?, allow: Boolean): Int = when {
    e == null -> if (allow) R.string.login_allowed else R.string.login_declined
    e !is dev.yoli.pam.net.RpcException || !e.remote -> R.string.login_req_retry
    else -> R.string.login_req_gone
}
